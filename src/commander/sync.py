"""Folder synchronization: build a reviewable plan, then apply it (UI-independent)."""
import os
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import ops
from .compare import MTIME_SLOP, files_identical, same_stamp
from .transfer import Control, Stats, _Run, measure

TO_RIGHT, TO_LEFT, EQUAL, CONFLICT, DEL_LEFT, DEL_RIGHT, NONE = ">", "<", "=", "!", "x<", "x>", "-"
MODES = ("both", "to_right", "to_left")


@dataclass
class Info:
    is_dir: bool
    size: int
    mtime: float
    signature: tuple[int, ...] | None = field(default=None, repr=False, compare=False)


@dataclass
class Item:
    rel: str  # POSIX-style path relative to both roots
    left: Info | None
    right: Info | None
    action: str
    _left_state: tuple | None = field(default=None, repr=False, compare=False)
    _right_state: tuple | None = field(default=None, repr=False, compare=False)
    _left_parents: tuple | None = field(default=None, repr=False, compare=False)
    _right_parents: tuple | None = field(default=None, repr=False, compare=False)


class StalePlanError(ValueError):
    """The filesystem no longer matches the reviewed synchronization plan."""


def _signature(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _snapshot(path: Path, control: Control | None) -> tuple:
    """Capture a tree without following links; errors other than absence are fatal."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return (None,)
    entries = [("", _signature(st))]
    if stat.S_ISDIR(st.st_mode):
        stack = [(path, "")]
        while stack:
            if control:
                control.checkpoint()
            folder, rel = stack.pop()
            with os.scandir(folder) as it:
                children = sorted(it, key=lambda e: e.name)
            for entry in children:
                if control:
                    control.checkpoint()
                child_rel = f"{rel}/{entry.name}" if rel else entry.name
                # DirEntry.stat on Windows may report zero inode/device values.
                # Use the same path-based stat as the root snapshot so identities
                # are comparable across scanning and later revalidation.
                child_stat = os.lstat(entry.path)
                entries.append((child_rel, _signature(child_stat)))
                if stat.S_ISDIR(child_stat.st_mode):
                    stack.append((Path(entry.path), child_rel))
    return tuple(sorted(entries))


def _parents(root: Path, rel: str) -> tuple:
    """Capture parent identity, ignoring timestamps changed by our own operations."""
    # 같은 작업에서 다른 자식을 바꾸면 부모 시간은 달라질 수 있다.
    # 대신 장치와 inode로 부모 폴더 자체가 바뀌었는지 확인한다.
    result = []
    current = root
    for part in (None, *rel.split("/")[:-1]):
        if part is not None:
            current = current / part
        st = current.lstat()
        if not stat.S_ISDIR(st.st_mode):
            raise StalePlanError(f"parent is no longer a directory: {current}; compare again")
        result.append((st.st_dev, st.st_ino))
    return tuple(result)


def _validate_rel(rel: str) -> None:
    if (not rel or "\\" in rel or "\0" in rel or
            any(part in ("", ".", "..") for part in rel.split("/")) or
            Path(rel).is_absolute() or Path(rel).drive):
        raise ValueError(f"unsafe relative path: {rel}")


def _check_item(it: Item, left: Path, right: Path, control: Control) -> None:
    _validate_rel(it.rel)
    if it._left_state is None or it._right_state is None:
        # A fabricated plan must not be able to overwrite an unreviewed item.
        src = (left if it.action == TO_RIGHT else right) / it.rel
        if it.action in (TO_RIGHT, TO_LEFT) and not src.exists():
            raise FileNotFoundError(src)
        raise StalePlanError("item has no comparison snapshot; compare again")
    for root, expected, parents in ((left, it._left_state, it._left_parents),
                                    (right, it._right_state, it._right_parents)):
        try:
            if expected != (None,) and not (stat.S_ISDIR(expected[0][1][0]) or
                                             stat.S_ISREG(expected[0][1][0])):
                raise StalePlanError(f"unsupported item in comparison: {it.rel}; compare again")
            # 비교 때 기록한 경로와 파일 상태가 달라졌으면 검토한 계획을 적용하지 않는다.
            if _parents(root, it.rel) != parents or _snapshot(root / it.rel, control) != expected:
                raise StalePlanError(f"item changed since comparison: {it.rel}; compare again")
        except FileNotFoundError as exc:
            raise StalePlanError(f"parent changed since comparison: {it.rel}; compare again") from exc


def check_roots(left: Path, right: Path) -> None:
    left, right = Path(left).resolve(), Path(right).resolve()
    if not left.is_dir() or not right.is_dir():
        raise NotADirectoryError(left if not left.is_dir() else right)
    if left == right or left.is_relative_to(right) or right.is_relative_to(left):
        raise ValueError("cannot synchronize a folder with itself or with a folder inside it")


def _listing(folder: Path, include_hidden: bool) -> dict[str, Info]:
    out: dict[str, Info] = {}
    with os.scandir(folder) as it:
        for e in it:
            if not include_hidden and e.name.startswith("."):
                continue
            st = os.lstat(e.path)
            is_dir = stat.S_ISDIR(st.st_mode)
            if not is_dir and not stat.S_ISREG(st.st_mode):
                continue  # symlinks, sockets, FIFOs, devices
            out[e.name] = Info(is_dir, 0 if is_dir else st.st_size, st.st_mtime, _signature(st))
    return out


def _one_sided(mode: str, on_left: bool, delete_extra: bool) -> str:
    if mode == "both":
        return TO_RIGHT if on_left else TO_LEFT
    source_is_left = mode == "to_right"
    if on_left == source_is_left:
        return TO_RIGHT if on_left else TO_LEFT
    if not delete_extra:
        return NONE
    return DEL_LEFT if on_left else DEL_RIGHT


def scan(left: Path, right: Path, mode: str = "both", delete_extra: bool = False,
         by_content: bool = False, include_hidden: bool = True,
         control: Control | None = None) -> list[Item]:
    """Plan to make `right` and `left` agree.

    mode "both" copies missing files each way and lets the newer file win; "to_right" /
    "to_left" make the target match the source (optionally deleting what only the target has).
    A folder that exists on one side only is a single item. Symlinks are ignored.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode}")
    left, right = Path(left).resolve(), Path(right).resolve()
    check_roots(left, right)
    items: list[Item] = []
    stack = [""]
    while stack:
        if control:
            control.checkpoint()
        rel_dir = stack.pop()
        l_items = _listing(left / rel_dir, include_hidden)
        r_items = _listing(right / rel_dir, include_hidden)
        subdirs = []
        for name in sorted(set(l_items) | set(r_items), key=str.lower):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            li, ri = l_items.get(name), r_items.get(name)
            if li is not None and ri is not None and li.is_dir and ri.is_dir:
                subdirs.append(rel)
                continue
            ls, rs = _snapshot(left / rel, control), _snapshot(right / rel, control)
            for info, snapshot in ((li, ls), (ri, rs)):
                if info is not None and (snapshot == (None,) or snapshot[0][1] != info.signature):
                    raise StalePlanError(f"item changed during comparison: {rel}; compare again")
            lp, rp = _parents(left, rel), _parents(right, rel)
            # An ignored link or special file on the other side is not a missing destination.
            if (li is None and ls != (None,)) or (ri is None and rs != (None,)):
                action = CONFLICT
            elif li is None or ri is None:
                action = _one_sided(mode, li is not None, delete_extra)
            elif li.is_dir != ri.is_dir:
                action = CONFLICT
            else:
                action = _file_action(left / rel, right / rel, li, ri, mode, by_content, control)
            items.append(Item(rel, li, ri, action, ls, rs, lp, rp))
        stack.extend(reversed(subdirs))
    return items


