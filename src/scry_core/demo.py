"""Runs a demo: one server started over stdio, the calls a prompt asks a model to make, each
answer checked, and a transcript that does not drift from the server.

A server repository declares a `Demo` in `demos/<name>/demo.py` and hands it to `main`
(`--binary`, `--transcript`, `--update`, plus `--cwd`, `--rompath`, `--shared` and `--display`
where the demo `offers` them). Options reach the step declared `options=True`, or only those a
frozenset names. `Demo.about` is what `--help` tells whoever has the demo in front of them: the
program it needs and how to run it.

stdout is `OK <step>: <summary>` or `FAIL <step>: <why>` per step run, then
`DEMO <name>: <n> steps, <k> OK` and the paths of the whole transcript and the NORMALISED one.
Exit codes: 0 every step OK; 1 a step failed (later ones are not run); 2 a usage error; 3
INVALID, nothing was demonstrated (zero steps, options nothing takes, a `precheck` reason, a
server that did not start, a check raising `Invalid`, a capture the run did not write, a moment
its recordings do not hold, a loop that could not be made). A demo declared wrongly is no run:
`declared` raises `ValueError` before the first call. The run ends with the cleanup call unless
its last step made it, so no emulator outlives it.

`--update` writes into `Demo.folder`, only after a run whose every step was OK: the whole run
as `FULL_NAME`, the capture as `screen.png` shown at 4:3 and cut as the loop is, the loop, and for
a demo that names its sound (`sound`, or `sound_path` when no reply carries it) two movies of the
loop's cuts and that WAV: `ORIGINAL_NAME` and `MOVIE_NAME`. A run also writes `timeline`'s
document beside the transcript, which a decorator reads to draw over the clip.

A demo's `Moment`s are what its `loop.webp` shows, cut from the run's own recordings by `motion`:
the file a `record` step wrote, or the video of a session that records itself (`Demo.video`), cut
by the `frame` the replies carry.

Normalisation hides what differs between two honest runs and nothing else: `$HOME` as `~`, the
repository root as `.`, the values of `VOLATILE` keys (and the demo's and step's own) in a reply
as `<volatile>`, a written picture's `bytes` and `sha256`, and `host_args` keys in a call's
arguments as `<host>`; a step's `optional` keys are left out. Hiding is by key, so a reply
echoing a host argument needs that key in `volatile` too. A step's summary is never searched.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import CallToolResult

from scry_core import example, file_names, fresh, motion, prose, timeline
from scry_core.verdict import EXIT_FAIL, EXIT_INVALID, EXIT_PASS, Invalid

FULL_NAME = "TRANSCRIPT.md"
VOLATILE_MARK = "<volatile>"
HOST_MARK = "<host>"
#: The movies a demo that names its sound writes beside its loop, both of the loop's cuts and the
#: sound of the same run: the original, at the recording's own size, VP9 without loss and FLAC;
#: and the web movie, at the size a page shows it, VP9 and Opus.
ORIGINAL_NAME = "original.mkv"
MOVIE_NAME = "loop.webm"
MOVIE_CRF = "32"
MOVIE_AUDIO_BITRATE = "96k"
#: The tool whose reply names the AVI it wrote, and the reply key every stop counts frames in.
RECORD_TOOL = "record"
FRAME_KEY = "frame"
#: The wall-clock seconds a recording may take: an emulator under its debugger can run well
#: below real speed, and a recording cut at its bound fails the step.
RECORD_SECONDS = 300

#: The tool every Scry server ends a session with.
CLEANUP_TOOL = "close"
#: The tool that says where a session's window is, and brings it forward when asked.
WINDOW_TOOL = "window"

#: Every Scry tool bounds its own waits (`vocabulary.WAIT_MAX_S`), so past that a server will
#: not answer.
CALL_TIMEOUT_S = 900

#: The options a demo can offer beyond `--binary`, as its server's `start` spells them.
OFFERABLE = frozenset({"cwd", "rompath", "shared", "display"})

#: The reason a demo's `host_args` gives for hiding which display a run's window opened on.
DISPLAY = "the host's display layout"


def window_args(run: Run) -> dict[str, Any]:
    """What a demo's `start` asks of the window: watched, behind so it takes nobody's focus, on
    the display `--display` names and the host's main one otherwise. A watched run (`--watch`)
    starts in the front mode a regular app has."""
    return {"shared": True, "background": not run.watch,
            "display": run.options.get("display", 0)}

#: Reply keys whose values differ between two honest runs, each with the reason. A demo adds
#: its own through `Demo.volatile`, and a step those that vary in it alone through
#: `Step.volatile`.
VOLATILE: Mapping[str, str] = {
    "pid": "the operating system's process id, new on every launch",
    "stub_port": "a free port picked at launch",
    "scratch_dir": "a temporary directory created per session",
    "errorlog_path": "a file inside the per-session temporary directory",
    "stdout_path": "a file inside the per-session temporary directory",
    "boot_lua_path": "a file inside the per-session temporary directory",
    "query_s": "wall-clock time a query took",
    "after_s": "wall-clock time since a launch",
    "since_s": "wall-clock time since a stop",
    "wall_at": "a wall-clock timestamp",
    "elapsed_s": "wall-clock time a call took",
}

#: What a recording reports of the machine it ran: it begins where the demo left the machine, and
#: how many frames it got from there, the clock and cycles at both ends, the place it stopped with
#: the survey of that stop, and the file's size all follow that start.
RECORDING_TIMING: Mapping[str, str] = {
    key: "it follows where the recording began, which the host reached"
    for key in ("summary", "frame", "frame_before", "frame_after", "frame_begin", "frame_end",
                "avi_frames", "bytes", "cycles", "emulated_before_s", "emulated_after_s", "polls",
                "stop_seq", "pc", "cpu_mode", "regs", "instruction", "following", "watches",
                "watch_hit", "regpoint_hit", "e9", "cause", "note")}


class StepFailed(Exception):
    """A step's answer was not the one its check asked for: the message says why."""


def expect(holds: bool, why: str) -> None:
    """A step's check: `StepFailed` with `why` unless `holds`."""
    if not holds:
        raise StepFailed(why)


@dataclass(frozen=True)
class Reply(Mapping[str, Any]):
    """One tool's answer as a mapping, plus the media type of each non-text part."""

    data: dict[str, Any]
    attachments: tuple[str, ...] = ()

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.data)

    def __len__(self) -> int:
        return len(self.data)


