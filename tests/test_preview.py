import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage, QPainter, QPdfWriter
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import QApplication
from test_smoke import _names, _select_file, _setup, _wait

from commander import preview
from commander.preview_widget import PreviewWidget
from commander.viewer import ViewerDialog


def test_detect_encoding_and_hex_lines():
    assert preview.detect_encoding(b"plain ascii") == "utf-8-sig"
    assert preview.detect_encoding("한글".encode()[:-1]) == "utf-8-sig"  # cut mid-character
    assert preview.detect_encoding("한글 텍스트".encode("cp949")) == "cp949"
    assert preview.detect_encoding("a".encode("utf-16")) == "utf-16"
    assert preview.detect_encoding(b"\x7fELF\0\0") is None
    assert preview.detect_encoding(b"") == "utf-8-sig"
    dump = preview.hex_lines(bytes(range(18)), offset=0x10)
    assert dump.split("\n") == [
        "00000010  00 01 02 03 04 05 06 07  08 09 0a 0b 0c 0d 0e 0f  |................|",
        "00000020  10 11                                             |..|",
    ]
    assert preview.hex_lines(b"Hi!") == "00000000  48 69 21                                          |Hi!|"


def test_text_reader_never_splits_characters(tmp_path):
    f = tmp_path / "k.txt"
    text = "가나다라마바사" * 50
    f.write_text(text, encoding="utf-8")
    reader = preview.TextReader(f, "utf-8-sig")
    parts = []
    while not reader.eof:
        parts.append(reader.read(7))  # 7 bytes never lands on a 3-byte boundary twice running
    assert "".join(parts) == text and "\ufffd" not in "".join(parts)


def test_text_reader_translates_crlf_even_across_pieces(tmp_path):
    f = tmp_path / "win.txt"
    f.write_bytes(b"one\r\ntwo\r\nthree\rfour\n")
    for size in (1, 4, 5, 100):  # 4 and 5 cut right through a CR LF pair
        reader = preview.TextReader(f, "utf-8-sig")
        parts = []
        while not reader.eof:
            parts.append(reader.read(size))
        assert "".join(parts) == "one\ntwo\nthree\nfour\n", size


