"""Property-based tests for pure file-integrity and path-safety invariants."""
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from commander import (
    archive,
    checksum,
    compare,
    descriptions,
    file_encoding,
    file_parts,
    job_paths,
    ops,
    rename,
)

_SAFE_SEGMENT = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789_-가나다라마바사"),
    min_size=1,
    max_size=12,
)
_DESC_NAME = st.text(
    alphabet=st.sampled_from("abcxyz012_- 가나다"),
    min_size=1,
    max_size=16,
).filter(lambda s: s.strip() != "" and s not in {".", ".."})
_DESC_TEXT = st.text(
    alphabet=st.sampled_from("abcXYZ0123456789 _-.,!가나다라"),
    min_size=1,
    max_size=32,
).filter(lambda s: not s[0].isspace())
_REL_PARTS = st.lists(st.sampled_from(("a", "b", "c", "d")), min_size=1, max_size=3)


@given(segments=st.lists(_SAFE_SEGMENT, min_size=1, max_size=4))
def test_archive_safe_rel_accepts_safe_paths(segments: list[str]) -> None:
    rel = "/".join(segments)
    assert archive._safe_rel(rel) == rel


@given(
    prefix=st.lists(_SAFE_SEGMENT, max_size=2),
    suffix=st.lists(_SAFE_SEGMENT, max_size=2),
    kind=st.sampled_from(("backslash", "nul", "leading_slash", "dotdot", "drive")),
)
def test_archive_safe_rel_rejects_unsafe_paths(
    prefix: list[str], suffix: list[str], kind: str
) -> None:
    if kind == "backslash":
        unsafe = "/".join([*prefix, "a\\b", *suffix])
    elif kind == "nul":
        unsafe = "/".join([*prefix, "x\0y", *suffix])
    elif kind == "leading_slash":
        unsafe = "/" + "/".join([*prefix, "x", *suffix])
    elif kind == "dotdot":
        unsafe = "/".join([*prefix, "..", *suffix])
    else:
        unsafe = "/".join(["C:foo", *prefix, *suffix])
    with pytest.raises(ValueError):
        archive._safe_rel(unsafe)


