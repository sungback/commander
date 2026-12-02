import os

import pytest

from commander import compare, sync
from commander.sync import CONFLICT, DEL_RIGHT, EQUAL, NONE, TO_LEFT, TO_RIGHT, Item

OLD, NEW = 1_600_000_000, 1_700_000_000


def _put(path, text, mtime=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (mtime, mtime))


@pytest.fixture
def pair(tmp_path):
    left, right = tmp_path / "L", tmp_path / "R"
    _put(left / "same.txt", "same")
    _put(right / "same.txt", "same")
    _put(left / "newer_left.txt", "LLLL", NEW)
    _put(right / "newer_left.txt", "r")
    _put(left / "newer_right.txt", "l")
    _put(right / "newer_right.txt", "RRRR", NEW)
    _put(left / "clash.txt", "aa")
    _put(right / "clash.txt", "bbb")  # same time, other size
    _put(left / "only_left.txt", "L")
    _put(right / "only_right.txt", "R")
    _put(left / "sub" / "deep.txt", "deep", NEW)
    _put(right / "sub" / "deep.txt", "old")
    _put(left / "ldir" / "x" / "y.txt", "y")
    _put(left / ".hidden", "h")
    return left, right


def test_differing_names_marks_unique_and_newer(pair):
    left, right = pair
    l_mark, r_mark = compare.differing_names(left, right, include_hidden=False)
    assert l_mark == {"newer_left.txt", "clash.txt", "only_left.txt", "ldir"}
    assert r_mark == {"newer_right.txt", "clash.txt", "only_right.txt"}
    assert ".hidden" in compare.differing_names(left, right)[0]


def _plan(items):
    return {it.rel: it.action for it in items}


def test_scan_both_ways(pair):
    left, right = pair
    assert _plan(sync.scan(left, right, include_hidden=False)) == {
        "clash.txt": CONFLICT, "ldir": TO_RIGHT, "newer_left.txt": TO_RIGHT,
        "newer_right.txt": TO_LEFT, "only_left.txt": TO_RIGHT, "only_right.txt": TO_LEFT,
        "same.txt": EQUAL, "sub/deep.txt": TO_RIGHT}


def test_scan_one_way_and_delete_extra(pair):
    left, right = pair
    plan = _plan(sync.scan(left, right, mode="to_right", include_hidden=False))
    assert plan["newer_right.txt"] == TO_RIGHT and plan["clash.txt"] == TO_RIGHT
    assert plan["only_right.txt"] == NONE and plan["only_left.txt"] == TO_RIGHT
    plan = _plan(sync.scan(left, right, mode="to_right", delete_extra=True))
    assert plan["only_right.txt"] == DEL_RIGHT and plan[".hidden"] == TO_RIGHT
    plan = _plan(sync.scan(left, right, mode="to_left", include_hidden=False))
    assert plan["only_left.txt"] == NONE and plan["newer_left.txt"] == TO_LEFT
    with pytest.raises(ValueError):
        sync.scan(left, right, mode="sideways")


def test_scan_by_content_ignores_timestamps(pair):
    left, right = pair
    _put(left / "touched.txt", "identical", NEW)
    _put(right / "touched.txt", "identical", OLD)
    assert _plan(sync.scan(left, right))["touched.txt"] == TO_RIGHT
    plan = _plan(sync.scan(left, right, by_content=True))
    assert plan["touched.txt"] == EQUAL and plan["same.txt"] == EQUAL
    assert plan["clash.txt"] == CONFLICT and plan["newer_left.txt"] == TO_RIGHT


def test_apply_makes_folders_agree(pair):
    left, right = pair
    items = sync.scan(left, right)
    trashed = []
    sync.apply(items, left, right, trash=lambda paths: trashed.extend(paths))
    assert (right / "newer_left.txt").read_text() == "LLLL"
    assert (left / "newer_right.txt").read_text() == "RRRR"
    assert (right / "ldir" / "x" / "y.txt").read_text() == "y"
    assert (left / "only_right.txt").read_text() == "R" and (right / ".hidden").read_text() == "h"
    assert (right / "sub" / "deep.txt").read_text() == "deep"
    assert (left / "clash.txt").read_text() == "aa" and (right / "clash.txt").read_text() == "bbb"
    assert trashed == []
    again = sync.summarize(sync.scan(left, right))
    assert again[TO_RIGHT] == again[TO_LEFT] == 0 and again[CONFLICT] == 1