@dataclass
class Run:
    """What a step's arguments and checks read: options, output directory, replies by step name,
    and whether somebody watches it (`--watch`)."""

    dir: Path
    options: dict[str, Any] = field(default_factory=dict)
    replies: dict[str, Reply] = field(default_factory=dict)
    #: A watched run is launched in the window mode a regular app has, so its window can be brought
    #: forward once it is up; behind, the emulator may never become the front application.
    watch: bool = False


Args = Mapping[str, Any] | Callable[[Run], Mapping[str, Any]]


@dataclass(frozen=True)
class Step:
    """One call: `tool` with `args` (or a function of the run giving them). `check` returns the
    summary printed beside OK and raises `StepFailed` to say why not; a reply whose `status` is
    not `ok` fails before `check`. `options` marks the step the command line's options merge
    into (the server's `start`): `True` for all, or the set it takes. `volatile` hides reply keys
    in this step alone, `optional` drops those a server sends only sometimes, each with its
    reason. `failure` words the FAIL of a non-`ok` reply. A check raising `Invalid` ends the run
    INVALID."""

    name: str
    tool: str
    args: Args
    check: Callable[[Reply, Run], str]
    options: bool | frozenset[str] = False
    volatile: Mapping[str, str] = field(default_factory=dict)
    optional: Mapping[str, str] = field(default_factory=dict)
    failure: Callable[[Reply, Run], str] | None = None
    #: An exception in the call itself (timeout, server gone) is INVALID rather than FAIL.
    broken_is_invalid: bool = False
    #: The input the call fired, read from the arguments it was given and its reply, for the
    #: run's timeline.
    events: Callable[[Mapping[str, Any], Reply], Sequence[timeline.Event]] | None = None


@dataclass(frozen=True)
class Moment:
    """A stretch of the run the demo's loop shows: the screen from the end of step `after` to the
    end of step `until`, a `record` step right after it or a later step of a session that records
    itself. `frames` of it are shown from its frame `skip`; 0 is to its end."""

    after: str
    until: str
    skip: int = 0
    frames: int = 0


#: What a demo draws its loop's cuts with: given the demo, the run and its timeline, the
#: `motion.Decorator` `motion.build` draws each cut with.
Decoration = Callable[["Demo", "Run", Mapping[str, Any]], motion.Decorator]


@dataclass(frozen=True)
class Demo:
    """A demo as declared. `offers` names the `OFFERABLE` options it accepts, `reads` those it
    reads from `run.options` itself. `folder` is where `--update` commits the run's outputs and
    `capture` the image one step writes in `run.dir`. `precheck` answers why it cannot run.
    `host_args` maps argument keys that are the host's own to their reasons. `verdict` words the
    last line, `about` is what `--help` adds. `moments` are what the loop shows, `video` the
    folder a session that records itself writes its video in. `sound` names the step whose reply
    carries the WAV the movies take, and `sound_path` names it when no reply does. `decorator`
    draws over the loop's cuts from the run's timeline."""

    name: str
    root: Path
    server: Sequence[str]
    steps: Sequence[Step]
    folder: Path | None = None
    capture: Callable[[Run], Path] | None = None
    offers: frozenset[str] = frozenset()
    precheck: Callable[[Run], str] | None = None
    volatile: Mapping[str, str] = field(default_factory=dict)
    host_args: Mapping[str, str] = field(default_factory=dict)
    reads: frozenset[str] = frozenset()
    verdict: Callable[[int, int], str] | None = None
    about: str = ""
    moments: Sequence[Moment] = ()
    video: Callable[[Run], Path] | None = None
    decorator: Decoration | None = None
    #: The step whose reply names the WAV the loop's sound is.
    sound: str = ""
    #: Where the run writes the loop's WAV, when no step's reply names it.
    sound_path: Callable[[Run], Path] | None = None
    #: The step at whose end the WAV begins, for a session whose video begins long before it;
    #: left out, the WAV begins with the recording each cut is taken from.
    sound_from: str = ""
    #: The most frames a second the loop keeps, and the size it is written at. Left out, the
    #: loop is `motion.RATE_MAX` and the sharp fit within `motion.FIT`. The original keeps the
    #: recording's own rate and size, and so does the web movie unless a decorator drew the loop.
    rate: int | None = None
    canvas: tuple[int, int] | None = None


def block_span(text: str, begin: str, end: str) -> tuple[int, int]:
    """Where the block between `begin` and `end` sits in `text`; bad markers raise `Invalid`."""
    if text.count(begin) != 1 or text.count(end) != 1:
        raise Invalid(f"the document must hold {begin} and {end} exactly once each "
                      f"(found {text.count(begin)} and {text.count(end)})")
    start, stop = text.index(begin) + len(begin), text.index(end)
    if stop < start:
        raise Invalid(f"{end} comes before {begin}")
    return start, stop


def block_of(text: str, begin: str, end: str) -> str:
    """The generated block of `text`, without its framing newlines."""
    start, stop = block_span(text, begin, end)
    return text[start:stop].strip("\n")


def with_block(text: str, block: str, begin: str, end: str) -> str:
    """`text` with a generated block replaced by `block`."""
    start, stop = block_span(text, begin, end)
    return f"{text[:start]}\n{block.strip(chr(10))}\n{text[stop:]}"


def first_difference(want: str, got: str, sides: tuple[str, str]) -> str:
    """The first line where `got` departs from `want`, or empty; `sides` names each."""
    a, b = want.splitlines(), got.splitlines()
    for i, (x, y) in enumerate(zip(a, b, strict=False), start=1):
        if x != y:
            return f"line {i}: {sides[0]} has {x!r}, {sides[1]} has {y!r}"
    if len(a) != len(b):
        return f"line {min(len(a), len(b)) + 1}: {sides[0]} has {len(a)}, {sides[1]} {len(b)}"
    return ""


def _marked(mark: str) -> Callable[[re.Match[str]], str]:
    """A substitution writing `mark`, then the path's `rest` with forward slashes."""
    return lambda m: mark + m["rest"].replace("\\", "/")


