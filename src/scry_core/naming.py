"""What a number is called in a reply: the `names` block, the names in a summary, and `Guarded`,
which keeps a server's namer from failing the call it names. The `names` argument of `start`
turns the reply's names off."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import astuple, dataclass, field
from typing import Annotated, Any, NotRequired, Protocol, TypeVar

from pydantic import Field as Described
from typing_extensions import TypedDict

from scry_core import abbreviation
from scry_core.knowledge import KINDS as BASE_KINDS
from scry_core.knowledge import calls
from scry_core.knowledge.index import E, Index

#: What a name can be of: a kind of the base, or a symbol of the program.
KINDS = (*BASE_KINDS, "symbol")
BLOCK_MAX = 24
#: The candidates of one number a reply lists; the rest are only counted.
CANDIDATES_MAX = 3
A = TypeVar("A")
#: A reply's `names` item names the call's own arguments under `given.<argument>`.
GIVEN = "given."

ARGUMENT = ("Name the numbers a reply shows: a port, interrupt, address or key gets its name in "
            "the reply's `names`, its summary and a disassembled line's note. `false` leaves "
            "replies bare.")
ASK = ("`names`: `false` leaves a reply's numbers bare, with no `names` field, no name in its "
       "summary and no note on a disassembled line.")
Switch = Annotated[bool, Described(description=ARGUMENT)]


@dataclass(frozen=True)
class Candidate:
    """One of the things a number can be: what it `covers` (a base entry's key, a map row's range);
    `id` and `device` from a base entry, `access` when it answers one direction only."""

    name: str
    covers: str
    id: str = ""
    device: str = ""
    access: str = ""


@dataclass(frozen=True)
class Named:
    """What one number is called. `delta`: bytes past the start of a symbol or a range; `id` and
    `device`: the base entry and its device, when a namer gives them; `shown`: how a tool's
    summary spells the number, when that differs. An ambiguous number has two or three
    `candidates`, the first one giving `name` and `id`, and `more` it counts but does not list."""

    kind: str
    name: str
    number: str
    delta: int = 0
    id: str = ""
    device: str = ""
    shown: str = field(default="", compare=False)
    candidates: tuple[Candidate, ...] = ()
    more: int = 0


class CandidateItem(TypedDict):
    """One candidate of a `names` item."""

    name: str
    covers: str
    id: NotRequired[str]
    device: NotRequired[str]
    access: NotRequired[str]


class NameItem(TypedDict):
    """One item of a reply's `names`."""

    field: str
    number: str
    kind: str
    name: str
    delta: NotRequired[int]
    id: NotRequired[str]
    device: NotRequired[str]
    candidates: NotRequired[list[CandidateItem]]
    candidates_total: NotRequired[int]


class NamesFailed(TypedDict):
    """What `status` says once a namer failed."""

    count: int
    last: str


class Namer(Protocol):
    """Reads only what the server holds in memory, never the emulator: it runs under the lock."""

    def arguments(self, tool: str, given: Mapping[str, Any]) -> Mapping[str, Named]:
        """Per argument, what its value is called; an argument it cannot name is absent."""

    def reply(self, tool: str, reply: Mapping[str, Any]) -> Sequence[tuple[str, Named]]:
        """Per number field of this reply, by its `Field.path`; never changes the reply."""


@dataclass(frozen=True)
class Field:
    """A number field of a reply: `path` (`a.b`, `a[].b` for each item of a list), the `kind` it is
    named as, and `shown`, how the summary spells it when that differs (`INT {:02X}`)."""

    path: str
    kind: str
    shown: str = ""


@dataclass(frozen=True)
class Seen:
    """A number the walk found, at the field's `path`."""

    path: str
    field: Field
    value: int | str

    @property
    def spelled(self) -> str:
        """The number as the summary spells it, or empty when as the field does."""
        if not self.field.shown or isinstance(self.value, str):
            return ""
        try:
            return self.field.shown.format(self.value)
        except (ValueError, IndexError, KeyError):
            return ""


def walk(reply: Mapping[str, Any], fields: Sequence[Field]) -> Iterator[Seen]:
    """Each number `reply` holds at the `fields`' paths, field by field."""
    for f in fields:
        for value in _at(reply, f.path.split(".")):
            if isinstance(value, str) and value or isinstance(value, int) and \
                    not isinstance(value, bool):
                yield Seen(f.path, f, value)


def _at(node: Any, parts: Sequence[str]) -> Iterator[Any]:
    if not parts:
        yield node
        return
    head, rest = parts[0], parts[1:]
    many = head.endswith("[]")
    key = head[:-2] if many else head
    if not isinstance(node, Mapping) or key not in node:
        return
    child = node[key]
    if not many:
        yield from _at(child, rest)
    elif isinstance(child, list):
        for each in child:
            yield from _at(each, rest)


