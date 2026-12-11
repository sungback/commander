import os
import sys
import threading

import pytest

from commander import ops, transfer
from commander.transfer import Cancelled, Control, Stats


@pytest.fixture
def tree(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "d" / "deep").mkdir(parents=True)
    dst.mkdir()
    (src / "a.txt").write_text("aaa")
    (src / "d" / "b.txt").write_text("bb")
    (src / "d" / "deep" / "c.txt").write_text("c")
    return src, dst


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_copy_reports_bytes_and_keeps_metadata(tree):
    src, dst = tree
    os.utime(src / "a.txt", (1_000_000_000, 1_000_000_000))
    stats = Stats()
    transfer.transfer([src / "a.txt", src / "d"], dst, stats=stats)
    assert _files(dst) == ["a.txt", "d/b.txt", "d/deep/c.txt"]
    assert (stats.total_bytes, stats.total_items) == (6, 3)
    assert (stats.done_bytes, stats.done_items) == (6, 3) and not stats.scanning
    assert (dst / "a.txt").stat().st_mtime == 1_000_000_000
    assert _files(src) == ["a.txt", "d/b.txt", "d/deep/c.txt"]


def test_existing_folder_is_merged_with_per_file_decisions(tree):
    src, dst = tree
    (dst / "d" / "deep").mkdir(parents=True)
    (dst / "d" / "keep.txt").write_text("keep")
    (dst / "d" / "b.txt").write_text("old")
    (dst / "d" / "deep" / "c.txt").write_text("old")
    asked = []

    def decide(s, d):
        asked.append(d.name)
        return {"b.txt": "skip", "c.txt": "overwrite"}[d.name]

    stats = Stats()
    transfer.transfer([src / "d"], dst, on_conflict=decide, stats=stats)
    assert asked == ["b.txt", "c.txt"]  # the folders themselves merge without asking
    assert (dst / "d" / "keep.txt").read_text() == "keep"
    assert (dst / "d" / "b.txt").read_text() == "old"
    assert (dst / "d" / "deep" / "c.txt").read_text() == "c"
    assert stats.done_bytes == stats.total_bytes == 3

    transfer.transfer([src / "d"], dst, on_conflict=lambda s, d: "rename")
    assert (dst / "d" / "b (2).txt").read_text() == "bb"
    with pytest.raises(FileExistsError):
        transfer.transfer([src / "a.txt", src / "a.txt"], dst)


def test_move_merges_and_leaves_skipped_items_behind(tree):
    src, dst = tree
    (dst / "d").mkdir()
    (dst / "d" / "b.txt").write_text("old")
    transfer.transfer([src / "a.txt", src / "d"], dst, move=True, on_conflict=lambda s, d: "skip")
    assert not (src / "a.txt").exists() and (dst / "a.txt").read_text() == "aaa"
    assert (dst / "d" / "deep" / "c.txt").read_text() == "c"
    assert _files(src) == ["d/b.txt"] and (dst / "d" / "b.txt").read_text() == "old"


def test_move_across_volumes_falls_back_to_copy_and_delete(tree, monkeypatch):
    src, dst = tree

    def no_rename(*_):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(transfer.os, "rename", no_rename)
    monkeypatch.setattr(transfer._Run, "_rename", staticmethod(lambda s, d: False))
    stats = Stats()
    transfer.transfer([src / "a.txt", src / "d"], dst, move=True, stats=stats)
    assert _files(dst) == ["a.txt", "d/b.txt", "d/deep/c.txt"]
    assert list(src.iterdir()) == [] and stats.done_bytes == 6