@dataclass(frozen=True)
class Normaliser:
    """Spells the host's paths, volatile reply values and host arguments for any host."""

    root: Path
    home: Path
    volatile: Mapping[str, str]
    host: Mapping[str, str] = field(default_factory=dict)
    #: Further prefixes with their marks, longest first: one may lie inside the root or home.
    marks: Mapping[str, str] = field(default_factory=dict)

    def text(self, text: str) -> str:
        """`text` with the root as `.` and the home as `~` where one begins a path, never inside a
        longer name (`/Users/mx` is not under `/Users/m`). A prefix of `/` is left alone."""
        marks = sorted(self.marks.items(), key=lambda pm: -len(pm[0]))
        for prefix, mark in (*marks, (str(self.root), "."), (str(self.home), "~")):
            prefix = prefix.rstrip("/\\")
            if prefix:
                # The rest of the path keeps its words and loses Windows' separators.
                text = re.sub(r"(?<![\w.-])" + re.escape(prefix)
                              + r"(?P<rest>[\\/][^\s\"'`,;:=&|)\]}]*|(?![\w.-]))",
                              _marked(mark), text)
        return text

    def reply(self, value: Any, also: Mapping[str, str] | None = None,
              dropped: Collection[str] = ()) -> Any:
        """A reply with paths spelled, volatile keys' values hidden, `also` included, and the
        `dropped` keys left out."""
        return self._value(value, {**self.volatile, **(also or {})}, VOLATILE_MARK,
                           frozenset(dropped))

    def arguments(self, value: Any) -> Any:
        """The demo's arguments with paths spelled and host-owned keys hidden."""
        return self._value(value, self.host, HOST_MARK)

    def _value(self, value: Any, hidden: Mapping[str, str], mark: str,
               dropped: frozenset[str] = frozenset()) -> Any:
        if isinstance(value, dict) and mark == VOLATILE_MARK and _picture(value):
            hidden = {**hidden, **PICTURE_VOLATILE}
        if isinstance(value, dict):
            return {self.text(k): mark if k in hidden else self._value(v, hidden, mark, dropped)
                    for k, v in value.items() if k not in dropped}
        if isinstance(value, list | tuple):
            return [self._value(v, hidden, mark, dropped) for v in value]
        if isinstance(value, str):
            return self.text(value)
        return value


#: A written picture's size and digest: the pixels are the run's, the bytes the host zlib's.
PICTURE_VOLATILE = {key: "the host's zlib compresses the same pixels into different bytes"
                    for key in ("bytes", "sha256")}


def _picture(value: Mapping[str, Any]) -> bool:
    """Whether `value` is a written picture as a reply names it: a PNG path with its digest."""
    path = value.get("path")
    return isinstance(path, str) and path.lower().endswith(".png") and "sha256" in value


def placeholder(root: Path) -> str:
    """The repository as a reader copies it: absolute, as tool paths are."""
    return f"/path/to/{root.name}"


def _entry(n: int, tool: str, args: Mapping[str, Any], reply: Reply | None, line: str) -> str:
    """One transcript step: verdict line, then call and reply folded."""
    parts = [f"**{n}. `{tool}`**: {line}", "",
             "<details><summary>call and reply</summary>", "", example.fenced(dict(args))]
    if reply is not None:
        parts += ["", example.fenced(reply.data)]
        if reply.attachments:
            parts += ["", "Also attached: " + ", ".join(reply.attachments) + "."]
    parts += ["", "</details>"]
    return "\n".join(parts)


@dataclass
class Transcripts:
    """The run's transcripts; every entry goes to each, normalised through `Normaliser`."""

    norm: Normaliser
    whole: list[str] = field(default_factory=list)
    normalised: list[str] = field(default_factory=list)

    def add(self, n: int, step: Step, args: Mapping[str, Any], reply: Reply | None,
            line: str) -> None:
        """One step's entry in every transcript."""
        self.whole.append(_entry(n, step.tool, args, reply, line))
        normal = None if reply is None else Reply(
            self.norm.reply(reply.data, step.volatile, step.optional), reply.attachments)
        self.normalised.append(_entry(n, step.tool, self.norm.arguments(dict(args)), normal,
                                      self.norm.text(line)))


def _reply(result: CallToolResult) -> Reply:
    """A `CallToolResult` as a `Reply`; one flagged as an error carries no `ok` status."""
    structured = result.structured_content
    data: dict[str, Any] | None = structured if isinstance(structured, dict) else None
    attachments: list[str] = []
    for part in result.content:
        if part.type != "text":
            attachments.append(getattr(part, "mime_type", None) or part.type)
        elif data is None:
            data = _document(part.text)
    data = data if data is not None else {}
    if result.is_error and "status" not in data:
        data = {"status": "error", **data}
    return Reply(data, tuple(attachments))


def _document(text: str) -> dict[str, Any]:
    """`text` as a JSON document, else itself under `text`."""
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}
    return loaded if isinstance(loaded, dict) else {"value": loaded}


def _why(e: BaseException) -> str:
    """An exception as one line; the type is named so an empty message still gives a reason."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    text = " ".join(str(e).split())
    return text if isinstance(e, StepFailed) and text else (
        f"{type(e).__name__}: {text}" if text else type(e).__name__)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _refused(reply: Reply, tool: str) -> str:
    """Why a reply that is not `ok` failed its step, in the reply's own words."""
    said = reply.get("summary") or reply.get("message") or reply.get("text") or "no reason given"
    return f"{tool} answered {reply.get('status')!r}: {said}"


@dataclass
class Outcome:
    """A run's stdout lines, transcripts and exit code."""

    lines: list[str]
    transcripts: Transcripts
    timeline: timeline.Builder
    code: int = EXIT_PASS


