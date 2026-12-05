"""LineUp's script: what it asks of a binding, and the screens it asks its map for."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from scry_core.demo import Reply, Run, Step, StepFailed
from scry_core.game_demo import WAIT_S, Binding, Press
from scry_core.games import lineup
from scry_core.verdict import Invalid


def _map(run: Run) -> Path:
    return Path("/game/.scry/maps/lineup-screen-map.json")


def _binding(actions: tuple[str, ...] = lineup.ACTIONS,
             map_at: Callable[[Run], Path] = _map) -> Binding:
    boot = [Step("start", "start", {}, lambda r, run: "")]
    return Binding("board", boot, {a: Press("input", {"field": a}) for a in actions}, 50.0,
                   Path("/music.wav"), map_at)


def _hex(words: list[int]) -> str:
    return b"".join(word.to_bytes(2, "little") for word in words).hex()


def _player(**fields: int) -> str:
    words = [0] * len(lineup.PLAYER_WORDS)
    for name, value in fields.items():
        words[lineup.PLAYER_WORDS.index(name)] = value
    return _hex(words)


def _well(cells: dict[tuple[int, int], int] | None = None) -> str:
    rows = [[0] * lineup.COLUMNS for _ in range(lineup.ROWS)]
    for (row, column), value in (cells or {}).items():
        rows[row][column] = value
    return _hex([cell for row in rows for cell in row])


def _turn(p1: dict[str, int], p2: dict[str, int],
          well1: dict[tuple[int, int], int] | None = None,
          well2: dict[tuple[int, int], int] | None = None) -> Reply:
    return Reply({"ran": [
        {"op": "read_memory", "reply": {"ref": "Player1", "hex": _player(**p1)}},
        {"op": "read_memory", "reply": {"ref": "Player2", "hex": _player(**p2)}},
        {"op": "read_memory", "reply": {"ref": "Player1_Blocks_Tbl", "hex": _well(well1)}},
        {"op": "read_memory", "reply": {"ref": "Player2_Blocks_Tbl", "hex": _well(well2)}},
    ]})


def _action_binding(*actions: str) -> Binding:
    inputs = {action: Press("input", {"field": action}) for action in actions}
    return Binding("board", [], inputs, 50.0, Path("/music.wav"), _map)


def test_the_script_starts_with_the_binding_and_ends_by_closing() -> None:
    steps = lineup.steps(_binding())
    assert steps[0].name == "start" and steps[-1].tool == "close"
    names = [s.name for s in steps]
    assert len(names) == len(set(names)), "a step name is the key its reply is kept by"


def test_every_action_the_script_fires_is_one_it_declares() -> None:
    fired = {s.args["field"]
             for s in (*lineup.steps(_binding()), *lineup.play_session(_binding()))
             if s.tool == "input" and isinstance(s.args, dict)}
    assert fired == set(lineup.ACTIONS)


def test_the_script_films_three_moments_each_right_after_the_step_that_acts_it() -> None:
    binding = _binding()
    steps = [*lineup.steps(binding), *lineup.play_session(binding)]
    names = [s.name for s in steps]
    moments = lineup.filmed(binding)
    assert [m.until for m in moments] == ["play 2: film", "play 12: film", "level two: film"]
    for moment in moments:
        acted, film = steps[names.index(moment.after)], steps[names.index(moment.until)]
        assert names.index(moment.until) - names.index(moment.after) == 1
        assert acted.tool == "perform" and film.tool == "record", (acted, film)
        assert moment.caption, "a moment's sentence says what the loop shows"
    assert len({m.caption for m in moments}) == len(moments), \
        "each moment says what its own stretch of the run shows"
    assert names.index("play 2: film") > names.index("exact"), \
        "a recording before the sound moves the instant it is compared from"


def test_a_binding_missing_an_action_is_refused_before_anything_runs() -> None:
    with pytest.raises(KeyError, match="binds no 'UP'"):
        lineup.steps(_binding(tuple(a for a in lineup.ACTIONS if a != "UP")))


def test_the_script_asks_the_screens_the_game_has() -> None:
    asked = [s.name.removeprefix("is ") for s in lineup.steps(_binding())
             if s.tool == "screen_map_find"]
    assert asked == ["hiscores", "insert", "level", "play"]
    run = Run(dir=Path("/unused"))
    for step in (s for s in lineup.steps(_binding()) if s.tool == "screen_map_find"):
        name = step.name.removeprefix("is ")
        assert step.check(Reply({"matched": True, "screen": name, "controls": []}), run)


def test_the_map_is_the_binding_s_and_a_copy_of_it_goes_into_the_run(tmp_path: Path) -> None:
    shared = tmp_path / "lineup-screen-map.json"
    shared.write_text("{}", encoding="utf-8")
    step = next(s for s in lineup.steps(_binding(map_at=lambda run: shared)) if s.name == "map")
    run = Run(dir=tmp_path / "run")
    run.dir.mkdir()
    args = cast(Callable[[Run], dict[str, Any]], step.args)(run)
    assert Path(args["path"]) == run.dir / shared.name
    assert (run.dir / shared.name).read_text() == "{}"


def test_a_read_of_player1_names_the_fields_it_wants_and_what_they_held(tmp_path: Path) -> None:
    step = lineup.player("Player1", {"Column": 4, "Block": 2}, "one column right")
    assert step.args == {"ref": "Player1", "length": 12}
    held = Reply({"hex": "0100" "0400" "0200" "0000" "0300" "0000"})
    assert step.check(held, Run(dir=tmp_path)) == "one column right"
    off = Reply({"hex": "0100" "0300" "0200" "0000" "0300" "0000"})
    with pytest.raises(StepFailed, match=r"Player1 holds \{'Column': 3\}, not \{'Column': 4\}"):
        step.check(off, Run(dir=tmp_path))


def test_the_map_is_the_checkout_s_screen_map() -> None:
    assert _map(Run(dir=Path("/unused"))) == Path("/game/.scry/maps/lineup-screen-map.json")


def test_the_two_player_start_spends_two_credits_and_leaves_both_players(tmp_path: Path) -> None:
    steps = lineup.versus(_binding())
    names = [s.name for s in steps]
    assert "press the two-player start" in names
    assert "player1 in play" in names and "player2 in play" in names
    spent = next(s for s in steps if s.name == "two spent")
    assert spent.check(Reply({"hex": "0100"}), Run(dir=tmp_path)) == "Credits holds 1"


def test_the_perfect_play_films_two_turns_and_saves_every_turn() -> None:
    names = [s.name for s in lineup.play(_binding())]
    assert "play 2: film" in names and "play 12: film" in names
    assert f"play {lineup.ROUNDS}: save" in names
    assert names[-1] == "level two: read", "the clear's proof is the session's last step"


def test_a_saved_state_names_the_file_and_the_frame_where_one_is_counted(tmp_path: Path) -> None:
    state = tmp_path / "three_credits"
    state.write_text("", encoding="utf-8")
    check = lineup.saved("three_credits")
    run = Run(dir=tmp_path)
    assert check(Reply({"path": str(state)}), run) == "state three_credits saved"
    assert check(Reply({"path": str(state), "frame": 7}), run) == \
        "state three_credits saved at frame 7"
    with pytest.raises(StepFailed, match="no state file at"):
        check(Reply({"path": str(tmp_path / "gone")}), run)


def test_a_screen_wait_and_a_move_are_judged_by_their_verdict(tmp_path: Path) -> None:
    run = Run(dir=tmp_path)
    wait = lineup.shown("drawn", "hiscores", "the table drawn")[1]
    assert wait.check(Reply({"verdict": "TARGET"}), run) == "the table drawn"
    with pytest.raises(StepFailed, match="screen_wait hiscores: verdict ELAPSED"):
        wait.check(Reply({"verdict": "ELAPSED"}), run)
    assert lineup.taken("moved", "the move taken").check(
        Reply({"verdict": "TARGET"}), run) == "the move taken"
    with pytest.raises(StepFailed, match="run_to Gest_Scores: verdict ELAPSED"):
        lineup.taken("moved", "the move taken").check(Reply({"verdict": "ELAPSED"}), run)


def test_a_turn_s_read_is_both_players_and_both_wells(tmp_path: Path) -> None:
    reply = _turn(
        {"Status": lineup.PLAYER_ACTIVE, "Column": 4, "Block": 2, "Score_Block": 9, "Level": 1},
        {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Level": 1},
        {(10, 3): 2, (9, 3): 2}, {(10, 4): 1})
    p1, p2, wells1, wells2 = lineup.field_of(_binding(), Run(dir=tmp_path), reply)
    assert (p1.column, p1.block, p1.score_block, p1.level, p1.playing) == (4, 2, 9, 1, True)
    assert wells1[10][3] == 2 and wells1[9][3] == 2 and wells1[0][0] == 0
    assert wells2[10][4] == 1 and p2.column == 3
    busy = bytes.fromhex(_player(Status=lineup.PLAYER_ACTIVE | lineup.PLAYER_SHOOT))
    assert lineup.player_of(busy, "Player1").playing is False


def test_a_read_that_is_not_the_shapes_it_asks_for_is_named(tmp_path: Path) -> None:
    with pytest.raises(StepFailed, match="Player1 read 2 bytes"):
        lineup.player_of(b"\x00\x00", "Player1")
    with pytest.raises(StepFailed, match="not 132"):
        lineup.well_of(b"\x00\x00", "Player1_Blocks_Tbl")
    reply = Reply({"ran": [{"op": "read_memory", "reply": {"ref": "Player1"}}]})
    with pytest.raises(StepFailed, match="Player1: the reply holds no hex"):
        lineup.read_bytes(reply)
    other = Reply({"ran": [{"op": "memdump", "reply": {"ref": "Player1", "path": "/gone"}}]})
    with pytest.raises(StepFailed, match="Player1: no dump at /gone"):
        lineup.read_bytes(other)
    with pytest.raises(StepFailed, match="the turn's read holds no Player1"):
        lineup.field_of(_binding(), Run(dir=tmp_path), Reply({"ran": []}))


def test_a_dump_read_is_a_file_in_the_run(tmp_path: Path) -> None:
    dump = tmp_path / "play-1-p1.bin"
    dump.write_bytes(bytes.fromhex(_well({(10, 3): 2})))
    reply = Reply({"ran": [
        {"op": "read_memory", "reply": {"hex": "0000"}},                 # no ref: skipped
        {"op": "input", "reply": {"ref": "Player1"}},                    # not a read: skipped
        {"op": "memdump", "reply": {"ref": "Player1_Blocks_Tbl", "path": str(dump)}},
    ]})
    raw = lineup.read_bytes(reply)
    assert raw == {"Player1_Blocks_Tbl": dump.read_bytes()}


def test_a_block_table_is_a_read_or_a_dump_by_the_platform_s_bound(tmp_path: Path) -> None:
    run = Run(dir=tmp_path)
    assert lineup.table_step(_binding(), run, "Player1_Blocks_Tbl", 1, "p1") == {
        "op": "read_memory", "ref": "Player1_Blocks_Tbl", "length": lineup.TABLE_BYTES}
    stale = tmp_path / "play-1-p1.bin"
    stale.write_bytes(b"stale")
    small = Binding("board", [], {}, 50.0, Path("/music.wav"), _map, read_max=64)
    dumped = lineup.table_step(small, run, "Player1_Blocks_Tbl", 1, "p1")
    assert dumped["op"] == "memdump" and dumped["length"] == lineup.TABLE_BYTES
    assert not stale.exists(), "a dump is written only where no file is yet"
    asked = lineup.wells_args(_binding(), 1)(run)
    assert [s.get("ref") for s in asked["steps"]] == [
        "Player1", "Player2", "Player1_Blocks_Tbl", "Player2_Blocks_Tbl"]
    assert asked["steps"][0]["length"] == lineup.PLAYER_BYTES


def test_no_read_asks_a_platform_for_more_bytes_than_it_answers(tmp_path: Path) -> None:
    """The players' structures are bounded like the wells: a board that answers 64 bytes a read
    is sent a `memdump` for every longer range, never a `read_memory` past its own bound. A
    dump's `length` is the range it writes, not a read, so only reads are held to the bound."""
    both = {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1}
    run = Run(dir=tmp_path, replies={
        "the wells": _turn({**both, "Level": 1}, {**both, "Level": 1},
                           {(10, 3): 1}, {(10, 3): 1}),
        **{"play 1: wells": _turn({**both, "Level": 1}, {**both, "Level": 1},
                                  {(10, 3): 1}, {(10, 3): 1})},
        **{f"play {n}: wells": _turn({**both, "Level": 2}, {**both, "Level": 2},
                                     {(10, 3): 1}, {(10, 3): 1})
           for n in range(2, lineup.ROUNDS + 1)}})
    small = dataclasses.replace(_action_binding("P1_UP", "P2_UP"), read_max=64)
    asked: list[dict[str, Any]] = []
    for step in (*lineup.play(small), *lineup.shown_clear(small)):
        if step.tool != "perform":
            continue
        found = step.args(run) if callable(step.args) else step.args
        asked += list(found["steps"])
    assert asked, "the case asked for no read or dump at all"
    reads = [step for step in asked if step["op"] == "read_memory"]
    assert [step for step in reads if step["length"] > small.read_max] == []
    players = {(step["ref"], step["op"]) for step in asked
               if step.get("ref") in ("Player1", "Player2")}
    assert players == {("Player1", "memdump"), ("Player2", "memdump")}, players


