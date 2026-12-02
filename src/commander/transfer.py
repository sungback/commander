"""Local copy/move engine with byte progress, pause/cancel and folder merging (UI-independent)."""
import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Iterable
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from . import ops

CHUNK = 1 << 20
PART_SUFFIX = ".commander-part"


@contextmanager
def _temporary_sibling(dst: Path):
    """Create and own a unique temporary file on the destination filesystem."""
    # 대상과 같은 폴더에 새 파일을 독점 생성해야 이름 충돌을 피하고,
    # 복사가 끝난 뒤 기존 대상을 한 번에 교체할 수 있다.
    fd, name = tempfile.mkstemp(prefix=".commander-", suffix=PART_SUFFIX, dir=dst.parent)
    part = Path(name)
    try:
        with os.fdopen(fd, "w+b") as file:
            yield part, file
    finally:
        with suppress(OSError):
            part.unlink()


class Cancelled(Exception):
    pass


class Control:
    """Pause / resume / cancel switch shared between a running transfer and its owner."""

    def __init__(self):
        self._cancel = False
        self._run = threading.Event()
        self._run.set()

    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancel

    def pause(self) -> None:
        if not self._cancel:
            self._run.clear()

    def resume(self) -> None:
        self._run.set()

    def cancel(self) -> None:
        self._cancel = True
        # 일시정지 중인 작업도 깨워야 checkpoint에서 취소를 감지한다.
        self._run.set()

    def checkpoint(self) -> None:
        """Block while paused; raise Cancelled once cancelled."""
        self._run.wait()
        if self._cancel:
            raise Cancelled


@dataclass
class Stats:
    """Progress counters, written by the worker thread and polled by the UI."""

    total_bytes: int = 0
    total_items: int = 0
    done_bytes: int = 0
    done_items: int = 0
    current: str = ""
    scanning: bool = False


def _is_real_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def measure(paths: Iterable[Path], control: Control | None = None) -> tuple[int, int]:
    """(bytes, files) under `paths`, without following symlinks. Unreadable entries count as 0."""
    total = files = 0
    stack = [os.fspath(p) for p in paths]
    while stack:
        if control:
            control.checkpoint()
        cur = stack.pop()
        try:
            st = os.lstat(cur)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            with suppress(OSError), os.scandir(cur) as it:
                stack.extend(e.path for e in it)
        else:
            files += 1
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    return total, files


def _is_same_item(src: Path, dst: Path) -> bool:
    try:
        return os.path.samefile(src, dst)
    except OSError:
        return src.resolve() == dst.resolve()


def transfer(srcs: Iterable[Path], dst_dir: Path, *, move: bool = False,
             duplicate: bool = False,
             on_conflict: ops.OnConflict | None = None, on_error: ops.OnError | None = None,
             stats: Stats | None = None, control: Control | None = None) -> None:
    """Copy (or move) `srcs` into `dst_dir`.

    When `duplicate` is True, an item copied into its own folder is given a unique
    sibling name ('name (2).ext') instead of raising or prompting a conflict.
    An existing destination folder is merged into rather than replaced; `on_conflict(src, dst)`
    is asked per conflicting file and answers "overwrite", "skip" or "rename" (anything else, or
    no callback, raises FileExistsError). With `on_error`, a failing file is reported and the
    rest continue. Files are written to a temporary sibling and renamed into place, so a
    cancelled or failed copy never leaves a truncated file under the real name.
    """
    srcs = [Path(s) for s in srcs]
    dst_dir = Path(dst_dir)
    stats = stats or Stats()
    control = control or Control()
    stats.scanning = True
    stats.total_bytes, stats.total_items = measure(srcs, control)
    stats.scanning = False
    run = _Run(move, on_conflict, on_error, stats, control)
    for src in srcs:
        control.checkpoint()
        target = dst_dir / src.name
        try:
            ops._check(src, dst_dir)
            if duplicate and not move and _is_same_item(src, target):
                target = ops.unique_name(target)
            run.place(src, target)
        except (OSError, ValueError, shutil.Error) as e:
            if on_error is None:
                raise
            on_error(src, e)
        finally:
            ops.invalidate_size_cache(target)
            if move:
                ops.invalidate_size_cache(src)