async def _drive(demo: Demo, run: Run, stderr_path: Path, norm: Normaliser) -> Outcome:
    out = Outcome([], Transcripts(norm), timeline.Builder(demo.name))
    params = StdioServerParameters(command=demo.server[0], args=list(demo.server[1:]),
                                   cwd=str(demo.root), env=dict(os.environ))
    passed, started = 0, False
    with stderr_path.open("w", encoding="utf-8") as errlog:
        try:
            async with Client(stdio_client(params, errlog=errlog),
                              read_timeout_seconds=CALL_TIMEOUT_S) as client:
                started = True
                closed = False
                for n, step in enumerate(demo.steps, start=1):
                    ok, line, args, reply, events = await _step(client, step, run)
                    out.lines.append(norm.text(line))
                    out.transcripts.add(n, step, args, reply, line)
                    out.timeline.add(step.name, step.tool, norm.arguments(args),
                                     _status(reply, ok), counted(reply), events,
                                     rows=ran(reply))
                    closed = ok and step.tool == CLEANUP_TOOL
                    if not ok:
                        out.code = EXIT_INVALID if line.startswith("INVALID") else EXIT_FAIL
                        break
                    passed += 1
                    if run.watch and step.tool == "start":
                        shown = await _show_window(client)
                        out.lines.append(norm.text(shown[0]))
                        out.transcripts.whole.append(f"Watched `{WINDOW_TOOL}`:\n\n"
                                                     + example.fenced(shown[1].data))
                        if shown[1].get("status") != "ok":
                            out.code = EXIT_FAIL
                            break
                if not closed:
                    await _cleanup(client, out)
        except Exception as e:  # outside a step
            out.code = EXIT_FAIL if started else EXIT_INVALID
            out.lines.append(
                f"FAIL {demo.name}: the session with the server ended in an error ({_why(e)}); "
                f"its stderr is in {stderr_path}" if started else
                f"INVALID: the server did not start ({_why(e)}); its stderr is in {stderr_path}")
            if not started:
                return out
    if out.code != EXIT_INVALID:              # an INVALID line is the run's last word
        out.lines.append(demo.verdict(len(demo.steps), passed) if demo.verdict else
                         f"DEMO {demo.name}: {prose.counted(len(demo.steps), 'step')}, {passed} OK")
    return out


async def _step(client: Client, step: Step, run: Run
                ) -> tuple[bool, str, Mapping[str, Any], Reply | None, Sequence[timeline.Event]]:
    """Run one step: ok, its line, the arguments sent, the reply and the input it fired."""
    args: Mapping[str, Any] = {}
    reply: Reply | None = None
    events: Sequence[timeline.Event] = ()
    try:
        built = dict(step.args(run) if callable(step.args) else step.args)
        if step.options:
            built.update({k: v for k, v in run.options.items()
                          if step.options is True or k in step.options})
        args = json.loads(json.dumps(built, default=str))
        reply = _reply(await client.call_tool(step.tool, dict(args)))
        run.replies[step.name] = reply
        if reply.get("status") != "ok":
            raise StepFailed(step.failure(reply, run) if step.failure else
                             _refused(reply, step.tool))
        summary = step.check(reply, run)
        if not isinstance(summary, str):
            raise StepFailed(f"the check returned {summary!r}, not a summary")
        if step.events is not None:
            events = tuple(step.events(args, reply))
        return True, f"OK {step.name}: {_one_line(summary)}", args, reply, events
    except Invalid as e:
        return False, f"INVALID {step.name}: {_one_line(str(e))}", args, reply, ()
    except StepFailed as e:
        return False, f"FAIL {step.name}: {_why(e)}", args, reply, ()
    except Exception as e:
        kind = "INVALID" if step.broken_is_invalid and reply is None else "FAIL"
        return False, f"{kind} {step.name}: {_why(e)}", args, reply, ()


def _status(reply: Reply | None, ok: bool) -> str:
    """A call's status in the timeline: the reply's own, `ended` when there was none."""
    return "ended" if reply is None else str(reply.get("status", "ok" if ok else "failed"))


async def _show_window(client: Client) -> tuple[str, Reply]:
    """A watched run's window brought to the front once it is up, its line and the reply: the
    window is read back, never inferred from the launch."""
    try:
        reply = _reply(await client.call_tool(WINDOW_TOOL, {"front": True}))
    except Exception as e:
        return f"FAIL {WINDOW_TOOL}: the window could not be brought forward ({_why(e)})", Reply(
            {"status": "broken", "summary": _why(e)})
    said = _one_line(str(reply.get("summary", "")).strip()) or "the emulator's window"
    return (f"OK {WINDOW_TOOL}: {said}" if reply.get("status") == "ok"
            else f"FAIL {WINDOW_TOOL}: {said}"), reply


async def _cleanup(client: Client, out: Outcome) -> None:
    """The cleanup call: its answer goes to the whole transcript only, never the verdict."""
    try:
        reply = _reply(await client.call_tool(CLEANUP_TOOL, {}))
        out.transcripts.whole.append(f"Cleanup `{CLEANUP_TOOL}`:\n\n"
                                     + example.fenced(reply.data))
    except Exception as e:  # the verdict is already formed; this only reports
        out.transcripts.whole.append(f"Cleanup `{CLEANUP_TOOL}` failed: {_why(e)}")


#: Every option a demo can be given: `--binary` always, the rest where it offers them.
KNOWN_OPTIONS = OFFERABLE | {"binary"}


def declared(demo: Demo) -> None:
    """Refuse, as `ValueError`, what a demo declares wrongly, before any call: unknown option
    names, a step that is no step, a moment past its limits."""
    for step in demo.steps:
        for declared in ("volatile", "optional"):
            if not isinstance(getattr(step, declared), Mapping):
                raise ValueError(f"step {step.name}: `{declared}` is "
                                 f"{getattr(step, declared)!r}, not a mapping of keys to their "
                                 "reasons")
        if not isinstance(step.options, bool | frozenset):
            raise ValueError(f"step {step.name}: `options` is {step.options!r}, not True, False "
                             "or a frozenset of option names")
    names = [step.name for step in demo.steps]
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"the demo {demo.name} names {twice} more than once: a step's reply is "
                         "kept under its name, and a moment is found by it")
    if demo.sound and demo.sound not in names:
        raise ValueError(f"the demo {demo.name} names {demo.sound!r} as its sound, which is no "
                         "step of it")
    if (demo.sound or demo.sound_path is not None) and not demo.moments:
        raise ValueError(f"the demo {demo.name} names a sound and no moment, so it has no loop "
                         "to write a movie of")
    _moments_declared(demo)
    named = {("offers", n) for n in demo.offers - OFFERABLE} | {
        ("reads", n) for n in demo.reads - KNOWN_OPTIONS} | {
        (f"step {s.name}", n) for s in demo.steps if isinstance(s.options, frozenset)
        for n in s.options - KNOWN_OPTIONS}
    if named:
        raise ValueError(f"the demo {demo.name} names options the runner does not know: "
                         f"{sorted(named)}; it knows {sorted(KNOWN_OPTIONS)}")