def _file_action(lp: Path, rp: Path, li: Info, ri: Info, mode: str, by_content: bool,
                 control: Control | None) -> str:
    if by_content:
        try:
            equal = li.size == ri.size and files_identical(lp, rp, control)
        except OSError:
            return CONFLICT
    else:
        equal = same_stamp(li.size, li.mtime, ri.size, ri.mtime)
    if equal:
        return EQUAL
    if mode == "to_right":
        return TO_RIGHT
    if mode == "to_left":
        return TO_LEFT
    if li.mtime - ri.mtime > MTIME_SLOP:
        return TO_RIGHT
    if ri.mtime - li.mtime > MTIME_SLOP:
        return TO_LEFT
    return CONFLICT  # same time, different content: the user has to pick a side


def summarize(items: Iterable[Item]) -> dict[str, int]:
    counts = dict.fromkeys((TO_RIGHT, TO_LEFT, EQUAL, CONFLICT, DEL_LEFT, DEL_RIGHT, NONE), 0)
    for it in items:
        counts[it.action] += 1
    return counts


def apply(items: Iterable[Item], left: Path, right: Path, stats: Stats | None = None,
          control: Control | None = None, on_error: ops.OnError | None = None,
          trash: Callable[..., None] = ops.trash, on_result=None) -> None:
    """Carry out the copy/delete actions of `items` (others are ignored). Deletions go to the trash."""
    left, right = Path(left).resolve(), Path(right).resolve()
    check_roots(left, right)
    stats = stats or Stats()
    control = control or Control()
    todo = [it for it in items if it.action in (TO_RIGHT, TO_LEFT, DEL_LEFT, DEL_RIGHT)]
    valid = []
    # 먼저 유효한 항목만 모아 진행률의 전체 크기를 계산한다.
    for it in todo:
        control.checkpoint()
        try:
            _check_item(it, left, right, control)
        except (OSError, ValueError) as e:
            if on_error is None:
                raise
            on_error(Path(it.rel), e)
        else:
            valid.append(it)
    sources = [(left if it.action == TO_RIGHT else right) / it.rel
               for it in valid if it.action in (TO_RIGHT, TO_LEFT)]
    stats.scanning = True
    stats.total_bytes, stats.total_items = measure(sources, control)
    stats.scanning = False
    run = _Run(False, lambda s, d: "overwrite", on_error, stats, control, on_result)
    for it in valid:
        control.checkpoint()
        stats.current = it.rel
        try:
            # 크기 계산이나 앞선 작업 사이에도 파일이 바뀔 수 있어 실행 직전에 다시 확인한다.
            _check_item(it, left, right, control)
            if it.action in (DEL_LEFT, DEL_RIGHT):
                target = (left if it.action == DEL_LEFT else right) / it.rel
                trash([target])
                if on_result:
                    on_result("completed", target)
                continue
            src_root, dst_root = (left, right) if it.action == TO_RIGHT else (right, left)
            dst = dst_root / it.rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            run.place(src_root / it.rel, dst)
        except (OSError, ValueError) as e:
            if on_error is None:
                raise
            on_error(Path(it.rel), e)
    ops.invalidate_size_cache(left)
    ops.invalidate_size_cache(right)
