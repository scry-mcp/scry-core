"""LineUp (Eco-Games / GAMART, 1994): one script for the arcade board and the PC port.

One source, so the script names the game's own routines and variables and each server resolves
them through its build's map: the high scores by symbol, a coin and the credits counted, a game
started for two players, its level, then a move, a colour and a shot read back off `Player1`,
the stage's music held to the platform's recording, and both wells played from the block tables,
each turn read back and checked.

The last part is the perfect player. Every turn it reads `Player1_Blocks_Tbl` and
`Player2_Blocks_Tbl` -- the wells, eleven rows of six, as the game keeps them -- off the
players' own structures, and aims each player at the block nearest the tank: the run of one
colour it touches comes down, so the well above it falls and the level gives way. The checks
hold the read to what it fired at and the well to what the read said it cleared.

Every arrival is the game's own code, never a time, because the ports differ in pace: a routine
by symbol, or a screen judged at the frame after the game's tick. The one map signs palette
indices: the arcade's 5-bit palette and the VGA's 6-bit DAC show the same index in different
colours. `insert` is listed before `hiscores`: it is the high-score table with the coin's banner
over it, so it is tried first.

A block id's low seven bits are its colour (1..6) or an icon (from 35); the top bit says the
block was left by a player's shot. The well's row 10 is the one the tank fires from, so a block
there ends the game.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from scry_core.demo import RECORD_SECONDS, Moment, Reply, Run, Step, expect, recording
from scry_core.game_demo import (
    WAIT_S,
    Binding,
    arrived,
    found,
    map_load,
    sound,
    word_is,
    words,
)
from scry_core.verdict import Invalid

#: The game's actions the preludes press, as its source names them (`J_*`): a coin, either
#: start, and the first player's move, colour and shot.
ACTIONS = ("COIN", "START", "START2", "RIGHT", "FIRE1", "UP")
#: What each action is called in the transcript.
ACTION_WORDS = {"COIN": "coin", "START": "the start", "START2": "the two-player start",
                "RIGHT": "right", "FIRE1": "colour up", "UP": "the shot"}
#: Run on every tick of the game's 50 Hz interrupt, the attract included.
CONTROL = "Check_Money25"
#: Its neighbour on the same tick, where a screen is judged: `CONTROL` stays free for `run_to`.
TICK = "Check_Money100"
#: Called once a game frame, after the players' moves are taken (`Main_Prog`).
MOVES_TAKEN = "Gest_Scores"
#: A coin in the slot the game reads as 100 points is three credits (`Check_Money100`); a game
#: for two players spends two of them.
CREDITS_PER_COIN = 3
#: `Player`'s first words, as the source declares them.
PLAYER_FIELDS = ("Status", "Column", "Block", "S_Column", "S_Row", "S_Block")
#: `Player` whole: the words the perfect player reads each turn.
PLAYER_WORDS = (
    "Status", "Column", "Block", "S_Column", "S_Row", "S_Block", "Score", "Old_Score",
    "Score_Block", "Out_Block", "Stage", "Line", "Bonus_Char", "Block_Table", "Icon_Table",
    "Clock", "Time", "Icon_Out", "Left_On", "Right_On", "Up_On", "Fire1_On", "Fire2_On",
    "Level", "Stop_Delay", "Ship_Time", "Text_Pos", "Routine_Anim", "Cont", "Old_Blocks",
    "Old_Out_Blocks", "A", "B", "C", "D",
)
PLAYER_BYTES = 2 * len(PLAYER_WORDS)
#: `Player`'s status bits the perfect player reads.
PLAYER_ACTIVE = 1
PLAYER_SHOOT = 2
PLAYER_DEAD = 8
PLAYER_STOP = 0x10
PLAYER_IN_ANIM = 0x20
PLAYER_BUSY = PLAYER_SHOOT | PLAYER_DEAD | PLAYER_STOP | PLAYER_IN_ANIM
#: Where a game puts a player.
START_COLUMN, START_BLOCK = 3, 1
#: A well: eleven rows of six cells, each a word, row 0 the top and row 10 the tank's row.
COLUMNS, ROWS = 6, 11
TABLE_BYTES = COLUMNS * ROWS * 2
#: The block ids above the six colours are icons: any shot consumes one.
COLOURS = 6
MUSIC_MS = 2000
#: The turns the perfect player is given: the first level clears before this, and a turn past
#: the clear waits instead of firing, so the count only has to be generous.
ROUNDS = 44
#: The turn the loop films: the first blocks the two players clear.
SHOT_ROUND = 2
#: The turn the loop films: the one in which a line comes down in a single shot.
LINE_ROUND = 12
#: What the loop shows of each moment; a moment must last `motion.CUT_SECONDS[0]` s at least
#: and the whole loop stay inside the budget.
MOMENT_SHOT_MS = 2200
MOMENT_LINE_MS = 2500
MOMENT_STAGE_MS = 2500
#: The turn the continuous film starts at: the last turns of LEVEL 1, through the clear, and the
#: first turns of LEVEL 2. It is replayed from the state the run saved before it.
FILM_ROUND = 30
#: The frames the film's one recording holds and the frames each of its moments shows: four
#: moments inside the loop's own ceiling, about sixteen seconds of the board's 50 Hz.
FILM_FRAMES = 800
FILM_MOMENT_FRAMES = 200
#: How long one action's key is held: the game repeats a held direction or colour every four of
#: its own ticks, so four ticks is one action and holding both players' keys together makes
#: their moves cost the same time as one.
PAIR_HOLD_MS = 80
#: What a saved state's reply varies in between two honest runs.
SAVE_VOLATILE = {"path": "the run's own directory", "frame": "the frame the run counted"}
WELL_VOLATILE = {"path": "the run's own directory"}


@dataclass(frozen=True)
class Player:
    """The words of `Player` the perfect player aims by."""

    status: int
    column: int
    block: int
    score_block: int
    level: int
    playing: bool


@dataclass(frozen=True)
class Target:
    """The cell a player fires at: its column and colour, the run it touches, and whether the
    block was left by a shot (a mine, which scores nothing when it comes down) or is an icon."""

    column: int
    colour: int
    cells: frozenset[tuple[int, int]]
    icon: bool
    mine: bool = False


def player(ref: str, want: dict[str, int], what: str) -> Step:
    def check(reply: Reply, run: Run) -> str:
        got = dict(zip(PLAYER_FIELDS, words(reply), strict=True))
        wrong = {k: got[k] for k, v in want.items() if got[k] != v}
        expect(not wrong, f"{ref} holds {wrong}, not {dict((k, want[k]) for k in wrong)}")
        return what
    return Step(f"{ref.lower()} {what}", "read_memory",
                {"ref": ref, "length": 2 * len(PLAYER_FIELDS)}, check)


def said(what: str) -> Callable[[Reply, Run], str]:
    return lambda reply, run: what


def shown(name: str, screen: str, what: str, condition: str = "") -> list[Step]:
    """Wait until the map names `screen`, judged only after the game's tick."""
    def check(reply: Reply, run: Run) -> str:
        expect(reply["verdict"] == "TARGET", f"screen_wait {screen}: verdict {reply['verdict']}")
        return what
    return [Step(f"{name}: tick", "breakpoint_at", {"ref": TICK}, said(f"a stop on {TICK}")),
            Step(name, "screen_wait", {"screen": screen, "on_breakpoint": TICK,
                                       **({"condition": condition} if condition else {}),
                                       "seconds": WAIT_S}, check,
                 volatile={"waited_s": "wall-clock time the wait took"}),
            Step(f"{name}: untick", "declaration_clear", {"kind": "breakpoint", "all": True},
                 said("the tick's stop cleared"))]