def test_a_block_id_says_its_colour_an_icon_and_whether_a_shot_left_it() -> None:
    assert lineup.ident(0x82) == 2 and lineup.mine(0x82) is True
    assert lineup.mine(0x02) is False
    assert lineup.animating(0x100) is True and lineup.animating(0x02) is False
    assert lineup.colour(2) == 2 and lineup.colour(40) == 0 and lineup.colour(0) == 0
    well = lineup.well_of(bytes.fromhex(_well({(0, 0): 1, (1, 0): 0x100})), "T")
    assert lineup.blocks(well) == 1


def test_a_run_is_the_same_colour_four_neighbours_at_a_time() -> None:
    cells = {(10, 3): 2, (9, 3): 2, (9, 4): 2, (8, 3): 3, (9, 2): 0x100 | 2}
    table = lineup.well_of(bytes.fromhex(_well(cells)), "T")
    assert lineup.component(table, 10, 3) == frozenset({(10, 3), (9, 3), (9, 4)})


def test_the_run_is_counted_on_each_side_of_a_cell_mid_animation() -> None:
    """An animating cell is no block and is not traversed: a column of one colour with one in the
    middle is two runs, each counted on its own side of it."""
    cells = {(10, 3): 2, (9, 3): 2, (8, 3): 0x100 | 2, (7, 3): 2}
    table = lineup.well_of(bytes.fromhex(_well(cells)), "T")
    assert lineup.component(table, 10, 3) == frozenset({(10, 3), (9, 3)})
    assert lineup.component(table, 7, 3) == frozenset({(7, 3)})


