"""`scry_core.knowledge.build`: the base as one SQLite file, the loader that serves it, and the
check that a file is the one its manifest describes."""

from __future__ import annotations

import json
import runpy
import shutil
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from null_server import a_named, write_rows

import scry_core.knowledge.build as build_module
from scry_core.knowledge import base, quote, sealed, shared
from scry_core.knowledge.build import build, check, main, packages
from scry_core.knowledge.index import Index
from scry_core.knowledge.quote import Invalid

CORE = Path(__file__).resolve().parent.parent / "src" / "scry_core"
SEALED = "pic8259:command:0xE0..0xE7"
OPEN = "pic8259:command:0x20..0x27"
WORDS = ("bottom", "rotate", "specific eoi", "icw*", "mode")


def a_package(root: Path, name: str, lock: dict[str, Any] | None = None) -> Path:
    """A package directory with a `knowledge_index` holding `lock`, or no lock at all."""
    package = root / name
    (package / "knowledge_index").mkdir(parents=True)
    if lock is not None:
        (package / "knowledge_index" / "rows-lock.json").write_text(json.dumps(lock),
                                                                    encoding="utf-8")
    return package


def an_empty_lock() -> dict[str, Any]:
    return {"format": sealed.LOCK_FORMAT, "sealed": {}}


@pytest.fixture(scope="module")
def core_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """scry-core's own dictionaries, built once: chips, cpus and their documents."""
    out = tmp_path_factory.mktemp("built") / "scry-core.sqlite"
    build([CORE], out)
    return out


def test_the_file_serves_exactly_what_the_json_serves(core_file: Path) -> None:
    opened = base.Base.open(core_file, ("scry_core",))
    loaded = base.Base(("scry_core",), shared.rows_lock())
    assert loaded.faults() == [] and opened.faults() == []
    assert (len(opened), opened.held_back) == (len(loaded), loaded.held_back)
    assert opened.ids() == loaded.ids()
    assert (opened.kinds(), opened.scopes()) == (loaded.kinds(), loaded.scopes())
    assert opened.pins == loaded.pins and opened.documents == loaded.documents
    assert [(h.dictionary, h.kind, h.scope) for h in opened.dictionaries] == [
        (h.dictionary, h.kind, h.scope) for h in loaded.dictionaries]
    for id_ in loaded.ids():
        theirs = loaded.by_id(id_)
        mine = opened.by_id(id_)
        assert mine is not None and theirs is not None
        assert opened.whole(mine) == loaded.whole(theirs), id_
        for row in loaded.whole(theirs)["rows"]:
            assert opened.row(f"{id_}#{row['n']}") == loaded.row(f"{id_}#{row['n']}")
    for words in WORDS:
        found, want = opened.search(words=words, limit=50), loaded.search(words=words, limit=50)
        assert [e.id for e in found.entries] == [e.id for e in want.entries], words
        assert (found.total, found.examined) == (want.total, want.examined), words


def test_the_built_base_keeps_each_entrys_device(tmp_path: Path) -> None:
    package = a_package(tmp_path, "boards", an_empty_lock())
    write_rows(package / "knowledge_rows", "ports", "port", "ibm-pc", [
        a_named("0x220..0x22F", "Sound Blaster Pro", placed=True, device="sblaster")])
    out = tmp_path / "devices.sqlite"
    build([package], out)
    db = sqlite3.connect(out)
    for table in ("entry", "held"):
        assert [d for (d,) in db.execute(f"SELECT device FROM {table}")] == ["sblaster"], table
    db.close()
    opened = base.Base.open(out, ("boards",), served=False)
    assert [e.device for e in opened.entries()] == ["sblaster"]


def test_a_device_that_is_no_device_name_is_a_fault(tmp_path: Path) -> None:
    write_rows(tmp_path, "ports", "port", "ibm-pc", [
        a_named("0x220", "card", placed=True, device="Sound Blaster")])
    assert any("device" in fault for fault in base.Base((tmp_path,), None).faults())


def test_the_built_base_is_asked_from_another_thread(core_file: Path) -> None:
    """A server opens its base on one thread; the SDK runs each tool body on a worker thread."""
    opened = base.Base.open(core_file, ("scry_core",))
    id_ = opened.ids()[0]
    seen: list[str] = []
    errors: list[BaseException] = []

    def ask() -> None:
        try:
            found = opened.by_id(id_)
            assert found is not None
            seen.extend(opened.ids())
        except BaseException as bad:
            errors.append(bad)

    worker = threading.Thread(target=ask)
    worker.start()
    worker.join()
    assert errors == []
    assert seen


