"""`scry_core.notes`: the note a disassembled line carries from the base, for the operands a server
parsed, kept to what the base names and to what the instruction states or the registers hold."""

from __future__ import annotations

from pathlib import Path

import pytest
from null_server import a_named, a_row, rows_of, write_rows

from scry_core import notes
from scry_core.knowledge.base import Base
from scry_core.knowledge.index import E, Index
from scry_core.notes import Note, Operand


def a_call(key: str, name: str) -> dict[str, object]:
    return {"key": key, "name": name, "regions": [], "closed": [],
            "rows": [a_row(1, "is", f"The function {name}."), a_row(2, "out AX", "The result.")]}


@pytest.fixture
def base(tmp_path: Path) -> Base:
    write_rows(tmp_path, "vectors", "vector", "ibm-pc", [
        a_named("0x21", "DOS"), a_named("0x10", "video BIOS")])
    write_rows(tmp_path, "memory", "memory", "ibm-pc", [
        a_named("0x449", "video mode", placed=True),
        a_named("0x400..0x4FF", "BIOS data area", placed=True)])
    write_rows(tmp_path, "ports", "port", "ibm-pc", [
        a_named("0x3C8", "DAC write address", access="write", placed=True),
        a_named("0x3C8", "DAC address, read back", access="read", placed=True),
        a_named("0x61", "speaker control", placed=True)])
    write_rows(tmp_path, "calls", "call", "ibm-pc", [
        a_call("0x21/0x4C", "exit"), a_call("0x21/0x4D", "get return code")])
    loaded = Base((tmp_path,), None)
    assert loaded.faults() == []
    return loaded


def _note(base: Index[E], *operands: Operand) -> Note | None:
    return notes.note(base, "ibm-pc", operands, names_on=True)


def test_with_the_names_off_no_operand_has_a_note(base: Base) -> None:
    for operand in (Operand("port", 0x3C8, "write"), Operand("interrupt", 0x21),
                    Operand("address", 0x449), Operand("interrupt", 0x21, function=(0x4C,),
                                                       live=True)):
        assert notes.note(base, "ibm-pc", [operand], names_on=True) is not None
        assert notes.note(base, "ibm-pc", [operand], names_on=False) is None


def test_a_port_the_instruction_states_is_named_for_the_access_it_makes(base: Base) -> None:
    assert _note(base, Operand("port", 0x3C8, "write")) == Note("DAC write address (0x3C8)", False)
    assert _note(base, Operand("port", 0x3C8, "read")) == \
        Note("DAC address, read back (0x3C8)", False)


def test_a_port_with_one_entry_for_both_accesses_is_named_whichever_the_line_makes(
        base: Base) -> None:
    assert _note(base, Operand("port", 0x61, "write")) == Note("speaker control (0x61)", False)
    assert _note(base, Operand("port", 0x61)) == Note("speaker control (0x61)", False)


def test_an_interrupt_is_named_by_its_vector_and_by_its_function_when_the_registers_say(
        base: Base) -> None:
    assert _note(base, Operand("interrupt", 0x21)) == Note("DOS (0x21)", False)
    assert _note(base, Operand("interrupt", 0x21, function=(0x4C,), live=True)) == \
        Note("DOS (0x21); exit (0x4C)", True)
    assert _note(base, Operand("interrupt", 0x21, function=(0x4D, 0x01))) == \
        Note("DOS (0x21); get return code (0x4D)", False)


def test_a_vector_is_named_by_the_spelling_its_base_holds_it_under(tmp_path: Path) -> None:
    """A dictionary keys a vector either by its number or by its slot's address, and both answer
    the one number the instruction states."""
    write_rows(tmp_path, "m68000-vectors", "vector", "m68000", [a_named("2", "bus error")])
    write_rows(tmp_path, "m6809-vectors", "vector", "m6809", [a_named("0xFFF2", "SWI3")])
    loaded = Base((tmp_path,), None)
    assert loaded.faults() == []
    assert notes.note(loaded, "m68000", [Operand("interrupt", 0x02)], names_on=True) == \
        Note("bus error (0x02)", False)
    assert notes.note(loaded, "m6809", [Operand("interrupt", 0xFFF2)], names_on=True) == \
        Note("SWI3 (0xFFF2)", False)


def test_an_address_the_instruction_names_outright_is_named_with_how_far_in_it_is(
        base: Base) -> None:
    assert _note(base, Operand("address", 0x449)) == Note("video mode (0x449)", False)
    assert _note(base, Operand("address", 0x450)) == Note("BIOS data area+0x50 (0x450)", False)


