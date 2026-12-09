import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from commander import __version__
from commander.app import MainWindow


def test_window_has_two_panels(tmp_path, monkeypatch):
    from commander import panel as panel_mod

    app = QApplication.instance() or QApplication([])
    d1, d2 = tmp_path / "d1", tmp_path / "d2"
    d1.mkdir()
    d2.mkdir()
    monkeypatch.setattr(panel_mod, "list_drives", lambda: [str(d1), str(d2)])
    win = MainWindow()
    win.panels[0].set_path(str(d1))
    assert len(win.panels) == 2
    assert win.windowTitle() == f"commander v{__version__}"
    assert not win.windowIcon().isNull()
    assert win.panels[0].current_path() == str(d1)
    # Selecting another drive from the QComboBox switches the panel path
    idx = win.panels[0].drive_box.findText(str(d2))
    assert idx >= 0
    win.panels[0].drive_box.setCurrentIndex(idx)
    assert win.panels[0].current_path() == str(d2)
    app.processEvents()


def _names(panel):
    root = panel.view.rootIndex()
    return {panel.model.fileName(panel.model.index(r, 0, root))
            for r in range(panel.model.rowCount(root))}


def _wait(cond, timeout_ms=3000):
    """QFileSystemModel loads asynchronously; poll until cond() holds."""
    from PySide6.QtTest import QTest

    waited = 0
    while not cond() and waited < timeout_ms:
        QTest.qWait(10)
        waited += 10
    assert cond(), "timed out waiting for model"


def _idle(win):
    _wait(lambda: not win.busy())


def _setup(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox

    app = QApplication.instance() or QApplication([])
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "f.txt").write_text("x")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "critical", lambda *_: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: None)
    monkeypatch.setattr(MainWindow, "_ask_conflict", lambda *_: ("overwrite", True))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("newdir", True))
    win = MainWindow()
    win.show()
    win.panels[0].set_path(str(a))
    win.panels[1].set_path(str(b))
    _wait(lambda: "f.txt" in _names(win.panels[0]))
    win.panels[0].view.setFocus()
    return app, win, a, b


def _select_file(win):
    p = win.panels[0]
    for r in range(p.model.rowCount(p.view.rootIndex())):
        idx = p.model.index(r, 0, p.view.rootIndex())
        if p.model.fileName(idx) == "f.txt":
            p.view.setCurrentIndex(idx)
            return
    raise AssertionError("f.txt not listed")


def test_f5_f6_f7_f8(tmp_path, monkeypatch):
    _app, win, a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0  # offscreen focus is unreliable
    _select_file(win)
    assert [p.name for p in win.panels[0].selected_paths()] == ["f.txt"]

    win.transfer(move=False)
    _idle(win)
    assert (b / "f.txt").exists() and (a / "f.txt").exists()

    win.make_dir()
    assert (a / "newdir").is_dir()
    _wait(lambda: "newdir" in _names(win.panels[0]))

    win.transfer(move=True)  # f.txt exists in b -> overwrite prompt auto-yes
    _idle(win)
    assert not (a / "f.txt").exists() and (b / "f.txt").exists()

    _wait(lambda: "f.txt" not in _names(win.panels[0]))
    win.panels[0].view.selectAll()
    win.delete()
    _idle(win)
    assert list(a.iterdir()) == []


def test_tabs_are_independent(tmp_path):
    app = QApplication.instance() or QApplication([])
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    panel = MainWindow().panels[0]
    panel.set_path(str(a))
    panel.new_tab()
    assert panel.tabs.count() == 2 and panel.current_path() == str(a)
    panel.set_path(str(b))
    assert panel.tabs.tabText(1) == "b"
    panel.tabs.setCurrentIndex(0)
    assert panel.current_path() == str(a)
    panel.close_tab(1)
    panel.close_tab(0)  # last tab is kept
    assert panel.tabs.count() == 1
    app.processEvents()