def test_the_aim_takes_the_lowest_block_and_passes_what_it_cannot_use() -> None:
    cells = {(10, 2): 2, (9, 4): 1, (5, 5): 0x100 | 3, (8, 0): 40}
    table = lineup.well_of(bytes.fromhex(_well(cells)), "T")
    target = lineup.aim(table, 3, 1)
    assert target is not None and (target.column, target.colour) == (2, 2)
    icon = lineup.aim(lineup.well_of(bytes.fromhex(_well({(10, 1): 40})), "T"), 3, 5)
    assert icon is not None and icon.icon and icon.colour == 5 and not icon.cells
    assert lineup.aim(lineup.well_of(bytes.fromhex(_well({(10, 1): 20})), "T"), 3, 1) is None
    mine = lineup.aim(lineup.well_of(bytes.fromhex(_well({(10, 1): 0x81})), "T"), 3, 1)
    assert mine is not None and mine.mine and mine.colour == 1
    two = lineup.well_of(bytes.fromhex(_well({(10, 1): 2, (10, 4): 2})), "T")
    best = lineup.aim(two, 3, 1)
    assert best is not None and best.column == 4
    avoided = lineup.aim(two, 3, 1, avoid=(4, 2))
    assert avoided is not None and avoided.column == 1
    lone = lineup.well_of(bytes.fromhex(_well({(10, 2): 2})), "T")
    assert lineup.aim(lone, 3, 1, avoid=(2, 2)) == lineup.aim(lone, 3, 1)


