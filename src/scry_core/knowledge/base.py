"""The base a server serves: its dictionaries written as rows (`scry-knowledge/2`), in the
database of `scry_core.knowledge.index`, the sealed entries only. It is loaded from the JSON
(`Base.load`, which reads the seal then) or opened from a file a build already sealed
(`Base.open`).

A load serves the entries whose every part is sealed at the seal it gives now
(`scry_core.knowledge.sealed`); a build records that decision and a file serves it as built. An
entry held back keeps only what says it exists: its id, scope, kind, key, the numbers it covers
and its device. A served entry's rows live in their own table, in the order a reply shows them
(the `doc` rows, then each emulator's notes), with the verdict each emulator gave on each `doc`
row, and the full-text index holds the rows' text beside the names. No Python object is kept per
entry: an entry and its rows are built from the database when one is asked for.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Required, TypedDict, cast

from scry_core.knowledge import callees, keys, quote, rows, sealed, shared, text
from scry_core.knowledge.index import Found, Index, files
from scry_core.knowledge.sources import SCHEMES

__all__ = ["DIRECTORY", "Base", "Cite", "EntryReply", "Found", "RowReply", "Served",
           "dictionaries", "documents", "pins_of"]

#: A package's dictionaries of rows sit in its `knowledge_rows` directory.
DIRECTORY = "knowledge_rows"
#: The rows a whole entry shows; past it the reply is cut, the notes before the `doc` rows.
ROWS_SHOWN = 24
#: What a reply calls each verdict an emulator gives on a `doc` row.
VERDICT_WORDS = {"agrees": "as documented", "differs": "differs", "absent": "absent",
                 "unfollowed": "unfollowed"}
_EMULATOR_NAMES = {"dosbox-x": "DOSBox-X", "mame": "MAME"}
_RBIL = "Ralf Brown's Interrupt List"
_TABLES = """
CREATE TABLE row (e INTEGER NOT NULL, pos INTEGER NOT NULL, n TEXT NOT NULL, subject TEXT NOT NULL,
                  party TEXT NOT NULL, vs TEXT NOT NULL, about TEXT NOT NULL,
                  variant TEXT NOT NULL, state TEXT NOT NULL, text TEXT NOT NULL,
                  cites TEXT NOT NULL, PRIMARY KEY (e, pos)) WITHOUT ROWID;
CREATE TABLE verdict (e INTEGER NOT NULL, row TEXT NOT NULL, emulator TEXT NOT NULL,
                      class TEXT NOT NULL, PRIMARY KEY (e, row, emulator)) WITHOUT ROWID;
"""


class Cite(TypedDict, total=False):
    """Where a row's lines are: a `document` (its title) or an emulator's `file`, the `lines`,
    and in a row asked by its id the `url` that opens them. Never the text."""

    document: str
    file: str
    lines: Required[str]
    url: str


class RowReply(TypedDict, total=False):
    """One row as `knowledge_find` shows it: `vs` and `row` on a note, `verdicts` (emulator to
    `VERDICT_WORDS`) on a `doc` row an emulator judged."""

    n: Required[str]
    on: Required[str]
    of: Required[str]
    vs: str
    row: str
    variant: str
    state: str
    text: Required[str]
    cites: Required[list[Cite]]
    verdicts: dict[str, str]


class EntryReply(TypedDict, total=False):
    """An entry as `knowledge_find` answers it whole, or with the one row its id names:
    `source` only for an entry no official document answers, `rows_total` when the rows are cut,
    `sources` (each place once, with its `url`) on the whole entry."""

    id: Required[str]
    kind: Required[str]
    key: Required[str]
    name: Required[str]
    scope: Required[str]
    aliases: list[str]
    access: str
    source: str
    rows: Required[list[RowReply]]
    rows_total: int
    sources: list[dict[str, str]]


@dataclass(frozen=True)
class Served:
    """One entry as the base serves it; `h` is the dictionary it was loaded from, by its place
    in the source (a loaded base) or in the file's `dictionary` table (an opened one)."""

    n: int
    id: str
    scope: str
    kind: str
    key: str
    access: str
    name: str
    aliases: tuple[str, ...]
    source: str
    h: int
    lo: int | None = None
    hi: int | None = None
    a_lo: int | None = None
    device: str = ""
    contains: tuple[str, ...] = ()

    def short(self) -> dict[str, Any]:
        """The row a list shows: `id`, `kind`, `key`, `name` and `scope`."""
        return {"id": self.id, "kind": self.kind, "key": self.key, "name": self.name,
                "scope": self.scope}