def _checked(found: Iterable[tuple[str, Named]]) -> list[tuple[str, Named]]:
    """What a namer answered, or `ValueError` for what names nothing."""
    out = list(found)
    for path, n in out:
        if not (isinstance(path, str) and path and isinstance(n, Named)
                and n.kind in KINDS and all(isinstance(t, str) for t in (
                    n.name, n.number, n.id, n.device, n.shown))
                and n.name.strip() and n.number.strip() and isinstance(n.delta, int)
                and not isinstance(n.delta, bool) and n.delta >= 0 and _ambiguity_holds(n)):
            raise ValueError(f"a namer answered {path!r}: {n!r}, which names nothing")
    return out


def _ambiguity_holds(n: Named) -> bool:
    if not n.candidates:
        return n.more == 0
    listed = 1 < len(n.candidates) <= CANDIDATES_MAX
    return listed and isinstance(n.more, int) and n.more >= 0 and all(
        isinstance(c, Candidate) and all(isinstance(t, str) for t in astuple(c))
        and c.name.strip() and c.covers.strip() for c in n.candidates)


def distinct(seen: Iterable[tuple[str, Named]]) -> list[tuple[str, Named]]:
    """The first of each distinct fact; every `given.<argument>` stays, a demo reads each."""
    held: set[tuple[str, str, str, str, int, tuple[Candidate, ...], int]] = set()
    out: list[tuple[str, Named]] = []
    for path, n in seen:
        key = (n.number, n.kind, n.name, n.id, n.delta, n.candidates, n.more)
        if key not in held or path.startswith(GIVEN):
            held.add(key)
            out.append((path, n))
    return out


def item(path: str, n: Named) -> NameItem:
    """`n` as an item of a reply's `names`."""
    made: NameItem = {"field": path, "number": n.number, "kind": n.kind, "name": n.name}
    if n.delta:
        made["delta"] = n.delta
    if n.id:
        made["id"] = n.id
    if n.device:
        made["device"] = n.device
    if n.candidates:
        made["candidates"] = [_candidate_item(c) for c in n.candidates]
        made["candidates_total"] = len(n.candidates) + n.more
    return made


def _candidate_item(c: Candidate) -> CandidateItem:
    made: CandidateItem = {"name": c.name, "covers": c.covers}
    if c.id:
        made["id"] = c.id
    if c.device:
        made["device"] = c.device
    if c.access:
        made["access"] = c.access
    return made


def block(seen: Iterable[tuple[str, Named]]) -> tuple[list[NameItem], int]:
    """The items of a reply's `names` (`BLOCK_MAX` at most) and how many more were named."""
    every = distinct(seen)
    return [item(p, n) for p, n in every[:BLOCK_MAX]], max(0, len(every) - BLOCK_MAX)


def arguments_of(items: object) -> dict[str, Named]:
    """The names of a call's own arguments, from a reply's `names` items `given.<argument>`."""
    out: dict[str, Named] = {}
    if not isinstance(items, list):
        return out
    for each in items:
        if not (isinstance(each, Mapping) and isinstance(each.get("field"), str)
                and each["field"].startswith(GIVEN)):
            continue
        try:
            listed = tuple(Candidate(c["name"], c["covers"], c.get("id", ""),
                                     c.get("device", ""), c.get("access", ""))
                           for c in each.get("candidates", ()))
            more = max(0, each.get("candidates_total", 0) - len(listed)) if listed else 0
            n = Named(each["kind"], each["name"], each["number"], each.get("delta", 0),
                      each.get("id", ""), each.get("device", ""), candidates=listed, more=more)
            _checked([(each["field"], n)])
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
        out.setdefault(each["field"][len(GIVEN):], n)
    return out


def named_call(base: Index[E], scopes: str | Sequence[str], interrupt: int,
               registers: Mapping[str, int]) -> Named | None:
    """What `INT interrupt` is called given a stop's `registers`; the number is the entry's key."""
    got = first_scope(scopes, lambda scope: calls.resolve(base, scope, interrupt, registers))
    if got is None:
        return None
    return Named("call", got.entry.name, got.entry.key, id=got.entry.id)


def of_candidates(kind: str, number: str, candidates: Sequence[Candidate], *, more: int = 0,
                  shown: str = "") -> Named | None:
    """`number` named from its `candidates`, ambiguous when there is more than one; None when
    there is none. The first `CANDIDATES_MAX` are listed and the rest counted with `more`, the
    ones the caller counts without listing."""
    if not candidates:
        return None
    first, many = candidates[0], len(candidates) > 1
    listed = tuple(candidates[:CANDIDATES_MAX])
    return Named(kind, first.name, number, id=first.id, shown=shown,
                 candidates=listed if many else (),
                 more=more + len(candidates) - len(listed) if many else 0)