def test_the_second_player_avoids_the_cell_the_first_takes() -> None:
    well = lineup.well_of(bytes.fromhex(_well({(10, 1): 1, (10, 4): 1})), "T")
    player = lineup.Player(1, 1, 1, 0, 1, True)
    one, two = lineup.picks(player, well, player, well)
    assert one is not None and two is not None
    assert (two.column, two.colour) != (one.column, one.colour)


def test_a_shot_s_move_colour_and_fire_are_pressed_in_order() -> None:
    player = lineup.Player(1, 3, 2, 0, 1, True)
    assert lineup.actions("P1", player, lineup.Target(5, 5, frozenset(), False)) == [
        "P1_RIGHT", "P1_RIGHT", "P1_FIRE1", "P1_FIRE1", "P1_FIRE1", "P1_UP"]
    assert lineup.actions("P2", player, lineup.Target(1, 1, frozenset(), False)) == [
        "P2_LEFT", "P2_LEFT", "P2_FIRE2", "P2_UP"]
    assert lineup.actions("P1", player, lineup.Target(1, 9, frozenset(), True)) == [
        "P1_LEFT", "P1_LEFT", "P1_UP"]
    assert lineup.actions("P1", lineup.Player(0, 3, 2, 0, 1, False), None) == []


def test_two_players_keys_fire_together_where_the_binding_knows_how() -> None:
    plain = lineup.together(_action_binding("P1_RIGHT", "P2_LEFT"), ["P1_RIGHT", "P2_LEFT"])
    assert plain == [{"op": "input", "field": "P1_RIGHT"},
                     {"op": "input", "field": "P2_LEFT"}]

    def pair(actions: Sequence[str], hold: int) -> list[dict[str, Any]]:
        return [{"op": "perform", "actions": actions, "hold": hold}]
    paired = Binding("board", [], {}, 50.0, Path("/music.wav"), _map, together=pair)
    assert lineup.together(paired, ["A", "B"]) == [
        {"op": "perform", "actions": ["A", "B"], "hold": lineup.PAIR_HOLD_MS}]