def _moments_declared(demo: Demo) -> None:
    """Refuse moments the demo's own steps cannot give, before a call is made."""
    names = [step.name for step in demo.steps]
    tools = {step.name: step.tool for step in demo.steps}
    if len(demo.moments) > motion.CUTS_MAX:
        raise ValueError(f"the demo {demo.name} declares {len(demo.moments)} moments, and a "
                         f"loop shows at most {motion.CUTS_MAX}")
    for moment in demo.moments:
        if unknown := [name for name in (moment.after, moment.until) if name not in names]:
            raise ValueError(f"a moment of the demo {demo.name} names {unknown}, which "
                             f"{'is' if len(unknown) == 1 else 'are'} no step of it")
        gap = names.index(moment.until) - names.index(moment.after)
        if tools[moment.until] == RECORD_TOOL and gap != 1:
            raise ValueError(f"the moment until {moment.until!r} is a recording, so it shows "
                             f"what followed the step before it, not {moment.after!r}")
        if tools[moment.until] != RECORD_TOOL and (gap < 1 or demo.video is None):
            raise ValueError(f"the moment from {moment.after!r} to {moment.until!r} needs "
                             f"{moment.until!r} after {moment.after!r} and the demo's `video`, "
                             "the folder its session records itself in")
        if moment.skip < 0 or moment.frames < 0:
            raise ValueError(f"the moment until {moment.until!r}: `skip` and `frames` count "
                             "frames, so neither is negative")


def recorded(frames: int, said: Callable[[Reply, Run], str] | None = None
             ) -> Callable[[Reply, Run], str]:
    """The check of a `record` step a moment shows: the AVI began, ended at its last frame and
    is on disk. `said` words the summary."""
    def check(reply: Reply, run: Run) -> str:
        path = reply.get("path")
        if not isinstance(path, str):
            raise StepFailed("the reply names no `path`, so what it wrote is unknown")
        if reply.get("began") is not True or reply.get("ended") is not True:
            raise StepFailed(f"the recording at {path} did not both begin and end: the run read "
                             "no file the reply can answer for")
        if not isinstance(reply.get("avi_frames"), int):
            raise StepFailed(f"the reply names no `avi_frames`, so what {path} holds is unknown")
        if reply.get("verdict") != "ELAPSED":
            raise StepFailed(f"the recording at {path} ended {reply.get('verdict')!r}: a bound or "
                             "a stop cut it, so the file is not the stretch the demo asked for")
        if not Path(path).is_file():
            raise StepFailed(f"{path} was not written by this call")
        return said(reply, run) if said else f"recorded {frames} frames in {path}"
    return check


def recording(name: str, frames: int, said: Callable[[Reply, Run], str] | None = None) -> Step:
    """A step that records `frames` frames into the run's directory, for a `Moment` to show: the
    machine runs them, so the step stands where the demo would otherwise let it run."""
    def args(run: Run) -> dict[str, Any]:
        dest = run.dir / file_names.name(file_names.word(name, "the step's name"),
                                         extension="avi")
        dest.unlink(missing_ok=True)  # `record` writes only a file that is not there yet
        return {"frames": frames, "dest": dest, "seconds": RECORD_SECONDS}

    return Step(name, RECORD_TOOL, args, recorded(frames, said), volatile=RECORDING_TIMING)


def ran(reply: Reply | None) -> list[Mapping[str, Any]]:
    """The calls a wrapper ran, each with the frames it ran for: `perform`'s and a plan's under
    `ran`, `drive`'s under `act`; none for a reply that names no step."""
    steps = reply.get("ran") if reply is not None else None
    act = reply.get("act") if reply is not None else None
    if not isinstance(steps, list) and isinstance(act, Mapping):
        steps = act.get("ran")
    return [row for row in steps if isinstance(row, Mapping)] if isinstance(steps, list) else []


def counted(reply: Reply | None) -> tuple[int | None, int | None]:
    """The frames a reply says its call began and ended at: its own `frame_before` and
    `frame_after`, else the last `frame` it counts for the end; None for what it does not say."""
    if reply is None:
        return None, None
    begun, ended = reply.get("frame_before"), reply.get("frame_after")
    return (begun if type(begun) is int else None,
            ended if type(ended) is int else last_under(reply.data, FRAME_KEY))


def last_under(value: Any, key: str) -> int | None:
    """The last whole number under `key` anywhere in `value`, in the order it was written."""
    found = None
    if isinstance(value, Mapping):
        for k, v in value.items():
            inner = v if k == key and isinstance(v, int) and not isinstance(v, bool) \
                else last_under(v, key)
            found = inner if inner is not None else found
    elif isinstance(value, list | tuple):
        for v in value:
            inner = last_under(v, key)
            found = inner if inner is not None else found
    return found


def _placed(run: Run) -> dict[str, int]:
    """The frame each step stands at: the one its reply counts, or the last counted before it."""
    placed: dict[str, int] = {}
    for name, reply in run.replies.items():
        frame = counted(reply)[1]
        if frame is not None or placed:
            placed[name] = frame if frame is not None else list(placed.values())[-1]
    return placed


def _sound_offset(demo: Demo, run: Run, shown: Sequence[motion.Cut]) -> float:
    """The seconds into the WAV where the first cut begins."""
    if not shown:
        return 0.0
    if not demo.sound_from:
        return float(motion.offset_of(shown[0])) if shown[0].first else 0.0
    placed, first = _placed(run), demo.moments[0]
    for name in (demo.sound_from, first.after):
        if name not in placed:
            raise Invalid(f"`sound_from` {demo.sound_from!r} and the first moment need replies "
                          f"that count a frame, and {name!r} has none")
    ahead = placed[first.after] + first.skip - placed[demo.sound_from]
    if ahead < 0:
        raise Invalid(f"the sound of {demo.name} begins after the first moment does")
    return float(Fraction(ahead) / motion.facts(shown[0].source)[1])