def in_scopes(scopes: str | Sequence[str]) -> tuple[str, ...]:
    """A server's scopes, the one that applies to its machine first."""
    return (scopes,) if isinstance(scopes, str) else tuple(scopes)


def first_scope(scopes: str | Sequence[str], ask: Callable[[str], A]) -> A | None:
    """What `ask` answers for the first scope it answers anything for: the machine's own scope
    replaces the later ones."""
    for scope in in_scopes(scopes):
        if found := ask(scope):
            return found
    return None


def candidates_for(base: Index[E], kind: str, value: int, scopes: str | Sequence[str],
                   installed: Collection[str] | None = None, access: str = ""
                   ) -> tuple[list[Candidate], int]:
    """What `value` can be, and how many entries are left beyond those listed.

    The first scope with an entry covering `value` replaces the later ones. An `access` of `read`
    or `write` discards the other direction. When an entry's device is in `installed`, only those
    of installed devices stay; `None` (unknown) or no installed candidate keeps every one. A
    device is listed once, by its narrowest entry."""
    held = first_scope(scopes, lambda scope: base.covering(kind, value, (scope,))) or []
    left = [e for e in held if not access or e.access in ("", access)]
    if installed is not None and (present := [e for e in left if e.device in installed]):
        left = present
    devices: set[str] = set()
    listed: list[Candidate] = []
    for e in left:
        if e.device in devices:
            continue
        if e.device:
            devices.add(e.device)
        listed.append(Candidate(e.name, e.key, e.id, e.device, e.access))
    return listed, len(left) - len(listed)


def named_number(base: Index[E], kind: str, value: int, number: str,
                 scopes: str | Sequence[str], installed: Collection[str] | None = None,
                 access: str = "", shown: str = "") -> Named | None:
    """`value`, printed as `number`, by the entries of `kind` that cover it, or None."""
    listed, more = candidates_for(base, kind, value, scopes, installed, access)
    return of_candidates(kind, number, listed, more=more, shown=shown)


def _whole(token: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![0-9A-Za-z_]){re.escape(token)}(?![0-9A-Za-z_])")


def in_summary(summary: str, named: Iterable[Named]) -> str:
    """`summary` with ` (name)` after the first whole occurrence of each number it prints."""
    inserts: dict[int, str] = {}
    for n in named:
        found = _whole(n.shown or n.number).search(summary)
        if found is None or found.end() in inserts:
            continue
        label = abbreviation.name_text(n) + (", ambiguous" if n.candidates else "")
        if not summary.startswith(f" ({label})", found.end()):
            inserts[found.end()] = f" ({label})"
    out, at = [], 0
    for end in sorted(inserts):
        out += [summary[at:end], inserts[end]]
        at = end
    return "".join([*out, summary[at:]])


@dataclass(frozen=True)
class Closed:
    """A reply's summary and `names` once named."""

    summary: str
    names: list[NameItem]
    cut: int


class Guarded:
    """A namer that never fails the call it names: a raise, or an answer that names nothing, gives
    no names and is counted for `status`, never said in the call's own reply."""

    def __init__(self, namer: Namer) -> None:
        self._namer = namer
        self._count = 0
        self._last = ""

    def failed(self) -> NamesFailed | None:
        """None while there has been no failure."""
        return {"count": self._count, "last": self._last} if self._count else None

    def _failure(self, e: Exception) -> None:
        self._count += 1
        self._last = f"{type(e).__name__}: {e}"

    def arguments(self, tool: str, given: Mapping[str, Any]) -> Mapping[str, Named]:
        try:
            named = self._namer.arguments(tool, given)
            _checked((GIVEN + a, n) for a, n in named.items())
            return dict(named)
        except Exception as e:  # a name never fails the call it names
            self._failure(e)
            return {}

    def close(self, tool: str, reply: Mapping[str, Any], arguments: Mapping[str, Named],
              summary: str) -> Closed:
        """The reply's names and summary; as given, with no names, when the namer failed."""
        try:
            seen = [(GIVEN + a, n) for a, n in arguments.items()]
            seen += _checked(self._namer.reply(tool, reply))
            every = distinct(seen)
            items, cut = block(every)
            return Closed(in_summary(summary, (n for _, n in every)), items, cut)
        except Exception as e:  # a name never fails the call it names
            self._failure(e)
            return Closed(summary, [], 0)