def test_a_turn_s_play_is_built_from_the_read_it_follows(tmp_path: Path) -> None:
    binding = _action_binding("P1_RIGHT", "P1_FIRE1", "P1_UP",
                              "P2_LEFT", "P2_FIRE1", "P2_UP")
    before = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Score_Block": 5},
                   {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Score_Block": 5},
                   {(10, 4): 3}, {(10, 1): 2})
    run = Run(dir=tmp_path, replies={"the wells": before})
    built = lineup.act_args(binding, "the wells", False)(run)
    assert built["summaries"] is True
    assert built["steps"][-1]["op"] == "run_for"
    assert built["steps"][-1]["milliseconds"] == binding.shot_wait_ms
    filmed = lineup.act_args(binding, "the wells", True)(run)
    assert filmed["steps"][-1]["milliseconds"] == 60
    until = lineup.act_args(binding, "the wells", False, until="Level_Write")(run)
    assert until["steps"][-1] == {"op": "run_to", "ref": "Level_Write",
                                  "control": lineup.CONTROL, "seconds": WAIT_S}


def test_each_turn_s_read_holds_the_shot_it_fired(tmp_path: Path) -> None:
    before = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Score_Block": 5},
                   {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Score_Block": 5},
                   {(10, 4): 2}, {(10, 2): 3})
    run = Run(dir=tmp_path, replies={"before": before})
    after = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 4, "Block": 2, "Score_Block": 1},
                  {"Status": lineup.PLAYER_ACTIVE, "Column": 2, "Block": 3, "Score_Block": 1},
                  {(9, 4): 2}, {(9, 2): 3})
    assert lineup.wells_check(_binding(), "before")(after, run).startswith("P1 ")
    assert lineup.wells_check(_binding(), None)(after, run).startswith("P1 ")
    idle = _turn({"Status": 0}, {"Status": 0})
    assert lineup.wells_check(_binding(), "before")(idle, run).startswith("P1 ")
    icon_before = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                        {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                        {(10, 1): 40}, {})
    icon_run = Run(dir=tmp_path, replies={"b": icon_before})
    icon_after = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 1, "Block": 1},
                       {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1})
    assert lineup.wells_check(_binding(), "b")(icon_after, icon_run).startswith("P1 ")
    with pytest.raises(StepFailed, match="P1 stands in column 3, not 4"):
        lineup.wells_check(_binding(), "before")(before, run)