def test_errors_are_reported_and_other_files_continue(tree):
    src, dst = tree
    errors = []
    stats = Stats()
    transfer.transfer([src / "missing", src / "d"], dst, stats=stats,
                      on_error=lambda p, e: errors.append((p.name, type(e).__name__)))
    assert errors == [("missing", "FileNotFoundError")]
    assert _files(dst) == ["d/b.txt", "d/deep/c.txt"]
    with pytest.raises(ValueError):
        transfer.transfer([src / "d"], src / "d" / "deep")
    with pytest.raises(ValueError):  # onto itself
        transfer.transfer([src / "a.txt"], src, on_conflict=lambda s, d: "overwrite")
    assert (src / "a.txt").read_text() == "aaa"


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX symlinks and FIFOs")
def test_links_are_copied_as_links_and_special_files_refused(tree):
    src, dst = tree
    (src / "d" / "ghost").symlink_to(src / "nowhere")  # dangling links are copied as links
    os.mkfifo(src / "d" / "pipe")  # special files are refused, never opened
    errors = []
    stats = Stats()
    transfer.transfer([src / "d"], dst, stats=stats,
                      on_error=lambda p, e: errors.append((p.name, type(e).__name__)))
    assert errors == [("pipe", "OSError")]
    assert (dst / "d" / "ghost").is_symlink() and _files(dst) == ["d/b.txt", "d/deep/c.txt"]
    assert stats.done_items == stats.total_items == 4


def test_overwrite_replaces_across_types(tree):
    src, dst = tree
    (dst / "a.txt").mkdir()
    (dst / "a.txt" / "inner").write_text("x")
    (dst / "d").write_text("i am a file")
    transfer.transfer([src / "a.txt", src / "d"], dst, on_conflict=lambda s, d: "overwrite")
    assert (dst / "a.txt").read_text() == "aaa" and (dst / "d" / "b.txt").read_text() == "bb"


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX symlinks")
def test_link_creation_failure_preserves_existing_destination(tree, monkeypatch):
    src, dst = tree
    (src / "link").symlink_to("target")
    (dst / "link").write_text("original")

    def fail(*args, **kwargs):
        raise OSError("link creation failed")

    monkeypatch.setattr(transfer.os, "symlink", fail)
    with pytest.raises(OSError, match="link creation failed"):
        transfer.transfer([src / "link"], dst, on_conflict=lambda *_: "overwrite")
    assert (dst / "link").read_text() == "original"
    assert sorted(p.name for p in dst.iterdir()) == ["link"]


@pytest.mark.parametrize("source_directory", [True, False])
@pytest.mark.parametrize("failure", ["copy", "install"])
def test_type_change_failure_preserves_destination(tree, monkeypatch, source_directory, failure):
    src, dst = tree
    source = src / ("d" if source_directory else "a.txt")
    destination = dst / source.name
    if source_directory:
        destination.write_text("original")
    else:
        destination.mkdir()
        (destination / "original").write_text("original")

    if failure == "copy":
        monkeypatch.setattr(transfer._Run, "_copy_file", lambda *_: (_ for _ in ()).throw(OSError("copy failed")))
    else:
        real_rename = transfer._rename_noreplace

        def fail_install(a, b):
            if os.fspath(a).endswith(os.sep + "new"):
                raise OSError("install failed")
            return real_rename(a, b)

        monkeypatch.setattr(transfer, "_rename_noreplace", fail_install)
    with pytest.raises(OSError):
        transfer.transfer([source], dst, on_conflict=lambda *_: "overwrite")
    original = destination if source_directory else destination / "original"
    assert original.read_text() == "original"
    assert source.exists()
    assert sorted(p.name for p in dst.iterdir()) == [source.name]


@pytest.mark.parametrize("source_directory", [True, False])
def test_move_overwrite_across_types_removes_source_after_copy(tree, source_directory):
    src, dst = tree
    source = src / ("d" if source_directory else "a.txt")
    destination = dst / source.name
    if source_directory:
        destination.write_text("old")
    else:
        destination.mkdir()
    transfer.transfer([source], dst, move=True, on_conflict=lambda *_: "overwrite")
    assert not source.exists()
    assert (destination / "b.txt" if source_directory else destination).read_text() == (
        "bb" if source_directory else "aaa")


