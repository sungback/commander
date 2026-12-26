from contextlib import suppress

import pytest

from commander import ops, shell


@pytest.fixture
def window(tmp_path, monkeypatch):
    from helpers import _setup
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app, win, source, destination = _setup(tmp_path, monkeypatch)
    yield app, win, source, destination
    for panel in win.panels:
        for index in range(panel.tabs.count()):
            tab = panel.tabs.widget(index)
            worker = tab._size_worker
            tab._stop_size_worker()
            if worker is not None:
                worker.wait()
    win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(win, QEvent.DeferredDelete)
    QApplication.processEvents()


@pytest.fixture(autouse=True)
def _no_side_effects_outside_tmp(tmp_path, monkeypatch):
    """Isolate tests from user files, trash, desktop apps, size cache, and leaked threads."""
    def fake_trash(path):
        ops.remove(path)
        return True

    monkeypatch.setattr(ops, "_move_to_trash", fake_trash)
    monkeypatch.setattr(shell, "launch", lambda argv, cwd=None: None)
    monkeypatch.setattr(ops, "CACHE_FILE", tmp_path / "_test_dir_sizes.json")
    ops.reset_size_cache()

    with suppress(ImportError):
        from commander import app as app_mod

        monkeypatch.setattr(app_mod, "_default_initial_dir", lambda: str(tmp_path))

    try:
        from PySide6.QtGui import QDesktopServices
    except ImportError:
        yield
        ops.reset_size_cache()
        return

    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: True)
    try:
        yield
    finally:
        from PySide6.QtWidgets import QApplication

        from commander.workers import DirSizeWorker

        app = QApplication.instance()
        if app is not None:
            for widget in list(app.topLevelWidgets()):
                with suppress(RuntimeError):
                    if hasattr(widget, "jobs") and widget.jobs:
                        if hasattr(widget, "queue"):
                            widget.queue.cancel_all()
                        for job in list(widget.jobs):
                            with suppress(RuntimeError):
                                job.cancel()
                                job.wait(2000)
                        widget.jobs.clear()
                    if hasattr(widget, "panels"):
                        for panel in widget.panels:
                            with suppress(RuntimeError):
                                panel.stop_workers(2000)
                    widget.close()
                    widget.deleteLater()
            with suppress(RuntimeError):
                app.processEvents()
        DirSizeWorker.stop_all()
        ops.reset_size_cache()