def test_path_bar_click_ancestor_and_edit(tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    app = QApplication.instance() or QApplication([])
    ancestor = tmp_path / "parent folder"
    child = ancestor / "자식"
    child.mkdir(parents=True)
    win = MainWindow()
    win.show()
    panel = win.panels[0]
    panel.set_path(str(child))
    panel.view.setFocus()
    app.processEvents()
    bar = panel.path_bar
    bar.setCursorPosition(len(str(ancestor)) - 3)
    point = bar.cursorRect().center() + QPoint(1, 0)
    QTest.mouseClick(bar, Qt.LeftButton, pos=point)
    assert panel.current_path() == str(ancestor)
    assert panel.go_back() and panel.current_path() == str(child)

    bar.setFocus()
    bar.selectAll()
    QTest.keyClicks(bar, str(tmp_path))
    QTest.keyClick(bar, Qt.Key_Return)
    assert panel.current_path() == str(tmp_path)
    win.close()


def test_keyboard_navigation(tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app = QApplication.instance() or QApplication([])
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "inner.txt").write_bytes(b"abcd")
    (tmp_path / "x.txt").write_text("x")
    panel = MainWindow().panels[0]
    panel.set_path(str(tmp_path))
    _wait(lambda: {"sub", "x.txt"} <= _names(panel))
    assert panel.model.index(0, 0, panel.view.rootIndex()).data() == ".."
    panel.view.sortByColumn(0, Qt.DescendingOrder)
    assert panel.model.index(0, 0, panel.view.rootIndex()).data() == ".."
    panel.view.sortByColumn(0, Qt.AscendingOrder)

    def row(name):
        root = panel.view.rootIndex()
        return next(panel.model.index(r, 0, root) for r in range(panel.model.rowCount(root))
                    if panel.model.fileName(panel.model.index(r, 0, root)) == name)

    # Background DirSizeWorker automatically populates folder size without pressing Space
    _wait(lambda: panel.model.index(row("sub").row(), 1, panel.view.rootIndex()).data() == "4 B")
    assert panel.status_bar.text().startswith("0 / 2개 선택 (0 B / 5 B) [")

    panel.view.setCurrentIndex(row("sub"))
    QTest.keyClick(panel.view, Qt.Key_Return)
    assert panel.current_path() == str(sub)
    QTest.keyClick(panel.view, Qt.Key_Backspace)
    assert panel.current_path() == str(tmp_path)

    _wait(lambda: {"sub", "x.txt"} <= _names(panel))
    _wait(lambda: panel.model.index(row("sub").row(), 1, panel.view.rootIndex()).data() == "4 B")
    panel.view.setCurrentIndex(row("x.txt"))
    panel.view.clearSelection()  # setCurrentIndex selects the row itself
    QTest.keyClick(panel.view, Qt.Key_Insert)
    assert [p.name for p in panel.selected_paths()] == ["x.txt"]
    assert panel.status_bar.text().startswith("1 / 2개 선택 (1 B / 5 B) [")
    panel.view.setCurrentIndex(row("x.txt"))
    QTest.keyClick(panel.view, Qt.Key_Insert)
    assert panel.selected_paths() == []
    assert panel.status_bar.text().startswith("0 / 2개 선택 (0 B / 5 B) [")
    app.processEvents()


def test_free_space_status_per_panel(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from commander import panel as panel_mod

    app = QApplication.instance() or QApplication([])
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()

    def disk_usage(path):
        if path == str(left):
            return SimpleNamespace(free=int(29.46 * 1024**3))
        if path == str(right):
            return SimpleNamespace(free=512 * 1024**2)
        raise OSError("unavailable")

    monkeypatch.setattr(panel_mod.shutil, "disk_usage", disk_usage)
    win = MainWindow()
    win.panels[0].set_path(str(left))
    win.panels[1].set_path(str(right))
    assert win.panels[0].status_bar.text().endswith("[29.46 GB 남음]")
    assert win.panels[1].status_bar.text().endswith("[512.00 MB 남음]")
    win.panels[0].set_path(str(tmp_path))
    assert "남음" not in win.panels[0].status_bar.text()
    win.close()
    app.processEvents()


def test_browse_and_extract_archive(tmp_path, monkeypatch):
    import zipfile

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _app, win, a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    with zipfile.ZipFile(a / "z.zip", "w") as z:
        z.writestr("d/in.txt", "hi")
    p = win.panels[0]
    _wait(lambda: "z.zip" in _names(p))

    def rows():
        m = p.view.model()
        root = p.view.rootIndex()
        return [m.index(r, 0, root).data() for r in range(m.rowCount(root))]

    def select(name):
        m = p.view.model()
        p.view.setCurrentIndex(m.index(rows().index(name), 0, p.view.rootIndex()))

    select("z.zip")
    QTest.keyClick(p.view, Qt.Key_Return)
    assert p.in_archive and rows() == ["..", "d"]
    assert p.tabs.tabText(0) == "z.zip"
    select("d")
    QTest.keyClick(p.view, Qt.Key_Return)
    assert rows() == ["..", "in.txt"]

    select("in.txt")
    win.transfer(move=False)  # extract into panel 1 (b)
    _idle(win)
    assert (b / "in.txt").read_text() == "hi"

    win.transfer(move=True)  # read-only: no change, error dialog is stubbed
    win.delete()
    assert (a / "z.zip").exists()

    QTest.keyClick(p.view, Qt.Key_Backspace)
    assert rows() == ["..", "d"]
    QTest.keyClick(p.view, Qt.Key_Backspace)
    assert not p.in_archive and p.current_path() == str(a)
    _wait(lambda: "z.zip" in _names(p))


def test_search_dialog_navigates(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from commander.search_dialog import SearchDialog

    _app, win, _a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    (b / "deep").mkdir()
    (b / "deep" / "target.log").write_text("x")
    win.panels[0].set_path(str(tmp_path))
    (b / "deep" / "other.log").write_text("the needle is here")
    answers = iter([("target", True), ("", True), ("*.log", True), ("NEEDLE", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: next(answers))
    expected = ["target.log"]

    def fake_exec(self):
        _wait(lambda: self.results.count() == 1 and self.worker.isFinished())
        assert self.results.item(0).text() == str(b / "deep" / expected[0])
        self._choose(self.results.item(0))

    monkeypatch.setattr(SearchDialog, "exec", fake_exec)
    win.search()  # by name only
    assert win.panels[0].current_path() == str(b / "deep")

    win.panels[0].set_path(str(tmp_path))
    expected[0] = "other.log"
    win.search()  # name mask + containing text (case-insensitive)
    assert win.panels[0].current_path() == str(b / "deep")


def test_search_feed_to_panel(tmp_path, monkeypatch):
    import os

    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QInputDialog

    from commander.search_dialog import SearchDialog

    _app, win, a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    (a / "sub").mkdir()
    (a / "sub" / "file1.txt").write_text("hello 1")
    (a / "sub" / "file2.txt").write_text("hello 2")
    (a / "other.log").write_text("log")
    win.panels[0].set_path(str(a))

    answers = iter([("*.txt", True), ("", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: next(answers))

    def fake_exec(self):
        _wait(lambda: self.results.count() == 3 and self.worker.isFinished())
        assert self.feed_btn.isEnabled()
        self.feed_btn.click()

    monkeypatch.setattr(SearchDialog, "exec", fake_exec)
    win.search()

    panel = win.panels[0]
    assert panel.flat
    assert "[검색 결과: *.txt (3개)]" in panel.path_bar.text()

    # Verify rows in panel model
    m = panel._tab.arch_model
    names = [m.item(r, 0).text() for r in range(m.rowCount())]
    rel1 = os.path.relpath(a / "sub" / "file1.txt", str(a))
    rel2 = os.path.relpath(a / "sub" / "file2.txt", str(a))
    assert names == ["..", "f.txt", rel1, rel2]

    # Select all search results (excluding "..") and copy to panel 1 (folder b)
    sm = panel.view.selectionModel()
    sm.clearSelection()
    for r in range(1, m.rowCount()):
        sm.select(m.index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    sel = panel.selected_paths()
    assert sel == [a / "f.txt", a / "sub" / "file1.txt", a / "sub" / "file2.txt"]

    # F5 Copy to other panel (b)
    win.transfer(move=False)
    _idle(win)
    assert (b / "f.txt").read_text() == "x"
    assert (b / "file1.txt").read_text() == "hello 1"
    assert (b / "file2.txt").read_text() == "hello 2"

    # Deleting a file and refreshing updates the search view
    (a / "sub" / "file1.txt").unlink()
    panel.refresh_flat()
    names_after = [m.item(r, 0).text() for r in range(m.rowCount())]
    assert names_after == ["..", "f.txt", rel2]

    # Leaving flat view via Backspace returns to folder a
    QTest.keyClick(panel.view, Qt.Key_Backspace)
    assert not panel.flat
    assert panel.current_path() == str(a)


def test_ftp_browse_download_upload(tmp_path, monkeypatch):
    import threading

    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import FTPServer
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QInputDialog

    _app, win, a, b = _setup(tmp_path, monkeypatch)
    root = tmp_path / "srv"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "r.txt").write_text("remote")
    auth = DummyAuthorizer()
    auth.add_user("u", "p", str(root), perm="elradfmwMT")
    srv = FTPServer(("127.0.0.1", 0), type("H", (FTPHandler,), {"authorizer": auth}))
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            srv.serve_forever(timeout=0.05, blocking=False)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    try:
        win.panels[0].set_path(str(a))
        win.panels[1].set_path(str(b))
        win.active_index = lambda: 1
        monkeypatch.setattr(QInputDialog, "getText",
                            lambda *_a, **_k: (f"ftp://u:p@127.0.0.1:{srv.address[1]}/", True))
        win.connect_ftp()
        p = win.panels[1]
        assert p.in_remote and p.remote_path == "/"

        def rows():
            m = p.view.model()
            return [m.item(r, 0).text() for r in range(m.rowCount())]

        assert rows() == ["..", "sub"]
        p._tab._open(p.view.model().index(1, 0))
        assert p.remote_path == "/sub" and rows() == ["..", "r.txt"]

        # download remote -> local panel 0
        win.active_index = lambda: 1
        flags = QItemSelectionModel.Select | QItemSelectionModel.Rows
        p.view.selectionModel().select(p.view.model().index(1, 0), flags)
        win.panels[0].set_path(str(a))
        win.transfer(move=False)
        _idle(win)
        assert (a / "r.txt").read_text() == "remote"

        # upload local f.txt -> remote /sub
        win.active_index = lambda: 0
        _wait(lambda: "f.txt" in _names(win.panels[0]))
        idx = win.panels[0].model.index(str(a / "f.txt"))
        win.panels[0].view.selectionModel().select(idx, flags)
        win.transfer(move=False)
        _idle(win)
        assert (root / "sub" / "f.txt").read_text() == "x"
        assert "f.txt" in rows()

        # Backspace goes up and stops at the root
        win.active_index = lambda: 1
        QTest.keyClick(p.view, Qt.Key_Backspace)
        assert p.remote_path == "/"
        QTest.keyClick(p.view, Qt.Key_Backspace)
        assert p.remote_path == "/" and p.in_remote
        p.set_path(str(b))
        assert not p.in_remote
    finally:
        stop.set()
        t.join(timeout=2)
        srv.close_all()


def test_session_state_persisted_across_restarts(tmp_path):
    from PySide6.QtCore import QItemSelectionModel, Qt

    app = QApplication.instance() or QApplication([])
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for d in (a, b, c):
        d.mkdir()
    (a / "small.txt").write_bytes(b"1")
    (a / "large.txt").write_bytes(b"12345")
    state_file = tmp_path / "state.json"

    win1 = MainWindow(state_file=state_file)
    win1.resize(960, 540)
    win1.splitter.setSizes([350, 610])
    p0 = win1.panels[0]
    p0.set_path(str(a))
    _wait(lambda: {"small.txt", "large.txt"} <= _names(p0))
    p0.view.sortByColumn(1, Qt.DescendingOrder)  # Size descending
    idx_large = p0.model.index(str(a / "large.txt"))
    idx_small = p0.model.index(str(a / "small.txt"))
    flags = QItemSelectionModel.Select | QItemSelectionModel.Rows
    p0.view.selectionModel().select(idx_small, flags)
    p0.view.selectionModel().setCurrentIndex(idx_large, QItemSelectionModel.NoUpdate)

    p0.new_tab(str(b))
    p0.tabs.setCurrentIndex(0)  # keep tab 0 active
    win1.panels[1].set_path(str(c))
    win1.close()

    assert state_file.is_file()
    win2 = MainWindow(state_file=state_file)
    r0 = win2.panels[0]
    assert win2.size().width() == 960 and win2.size().height() == 540
    assert r0.tabs.count() == 2
    assert r0.tabs.currentIndex() == 0
    assert r0.current_path() == str(a)
    assert win2.panels[1].current_path() == str(c)
    hdr = r0.view.header()
    assert hdr.sortIndicatorSection() == 1
    assert hdr.sortIndicatorOrder() == Qt.DescendingOrder

    _wait(lambda: {"small.txt", "large.txt"} <= _names(r0))
    root = r0.view.rootIndex()
    assert [r0.model.index(r, 0, root).data() for r in range(r0.model.rowCount(root))] == [
        "..", "large.txt", "small.txt"
    ]
    assert [p.name for p in r0.selected_paths()] == ["small.txt"]
    assert r0.view.currentIndex().siblingAtColumn(0).data() == "large.txt"
    app.processEvents()


def test_function_key_bar_buttons(tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    _app, win, a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    assert list(win.fn_buttons) == ["F2", "F3", "F4", "F5", "F6", "F7", "F8"]
    assert all(btn.focusPolicy() == Qt.NoFocus for btn in win.fn_buttons.values())

    _select_file(win)
    win.fn_buttons["F5"].click()
    _idle(win)
    assert (b / "f.txt").exists()

    win.fn_buttons["F7"].click()
    assert (a / "newdir").is_dir()


def test_toggle_hidden_files(tmp_path):
    import zipfile

    _app = QApplication.instance() or QApplication([])
    d = tmp_path / "dir"
    d.mkdir()
    (d / "visible.txt").write_bytes(b"12")
    (d / ".hidden.txt").write_bytes(b"345")
    with zipfile.ZipFile(d / "arc.zip", "w") as z:
        z.writestr("pub.txt", "a")
        z.writestr(".env", "secret")

    state_file = tmp_path / "state.json"
    win = MainWindow(state_file=state_file)
    win.active_index = lambda: 0
    p = win.panels[0]
    p.set_path(str(d))
    _wait(lambda: {"visible.txt", "arc.zip"} <= _names(p))
    assert not p.show_hidden
    assert ".hidden.txt" not in _names(p)
    action = win.actions_by_name["toggle_hidden"]
    win.menus["탐색"].aboutToShow.emit()
    assert action.isCheckable() and not action.isChecked()

    # Toggle hidden on (Ctrl+H / Ctrl+.)
    assert win.toggle_hidden() is True
    assert p.show_hidden
    assert action.isChecked()
    _wait(lambda: ".hidden.txt" in _names(p))
    assert p.model.index(0, 0, p.view.rootIndex()).data() == ".."

    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QStyleOptionViewItem

    def text_color(index):
        option = QStyleOptionViewItem()
        option.palette = p.view.palette()
        p.view.itemDelegate().initStyleOption(option, index)
        return option.palette.color(QPalette.Text)

    hidden = p.model.index(str(d / ".hidden.txt"))
    visible = p.model.index(str(d / "visible.txt"))
    assert text_color(hidden) == p.view.palette().color(QPalette.Disabled, QPalette.Text)
    assert text_color(visible) == p.view.palette().color(QPalette.Active, QPalette.Text)

    # New tab inherits show_hidden state
    p.new_tab()
    assert p.show_hidden is True
    p.close_tab()

    # Archive mode also respects show_hidden toggle
    p.set_path(str(d / "arc.zip"))
    assert p.in_archive

    def arch_rows():
        m = p.view.model()
        return [m.index(r, 0).data() for r in range(m.rowCount())]

    assert arch_rows() == ["..", ".env", "pub.txt"]
    assert text_color(p.view.model().index(1, 0)) == p.view.palette().color(
        QPalette.Disabled, QPalette.Text)
    assert win.toggle_hidden() is False
    assert arch_rows() == ["..", "pub.txt"]
    assert win.toggle_hidden() is True
    assert arch_rows() == ["..", ".env", "pub.txt"]

    # Persisted across restart
    p.set_path(str(d))
    win.close()
    win2 = MainWindow(state_file=state_file)
    assert win2.panels[0].show_hidden is True


def test_install_korean_qt_texts():
    from commander.app import _install_korean_qt_texts

    app = QApplication.instance() or QApplication([])
    # Should not raise
    _install_korean_qt_texts(app)

    app.processEvents()


def test_space_preview_tracks_cursor_and_closes(tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, win, folder, _ = _setup(tmp_path, monkeypatch)
    panel = win.panels[0]
    _select_file(win)
    panel.view.clearSelection()
    QTest.keyClick(panel.view, Qt.Key_Space)
    assert win._space_preview.isVisible()
    assert win._space_preview.preview.path == folder / "f.txt"
    assert not panel.selected_paths()
    QTest.keyClick(panel.view, Qt.Key_Escape)
    assert not win._space_preview.isVisible()
    assert win._space_preview.preview._reader is None
    win.close()
    app.processEvents()
