"""Structural and contract tests enforcing CLAUDE.md architectural invariants."""
import ast
import os
import re
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from commander import __version__, ops
from commander.app import MainWindow
from commander.app import main as app_main
from commander.remote import RemoteEntry

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src" / "commander"

UI_MODULES = {
    "app.py",
    "bootstrap.py",
    "dialogs.py",
    "diff_dialog.py",
    "duplicates_dialog.py",
    "file_actions.py",
    "job_history.py",
    "panel.py",
    "preview_widget.py",
    "properties_dialog.py",
    "queue_panel.py",
    "rename_dialog.py",
    "search_dialog.py",
    "settings_dialog.py",
    "sync_dialog.py",
    "theme.py",
    "update_actions.py",
    "viewer.py",
    "workers.py",
    "workspace_dialog.py",
}


def _qt_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PySide6"):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("PySide6"):
            found.add(node.module)
    return found


def test_ui_independent_modules_do_not_import_qt_widgets():
    for path in sorted(SRC_DIR.glob("*.py")):
        if path.name in UI_MODULES:
            continue
        imports = _qt_imports(path)
        if path.name == "ops.py":
            assert imports <= {"PySide6.QtCore"}, f"{path.name} imported forbidden Qt modules: {imports}"
        else:
            assert not imports, f"{path.name} must stay UI-independent, found: {imports}"


def test_no_direct_qshortcut_in_main_window_or_panel():
    for name in ("app.py", "panel.py"):
        path = SRC_DIR / name
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert all(alias.name != "QShortcut" for alias in node.names), (
                    f"{name} must not import QShortcut directly"
                )
            elif isinstance(node, ast.Call):
                func = node.func
                func_name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                assert func_name != "QShortcut", f"{name} must not construct QShortcut directly"


def test_large_byte_signals_avoid_32bit_int():
    tree = ast.parse((SRC_DIR / "workers.py").read_text(encoding="utf-8"))
    targets = {
        "DirSizeWorker": {"sized"},
        "UpdateDownloadWorker": {"progress"},
    }
    checked: set[tuple[str, str]] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in targets:
            for item in node.body:
                if isinstance(item, ast.Assign) and len(item.targets) == 1:
                    target = item.targets[0]
                    if isinstance(target, ast.Name) and target.id in targets[node.name]:
                        assert isinstance(item.value, ast.Call)
                        for arg in item.value.args:
                            assert not (isinstance(arg, ast.Name) and arg.id == "int"), (
                                f"{node.name}.{target.id} must use object instead of 32-bit int"
                            )
                        checked.add((node.name, target.id))
    assert checked == {("DirSizeWorker", "sized"), ("UpdateDownloadWorker", "progress")}


def test_qthread_subclasses_have_cleanup_contract():
    for path in sorted(SRC_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        qthread_classes = [
            node for node in tree.body
            if isinstance(node, ast.ClassDef)
            and any(isinstance(base, ast.Name) and base.id == "QThread" for base in node.bases)
        ]
        if not qthread_classes:
            continue
        if path.name == "workers.py":
            for cls in qthread_classes:
                src = ast.get_source_segment(path.read_text(encoding="utf-8"), cls) or ""
                assert "_size_workers.add(self)" in src, (
                    f"{cls.name} must register in _size_workers for shutdown cleanup"
                )
        else:
            dialogs = [
                node for node in tree.body
                if isinstance(node, ast.ClassDef)
                and any(isinstance(base, ast.Name) and base.id == "QDialog" for base in node.bases)
            ]
            assert dialogs, f"{path.name} defines QThread outside workers.py without a QDialog owner"
            for dlg in dialogs:
                done_methods = [
                    m for m in dlg.body if isinstance(m, ast.FunctionDef) and m.name == "done"
                ]
                assert done_methods, f"{dlg.name} must implement done() to stop its QThread"
                done_src = ast.get_source_segment(path.read_text(encoding="utf-8"), done_methods[0]) or ""
                assert "cancel()" in done_src and "wait()" in done_src, (
                    f"{dlg.name}.done() must cancel and wait on its QThread"
                )


def test_claude_md_lists_every_commander_module():
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    match = re.search(r"src/commander/\n(.*?)\npackaging/", claude, re.S)
    assert match is not None, "src/commander/ directory block missing from CLAUDE.md"
    listed = set(re.findall(r"^\s+([a-z_]+\.py)\s+#", match.group(1), re.M))
    actual = {p.name for p in SRC_DIR.glob("*.py")}
    missing = sorted(actual - listed)
    extra = sorted(listed - actual)
    assert not missing, f"Modules missing from CLAUDE.md: {missing}"
    assert not extra, f"Stale entries in CLAUDE.md: {extra}"


def test_mainwindow_cache_isolation(tmp_path):
    QApplication.instance() or QApplication([])
    ops.set_cached_size(tmp_path / "sample", 42)
    win = MainWindow(initial_dir=tmp_path)
    win.close()
    assert not ops.CACHE_FILE.exists(), "MainWindow(cache_file=None) must not write ops.CACHE_FILE"

    explicit = tmp_path / "explicit_cache.json"
    ops.set_cached_size(tmp_path / "sample", 42)
    win2 = MainWindow(initial_dir=tmp_path, cache_file=explicit)
    win2.close()
    assert explicit.is_file(), "MainWindow(cache_file=...) should persist cache on close"


class _FakeRemote:
    scheme = "ftp"
    host = "example.invalid"
    port = 21

    def listdir(self, _path: str) -> list[RemoteEntry]:
        return [RemoteEntry("sub", True, 0), RemoteEntry("hello.txt", False, 5)]

    def close(self) -> None:
        pass


def test_write_commands_rejected_in_archive_and_remote_modes(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    QApplication.instance() or QApplication([])
    errors: list[str] = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, msg: errors.append(msg))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, msg: errors.append(msg))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unexpected input dialog")),
    )

    arc = tmp_path / "sample.zip"
    with zipfile.ZipFile(arc, "w") as zf:
        zf.writestr("sub/inside.txt", "hi")
        zf.writestr("hello.txt", "world")
    dest = tmp_path / "dest"
    dest.mkdir()

    win = MainWindow(initial_dir=tmp_path)
    win.active_index = lambda: 0
    win.panels[1].set_path(str(dest))
    panel = win.panels[0]

    panel.set_path(str(arc))
    assert panel.in_archive
    for mode_name in ("archive", "remote"):
        if mode_name == "remote":
            panel._tab.open_remote(_FakeRemote(), "/")
            assert panel.in_remote
        m = panel.view.model()
        assert m.index(0, 0).data() == ".."
        panel.view.header().setSortIndicator(0, Qt.DescendingOrder)
        assert m.index(0, 0).data() == ".."
        panel.view.setCurrentIndex(m.index(1, 0))
        for cmd_id in ("mkdir", "rename", "delete", "delete_permanent", "move", "flat"):
            before = len(errors)
            win.actions_by_name[cmd_id].trigger()
            assert len(errors) > before, f"{cmd_id} did not report refusal in {mode_name} mode"
            assert not win.busy(), f"{cmd_id} started background work in {mode_name} mode"
    assert arc.exists()


def test_cli_version_and_smoke_check(tmp_path, capsys):
    assert app_main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"commander {__version__}"

    report = tmp_path / "smoke.txt"
    assert app_main(["--smoke-check", "--smoke-report", str(report)]) == 0
    assert report.read_text(encoding="utf-8").startswith("OK:")
    assert not ops.CACHE_FILE.exists()