def test_large_text_is_paged(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(preview, "TEXT_CHUNK", 1000)
    monkeypatch.setattr(preview.TextReader.read, "__defaults__", (1000,))
    f = tmp_path / "big.log"
    f.write_text("".join(f"line {i}\n" for i in range(2000)))
    w = PreviewWidget()
    w.show_path(f)
    assert w.mode == "text" and "텍스트" in w.header.text() and "big.log" in w.header.text()
    first = w.text.document().blockCount()
    assert first < 500  # only the first piece is loaded
    assert w.load_more() and w.text.document().blockCount() > first
    while w.load_more():
        pass
    assert w.text.toPlainText() == f.read_text()
    assert not w.load_more()


def test_binary_hex_and_toggle(tmp_path):
    QApplication.instance() or QApplication([])
    f = tmp_path / "data.bin"
    f.write_bytes(bytes(range(256)) * 2)
    t = tmp_path / "t.txt"
    t.write_text("hello")
    w = PreviewWidget()
    w.show_path(f)
    assert w.mode == "hex"
    lines = w.text.toPlainText().split("\n")
    assert len(lines) == 32 and lines[0].startswith("00000000  00 01 02") and lines[-1].startswith("000001f0")
    w.show_path(t)
    assert w.mode == "text" and w.text.toPlainText() == "hello"
    w.toggle_hex()
    assert w.mode == "hex" and w.text.toPlainText().startswith("00000000  68 65 6c 6c 6f")
    w.toggle_hex()
    assert w.mode == "text"
    w.show_path(tmp_path)
    assert w.mode == "info" and "항목 2개" in w.info.text()
    w.show_path(tmp_path / "missing")
    assert w.mode == "info" and "FileNotFoundError" in w.info.text()
    w.toggle_hex()  # nothing to toggle
    assert w.mode == "info"


def test_image_preview_and_fake_image_falls_back(tmp_path):
    QApplication.instance() or QApplication([])
    img = QImage(40, 20, QImage.Format_RGB32)
    img.fill(QColor("red"))
    png = tmp_path / "pic.png"
    assert img.save(str(png))
    fake = tmp_path / "fake.png"
    fake.write_text("not really an image")
    w = PreviewWidget()
    w.resize(400, 300)
    w.show_path(png)
    assert w.mode == "image" and "40×20" in w.header.text() and not w.image.pixmap().isNull()
    w.toggle_hex()
    assert w.mode == "hex" and w.text.toPlainText().startswith("00000000  89 50 4e 47")
    w.show_path(fake)
    assert w.mode == "text" and w.text.toPlainText() == "not really an image"


def test_pdf_preview_pages_zoom_invalid_and_close(tmp_path):
    QApplication.instance() or QApplication([])
    path = tmp_path / "pages.pdf"
    writer = QPdfWriter(str(path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "first")
    assert writer.newPage()
    painter.drawText(100, 100, "second")
    painter.end()
    del writer
    w = PreviewWidget()
    w.resize(600, 500)
    w.show()
    assert w.pdf_document is None  # ordinary previews do not create Qt PDF objects
    w.show_path(path)
    assert w.mode == "pdf" and w.pdf_document.pageCount() == 2
    assert w.pdf_page.text() == "1 / 2" and not w.pdf_previous.isEnabled()
    w.pdf_next.click()
    assert w.pdf_page.text() == "2 / 2" and not w.pdf_next.isEnabled()
    w.pdf_previous.click()
    assert w.pdf_page.text() == "1 / 2"
    w.pdf_zoom_in.click()
    assert w.pdf.zoomMode() == QPdfView.ZoomMode.Custom
    enlarged = w.pdf.zoomFactor()
    w.pdf_zoom_out.click()
    assert w.pdf.zoomFactor() < enlarged
    w.pdf_fit.click()
    assert w.pdf.zoomMode() == QPdfView.ZoomMode.FitInView
    w.toggle_hex()
    assert w.mode == "hex" and w.pdf_document.pageCount() == 0
    w.toggle_hex()
    assert w.mode == "pdf"
    w.show_message("")
    assert w.pdf_document.pageCount() == 0
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    w.show_path(broken)
    assert w.mode == "info" and "PDF를 열 수 없습니다" in w.info.text()


def test_open_pdf_widget_can_be_destroyed(tmp_path):
    # A PDF document closing after its view has begun destruction can crash Qt.
    # Isolate this regression in a subprocess so a crash is reported as a failure.
    code = """
import sys
import shiboken6
from pathlib import Path
from PySide6.QtGui import QPainter, QPdfWriter
from PySide6.QtWidgets import QApplication
from commander.preview_widget import PreviewWidget
app = QApplication([])
writer = QPdfWriter(sys.argv[1])
painter = QPainter(writer)
painter.drawText(100, 100, 'page')
painter.end()
del writer
widget = PreviewWidget()
widget.show_path(Path(sys.argv[1]))
assert widget.mode == 'pdf'
shiboken6.delete(widget)
app.processEvents()
"""
    result = subprocess.run([sys.executable, "-c", code, str(tmp_path / "page.pdf")],
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr


def test_space_preview_opens_pdf_and_closes_document(tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, win, folder, _ = _setup(tmp_path, monkeypatch)
    pdf = folder / "pages.pdf"
    writer = QPdfWriter(str(pdf))
    painter = QPainter(writer)
    painter.drawText(100, 100, "page")
    painter.end()
    del writer
    panel = win.panels[0]
    _wait(lambda: "pages.pdf" in _names(panel))
    row = next(i for i in panel._tab._name_rows() if i.data() == "pages.pdf")
    panel.view.setCurrentIndex(row)
    QTest.keyClick(panel.view, Qt.Key_Space)
    assert win._space_preview.preview.mode == "pdf"
    assert win._space_preview.preview.path == pdf
    QTest.keyClick(panel.view, Qt.Key_Escape)
    assert win._space_preview.preview.pdf_document.pageCount() == 0
    win.close()
    app.processEvents()


@pytest.mark.parametrize("dimensions", [(250, 200), (1600, 1200)])
def test_pdf_zoom_starts_from_fitted_page_size(tmp_path, dimensions):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "page.pdf"
    writer = QPdfWriter(str(path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "page")
    painter.end()
    del writer
    w = PreviewWidget()
    w.resize(*dimensions)
    w.show()
    w.show_path(path)
    app.processEvents()
    size = w.pdf_document.pagePointSize(0)
    area = w.pdf.viewport().size()
    margins = w.pdf.documentMargins()
    fitted = min((area.width() - margins.left() - margins.right()) / size.width(),
                 (area.height() - margins.top() - margins.bottom()) / size.height())
    w.pdf_zoom_out.click()
    assert w.pdf.zoomFactor() == pytest.approx(fitted / 1.25)
    w.pdf_fit.click()
    w.pdf_zoom_in.click()
    assert w.pdf.zoomFactor() == pytest.approx(fitted * 1.25)
    w.close()


def test_viewer_dialog_uses_preview_and_f3_toggles_hex(tmp_path):
    QApplication.instance() or QApplication([])
    f = tmp_path / "a.txt"
    f.write_text("abc")
    dlg = ViewerDialog(f, edit=False)
    assert dlg.editor.isReadOnly() and dlg.editor.toPlainText() == "abc"
    dlg.preview.toggle_hex()
    assert dlg.preview.mode == "hex"
    dlg.done(0)
    assert dlg.preview.path is None  # file handle released


def test_quick_view_replaces_inactive_panel(tmp_path, monkeypatch):
    import zipfile

    _app, win, a, _b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    (a / "other.bin").write_bytes(b"\0\1\2")
    with zipfile.ZipFile(a / "z.zip", "w") as z:
        z.writestr("in.txt", "hi")
    left, right = win.panels
    _wait(lambda: {"other.bin", "z.zip"} <= _names(left))
    sizes = win.splitter.sizes()
    _select_file(win)

    assert win.actions_by_name["quick_view"].shortcut().toString() in ("Ctrl+Q", "Meta+Q")
    assert win.toggle_quick_view() is True
    assert win.actions_by_name["quick_view"].isChecked()
    assert win.splitter.count() == 2 and win.splitter.widget(1) is win.quick
    assert right.isHidden() and not win.quick.isHidden()
    assert win.splitter.sizes() == sizes
    assert win.quick.mode == "text" and win.quick.text.toPlainText() == "x"

    left.select_names({"other.bin"})
    row = next(i for i in left._tab._name_rows() if i.data() == "other.bin")
    left.view.setCurrentIndex(row)  # moving the cursor refreshes the preview (debounced)
    _wait(lambda: win.quick.mode == "hex")
    win.switch_panel()  # no hidden panel to switch to
    assert win._active == 0

    left.set_path(str(a / "z.zip"))
    win._update_quick()
    assert win.quick.mode == "info" and "미리 볼 수 없습니다" in win.quick.info.text()
    win.save_state()  # still two panel sizes while Quick View is on

    assert win.toggle_quick_view() is False
    assert not win.actions_by_name["quick_view"].isChecked()
    assert win.splitter.widget(1) is right and not right.isHidden() and win.quick.isHidden()
    assert win.splitter.sizes() == sizes and win.quick.path is None


def test_flat_view_lists_subtree_and_keeps_file_operations(tmp_path, monkeypatch):
    import os

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtTest import QTest
    from test_smoke import _idle

    _app, win, a, b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    (a / "sub" / "deep").mkdir(parents=True)
    (a / "sub" / "one.txt").write_text("1")
    (a / "sub" / "deep" / "two.log").write_text("22")
    (a / ".git").mkdir()
    (a / ".git" / "config").write_text("hidden")
    left = win.panels[0]

    def rows():
        m = left.view.model()
        return [m.index(r, 0).data() for r in range(m.rowCount())]

    win.actions_by_name["flat"].trigger()
    j = os.path.join
    assert left.flat and rows() == ["..", "f.txt", j("sub", "one.txt"), j("sub", "deep", "two.log")]
    assert win.actions_by_name["flat"].isChecked()
    win.active_index = lambda: 1
    win.menus["탐색"].aboutToShow.emit()
    assert not win.actions_by_name["flat"].isChecked()
    win.active_index = lambda: 0
    win.menus["탐색"].aboutToShow.emit()
    assert win.actions_by_name["flat"].isChecked()
    assert left.current_path() == str(a) and "평면 보기" in left.path_bar.text()
    assert left.status_bar.text().startswith("0 / 3개 선택 (0 B / 4 B) [")
    assert not left.in_archive and not left.in_remote

    left.set_filter("*.log")  # the quick filter works on the flat listing too
    assert rows() == ["..", j("sub", "deep", "two.log")]
    left.clear_filter()
    win.toggle_hidden()
    assert j(".git", "config") in rows()
    win.toggle_hidden()
    assert j(".git", "config") not in rows()

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    left.select_names({j("sub", "one.txt")})
    left.view.setCurrentIndex(left.view.selectionModel().selectedRows(0)[0])
    assert left.current_local_path() == a / "sub" / "one.txt"
    QTest.keyClick(left.view, Qt.Key_Return)
    assert [Path(x) for x in opened] == [a / "sub" / "one.txt"]

    left.select_names({j("sub", "one.txt"), j("sub", "deep", "two.log")})
    assert left.selected_paths() == [a / "sub" / "one.txt", a / "sub" / "deep" / "two.log"]
    win.transfer(move=True)  # F6 on a flat selection moves the real files
    _idle(win)
    assert (b / "one.txt").read_text() == "1" and (b / "two.log").read_text() == "22"
    assert rows() == ["..", "f.txt"]  # the snapshot is refreshed when the job ends

    QTest.keyClick(left.view, Qt.Key_Backspace)  # leaves the flat view, stays in the folder
    assert not left.flat and left.current_path() == str(a)
    _wait(lambda: "sub" in _names(left))
    left.toggle_flat()
    left.set_path(str(a / "sub"))  # navigating also leaves it
    assert not left.flat and left.current_path() == str(a / "sub")


def test_flat_view_limit_and_refused_in_archives(tmp_path, monkeypatch):
    import zipfile

    from PySide6.QtWidgets import QMessageBox

    from commander import panel as panel_mod

    _app, win, a, _b = _setup(tmp_path, monkeypatch)
    win.active_index = lambda: 0
    for i in range(5):
        (a / f"n{i}.txt").write_text("x")
    monkeypatch.setattr(panel_mod, "FLAT_LIMIT", 3)
    left = win.panels[0]
    left.toggle_flat()
    assert left.view.model().rowCount() == 4 and "처음 3개만" in left.path_bar.text()
    left.toggle_flat()
    assert not left.flat

    with zipfile.ZipFile(a / "z.zip", "w") as z:
        z.writestr("in.txt", "hi")
    left.set_path(str(a / "z.zip"))
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args[2]))
    win.actions_by_name["flat"].trigger()
    assert len(errors) == 1 and left.in_archive and not left.flat
    assert not win.actions_by_name["flat"].isChecked()
