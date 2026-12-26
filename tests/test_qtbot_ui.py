"""Qt event-loop tests powered by pytest-qt (`qtbot`)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import _names
from PySide6.QtCore import Qt

from commander.rename_dialog import RenameDialog
from commander.workers import DirSizeWorker


def test_dir_size_worker_emits_exact_bytes_with_qtbot(tmp_path, qtbot):
    folder = tmp_path / "payload_dir"
    (folder / "nested").mkdir(parents=True)
    (folder / "nested" / "data.bin").write_bytes(b"a" * 2048)

    worker = DirSizeWorker(tmp_path)
    with qtbot.waitSignal(worker.sized, timeout=3000) as blocker:
        worker.start()

    assert blocker.args == [str(folder), 2048]
    assert worker.wait(2000)


def test_mainwindow_quick_filter_via_qtbot_keys(window, qtbot):
    _app, win, source, _destination = window
    (source / "alpha.txt").write_text("a", encoding="utf-8")
    (source / "beta.log").write_text("b", encoding="utf-8")
    panel = win.panels[0]

    qtbot.waitUntil(lambda: {"alpha.txt", "beta.log"} <= _names(panel), timeout=3000)
    panel._tab.filter_bar.show()
    panel._tab.filter_bar.setFocus()
    qtbot.keyClicks(panel._tab.filter_bar, "*.log")

    qtbot.waitUntil(lambda: _names(panel) == {"..", "beta.log"}, timeout=3000)
    qtbot.keyClick(panel._tab.filter_bar, Qt.Key_Escape)
    qtbot.waitUntil(lambda: {"alpha.txt", "beta.log"} <= _names(panel), timeout=3000)


def test_rename_dialog_live_preview_via_qtbot(tmp_path, qtbot):
    first = tmp_path / "one.md"
    second = tmp_path / "two.md"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")

    dlg = RenameDialog([first, second])
    qtbot.addWidget(dlg)
    dlg.show()

    qtbot.keyClicks(dlg.find_input, "one")
    qtbot.keyClicks(dlg.replace, "uno")

    qtbot.waitUntil(lambda: [dst.name for _src, dst in dlg.pairs] == ["uno.md"], timeout=2000)
    assert dlg.preview.topLevelItem(0).text(1) == "uno.md"
