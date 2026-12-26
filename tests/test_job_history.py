"""Background job reports preserve meaningful results after queue rows disappear."""
import threading
import zipfile
from contextlib import suppress
from pathlib import Path

from PySide6.QtWidgets import QApplication
from test_smoke import _idle, _setup, _wait

from commander import archive, ops, transfer
from commander.job_history import JobHistoryDialog, JobReport
from commander.workers import Job


def test_transfer_reports_success_skip_and_failure(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "ok").write_text("ok")
    (src / "skip").write_text("source")
    (dst / "skip").write_text("existing")
    results, errors = [], []
    transfer.transfer([src / "ok", src / "skip", src / "missing"], dst,
                      on_conflict=lambda *_: "skip", on_result=lambda *r: results.append(r),
                      on_error=lambda *e: errors.append(e))
    assert results == [("completed", src / "ok"), ("skipped", src / "skip")]
    assert len(errors) == 1 and errors[0][0] == src / "missing"
    assert (dst / "skip").read_text() == "existing"


def test_cancelled_job_history_remains_available_and_copyable(tmp_path, monkeypatch):
    _app, win, a, _b = _setup(tmp_path, monkeypatch)
    gate = threading.Event()

    def run(job):
        job.on_item_completed(a / "done")
        gate.wait(2)
        job.control.checkpoint()

    job = win.start_job("copy", run, result_coverage="completed")
    _wait(lambda: job.stats.done_items == 1)
    job.cancel()
    gate.set()
    _idle(win)
    assert not win.queue.rows()
    report = win.job_history[-1]
    assert report.cancelled and report.completed == (str(a / "done"),)
    dialog = JobHistoryDialog(win.job_history)
    assert "취소됨" in dialog.details.toPlainText()
    assert str(a / "done") in dialog.details.toPlainText()
    dialog.copy()
    assert QApplication.clipboard().text() == dialog.details.toPlainText()


def test_cancelled_job_with_failure_shows_both_states(tmp_path, qtbot):
    job = Job("copy", lambda _: None)
    job.on_error(tmp_path / "failed", PermissionError("denied"))
    job.cancel()
    report = JobReport.from_job(job)
    dialog = JobHistoryDialog([report])
    qtbot.addWidget(dialog)
    assert "취소됨 · 오류 발생" in dialog.jobs.item(0).text()
    assert "상태: 취소됨 · 오류 발생" in dialog.details.toPlainText()
    assert "PermissionError: denied" in dialog.details.toPlainText()
    job.discard_pending()


def test_transfer_cancel_does_not_report_incomplete_file(tmp_path, monkeypatch):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(b"x" * 20)
    dst.mkdir()
    control = transfer.Control()
    original = control.checkpoint
    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls >= 4:
            control.cancel()
        original()

    monkeypatch.setattr(control, "checkpoint", checkpoint)
    results = []
    with suppress(transfer.Cancelled):
        transfer.transfer([src], dst, control=control, on_result=lambda *r: results.append(r))
    assert control.cancelled and results == [] and not (dst / src.name).exists()


def test_failed_trash_progress_does_not_claim_success(tmp_path):
    path = tmp_path / "file"
    path.write_text("content")
    job = Job("trash", lambda _: None)
    job.result_coverage = "completed"
    ops.trash([path], trasher=lambda _: False, progress=job.on_item,
              on_error=job.on_error, on_success=job.on_completed)
    assert job.stats.done_items == 1
    assert job.completed == [] and len(job.failure_details) == 1
    assert "완료: 0개" in JobReport.from_job(job).text()


def test_history_limits_details_and_explains_unsupported_results(tmp_path):
    job = Job("large", lambda _: None)
    job.result_coverage = "completed"
    for index in range(1200):
        job.on_completed(tmp_path / str(index))
    report = JobReport.from_job(job)
    assert len(report.completed) == 1000 and report.completed_count == 1200
    assert "200개 항목은 표시하지 않습니다" in report.text()
    assert "건너뜀: 이 작업에서는 항목별 기록을 지원하지 않습니다" in report.text()
    job.result_coverage = ""
    assert "완료: 이 작업에서는 항목별 기록을 지원하지 않습니다" in JobReport.from_job(job).text()


def test_archive_results_identify_members_not_temporary_files(tmp_path):
    path, dest = tmp_path / "test.zip", tmp_path / "out"
    dest.mkdir()
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ok.txt", "ok")
        z.writestr("skip.txt", "new")
    (dest / "skip.txt").write_text("old")
    results = []
    archive.extract_all(path, dest, on_conflict=lambda *_: "skip",
                        on_result=lambda *result: results.append(result))
    assert results == [("completed", Path(f"{path}!") / "ok.txt"),
                       ("skipped", Path(f"{path}!") / "skip.txt")]


def test_unexpected_worker_exception_is_failure():
    def fail(_job):
        raise RuntimeError("unexpected")

    job = Job("exception", fail)
    job.run()
    report = JobReport.from_job(job)
    assert report.failure_count == 1
    assert "상태: 오류 발생" in report.text() and "RuntimeError: unexpected" in report.text()


def test_empty_directory_move_failure_is_not_completed(tmp_path, monkeypatch):
    src, dest = tmp_path / "empty", tmp_path / "destination"
    src.mkdir()
    dest.mkdir()
    original_rmdir = Path.rmdir

    def deny_source(path):
        if path == src:
            raise PermissionError("cannot remove source")
        return original_rmdir(path)

    monkeypatch.setattr(transfer.os, "rename", lambda *_: (_ for _ in ()).throw(OSError("cross device")))
    monkeypatch.setattr(Path, "rmdir", deny_source)
    results, errors = [], []
    transfer.transfer([src], dest, move=True, on_result=lambda *r: results.append(r),
                      on_error=lambda *e: errors.append(e))
    assert src.is_dir() and results == []
    assert len(errors) == 1 and isinstance(errors[0][1], PermissionError)


def test_nonzero_shell_exit_is_recorded_as_failure(tmp_path, monkeypatch):
    from commander import shell
    from commander.dialogs import TextDialog

    _app, win, _a, _b = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(shell, "run_capture", lambda *_: (7, "failed output"))
    monkeypatch.setattr(TextDialog, "exec", lambda *_: 0)
    win.run_command_line("failed command")
    _idle(win)
    report = win.job_history[-1]
    assert report.failure_count == 1
    assert "상태: 오류 발생" in report.text() and "종료 코드: 7" in report.text()