def test_type_change_retains_backup_when_restore_fails(tree, monkeypatch):
    src, dst = tree
    destination = dst / "d"
    destination.write_text("original")
    real_rename = transfer._rename_noreplace

    def fail_install_and_restore(a, b):
        if os.fspath(a).endswith((os.sep + "new", os.sep + "old")):
            raise OSError("rename failed")
        return real_rename(a, b)

    monkeypatch.setattr(transfer, "_rename_noreplace", fail_install_and_restore)
    with pytest.raises(OSError, match="backup retained at"):
        transfer.transfer([src / "d"], dst, on_conflict=lambda *_: "overwrite")
    backups = list(dst.glob(".commander-*/old"))
    assert len(backups) == 1 and backups[0].read_text() == "original"
    assert (src / "d" / "b.txt").read_text() == "bb"


def test_type_change_concurrent_destination_keeps_both_items(tree, monkeypatch):
    src, dst = tree
    destination = dst / "d"
    destination.write_text("original")
    real_rename = transfer._rename_noreplace

    def create_competing_file(a, b):
        if os.fspath(a).endswith(os.sep + "new"):
            destination.write_text("new external file")
        return real_rename(a, b)

    monkeypatch.setattr(transfer, "_rename_noreplace", create_competing_file)
    with pytest.raises(OSError, match="backup retained at"):
        transfer.transfer([src / "d"], dst, on_conflict=lambda *_: "overwrite")
    assert destination.read_text() == "new external file"
    backups = list(dst.glob(".commander-*/old"))
    assert len(backups) == 1 and backups[0].read_text() == "original"
    assert (src / "d" / "b.txt").read_text() == "bb"


@pytest.mark.parametrize("change", ["new", "modified"])
def test_type_change_move_source_change_during_copy_preserves_both(tree, monkeypatch, change):
    src, dst = tree
    destination = dst / "d"
    destination.write_text("original destination")
    real_copy = transfer._Run._copy_file
    changed = False

    def copy_and_change(run, source, target, st):
        nonlocal changed
        real_copy(run, source, target, st)
        if not changed:
            changed = True
            if change == "new":
                (src / "d" / "external").write_text("new external file")
            else:
                source.write_text("modified externally")

    monkeypatch.setattr(transfer._Run, "_copy_file", copy_and_change)
    with pytest.raises(OSError, match="source changed during copy"):
        transfer.transfer([src / "d"], dst, move=True, on_conflict=lambda *_: "overwrite")
    assert destination.read_text() == "original destination"
    if change == "new":
        assert (src / "d" / "external").read_text() == "new external file"
    else:
        assert any(p.read_text() == "modified externally" for p in (src / "d").rglob("*") if p.is_file())


@pytest.mark.parametrize("change", ["new", "modified"])
def test_type_change_move_preserves_source_changed_after_install(tree, monkeypatch, change):
    src, dst = tree
    destination = dst / "d"
    destination.write_text("original destination")
    real_rename = transfer._rename_noreplace

    def install_and_change(a, b):
        real_rename(a, b)
        if os.fspath(a).endswith(os.sep + "new"):
            if change == "new":
                (src / "d" / "external").write_text("new external file")
            else:
                (src / "d" / "b.txt").write_text("modified externally")

    monkeypatch.setattr(transfer, "_rename_noreplace", install_and_change)
    with pytest.raises(OSError):
        transfer.transfer([src / "d"], dst, move=True, on_conflict=lambda *_: "overwrite")
    if change == "new":
        assert (src / "d" / "external").read_text() == "new external file"
    else:
        assert (src / "d" / "b.txt").read_text() == "modified externally"
    assert (destination / "b.txt").read_text() == "bb"


def test_cancel_mid_file_leaves_no_partial_file(tree, monkeypatch):
    src, dst = tree
    monkeypatch.setattr(transfer, "CHUNK", 4)
    (src / "big.bin").write_bytes(b"0123456789abcdef")
    (dst / "big.bin").write_text("original")
    control = Control()
    stats = Stats()

    real_checkpoint = control.checkpoint

    def checkpoint():
        if stats.done_bytes >= 4:
            control.cancel()
        real_checkpoint()

    control.checkpoint = checkpoint
    with pytest.raises(Cancelled):
        transfer.transfer([src / "big.bin"], dst, on_conflict=lambda s, d: "overwrite",
                          stats=stats, control=control)
    assert (dst / "big.bin").read_text() == "original"  # untouched until the copy completes
    assert [p.name for p in dst.iterdir()] == ["big.bin"]