def taken(name: str, what: str) -> Step:
    """Run to where the frame after an input has taken the moves."""
    def check(reply: Reply, run: Run) -> str:
        expect(reply["verdict"] == "TARGET", f"run_to {MOVES_TAKEN}: verdict {reply['verdict']}")
        return what
    return Step(name, "run_to", {"ref": MOVES_TAKEN, "control": CONTROL, "seconds": WAIT_S},
                check)


def saved(name: str) -> Callable[[Reply, Run], str]:
    """A state written under `name`; the frame is named where the platform counts one."""
    def check(reply: Reply, run: Run) -> str:
        expect(Path(reply["path"]).is_file(), f"no state file at {reply['path']}")
        frame = reply.get("frame")
        return f"state {name} saved" + (f" at frame {frame}" if isinstance(frame, int) else "")
    return check


def steps(binding: Binding) -> list[Step]:
    """The music's session: one player's game taken from the coin to its shot, then the stage's
    music held to the platform's recording. The player's game is the path the reference
    recording was made on, so a changed run before the music moves the instant it is compared
    from and the comparison fails."""
    return [
        *binding.boot,
        map_load("map", binding.map),
        *opening(binding),
        *sound(binding, MUSIC_MS, "music.wav"),
        *epilogue(binding),
    ]


def play_session(binding: Binding, film: Sequence[Step] = ()) -> list[Step]:
    """The play's session: the coin, a game for two, both players read in play, and both wells
    played from the block tables, each turn read back and checked. `film` is a continuous film's
    steps, run after the checks and before the close."""
    return [
        *binding.boot,
        map_load("map", binding.map),
        *versus(binding),
        *play(binding),
        *film,
        *epilogue(binding),
    ]