def test_an_address_is_shown_as_the_base_keys_it_and_not_as_its_linear_form(
        tmp_path: Path) -> None:
    """DOS makes 0040:0049 the same byte as 0x449; the note names the byte the way its dictionary
    does, and a range still shows where inside it the address sits."""
    write_rows(tmp_path, "bda", "memory", "ibm-pc", [
        a_named("0040:0049", "video mode", placed=True),
        a_named("0x417..0x418", "keyboard flags", placed=True)])
    base = Base((tmp_path,), None)
    assert base.faults() == []
    assert _note(base, Operand("address", 0x449)) == Note("video mode (0040:0049)", False)
    assert _note(base, Operand("address", 0x417)) == Note("keyboard flags (0x417)", False)
    assert _note(base, Operand("address", 0x418)) == Note("keyboard flags+0x1 (0x418)", False)


def test_what_the_base_cannot_name_is_left_out_and_a_line_naming_nothing_has_no_note(
        base: Base) -> None:
    assert _note(base, Operand("port", 0x999, "write"), Operand("interrupt", 0x77,
                                                               function=(1,)),
                 Operand("address", 0x7FFF0)) is None
    assert _note(base) is None
    assert _note(base, Operand("port", 0x999), Operand("port", 0x61)) == \
        Note("speaker control (0x61)", False)


def test_a_line_says_it_was_named_from_live_registers_only_when_one_of_its_notes_was(
        base: Base) -> None:
    both = _note(base, Operand("port", 0x3C8, "write"), Operand("port", 0x61, live=True))
    assert both == Note("DAC write address (0x3C8); speaker control (0x61)", True)
    assert _note(base, Operand("port", 0x61), Operand("port", 0x61, live=True)) == \
        Note("speaker control (0x61)", False), "the same name stated outright is not live"


def test_only_the_piece_a_register_gave_is_live_whichever_order_the_operands_come_in(
        base: Base) -> None:
    static, live = Operand("port", 0x61), Operand("port", 0x61, live=True)
    assert _note(base, static, live) == _note(base, live, static) == \
        Note("speaker control (0x61)", False)
    vector_only = Operand("interrupt", 0x21, function=(0x99,), live=True)
    assert _note(base, vector_only) == Note("DOS (0x21)", False), \
        "the vector is in the instruction's bytes, only the function came from registers"


@pytest.mark.parametrize("operand", [Operand("port", -1), Operand("port", 2**60),
                                     Operand("address", -5), Operand("address", 2**63),
                                     Operand("address", 2**64), Operand("interrupt", 0x1FF),
                                     Operand("interrupt", -1)])
def test_a_value_no_key_can_spell_names_nothing_and_raises_nothing(
        base: Base, operand: Operand) -> None:
    assert _note(base, operand) is None



def test_a_variant_is_named_in_a_note_only_when_the_instruction_at_a_stop_holds_its_register(
        tmp_path: Path) -> None:
    write_rows(tmp_path, "vectors", "vector", "ibm-pc", [a_named("0x10", "video BIOS")])
    write_rows(tmp_path, "calls", "call", "ibm-pc", [
        a_call("0x10/0x12", "alternate select"), a_call("0x10/0x12/BL=0x36", "video refresh")])
    base = Base((tmp_path,), None)
    assert base.faults() == []
    at_stop = Operand("interrupt", 0x10, function=(0x12,), live=True,
                      registers={"BL": 0x36})
    assert _note(base, at_stop) == Note("video BIOS (0x10); video refresh (BL=0x36)", True)
    assert _note(base, Operand("interrupt", 0x10, function=(0x12,), live=True)) == \
        Note("video BIOS (0x10); alternate select (0x12)", True)
    assert _note(base, Operand("interrupt", 0x10, function=(0x12,),
                               registers={"BL": 0x99})) == \
        Note("video BIOS (0x10); alternate select (0x12)", False)
    assert _note(base, Operand("interrupt", 0x10, registers={"AX": 0x1200})) == \
        Note("video BIOS (0x10); alternate select (0x12)", False)
    assert _note(base, Operand("interrupt", 0x10, registers={"AH": 0x12, "BL": 0x36})) == \
        Note("video BIOS (0x10); video refresh (BL=0x36)", True), \
        "a variant a register picked is live even when the operand does not say so"
    assert _note(base, Operand("interrupt", 0x10, function=(0x13,),
                               registers={"AH": 0x12, "BL": 0x36})) == \
        Note("video BIOS (0x10); video refresh (BL=0x36)", True), "the stop's registers win"


def test_a_base_of_rows_notes_the_call_a_line_makes(tmp_path: Path) -> None:
    rows = rows_of(tmp_path, "call.json", "family.json")
    assert notes.note(rows, "dos", [Operand("interrupt", 0x21, function=(0x5A,))],
                      names_on=True) == Note("create temp file (0x5A)", False)
    assert notes.note(rows, "video", [Operand("interrupt", 0x10, function=(0x12,),
                                              registers={"BL": 0x31})],
                      names_on=True) == Note("palette loading (BL=0x31)", True)


def test_a_base_of_rows_names_an_address_its_memory_entry_covers(tmp_path: Path) -> None:
    rows = rows_of(tmp_path, "memory.json")
    assert _note(rows, Operand("address", 0x449)) == Note("video mode (0x449)", False)
