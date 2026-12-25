"""A number that can mean several things: `Index.covering`, what `scry_core.naming` keeps and
discards of it, and how a note, a summary and the `names` block say so."""

from __future__ import annotations

from pathlib import Path

import pytest
from null_server import a_named, a_row, write_rows
from pydantic import TypeAdapter

from scry_core import naming, notes
from scry_core.knowledge.base import Base
from scry_core.naming import Candidate, Named
from scry_core.notes import Note, Operand


def a_port(key: str, name: str, **fields: str) -> dict[str, object]:
    return a_named(key, name, placed=True, **fields)


@pytest.fixture
def base(tmp_path: Path) -> Base:
    write_rows(tmp_path, "keyboard", "port", "ibm-pc", [
        a_port("0x60..0x6F", "keyboard controller", device="motherboard")])
    write_rows(tmp_path, "sound", "port", "ibm-pc", [
        a_port("0x220..0x22F", "Sound Blaster Pro", device="sblaster"),
        a_port("0xC0", "DMA 2", device="motherboard")])
    write_rows(tmp_path, "dsp", "port", "ibm-pc", [
        a_port("0x22C..0x22D", "DSP write", device="sblaster")])
    write_rows(tmp_path, "scanner", "port", "ibm-pc", [a_port("0x22C", "GS-IF scanner")])
    write_rows(tmp_path, "tandy", "port", "tandy", [a_port("0xC0..0xC7", "Tandy sound")])
    write_rows(tmp_path, "crowd", "port", "ibm-pc", [
        a_port("0x300..0x30F", "network card")])
    for n, width in enumerate(("0x300..0x301", "0x300..0x303", "0x300..0x307", "0x300")):
        write_rows(tmp_path, f"crowd{n}", "port", "ibm-pc", [a_port(width, f"card {n}")])
    write_rows(tmp_path, "one-way", "port", "ibm-pc", [
        a_port("0x3C8", "DAC write address", access="write"),
        a_port("0x3C8", "DAC read back", access="read")])
    loaded = Base((tmp_path,), None)
    assert loaded.faults() == []
    return loaded


def _note(base: Base, value: int, scopes: object = "ibm-pc", access: notes.Access = "",
          installed: set[str] | None = None) -> str:
    found = notes.note(base, scopes, [Operand("port", value, access)],  # type: ignore[arg-type]
                       names_on=True, installed=installed)
    return "" if found is None else found.text


def test_covering_is_every_range_that_holds_the_value_narrowest_first_then_load_order(
        base: Base) -> None:
    assert [e.name for e in base.covering("port", 0x22C, ("ibm-pc",))] == [
        "GS-IF scanner", "DSP write", "Sound Blaster Pro"]
    assert [e.key for e in base.covering("port", 0x22C, ("ibm-pc",))][-1] == "0x220..0x22F"
    assert base.covering("port", 0x22C, ("tandy",)) == []
    assert base.covering("port", 2**64, ("ibm-pc",)) == []
    assert base.covering("port", 0x22C, ()) == []


def test_a_port_inside_a_range_is_named(base: Base) -> None:
    assert _note(base, 0x60) == "keyboard controller (0x60)"


def test_a_range_and_an_exact_entry_are_both_said_and_the_line_says_ambiguous(
        base: Base) -> None:
    assert _note(base, 0x225) == "Sound Blaster Pro (0x225)"
    assert _note(base, 0x22C) == ("ambiguous: GS-IF scanner (0x22C) | DSP write "
                                  "(0x22C..0x22D) | +1, knowledge_find key=0x22C")


def test_an_installed_card_is_what_answers(base: Base) -> None:
    assert _note(base, 0x22C, installed={"sblaster", "motherboard"}) == "DSP write (0x22C)"


@pytest.mark.parametrize("installed", [None, set(), {"gus"}])
def test_with_nothing_known_installed_every_candidate_stays(
        base: Base, installed: set[str] | None) -> None:
    named = naming.named_number(base, "port", 0x22C, "0x022C", "ibm-pc", installed)
    assert named is not None
    assert [c.name for c in named.candidates] == ["GS-IF scanner", "DSP write"]
    assert named.more == 1
    listed = naming.item("port", named)["candidates"]
    assert [c.get("device") for c in listed] == [None, "sblaster"]


def test_five_candidates_give_three_and_the_total(base: Base) -> None:
    named = naming.named_number(base, "port", 0x300, "0x0300", "ibm-pc")
    assert named is not None
    item = naming.item("port", named)
    assert [c["covers"] for c in item["candidates"]] == ["0x300", "0x300..0x301",
                                                          "0x300..0x303"]
    assert item["candidates_total"] == 5
    assert (item["name"], item["id"]) == ("card 3", "ibm-pc:port:0x300")
    assert item["candidates"][0] == {"name": "card 3", "covers": "0x300",
                                     "id": "ibm-pc:port:0x300"}
    assert _note(base, 0x300) == ("ambiguous: card 3 (0x300) | card 0 (0x300..0x301) | "
                                  "card 1 (0x300..0x303) | +2, knowledge_find key=0x300")


def test_read_or_write_discards_the_other_side_and_unknown_keeps_both(base: Base) -> None:
    assert _note(base, 0x3C8, access="write") == "DAC write address (0x3C8)"
    assert _note(base, 0x3C8, access="read") == "DAC read back (0x3C8)"
    named = naming.named_number(base, "port", 0x3C8, "0x03C8", "ibm-pc")
    assert named is not None
    assert [c.access for c in named.candidates] == ["write", "read"]