def opening(binding: Binding) -> list[Step]:
    """The coin, the credits and one player's move, colour and shot, each read back."""
    pressed = {a: binding.press(f"press {ACTION_WORDS[a]}", a, said(f"{a} pressed"))
               for a in ("COIN", "START", "RIGHT", "FIRE1", "UP")}
    return [
        Step("to the high scores", "run_to",
             {"ref": "Draw_High_Scores_Screen", "control": CONTROL, "seconds": WAIT_S},
             arrived("Draw_High_Scores_Screen"),
             title="Run to a routine by its name",
             ask=("Run the game until it starts drawing its high-score table, and count "
                  f"`{CONTROL}` on the way."),
             shown=("summary", "verdict", "control_hits"),
             reads=("`TARGET` means the game stopped where `Draw_High_Scores_Screen` begins. "
                    "`control_hits` counts an address that runs on every tick, so a run that "
                    "misses its target still says the game was running.")),
        *shown("drawn", "hiscores", "the table drawn"),
        Step("is hiscores", "screen_map_find", {}, found("hiscores")),
        Step("no credits", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", 0)),
        pressed["COIN"],
        *shown("counted", "insert", "the coin counted"),
        Step("is insert", "screen_map_find", {}, found("insert")),
        Step("credits", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", CREDITS_PER_COIN),
             title="Read a variable by its name",
             ask="Read the game's `Credits` variable now that the coin is in.",
             shown=("summary", "addr", "hex"),
             reads=("`Credits` is a name from the game's own symbol map, so the same call works "
                    "on the arcade board and on the PC port. `hex` is the value, low byte first: "
                    "three credits for one coin.")),
        Step("save three", "state_write", {"method": "save", "name": "three_credits"},
             saved("three_credits"), volatile=SAVE_VOLATILE),
        pressed["START"],
        Step("to the level", "run_to", {"ref": "Level_Write", "control": CONTROL,
                                        "seconds": WAIT_S}, arrived("Level_Write")),
        *shown("level shown", "level", "LEVEL 1 written"),
        Step("is level", "screen_map_find", {}, found("level")),
        Step("one spent", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", CREDITS_PER_COIN - 1)),
        Step("save two", "state_write", {"method": "save", "name": "two_credits"},
             saved("two_credits"), volatile=SAVE_VOLATILE),
        Step("first stage", "read_memory", {"ref": "Stage_Act", "length": 2},
             word_is("Stage_Act", 0)),
        *shown("play", "play", "the board filled and the player in it",
               f"d@Player1 == {START_COLUMN << 16 | PLAYER_ACTIVE:#x}"),
        Step("is play", "screen_map_find", {}, found("play")),
        player("Player1", {"Status": PLAYER_ACTIVE, "Column": START_COLUMN,
                           "Block": START_BLOCK}, "in play"),
        pressed["RIGHT"],
        taken("moved", "the move taken"),
        player("Player1", {"Column": START_COLUMN + 1}, "one column right"),
        pressed["FIRE1"],
        taken("raised", "the colour taken"),
        player("Player1", {"Block": START_BLOCK + 1}, "the next colour"),
        pressed["UP"],
        taken("shot", "the shot launched"),
        player("Player1", {"S_Column": START_COLUMN + 1, "S_Block": START_BLOCK + 1},
               "a shot of it"),
    ]


def versus(binding: Binding) -> list[Step]:
    """The coin and a game for two: the second player's start spends two credits and leaves both
    players in the well."""
    pressed = {a: binding.press(f"press {ACTION_WORDS[a]}", a, said(f"{a} pressed"))
               for a in ("COIN", "START2")}
    return [
        Step("to the high scores", "run_to",
             {"ref": "Draw_High_Scores_Screen", "control": CONTROL, "seconds": WAIT_S},
             arrived("Draw_High_Scores_Screen")),
        *shown("drawn", "hiscores", "the table drawn"),
        Step("is hiscores", "screen_map_find", {}, found("hiscores")),
        Step("no credits", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", 0)),
        pressed["COIN"],
        *shown("counted", "insert", "the coin counted"),
        Step("is insert", "screen_map_find", {}, found("insert")),
        Step("credits", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", CREDITS_PER_COIN)),
        pressed["START2"],
        Step("to the level", "run_to", {"ref": "Level_Write", "control": CONTROL,
                                        "seconds": WAIT_S}, arrived("Level_Write")),
        *shown("level shown", "level", "LEVEL 1 written for both players"),
        Step("is level", "screen_map_find", {}, found("level")),
        Step("two spent", "read_memory", {"ref": "Credits", "length": 2},
             word_is("Credits", CREDITS_PER_COIN - 2)),
        Step("save in play", "state_write", {"method": "save", "name": "in_play"},
             saved("in_play"), volatile=SAVE_VOLATILE),
        Step("first stage", "read_memory", {"ref": "Stage_Act", "length": 2},
             word_is("Stage_Act", 0)),
        *shown("play", "play", "the board filled and both players in it",
               f"d@Player1 == {START_COLUMN << 16 | PLAYER_ACTIVE:#x}"),
        Step("is play", "screen_map_find", {}, found("play")),
        player("Player1", {"Status": PLAYER_ACTIVE, "Column": START_COLUMN,
                           "Block": START_BLOCK}, "in play"),
        player("Player2", {"Status": PLAYER_ACTIVE, "Column": START_COLUMN,
                           "Block": START_BLOCK}, "in play"),
    ]


def play(binding: Binding) -> list[Step]:
    """The perfect player: each turn reads both wells and both players, then aims each player at
    the block nearest the tank and fires a shot of its colour, and the read after the turn holds
    the shot to the well it cleared. Two turns are filmed: the first blocks the players clear,
    and the one in which a line comes down in a single shot."""
    steps = [Step("the wells", "perform", wells_args(binding, 0),
                  wells_check(binding, None), volatile=WELL_VOLATILE)]
    for n in range(1, ROUNDS + 1):
        before = "the wells" if n == 1 else f"play {n - 1}: wells"
        filmed_here = n in (SHOT_ROUND, LINE_ROUND)
        steps.append(Step(f"play {n}: act", "perform", act_args(binding, before, filmed_here),
                          act_check(binding, before)))
        if filmed_here:
            millis = MOMENT_SHOT_MS if n == SHOT_ROUND else MOMENT_LINE_MS
            steps.append(recording(f"play {n}: film", binding.frames(millis)))
        steps.append(Step(f"play {n}: wells", "perform", wells_args(binding, n),
                          wells_check(binding, before), volatile=WELL_VOLATILE))
        steps.append(Step(f"play {n}: save", "state_write",
                          {"method": "save", "name": f"play-{n}"}, saved(f"play-{n}"),
                          volatile=SAVE_VOLATILE))
    return [*steps, *shown_clear(binding)]


def shown_clear(binding: Binding) -> list[Step]:
    """The first level's end: the last turn of LEVEL 1 is loaded back, the shot that clears it
    is played again and the level's banner is filmed where `Level_Write` draws it, and the
    level-2 play is read to prove the clear."""
    def finished(reply: Reply, run: Run) -> str:
        rows: list[dict[str, Any]] = list(reply.get("ran") or [])
        last = rows[-1].get("reply") or {} if rows else {}
        expect(reply.get("steps_completed") == reply.get("steps_total"),
               f"{reply.get('steps_completed')} of {reply.get('steps_total')} steps ran")
        expect(bool(rows) and last.get("verdict") == "TARGET",
               f"the clearing shot never reached Level_Write: {last.get('verdict')}")
        return "both shots fired and LEVEL 2 drawn"

    def level_two(reply: Reply, run: Run) -> str:
        p1, p2 = players_of(binding, run, reply)
        expect(p1.level == 2 and p2.level == 2,
               f"Level holds {p1.level} and {p2.level}, not 2 and 2")
        return "both players on LEVEL 2"

    def loaded(reply: Reply, run: Run) -> str:
        verified = reply.get("verified")
        expect(verified is True or (verified is None and isinstance(reply.get("path"), str)
                                    and Path(reply["path"]).is_file()),
               f"the state did not load back: {reply.get('verified', reply.get('path'))}")
        frame = reply.get("frame")
        return ("the last LEVEL 1 turn loaded back"
                + (f", frame {frame}" if isinstance(frame, int) else ""))

    def reads(run: Run) -> dict[str, Any]:
        return {"steps": [bounded_read(binding, run, "Player1", PLAYER_BYTES, "clear-p1-player"),
                          bounded_read(binding, run, "Player2", PLAYER_BYTES, "clear-p2-player")],
                "settle_seconds": WAIT_S}

    return [
        Step("the clear: load", "state_write", clear_state(binding), loaded,
             volatile=SAVE_VOLATILE),
        Step("the clear: finish", "perform", clearing_args(binding), finished,
             volatile=WELL_VOLATILE),
        recording("level two: film", binding.frames(MOMENT_STAGE_MS)),
        Step("level two: read", "perform", reads, level_two),
    ]


def level_turns(binding: Binding) -> Callable[[Run], tuple[int, int]]:
    """The turn before the first one whose wells read shows both players on LEVEL 2, and that
    turn, found in the run's own reads."""
    def build(run: Run) -> tuple[int, int]:
        for n in range(1, ROUNDS + 1):
            reply = run.replies.get(f"play {n}: wells")
            if reply is None:
                continue
            p1, p2, _, _ = field_of(binding, run, reply)
            if p1.level >= 2 and p2.level >= 2:
                return n - 1, n
        raise Invalid("the perfect play never took both players to LEVEL 2, so the run has no "
                      "cleared first level to show")
    return build


def clear_state(binding: Binding) -> Callable[[Run], dict[str, Any]]:
    """The state of the last LEVEL 1 turn, from which the clearing shot can be played again."""
    turns = level_turns(binding)

    def build(run: Run) -> dict[str, Any]:
        before, _after = turns(run)
        return {"method": "load", "name": f"play-{before}"}
    return build


def clearing_args(binding: Binding) -> Callable[[Run], dict[str, Any]]:
    """The clearing turn replayed from the saved state, ending where `Level_Write` is reached."""
    turns = level_turns(binding)

    def build(run: Run) -> dict[str, Any]:
        before, _after = turns(run)
        return act_args(binding, f"play {before}: wells", False, until="Level_Write")(run)
    return build


def players_of(binding: Binding, run: Run, reply: Reply) -> tuple[Player, Player]:
    """A read of both players only, for the checks that follow the level's clear."""
    raw = read_bytes(reply)
    for name in ("Player1", "Player2"):
        expect(name in raw, f"the read holds no {name}: it read {sorted(raw)}")
    return player_of(raw.pop("Player1"), "Player1"), player_of(raw.pop("Player2"), "Player2")


def wells_args(binding: Binding, n: int) -> Callable[[Run], dict[str, Any]]:
    """One turn's read: the two players and the two wells, each table by its own symbol."""
    def build(run: Run) -> dict[str, Any]:
        return {
            "steps": [
                bounded_read(binding, run, "Player1", PLAYER_BYTES, f"play-{n}-p1-player"),
                bounded_read(binding, run, "Player2", PLAYER_BYTES, f"play-{n}-p2-player"),
                table_step(binding, run, "Player1_Blocks_Tbl", n, "p1"),
                table_step(binding, run, "Player2_Blocks_Tbl", n, "p2"),
            ],
            "settle_seconds": WAIT_S,
        }
    return build


def bounded_read(binding: Binding, run: Run, ref: str, length: int,
                 name: str) -> dict[str, Any]:
    """One named range: a read where the platform answers its length, a dump where it does not."""
    if binding.read_max >= length:
        return {"op": "read_memory", "ref": ref, "length": length}
    dest = run.dir / f"{name}.bin"
    dest.unlink(missing_ok=True)  # a dump is written only where no file is yet
    return {"op": "memdump", "ref": ref, "length": length, "dest": str(dest)}


def table_step(binding: Binding, run: Run, ref: str, n: int, side: str) -> dict[str, Any]:
    """One well's cells: a read where the platform answers its length, a dump where it does not."""
    return bounded_read(binding, run, ref, TABLE_BYTES, f"play-{n}-{side}")


def act_args(binding: Binding, before: str, film: bool,
             until: str | None = None) -> Callable[[Run], dict[str, Any]]:
    """One turn's plays, computed from the turn's read: each player moves, takes the colour and
    fires; `film` leaves the last shot in flight for the recording that follows, and `until`
    ends the turn where that routine is reached instead of after the shot's travel."""
    def build(run: Run) -> dict[str, Any]:
        p1, p2, t1, t2 = field_of(binding, run, run.replies[before])
        one, two = picks(p1, t1, p2, t2)
        first, second = actions("P1", p1, one), actions("P2", p2, two)
        steps: list[dict[str, Any]] = []
        for i in range(max(len(first), len(second))):
            pair = [a for a in (first[i] if i < len(first) else None,
                                second[i] if i < len(second) else None) if a]
            steps += together(binding, pair)
            steps.append({"op": "run_for", "milliseconds": binding.step_wait_ms,
                          "seconds": WAIT_S})
        if until is not None:
            steps.append({"op": "run_to", "ref": until, "control": CONTROL,
                          "seconds": WAIT_S})
        else:
            after = 60 if film else binding.shot_wait_ms
            steps.append({"op": "run_for", "milliseconds": after, "seconds": WAIT_S})
        return {"steps": steps, "settle_seconds": WAIT_S, "summaries": True}
    return build


def actions(who: str, player: Player, target: Target | None) -> list[str]:
    """One player's actions for one shot, in order: the moves, the colour steps, then the shot.
    Each is one press, because the game repeats a held key exactly once in the hold."""
    if not player.playing or target is None:
        return []
    acts: list[str] = []
    moves = target.column - player.column
    toward = "RIGHT" if moves > 0 else "LEFT"
    acts += [f"{who}_{toward}"] * abs(moves)
    colours = target.colour - player.block
    if not target.icon:
        toward = "FIRE1" if colours > 0 else "FIRE2"
        acts += [f"{who}_{toward}"] * abs(colours)
    acts.append(f"{who}_UP")
    return acts


def together(binding: Binding, pair: list[str]) -> list[dict[str, Any]]:
    """The steps that press several actions' keys in the same ticks, so both players' moves and
    colour steps cost the longer game and not their sum."""
    if binding.together is not None:
        return binding.together(pair, PAIR_HOLD_MS)
    steps: list[dict[str, Any]] = []
    for action in pair:
        press = binding.inputs[action]
        steps.append({"op": press.tool, **dict(press.args)})
    return steps


def ident(cell: int) -> int:
    """A cell's block id: the low seven bits; the top bit says a shot left it."""
    return cell & 0x7F


def mine(cell: int) -> bool:
    """Whether a shot left the block: one of its own comes down for no score."""
    return bool(cell & 0x80)


def animating(cell: int) -> bool:
    """Whether the cell is running an animation: it is no block, and a run stops at it."""
    return cell > 0xFF


def colour(cell: int) -> int:
    """The colour of a cell whose id says one, or 0."""
    return ident(cell) if 0 < ident(cell) <= COLOURS else 0


def picks(one: Player, well: list[list[int]],
          two: Player, other: list[list[int]]) -> tuple[Target | None, Target | None]:
    """Each player's shot: the block lowest in its own well, because the game calls a settled
    block on the bottom row a lost game, and the second never the very cell the first took while
    another is left. That keeps the two games their own while both are played to the same
    standard."""
    first = aim(well, one.column, one.block)
    avoid = None if first is None else (first.column, first.colour)
    return first, aim(other, two.column, two.block, avoid)


def aim(table: list[list[int]], column: int, block: int,
        avoid: tuple[int, int] | None = None) -> Target | None:
    """The block to fire at: the lowest reachable block first, because the game calls a settled
    block on the bottom row a lost game, then the largest run, then the cheapest to reach. An
    icon is taken with the colour already in hand, because any shot consumes it; a cell
    mid-animation is no block, so the column is aimed past it and it stops a run; an id the game
    knows no colour for is a wall the player cannot bring down."""
    candidates: list[tuple[tuple[int, int, int, int], Target]] = []
    for c in range(COLUMNS):
        rows = [r for r in range(ROWS) if table[r][c] and not animating(table[r][c])]
        if not rows:
            continue
        r = max(rows)
        cell = table[r][c]
        if ident(cell) > 34:
            target = Target(c, block, frozenset(), True)
            size = 0
            cost = abs(c - column)
        elif ident(cell) > COLOURS:
            # A block the game has no colour comparison for: the shot would only land on it.
            continue
        else:
            cells = component(table, r, c)
            target = Target(c, ident(cell), cells, False, mine(cell))
            size = len(cells)
            cost = abs(c - column) + abs(ident(cell) - block)
        candidates.append(((r, size, -cost, -c), target))
    if not candidates:
        return None
    ordered = sorted(candidates, key=lambda pair: pair[0], reverse=True)
    if avoid is not None:
        for _key, target in ordered:
            if (target.column, target.colour) != avoid:
                return target
    return ordered[0][1]


def component(table: list[list[int]], r: int, c: int) -> frozenset[tuple[int, int]]:
    """The run of one colour the cell at (`r`, `c`) belongs to, four neighbours at a time; a
    cell mid-animation is no block and is not traversed, so the run is counted on each side of
    it."""
    colour = ident(table[r][c])
    seen = {(r, c)}
    edge = [(r, c)]
    while edge:
        rr, cc = edge.pop()
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = rr + dr, cc + dc
            if 0 <= nr < ROWS and 0 <= nc < COLUMNS and (nr, nc) not in seen \
                    and not animating(table[nr][nc]) and ident(table[nr][nc]) == colour:
                seen.add((nr, nc))
                edge.append((nr, nc))
    return frozenset(seen)


def field_of(binding: Binding, run: Run, reply: Reply) -> tuple[
        Player, Player, list[list[int]], list[list[int]]]:
    """The turn's read as both players and both wells."""
    raw = read_bytes(reply)
    for name in ("Player1", "Player2", "Player1_Blocks_Tbl", "Player2_Blocks_Tbl"):
        expect(name in raw, f"the turn's read holds no {name}: it read {sorted(raw)}")
    return (player_of(raw.pop("Player1"), "Player1"),
            player_of(raw.pop("Player2"), "Player2"),
            well_of(raw.pop("Player1_Blocks_Tbl"), "Player1_Blocks_Tbl"),
            well_of(raw.pop("Player2_Blocks_Tbl"), "Player2_Blocks_Tbl"))


def read_bytes(reply: Reply) -> dict[str, bytes]:
    """Every read or dump a `perform` ran, by the symbol it named."""
    found: dict[str, bytes] = {}
    for row in reply.get("ran") or ():
        body = row.get("reply") or {}
        ref = body.get("ref")
        if not isinstance(ref, str):
            continue
        if row.get("op") == "read_memory":
            expect(isinstance(body.get("hex"), str), f"{ref}: the reply holds no hex")
            found[ref] = bytes.fromhex(body["hex"])
        elif row.get("op") == "memdump":
            path = body.get("path")
            expect(isinstance(path, str) and Path(path).is_file(),
                   f"{ref}: no dump at {path}")
            found[ref] = Path(cast(str, path)).read_bytes()
    return found


def player_of(raw: bytes, name: str) -> Player:
    """A `Player` structure's words."""
    expect(len(raw) == PLAYER_BYTES, f"{name} read {len(raw)} bytes, not {PLAYER_BYTES}")
    w = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
    words_of = dict(zip(PLAYER_WORDS, w, strict=True))
    return Player(status=words_of["Status"], column=words_of["Column"],
                  block=words_of["Block"], score_block=words_of["Score_Block"],
                  level=words_of["Level"],
                  playing=bool(words_of["Status"] & PLAYER_ACTIVE)
                  and not words_of["Status"] & PLAYER_BUSY)


def well_of(raw: bytes, name: str) -> list[list[int]]:
    """A player's well: eleven rows of six cells, each the word the game keeps -- the block's
    id and mine bit low, its animation high."""
    expect(len(raw) == TABLE_BYTES, f"{name} read {len(raw)} bytes, not {TABLE_BYTES}")
    w = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
    return [[w[r * COLUMNS + c] for c in range(COLUMNS)] for r in range(ROWS)]


def wells_check(binding: Binding, before: str | None) -> Callable[[Reply, Run], str]:
    """A turn's read: what the wells hold, and -- after a play -- the proof the shot landed: the
    player stands in the target's column with its colour, and its Score_Block fell."""
    def check(reply: Reply, run: Run) -> str:
        p1, p2, t1, t2 = field_of(binding, run, reply)
        if before is not None and before in run.replies:
            b1, b2, bt1, bt2 = field_of(binding, run, run.replies[before])
            one, two = picks(b1, bt1, b2, bt2)
            for who, was, target, now in (("P1", b1, one, p1), ("P2", b2, two, p2)):
                if not was.playing or not now.playing or target is None:
                    # The shot, a clearing, or an icon's own animation set the player
                    # aside between the read and this one: its presses were not taken.
                    continue
                expect(now.column == target.column,
                       f"{who} stands in column {now.column}, not {target.column}: the move "
                       "did not land")
                expect(now.block == target.colour,
                       f"{who} holds colour {now.block}, not {target.colour}: the colour did "
                       "not land")
                if not target.icon and not target.mine:
                    expect(now.score_block < was.score_block,
                           f"{who}'s shot cleared nothing: Score_Block held "
                           f"{was.score_block} and holds {now.score_block}")
        return (f"P1 {blocks(t1)} blocks and P2 {blocks(t2)}; "
                f"Score_Block {p1.score_block} and {p2.score_block}; "
                f"level {p1.level} and {p2.level}")
    return check


def act_check(binding: Binding, before: str) -> Callable[[Reply, Run], str]:
    """A turn's plays: every step ran, and what the read before it asked each player to do."""
    def check(reply: Reply, run: Run) -> str:
        rows = reply.get("ran") or ()
        expect(reply.get("steps_completed") == reply.get("steps_total"),
               f"{reply.get('steps_completed')} of {reply.get('steps_total')} steps ran")
        for row in rows:
            body = row.get("reply") or {}
            expect(body.get("status") == "ok",
                   f"step {row.get('step')} ({row.get('op')}) answered {body.get('status')}")
        p1, p2, t1, t2 = field_of(binding, run, run.replies[before])
        one, two = picks(p1, t1, p2, t2)
        parts = []
        for who, p, target in (("P1", p1, one), ("P2", p2, two)):
            if not p.playing or target is None:
                continue
            parts.append(f"{who} into column {target.column}"
                         + (f" with colour {target.colour}" if not target.icon else " at an icon")
                         + (", a block of its own" if target.mine else "")
                         + f", a run of {len(target.cells)}")
        return "; ".join(parts) or "no block to fire at: the wells are between shots"
    return check


def blocks(well: list[list[int]]) -> int:
    """The well's blocks a shot can meet: an animating cell is already leaving."""
    return sum(1 for row in well for cell in row if cell and not animating(cell))


def epilogue(binding: Binding) -> list[Step]:
    """What follows the script on every platform: a picture of the board, and the close."""
    def args(run: Run) -> dict[str, Any]:
        dest = run.dir / "screen.png"
        dest.unlink(missing_ok=True)  # a picture is written only where no file is yet
        return {"dest": dest, "attach": False}

    return [Step("screen", "screen_view", args,
                 lambda reply, run: f"the board, {reply['width']}x{reply['height']}"),
            Step("close", "close", {}, lambda reply, run: f"closed: {reply['ended_by']}")]


def filmed(binding: Binding) -> tuple[Moment, ...]:
    """The moments of a play filmed turn by turn, which the DOS demo still records: the first
    blocks the two players clear, the line a single shot brings down once both wells have
    filled, and the first level giving way to LEVEL 2."""
    return (Moment(f"play {SHOT_ROUND}: act", f"play {SHOT_ROUND}: film",
                   "Both players fire into their wells and the first blocks clear"),
            Moment(f"play {LINE_ROUND}: act", f"play {LINE_ROUND}: film",
                   "A line comes down in one shot while both players read their wells"),
            Moment("the clear: finish", "level two: film",
                   "The first level cleared: LEVEL 2 written on one well, the next level's "
                   "blocks on the other"))


def film_frames(binding: Binding, milliseconds: int) -> int:
    """The whole frames this board runs for `milliseconds`: how its `run_for` lands, so the
    schedule holds a key for the same emulated time a turn's press did."""
    return round(milliseconds * binding.rate_hz / 1000)


def press_at(binding: Binding, action: str) -> tuple[str, str]:
    """The port and field one of the game's actions fires on this board."""
    bound = binding.inputs[action].args
    return str(bound["port"]), str(bound["field"])


def film_schedule(binding: Binding, run: Run, first: int = FILM_ROUND,
                  budget: int = FILM_FRAMES) -> tuple[list[tuple[int, str, str, int]], int]:
    """The turns from `first` on as one continuous schedule of key events, `(frame, port, field,
    value)` in the order they fire, and the frames it spans. Each turn is the one the play made,
    rebuilt from the read before it, and only whole turns that fit `budget` frames are kept.

    A key set at a frame notifier reaches the game's own read a frame later than one set at a
    debugger stop, so it is held a frame less and the pair it belongs to keeps the play's own
    frames: one press, and the next where the play's next press was.
    """
    hold = film_frames(binding, PAIR_HOLD_MS) - 1
    step = film_frames(binding, binding.step_wait_ms) + 1
    shot = film_frames(binding, binding.shot_wait_ms)
    if hold < 1 or step < 2 or shot < 1:
        raise Invalid("this board runs fewer than one frame for a press, a step or a shot, so "
                      "the film's schedule cannot hold them apart")
    events: list[tuple[int, str, str, int]] = []
    frame = 0
    for n in range(first, ROUNDS + 1):
        before = "the wells" if n == 1 else f"play {n - 1}: wells"
        expect(before in run.replies, f"the film needs the read {before!r}, and the run holds no "
                                      "such reply")
        p1, p2, t1, t2 = field_of(binding, run, run.replies[before])
        one, two = picks(p1, t1, p2, t2)
        first_acts, second_acts = actions("P1", p1, one), actions("P2", p2, two)
        length = max(len(first_acts), len(second_acts))
        if frame + length * (hold + step) + shot > budget:
            break
        for i in range(length):
            pair = [a for a in (first_acts[i] if i < len(first_acts) else None,
                                second_acts[i] if i < len(second_acts) else None) if a]
            events += [(frame, *press_at(binding, a), 1) for a in pair]
            frame += hold
            events += [(frame, *press_at(binding, a), 0) for a in pair]
            frame += step
        frame += shot
    expect(bool(events), f"the play has no turn at {first} to film against a budget of "
                         f"{budget} frames")
    return events, frame


def film_script(events: Sequence[tuple[int, str, str, int]]) -> str:
    """The schedule as one Lua chunk: a frame notifier sets and clears each field on its own
    frame, so the recording runs the turns with no stop between them. The subscription is kept
    in a global: MAME drops a notifier whose handle nothing holds, and the schedule would stop
    a few frames in."""
    index: dict[tuple[str, str], int] = {}
    fields: list[tuple[str, str]] = []
    rows: list[str] = []
    for frame, port, field, value in events:
        key = (field, port)
        if key not in index:
            index[key] = len(fields) + 1
            fields.append(key)
        rows.append(f"{{{frame},{index[key]},{value}}}")
    table = ",".join(f'{{"{field}","{port}"}}' for field, port in fields)
    return ("local ports=manager.machine.ioport.ports "
            f"local F={{{table}}} "
            f"local E={{{','.join(rows)}}} "
            "local start=nil local i=1 "
            "_G._mame_mcp_film = emu.add_machine_frame_notifier(function() "
            "local s=nil for _,x in pairs(manager.machine.screens) do s=x break end "
            "local fr=s and s:frame_number() or -1 "
            "if start==nil then start=fr end "
            "local t=fr-start "
            "while i<=#E and E[i][1]<=t do "
            "local e=E[i] local f=ports[F[e[2]][2]].fields[F[e[2]][1]] "
            "if f~=nil then if e[3]==1 then f:set_value(1) else f:clear_value() end end "
            "i=i+1 end end)")


def film(binding: Binding) -> list[Step]:
    """The continuous film of the play: the run's own state before the last turns of LEVEL 1,
    the recorded turns replayed as one schedule with no stop between them, and one recording of
    it, which the loop's moments are cut from. The sound of the same stretch is recorded from
    the same state and the same schedule, so the video and its sound are one run of the game."""
    def load_args(run: Run) -> dict[str, Any]:
        return {"method": "load", "name": f"play-{FILM_ROUND - 1}"}

    def loaded(reply: Reply, run: Run) -> str:
        verified = reply.get("verified")
        expect(verified is True or (verified is None and isinstance(reply.get("path"), str)
                                    and Path(reply["path"]).is_file()),
               f"the state did not load back: {reply.get('verified', reply.get('path'))}")
        frame = reply.get("frame")
        return ("the turn before the film loaded back"
                + (f", frame {frame}" if isinstance(frame, int) else ""))

    def arm_args(run: Run) -> dict[str, Any]:
        events, frames = film_schedule(binding, run)
        return {"steps": [{"op": "lua", "script": film_script(events), "seconds": 5}],
                "settle_seconds": WAIT_S, "summaries": True}

    def armed(reply: Reply, run: Run) -> str:
        rows: list[dict[str, Any]] = list(reply.get("ran") or [])
        expect(reply.get("steps_completed") == reply.get("steps_total"),
               f"{reply.get('steps_completed')} of {reply.get('steps_total')} steps ran")
        expect(bool(rows) and all((row.get("reply") or {}).get("status") == "ok"
                                  for row in rows),
               f"the schedule was refused: {rows[-1].get('reply') if rows else 'no step ran'}")
        events, frames = film_schedule(binding, run)
        return (f"the recorded turns replayed as one schedule of {len(events)} key events "
                f"over {frames} frames")

    def sound_args(run: Run) -> dict[str, Any]:
        dest = run.dir / "film-sound.wav"
        dest.unlink(missing_ok=True)  # the server writes no file over an existing one
        return {"frames": FILM_FRAMES, "dest": dest, "seconds": RECORD_SECONDS}

    def heard(reply: Reply, run: Run) -> str:
        path = reply.get("path")
        expect(isinstance(path, str) and Path(path).is_file(),
               f"the film's sound was not written: {path}")
        expect(reply.get("verdict") == "ELAPSED",
               f"the film's sound ended {reply.get('verdict')!r}")
        expect(reply.get("began") is True and reply.get("ended") is True,
               "the film's sound did not both begin and end")
        samples = reply.get("samples")
        expect(isinstance(samples, int) and samples > 0,
               f"the film's sound holds {samples} samples")
        return f"the film's sound, {samples} samples at {reply['sample_rate_hz']} Hz"

    return [Step("film: load", "state_write", load_args, loaded, volatile=SAVE_VOLATILE),
            Step("film: arm", "perform", arm_args, armed),
            recording("film: record", FILM_FRAMES),
            Step("film: load twice", "state_write", load_args, loaded, volatile=SAVE_VOLATILE),
            Step("film: arm twice", "perform", arm_args, armed),
            Step("film: sound", "audio_record", sound_args, heard,
                 volatile={"path": "the run's own directory"})]


def film_moments() -> tuple[Moment, ...]:
    """The loop's moments: four windows of the one continuous recording, from the last turns of
    LEVEL 1 through the clear to the first turns of LEVEL 2."""
    captions = (
        "Both players fire into their own wells as the last LEVEL 1 blocks come down",
        "The second player finishes its level and its new well drops in",
        "The first player finishes too, and both players stand on LEVEL 2",
        "Both players work the new LEVEL 2 blocks, each in its own well",
    )
    return tuple(Moment("film: arm", "film: record", caption,
                        skip=n * FILM_MOMENT_FRAMES, frames=FILM_MOMENT_FRAMES)
                 for n, caption in enumerate(captions))
