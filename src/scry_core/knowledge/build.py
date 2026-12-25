"""The knowledge base as one SQLite file, and the check that a file is the one its manifest
describes: `python -m scry_core.knowledge.build`.

The builder reads the JSON dictionaries of the knowledge trees (the layout scry-kb's harness
calls `KB_TREES`: one directory per tree, each holding `src/<package>/knowledge_rows`), loads
them through `Base` with no lock so that every entry and its rows are read, and writes the
result in one file: every dictionary and every entry whole, with its rows, cites, verdicts,
aliases, the seal's `served` state, the documents its quotes name, the pins and the full-text
index. Nothing is left to the loader's own compilation, so a server serves the file `Base.open`
reads and never re-reads the JSON at import. The seal is applied here, once: `served` is what
the dictionary's lock decided, and `unfiltered()` reads the same file without the filter.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scry_core.knowledge import base, keys, quote, rows, sealed, shared
from scry_core.knowledge.quote import Invalid

__all__ = ["FORMAT", "SCHEMA", "TREES", "build", "check", "main", "packages"]

FORMAT = "scry-kb-manifest/1"
SCHEMA = 1
#: The trees of the `KB_TREES` layout, in the order the file holds their dictionaries.
TREES = ("scry-core", "scry-dosbox-x", "scry-mame")
LOCK = Path("knowledge_index") / "rows-lock.json"

_TABLES = """
CREATE TABLE dictionary (
  h INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, title TEXT NOT NULL, kind TEXT NOT NULL,
  scope TEXT NOT NULL, covers TEXT NOT NULL, source TEXT NOT NULL, package TEXT NOT NULL,
  parts TEXT NOT NULL, pins TEXT NOT NULL);
CREATE TABLE document (
  package TEXT NOT NULL, name TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  archive TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, tool TEXT NOT NULL,
  tool_version TEXT NOT NULL, pdf TEXT NOT NULL, capture TEXT NOT NULL,
  PRIMARY KEY (package, name));
"""


def packages(root: Path) -> list[Path]:
    """Each tree's package directory under the `KB_TREES` layout at `root`."""
    out: list[Path] = []
    for tree in TREES:
        found = sorted(p for p in (Path(root) / tree / "src").glob("*/knowledge_rows")
                       if p.is_dir())
        if len(found) != 1:
            raise Invalid(f"{Path(root) / tree}: one src/<package>/knowledge_rows, "
                          f"found {len(found)}")
        out.append(found[0].parent)
    return out


def _dictionaries(package: Path) -> tuple[sealed.Lock, list[tuple[rows.Header,
                                                                  rows.Dictionary]]]:
    """The dictionaries a package holds, whole, and the lock that seals them."""
    lock_file = package / LOCK
    if not lock_file.is_file():
        raise Invalid(f"{package.name}: no {LOCK}; the seal decides what is served")
    lock = sealed.read_lock(lock_file)
    out = []
    for label, dictionary, faults in base.dictionaries(package / base.DIRECTORY):
        if faults:
            raise Invalid("; ".join(f"{label}: {fault}" for fault in faults))
        assert dictionary is not None
        out.append((dictionary.header, dictionary))
    if not out:
        raise Invalid(f"{package.name}: no dictionary of rows")
    return lock, out


def _held(header: rows.Header, dictionary: rows.Dictionary, package: str,
          lock: sealed.Lock, served: list[str], held: list[tuple[object, ...]]) -> None:
    """Sorts each entry of `dictionary`: its id into `served`, or the row `held` keeps of it."""
    for entry in dictionary.entries:
        if lock.standing(dictionary, entry) == sealed.SERVED:
            served.append(entry.id)
            continue
        span = keys.span(header.kind, entry.key)
        held.append((entry.id, header.scope, header.kind, entry.key, span.lo, span.hi,
                     entry.device, package))


def _documents(sources: Sequence[Path]) -> dict[str, dict[str, quote.Datasheet]]:
    """Each package's document table, by package name, refused when two packages hold one
    document in two forms: a base serving both would answer a quote with one of them."""
    tables = {package.name: base.documents(package) for package in sources}
    seen: dict[str, quote.Datasheet] = {}
    for package, table in tables.items():
        for name, held in table.items():
            if seen.setdefault(name, held) != held:
                raise Invalid(f"{name}: {package} and another package hold the document in "
                              "two forms")
    return dict(tables.items())