def test_a_turn_s_plays_all_ran_and_what_was_asked(tmp_path: Path) -> None:
    before = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                   {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                   {(10, 4): 3}, {(10, 1): 2})
    run = Run(dir=tmp_path, replies={"before": before})
    reply = Reply({"steps_completed": 2, "steps_total": 2,
                   "ran": [{"step": "act", "op": "input", "reply": {"status": "ok"}}]})
    said = lineup.act_check(_binding(), "before")(reply, run)
    assert "P1 into column 4 with colour 3, a run of 1" in said
    assert "P2 into column 1 with colour 2, a run of 1" in said
    marks = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                  {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1},
                  {(10, 1): 40}, {(10, 4): 0x82})
    marks_run = Run(dir=tmp_path, replies={"b": marks})
    said = lineup.act_check(_binding(), "b")(reply, marks_run)
    assert "at an icon" in said and "a block of its own" in said
    idle_run = Run(dir=tmp_path, replies={"e": _turn({"Status": 0}, {"Status": 0})})
    assert lineup.act_check(_binding(), "e")(reply, idle_run) == \
        "no block to fire at: the wells are between shots"
    with pytest.raises(StepFailed, match="1 of 2 steps ran"):
        lineup.act_check(_binding(), "before")(
            Reply({"steps_completed": 1, "steps_total": 2, "ran": []}), run)
    with pytest.raises(StepFailed, match="step act \\(input\\) answered failed"):
        lineup.act_check(_binding(), "before")(
            Reply({"steps_completed": 1, "steps_total": 1,
                   "ran": [{"step": "act", "op": "input", "reply": {"status": "failed"}}]}), run)


