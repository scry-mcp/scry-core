"""The note a disassembled line carries from the base, apart from a person's comments. An operand
the instruction states outright is named for any line; one a register holds (`out dx, al`, the
`AH` of an `int 21h`) only for the instruction at a stop, and `Note.live` says so."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from scry_core import abbreviation
from scry_core.knowledge import KeyFault, calls
from scry_core.knowledge import keys as keyspelling
from scry_core.knowledge.index import E, Index
from scry_core.naming import Named, first_scope, named_number

Access = Literal["read", "write", ""]


@dataclass(frozen=True)
class Operand:
    """What an instruction refers to. `function`: `AH`, then `AL`, when known; `registers`: the
    stop's registers by upper-case name (`BL`, `BX`), which pick a call's variant, and which only
    the instruction at a stop has; `live`: the value came from a stop's registers, not the
    instruction's bytes."""

    kind: Literal["port", "interrupt", "address"]
    value: int
    access: Access = ""
    function: tuple[int, ...] = ()
    live: bool = False
    registers: Mapping[str, int] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Note:
    """`piece` per operand the base names, and whether any came from live registers."""

    text: str
    live: bool


def piece(named: Named, number: str) -> str:
    """What a line's note says of `named`, found at `number`: `name (number)`, or each candidate
    with what it covers and, past the listed ones, how many more and the `knowledge_find` key."""
    if not named.candidates:
        return f"{abbreviation.name_text(named)} ({number})"
    listed = [f"{abbreviation.short(c.name)} ({c.covers})" for c in named.candidates]
    if named.more:
        listed.append(f"+{named.more}, knowledge_find key={number}")
    return "ambiguous: " + " | ".join(listed)


def note(base: Index[E], scopes: str | Sequence[str], operands: Sequence[Operand], *,
         names_on: bool, installed: Collection[str] | None = None) -> Note | None:
    """The note for `operands`, or None when the base names none or the session's `names` switch
    is off. `scopes` and `installed` as `naming.candidates_for` takes them. A piece is live only
    when no operand states it outright."""
    if not names_on:
        return None
    parts: dict[str, bool] = {}
    named: dict[str, str] = {}
    for operand in operands:
        for text, live, ident in _named(base, scopes, operand, installed):
            at = named.setdefault(ident, text)
            parts[at] = parts.get(at, True) and live
    return Note("; ".join(parts), any(parts.values())) if parts else None


def _named(base: Index[E], scopes: str | Sequence[str], o: Operand,
           installed: Collection[str] | None) -> list[tuple[str, bool, str]]:
    """The pieces `o` names: text, whether a register gave it, and what tells two apart."""
    try:
        if o.kind == "port":
            got = named_number(base, "port", o.value, f"0x{o.value:02X}", scopes, installed,
                               o.access)
            if got is None:
                return []
            text = piece(got, got.number)
            return [(text, o.live, text if got.candidates else got.id)]
        if o.kind == "interrupt":
            vectors = first_scope(scopes, lambda scope: _vector(base, o.value, scope)) or []
            made = first_scope(scopes, lambda scope: _call(base, scope, o)) or []
            return [*((t, False, i) for i, t in vectors), *made]
        found = first_scope(scopes, lambda scope: base.at(o.value, scope)
                            if keyspelling.fits(o.value) else None)
        if not found:
            return []
        entry, delta = found
        shown: int | str = entry.key if not delta and ".." not in entry.key else o.value
        return [(_text(entry.name, shown, delta), o.live, entry.id)]
    except KeyFault:
        return []


def _vector(base: Index[E], value: int, scope: str) -> list[tuple[str, str]]:
    """`value`'s vector as (id, text), in each spelling it may be held under; the first that
    answers is the one the base keys it by."""
    for key in keyspelling.spellings("vector", f"0x{value:X}"):
        if found := base.get("vector", key, scope):
            return [(found.id, _text(found.name, value))]
    return []


def _call(base: Index[E], scope: str, o: Operand) -> list[tuple[str, bool, str]]:
    known = dict(o.registers)
    for name, byte in zip(("AH", "AL"), o.function, strict=False):
        known.setdefault(name, byte)
    got = calls.resolve(base, scope, o.value, known)
    if got is None:
        return []
    picked = keyspelling.span("call", got.entry.key).selector
    if not got.selected or picked is None:
        function = calls.register_value(known, "AH")
        assert function is not None
        return [(_text(got.entry.name, function), o.live, got.entry.id)]
    value = calls.register_value(known, picked.register)
    assert value is not None
    return [(_text(got.entry.name, f"{picked.register}=0x{value:02X}"), True, got.entry.id)]


def _text(name: str, number: int | str, delta: int = 0) -> str:
    shown = number if isinstance(number, str) else f"0x{number:02X}"
    return piece(Named("symbol", name, shown, delta), shown)
