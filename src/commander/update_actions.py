"""Update-check and installation actions for the main window."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from . import __version__, ops, updater
from .workers import UpdateCheckWorker, UpdateDownloadWorker


class UpdateActions:
    """Keep the update flow together while using the owning window as the Qt parent."""

    def check_for_updates(self, silent_if_up_to_date: bool = False) -> None:
        if self._update_worker is not None:
            return
        worker = UpdateCheckWorker(self)

        def on_checked(info: updater.ReleaseInfo) -> None:
            _delete_when_done(worker)
            self._update_worker = None
            if updater.is_newer(info.version, __version__):
                self._prompt_and_install_update(info)
            elif not silent_if_up_to_date:
                QMessageBox.information(
                    self, "업데이트 확인", f"현재 최신 버전(v{__version__})을 사용 중입니다."
                )

        def on_failed(msg: str) -> None:
            _delete_when_done(worker)
            self._update_worker = None
            if not silent_if_up_to_date:
                QMessageBox.critical(self, "업데이트 확인 실패", msg)

        worker.checked.connect(on_checked)
        worker.failed.connect(on_failed)
        self._update_worker = worker
        worker.start()

    def _prompt_and_install_update(self, info: updater.ReleaseInfo) -> None:
        notes = f"\n\n{info.notes[:400]}" if info.notes else ""
        msg = (
            f"새 버전 v{info.version}이 출시되었습니다 (현재 v{__version__})."
            f"{notes}\n\n지금 다운로드하여 기존 앱을 교체하고 다시 시작할까요?"
        )
        if not self._ask("업데이트 발견", msg):
            return
        try:
            target = updater.resolve_install_target()
        except RuntimeError as e:
            QMessageBox.information(
                self, "업데이트 안내", f"{e}\n\n릴리스 페이지: {info.html_url or info.download_url}"
            )
            return

        dialog = QProgressDialog("업데이트 다운로드 중...", "취소", 0, 100, self)
        dialog.setWindowTitle("업데이트 설치")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        worker = UpdateDownloadWorker(info, self)

        def on_progress(done: int, total: int) -> None:
            if total > 0:
                dialog.setValue(min(100, int(done * 100 / total)))
                dialog.setLabelText(
                    f"다운로드 중... ({ops.format_size(done)} / {ops.format_size(total)})"
                )
            else:
                dialog.setLabelText(f"다운로드 중... ({ops.format_size(done)})")

        def on_staged(staged_path: Path) -> None:
            dialog.reset()
            dialog.deleteLater()
            _delete_when_done(worker)
            self._update_worker = None
            try:
                self.save_state()
                cache_file = getattr(self, "_cache_file", None)
                if cache_file is not None:
                    ops.save_size_cache(cache_file)
                updater.apply_update_and_restart(staged_path, target)
                self.close()
                app = QApplication.instance()
                if app is not None:
                    app.quit()
            except OSError as e:
                QMessageBox.critical(
                    self, "업데이트 설치 실패",
                    f"업데이트 도우미를 시작하지 못해 앱을 교체하지 않았습니다.\n\n{e}\n\n"
                    f"릴리스 페이지에서 직접 받아 설치해 주세요: {info.html_url or info.download_url}",
                )

        def on_failed(err: str) -> None:
            dialog.reset()
            dialog.deleteLater()
            _delete_when_done(worker)
            self._update_worker = None
            QMessageBox.critical(self, "업데이트 설치 실패", err)

        def on_finished() -> None:
            if self._update_worker is worker:
                dialog.reset()
                dialog.deleteLater()
                _delete_when_done(worker)
                self._update_worker = None

        worker.progress.connect(on_progress)
        worker.staged.connect(on_staged)
        worker.failed.connect(on_failed)
        worker.finished.connect(on_finished)
        dialog.canceled.connect(worker.cancel)
        self._update_worker = worker
        worker.start()


def _delete_when_done(thread) -> None:
    """Delete a QThread only after it has really stopped (its result signal fires while it runs)."""
    if thread.isFinished():
        thread.deleteLater()
    else:
        thread.finished.connect(thread.deleteLater)