def test_the_filter_is_the_whole_of_what_a_base_serves(core_file: Path) -> None:
    loaded = base.Base(("scry_core",), shared.rows_lock())
    every = base.Base.open(core_file, ("scry_core",), served=False)
    assert len(every) == len(loaded.unfiltered())
    assert every.ids() == loaded.unfiltered().ids()
    assert every.held_back == 0
    assert base.Base.open(core_file).ids() == loaded.ids()


def test_an_address_is_answered_from_the_file_as_from_the_json(tmp_path: Path) -> None:
    package = a_package(tmp_path, "fixture_package", an_empty_lock())
    write_rows(package / "knowledge_rows", "memory", "memory", "ibm-pc", [
        a_named("0x449", "video mode", placed=True),
        a_named("0x400..0x4FF", "BIOS data area", placed=True)])
    out = tmp_path / "fixture.sqlite"
    build([package], out)
    opened = base.Base.open(out, ("fixture_package",), served=False)
    loaded = base.Base((package / "knowledge_rows",), None)
    assert len(opened) == len(loaded) == 2
    for address in (0x400, 0x449, 0x450, 0x4FF, 0x500):
        mine, theirs = opened.at(address), loaded.at(address)
        assert (mine is None) == (theirs is None), address
        if mine and theirs:
            assert (mine[0].id, mine[1]) == (theirs[0].id, theirs[1]), address


def test_the_seal_decides_at_build_what_the_file_serves(tmp_path: Path) -> None:
    package = a_package(tmp_path, "sealed_package",
                        json.loads((Path(__file__).parent / "fixtures" / "knowledge" /
                                    "null-rows-lock.json").read_text(encoding="utf-8")))
    shutil.copytree(Path(__file__).parent / "fixtures" / "knowledge" / "null-rows",
                    package / "knowledge_rows")
    out = tmp_path / "sealed.sqlite"
    manifest = build([package], out)
    assert manifest["totals"] == {"entries": 2, "served": 1, "held": 1}
    opened = base.Base.open(out, ("sealed_package",))
    assert opened.ids() == [SEALED] and opened.held_back == 1
    assert opened.unconfirmed(id=OPEN) == [OPEN] and opened.by_id(OPEN) is None
    assert opened.unconfirmed(kind="command", key="0x20") == [OPEN]
    assert opened.held_scopes() == ["pic8259"]
    unfiltered = opened.unfiltered()
    assert OPEN in unfiltered.ids() and unfiltered.held_back == 0


def test_the_same_sources_give_the_same_bytes(tmp_path: Path) -> None:
    first = tmp_path / "first.sqlite"
    second = tmp_path / "second.sqlite"
    one = build([CORE], first)
    two = build([CORE], second)
    assert one["sha256"] == two["sha256"]


def test_a_package_with_no_lock_is_refused(tmp_path: Path) -> None:
    package = a_package(tmp_path, "unsealed_package")
    write_rows(package / "knowledge_rows", "memory", "memory", "ibm-pc",
               [a_named("0x449", "video mode", placed=True)])
    with pytest.raises(Invalid) as refused:
        build([package], tmp_path / "no.sqlite")
    assert "rows-lock" in str(refused.value)


def test_a_file_is_the_one_its_manifest_describes(tmp_path: Path, core_file: Path) -> None:
    manifest = build([CORE], tmp_path / "again.sqlite")
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert check(tmp_path / "again.sqlite", path) == []
    with pytest.raises(Invalid):
        check(tmp_path / "missing.sqlite", path)


def test_a_row_changed_after_the_build_is_a_difference_the_check_names(
        tmp_path: Path, core_file: Path) -> None:
    db = tmp_path / "changed.sqlite"
    manifest = build([CORE], db)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    con = sqlite3.connect(db)
    con.execute("UPDATE row SET text = text || ' changed' WHERE e = 1 AND pos = 0")
    con.commit()
    con.close()
    differences = check(db, path)
    assert differences
    assert any(line.startswith("sha256:") for line in differences)


def test_the_three_trees_are_read_by_the_kbtrees_layout(tmp_path: Path) -> None:
    for tree, package in (("scry-core", "scry_core"), ("scry-dosbox-x", "scry_dosbox_x"),
                          ("scry-mame", "scry_mame")):
        (tmp_path / tree / "src" / package / "knowledge_rows").mkdir(parents=True)
    assert packages(tmp_path) == [
        tmp_path / "scry-core" / "src" / "scry_core",
        tmp_path / "scry-dosbox-x" / "src" / "scry_dosbox_x",
        tmp_path / "scry-mame" / "src" / "scry_mame"]