def test_the_first_scope_that_covers_a_port_replaces_the_later_ones(base: Base) -> None:
    assert _note(base, 0xC0, ("tandy", "ibm-pc")) == "Tandy sound (0xC0)"
    assert _note(base, 0xC0, ("ibm-pc",)) == "DMA 2 (0xC0)"
    assert _note(base, 0x60, ("tandy", "ibm-pc")) == "keyboard controller (0x60)"


def test_a_single_candidate_item_is_the_one_a_server_built_by_hand(base: Base) -> None:
    named = naming.named_number(base, "port", 0x60, "0x0060", "ibm-pc")
    assert named == Named("port", "keyboard controller", "0x0060",
                          id="ibm-pc:port:0x60..0x6F")
    assert list(naming.item("port", named).items()) == [
        ("field", "port"), ("number", "0x0060"), ("kind", "port"),
        ("name", "keyboard controller"), ("id", "ibm-pc:port:0x60..0x6F")]
    assert naming.named_number(base, "port", 0x999, "0x0999", "ibm-pc") is None


TWO = (Candidate("maincpu", "0x0000..0x3FFF", access="read"),
       Candidate("funcgen_w", "0x0000..0x3FFF", access="write"))


def test_candidates_with_no_base_entry_render_the_same_way() -> None:
    named = naming.of_candidates("memory", "0x0100", TWO)
    assert named is not None
    assert (named.name, named.id) == ("maincpu", "")
    assert notes.piece(named, "0x100") == (
        "ambiguous: maincpu (0x0000..0x3FFF) | funcgen_w (0x0000..0x3FFF)")
    assert naming.item("a", named)["candidates"][1] == {
        "name": "funcgen_w", "covers": "0x0000..0x3FFF", "access": "write"}
    assert naming.of_candidates("memory", "0x1", TWO[:1]) == Named("memory", "maincpu", "0x1")
    assert naming.of_candidates("memory", "0x1", ()) is None


def test_an_interrupt_and_an_address_take_the_first_scope_that_answers(tmp_path: Path) -> None:
    for scope in ("ibm-pc", "tandy"):
        write_rows(tmp_path, f"{scope}-vectors", "vector", scope, [
            a_named("0x10", f"{scope} video")])
        write_rows(tmp_path, f"{scope}-memory", "memory", scope, [
            a_named("0x449", f"{scope} mode", placed=True)])
        write_rows(tmp_path, f"{scope}-calls", "call", scope, [
            {"key": "0x10/0x0F", "name": f"{scope} get mode", "regions": [], "closed": [],
             "rows": [a_row(1, "is", "Get mode."), a_row(2, "out AX", "The mode.")]}])
    write_rows(tmp_path, "only-pc", "vector", "ibm-pc", [a_named("0x21", "DOS")])
    loaded = Base((tmp_path,), None)
    assert loaded.faults() == []
    both = ("tandy", "ibm-pc")
    assert notes.note(loaded, both, [Operand("interrupt", 0x10, function=(0x0F,)),
                                     Operand("address", 0x449), Operand("interrupt", 0x21)],
                      names_on=True) == Note(
        "tandy video (0x10); tandy get mode (0x0F); tandy mode (0x449); DOS (0x21)", False)
    called = naming.named_call(loaded, both, 0x10, {"AH": 0x0F})
    assert called is not None and called.name == "tandy get mode"


def test_a_summary_says_ambiguous_after_the_first_name() -> None:
    named = naming.of_candidates("memory", "0x0100", TWO)
    assert named is not None
    said = naming.in_summary("write 0x0100", [named])
    assert said == "write 0x0100 (maincpu, ambiguous)"
    assert naming.in_summary(said, [named]) == said


def test_an_argument_read_back_from_a_reply_keeps_its_candidates_and_total() -> None:
    named = naming.of_candidates("memory", "0x0100", TWO, more=2)
    assert named is not None
    items = [naming.item("given.ref", named)]
    assert naming.arguments_of(items) == {"ref": named}
    broken = {**items[0], "candidates": ["not a candidate"]}
    assert naming.arguments_of([broken]) == {}


def test_a_namer_that_answers_a_lone_or_nameless_candidate_has_failed() -> None:
    for bad in (Named("port", "x", "1", candidates=TWO[:1]), Named("port", "x", "1", more=1),
                Named("port", "x", "1", candidates=(TWO[0], Candidate("", "0x1"))),
                Named("port", "x", "1", candidates=TWO * 2)):
        with pytest.raises(ValueError, match="names nothing"):
            naming._checked([("a", bad)])


def test_the_block_keeps_two_facts_of_one_number_that_differ_in_their_candidates() -> None:
    plain = Named("memory", "maincpu", "0x0100")
    both = naming.of_candidates("memory", "0x0100", TWO)
    assert both is not None
    assert len(naming.block([("a", plain), ("b", both)])[0]) == 2


def test_the_reply_schema_takes_the_candidates(base: Base) -> None:
    named = naming.named_number(base, "port", 0x300, "0x0300", "ibm-pc")
    assert named is not None
    adapter = TypeAdapter(list[naming.NameItem])
    assert adapter.validate_python([naming.item("port", named)])[0]["candidates_total"] == 5
    assert "candidates" in str(adapter.json_schema())