def test_apply_mirror_trashes_extras_and_reports_errors(pair):
    left, right = pair
    items = sync.scan(left, right, mode="to_right", delete_extra=True)
    trashed, errors = [], []
    items.append(Item("ghost.txt", None, None, TO_RIGHT))
    items.append(Item("../escape.txt", None, None, TO_RIGHT))
    sync.apply(items, left, right, trash=lambda paths: trashed.extend(paths),
               on_error=lambda p, e: errors.append((p.as_posix(), type(e).__name__)))
    assert trashed == [right / "only_right.txt"]
    assert errors == [("ghost.txt", "FileNotFoundError"), ("../escape.txt", "ValueError")]
    assert (right / "clash.txt").read_text() == "aa"
    assert not (right.parent / "escape.txt").exists()


def test_roots_must_be_separate_folders(pair):
    left, _right = pair
    for other in (left, left / "sub", left.parent):
        with pytest.raises(ValueError):
            sync.scan(left, other)
    with pytest.raises(NotADirectoryError):
        sync.scan(left, left / "same.txt")


def test_files_identical_and_read_lines(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    a.write_bytes(b"x" * 10)
    b.write_bytes(b"x" * 10)
    c.write_bytes(b"x" * 9 + b"y")
    assert compare.files_identical(a, b) and not compare.files_identical(a, c)
    (tmp_path / "k.txt").write_bytes("한글\n둘째".encode("cp949"))
    (tmp_path / "u16.txt").write_bytes("a\nb".encode("utf-16"))
    (tmp_path / "bin").write_bytes(b"\0\1\2")
    assert compare.read_lines(tmp_path / "k.txt") == ["한글", "둘째"]
    assert compare.read_lines(tmp_path / "u16.txt") == ["a", "b"]
    assert compare.read_lines(tmp_path / "bin") is None


def test_side_by_side_alignment():
    rows = compare.side_by_side(["a", "b", "c", "d"], ["a", "B", "c", "d", "e"])
    assert [(r.left, r.right, r.changed) for r in rows] == [
        ("a", "a", False), ("b", "B", True), ("c", "c", False), ("d", "d", False),
        (None, "e", True)]
    assert (rows[1].left_no, rows[1].right_no, rows[4].left_no, rows[4].right_no) == (2, 2, 0, 5)
    assert compare.change_blocks(rows) == [1, 4]
    assert compare.side_by_side([], []) == []
    rows = compare.side_by_side(["x", "y", "z"], ["z"])
    assert [(r.left, r.right) for r in rows] == [("x", None), ("y", None), ("z", "z")]


def test_scan_aborts_when_directory_cannot_be_read(pair, monkeypatch):
    left, right = pair
    real_scandir = os.scandir

    def scandir(path):
        if path == left / "sub":
            raise PermissionError("unreadable directory")
        return real_scandir(path)

    monkeypatch.setattr(sync.os, "scandir", scandir)
    with pytest.raises(PermissionError, match="unreadable directory"):
        sync.scan(left, right, mode="to_right", delete_extra=True)


def test_scan_aborts_when_entry_stat_fails(pair, monkeypatch):
    left, right = pair
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(left / "same.txt"):
            raise OSError("stat failed")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(sync.os, "lstat", lstat)
    with pytest.raises(OSError, match="stat failed"):
        sync.scan(left, right, mode="to_right", delete_extra=True)


@pytest.mark.parametrize("side,change", [
    ("source", "modify"), ("source", "replace"), ("source", "delete"),
    ("destination", "modify"), ("destination", "replace"), ("destination", "delete"),
])
def test_apply_skips_file_changed_after_scan(tmp_path, side, change):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "changed.txt", "source", NEW)
    _put(right / "changed.txt", "destination", OLD)
    _put(left / "unchanged.txt", "copy me", NEW)
    items = sync.scan(left, right, mode="to_right")
    changed = (left if side == "source" else right) / "changed.txt"
    if change == "modify":
        changed.write_text("changed since scan")
    elif change == "replace":
        changed.unlink()
        changed.write_text("replacement")
    else:
        changed.unlink()
    before = changed.read_bytes() if changed.exists() else None
    errors = []
    sync.apply(items, left, right, on_error=lambda path, error: errors.append((path, error)))
    assert [path.as_posix() for path, _ in errors] == ["changed.txt"]
    assert (changed.read_bytes() if changed.exists() else None) == before
    assert (right / "unchanged.txt").read_text() == "copy me"
    if side == "source":
        assert (right / "changed.txt").read_text() == "destination"


def test_apply_skips_new_destination_after_scan(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "file.txt", "source")
    right.mkdir()
    items = sync.scan(left, right)
    _put(right / "file.txt", "new destination")
    errors = []
    sync.apply(items, left, right, on_error=lambda p, e: errors.append((p, e)))
    assert len(errors) == 1
    assert (right / "file.txt").read_text() == "new destination"