def tree_root(tmp_path: Path) -> Path:
    """A `KB_TREES` layout of three packages, each one dictionary nobody sealed."""
    root = tmp_path / "trees"
    for tree, package, scope, key in (
            ("scry-core", "scry_core", "pc-ibm", "0x449"),
            ("scry-dosbox-x", "scry_dosbox_x", "pc-dos", "0x61"),
            ("scry-mame", "scry_mame", "z80", "0x10")):
        folder = root / tree / "src" / package
        a_package(folder.parent, package, an_empty_lock())
        entries = [a_named(key, "a memory area", placed=True)]
        write_rows(folder / "knowledge_rows", f"{package}-memory", "memory", scope, entries)
    return root


def test_the_command_builds_and_checks_a_file_of_the_three_trees(tmp_path: Path) -> None:
    root = tree_root(tmp_path)
    db, manifest = tmp_path / "base.sqlite", tmp_path / "manifest.json"
    assert main(["--trees", str(root), "--out", str(db), "--manifest", str(manifest)]) == 0
    assert db.is_file() and manifest.is_file()
    assert main(["--check", str(db), "--manifest", str(manifest)]) == 0
    con = sqlite3.connect(db)
    con.execute("UPDATE entry SET name = name || ' changed'")
    con.commit()
    con.close()
    assert main(["--check", str(db), "--manifest", str(manifest)]) == 1


def test_the_command_refuses_a_check_with_no_manifest(core_file: Path, tmp_path: Path) -> None:
    assert main(["--check", str(core_file)]) == 3


def test_the_file_is_narrowed_to_the_packages_a_server_serves(tmp_path: Path) -> None:
    root = tree_root(tmp_path)
    out = tmp_path / "base.sqlite"
    build(packages(root), out)
    everything = base.Base.open(out, served=False)
    mame = base.Base.open(out, ("scry_mame",), served=False)
    assert len(everything) == 3 and len(mame) == 1
    assert mame.scopes() == ["z80"]
    with pytest.raises(ValueError) as refused:
        base.Base.open(out, ("no_such_package",))
    assert "no_such_package" in str(refused.value)


def test_a_view_carries_the_dictionaries_of_the_packages_it_serves(tmp_path: Path) -> None:
    root = tree_root(tmp_path)
    out = tmp_path / "base.sqlite"
    build(packages(root), out)
    mame = base.Base.open(out, ("scry_mame",), served=False)
    assert [header.dictionary for header in mame.dictionaries] == ["scry_mame-memory"]
    assert [header.dictionary for header in base.Base.open(out, served=False).dictionaries] == [
        "scry_core-memory", "scry_dosbox_x-memory", "scry_mame-memory"]


def test_a_host_without_fts5_searches_the_words_read_from_the_file(
        core_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "_has_fts", lambda db: False)
    opened = base.Base.open(core_file, ("scry_core",))
    loaded = base.Base(("scry_core",), shared.rows_lock(), fts5=False)
    assert not opened.uses_fts5 and loaded.uses_fts5 is False
    for words in WORDS:
        assert [e.id for e in opened.search(words=words, limit=50).entries] == [
            e.id for e in loaded.search(words=words, limit=50).entries], words


def test_a_view_carries_the_documents_of_the_packages_it_serves(tmp_path: Path) -> None:
    root = tree_root(tmp_path)
    extra = {"title": "A fixture document", "url": "https://example.com/a",
             "archive": "https://example.com/b", "class": "maker-datasheet", "text": "layer",
             "tool": "pdftotext", "tool_version": "1", "pdf": "a" * 64, "capture": "b" * 64}
    (root / "scry-core" / "src" / "scry_core" / "knowledge_index" / "datasheets.json").write_text(
        json.dumps({"format": quote.DATASHEETS_FORMAT,
                    "datasheets": {"fixture.txt": extra}}), encoding="utf-8")
    out = tmp_path / "base.sqlite"
    build(packages(root), out)
    core = base.Base.open(out, ("scry_core",), served=False)
    mame = base.Base.open(out, ("scry_mame",), served=False)
    assert "fixture.txt" in core.documents and "fixture.txt" not in mame.documents
    assert "fixture.txt" in base.Base.open(out, served=False).documents



def a_memory_package(root: Path, name: str) -> Path:
    """A package with one dictionary of a memory area and an empty lock."""
    package = a_package(root, name, an_empty_lock())
    write_rows(package / "knowledge_rows", f"{name}-memory", "memory", "ibm-pc",
               [a_named("0x449", "video mode", placed=True)])
    return package