def _span(demo: Demo, run: Run, moment: Moment) -> tuple[Path, int, int]:
    """Where the stretch from `moment.after` to `moment.until` sits in the session's own video:
    the file, its first frame and how many. The video's last frame is the last one any reply
    counted, so a place is counted back from the end; a step whose reply counts no frame stands
    at the last one counted before it. A video longer than the last frame counted means a later
    step moved the machine uncounted, and is refused: every place would be read late."""
    if demo.video is None:
        raise Invalid(f"the demo {demo.name} names no `video` for its moments")
    folder = demo.video(run)
    files = sorted(folder.glob("*.avi"))
    if not files:
        raise Invalid(f"the session wrote no video in {folder}, so there is no moment to cut")
    placed = _placed(run)
    if lacking := [name for name in (moment.after, moment.until) if name not in placed]:
        raise Invalid(f"no reply up to step {lacking[0]!r} counts a `{FRAME_KEY}`, so the moment "
                      "it bounds cannot be found in the video")
    latest = list(placed.values())[-1]
    held = [motion.facts(file)[0] for file in files]
    if sum(held) > latest:
        raise Invalid(f"the session's video holds {sum(held)} frames and the last reply to count "
                      f"one counts frame {latest}: a step after it moved the machine without "
                      "counting, so end the run's last advance with a step whose reply counts "
                      f"its `{FRAME_KEY}`")
    first = sum(held) - (latest - placed[moment.after])
    frames = placed[moment.until] - placed[moment.after]
    before = 0
    for file, n in zip(files, held, strict=True):
        if before <= first and first + frames <= before + n:
            return file, first - before, frames
        before += n
    each = ", ".join(f"{file.name}: {n}" for file, n in zip(files, held, strict=True))
    raise Invalid(f"the moment from {moment.after!r} to {moment.until!r} is frames {first} to "
                  f"{first + frames - 1} of the session's video, which no one file of {folder} "
                  f"holds whole ({each})")


def cuts(demo: Demo, run: Run) -> list[motion.Cut]:
    """The demo's moments as cuts of the recordings this run wrote."""
    tools = {step.name: step.tool for step in demo.steps}
    found = []
    for moment in demo.moments:
        if tools[moment.until] == RECORD_TOOL:
            reply = run.replies[moment.until]
            source, first, held = Path(str(reply["path"])), 0, int(reply["avi_frames"])
        else:
            source, first, held = _span(demo, run, moment)
        if moment.skip >= held:
            raise Invalid(f"the moment until {moment.until!r} skips {moment.skip} frames of a "
                          f"stretch of {held}")
        frames = moment.frames or held - moment.skip
        if moment.skip + frames > held:
            raise Invalid(f"the moment until {moment.until!r} shows frames {moment.skip} to "
                          f"{moment.skip + frames - 1} of a stretch of {held}: it would run on "
                          "into what the next step did")
        found.append(motion.Cut(source, first + moment.skip, frames))
    return found


def _taken(demo: Demo) -> set[str]:
    """The options a step merges or the demo reads."""
    taken = set(demo.reads)
    for step in demo.steps:
        taken |= KNOWN_OPTIONS if step.options is True else set(step.options or ())
    return taken


def _parser(demo: Demo) -> argparse.ArgumentParser:
    about = f"\n\n{demo.about.strip()}" if demo.about.strip() else ""
    p = argparse.ArgumentParser(prog=f"demos/{demo.name}/demo.py", allow_abbrev=False,
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                description=f"Run the {demo.name} demo against its server.{about}",
                                epilog="Exit codes: 0 every step OK, 1 a step failed, 2 a usage "
                                       "error, 3 nothing was demonstrated.")
    p.add_argument("--binary", help="the emulator to start; left out, the server's own ladder")
    if "cwd" in demo.offers:
        p.add_argument("--cwd", help="the directory the emulator runs from, absolute or ~-led: "
                                     "your own copy of the program")
    if "rompath" in demo.offers:
        p.add_argument("--rompath", help="the directory holding the set's zip")
    if "shared" in demo.offers:
        p.add_argument("--shared", action="store_true", default=None,
                       help="somebody watches: a big window at real speed")
    if "display" in demo.offers:
        p.add_argument("--display", type=int,
                       help="the display the emulator's window opens on, 0 the main one")
    p.add_argument("--watch", action="store_true",
                   help="show the run: bring the emulator's window to the front once it is up, "
                        "and read back that it is there. Every run opens behind by itself")
    p.add_argument("--transcript", type=Path,
                   help="where the whole transcript goes; the run's other files go beside it")
    p.add_argument("--update", action="store_true",
                   help="write TRANSCRIPT.md, screen.png, the loop and its movies into the "
                        "demo's folder from this run")
    return p


def main(demo: Demo, argv: Sequence[str] | None = None) -> int:
    """Run `demo` as its command line asks; answer the exit code."""
    declared(demo)
    ns = _parser(demo).parse_args(argv)
    transcript: Path = (ns.transcript or demo.root / "tmp" / "demos" / demo.name
                        / "transcript.md").resolve()
    given = {"binary": ns.binary, "cwd": getattr(ns, "cwd", None),
             "rompath": getattr(ns, "rompath", None),
             "shared": getattr(ns, "shared", None),
             "display": getattr(ns, "display", None)}
    if empty := [k for k in ("binary", "cwd", "rompath") if given[k] == ""]:
        print(f"INVALID: --{empty[0]} names a path, and an empty one names nothing")
        return EXIT_INVALID
    run = Run(dir=transcript.parent, options={k: v for k, v in given.items() if v is not None},
              watch=ns.watch)
    try:
        code = execute(demo, run, transcript, ns.update)
    except Invalid as e:
        print(f"INVALID: {e}")
        code = EXIT_INVALID
    except Exception as e:  # INVALID, never a traceback
        print(f"INVALID: {_why(e)}")
        code = EXIT_INVALID
    sys.stdout.flush()
    return code