def _manifest(db_path: Path, out: dict[str, Any]) -> dict[str, Any]:
    """What the file holds, measured from the file itself."""
    db = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        totals = dict(zip(("entries", "served", "held"), (
            db.execute("SELECT COUNT(*) FROM entry").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM entry WHERE served = 1").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM held").fetchone()[0]), strict=True))
        dictionaries = [
            {"name": name, "package": package, "kind": kind, "scope": scope,
             "entries": total, "served": served_}
            for name, package, kind, scope, total, served_ in db.execute(
                "SELECT d.name, d.package, d.kind, d.scope, COUNT(e.n), "
                "COALESCE(SUM(e.served), 0) FROM dictionary d "
                "LEFT JOIN entry e ON e.h = d.h GROUP BY d.h ORDER BY d.h")]
        pins = base.pins_of(text for (text,) in
                            db.execute("SELECT pins FROM dictionary ORDER BY h"))
    finally:
        db.close()
    return {
        "dictionaries": dictionaries,
        "integrity": integrity,
        "pins": pins,
        "schema": version,
        "sha256": _sha256(db_path),
        "bytes": db_path.stat().st_size,
        **out,
        "totals": totals,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build(sources: Sequence[Path], out: Path) -> dict[str, Any]:
    """Write the base of `sources` (each a package directory holding `knowledge_rows/`) into
    `out`, and answer its manifest. The file is rebuilt from scratch: the same sources give the
    same bytes."""
    pins = dict(shared.PINS)
    sources = [Path(source) for source in sources]
    read = [_dictionaries(package) for package in sources]
    served: list[str] = []
    held: list[tuple[object, ...]] = []
    for package, (lock, dictionaries) in zip(sources, read, strict=True):
        for header, dictionary in dictionaries:
            _held(header, dictionary, package.name, lock, served, held)
    documents = _documents(sources)
    out = Path(out)
    out.unlink(missing_ok=True)
    base_rows = base.Base(tuple(package / base.DIRECTORY for package in sources), None,
                          pins=pins, path=out)
    faults = base_rows.faults()
    if not faults and not base_rows.uses_fts5:
        faults = ["this host's SQLite has no FTS5: the file would carry no full-text index"]
    headers = list(base_rows.dictionaries)
    parsed = [header for _, dictionaries in read for header, _ in dictionaries]
    base_rows.close()
    if not faults and [h.dictionary for h in headers] != [h.dictionary for h in parsed]:
        faults = ["the load read other dictionaries than the parse: the build cannot name them"]
    if faults:
        out.unlink(missing_ok=True)
        raise Invalid("; ".join(faults))
    db = sqlite3.connect(out)
    try:
        db.executescript(_TABLES)
        db.execute("ALTER TABLE held ADD COLUMN package TEXT NOT NULL DEFAULT ''")
        known = [
            (header, dictionary, package.name)
            for package, (_, dictionaries) in zip(sources, read, strict=True)
            for header, dictionary in dictionaries]
        db.executemany("INSERT INTO dictionary VALUES (?,?,?,?,?,?,?,?,?,?)", [
            (h, header.dictionary, header.title, header.kind, header.scope, header.covers,
             header.source, package, json.dumps(sealed.parts(dictionary)),
             json.dumps(pins, sort_keys=True))
            for h, (header, dictionary, package) in enumerate(known)])
        db.executemany("INSERT INTO document VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (package, name, document.title, document.url, document.archive, document.kind,
             document.text, document.tool, document.tool_version, document.pdf,
             document.capture)
            for package, table in sorted(documents.items())
            for name, document in sorted(table.items())])
        db.executemany("INSERT INTO held VALUES (?,?,?,?,?,?,?,?)", held)
        db.execute("UPDATE entry SET served = 0")
        db.executemany("UPDATE entry SET served = 1 WHERE id = ?",
                       [(id_,) for id_ in sorted(served)])
        db.commit()
        db.execute(f"PRAGMA user_version = {SCHEMA}")
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()
    return _manifest(out, {"format": FORMAT, "sources": [p.name for p in sources]})


def check(db_path: Path, manifest_path: Path) -> list[str]:
    """What differs between the file at `db_path` and the manifest at `manifest_path`, one line
    each; empty when the file is the one the manifest describes."""
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as bad:
        raise Invalid(f"{Path(manifest_path).name}: {bad}") from bad
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise Invalid(f"{Path(manifest_path).name} is not a `{FORMAT}` document")
    if not Path(db_path).is_file():
        raise Invalid(f"no such base: {Path(db_path)}")
    out: list[str] = []
    got = _manifest(Path(db_path), {})
    for name in ("schema", "integrity", "totals", "dictionaries", "pins", "bytes", "sha256"):
        if got.get(name) != manifest.get(name):
            out.append(f"{name}: the file has {got.get(name)!r} and the manifest "
                       f"{manifest.get(name)!r}")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ask = argparse.ArgumentParser(
        prog="build", description="Build the knowledge base into one SQLite file, or check a "
        "file against its manifest.",
        epilog="Exit 0 built, or the file is the one the manifest describes; 1 the file and "
               "the manifest differ; 2 a bad option; 3 a source, a file or a lock that could "
               "not be read (INVALID).")
    ask.add_argument("--trees", type=Path, help=f"the KB_TREES root: {', '.join(TREES)}")
    ask.add_argument("--out", type=Path, help="the file to write")
    ask.add_argument("--manifest", type=Path, help="where to write the manifest, or the one to "
                     "compare with")
    ask.add_argument("--check", type=Path, metavar="DB", help="a built file to compare with "
                     "`--manifest`")
    got = ask.parse_args(argv)
    try:
        if got.check is not None:
            if got.manifest is None:
                raise Invalid("`--check` takes the manifest to compare with, as `--manifest`")
            differences = check(got.check, got.manifest)
            for line in differences:
                print(f"- {line}")
            if differences:
                return 1
            print(f"{got.check.name}: the file is the one {got.manifest.name} describes")
            return 0
        if got.trees is None or got.out is None:
            raise Invalid("`--trees` and `--out` name the sources and the file to write")
        manifest = build(packages(got.trees), got.out)
        if got.manifest is not None:
            got.manifest.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n",
                                    encoding="utf-8", newline="\n")
        totals = manifest["totals"]
        print(f"{got.out.name}: {totals['entries']} entries, {totals['served']} served, "
              f"{totals['held']} held back, sha256 {manifest['sha256']}")
        return 0
    except (Invalid, OSError, ValueError, sqlite3.Error) as bad:
        print(f"INVALID: {bad}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
