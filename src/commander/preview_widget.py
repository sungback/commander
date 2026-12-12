"""Preview of one file: paged text, hex dump or image. Used by F3 and Quick View."""
from pathlib import Path

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QFontDatabase, QImageReader, QPixmap, QTextCursor
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import ops, preview

_MAX_IMAGE_SIDE = 4096  # larger images are decoded scaled down


def image_suffixes() -> set[str]:
    return {"." + bytes(f).decode("ascii").lower() for f in QImageReader.supportedImageFormats()}


class PreviewWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.path: Path | None = None
        self.mode = "info"  # "text" | "hex" | "image" | "info"
        self._reader: preview.TextReader | preview.HexReader | None = None
        self._pixmap: QPixmap | None = None
        self._images = image_suffixes()
        self.header = QLabel()
        self.header.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(1, 1)
        self.info = QLabel()
        self.info.setAlignment(Qt.AlignCenter)
        self.info.setWordWrap(True)
        self.pdf_document: QPdfDocument | None = None
        self.stack = QStackedWidget()
        for w in (self.text, self.image, self.info):
            self.stack.addWidget(w)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.header)
        layout.addWidget(self.stack, 1)
        self.show_message("")

    def _init_pdf(self) -> None:
        self.pdf = QPdfView()
        self.pdf.setZoomMode(QPdfView.ZoomMode.FitInView)
        self.pdf_previous = QPushButton("이전 페이지")
        self.pdf_next = QPushButton("다음 페이지")
        self.pdf_page = QLabel()
        self.pdf_zoom_out = QPushButton("축소")
        self.pdf_zoom_in = QPushButton("확대")
        self.pdf_fit = QPushButton("맞춤")
        controls = QHBoxLayout()
        for widget in (self.pdf_previous, self.pdf_page, self.pdf_next,
                       self.pdf_zoom_out, self.pdf_zoom_in, self.pdf_fit):
            controls.addWidget(widget)
        controls.addStretch()
        self.pdf_container = QWidget()
        pdf_layout = QVBoxLayout(self.pdf_container)
        pdf_layout.setContentsMargins(0, 0, 0, 0)
        pdf_layout.addLayout(controls)
        pdf_layout.addWidget(self.pdf, 1)
        self.pdf_previous.clicked.connect(self._pdf_previous_page)
        self.pdf_next.clicked.connect(self._pdf_next_page)
        self.pdf_zoom_out.clicked.connect(self._pdf_zoom_out)
        self.pdf_zoom_in.clicked.connect(self._pdf_zoom_in)
        self.pdf_fit.clicked.connect(self._pdf_fit_page)
        self.pdf.pageNavigator().currentPageChanged.connect(self._pdf_page_changed)
        self.stack.addWidget(self.pdf_container)
        # Qt destroys children in creation order: the stack and view must be gone
        # before the document, whose destructor emits signals while closing.
        self.pdf_document = QPdfDocument(self)
        self.pdf.setDocument(self.pdf_document)

    def _close_reader(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        if self.pdf_document is not None:
            self.pdf_document.close()

    def show_message(self, text: str, title: str = "") -> None:
        self._close_reader()
        self.path, self.mode, self._pixmap = None, "info", None
        self.header.setText(title)
        self.info.setText(text)
        self.stack.setCurrentWidget(self.info)

    def show_path(self, path: Path, hex_mode: bool = False) -> None:
        """Preview a local file or folder; picks image / text / hex from its content."""
        path = Path(path)
        self._close_reader()
        self.path, self._pixmap = path, None
        try:
            if path.is_dir():
                self._show_folder(path)
            elif not hex_mode and path.suffix.lower() == ".pdf":
                self._show_pdf(path)
            elif not hex_mode and path.suffix.lower() in self._images and self._show_image(path):
                pass
            else:
                encoding = None if hex_mode else preview.sniff(path)
                self._show_content(path, encoding)
        except OSError as e:
            self.show_message(f"{type(e).__name__}: {e}", path.name)
            self.path = path

    def toggle_hex(self) -> None:
        """Switch a file between its natural view (text / image) and the hex dump."""
        if self.path is not None and self.path.is_file():
            self.show_path(self.path, hex_mode=self.mode != "hex")

    def _title(self, path: Path, what: str) -> None:
        self.header.setText(f"{path.name} — {ops.format_size(path.stat().st_size)} — {what}")

    def _show_folder(self, path: Path) -> None:
        count = sum(1 for _ in path.iterdir())
        size = ops.get_cached_size(path)
        extra = f"\n{ops.format_size(size)}" if size is not None else ""
        self.mode = "info"
        self.header.setText(path.name)
        self.info.setText(f"폴더\n항목 {count}개{extra}")
        self.stack.setCurrentWidget(self.info)

    def _show_pdf(self, path: Path) -> None:
        if self.pdf_document is None:
            self._init_pdf()
        error = self.pdf_document.load(str(path))
        if error != QPdfDocument.Error.None_ or self.pdf_document.pageCount() == 0:
            self.show_message(f"PDF를 열 수 없습니다: {error.name}", path.name)
            self.path = path
            return
        self.mode = "pdf"
        self._title(path, "PDF")
        self.pdf.setZoomMode(QPdfView.ZoomMode.FitInView)
        self.stack.setCurrentWidget(self.pdf_container)
        self.pdf.pageNavigator().jump(0, QPointF(), 0)
        self._pdf_page_changed(0)

    def _pdf_page_changed(self, page: int) -> None:
        count = self.pdf_document.pageCount()
        self.pdf_page.setText(f"{page + 1} / {count}")
        self.pdf_previous.setEnabled(page > 0)
        self.pdf_next.setEnabled(0 <= page < count - 1)

    def _pdf_move(self, delta: int) -> None:
        nav = self.pdf.pageNavigator()
        page = nav.currentPage() + delta
        if 0 <= page < self.pdf_document.pageCount():
            nav.jump(page, QPointF(), 0)

    def _pdf_previous_page(self) -> None:
        self._pdf_move(-1)

    def _pdf_next_page(self) -> None:
        self._pdf_move(1)

    def _pdf_zoom_out(self) -> None:
        self._pdf_zoom(1 / 1.25)

    def _pdf_zoom_in(self) -> None:
        self._pdf_zoom(1.25)

    def _pdf_fit_page(self) -> None:
        self.pdf.setZoomMode(QPdfView.ZoomMode.FitInView)

    def _pdf_zoom(self, multiplier: float) -> None:
        factor = self.pdf.zoomFactor()
        if self.pdf.zoomMode() == QPdfView.ZoomMode.FitInView:
            size = self.pdf_document.pagePointSize(self.pdf.pageNavigator().currentPage())
            area = self.pdf.viewport().size()
            margins = self.pdf.documentMargins()
            width = max(1, area.width() - margins.left() - margins.right())
            height = max(1, area.height() - margins.top() - margins.bottom())
            if size.width() > 0 and size.height() > 0:
                factor = min(width / size.width(), height / size.height())
        factor = max(0.1, min(5.0, factor * multiplier))
        self.pdf.setZoomMode(QPdfView.ZoomMode.Custom)
        self.pdf.setZoomFactor(factor)

    def _show_image(self, path: Path) -> bool:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if not reader.canRead() or not size.isValid():
            return False
        if max(size.width(), size.height()) > _MAX_IMAGE_SIDE:
            reader.setScaledSize(size.scaled(QSize(_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE), Qt.KeepAspectRatio))
        img = reader.read()
        if img.isNull():
            return False
        self._pixmap = QPixmap.fromImage(img)
        self.mode = "image"
        self._title(path, f"이미지 {size.width()}×{size.height()}")
        self.stack.setCurrentWidget(self.image)
        self._fit_image()
        return True

    def _fit_image(self) -> None:
        if self._pixmap is None:
            return
        area = self.stack.size()
        pm = self._pixmap
        if pm.width() > area.width() or pm.height() > area.height():
            pm = pm.scaled(area, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.image.setPixmap(pm)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_image()

    def _show_content(self, path: Path, encoding: str | None) -> None:
        if encoding:
            self._reader = preview.TextReader(path, encoding)
            self.mode = "text"
            self.text.setFont(QFontDatabase.systemFont(QFontDatabase.GeneralFont))
            self._title(path, f"텍스트 ({encoding})")
        else:
            self._reader = preview.HexReader(path)
            self.mode = "hex"
            self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
            self._title(path, "hex")
        self.text.clear()
        self.stack.setCurrentWidget(self.text)
        self.load_more()

    def load_more(self) -> bool:
        """Append the next piece of the file; False once everything is shown."""
        reader = self._reader
        if reader is None or reader.eof:
            return False
        chunk = reader.read()
        if not chunk:
            return False
        bar = self.text.verticalScrollBar()
        pos = bar.value()
        cursor = QTextCursor(self.text.document())
        cursor.movePosition(QTextCursor.End)
        if self.mode == "hex" and not self.text.document().isEmpty():
            cursor.insertText("\n")
        cursor.insertText(chunk)
        bar.setValue(pos)
        return True

    def _on_scroll(self, value: int) -> None:
        bar = self.text.verticalScrollBar()
        if value >= bar.maximum() - bar.pageStep():
            self.load_more()