def execute(demo: Demo, run: Run, transcript: Path, update: bool = False) -> int:
    """Run `demo`, write its transcripts at `transcript`, answer the exit code; `Invalid` stops
    it before a verdict."""
    if not demo.steps:
        raise Invalid(f"the demo {demo.name} declares zero steps, so it demonstrates nothing")
    untaken = set(run.options) - _taken(demo)
    if untaken:
        raise Invalid(f"options {sorted(untaken)} were given and nothing in the demo "
                      f"{demo.name} takes them")
    if update:
        if demo.folder is None or demo.capture is None:
            raise Invalid(f"the demo {demo.name} names no `folder` and `capture`, so it has "
                          "nothing to update")
        if demo.moments:
            motion.programs()
            if demo.decorator is not None:
                _drawing_installed()
    why = demo.precheck(run) if demo.precheck else ""
    if why:
        raise Invalid(why)
    run.dir.mkdir(parents=True, exist_ok=True)
    capture = demo.capture(run) if demo.capture is not None else None
    if capture is not None:
        capture.unlink(missing_ok=True)  # only this run's picture may be committed
    norm = Normaliser(demo.root.resolve(), Path.home().resolve(),
                      {**VOLATILE, **demo.volatile}, demo.host_args)
    files = beside_transcript(transcript)
    files.timeline.unlink(missing_ok=True)  # only this run's may be read
    out = asyncio.run(_drive(demo, run, run.dir / "server.stderr", norm))
    if out.transcripts.whole:
        transcript.write_text("\n\n".join(out.transcripts.whole) + "\n", encoding="utf-8")
        files.normalised.write_text(_whole(out.transcripts.normalised), encoding="utf-8")
    if out.timeline.calls:
        files.timeline.write_text(out.timeline.dumps(), encoding="utf-8")
    for line in out.lines:
        print(line)
    if out.transcripts.whole:
        print(f"transcript: {transcript}")
        print(f"normalised: {files.normalised}")
    shown = cuts(demo, run) if out.code == EXIT_PASS and demo.moments else []
    if out.code == EXIT_PASS and update and capture is not None and demo.folder:
        _update(demo, run, demo.folder, capture, files, shown)
    return out.code


def load(demo_file: Path) -> Demo:
    """The `DEMO` a demo file declares, imported without running its command line."""
    spec = importlib.util.spec_from_file_location(f"demo_{demo_file.parent.name}", demo_file)
    if spec is None or spec.loader is None:
        raise TypeError(f"{demo_file} cannot be imported")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = getattr(module, "DEMO", None)
    if not isinstance(found, Demo):
        raise TypeError(f"{demo_file}'s DEMO is {found!r}, not a Demo")
    return found


@dataclass(frozen=True)
class Beside:
    """What a run writes beside its transcript: the normalised run and the run's timeline."""

    normalised: Path
    timeline: Path


def beside_transcript(transcript: Path) -> Beside:
    """The files a run writes beside `transcript`, named from its stem."""
    stem = file_names.word(transcript.stem, "transcript")
    return Beside(transcript.with_name(file_names.name(stem, "normalised", extension="md")),
                  transcript.with_name(file_names.name(stem, "timeline", extension="md"))
                  .with_suffix(".json"))


def _whole(entries: list[str]) -> str:
    """The normalised run as `FULL_NAME` carries it: what its marks stand for, then every call."""
    return (f"Every call of the run with its reply, in order: "
            f"{prose.counted(len(entries), 'call')}. "
            f"`{VOLATILE_MARK}` stands for a value that changes from run to run, and "
            f"`{HOST_MARK}` for one this host decides.\n\n" + "\n\n".join(entries) + "\n")


def _drawing_installed() -> None:
    """`Invalid` naming the extra a decorated loop needs, when it is not installed: before the
    emulator runs, not after."""
    try:
        importlib.import_module("scry_core.decorate")
    except ModuleNotFoundError as e:
        if e.name not in ("PIL", "numpy"):
            raise
        raise Invalid("a demo's loop is decorated with Pillow and numpy, scry-core's `decorate` "
                      "extra: install it (`uv sync --extra decorate`)") from e


def _joined(cuts: Sequence[motion.Cut]) -> tuple[list[Path], list[str]]:
    """The recordings `cuts` read, and the ffmpeg chains that trim each cut and join them as
    `[vc]`."""
    sources: list[Path] = []
    chains: list[str] = []
    for n, cut in enumerate(cuts):
        if cut.source not in sources:
            sources.append(cut.source)
        at = sources.index(cut.source)
        chains.append(f"[{at}:v]trim=start_frame={cut.first}:end_frame={cut.first + cut.frames}"
                      f",setpts=PTS-STARTPTS[v{n}]")
    joined = "".join(f"[v{n}]" for n in range(len(cuts)))
    chains.append(f"{joined}concat=n={len(cuts)}:v=1:a=0[vc]")
    return sources, chains


def movie_argv(cuts: Sequence[motion.Cut], sound: Path, box: motion.Box,
               dest: Path, ffmpeg: str, offset: float = 0.0, halved: bool = False) -> list[str]:
    """The ffmpeg call that writes `cuts` as one movie with `sound`, each frame cropped to `box`
    and scaled to the size the loop shows it at; `halved` halves a doubled recording first, as
    the loop did. `offset` seconds into the recording, the sound starts there."""
    columns, rows = box.display(motion.factor(box))
    sources, chains = _joined(cuts)
    half = "scale=iw/2:ih/2:flags=neighbor," if halved else ""
    graph = ";".join([*chains, f"[vc]{half}crop={box.width}:{box.height}:{box.x}:{box.y},"
                               f"scale={len(columns)}:{len(rows)}:flags=neighbor,setsar=1[v]"])
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            *[part for source in sources for part in ("-i", str(source))],
            "-i", str(sound), "-filter_complex", graph, "-map", "[v]",
            "-map", f"{len(sources)}:a",
            *(["-af", f"atrim=start={offset:.6f},asetpts=PTS-STARTPTS"] if offset else []),
            "-pix_fmt", "yuv420p",
            "-c:v", "libvpx-vp9", "-crf", MOVIE_CRF, "-b:v", "0", "-row-mt", "1",
            "-c:a", "libopus", "-b:a", MOVIE_AUDIO_BITRATE, "-shortest", str(dest)]


def original_argv(cuts: Sequence[motion.Cut], sound: Path | None, dest: Path, ffmpeg: str,
                  offset: float = 0.0) -> list[str]:
    """The ffmpeg call that writes `cuts` at the recording's own size and rate, losing nothing:
    VP9 lossless over planar RGB, and FLAC for `sound` if any."""
    sources, chains = _joined(cuts)
    heard = [] if sound is None else [
        "-map", f"{len(sources)}:a",
        *(["-af", f"atrim=start={offset:.6f},asetpts=PTS-STARTPTS"] if offset else [])]
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            *[part for source in sources for part in ("-i", str(source))],
            *([] if sound is None else ["-i", str(sound)]),
            "-filter_complex", ";".join([*chains, "[vc]null[v]"]), "-map", "[v]", *heard,
            "-pix_fmt", "gbrp", "-c:v", "libvpx-vp9", "-lossless", "1", "-row-mt", "1",
            "-enc_time_base:v", "1:1000",  # VP9 refuses a time base as fine as MAME's rates
            *([] if sound is None else ["-c:a", "flac", "-shortest"]), str(dest)]