def _access(entry: rows.Entry, header: rows.Header) -> str:
    return entry.id.removeprefix(f"{header.scope}:{header.kind}:{entry.key}").lstrip(":")


def _shown(entry: rows.Entry, emulators: Sequence[str]) -> list[rows.Row]:
    """The rows in the order a reply shows them: the `doc` rows, then each emulator's notes."""
    return [r for party in ("doc", *emulators) for r in entry.rows if r.of == party]


def _verdicts(entry: rows.Entry, emulators: Sequence[str]) -> list[tuple[str, str, str]]:
    """(row, emulator, class) for each `doc` row an emulator gave a verdict on: several closures
    `agrees` on one row are one verdict."""
    docs = {r.n for r in entry.rows if r.of == "doc"}
    got: dict[tuple[str, str], str] = {}
    for r in entry.rows:
        if r.of in emulators and r.vs in rows.VERDICTS and r.row in docs:
            got.setdefault((r.row, r.of), r.vs)
    for c in entry.closed:
        if c.reason in rows.VERDICT_CLOSURES and c.party in emulators and c.row in docs:
            got.setdefault((c.row, c.party), c.reason)
    return [(n, emulator, what) for (n, emulator), what in sorted(got.items())]


def documents(source: str | Path) -> dict[str, quote.Datasheet]:
    """The document table a source's quotes name: scry-core's and the source package's own."""
    if isinstance(source, Path):
        return quote.table_for(source / "dictionary.json")
    table = quote.default_datasheets()
    beside = resources.files(source) / "knowledge_index" / "datasheets.json"
    if beside.is_file():
        table.update(quote.parse_datasheets(beside.read_text(encoding="utf-8"),
                                            f"{source}/knowledge_index/datasheets.json"))
    return table


def pins_of(texts: Iterable[str]) -> dict[str, str]:
    """The pins the dictionary rows name, each scheme once: two rows pinning a scheme
    differently cannot describe one base."""
    pins: dict[str, str] = {}
    for held in texts:
        for scheme, pin in json.loads(held).items():
            if pins.setdefault(scheme, pin) != pin:
                raise ValueError(f"the base pins {scheme} at {pins[scheme]!r} and at {pin!r}")
    return pins


def _sql_text(value: str) -> str:
    """`value` as SQL text: a view's definition takes literals, never bound parameters."""
    return "'" + value.replace("'", "''") + "'"


def _attached(path: Path, packages: Sequence[str], served: bool) -> sqlite3.Connection:
    """An in-memory database that reads `path` through `src`, its entry tables narrowed to
    `packages` (every dictionary when empty) and, when `served`, to the entries the seal served.
    The connection is `query_only` and shared with the server's worker threads, so nothing on
    it writes the file."""
    if not path.is_file():
        raise FileNotFoundError(f"no such base: {path}")
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("ATTACH DATABASE ? AS src", (str(path),))
    known = {name for (name,) in db.execute("SELECT DISTINCT package FROM src.dictionary")}
    missing = [p for p in packages if p not in known]
    if missing:
        raise ValueError(f"{path.name} holds no dictionary of {', '.join(missing)}")
    pick = ("1 = 1" if not packages
            else f"package IN ({', '.join(_sql_text(p) for p in packages)})")
    entries = f"SELECT n FROM src.entry WHERE h IN (SELECT h FROM src.dictionary WHERE {pick})"
    if served:
        entries += " AND served = 1"
    db.execute(f"CREATE TEMP VIEW entry AS SELECT * FROM src.entry WHERE n IN ({entries})")
    for table in ("alias", "relation", "device_port"):
        db.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM src.{table} "
                   f"WHERE n IN ({entries})")
    for table, column in (("row", "e"), ("verdict", "e")):
        db.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM src.{table} "
                   f"WHERE {column} IN ({entries})")
    held = f"SELECT id, scope, kind, key, lo, hi, device FROM src.held WHERE {pick}" \
        if served else "SELECT id, scope, kind, key, lo, hi, device FROM src.held WHERE 0"
    db.execute(f"CREATE TEMP VIEW held AS {held}")
    db.execute("PRAGMA query_only = ON")
    return db