def test_pause_blocks_until_resumed(tree):
    src, dst = tree
    control = Control()
    control.pause()
    assert control.paused
    t = threading.Thread(target=transfer.transfer, args=([src / "a.txt"], dst),
                         kwargs={"control": control})
    t.start()
    t.join(0.2)
    assert t.is_alive() and not (dst / "a.txt").exists()
    control.resume()
    t.join(5)
    assert not t.is_alive() and (dst / "a.txt").read_text() == "aaa"
    control.pause()
    control.cancel()  # cancelling wakes a paused transfer
    with pytest.raises(Cancelled):
        control.checkpoint()


def test_size_cache_invalidated(tree):
    src, dst = tree
    ops.set_cached_size(dst, 123)
    transfer.transfer([src / "a.txt"], dst)
    assert ops.get_cached_size(dst) is None


def test_transfer_overwrites_readonly_destination(tree):
    import stat

    src, dst = tree
    dst_file = dst / "a.txt"
    dst_file.write_text("old")
    dst_file.chmod(stat.S_IREAD)

    transfer.transfer([src / "a.txt"], dst, on_conflict=lambda _s, _d: "overwrite")
    assert dst_file.read_text() == "aaa"



@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_copy_preserves_existing_part_file(tree, monkeypatch, outcome):
    src, dst = tree
    original = dst / "a.txt"
    original.write_text("old destination")
    sibling = dst / "a.txt.commander-part"
    sibling.write_text("valuable sibling")
    control = Control()
    if outcome == "failure":
        def fail_replace(*_args):
            raise OSError("replace failed")
        monkeypatch.setattr(transfer.os, "replace", fail_replace)
    elif outcome == "cancel":
        real_checkpoint = control.checkpoint
        calls = 0

        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 4:
                control.cancel()
            real_checkpoint()
        control.checkpoint = checkpoint
    if outcome == "success":
        transfer.transfer([src / "a.txt"], dst, on_conflict=lambda *_: "overwrite", control=control)
        assert original.read_text() == "aaa"
    else:
        with pytest.raises(OSError if outcome == "failure" else Cancelled):
            transfer.transfer([src / "a.txt"], dst, on_conflict=lambda *_: "overwrite", control=control)
        assert original.read_text() == "old destination"
    assert sibling.read_text() == "valuable sibling"
    assert sorted(p.name for p in dst.iterdir()) == ["a.txt", "a.txt.commander-part"]


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX symlinks")
def test_copy_does_not_follow_existing_part_symlink(tree, tmp_path):
    src, dst = tree
    valuable = tmp_path / "valuable"
    valuable.write_text("untouched")
    sibling = dst / "a.txt.commander-part"
    sibling.symlink_to(valuable)
    transfer.transfer([src / "a.txt"], dst)
    assert (dst / "a.txt").read_text() == "aaa"
    assert sibling.is_symlink() and valuable.read_text() == "untouched"


def test_transfer_duplicate_same_folder(tree):
    src, _dst = tree
    # File duplication
    transfer.transfer([src / "a.txt"], src, duplicate=True)
    assert (src / "a (2).txt").read_text() == "aaa"
    transfer.transfer([src / "a.txt"], src, duplicate=True)
    assert (src / "a (3).txt").read_text() == "aaa"
    transfer.transfer([src / "a (2).txt"], src, duplicate=True)
    assert (src / "a (4).txt").read_text() == "aaa"

    # Directory duplication
    transfer.transfer([src / "d"], src, duplicate=True)
    assert (src / "d (2)" / "b.txt").read_text() == "bb"
    assert (src / "d (2)" / "deep" / "c.txt").read_text() == "c"