def _balanced(terms: Sequence[str]) -> str:
    """The terms added in a balanced tree: ffmpeg's expression parser gives up on a long chain,
    so a hundred terms nest about seven levels deep instead of a hundred. Every term is a whole
    number of milliseconds, so each frame starts where the plain sum put it."""
    level = list(terms)
    while len(level) > 2:
        pairs = [f"({a}+{b})" for a, b in zip(level[::2], level[1::2], strict=False)]
        if len(level) % 2:
            pairs.append(level[-1])
        level = pairs
    return "+".join(level)


def frames_argv(frames: Sequence[motion.Picture], sound: Path, work: Path, dest: Path,
                ffmpeg: str, offset: float = 0.0) -> list[str]:
    """The ffmpeg call that writes `frames`, each lasting its own milliseconds, with `sound`: the
    picture the loop shows, as VP9 and Opus.

    The frames go to `work` as PPMs beside a concat list; `setpts` starts each where the loop's
    durations put it, and a repeated last frame holds it until the sound ends.
    """
    work.mkdir(parents=True, exist_ok=True)
    for old in work.glob("frame-*.ppm"):
        old.unlink()
    lines, starts, at = [], [], 0
    for n, picture in enumerate(frames):
        work.joinpath(f"frame-{n:05d}.ppm").write_bytes(motion.ppm(picture))
        lines.append(f"file 'frame-{n:05d}.ppm'")
        starts.append(at)
        at += picture.ms
    lines.append(f"file 'frame-{len(frames) - 1:05d}.ppm'")
    starts.append(at)
    listing = work / "frames.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    shift = _balanced([f"gte(N,{n})*{starts[n] - starts[n - 1]}"
                       for n in range(1, len(starts))])
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-r", "1000", "-f", "concat", "-safe", "0", "-i", str(listing),
            "-i", str(sound),
            "-vf", f"settb=tb=1/1000,setpts='{shift}'",
            "-map", "0:v", "-map", "1:a",
            *(["-af", f"atrim=start={offset:.6f},asetpts=PTS-STARTPTS"] if offset else []),
            "-fps_mode", "vfr", "-pix_fmt", "yuv420p",
            "-enc_time_base", "1/1000",
            "-c:v", "libvpx-vp9", "-crf", MOVIE_CRF, "-b:v", "0", "-row-mt", "1",
            "-c:a", "libopus", "-b:a", MOVIE_AUDIO_BITRATE, "-shortest", str(dest)]


def _sound_of(demo: Demo, run: Run) -> Path | None:
    """The WAV the movies carry, named by the sound step's reply or `sound_path`; None if silent."""
    if demo.sound:
        reply = run.replies.get(demo.sound)
        named = reply.get("path") if reply is not None else None
        if not isinstance(named, str) or not Path(named).is_file():
            raise Invalid(f"the step {demo.sound!r} names no sound file, so the movies cannot "
                          "be written")
        return Path(named)
    if demo.sound_path is not None:
        sound = demo.sound_path(run)
        if not sound.is_file():
            raise Invalid(f"`sound_path` names {sound}, which this run did not write, so the "
                          "movies cannot be written")
        return sound
    return None


def _movies_from(demo: Demo, run: Run, folder: Path, shown: Sequence[motion.Cut],
                 built: motion.Built) -> list[tuple[Path, bytes]]:
    """The web movie and the original, from the loop's cuts and its sound; a silent demo has only
    the original. A decorated loop gives its own frames to the web movie."""
    sound = _sound_of(demo, run)
    ffmpeg = motion.programs()["ffmpeg"]
    offset = _sound_offset(demo, run, shown)
    web = run.dir / MOVIE_NAME
    original = run.dir / ORIGINAL_NAME
    argvs = {ORIGINAL_NAME: original_argv(shown, sound, original, ffmpeg, offset)}
    if sound is not None:
        argvs = {MOVIE_NAME: (frames_argv(built.frames, sound, run.dir / "movie", web, ffmpeg,
                                          offset)
                              if demo.decorator is not None and built.frames else
                              movie_argv(shown, sound, built.kept, web, ffmpeg, offset,
                                         built.halved)),
                 **argvs}
    made = []
    for name, argv in argvs.items():
        scratch = run.dir / name
        scratch.unlink(missing_ok=True)
        result = subprocess.run(argv, capture_output=True, text=True)
        if result.returncode != 0 or not scratch.is_file():
            raise Invalid(f"ffmpeg could not write {name}: "
                          f"{result.stderr.strip()[-300:] or 'no file was written'}")
        made.append((folder / name, scratch.read_bytes()))
    return made


def _update(demo: Demo, run: Run, folder: Path, capture: Path, files: Beside,
            shown: Sequence[motion.Cut]) -> None:
    """Write the run's whole transcript, picture, loop and movies into `folder`; the loop and the
    movies are built before any file is written, so a failure leaves all as they were."""
    if not capture.is_file():
        raise Invalid(f"the capture {capture} was not written by this run, so {folder} was left "
                      "as it was")
    built = None
    if shown:
        draw = () if demo.decorator is None else (
            demo.decorator(demo, run, timeline.loads(files.timeline.read_text(encoding="utf-8"))),)
        built = motion.build(shown, run.dir / "loop", *draw,
                             rate=demo.rate or motion.RATE_MAX, canvas=demo.canvas)
    movies = _movies_from(demo, run, folder, shown, built) if built is not None else None
    picture = capture.read_bytes()
    picture = motion.still(picture, built.kept if built is not None else motion.whole(picture))
    folder.joinpath("screen.png").write_bytes(picture)
    shutil.copyfile(files.normalised, folder / FULL_NAME)
    print(f"demo: {folder} {FULL_NAME} and screen.png rewritten")
    if built is not None:
        loop = folder / motion.LOOP_NAME
        fresh.replace(loop, built.data, "the demo's loop")
        print(f"demo: {loop} rewritten: {len(built.data)} bytes, "
              f"{'lossless' if built.lossless else 'lossy'}, "
              f"{sum(built.cut_ms) / 1000:g} s in {prose.counted(len(shown), 'moment')}")
    for dest, data in movies or ():
        fresh.replace(dest, data, f"the demo's {dest.name}")
        print(f"demo: {dest} rewritten: {len(data)} bytes")