@pytest.mark.parametrize("action,change", [
    ("copy", "add"), ("copy", "modify"), ("copy", "delete"),
    ("delete", "add"), ("delete", "modify"), ("delete", "delete"),
])
def test_apply_skips_changed_one_sided_directory(tmp_path, action, change):
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    folder = (left if action == "copy" else right) / "folder"
    _put(folder / "sub" / "item.txt", "before")
    items = sync.scan(left, right, mode="to_right", delete_extra=True, include_hidden=False)
    child = folder / "sub" / "item.txt"
    if change == "add":
        _put(folder / "sub" / ".new", "hidden")
    elif change == "modify":
        child.write_text("modified")
    else:
        child.unlink()
    trashed, errors = [], []
    sync.apply(items, left, right, trash=lambda paths: trashed.extend(paths),
               on_error=lambda p, e: errors.append((p, e)))
    assert len(errors) == 1
    assert trashed == []
    assert folder.exists()
    if action == "copy":
        assert not (right / "folder").exists()


def test_apply_changed_delete_and_manual_direction_are_revalidated(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "both.txt", "left", NEW)
    _put(right / "both.txt", "right", OLD)
    _put(right / "extra.txt", "old")
    items = sync.scan(left, right, mode="to_right", delete_extra=True)
    next(item for item in items if item.rel == "both.txt").action = TO_LEFT
    (right / "both.txt").write_text("new right")
    (right / "extra.txt").write_text("new extra")
    errors, trashed = [], []
    sync.apply(items, left, right, on_error=lambda p, e: errors.append(p),
               trash=lambda paths: trashed.extend(paths))
    assert {p.as_posix() for p in errors} == {"both.txt", "extra.txt"}
    assert trashed == []
    assert (left / "both.txt").read_text() == "left"
    assert (right / "extra.txt").read_text() == "new extra"


def test_apply_changed_item_without_error_callback_raises(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "file", "source")
    right.mkdir()
    items = sync.scan(left, right)
    _put(right / "file", "new destination")
    with pytest.raises((OSError, ValueError)):
        sync.apply(items, left, right)
    assert (right / "file").read_text() == "new destination"


def test_apply_skips_changed_descendant_replaced_by_symlink(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "folder" / "child", "original")
    right.mkdir()
    items = sync.scan(left, right)
    child = left / "folder" / "child"
    child.unlink()
    try:
        child.symlink_to(right, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    errors = []
    sync.apply(items, left, right, on_error=lambda p, e: errors.append((p, e)))
    assert len(errors) == 1
    assert not (right / "folder").exists()


def test_apply_skips_item_when_subtree_cannot_be_rechecked(tmp_path, monkeypatch):
    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "folder" / "child", "source")
    right.mkdir()
    items = sync.scan(left, right)
    real_scandir = os.scandir

    def fail_scandir(path):
        if os.fspath(path) == os.fspath(left / "folder"):
            raise PermissionError("cannot read folder")
        return real_scandir(path)

    monkeypatch.setattr(sync.os, "scandir", fail_scandir)
    errors = []
    sync.apply(items, left, right, on_error=lambda p, e: errors.append((p, e)))
    assert len(errors) == 1
    assert isinstance(errors[0][1], OSError)
    assert not (right / "folder").exists()


def test_sync_when_scandir_stat_omits_windows_file_identity(tmp_path, monkeypatch):
    """Windows DirEntry.stat may omit st_ino/st_dev even when lstat provides them."""
    from types import SimpleNamespace

    left, right = tmp_path / "left", tmp_path / "right"
    _put(left / "file.txt", "file")
    _put(left / "folder" / "child.txt", "child")
    right.mkdir()
    real_scandir = os.scandir

    class Entry:
        def __init__(self, wrapped):
            self._wrapped = wrapped
            self.name = wrapped.name
            self.path = wrapped.path

        def stat(self, **kwargs):
            st = self._wrapped.stat(**kwargs)
            return SimpleNamespace(st_mode=st.st_mode, st_dev=0, st_ino=0,
                                   st_size=st.st_size, st_mtime=st.st_mtime,
                                   st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns)

    class Scandir:
        def __init__(self, path):
            self._wrapped = real_scandir(path)

        def __enter__(self):
            self._wrapped.__enter__()
            return iter(Entry(entry) for entry in self._wrapped)

        def __exit__(self, *args):
            return self._wrapped.__exit__(*args)

    monkeypatch.setattr(sync.os, "scandir", Scandir)
    items = sync.scan(left, right)
    sync.apply(items, left, right)
    assert (right / "file.txt").read_text() == "file"
    assert (right / "folder" / "child.txt").read_text() == "child"
