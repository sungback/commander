import os
import posixpath
import shutil
import stat
import time
from contextlib import suppress
from fnmatch import fnmatchcase
from pathlib import Path

from PySide6.QtCore import (
    QDir,
    QItemSelectionModel,
    QModelIndex,
    QSignalBlocker,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFileSystemModel,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QStyledItemDelegate,
    QTabWidget,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from . import archive, ops
from .navigation_history import NavigationHistory
from .remote import FtpClient, SftpClient
from .workers import DirSizeWorker


def list_drives() -> list[str]:
    """Available root drives (e.g. ['C:\\', 'D:\\'] on Windows, ['/'] on POSIX)."""
    drives = [os.path.normpath(fi.absoluteFilePath()) for fi in QDir.drives()]
    return drives or [os.path.sep]


def name_matches(name: str, pattern: str) -> bool:
    """Case-insensitive match against ';'-separated masks; a mask without wildcards is a substring."""
    masks = [m.strip().lower() for m in pattern.split(";") if m.strip()]
    if not masks:
        return True
    low = name.lower()
    return any(fnmatchcase(low, m) if any(c in m for c in "*?[") else m in low for m in masks)


_HEADERS = ("이름", "크기", "종류", "수정한 날짜")


class _LocalModel(QFileSystemModel):
    """QFileSystemModel that also displays calculated directory sizes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dir_sizes: dict[str, int] = dict(ops.load_size_cache())

    def set_dir_size(self, path: str, size: int) -> None:
        key = ops.norm_key(path)
        if size < 0:
            self.dir_sizes.pop(key, None)
            idx = self.index(path, 1)
            if idx.isValid():
                self.dataChanged.emit(idx, idx, [Qt.DisplayRole])
            return
        if self.dir_sizes.get(key) == size:
            return
        self.dir_sizes[key] = size
        idx = self.index(path, 1)
        if idx.isValid():
            self.dataChanged.emit(idx, idx, [Qt.DisplayRole])

    def headerData(self, section: int, orientation, role: int = Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole and 0 <= section < len(_HEADERS):
            return _HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and index.column() == 1 and self.isDir(index):
            if self.fileName(index) == "..":
                return ""
            key = ops.norm_key(self.filePath(index))
            if key in self.dir_sizes:
                return ops.format_size(self.dir_sizes[key])
            cached = ops.get_cached_size(key)
            if cached is not None:
                self.dir_sizes[key] = cached
                return ops.format_size(cached)
        return super().data(index, role)


class _SortProxy(QSortFilterProxyModel):
    """Keep '..' first and directories above files regardless of sort column/order."""

    def __init__(self, src: _LocalModel, parent=None, show_hidden: bool = False):
        super().__init__(parent)
        self._src = src
        self.show_hidden = show_hidden
        self.name_filter = ""
        self._root_src = QModelIndex()
        self.setSourceModel(src)
        self.setDynamicSortFilter(True)

    @property
    def dir_sizes(self) -> dict[str, int]:
        return self._src.dir_sizes

    def set_dir_size(self, path: str, size: int) -> None:
        self._src.set_dir_size(path, size)

    def _refresh_filter(self) -> None:
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def set_show_hidden(self, show: bool) -> None:
        if self.show_hidden == show:
            return
        self.show_hidden = show
        self._refresh_filter()

    def set_name_filter(self, pattern: str) -> None:
        if self.name_filter == pattern:
            return
        self.name_filter = pattern
        self._refresh_filter()

    def setRootPath(self, path: str) -> QModelIndex:
        self._root_src = self._src.setRootPath(path)
        if not self._root_src.isValid():
            self._root_src = self._src.index(path)
        self._refresh_filter()
        return self.mapFromSource(self._root_src)

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if not self._root_src.isValid() or source_parent != self._root_src:
            return True
        idx = self._src.index(source_row, 0, source_parent)
        name = self._src.fileName(idx)
        if name == "..":
            return True
        if not self.show_hidden and (name.startswith(".") or self._src.fileInfo(idx).isHidden()):
            return False
        return name_matches(name, self.name_filter)

    def index(self, row_or_path, column: int = 0, parent: QModelIndex | None = None) -> QModelIndex:
        if isinstance(row_or_path, str):
            return self.mapFromSource(self._src.index(row_or_path, column))
        return super().index(row_or_path, column, QModelIndex() if parent is None else parent)

    def flags(self, index: QModelIndex):
        f = super().flags(index)
        if self.fileName(index.siblingAtColumn(0)) == "..":
            f &= ~Qt.ItemIsDragEnabled  # never hand the parent folder to another app
        return f

    def filePath(self, index: QModelIndex) -> str:
        p = self._src.filePath(self.mapToSource(index))
        return os.path.normpath(p) if p else ""

    def fileName(self, index: QModelIndex) -> str:
        return self._src.fileName(self.mapToSource(index))

    def isDir(self, index: QModelIndex) -> bool:
        return self._src.isDir(self.mapToSource(index))

    def size(self, index: QModelIndex) -> int:
        return self._src.size(self.mapToSource(index))

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        src = self._src
        l0 = left.siblingAtColumn(0)
        r0 = right.siblingAtColumn(0)
        l_name = src.fileName(l0)
        r_name = src.fileName(r0)
        asc = self.sortOrder() == Qt.AscendingOrder
        if l_name == "..":
            return asc
        if r_name == "..":
            return not asc
        l_dir = src.isDir(l0)
        r_dir = src.isDir(r0)
        if l_dir != r_dir:
            return l_dir if asc else r_dir
        col = left.column()
        if col == 1:
            l_sz = src.dir_sizes.get(ops.norm_key(src.filePath(l0)), -1) if l_dir else src.size(l0)
            r_sz = src.dir_sizes.get(ops.norm_key(src.filePath(r0)), -1) if r_dir else src.size(r0)
            if l_sz != r_sz:
                return l_sz < r_sz
        elif col in (2, 3):
            return super().lessThan(left, right)
        return l_name.lower() < r_name.lower()


_SELECT_KEYS = (Qt.Key_Plus, Qt.Key_Minus, Qt.Key_Asterisk)
FLAT_LIMIT = 20_000


class _FilterEdit(QLineEdit):
    """Quick filter box: Esc clears and closes, Enter/Down returns to the file list."""

    def __init__(self, tab: "_Tab"):
        super().__init__()
        self._tab = tab
        self.setPlaceholderText("필터 (텍스트 또는 *.ext;*.md) — Esc로 해제")
        self.setClearButtonEnabled(True)
        self.hide()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self._tab.clear_filter()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Down):
            self._tab.view.setFocus()
        else:
            super().keyPressEvent(e)


class _PathEdit(QLineEdit):
    """Click an ancestor to navigate; focus the field to edit the path normally."""

    def __init__(self, tab: "_Tab", path: str):
        super().__init__(path)
        self._tab = tab
        self._mouse_focus = False
        self.setToolTip("상위 폴더 이름을 클릭하여 이동 · 경로를 직접 입력하려면 현재 폴더나 빈 곳 클릭")

    def focusInEvent(self, event) -> None:
        self._mouse_focus = event.reason() == Qt.MouseFocusReason
        super().focusInEvent(event)

    def mousePressEvent(self, event) -> None:
        tab = self._tab
        path = self.text()
        navigate = not self.hasFocus() or self._mouse_focus
        self._mouse_focus = False
        if (event.button() == Qt.LeftButton and navigate and not tab.in_archive
                and not tab.in_remote and not tab.flat and path == tab.local_dir):
            pos = self.cursorPositionAt(event.position().toPoint())
            if pos < len(path) and path[pos] == os.sep and pos:
                pos -= 1
            end = path.find(os.sep, pos)
            if end < 0:
                end = len(path)
            drive = os.path.splitdrive(path)[0]
            target = drive + os.sep if end == len(drive) else path[:end]
            if end < len(path) and os.path.isdir(target):
                tab.set_path(target)
                tab.view.setFocus()
                event.accept()
                return
        super().mousePressEvent(event)


class _HiddenDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        model = index.model()
        first = index.siblingAtColumn(0)
        if isinstance(model, _SortProxy):
            name = model.fileName(first)
            hidden = name != ".." and (name.startswith(".") or
                                         model._src.fileInfo(model.mapToSource(first)).isHidden())
        else:
            name = first.data(Qt.DisplayRole) or ""
            hidden = name != ".." and any(part.startswith(".") for part in name.split(os.sep))
        if hidden:
            option.palette.setColor(QPalette.Text, option.palette.color(QPalette.Disabled, QPalette.Text))


class _View(QTreeView):
    """Tree view with Total Commander style keys: Enter/Backspace/Space/Insert."""

    def __init__(self, tab: "_Tab"):
        super().__init__()
        self._tab = tab
        self.setItemDelegate(_HiddenDelegate(self))
        self.setDragDropMode(QTreeView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setDropIndicatorShown(False)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def _on_context_menu(self, pos) -> None:
        idx = self.indexAt(pos)
        if idx.isValid() and not self.selectionModel().isRowSelected(idx.row(), idx.parent()):
            self.setCurrentIndex(idx.siblingAtColumn(0))
        elif not idx.isValid():
            self.clearSelection()
        if self._tab.context_requested:
            self._tab.context_requested(self.viewport().mapToGlobal(pos))

    def _accepts(self, e) -> bool:
        """Dropped files are only taken by a local folder listing."""
        return e.mimeData().hasUrls() and not (self._tab.in_archive or self._tab.in_remote)

    def dragEnterEvent(self, e) -> None:
        if self._accepts(e):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        self.dragEnterEvent(e)

    def dropEvent(self, e) -> None:
        if not self._accepts(e):
            e.ignore()
            return
        tab = self._tab
        target = tab.current_path()
        idx = self.indexAt(e.position().toPoint()).siblingAtColumn(0)
        if not tab.flat and idx.isValid() and tab.model.isDir(idx) and tab.model.fileName(idx) != "..":
            target = tab.model.filePath(idx)
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        paths = [p for p in paths
                 if p.name not in ("", "..") and ops.norm_key(p.parent) != ops.norm_key(target)
                 and ops.norm_key(p) != ops.norm_key(target)]
        move = e.proposedAction() == Qt.MoveAction
        # Always report a copy: the drag source must never delete anything itself.
        e.setDropAction(Qt.CopyAction)
        e.accept()
        if paths and tab.files_dropped:
            tab.files_dropped(paths, target, move)

    def keyPressEvent(self, e) -> None:
        key = e.key()
        cur = self.currentIndex()
        if key in (Qt.Key_Return, Qt.Key_Enter) and cur.isValid():
            self._tab._open(cur)
        elif key == Qt.Key_Backspace:
            self._tab.go_up()
        elif key == Qt.Key_Escape and self._tab.dismiss_preview and self._tab.dismiss_preview():
            pass
        elif key == Qt.Key_Escape and self._tab.filter_text:
            self._tab.clear_filter()
        elif key in _SELECT_KEYS and not e.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            if key == Qt.Key_Asterisk:
                self._tab.invert_selection()
            else:
                self._tab.prompt_select(select=key == Qt.Key_Plus)
        elif key == Qt.Key_Space and cur.isValid() and not e.modifiers():
            if self._tab.preview_requested:
                self._tab.preview_requested()
        elif key == Qt.Key_Insert and cur.isValid():
            self.selectionModel().select(
                cur, QItemSelectionModel.Toggle | QItemSelectionModel.Rows)
            below = self.indexBelow(cur)
            if below.isValid():
                self.selectionModel().setCurrentIndex(below, QItemSelectionModel.NoUpdate)
        else:
            super().keyPressEvent(e)


class _Tab(QWidget):
    def __init__(self, path: str, show_hidden: bool = False):
        super().__init__()
        # 로컬 폴더는 파일 시스템 모델을 정렬 프록시로 감싸 표시한다.
        # 외부에 노출하는 self.model의 인덱스는 항상 프록시 기준이다.
        self._fs_model = _LocalModel(self)
        self._fs_model.setFilter(QDir.AllEntries | QDir.NoDot | QDir.Hidden)
        self.model = _SortProxy(self._fs_model, self, show_hidden=show_hidden)
        root_idx = self.model.setRootPath(path)

        self.drive_box = QComboBox()
        self.drive_box.setFocusPolicy(Qt.NoFocus)
        self.path_bar = _PathEdit(self, path)
        self.path_changed = None  # callback(path), set by FilePanel
        self.locked = False  # prevents accidental tab closure
        self.tab_title = _title(path)
        self.file_activated = None  # callback(Path): Enter / double-click on a local file
        self.context_requested = None  # callback(global QPoint): right-click in the list
        self.files_dropped = None  # callback(paths, target_dir, move): files dropped on the list
        self.dismiss_preview = None
        self.preview_requested = None
        self.current_changed = None  # callback(): the cursor moved to another row
        self.path_bar.returnPressed.connect(lambda: self.set_path(self.path_bar.text()))
        self.drive_box.currentIndexChanged.connect(self._on_drive_selected)

        self.archive: Path | None = None  # set while browsing inside an archive
        self.inner = ""
        self._entries: list[archive.Entry] = []
        # 압축·원격·평면/검색 결과는 같은 행 목록 모델을 쓴다.
        # 따라서 행 목록 사용 여부와 로컬이 아닌 모드 여부는 따로 판단해야 한다.
        self._raw_rows: tuple[list[tuple[str, bool, int]], str, str, bool] | None = None
        self.arch_model = QStandardItemModel(self)  # also used for remote listings
        self.remote: FtpClient | SftpClient | None = None  # set while browsing an FTP server
        self.remote_path = "/"
        self.local_dir = path  # last local folder, kept while browsing a remote
        self._free_space_cache: tuple[str, float, str] | None = None
        self.flat = False  # local folder shown with all files of its subfolders in one list
        self._search_params: tuple[list[Path], str, Path] | None = None
        self.hidden_columns: set[int] = set()  # column indexes hidden by the user's settings
        self._size_worker: DirSizeWorker | None = None
        self._pending_cur: str | None = ".."
        self._pending_sel: set[str] = set()
        self._history = NavigationHistory(path)
        self.filter_text = ""
        self.filter_bar = _FilterEdit(self)
        self.filter_bar.textChanged.connect(self.set_filter)
        self._sync_drive_box()

        self.view = _View(self)
        self.view.setModel(self.model)
        self.view.setRootIndex(root_idx if root_idx.isValid() else self.model.index(path))
        self.view.setRootIsDecorated(False)
        self.view.setSortingEnabled(True)
        self.view.sortByColumn(0, Qt.AscendingOrder)
        self.view.setSelectionMode(QTreeView.ExtendedSelection)
        self.view.setColumnWidth(0, 260)
        self.view.doubleClicked.connect(self._open)

        self.status_bar = QLabel()
        self._fs_model.directoryLoaded.connect(lambda _: (self._apply_pending_selection(), self.update_status()))
        self.model.rowsInserted.connect(self._on_rows_changed)
        self.model.rowsRemoved.connect(self._on_rows_changed)
        self._bind_selection()
        self._apply_pending_selection()
        self._scan_dir_sizes()
        self.update_status()

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(4)
        top_bar.addWidget(self.drive_box)
        top_bar.addWidget(self.path_bar, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top_bar)
        layout.addWidget(self.view)
        layout.addWidget(self.filter_bar)
        layout.addWidget(self.status_bar)

    def _sync_drive_box(self) -> None:
        anchor = os.path.normpath(Path(self.local_dir).anchor or os.path.sep)
        drives = list_drives()
        if all(ops.norm_key(d) != ops.norm_key(anchor) for d in drives):
            drives.append(anchor)
        with QSignalBlocker(self.drive_box):
            cur_items = [self.drive_box.itemText(i) for i in range(self.drive_box.count())]
            if cur_items != drives:
                self.drive_box.clear()
                self.drive_box.addItems(drives)
            for i, d in enumerate(drives):
                if ops.norm_key(d) == ops.norm_key(anchor):
                    self.drive_box.setCurrentIndex(i)
                    break

    def _on_drive_selected(self, index: int) -> None:
        if index < 0:
            return
        drive = self.drive_box.itemText(index)
        if drive:
            self.set_path(drive)

    @property
    def in_archive(self) -> bool:
        return self.archive is not None

    @property
    def in_remote(self) -> bool:
        return self.remote is not None

    @property
    def show_hidden(self) -> bool:
        return self.model.show_hidden

    def set_show_hidden(self, show: bool) -> None:
        if self.model.show_hidden == show:
            return
        self.model.set_show_hidden(show)
        if self.flat:
            self.show_flat()  # hidden files are filtered while walking the tree
        elif self._raw_rows is not None:
            self._show_rows(*self._raw_rows)
        else:
            if show:
                self._scan_dir_sizes()
            self.update_status()

    def toggle_hidden(self) -> bool:
        self.set_show_hidden(not self.show_hidden)
        return self.show_hidden

    def show_filter(self) -> None:
        self.filter_bar.show()
        self.filter_bar.setFocus()
        self.filter_bar.selectAll()

    def set_filter(self, pattern: str) -> None:
        """Show only entries matching `pattern` ('..' always stays) in any of the three modes."""
        if pattern == self.filter_text:
            return
        self.filter_text = pattern
        if self.filter_bar.text() != pattern:
            with QSignalBlocker(self.filter_bar):
                self.filter_bar.setText(pattern)
        if pattern:
            self.filter_bar.show()
        self.model.set_name_filter(pattern)
        if self._raw_rows is not None:
            self._show_rows(*self._raw_rows)
        else:
            self.update_status()

    def clear_filter(self) -> None:
        self.set_filter("")
        self.filter_bar.hide()
        self.view.setFocus()

    def _reset_filter(self) -> None:
        """Drop the filter without re-rendering; used right before showing another folder."""
        self.filter_text = ""
        with QSignalBlocker(self.filter_bar):
            self.filter_bar.clear()
        self.filter_bar.hide()
        self.model.set_name_filter("")

    def go_history(self, step: int) -> bool:
        """Move back (-1) / forward (+1) through visited local folders, skipping vanished ones."""
        path = self._history.move(step)
        if path is None:
            return False
        # 기록을 따라 이동할 때 다시 기록하면 앞으로 가기 경로가 사라진다.
        self.set_path(path, record=False)
        return True

    def set_path(self, path: str, record: bool = True, target_cursor: str | None = None) -> None:
        p = Path(path)
        if archive.is_archive(p):
            try:
                self.open_archive(p)
            except (OSError, ValueError) as e:
                QMessageBox.critical(self, "오류", f"{type(e).__name__}: {e}")
            return
        if not p.is_dir():
            return
        idx = self.model.setRootPath(path)
        if not idx.isValid():
            idx = self.model.index(path)
        if idx.isValid():
            sel_model = self.view.selectionModel()
            if sel_model is not None:
                sel_model.clear()
            self._pending_cur = target_cursor or ".."
            self._pending_sel.clear()
            # 기존 특수 보기에서 로컬 모델로 돌아온 뒤 새 폴더 인덱스를 다시 구한다.
            self._leave_archive()
            self._reset_filter()
            idx = self.model.setRootPath(path)
            if not idx.isValid():
                idx = self.model.index(path)
            self.view.setRootIndex(idx)
            self.local_dir = self.model.filePath(idx)
            if record:
                self._history.record(self.local_dir)
            self.path_bar.setText(self.local_dir)
            self._sync_drive_box()
            self._scan_dir_sizes()
            self._apply_pending_selection()
            self.update_status()
            if self.path_changed:
                self.path_changed(self.local_dir)

    def show_flat(self) -> None:
        """Flat (branch) view: every file below the current local folder in one list.

        Still local mode: selections are real paths, so every file operation keeps working.
        """
        if self.archive is not None or self.remote is not None:
            return
        self._search_params = None
        root = self.local_dir
        rows: list[tuple[str, bool, int]] = []
        truncated = False
        for dirpath, dirnames, filenames in os.walk(root):
            if not self.show_hidden:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            dirnames.sort(key=str.lower)
            for name in sorted(filenames, key=str.lower):
                if not self.show_hidden and name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    size = os.lstat(full).st_size
                except OSError:
                    continue
                rows.append((os.path.relpath(full, root), False, size))
                if len(rows) >= FLAT_LIMIT:
                    truncated = True
                    break
            if truncated:
                break
        if not self.flat:
            self._reset_filter()
        self.flat = True
        note = f", 처음 {FLAT_LIMIT}개만 표시" if truncated else ""
        # 화면에는 상대 경로를 보여 주지만 여전히 로컬 파일 작업의 대상이다.
        self._show_rows(rows, f"{root}  [평면 보기{note}]", root)

    def show_search_results(self, paths: list[Path], pattern: str, root: Path) -> None:
        """Feed search results into this tab as a flat list."""
        if self.archive is not None or self.remote is not None:
            self._leave_archive()
        root_str = str(root)
        self.local_dir = root_str
        self._search_params = (paths, pattern, root)
        rows: list[tuple[str, bool, int]] = []
        for p in paths:
            try:
                st = os.lstat(p)
                is_dir = stat.S_ISDIR(st.st_mode)
                size = 0 if is_dir else st.st_size
            except OSError:
                is_dir = p.is_dir() if p.exists() else False
                size = 0
            try:
                rel = os.path.relpath(p, root_str)
            except ValueError:
                rel = str(p)
            rows.append((rel, is_dir, size))
        rows.sort(key=lambda r: (not r[1], r[0].lower()))
        if not self.flat:
            self._reset_filter()
        self.flat = True
        title = root.name or root_str
        self._show_rows(rows, f"{root_str}  [검색 결과: {pattern} ({len(rows)}개)]", f"{title} [검색 결과]")

    def toggle_flat(self) -> bool:
        if self.flat:
            self.set_path(self.local_dir)
        else:
            self.show_flat()
        return self.flat

    def open_archive(self, path: Path, inner: str = "") -> None:
        if self.archive != path:
            # 읽기에 실패하면 현재 패널 상태를 그대로 남긴다.
            self._entries = archive.read_entries(path)
            self._leave_archive()
            self.archive = path
        if self._raw_rows is None or inner != self.inner:
            self._reset_filter()
        self.inner = inner
        rows = [(e.path.rsplit("/", 1)[-1], e.is_dir, e.size)
                for e in archive.children(self._entries, inner)]
        self._show_rows(rows, f"{path}:/{inner}", str(path), show_dir_size=True)

    def open_remote(self, client: FtpClient | SftpClient, path: str = "/") -> None:
        # 목록을 먼저 가져와 연결·목록 오류가 나도 기존 화면을 유지한다.
        entries = client.listdir(path)
        if self.remote is not client:
            self._leave_archive()
            self.remote = client
        if self._raw_rows is None or path != self.remote_path:
            self._reset_filter()
        self.remote_path = path
        rows = [(e.name, e.is_dir, e.size) for e in entries]
        self._show_rows(rows, f"{client.scheme}://{client.host}:{client.port}{path}", f"{client.host}{path}")

    def _show_rows(self, rows: list[tuple[str, bool, int]], bar: str, title: str,
                   show_dir_size: bool = False) -> None:
        self._stop_size_worker()
        # 원본 행을 보관해야 필터나 숨김 설정이 바뀔 때 목록을 다시 만들 수 있다.
        self._raw_rows = (rows, bar, title, show_dir_size)
        visible = [r for r in rows if (self.show_hidden or self.flat or not r[0].startswith("."))
                   and name_matches(r[0], self.filter_text)]
        m = self.arch_model
        m.clear()
        m.setHorizontalHeaderLabels(["이름", "크기"])
        for name, is_dir, size in [("..", True, 0), *visible]:
            item = QStandardItem(name)
            item.setData(is_dir, Qt.UserRole)
            item.setDragEnabled(False)
            has_size = (not is_dir or show_dir_size) and name != ".."
            size_item = QStandardItem(ops.format_size(size) if has_size else "")
            size_item.setData(size if has_size else None, Qt.UserRole)
            m.appendRow([item, size_item])
        self.view.setSortingEnabled(False)  # entries are pre-sorted, ".." first
        self.view.setModel(m)
        self._bind_selection()
        self._apply_columns()
        self.path_bar.setText(bar)
        if self._pending_cur:
            self._apply_pending_selection()
        elif m.rowCount() > 0:
            idx0 = m.index(0, 0)
            self.view.selectionModel().setCurrentIndex(
                idx0, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.update_status()
        if self.path_changed:
            self.path_changed(title)

    def _leave_archive(self) -> None:
        """Leave archive or remote browsing and return to the local file model."""
        if self.remote is not None:
            self.remote.close()
            self.remote = None
        self._raw_rows = None
        self.flat = False
        self._search_params = None
        if self.archive is None and self.view.model() is self.model:
            return
        self.archive = None
        hdr = self.view.header()
        col, order = hdr.sortIndicatorSection(), hdr.sortIndicatorOrder()
        self.view.setModel(self.model)
        self._bind_selection()
        self.view.setSortingEnabled(True)
        self.view.sortByColumn(col, order)
        self.view.setColumnWidth(0, 260)
        self._apply_columns()

    def set_hidden_columns(self, hidden: set[int]) -> None:
        self.hidden_columns = set(hidden)
        self._apply_columns()

    def _apply_columns(self) -> None:
        """Header state is lost whenever the view's model is swapped, so this is re-applied."""
        count = self.view.model().columnCount()
        for col in range(1, max(count, 4)):
            if col < count:
                self.view.setColumnHidden(col, col in self.hidden_columns)

    def _bind_selection(self) -> None:
        sel = self.view.selectionModel()
        if sel is not None:
            sel.selectionChanged.connect(lambda *_: self.update_status())
            sel.currentChanged.connect(lambda *_: self.current_changed and self.current_changed())

    def _on_rows_changed(self, parent: QModelIndex, first: int, last: int) -> None:
        self._apply_pending_selection()
        self.update_status()
        if parent == self.view.rootIndex():
            for r in range(first, last + 1):
                idx = self.model.index(r, 0, parent)
                if self.model.isDir(idx) and ops.norm_key(self.model.filePath(idx)) not in self.model.dir_sizes:
                    if self._size_worker is None or not self._size_worker.isRunning():
                        self._scan_dir_sizes()
                    break

    def _apply_pending_selection(self) -> None:
        if not self._pending_cur and not self._pending_sel:
            return
        # 로컬 모델은 폴더 내용을 비동기로 불러오므로 행이 나타날 때마다 선택을 복원한다.
        m = self.view.model()
        root = self.view.rootIndex() if m is self.model else QModelIndex()
        sel_model = self.view.selectionModel()
        flags = QItemSelectionModel.Select | QItemSelectionModel.Rows
        for r in range(m.rowCount(root)):
            idx = m.index(r, 0, root)
            name = idx.data()
            if name in self._pending_sel:
                sel_model.select(idx, flags)
                self._pending_sel.discard(name)
            if self._pending_cur and name == self._pending_cur:
                cur_flags = QItemSelectionModel.NoUpdate if self._pending_sel else (QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
                sel_model.setCurrentIndex(idx, cur_flags)
                self.view.scrollTo(idx)
                self._pending_cur = None

    def to_state(self) -> dict:
        hdr = self.view.header()
        cur = self.view.currentIndex()
        cur_name = cur.siblingAtColumn(0).data() if cur.isValid() else ""
        if self.in_archive:
            sel_names = [s.rsplit("/", 1)[-1] for s in self.archive_selection()]
        else:
            sel_names = [p.name for p in self.selected_paths()]
        return {
            "path": self.local_dir,
            "archive": str(self.archive) if self.archive else "",
            "inner": self.inner if self.archive else "",
            "sort_col": hdr.sortIndicatorSection(),
            "sort_order": hdr.sortIndicatorOrder().value,
            "show_hidden": self.show_hidden,
            "current": cur_name or "",
            "selected": sel_names,
            "locked": self.locked,
        }

    def restore_state(self, state: dict) -> None:
        self.locked = state.get("locked") is True
        self.set_show_hidden(bool(state.get("show_hidden", False)))
        path = state.get("path", "")
        if path and Path(path).is_dir():
            self.set_path(path)
        arc = state.get("archive", "")
        if arc and archive.is_archive(Path(arc)):
            with suppress(OSError, ValueError):
                self.open_archive(Path(arc), state.get("inner", ""))
        col = int(state.get("sort_col", 0))
        order = Qt.DescendingOrder if state.get("sort_order", 0) == 1 else Qt.AscendingOrder
        if not self.in_archive and not self.in_remote:
            self.view.sortByColumn(col, order)
        else:
            self.view.header().setSortIndicator(col, order)
        self._pending_cur = state.get("current") or None
        self._pending_sel = set(state.get("selected") or [])
        self._apply_pending_selection()
        self.update_status()

    def _stop_size_worker(self, wait_ms: int = 0) -> None:
        if self._size_worker is not None:
            w = self._size_worker
            self._size_worker = None
            w.cancel()
            with suppress(RuntimeError):
                w.sized.disconnect()
            if wait_ms > 0:
                with suppress(RuntimeError):
                    w.wait(wait_ms)

    def _on_dir_sized(self, path: str, size: int) -> None:
        with suppress(RuntimeError):
            self.model.set_dir_size(path, size)
            self.update_status()

    def _scan_dir_sizes(self) -> None:
        if self.archive is not None or self.remote is not None or self.flat:
            return
        self._stop_size_worker()
        worker = DirSizeWorker(Path(self.local_dir), include_hidden=self.show_hidden)
        worker.sized.connect(self._on_dir_sized)
        self._size_worker = worker
        worker.start()

    def _entry_size(self, row_idx: QModelIndex) -> int:
        if self.archive is not None or self.remote is not None or self.flat:
            val = self.arch_model.itemFromIndex(row_idx.siblingAtColumn(1)).data(Qt.UserRole)
            return val or 0
        idx0 = row_idx.siblingAtColumn(0)
        if self.model.isDir(idx0):
            key = ops.norm_key(self.model.filePath(idx0))
            if key in self.model.dir_sizes:
                return self.model.dir_sizes[key]
            cached = ops.get_cached_size(key)
            if cached is not None:
                self.model.dir_sizes[key] = cached
                return cached
            return 0
        return self.model.size(idx0)

    def update_status(self) -> None:
        m = self.view.model()
        root = self.view.rootIndex() if m is self.model else QModelIndex()
        total_items = 0
        total_bytes = 0
        for r in range(m.rowCount(root)):
            idx = m.index(r, 0, root)
            if idx.data() == "..":
                continue
            total_items += 1
            total_bytes += self._entry_size(idx)
        sel_rows = [i for i in self.view.selectionModel().selectedRows(0) if i.data() != ".."]
        sel_bytes = sum(self._entry_size(i) for i in sel_rows)
        text = (
            f"{len(sel_rows)} / {total_items}개 선택 "
            f"({ops.format_size(sel_bytes)} / {ops.format_size(total_bytes)})"
        )
        if not self.in_remote:
            path = str(self.archive.parent) if self.in_archive else self.local_dir
            now = time.monotonic()
            if (self._free_space_cache is None or self._free_space_cache[0] != path
                    or now - self._free_space_cache[1] >= 5):
                try:
                    free = float(shutil.disk_usage(path).free)
                    for unit in ("B", "KB", "MB", "GB", "TB"):
                        if free < 1024 or unit == "TB":
                            size = f"{int(free)} B" if unit == "B" else f"{free:.2f} {unit}"
                            break
                        free /= 1024
                except OSError:
                    size = ""
                self._free_space_cache = (path, now, size)
            size = self._free_space_cache[2]
            if size:
                text += f" [{size} 남음]"
        self.status_bar.setText(text)

    def _name_rows(self) -> list[QModelIndex]:
        """Column-0 indexes of every listed entry except '..' (works in all three modes)."""
        m = self.view.model()
        root = self.view.rootIndex() if m is self.model else QModelIndex()
        rows = (m.index(r, 0, root) for r in range(m.rowCount(root)))
        return [i for i in rows if i.data() != ".."]

    def select_pattern(self, pattern: str, select: bool = True) -> int:
        """Select (or deselect) entries matching the masks; returns how many matched."""
        flag = QItemSelectionModel.Select if select else QItemSelectionModel.Deselect
        hits = [i for i in self._name_rows() if name_matches(i.data(), pattern)]
        for i in hits:
            self.view.selectionModel().select(i, flag | QItemSelectionModel.Rows)
        return len(hits)

    def select_names(self, names) -> int:
        """Replace the selection with the entries whose names are in `names`."""
        self.view.clearSelection()
        hits = [i for i in self._name_rows() if i.data() in names]
        for i in hits:
            self.view.selectionModel().select(
                i, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        return len(hits)

    def invert_selection(self) -> None:
        for i in self._name_rows():
            self.view.selectionModel().select(
                i, QItemSelectionModel.Toggle | QItemSelectionModel.Rows)

    def prompt_select(self, select: bool = True) -> None:
        title = "선택" if select else "선택 해제"
        pattern, ok = QInputDialog.getText(
            self, title, "마스크 (예: *.txt;*.md 또는 이름 일부):", QLineEdit.Normal, "*")
        if ok and pattern.strip():
            self.select_pattern(pattern, select)

    def go_up(self) -> None:
        if self.remote is not None:
            if self.remote_path != "/":
                prev = posixpath.basename(self.remote_path.rstrip("/"))
                self._pending_cur = prev
                self.open_remote(self.remote, posixpath.dirname(self.remote_path.rstrip("/")) or "/")
        elif self.flat:
            self.set_path(self.local_dir)  # '..' / Backspace leaves the flat view
        elif self.archive is None:
            cur = Path(self.current_path())
            parent = cur.parent
            if parent != cur:
                self.set_path(str(parent), target_cursor=cur.name)
            else:
                self.set_path(str(parent))
        elif self.inner:
            prev = self.inner.rsplit("/", 1)[-1]
            self._pending_cur = prev
            self.open_archive(self.archive, self.inner.rpartition("/")[0])
        else:
            prev = self.archive.name
            self._pending_cur = prev
            self.set_path(str(self.archive.parent), target_cursor=prev)

    def current_path(self) -> str:
        """Current folder; inside an archive its folder, while on a remote the last local folder."""
        if self.remote is not None:
            return self.local_dir
        if self.archive is not None:
            return str(self.archive.parent)
        if self.flat:
            return self.local_dir
        return self.model.filePath(self.view.rootIndex())

    def selected_paths(self) -> list[Path]:
        if self.archive is not None or self.remote is not None:
            return []
        if self.flat:
            # 평면/검색 결과의 행은 기준 폴더에 대한 경로이므로 실제 경로로 되돌린다.
            rows = sorted(self.view.selectionModel().selectedRows(0), key=lambda i: i.row())
            return [Path(self.local_dir) / i.data() for i in rows if i.data() != ".."]
        rows = sorted(self.view.selectionModel().selectedRows(0), key=lambda i: i.row())
        return [Path(self.model.filePath(i)) for i in rows if self.model.fileName(i) != ".."]

    def archive_selection(self) -> list[str]:
        """Selected entry paths inside the archive (empty outside archives)."""
        if self.archive is None:
            return []
        prefix = self.inner + "/" if self.inner else ""
        items = (self.arch_model.itemFromIndex(i) for i in self.view.selectionModel().selectedRows(0))
        return [prefix + it.text() for it in items if it.text() != ".."]

    def remote_selection(self) -> list[str]:
        """Selected full remote paths (empty outside remote browsing)."""
        if self.remote is None:
            return []
        items = (self.arch_model.itemFromIndex(i) for i in self.view.selectionModel().selectedRows(0))
        return [posixpath.join(self.remote_path, it.text()) for it in items if it.text() != ".."]

    def _open(self, idx: QModelIndex) -> None:
        if self.remote is not None:
            item = self.arch_model.itemFromIndex(idx.siblingAtColumn(0))
            try:
                if item.text() == "..":
                    self.go_up()
                elif item.data(Qt.UserRole):
                    self.open_remote(self.remote, posixpath.join(self.remote_path, item.text()))
            except OSError as e:
                QMessageBox.critical(self, "오류", f"{type(e).__name__}: {e}")
            return
        if self.archive is not None:
            item = self.arch_model.itemFromIndex(idx.siblingAtColumn(0))
            if item.text() == "..":
                self.go_up()
            elif item.data(Qt.UserRole):
                self.open_archive(self.archive, (self.inner + "/" if self.inner else "") + item.text())
            return
        if self.flat:
            name = idx.siblingAtColumn(0).data()
            if name == "..":
                self.go_up()
            else:
                target = Path(self.local_dir) / name
                if target.is_dir():
                    self.set_path(str(target))
                elif self.file_activated:
                    self.file_activated(target)
            return
        if self.model.fileName(idx) == "..":
            self.go_up()
            return
        path = self.model.filePath(idx)
        if self.model.isDir(idx) or archive.is_archive(Path(path)):
            self.set_path(path)
        elif self.file_activated:
            self.file_activated(Path(path))

    def current_local_path(self) -> Path | None:
        """Local path of the row under the cursor; None in archives / remotes and on '..'."""
        if self.archive is not None or self.remote is not None:
            return None
        idx = self.view.currentIndex().siblingAtColumn(0)
        if self.flat:
            return Path(self.local_dir) / idx.data() if idx.isValid() and idx.data() != ".." else None
        if not idx.isValid() or self.model.fileName(idx) == "..":
            return None
        return Path(self.model.filePath(idx))

    def selection_labels(self) -> list[str]:
        """Copyable locations of the selection (or of the current folder when nothing is selected)."""
        if self.remote is not None:
            base = f"{self.remote.scheme}://{self.remote.host}:{self.remote.port}"
            return [base + p for p in self.remote_selection() or [self.remote_path]]
        if self.archive is not None:
            inner = self.archive_selection() or ([self.inner] if self.inner else [])
            return [f"{self.archive}:/{i}" for i in inner] or [str(self.archive)]
        return [str(p) for p in self.selected_paths()] or [self.current_path()]


class FilePanel(QWidget):
    """A tabbed file panel; view/model/path_bar and path APIs act on the current tab."""

    file_activated = Signal(object)  # Path of a local file opened with Enter / double-click
    context_requested = Signal(object)  # global QPoint of a right-click in the list
    files_dropped = Signal(object, str, bool)  # paths, target folder, move
    current_changed = Signal()  # cursor row, folder or tab changed
    preview_requested = Signal()

    def __init__(self, path: str):
        super().__init__()
        self.dismiss_preview = None
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.add_tab_button = QToolButton()
        self.add_tab_button.setText("+")
        self.add_tab_button.setToolTip("폴더를 새 탭으로 추가")
        self.add_tab_button.setAccessibleName("폴더를 새 탭으로 추가")
        self.add_tab_button.clicked.connect(self.choose_new_tab)
        self.tabs.setCornerWidget(self.add_tab_button, Qt.TopRightCorner)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.tabBar().setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._tab_context_menu)
        self.tabs.currentChanged.connect(lambda _: self.current_changed.emit())
        self._hidden_columns: set[int] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs)
        self.new_tab(path)

    @property
    def _tab(self) -> _Tab:
        return self.tabs.currentWidget()

    @property
    def view(self) -> QTreeView:
        return self._tab.view

    @property
    def model(self) -> QFileSystemModel:
        return self._tab.model

    @property
    def drive_box(self) -> QComboBox:
        return self._tab.drive_box

    @property
    def path_bar(self) -> QLineEdit:
        return self._tab.path_bar

    @property
    def status_bar(self) -> QLabel:
        return self._tab.status_bar

    def new_tab(self, path: str | None = None) -> None:
        prev = self._tab if self.tabs.count() else None
        path = path or (prev.current_path() if prev else str(Path.home()))
        tab = _Tab(path, show_hidden=prev.show_hidden if prev else False)
        if prev is not None:
            hdr = prev.view.header()
            tab.view.sortByColumn(hdr.sortIndicatorSection(), hdr.sortIndicatorOrder())
        tab.path_changed = lambda p, t=tab: self._tab_path_changed(t, p)
        tab.set_hidden_columns(self._hidden_columns)
        tab.file_activated = self.file_activated.emit
        tab.context_requested = self.context_requested.emit
        tab.files_dropped = self.files_dropped.emit
        tab.dismiss_preview = lambda: self.dismiss_preview() if self.dismiss_preview else False
        tab.preview_requested = self.preview_requested.emit
        tab.current_changed = self.current_changed.emit
        self.tabs.setCurrentIndex(self.tabs.addTab(tab, _title(path)))
        tab.view.setFocus()

    def _tab_path_changed(self, tab: _Tab, path: str) -> None:
        tab.tab_title = _title(path)
        self._refresh_tab_title(tab)
        self.current_changed.emit()

    def _refresh_tab_title(self, tab: _Tab) -> None:
        index = self.tabs.indexOf(tab)
        if index >= 0:
            self.tabs.setTabText(index, ("🔒 " if tab.locked else "") + tab.tab_title)
            self.tabs.setTabToolTip(index, "잠긴 탭" if tab.locked else "")

    def set_tab_locked(self, index: int, locked: bool) -> None:
        tab = self.tabs.widget(index)
        if tab is None:
            return
        tab.locked = bool(locked)
        self._refresh_tab_title(tab)

    def toggle_tab_lock(self, index: int | None = None) -> None:
        index = self.tabs.currentIndex() if index is None else index
        tab = self.tabs.widget(index)
        if tab is not None:
            self.set_tab_locked(index, not tab.locked)

    def _tab_context_menu(self, pos) -> None:
        bar = self.tabs.tabBar()
        index = bar.tabAt(pos)
        tab = self.tabs.widget(index)
        if tab is None:
            return
        menu = QMenu(self)
        action = menu.addAction("탭 잠금 해제" if tab.locked else "탭 잠금")
        action.triggered.connect(lambda: self.toggle_tab_lock(index))
        menu.exec(bar.mapToGlobal(pos))

    def choose_new_tab(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "새 탭에 열 폴더 선택", self.current_path())
        if path:
            self.new_tab(path)

    def to_state(self) -> dict:
        return {
            "active": self.tabs.currentIndex(),
            "tabs": [self.tabs.widget(i).to_state() for i in range(self.tabs.count())],
        }

    def restore_state(self, state: dict) -> None:
        tabs = state.get("tabs") or []
        if not tabs:
            return
        for i, ts in enumerate(tabs):
            if i == 0:
                self.tabs.widget(0).restore_state(ts)
            else:
                path = ts.get("path", "")
                self.new_tab(path if path and Path(path).is_dir() else None)
                self.tabs.widget(self.tabs.count() - 1).restore_state(ts)
            self._refresh_tab_title(self.tabs.widget(i))
        active = int(state.get("active", 0))
        if 0 <= active < self.tabs.count():
            self.tabs.setCurrentIndex(active)

    def close_tab(self, index: int | None = None) -> None:
        if self.tabs.count() <= 1:
            return  # keep at least one tab
        index = self.tabs.currentIndex() if index is None else index
        tab = self.tabs.widget(index)
        if tab is None or tab.locked:
            return
        self._remove_tab(index)

    def _remove_tab(self, index: int) -> None:
        tab = self.tabs.widget(index)
        tab._stop_size_worker(wait_ms=1000)
        if tab.remote is not None:
            tab.remote.close()
        tab.deleteLater()
        self.tabs.removeTab(index)

    def stop_workers(self, wait_ms: int = 2000) -> None:
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if tab is not None:
                tab._stop_size_worker(wait_ms=wait_ms)

    def replace_state(self, state: dict) -> None:
        """Replace the panel's tabs explicitly, including tabs protected from ordinary closure."""
        self.new_tab()
        while self.tabs.count() > 1:
            self._remove_tab(0)
        self.restore_state(state)

    def set_path(self, path: str, target_cursor: str | None = None) -> None:
        self._tab.set_path(path, target_cursor=target_cursor)

    def go_back(self) -> bool:
        return self._tab.go_history(-1)

    def go_forward(self) -> bool:
        return self._tab.go_history(1)

    @property
    def filter_text(self) -> str:
        return self._tab.filter_text

    def show_filter(self) -> None:
        self._tab.show_filter()

    def set_filter(self, pattern: str) -> None:
        self._tab.set_filter(pattern)

    def clear_filter(self) -> None:
        self._tab.clear_filter()

    def select_pattern(self, pattern: str, select: bool = True) -> int:
        return self._tab.select_pattern(pattern, select)

    def select_names(self, names) -> int:
        return self._tab.select_names(names)

    def invert_selection(self) -> None:
        self._tab.invert_selection()

    @property
    def show_hidden(self) -> bool:
        return self._tab.show_hidden

    def set_show_hidden(self, show: bool) -> None:
        self._tab.set_show_hidden(show)

    def toggle_hidden(self) -> bool:
        return self._tab.toggle_hidden()

    @property
    def in_archive(self) -> bool:
        return self._tab.in_archive

    @property
    def archive(self) -> Path | None:
        return self._tab.archive

    def archive_selection(self) -> list[str]:
        return self._tab.archive_selection()

    @property
    def in_remote(self) -> bool:
        return self._tab.in_remote

    @property
    def remote(self) -> FtpClient | SftpClient | None:
        return self._tab.remote

    @property
    def remote_path(self) -> str:
        return self._tab.remote_path

    def remote_selection(self) -> list[str]:
        return self._tab.remote_selection()

    def connect_remote(self, client: FtpClient | SftpClient, path: str = "/") -> None:
        self._tab.open_remote(client, path)

    def current_path(self) -> str:
        return self._tab.current_path()

    def selection_labels(self) -> list[str]:
        return self._tab.selection_labels()

    def current_local_path(self) -> Path | None:
        return self._tab.current_local_path()

    def set_hidden_columns(self, hidden: set[int]) -> None:
        self._hidden_columns = set(hidden)
        for i in range(self.tabs.count()):
            self.tabs.widget(i).set_hidden_columns(hidden)

    @property
    def flat(self) -> bool:
        return self._tab.flat

    def toggle_flat(self) -> bool:
        return self._tab.toggle_flat()

    def show_search_results(self, paths: list[Path], pattern: str, root: Path) -> None:
        self._tab.show_search_results(paths, pattern, root)

    def refresh_flat(self) -> None:
        """Re-read flat views (they are snapshots; the local model refreshes itself)."""
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if tab.flat:
                if tab._search_params is not None:
                    paths, pattern, root = tab._search_params
                    existing = [p for p in paths if p.exists() or p.is_symlink()]
                    tab.show_search_results(existing, pattern, root)
                else:
                    tab.show_flat()

    def selected_paths(self) -> list[Path]:
        return self._tab.selected_paths()


def _title(path: str) -> str:
    return Path(path).name or path