def test_a_file_nobody_built_is_no_base(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        base.Base.open(tmp_path / "missing.sqlite")


def test_two_dictionaries_pinning_a_scheme_differently_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as refused:
        base.pins_of(['{"mame": "one"}', '{"mame": "another"}'])
    assert "mame" in str(refused.value)


def test_a_tree_that_is_not_the_kbtrees_layout_names_what_it_expects(tmp_path: Path) -> None:
    (tmp_path / "scry-core" / "src").mkdir(parents=True)
    with pytest.raises(Invalid) as refused:
        packages(tmp_path)
    assert "knowledge_rows" in str(refused.value)


def test_a_dictionary_with_a_fault_stops_the_build(tmp_path: Path) -> None:
    package = a_memory_package(tmp_path, "faulty_package")
    (package / "knowledge_rows" / "broken.json").write_text('{"format": "scry-knowledge/2",',
                                                            encoding="utf-8")
    with pytest.raises(Invalid) as refused:
        build([package], tmp_path / "faulty.sqlite")
    assert "broken.json" in str(refused.value)


def test_a_package_with_no_dictionary_stops_the_build(tmp_path: Path) -> None:
    package = a_package(tmp_path, "empty_package", an_empty_lock())
    (package / "knowledge_rows").mkdir()
    with pytest.raises(Invalid) as refused:
        build([package], tmp_path / "empty.sqlite")
    assert "no dictionary" in str(refused.value)


def test_two_packages_holding_one_document_in_two_forms_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "packages"
    for name, url in (("first_package", "https://example.com/a"),
                      ("second_package", "https://example.com/b")):
        package = a_memory_package(root, name)
        held = {"title": "A fixture document", "url": url, "archive": f"{url}-archive",
                "class": "maker-datasheet", "text": "layer", "tool": "pdftotext",
                "tool_version": "1", "pdf": "a" * 64, "capture": "b" * 64}
        (package / "knowledge_index" / "datasheets.json").write_text(
            json.dumps({"format": quote.DATASHEETS_FORMAT,
                        "datasheets": {"fixture.txt": held}}), encoding="utf-8")
    with pytest.raises(Invalid) as refused:
        build([root / "first_package", root / "second_package"], tmp_path / "two.sqlite")
    assert "fixture.txt" in str(refused.value)


def test_a_build_refuses_what_the_loader_could_not_serve(tmp_path: Path) -> None:
    package = a_package(tmp_path, "clashing_package", an_empty_lock())
    for name in ("first", "second"):
        write_rows(package / "knowledge_rows", f"{name}-memory", "memory", "ibm-pc",
                   [a_named("0x449", "video mode", placed=True)])
    out = tmp_path / "clashing.sqlite"
    with pytest.raises(Invalid) as refused:
        build([package], out)
    assert "already an entry" in str(refused.value)
    assert not out.exists()


def test_a_host_without_fts5_builds_no_base(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Index, "_create_fts", lambda self: False)
    package = a_memory_package(tmp_path, "plain_package")
    with pytest.raises(Invalid) as refused:
        build([package], tmp_path / "plain.sqlite")
    assert "FTS5" in str(refused.value)


def test_a_build_whose_two_reads_disagree_names_no_dictionary(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dictionaries are read once to sort the seal and once by the loader; a file that
    changes between the two is refused, never written with names the loader never saw."""
    package = a_memory_package(tmp_path, "changing_package")
    real, calls = base.dictionaries, []

    def once_then_nothing(source: Any) -> Any:
        calls.append(source)
        if len(calls) == 1:
            yield from real(source)

    monkeypatch.setattr(base, "dictionaries", once_then_nothing)
    out = tmp_path / "changing.sqlite"
    with pytest.raises(Invalid) as refused:
        build([package], out)
    assert "other dictionaries" in str(refused.value)
    assert not out.exists()


def test_the_check_refuses_a_manifest_it_cannot_read(tmp_path: Path, core_file: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(Invalid):
        check(core_file, broken)
    other = tmp_path / "other.json"
    other.write_text('{"format": "not this one"}', encoding="utf-8")
    with pytest.raises(Invalid):
        check(core_file, other)


def test_the_command_builds_without_a_manifest_and_refuses_a_missing_argument(
        tmp_path: Path) -> None:
    root = tree_root(tmp_path)
    assert main(["--trees", str(root), "--out", str(tmp_path / "no-manifest.sqlite")]) == 0
    assert main([]) == 3
    assert main(["--check", str(tmp_path / "no-manifest.sqlite"),
                 "--manifest", str(tmp_path / "missing.json")]) == 3


def test_the_module_runs_as_a_command(tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", [
        "build", "--trees", str(tree_root(tmp_path)), "--out", str(tmp_path / "run.sqlite")])
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(str(build_module.__file__), run_name="__main__")
    assert ended.value.code == 0