@settings(max_examples=50, deadline=None)
@given(payload=st.binary(min_size=0, max_size=4096))
def test_file_encoding_round_trip(payload: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "in.bin"
        encoded = root / "in.b64"
        decoded = root / "out.bin"
        src.write_bytes(payload)
        file_encoding.convert(src, encoded, decode=False)
        file_encoding.convert(encoded, decoded, decode=True)
        assert decoded.read_bytes() == payload


@settings(max_examples=50, deadline=None)
@given(
    payload=st.binary(min_size=0, max_size=4096),
    part_size=st.integers(min_value=1, max_value=2048),
)
def test_file_parts_split_join_round_trip(payload: bytes, part_size: int) -> None:
    if len(payload) // part_size > 128:
        part_size = max(1, (len(payload) + 63) // 64)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "blob.bin"
        parts_dir = root / "parts"
        out_dir = root / "out"
        parts_dir.mkdir()
        out_dir.mkdir()
        src.write_bytes(payload)
        manifest = file_parts.split_file(src, parts_dir, part_size)
        restored = file_parts.join_file(manifest, out_dir)
        assert restored.read_bytes() == payload


@settings(max_examples=50, deadline=None)
@given(
    entries=st.dictionaries(_SAFE_SEGMENT, st.binary(max_size=512), min_size=1, max_size=6),
    algo=st.sampled_from(("sha256", "crc32")),
)
def test_checksum_round_trip(entries: dict[str, bytes], algo: str) -> None:
    # Avoid case-insensitive filename collisions on macOS/Windows filesystems.
    deduped = {name.casefold(): (name, data) for name, data in entries.items()}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths: list[Path] = []
        for name, data in deduped.values():
            p = root / f"{name}.bin"
            p.write_bytes(data)
            paths.append(p)
        text = checksum.hash_files(paths, root, algo=algo)
        parsed = checksum.parse_sfv(text) if algo == "crc32" else checksum.parse_sums(text)
        assert len(parsed) == len(paths)
        sum_file = root / ("list.sfv" if algo == "crc32" else "list.sha256")
        sum_file.write_text(text, encoding="utf-8")
        results = checksum.verify(sum_file)
        assert results and all(status == "OK" for _name, status in results)


@given(
    kind=st.sampled_from(("leading_slash", "leading_backslash", "dotdot", "nul", "drive")),
    tail=_SAFE_SEGMENT,
)
def test_checksum_safe_rel_rejects_unsafe(kind: str, tail: str) -> None:
    if kind == "leading_slash":
        bad = f"/{tail}"
    elif kind == "leading_backslash":
        bad = f"\\{tail}"
    elif kind == "dotdot":
        bad = f"sub/../{tail}"
    elif kind == "nul":
        bad = f"{tail}\0.txt"
    else:
        bad = f"C:/{tail}"
    assert not checksum._safe_rel(bad)


@settings(max_examples=50, deadline=None)
@given(
    name=_DESC_NAME,
    sibling=_DESC_NAME,
    desc=_DESC_TEXT,
    sibling_desc=_DESC_TEXT,
)
def test_descriptions_round_trip_and_preserve_sibling(
    name: str, sibling: str, desc: str, sibling_desc: str
) -> None:
    if name == sibling:
        sibling = f"{sibling}_sib"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        descriptions.write_description(root, sibling, sibling_desc)
        descriptions.write_description(root, name, desc)
        assert descriptions.read_description(root, name) == desc
        assert descriptions.read_description(root, sibling) == sibling_desc
        descriptions.write_description(root, name, "")
        assert descriptions.read_description(root, name) == ""
        assert descriptions.read_description(root, sibling) == sibling_desc


@settings(max_examples=50, deadline=None)
@given(
    stems=st.lists(_SAFE_SEGMENT, min_size=1, max_size=8, unique_by=str.casefold),
    digits=st.integers(min_value=1, max_value=5),
)
def test_rename_plan_names_counter_produces_unique_valid_targets(
    stems: list[str], digits: int
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = []
        for stem in stems:
            p = root / f"src_{stem}.txt"
            p.write_text("x", encoding="utf-8")
            paths.append(p)
        pairs = rename.plan_names(paths, name_mask="out_[C]", ext_mask="[E]", digits=digits)
        assert len(pairs) == len(paths)
        seen_keys: set[str] = set()
        for src, dst in pairs:
            assert dst.parent == root
            assert ops.is_valid_name(dst.name)
            key = ops.norm_key(dst)
            assert key not in seen_keys
            seen_keys.add(key)
            assert src.parent == root


@given(
    a=st.lists(st.text(alphabet="abcde01 ", max_size=8), max_size=20),
    b=st.lists(st.text(alphabet="abcde01 ", max_size=8), max_size=20),
)
def test_compare_side_by_side_invariants(a: list[str], b: list[str]) -> None:
    rows = compare.side_by_side(a, b)
    assert [row.left for row in rows if row.left is not None] == a
    assert [row.right for row in rows if row.right is not None] == b
    assert all(row.left == row.right for row in rows if not row.changed)


@settings(max_examples=50, deadline=None)
@given(
    reads_a=st.lists(_REL_PARTS, max_size=3),
    writes_a=st.lists(_REL_PARTS, max_size=3),
    reads_b=st.lists(_REL_PARTS, max_size=3),
    writes_b=st.lists(_REL_PARTS, max_size=3),
)
def test_job_paths_conflict_symmetry_and_readonly(
    reads_a: list[list[str]],
    writes_a: list[list[str]],
    reads_b: list[list[str]],
    writes_b: list[list[str]],
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def to_paths(items: list[list[str]]) -> list[Path]:
            return [root.joinpath(*parts) for parts in items]

        ra, wa, rb, wb = to_paths(reads_a), to_paths(writes_a), to_paths(reads_b), to_paths(writes_b)
        ab = job_paths.conflicting_paths(ra, wa, rb, wb)
        ba = job_paths.conflicting_paths(rb, wb, ra, wa)
        assert bool(ab) == bool(ba)
        assert job_paths.conflicting_paths(ra, (), rb, ()) is None
