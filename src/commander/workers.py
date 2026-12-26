"""Background execution of ops functions with progress and cancel."""
import atexit
import subprocess
import threading
import zipfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QThread, Signal

from . import ops, search, transfer, updater

Task = Callable[[Callable[[Path], None]], None]


class Cancelled(Exception):
    pass


class Worker(QThread):
    progress = Signal(int, str)  # items done, last item name
    failed = Signal(str)

    def __init__(self, task: Task, parent=None):
        super().__init__(parent)
        self._task = task
        self._cancel = False
        self._done = 0
        _size_workers.add(self)
        self.finished.connect(lambda: _size_workers.discard(self))

    def cancel(self) -> None:
        self._cancel = True

    def _on_item(self, path: Path) -> None:
        self._done += 1
        self.progress.emit(self._done, Path(path).name)
        if self._cancel:  # ops report after each item, so cancel lands between items
            raise Cancelled

    def run(self) -> None:
        try:
            self._task(self._on_item)
        except Cancelled:
            pass
        except (OSError, ValueError) as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class Job(QThread):
    """A queued background operation: progress is polled from `stats`, never signalled.

    `run_fn(job)` does the work on this thread and uses the job as its callbacks:
    `on_item` (per-item progress), `on_error` (collect and continue) and `ask` (conflict
    question answered by the UI thread through `answer`).
    """

    conflict = Signal(object, str, str)  # job, source path, destination path

    def __init__(self, title: str, run_fn: Callable[["Job"], None], total_items: int = 0,
                 parent=None):
        super().__init__(parent)
        self.title = title
        # 진행량은 UI 타이머가 읽는다. 바이트마다 시그널을 보내면 이벤트가 몰릴 수 있다.
        self.stats = transfer.Stats(total_items=total_items)
        self.control = transfer.Control()
        self.errors: list[str] = []
        self.completed: list[str] = []
        self.skipped: list[str] = []
        self.failure_details: list[str] = []
        self.result_counts = {"completed": 0, "skipped": 0, "failures": 0}
        self.result_coverage = ""
        self.waiting = False  # blocked on a conflict question
        self.result = None  # whatever run_fn returns, for the UI's completion callback
        self._run_fn = run_fn
        self._answered = threading.Event()
        self._choice = ""
        self._sticky = ""
        _size_workers.add(self)
        self.finished.connect(lambda: _size_workers.discard(self))

    @property
    def cancelled(self) -> bool:
        return self.control.cancelled

    def pause(self) -> None:
        self.control.pause()

    def resume(self) -> None:
        self.control.resume()

    def cancel(self) -> None:
        self.control.cancel()
        # 충돌 질문을 기다리는 중에도 깨어나 취소를 확인하도록 한다.
        self._answered.set()

    def discard_pending(self) -> None:
        """Release a job that was cancelled before its thread was started."""
        _size_workers.discard(self)

    def on_item(self, path: Path) -> None:
        self.stats.done_items += 1
        self.stats.current = Path(path).name
        self.control.checkpoint()

    def _record_result(self, kind: str, value: str) -> None:
        self.result_counts[kind] += 1
        entries = getattr(self, "failure_details" if kind == "failures" else kind)
        if len(entries) < 1000:
            entries.append(value)

    def on_completed(self, path: Path) -> None:
        self._record_result("completed", str(path))

    def on_item_completed(self, path: Path) -> None:
        self.on_completed(path)
        self.on_item(path)

    def on_error(self, path: Path, e: Exception) -> None:
        if len(self.errors) < 10:
            self.errors.append(f"{Path(path).name}: {type(e).__name__}: {e}")
        self._record_result("failures", f"{path}: {type(e).__name__}: {e}")

    def on_transfer_result(self, status: str, path: Path) -> None:
        self._record_result(status, str(path))

    def on_outcome_failure(self, detail: str) -> None:
        """Record a failed result already shown by the job's completion callback."""
        self._record_result("failures", detail)

    def ask(self, src: Path, dst: Path) -> str:
        """Called on the worker thread; blocks until the UI answers (or the job is cancelled)."""
        if self._sticky:
            return self._sticky
        self._answered.clear()
        self.waiting = True
        # 워커에서 대화상자를 직접 띄우지 않는다. UI에 질문을 보내고 응답을 기다린다.
        self.conflict.emit(self, str(src), str(dst))
        self._answered.wait()
        self.waiting = False
        self.control.checkpoint()
        return self._choice

    def answer(self, choice: str | None, apply_all: bool = False) -> None:
        """UI-thread reply to `conflict`; None cancels the whole job."""
        if choice is None:
            self.cancel()
            return
        self._choice = choice
        if apply_all:
            # '모두 적용'은 이 작업에서 이어지는 충돌에만 사용한다.
            self._sticky = choice
        self._answered.set()

    def run(self) -> None:
        try:
            self.result = self._run_fn(self)
        except (Cancelled, transfer.Cancelled):
            self.control.cancel()
        except Exception as e:  # noqa: BLE001 - thread boundary must report unexpected failures
            # 예상하지 못한 작업 오류도 완료로 표시하지 않고 사용자에게 남긴다.
            detail = f"{type(e).__name__}: {e}"
            if len(self.errors) < 10:
                self.errors.append(detail)
            self._record_result("failures", detail)