def test_the_clear_is_found_in_the_run_s_own_reads(tmp_path: Path) -> None:
    level2 = {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Level": 2}
    one = _turn({"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Level": 1},
                {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1, "Level": 1},
                {(10, 4): 3}, {(10, 1): 2})
    two = _turn(level2, level2)
    run = Run(dir=tmp_path, replies={"play 1: wells": one, "play 2: wells": two})
    assert lineup.level_turns(_binding())(run) == (1, 2)
    assert lineup.clear_state(_binding())(run) == {"method": "load", "name": "play-1"}
    binding = _action_binding("P1_RIGHT", "P1_FIRE1", "P1_UP",
                              "P2_LEFT", "P2_FIRE1", "P2_UP")
    clearing = lineup.clearing_args(binding)(run)
    assert clearing["steps"][-1]["op"] == "run_to"
    assert clearing["steps"][-1]["ref"] == "Level_Write"
    with pytest.raises(Invalid, match="never took both players to LEVEL 2"):
        lineup.level_turns(_binding())(Run(dir=tmp_path, replies={"play 1: wells": one}))


def test_the_level_s_clear_is_read_back_from_the_run(tmp_path: Path) -> None:
    steps = {step.name: step for step in lineup.shown_clear(_binding())}
    run = Run(dir=tmp_path)
    done = Reply({"steps_completed": 2, "steps_total": 2,
                  "ran": [{"reply": {"verdict": "TARGET"}}]})
    assert steps["the clear: finish"].check(done, run) == "both shots fired and LEVEL 2 drawn"
    read = Reply({"ran": [
        {"op": "read_memory", "reply": {"ref": "Player1", "hex": _player(Level=2)}},
        {"op": "read_memory", "reply": {"ref": "Player2", "hex": _player(Level=2)}},
    ]})
    assert steps["level two: read"].check(read, run) == "both players on LEVEL 2"
    state = tmp_path / "play-1"
    state.write_text("", encoding="utf-8")
    assert steps["the clear: load"].check(Reply({"verified": True}), run).startswith(
        "the last LEVEL 1 turn loaded back")
    assert steps["the clear: load"].check(Reply({"path": str(state)}), run).startswith(
        "the last LEVEL 1 turn loaded back")
    with pytest.raises(StepFailed, match="did not load back"):
        steps["the clear: load"].check(Reply({"verified": False}), run)
    with pytest.raises(StepFailed, match="never reached Level_Write"):
        steps["the clear: finish"].check(
            Reply({"steps_completed": 1, "steps_total": 1, "ran": [{"reply": {}}]}), run)
    never = Reply({"ran": [
        {"op": "read_memory", "reply": {"ref": "Player1", "hex": _player(Level=1)}},
        {"op": "read_memory", "reply": {"ref": "Player2", "hex": _player(Level=1)}},
    ]})
    with pytest.raises(StepFailed, match="Level holds 1 and 1, not 2 and 2"):
        steps["level two: read"].check(never, run)


def _film_binding(rate_hz: float = 50.0) -> Binding:
    inputs = {action: Press("input", {"port": ":P1" if action.startswith("P1_") else ":P2",
                                      "field": action.replace("_", " ")})
              for action in ("P1_UP", "P2_UP")}
    return Binding("board", [], inputs, rate_hz, Path("/music.wav"), _map,
                   step_wait_ms=lineup.PAIR_HOLD_MS, shot_wait_ms=320)


def _film_run(dir: Path) -> Run:
    """The reads the film is rebuilt from: one block under each player's tank, so every turn is
    one shot and takes twenty-four frames at 50 Hz."""
    both = {"Status": lineup.PLAYER_ACTIVE, "Column": 3, "Block": 1}
    turn = _turn(both, both, {(10, 3): 1}, {(10, 3): 1})
    return Run(dir=dir, replies={f"play {n}: wells": turn
                                 for n in range(lineup.FILM_ROUND - 1, lineup.ROUNDS)})


def test_the_film_replays_the_recorded_turns_as_one_schedule(tmp_path: Path) -> None:
    binding = _film_binding()
    run = _film_run(tmp_path)
    events, frames = lineup.film_schedule(binding, run)
    assert frames == (lineup.ROUNDS - lineup.FILM_ROUND + 1) * 24
    assert events[:5] == [(0, ":P1", "P1 UP", 1), (0, ":P2", "P2 UP", 1),
                          (3, ":P1", "P1 UP", 0), (3, ":P2", "P2 UP", 0),
                          (24, ":P1", "P1 UP", 1)]
    whole, held = lineup.film_schedule(binding, run, budget=48)
    assert held == 48 and len(whole) == 8, "a turn that does not fit the budget is left out"
    with pytest.raises(Invalid, match="runs fewer than one frame"):
        lineup.film_schedule(_film_binding(rate_hz=0.0), run)


def test_the_film_s_script_sets_each_field_on_its_frame() -> None:
    events, _frames = lineup.film_schedule(_film_binding(), _film_run(Path("/unused")))
    script = lineup.film_script(events)
    assert script.startswith("local ports=manager.machine.ioport.ports ")
    assert "emu.add_machine_frame_notifier(function()" in script
    assert 'local F={{"P1 UP",":P1"},{"P2 UP",":P2"}} ' in script
    assert "local E={{0,1,1},{0,2,1},{3,1,0},{3,2,0}," in script
    assert "f:set_value(1)" in script and "f:clear_value()" in script


def test_the_film_loads_the_run_s_state_arms_the_schedule_and_records_once(
        tmp_path: Path) -> None:
    steps = lineup.film(_film_binding())
    assert [(s.name, s.tool) for s in steps] == [
        ("film: load", "state_write"), ("film: arm", "perform"), ("film: record", "record"),
        ("film: load twice", "state_write"), ("film: arm twice", "perform"),
        ("film: sound", "audio_record")]
    run = _film_run(tmp_path)
    state_name = f"play-{lineup.FILM_ROUND - 1}"
    assert cast(Callable[[Run], dict[str, Any]], steps[0].args)(run) == {
        "method": "load", "name": state_name}
    twice = cast(Callable[[Run], dict[str, Any]], steps[3].args)(run)
    assert twice == {"method": "load", "name": state_name}, \
        "the sound is the same stretch, not the state the film left"
    armed = cast(Callable[[Run], dict[str, Any]], steps[1].args)(run)
    assert [step["op"] for step in armed["steps"]] == ["lua"]
    assert "emu.add_machine_frame_notifier" in armed["steps"][0]["script"]
    assert cast(Callable[[Run], dict[str, Any]], steps[4].args)(run)["steps"] == armed["steps"]
    record = cast(Callable[[Run], dict[str, Any]], steps[2].args)(run)
    assert record["frames"] == lineup.FILM_FRAMES
    sound = cast(Callable[[Run], dict[str, Any]], steps[5].args)(run)
    assert sound["frames"] == lineup.FILM_FRAMES
    assert sound["dest"].name == "film-sound.wav"
    wav = tmp_path / "film-sound.wav"
    wav.write_bytes(b"")
    heard = Reply({"verdict": "ELAPSED", "path": str(wav), "began": True, "ended": True,
                   "samples": 960, "sample_rate_hz": 48000})
    assert steps[5].check(heard, run) == "the film's sound, 960 samples at 48000 Hz"
    with pytest.raises(StepFailed, match="holds 0 samples"):
        steps[5].check(Reply({**heard.data, "samples": 0}), run)
    state = tmp_path / "play-29"
    state.write_text("", encoding="utf-8")
    assert steps[0].check(Reply({"verified": True}), run).startswith(
        "the turn before the film loaded back")
    assert steps[0].check(Reply({"path": str(state)}), run).startswith(
        "the turn before the film loaded back")
    with pytest.raises(StepFailed, match="did not load back"):
        steps[0].check(Reply({"verified": False}), run)
    assert steps[1].check(Reply({"steps_completed": 1, "steps_total": 1,
                                 "ran": [{"reply": {"status": "ok"}}]}), run).startswith(
        "the recorded turns replayed as one schedule of 60 key events over 360 frames")
    with pytest.raises(StepFailed, match="the schedule was refused"):
        steps[1].check(Reply({"steps_completed": 1, "steps_total": 1,
                              "ran": [{"reply": {"status": "error"}}]}), run)


def test_the_film_s_moments_are_four_windows_of_the_one_recording() -> None:
    moments = lineup.film_moments()
    assert [(m.after, m.until) for m in moments] == [("film: arm", "film: record")] * 4
    assert [m.skip for m in moments] == [0, lineup.FILM_MOMENT_FRAMES,
                                         2 * lineup.FILM_MOMENT_FRAMES,
                                         3 * lineup.FILM_MOMENT_FRAMES]
    assert {m.frames for m in moments} == {lineup.FILM_MOMENT_FRAMES}
    assert len({m.caption for m in moments}) == len(moments)
    assert sum(m.frames for m in moments) == lineup.FILM_FRAMES


def test_the_epilogue_takes_a_picture_into_the_run(tmp_path: Path) -> None:
    step = lineup.epilogue(_binding())[0]
    stale = tmp_path / "screen.png"
    stale.write_bytes(b"old")
    args = cast(Callable[[Run], dict[str, Any]], step.args)(Run(dir=tmp_path))
    assert args == {"dest": tmp_path / "screen.png", "attach": False}
    assert not stale.exists()