def _has_fts(db: sqlite3.Connection) -> bool:
    """Whether this connection's SQLite reads the base's full-text table."""
    try:
        db.execute("SELECT rowid FROM src.entry_text LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        return False
    return True


def _fill_fallback(fallback: text.Fallback | None, db: sqlite3.Connection) -> None:
    """Index the words of the entries and rows the views serve, for a host with no FTS5: the
    fields and words the build wrote into `entry_text`."""
    assert fallback is not None
    said: dict[int, set[str]] = {}
    for n, body in db.execute("SELECT e, text FROM row"):
        said.setdefault(n, set()).update(text.words(body))
    for n, name, aliases in db.execute("SELECT n, name, aliases FROM entry"):
        fallback.add(n, {"name": set(text.words(name)),
                         "aliases": set(text.words(" ".join(json.loads(aliases)))),
                         "rows": said.get(n, set())})
    fallback.freeze()


def _header(row: Sequence[Any]) -> rows.Header:
    """A dictionary as the file records it; the parts no served lookup reads stay empty."""
    name, title, kind, scope, covers, source = row
    return rows.Header(name, title, kind, scope, covers, source, (), {}, (), (), (), {}, ())


def dictionaries(source: str | Path) -> Iterator[tuple[str, rows.Dictionary | None, list[str]]]:
    """Each dictionary of rows of a source, with its label and its faults; the callee table that
    sits beside them is not one."""
    for name, body in files(source, DIRECTORY):
        if f'"{callees.FORMAT}"' in body:
            continue
        label = f"{source}/{name}" if isinstance(source, str) else name
        yield label, *rows.parse(body, label)


class Base(Index[Served]):
    """The dictionaries of rows of `sources` (a package name, whose `knowledge_rows` directory is
    read, or a directory), the entries `lock` seals. `fts5` is None to use FTS5 where the host has
    it, False to force the index of our own. `pins` are the commit or tag each emulator is read
    at, `knowledge.shared.PINS` when not given. With no `lock`, every entry is loaded: the view
    the checks of the files take (`unfiltered`), never a server's."""

    FIELDS = ("name", "aliases", "rows")
    #: `served` is what the seal decided at build time; a base loaded from JSON always writes 1,
    #: since only the entries the lock seals reach `_insert`.
    EXTRA = ("aliases TEXT NOT NULL", "source TEXT NOT NULL",
             "served INTEGER NOT NULL DEFAULT 1")

    def __init__(self, sources: Sequence[str | Path], lock: sealed.Lock | None,
                 fts5: bool | None = None, pins: Mapping[str, str] | None = None,
                 path: Path | None = None) -> None:
        self._identify(sources, path, fts5=fts5)
        super().__init__(fts5, shared.PINS if pins is None else pins, path)
        self._db.executescript(_TABLES)
        for source in sources:
            self._read(source, lock)
        if path is not None:
            self._db.commit()
        self._finish()

    def _identify(self, sources: Sequence[str | Path], path: Path | None,
                  packages: Sequence[str] = (), fts5: bool | None = None) -> None:
        """What names a base and the dictionaries it holds, whatever opened it: the sources or
        packages, the file it serves, and the dictionaries and documents a load fills in."""
        self._sources: tuple[str | Path, ...] = tuple(sources)
        #: The built file this base serves from, when it was opened instead of loaded, and the
        #: packages its dictionaries were built from.
        self.path: Path | None = path
        self._packages: tuple[str, ...] = tuple(packages)
        self._fts5_asked: bool | None = fts5
        self.dictionaries: list[rows.Header] = []
        self.documents: dict[str, quote.Datasheet] = {}

    @classmethod
    def load(cls, *sources: str | Path, lock: sealed.Lock, fts5: bool | None = None,
             pins: Mapping[str, str] | None = None) -> Base:
        return cls(sources, lock, fts5, pins)

    @classmethod
    def open(cls, path: str | Path, sources: Sequence[str] = (), served: bool = True) -> Base:
        """The base a built file holds, served read-only from it: the dictionaries of `sources`
        (the packages it was built from; every one when empty) and, unless `served` is False,
        only the entries the seal served. The lookups are `Index`'s: the file's tables answer
        under the same names, narrowed to the entries this base serves. The entries keep the
        order the file was built in, which is no server's source order; a host whose SQLite has
        no FTS5 searches the words read back from the file."""
        held, packages = Path(path), tuple(sources)
        got = cls.__new__(cls)
        got._identify(packages, held, packages)
        db = _attached(held, packages, served)
        fts = _has_fts(db)
        got._initialize(db, pins_of(text for (text,) in db.execute(
            "SELECT pins FROM src.dictionary ORDER BY h")), "src.entry_text", fts)
        if not fts:
            _fill_fallback(got._fallback, db)
        where = ("1 = 1" if not packages
                 else f"package IN ({', '.join(_sql_text(p) for p in packages)})")
        got.dictionaries = [_header(row) for row in db.execute(
            "SELECT name, title, kind, scope, covers, source FROM src.dictionary "
            f"WHERE {where} ORDER BY h")]
        got.documents = {name: quote.Datasheet(*fields) for name, *fields in db.execute(
            "SELECT name, title, url, archive, kind, text, tool, tool_version, pdf, capture "
            f"FROM src.document WHERE {where} ORDER BY name")}
        got._count = int(db.execute("SELECT COUNT(*) FROM entry").fetchone()[0])
        return got

    def unfiltered(self) -> Base:
        """The same dictionaries with every entry loaded, sealed or not: the file without its
        `served` filter, or the JSON sources when the base was loaded from them."""
        if self.path is not None:
            return Base.open(self.path, self._packages, served=False)
        return Base(self._sources, None, self._fts5_asked, self.pins)

    def _read(self, source: str | Path, lock: sealed.Lock | None) -> None:
        try:
            self.documents.update(documents(source))
            for label, dictionary, faults in dictionaries(source):
                self.file_faults.extend(f"{label}: {f}" for f in faults)
                if dictionary is None:
                    continue
                self.dictionaries.append(dictionary.header)
                for entry in dictionary.entries:
                    self._add(dictionary, len(self.dictionaries) - 1, entry, lock)
        except (OSError, ModuleNotFoundError, ValueError) as bad:
            self.file_faults.append(f"{source}: no dictionaries could be read: {bad}")

    def _add(self, dictionary: rows.Dictionary, h: int, entry: rows.Entry,
             lock: sealed.Lock | None) -> None:
        header = dictionary.header
        span = keys.span(header.kind, entry.key)
        memory = header.kind == "memory"
        got = Served(0, entry.id, header.scope, header.kind, entry.key, _access(entry, header),
                     entry.name, entry.aliases, dictionary.source_of(entry), h, span.lo, span.hi,
                     span.lo if memory else None, entry.device)
        if lock is not None and lock.standing(dictionary, entry) != sealed.SERVED:
            self._hold(got)
            return
        clash = self._clash(got, h)
        if clash:
            self.load_faults.append(f"{header.dictionary}: {clash}")
            return
        shown = _shown(entry, dictionary.emulators)
        n = self._insert(got, h, (json.dumps(list(entry.aliases)), got.source, 1), entry.aliases,
                         {"name": entry.name, "aliases": " ".join(entry.aliases),
                          "rows": " ".join(r.text for r in shown)},
                         span.hi if memory else None)
        if n is None:
            self.load_faults.append(f"{header.dictionary}: the id {entry.id} is already an "
                                    "entry; the second is skipped")
            return
        self._db.executemany("INSERT INTO row VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (n, pos, r.n, r.on, r.of, r.vs, r.row, r.variant, r.state, r.text,
             json.dumps([[q.ref, q.lines] for q in r.quotes], separators=(",", ":")))
            for pos, r in enumerate(shown)])
        self._db.executemany("INSERT INTO verdict VALUES (?,?,?,?)",
                             [(n, *v) for v in _verdicts(entry, dictionary.emulators)])

    def _entry(self, row: Sequence[Any]) -> Served:
        n, id_, scope, kind, key, access, lo, hi, a_lo, _, name, device, h, aliases, source, _ = row
        return Served(n, id_, scope, kind, key, access, name, tuple(json.loads(aliases)), source,
                      h, lo, hi, a_lo, device)

    def _cite(self, ref: str, lines: str, whole: bool) -> Cite:
        """Where a quote is: the document's title and place, or the emulator's file and lines,
        with the URL to open; never the text."""
        scheme, file = quote.split_ref(ref)
        if scheme == "datasheet":
            held = self.documents.get(file)
            out: Cite = {"document": held.title if held else file, "lines": lines}
            url = held.url if held else ""
        elif scheme == "rbil61":
            out, url = {"document": f"{_RBIL}, {file}", "lines": lines}, SCHEMES[scheme].opens_at
        else:
            first, last = quote.span(lines)
            out = {"file": file, "lines": lines}
            pin = self.pins.get(scheme, "")
            url = (SCHEMES[scheme].opens_at.format(pin=pin, path=file)
                   + (f"#L{first}" if first == last else f"#L{first}-L{last}")) if pin else ""
        if whole and url:
            out["url"] = url
        return out

    def _rows(self, e: Served, only: str = "") -> list[RowReply]:
        verdicts: dict[str, dict[str, str]] = {}
        for n, emulator, what in self._db.execute(
                "SELECT row, emulator, class FROM verdict WHERE e = ? ORDER BY row, emulator",
                (e.n,)):
            verdicts.setdefault(n, {})[emulator] = VERDICT_WORDS[what]
        out = []
        for n, subject, party, vs, about, variant, state, said, cites in self._db.execute(
                "SELECT n, subject, party, vs, about, variant, state, text, cites FROM row "
                "WHERE e = ? AND (? = '' OR n = ?) ORDER BY pos", (e.n, only, only)):
            got: dict[str, Any] = {"n": n, "on": subject, "of": party}
            for field, value in (("vs", vs), ("row", about), ("variant", variant),
                                 ("state", state)):
                if value:
                    got[field] = value
            got["text"] = said
            got["cites"] = [self._cite(ref, lines, bool(only)) for ref, lines in json.loads(cites)]
            if n in verdicts and party == "doc":
                got["verdicts"] = verdicts[n]
            out.append(cast(RowReply, got))
        return out

    def _head(self, e: Served) -> EntryReply:
        out = cast(EntryReply, {**e.short(), "rows": []})
        if e.aliases:
            out["aliases"] = list(e.aliases)
        if e.access:
            out["access"] = e.access
        if e.source == "emulator":
            emulators = {r for (r,) in self._db.execute(
                "SELECT DISTINCT party FROM row WHERE e = ? AND party != 'doc'", (e.n,))}
            named = " and ".join(_EMULATOR_NAMES[p] for p in sorted(emulators)) or "an emulator"
            out["source"] = f"according to {named}'s source; no official document found"
        return out

    def whole(self, e: Served) -> EntryReply:
        """An entry whole: what the document says first, then each emulator's notes, each row
        with where its lines are and, on a `doc` row, each emulator's verdict; at most
        `ROWS_SHOWN` rows, the notes cut before the `doc` rows, and `sources` once each with
        the URL to open."""
        out = self._head(e)
        held = self._rows(e)
        out["rows"] = held[:ROWS_SHOWN]
        if len(held) > ROWS_SHOWN:
            out["rows_total"] = len(held)
        places: dict[str, dict[str, str]] = {}
        for ref, lines in ((c[0], c[1]) for (cites,) in self._db.execute(
                "SELECT cites FROM row WHERE e = ? ORDER BY pos", (e.n,))
                for c in json.loads(cites)):
            cited = self._cite(ref, lines, True)
            where = cited.get("document") or cited.get("file", "")
            if where not in places:
                places[where] = {"where": where, **({"url": cited["url"].split("#")[0]}
                                                    if "url" in cited else {})}
        out["sources"] = list(places.values())
        return out

    def row(self, id: str) -> EntryReply | None:
        """The row `<entry id>#<n>` with where each of its lines is, or None when there is no
        such row."""
        entry_id, mark, n = id.rpartition("#")
        e = self.by_id(entry_id) if mark and n else None
        if e is None:
            return None
        got = self._rows(e, n)
        if not got:
            return None
        out = self._head(e)
        out["rows"] = got
        return out