class SearchWorker(QThread):
    found = Signal(str)

    LIMIT = 5000

    def __init__(self, root: Path, pattern: str, parent=None, text: str = ""):
        super().__init__(parent)
        self._root = root
        self._pattern = pattern
        self._text = text
        self._cancel = False
        self.truncated = False
        _size_workers.add(self)
        self.finished.connect(lambda: _size_workers.discard(self))

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        count = 0
        for path in search.find(self._root, self._pattern, lambda: self._cancel, self.LIMIT,
                                text=self._text):
            self.found.emit(str(path))
            count += 1
        self.truncated = count >= self.LIMIT


# 종료 시 실행 중인 워커가 먼저 정리되도록 참조를 보관한다.
# 폴더 크기 작업뿐 아니라 Job과 업데이트 워커도 이 집합을 사용한다.
class _CancellableThread(Protocol):
    def cancel(self) -> None: ...
    def wait(self, time: int = ...) -> bool: ...


_size_workers: set[_CancellableThread] = set()


class DirSizeWorker(QThread):
    sized = Signal(str, object)  # path, int bytes (object avoids 32-bit C++ int overflow)

    def __init__(self, root: Path, include_hidden: bool = False, parent=None):
        super().__init__(parent)
        self._root = Path(root)
        self._include_hidden = include_hidden
        self._cancel = False
        _size_workers.add(self)
        self.finished.connect(self._cleanup)

    def _cleanup(self) -> None:
        _size_workers.discard(self)

    @classmethod
    def stop_all(cls) -> None:
        for w in list(_size_workers):
            with suppress(RuntimeError):  # the C++ thread object may already be gone
                w.cancel()
                # 스레드가 실행 중인 채 Qt 객체가 파괴되면 프로그램이 중단될 수 있다.
                w.wait(2000)
        _size_workers.clear()

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            entries = sorted(
                (e for e in self._root.iterdir()
                 if (self._include_hidden or not e.name.startswith("."))
                 and e.is_dir() and not e.is_symlink()),
                key=lambda p: (p.name.startswith("."), p.name.lower()),
            )
        except OSError:
            return
        # 먼저 폴더마다 제한된 범위를 빠르게 계산해 표시하고, 큰 폴더는 나중에 다시 계산한다.
        deferred: list[Path] = []
        for e in entries:
            if self._cancel:
                return
            path = str(e)
            cached = ops.get_cached_size(path)
            if cached is not None:
                self.sized.emit(path, cached)
                continue
            size, done = ops.dir_size(e, cancel=lambda: self._cancel, max_dirs=60)
            if not self._cancel:
                if done:
                    ops.set_cached_size(path, size)
                self.sized.emit(path, size)
                if not done:
                    deferred.append(e)
        for e in deferred:
            if self._cancel:
                return
            path = str(e)
            from . import native_size

            def progress(s: int, p: str = path) -> None:
                if not self._cancel:
                    self.sized.emit(p, s)
            result = native_size.calculate(e, cancel=lambda: self._cancel, on_progress=progress)
            if result is None:
                result = ops.dir_size(e, cancel=lambda: self._cancel, on_progress=progress)
            size, done = result
            if not self._cancel and done:
                ops.set_cached_size(path, size)
                self.sized.emit(path, size)
            elif not self._cancel:
                # 부분 합계를 최종 크기처럼 남기지 않는다.
                self.sized.emit(path, -1)


class UpdateCheckWorker(QThread):
    checked = Signal(object)  # updater.ReleaseInfo
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        _size_workers.add(self)
        self.finished.connect(lambda: _size_workers.discard(self))

    def cancel(self) -> None:
        pass

    def run(self) -> None:
        try:
            info = updater.fetch_latest_release()
            self.checked.emit(info)
        except (OSError, ValueError, RuntimeError) as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class UpdateDownloadWorker(QThread):
    progress = Signal(object, object)  # downloaded_bytes, total_bytes
    staged = Signal(object)  # Path
    failed = Signal(str)

    def __init__(self, info: updater.ReleaseInfo, parent=None):
        super().__init__(parent)
        self._info = info
        self._cancel = False
        _size_workers.add(self)
        self.finished.connect(lambda: _size_workers.discard(self))

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            path = updater.download_and_stage(
                self._info,
                progress=lambda done, total: self.progress.emit(done, total),
                cancel=lambda: self._cancel,
            )
            self.staged.emit(path)
        except updater.UpdateCancelled:
            pass
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, subprocess.SubprocessError) as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


atexit.register(DirSizeWorker.stop_all)