class _Run:
    def __init__(self, move: bool, on_conflict, on_error, stats: Stats, control: Control):
        self.move = move
        self.on_conflict = on_conflict
        self.on_error = on_error
        self.stats = stats
        self.control = control

    def _account(self, path: Path) -> None:
        """Count a skipped / renamed-in-place / failed subtree as processed."""
        size, files = measure([path])
        self.stats.done_bytes += size
        self.stats.done_items += files

    def _resolve(self, src: Path, dst: Path) -> Path | None:
        """Final destination for `src` when `dst` already exists; None means skip."""
        choice = self.on_conflict(src, dst) if self.on_conflict else ""
        if choice == "skip":
            return None
        if choice == "rename":
            return ops.unique_name(dst)
        if choice != "overwrite":
            raise FileExistsError(dst)
        if src.exists() and dst.exists() and os.path.samefile(src, dst):
            raise ValueError(f"source and destination are the same: {src}")
        if _is_real_dir(dst) or _is_real_dir(src):
            ops.remove(dst)  # type change (file <-> folder): the old item has to go first
        return dst

    def place(self, src: Path, dst: Path) -> None:
        self.control.checkpoint()
        self.stats.current = src.name
        src_is_dir = _is_real_dir(src)
        exists = dst.exists() or dst.is_symlink()
        if exists and not (src_is_dir and _is_real_dir(dst)):
            before = (self.stats.done_bytes, self.stats.done_items)
            try:
                target = self._resolve(src, dst)
            except BaseException:
                self.stats.done_bytes, self.stats.done_items = before
                self._account(src)
                raise
            if target is None:
                self._account(src)
                return
            dst = target
            exists = False
        if src_is_dir:
            self._place_dir(src, dst, merge=exists)
        else:
            self._place_file(src, dst)

    def _place_dir(self, src: Path, dst: Path, merge: bool) -> None:
        if merge and os.path.samefile(src, dst):
            raise ValueError(f"source and destination are the same: {src}")
        if self.move and not merge:
            size, files = measure([src])
            try:
                os.rename(src, dst)  # same volume: instant
            except OSError:
                pass
            else:
                self.stats.done_bytes += size
                self.stats.done_items += files
                return
        if not merge:
            dst.mkdir()
        with os.scandir(src) as it:
            children = sorted(e.name for e in it)
        for name in children:
            try:
                self.place(src / name, dst / name)
            except (OSError, ValueError, shutil.Error) as e:
                if self.on_error is None:
                    raise
                self.on_error(src / name, e)
        if not merge:
            with suppress(OSError):
                shutil.copystat(src, dst, follow_symlinks=False)
        if self.move:
            with suppress(OSError):
                # 건너뛰거나 실패한 항목이 남아 있으면 원본 폴더는 지워지지 않는다.
                src.rmdir()

    def _place_file(self, src: Path, dst: Path) -> None:
        st = src.lstat()
        size = st.st_size if stat.S_ISREG(st.st_mode) else 0
        start = self.stats.done_bytes
        try:
            if not (self.move and self._rename(src, dst)):
                self._copy_file(src, dst, st)
                if self.move:
                    try:
                        src.unlink()
                    except PermissionError:
                        with suppress(OSError):
                            os.chmod(src, stat.S_IWRITE)
                        src.unlink()
        finally:
            self.stats.done_bytes = start + size
            self.stats.done_items += 1

    @staticmethod
    def _rename(src: Path, dst: Path) -> bool:
        try:
            os.replace(src, dst)
        except PermissionError:
            with suppress(OSError):
                os.chmod(dst, stat.S_IWRITE)
            try:
                os.replace(src, dst)
            except OSError:
                return False
        except OSError:
            return False  # other volume (or not permitted): fall back to copy + delete
        return True

    def _copy_file(self, src: Path, dst: Path, st: os.stat_result) -> None:
        if stat.S_ISLNK(st.st_mode):
            # 링크는 대상 파일을 따라 복사하지 않고 링크 자체를 다시 만든다.
            link = os.readlink(src)
            if dst.exists() or dst.is_symlink():
                try:
                    dst.unlink()
                except PermissionError:
                    with suppress(OSError):
                        os.chmod(dst, stat.S_IWRITE)
                    dst.unlink()
            os.symlink(link, dst)
            return
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"unsupported file type: {src}")
        with _temporary_sibling(dst) as (part, fout):
            with open(src, "rb") as fin:
                while chunk := fin.read(CHUNK):
                    fout.write(chunk)
                    self.stats.done_bytes += len(chunk)
                    self.control.checkpoint()
            # 일반 파일은 복사와 메타데이터 적용이 끝난 후에만 대상 이름을 교체한다.
            # 중간에 취소되거나 실패하면 임시 파일 정리를 시도하며 기존 일반 파일은 교체하지 않는다.
            fout.close()  # Windows cannot replace an open file.
            shutil.copystat(src, part, follow_symlinks=False)
            try:
                os.replace(part, dst)
            except PermissionError:
                with suppress(OSError):
                    os.chmod(dst, stat.S_IWRITE)
                os.replace(part, dst)
