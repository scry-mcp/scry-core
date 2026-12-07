"""The demo runner against a real MCP server of the tests' own (`fixtures/demo/server.py`),
started over stdio by the real `mcp` library: each line of the output contract, its exit codes,
the files an update commits and the normalisation."""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import shutil
import subprocess
import sys
import types
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client

from scry_core import demo as d
from scry_core import motion, png, timeline, verdict
from scry_core.verdict import EXIT_INVALID

SERVER = Path(__file__).resolve().parent / "fixtures" / "demo" / "server.py"
FIXTURE_AVI = SERVER.with_name("screen.avi")
#: What the fixture's recording holds: 120 frames at 60 a second.
FIXTURE_FRAMES, FIXTURE_MS = 120, 2000
needs_loop_programs = pytest.mark.skipif(
    any(shutil.which(name) is None for name in motion.PROGRAMS),
    reason="a loop is made by ffmpeg and img2webp on PATH")


def _said(field: str) -> Any:
    return lambda reply, run: f"{field} {reply[field]}"


def _shot(tmp_path: Path) -> Path:
    return tmp_path / "out" / "shot.png"


def _demo(tmp_path: Path, steps: list[d.Step] | None = None, **kw: Any) -> d.Demo:
    folder = tmp_path / "demos" / "x"
    folder.mkdir(parents=True, exist_ok=True)
    default = [
        d.Step("boot", "start", {"value": 7}, _said("value"), options=True),
        d.Step("look", "read", {}, _said("value")),
        d.Step("shot", "picture", lambda run: {"dest": run.dir / "shot.png"},
               lambda reply, run: "a picture"),
        d.Step("end", "close", {}, lambda reply, run: "closed"),
    ]
    fields: dict[str, Any] = {
        "name": "x", "root": tmp_path, "server": [sys.executable, str(SERVER)],
        "folder": folder, "steps": default if steps is None else steps,
        "capture": lambda run: run.dir / "shot.png"}
    fields.update(kw)
    return d.Demo(**fields)


def _folder(demo: d.Demo) -> Path:
    """The folder an update writes into, which every demo of these cases has."""
    assert demo.folder is not None
    return demo.folder


def _run(demo: d.Demo, tmp_path: Path, *argv: str) -> int:
    return d.main(demo, ["--transcript", str(tmp_path / "out" / "transcript.md"), *argv])


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _norm(tmp_path: Path) -> str:
    return (tmp_path / "out" / "transcript-normalised.md").read_text()


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "calls.log"
    monkeypatch.setenv("DEMO_LOG", str(path))
    return path


def test_every_step_ok_prints_one_line_each_and_the_tally(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(_demo(tmp_path), tmp_path) == verdict.EXIT_PASS
    lines = capsys.readouterr().out.splitlines()
    assert lines[:5] == ["OK boot: value 7", "OK look: value 7", "OK shot: a picture",
                         "OK end: closed", "DEMO x: 4 steps, 4 OK"]
    assert lines[5] == f"transcript: {(tmp_path / 'out' / 'transcript.md').resolve()}"
    assert lines[6].startswith("normalised: ") and len(lines) == 7
    whole = (tmp_path / "out" / "transcript.md").read_text()
    assert "Also attached: image/png." in whole and '"pid": ' in whole
    assert [c["summary"] for c in _calls(log)] == ["started", "read", "picture", "closed"], \
        "a run that ended with close was closed again"


def test_a_run_that_does_not_end_with_close_is_closed(tmp_path: Path, log: Path) -> None:
    steps = [d.Step("boot", "start", {}, _said("value"))]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_PASS
    assert [c["summary"] for c in _calls(log)] == ["started", "closed"]


def test_a_failed_step_is_rc_1_stops_the_run_and_still_cleans_up(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def wrong(reply: d.Reply, run: d.Run) -> str:
        raise d.StepFailed("the value was not 8")

    steps = [d.Step("boot", "start", {}, wrong), d.Step("look", "read", {}, _said("value"))]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == ["FAIL boot: the value was not 8", "DEMO x: 2 steps, 0 OK"]
    assert [c["summary"] for c in _calls(log)] == ["started", "closed"], "read ran, or no close"
    assert "Cleanup `close`:" in (tmp_path / "out" / "transcript.md").read_text()


@pytest.mark.parametrize(("tool", "args", "line", "reason"), [
    ("refuse", {}, "FAIL s: refuse answered 'INVALID': ", "refused on purpose"),
    ("boom", {}, "FAIL s: boom answered 'error': ", "Error executing tool boom"),
    ("start", {"value": "x"}, "FAIL s: start answered 'error': ", "value"),
])
def test_a_reply_that_is_not_ok_fails_with_its_reason(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str], tool: str,
        args: dict[str, Any], line: str, reason: str) -> None:
    steps = [d.Step("s", tool, args, lambda reply, run: "never asked")]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith(line) and reason in first[len(line):], first


def _raises_bare_assertion(reply: d.Reply, run: d.Run) -> str:
    raise AssertionError


@pytest.mark.parametrize(("check", "line"), [
    (lambda reply, run: reply["value"] == 7, "FAIL s: the check returned True, not a summary"),
    (lambda reply, run: reply["nothing"], "FAIL s: KeyError: 'nothing'"),
    (_raises_bare_assertion, "FAIL s: AssertionError"),
    (lambda reply, run: "two\nlines", "OK s: two lines"),
])
def test_a_check_gives_one_line_with_a_reason(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str], check: Any,
        line: str) -> None:
    _run(_demo(tmp_path, [d.Step("s", "start", {}, check)]), tmp_path)
    assert capsys.readouterr().out.splitlines()[0] == line


def test_zero_steps_is_invalid_and_starts_nothing(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(_demo(tmp_path, []), tmp_path) == verdict.EXIT_INVALID
    assert capsys.readouterr().out.startswith("INVALID: the demo x declares zero steps")
    assert _calls(log) == []


def test_a_precheck_that_names_a_reason_is_invalid(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, precheck=lambda run: "no ROM: get it from https://example.org/x.zip")
    assert _run(demo, tmp_path) == verdict.EXIT_INVALID
    assert capsys.readouterr().out == "INVALID: no ROM: get it from https://example.org/x.zip\n"
    assert _calls(log) == []


def test_an_error_before_the_verdict_is_invalid_not_a_traceback(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, precheck=lambda run: run.replies["nothing"])
    assert _run(demo, tmp_path) == verdict.EXIT_INVALID
    assert capsys.readouterr().out == "INVALID: KeyError: 'nothing'\n"


@pytest.mark.parametrize("server", [["no-such-server"],
                                    [sys.executable, "-c", "import sys; sys.exit(3)"]])
def test_a_server_that_does_not_start_is_invalid_and_says_why(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], server: list[str]) -> None:
    demo = _demo(tmp_path, server=[s if s != "no-such-server" else str(tmp_path / s)
                                   for s in server])
    assert _run(demo, tmp_path) == verdict.EXIT_INVALID
    line = capsys.readouterr().out.splitlines()[0]
    assert line.startswith("INVALID: the server did not start (") and "TaskGroup" not in line, line


def test_a_server_that_dies_mid_run_fails_the_step(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    steps = [d.Step("boot", "start", {}, _said("value")),
             d.Step("die", "die", {}, lambda reply, run: "never")]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    assert "OK boot: value 7\nFAIL die: " in capsys.readouterr().out
    assert "Cleanup `close` failed: " in (tmp_path / "out" / "transcript.md").read_text()


def test_a_call_that_never_answers_fails_at_the_bound(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(d, "CALL_TIMEOUT_S", 1)
    steps = [d.Step("nap", "sleep", {"seconds": 5}, lambda reply, run: "never")]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    assert capsys.readouterr().out.startswith("FAIL nap: ")


def test_a_session_that_ends_in_an_error_after_its_steps_fails(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    real_exit = Client.__aexit__

    async def broken_exit(self: Any, *exc: Any) -> None:
        await real_exit(self, *exc)
        raise RuntimeError("the transport closed badly")

    monkeypatch.setattr(Client, "__aexit__", broken_exit)
    steps = [d.Step("boot", "start", {}, _said("value"))]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    stderr = (tmp_path / "out" / "server.stderr").resolve()
    assert capsys.readouterr().out.splitlines()[:3] == [
        "OK boot: value 7", "FAIL x: the session with the server ended in an error "
        f"(RuntimeError: the transport closed badly); its stderr is in {stderr}",
        "DEMO x: 1 step, 1 OK"]


@pytest.mark.parametrize("argv", [["--bogus"], ["--upd"], ["--update-readme"],
                                  ["--rompath", "/x"], ["--shared"], ["--cwd", "/x"]])
def test_an_unknown_or_abbreviated_option_exits_2(tmp_path: Path, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        d.main(_demo(tmp_path), argv)
    assert exc.value.code == 2


def test_offered_options_reach_the_options_step_only_when_given(
        tmp_path: Path, log: Path) -> None:
    demo = _demo(tmp_path, offers=frozenset({"cwd", "rompath", "shared"}), steps=[
        d.Step("boot", "start", {"binary": "default"}, _said("binary"), options=True),
        d.Step("again", "start", {"binary": "default"}, _said("binary"))])
    assert _run(demo, tmp_path) == verdict.EXIT_PASS
    assert _run(demo, tmp_path, "--binary", "/b") == verdict.EXIT_PASS
    assert [c["binary"] for c in _calls(log) if c["summary"] == "started"] == [
        "default", "default", "/b", "default"]
    normalised = _norm(tmp_path)
    assert '"binary": "/b"' in normalised and '"rompath"' not in normalised
    assert _run(demo, tmp_path, "--rompath", "/r", "--shared") == verdict.EXIT_PASS
    assert '"rompath": "/r",\n  "shared": true' in _norm(tmp_path)
    assert _run(demo, tmp_path, "--cwd", "/c") == verdict.EXIT_PASS
    assert '"cwd": "/c"' in _norm(tmp_path)


def test_the_display_the_run_opens_on_reaches_the_options_step(tmp_path: Path,
                                                               log: Path) -> None:
    demo = _demo(tmp_path, offers=frozenset({"shared", "display"}),
                 steps=[d.Step("boot", "start", {}, _said("value"), options=True)])
    assert _run(demo, tmp_path, "--shared", "--display", "1") == verdict.EXIT_PASS
    (call,) = [c for c in _calls(log) if c["summary"] == "started"]
    assert (call["shared"], call["display"]) == (True, 1), call
    assert _run(demo, tmp_path) == verdict.EXIT_PASS
    call = [c for c in _calls(log) if c["summary"] == "started"][-1]
    assert "display" not in call, "an option left out is absent"


def test_the_window_a_demo_asks_for_is_watched_behind_and_on_its_display(tmp_path: Path) -> None:
    assert d.window_args(d.Run(dir=tmp_path)) == {"shared": True, "background": True, "display": 0}
    named = d.Run(dir=tmp_path, options={"display": 1})
    assert d.window_args(named)["display"] == 1
    watched = d.Run(dir=tmp_path, watch=True)
    assert d.window_args(watched)["background"] is False, "a watched window must be activatable"
    assert d.window_args(watched)["shared"] is True


def test_a_watched_run_brings_the_window_forward_once_the_machine_is_up(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, steps=[d.Step("boot", "start", {}, _said("value"), options=True),
                                  d.Step("end", "close", {}, lambda reply, run: "closed")])
    assert _run(demo, tmp_path) == verdict.EXIT_PASS
    assert [c["summary"] for c in _calls(log)] == ["started", "closed"], "behind: no window call"
    assert _run(demo, tmp_path, "--watch") == verdict.EXIT_PASS
    calls = _calls(log)[2:]
    assert [c["summary"] for c in calls] == ["started", "the window on display 0, in front",
                                             "closed"], calls
    assert "OK window: the window on display 0, in front" in capsys.readouterr().out


def test_a_window_the_server_refuses_to_bring_forward_fails_the_watched_run(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(d, "WINDOW_TOOL", "refuse")
    demo = _demo(tmp_path, steps=[d.Step("boot", "start", {}, _said("value"), options=True)])
    assert _run(demo, tmp_path, "--watch") == verdict.EXIT_FAIL
    assert "FAIL refuse: " in capsys.readouterr().out


def test_a_window_call_that_raises_fails_the_watched_run(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    real = d._reply

    def reply(result: Any) -> d.Reply:
        if "the window" in str((result.structured_content or {}).get("summary", "")):
            raise RuntimeError("no window")
        return real(result)

    monkeypatch.setattr(d, "_reply", reply)
    demo = _demo(tmp_path, steps=[d.Step("boot", "start", {}, _said("value"), options=True)])
    assert _run(demo, tmp_path, "--watch") == verdict.EXIT_FAIL
    assert ("FAIL window: the window could not be brought forward (RuntimeError: no window)"
            in capsys.readouterr().out)


def test_a_step_takes_only_the_options_it_names(tmp_path: Path, log: Path) -> None:
    demo = _demo(tmp_path, offers=frozenset({"shared"}), reads=frozenset({"shared"}), steps=[
        d.Step("boot", "start", lambda run: {"value": 9 if run.options.get("shared") else 7},
               _said("value"), options=frozenset({"binary"}))])
    assert _run(demo, tmp_path, "--binary", "/b", "--shared") == verdict.EXIT_PASS
    (call,) = [c for c in _calls(log) if c["summary"] == "started"]
    assert (call["binary"], call["value"]) == ("/b", 9), call
    assert '"shared"' not in _norm(tmp_path).split("```json")[1], "an option it does not take"


def test_an_option_given_that_nothing_takes_is_invalid(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, offers=frozenset({"shared"}), steps=[
        d.Step("boot", "start", {}, _said("value"), options=frozenset({"binary"}))])
    assert _run(demo, tmp_path, "--shared") == verdict.EXIT_INVALID
    assert capsys.readouterr().out.startswith("INVALID: options ['shared'] were given")
    assert _calls(log) == []


@pytest.mark.parametrize(("options", "reads"), [
    (frozenset({"binay"}), frozenset()), ("binary", frozenset()), (True, frozenset({"rompth"}))])
def test_a_demo_naming_an_option_the_runner_does_not_know_is_refused(
        tmp_path: Path, options: Any, reads: frozenset[str]) -> None:
    demo = _demo(tmp_path, reads=reads, steps=[d.Step("boot", "start", {}, _said("value"),
                                                      options=options)])
    with pytest.raises(ValueError):
        d.main(demo, [])


def test_options_given_with_no_step_to_take_them_are_invalid(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, steps=[d.Step("boot", "start", {}, _said("value"))])
    assert _run(demo, tmp_path, "--binary", "/b") == verdict.EXIT_INVALID
    assert capsys.readouterr().out.startswith("INVALID: options ['binary'] were given")
    assert _calls(log) == []


def test_a_demo_cannot_offer_an_option_the_runner_does_not_know(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="rompth"):
        d.main(_demo(tmp_path, offers=frozenset({"rompth"})), [])


def _pointed(args: Mapping[str, Any], reply: d.Reply) -> list[timeline.Event]:
    return [timeline.pointer(reply["pointer"]["x"], reply["pointer"]["y"])]


def test_a_run_writes_its_timeline_beside_the_transcript_with_the_frames_each_call_spanned(
        tmp_path: Path, log: Path) -> None:
    """The arguments are as the demo gave them: `Fire 1` is the name the agent wrote, and the
    run's own directory is spelled as the transcript spells it."""
    steps = [
        d.Step("boot", "start", {"value": 7}, _said("value")),
        d.Step("fire", "press", {"key": "Fire 1", "frames": 4}, _said("summary")),
        d.Step("aim", "point", {"x": 12, "y": 34}, _said("summary"), events=_pointed),
        d.Step("shot", "picture", lambda run: {"dest": run.dir / "shot.png"},
               lambda reply, run: "a picture"),
        d.Step("look", "read", {}, _said("value")),
        d.Step("end", "close", {}, lambda reply, run: "closed"),
    ]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_PASS
    written = timeline.loads((tmp_path / "out" / "transcript-timeline.json").read_text())
    calls = written["calls"]
    assert [(c["tool"], c["before"], c["after"]) for c in calls] == [
        ("start", None, None), ("press", 0, 5), ("point", 5, 8), ("picture", 8, 8),
        ("read", 8, 8), ("close", 8, 8)]
    assert calls[1]["args"] == {"key": "Fire 1", "frames": 4}
    assert calls[2]["events"] == [{"kind": "pointer", "x": 12, "y": 34, "frame": 8}], \
        "a reply that counts no `frame_after` ends at the frame it stopped at"
    assert str(tmp_path) not in json.dumps(calls[3]["args"]), "a path is spelled as the transcript"


def test_a_wrapper_s_rows_are_read_from_where_its_reply_names_them() -> None:
    """A wrapper is shown as the calls it ran: `perform` and a `start` plan name them under
    `ran`, `drive` under `act`."""
    row = {"op": "send_keys", "frame_before": 1, "frame_after": 2, "reply": {"status": "ok"}}
    assert d.ran(d.Reply({"ran": [row]})) == [row]
    assert d.ran(d.Reply({"act": {"ran": [row]}, "verify": {"verdict": "TARGET"}})) == [row]
    assert d.ran(d.Reply({"status": "ok", "act": [{"op": "send_keys"}]})) == [], \
        "an argument is no row"
    assert d.ran(None) == []


def test_a_failed_step_is_in_the_timeline_with_its_status_and_no_events(
        tmp_path: Path, log: Path) -> None:
    def refused(reply: d.Reply, run: d.Run) -> str:
        raise d.StepFailed("the check says no")

    steps = [d.Step("boot", "start", {}, _said("value")),
             d.Step("fire", "press", {"key": "A"}, refused)]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    calls = timeline.loads((tmp_path / "out" / "transcript-timeline.json").read_text())["calls"]
    assert [(c["step"], c["status"], c["events"]) for c in calls] == [
        ("boot", "ok", []), ("fire", "ok", [])], "the failed step fired input the run never saw"


def test_a_pointer_in_the_first_call_that_counts_a_frame_does_not_end_the_run_invalid(
        tmp_path: Path, log: Path) -> None:
    steps = [d.Step("boot", "start", {}, _said("value")),
             d.Step("aim", "point", {"x": 1, "y": 2}, _said("summary"), events=_pointed)]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_PASS
    calls = timeline.loads((tmp_path / "out" / "transcript-timeline.json").read_text())["calls"]
    assert (calls[1]["before"], calls[1]["after"]) == (None, 3)
    assert calls[1]["events"] == [{"kind": "pointer", "x": 1, "y": 2, "frame": 3}]


def test_an_event_outside_the_frames_of_its_call_makes_the_run_invalid(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def early(args: Mapping[str, Any], reply: d.Reply) -> list[timeline.Event]:
        return [timeline.pointer(1, 1, reply["frame_after"] + 1)]

    steps = [d.Step("boot", "start", {}, _said("value")),
             d.Step("fire", "press", {"key": "A"}, _said("summary"), events=early)]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_INVALID
    assert "outside the call's 0 to 5" in capsys.readouterr().out


def test_a_run_replaces_the_timeline_an_earlier_one_left_and_a_run_that_never_started_leaves_none(
        tmp_path: Path, log: Path) -> None:
    left = tmp_path / "out" / "transcript-timeline.json"
    left.parent.mkdir(parents=True)
    left.write_text("old")
    assert _run(_demo(tmp_path, [d.Step("boot", "start", {}, _said("value"))]), tmp_path) == 0
    assert timeline.loads(left.read_text())["calls"][0]["tool"] == "start"
    broken = _demo(tmp_path, server=[sys.executable, "-c", "raise SystemExit(1)"])
    assert _run(broken, tmp_path) == verdict.EXIT_INVALID
    assert not left.exists(), "a timeline from an earlier run would read as this run's"


def _film(name: str = "film") -> d.Step:
    return d.recording(name, FIXTURE_FRAMES)


def _moment_demo(tmp_path: Path, **kw: Any) -> d.Demo:
    """The default demo with a recording after its picture, shown as its one moment."""
    steps = [
        d.Step("boot", "start", {"value": 7}, _said("value"), options=True),
        d.Step("shot", "picture", lambda run: {"dest": run.dir / "shot.png"},
               lambda reply, run: "a picture"),
        _film(),
        d.Step("end", "close", {}, lambda reply, run: "closed"),
    ]
    fields: dict[str, Any] = {"moments": (d.Moment("shot", "film"),)}
    fields.update(kw)
    return _demo(tmp_path, steps, **fields)


def test_a_recording_a_moment_shows_is_a_call_of_the_demo_s_own(
        tmp_path: Path, log: Path) -> None:
    assert _run(_moment_demo(tmp_path), tmp_path) == verdict.EXIT_PASS
    assert [c["summary"] for c in _calls(log)][-3:] == [
        "picture", f"record: {FIXTURE_FRAMES} frames", "closed"]
    assert (tmp_path / "out" / "film.avi").is_file(), "the run wrote no recording"
    normalised = _norm(tmp_path)
    assert "**3. `record`**" in normalised and "**4. `close`**" in normalised, normalised
    assert "./out/film.avi" in normalised, "the recording's path was not the run's"
    assert '"frame_before": "<volatile>"' in normalised, \
        "where the recording began is the host's and must not be compared"
    assert f'"frames": {FIXTURE_FRAMES}' in normalised, "the frames asked are the demo's own"


def test_a_recording_a_bound_or_a_stop_cut_is_a_failed_step(tmp_path: Path) -> None:
    check = d.recorded(FIXTURE_FRAMES)
    film = tmp_path / "film.avi"
    film.write_bytes(b"the recording")
    for ended in ("TIMEOUT", "OTHER_STOP"):
        reply = d.Reply({"status": "ok", "verdict": ended, "path": str(film),
                         "avi_frames": 1, "began": True, "ended": True})
        with pytest.raises(d.StepFailed, match=f"ended '{ended}'"):
            check(reply, d.Run(dir=tmp_path))


def test_a_recording_s_check_judges_the_reply_and_not_only_a_file_that_happens_to_be_there(
        tmp_path: Path) -> None:
    check = d.recorded(FIXTURE_FRAMES, lambda reply, run: "the game plays on")
    run = d.Run(dir=tmp_path)
    stale = tmp_path / "film.avi"
    stale.write_bytes(b"an earlier run's recording")
    with pytest.raises(d.StepFailed, match="names no `path`"):
        check(d.Reply({"status": "ok"}), run)
    with pytest.raises(d.StepFailed, match="did not both begin and end"):
        check(d.Reply({"status": "ok", "began": False, "ended": False, "path": str(stale)}), run)
    ended = {"status": "ok", "began": True, "ended": True, "verdict": "ELAPSED",
             "path": str(stale)}
    with pytest.raises(d.StepFailed, match="names no `avi_frames`"):
        check(d.Reply(ended), run)
    assert check(d.Reply({**ended, "avi_frames": 240}), run) == "the game plays on"
    stale.unlink()
    with pytest.raises(d.StepFailed, match="was not written by this call"):
        check(d.Reply({**ended, "avi_frames": 240}), run)


def test_an_earlier_run_s_recording_is_not_left_for_this_run(tmp_path: Path, log: Path) -> None:
    """`record` writes only a file that is not there yet, so the step clears its own."""
    stale = tmp_path / "out" / "film.avi"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run's recording")
    assert _run(_moment_demo(tmp_path), tmp_path) == verdict.EXIT_PASS
    assert stale.read_bytes() == FIXTURE_AVI.read_bytes(), "an earlier run's recording was kept"


@needs_loop_programs
def test_update_makes_the_loop_beside_the_capture(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _moment_demo(tmp_path)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    loop = _folder(demo) / motion.LOOP_NAME
    data = loop.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP" and b"ANIM" in data[:64], data[:64]
    assert 0 < len(data) <= motion.BUDGET_BYTES, len(data)
    assert f"{loop} rewritten: {len(data)} bytes, lossless, 2 s in 1 moment" \
        in capsys.readouterr().out


def _spied_build(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """`motion.build` as it is, noting the extra arguments each call was given."""
    seen: list[tuple[Any, ...]] = []
    real = motion.build

    def spy(cuts: Any, work: Path, *rest: Any, **named: Any) -> motion.Built:
        seen.append(rest)
        return real(cuts, work, *rest, **named)

    monkeypatch.setattr(motion, "build", spy)
    return seen


def _without_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pillow cannot be imported, and `scry_core.decorate` is imported afresh."""
    monkeypatch.delitem(sys.modules, "scry_core.decorate", raising=False)
    monkeypatch.setitem(sys.modules, "PIL", None)


def _same_pictures(n: int, numbers: Sequence[int], pictures: Sequence[motion.Picture],
                   rate: Fraction, box: motion.Box) -> list[motion.Picture]:
    return list(pictures)


@needs_loop_programs
def test_a_demo_s_decorator_is_given_the_demo_the_run_and_its_timeline_and_draws_its_loop(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _spied_build(monkeypatch)
    monkeypatch.setitem(sys.modules, "scry_core.decorate", types.ModuleType("scry_core.decorate"))
    given: list[tuple[d.Demo, d.Run, dict[str, Any]]] = []

    def decorator(demo: d.Demo, run: d.Run, document: Mapping[str, Any]) -> motion.Decorator:
        given.append((demo, run, dict(document)))
        return _same_pictures

    demo = _moment_demo(tmp_path, decorator=decorator)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    assert seen == [(_same_pictures,)], "the loop was not built with the demo's decorator"
    (there, run, document), = given
    assert there is demo and run.dir.is_dir()
    assert document["demo"] == "x"
    assert [call["step"] for call in document["calls"]] == ["boot", "shot", "film", "end"]


@needs_loop_programs
def test_a_demo_with_no_decorator_builds_its_loop_with_nothing_to_draw(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _spied_build(monkeypatch)
    _without_the_extra(monkeypatch)
    assert _run(_moment_demo(tmp_path), tmp_path, "--update") == verdict.EXIT_PASS
    assert seen == [()]


def test_a_decorate_module_that_fails_for_another_reason_is_not_blamed_on_the_extra(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    def broken(name: str) -> types.ModuleType:
        raise ModuleNotFoundError("No module named 'scry_core.gone'", name="scry_core.gone")

    monkeypatch.setattr(importlib, "import_module", broken)
    monkeypatch.setattr(motion, "programs", lambda: {"ffmpeg": "ffmpeg", "img2webp": "img2webp"})
    demo = _moment_demo(tmp_path, decorator=lambda demo, run, document: _same_pictures)
    assert _run(demo, tmp_path, "--update") == EXIT_INVALID
    said = capsys.readouterr().out
    assert "scry_core.gone" in said and "`decorate` extra" not in said, said


def test_a_decorated_demo_without_the_extra_is_invalid_before_the_emulator_runs(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    _without_the_extra(monkeypatch)
    monkeypatch.setattr(motion, "programs", lambda: {"ffmpeg": "ffmpeg", "img2webp": "img2webp"})
    demo = _moment_demo(tmp_path, decorator=lambda demo, run, document: _same_pictures)
    assert _run(demo, tmp_path, "--update") == EXIT_INVALID
    assert "`decorate` extra" in capsys.readouterr().out
    assert _calls(log) == [], "the emulator ran for a loop that could not be drawn"


@needs_loop_programs
def test_a_loop_past_its_budget_is_invalid_naming_its_bytes(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    demo = _moment_demo(tmp_path)
    committed = _folder(demo) / motion.LOOP_NAME
    committed.write_bytes(b"the loop in the repository")
    monkeypatch.setattr(motion, "BUDGET_BYTES", 10)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_INVALID
    said = capsys.readouterr().out
    assert "INVALID: the loop is " in said and "bytes lossless and " in said \
        and "bytes lossy, past the 10-byte budget" in said, said
    assert not (_folder(demo) / "screen.png").exists(), \
        "the picture was written over a refused loop"
    assert committed.read_bytes() == b"the loop in the repository", \
        "a refused loop replaced the committed one"


def test_a_loop_with_a_program_missing_is_invalid_by_name_and_runs_nothing(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/ffmpeg" if name == "ffmpeg" else None)
    assert _run(_moment_demo(tmp_path), tmp_path, "--update") == verdict.EXIT_INVALID
    assert "INVALID: img2webp is not on PATH, and a demo's loop.webp is made with ffmpeg and " \
        "img2webp" in capsys.readouterr().out
    assert _calls(log) == [], "the server ran for a loop that could not be made"
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(verdict.Invalid, match="ffmpeg and img2webp are not on PATH"):
        motion.programs()


@needs_loop_programs
def test_a_still_that_cannot_be_cut_as_its_loop_leaves_every_file_as_it_was(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = png.encode(png.Raster(4, 2, bytes(range(24))))

    def drawn(run: d.Run) -> dict[str, Any]:
        (run.dir / "big.png").write_bytes(big)
        return {}

    demo = _moment_demo(tmp_path, capture=lambda run: run.dir / "big.png")
    demo = d.Demo(**{**demo.__dict__, "steps": [
        *demo.steps[:-1], d.Step("end", "close", drawn, lambda reply, run: "closed")]})
    built = motion.build
    monkeypatch.setattr(motion, "build", lambda cuts, work, **_: dataclasses.replace(
        built(cuts, work), kept=motion.Box(0, 0, 2, 1, (3, 1))))
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_INVALID
    assert not (_folder(demo) / "screen.png").exists()
    assert not (_folder(demo) / d.FULL_NAME).exists()
    assert not (_folder(demo) / motion.LOOP_NAME).exists()


@pytest.mark.parametrize(("moments", "kw", "why"), [
    ((d.Moment("shot", "nope"),), {}, r"names \['nope'\], which is no step"),
    ((d.Moment("boot", "film"),), {}, "is a recording, so it shows what followed"),
    ((d.Moment("boot", "shot"),), {}, "and the demo's `video`"),
    ((d.Moment("shot", "boot"),), {"video": lambda run: run.dir},
     "needs 'boot' after 'shot'"),
    ((d.Moment("shot", "film", skip=-1),), {}, "neither is negative"),
    ((d.Moment("shot", "film"),) * 6, {}, "a loop shows at most 5"),
])
def test_a_moment_the_demo_s_steps_cannot_give_is_refused_before_a_call(
        tmp_path: Path, log: Path, moments: tuple[d.Moment, ...], kw: dict[str, Any],
        why: str) -> None:
    with pytest.raises(ValueError, match=why):
        d.main(_moment_demo(tmp_path, moments=moments, **kw),
               ["--transcript", str(tmp_path / "t.md")])
    assert _calls(log) == []


def test_two_steps_of_one_name_are_refused_before_a_call(tmp_path: Path, log: Path) -> None:
    steps = [d.Step("look", "read", {}, _said("value")), d.Step("look", "read", {}, _said("value"))]
    with pytest.raises(ValueError, match=r"names \['look'\] more than once"):
        d.main(_demo(tmp_path, steps), ["--transcript", str(tmp_path / "t.md")])
    assert _calls(log) == []
    d.declared(_demo(tmp_path))


def _replies(**frames: Any) -> dict[str, d.Reply]:
    return {name: d.Reply({"status": "ok", **body}) for name, body in frames.items()}


def _session_video(tmp_path: Path) -> Path:
    """A session's own video in two files, as a change of video mode leaves it."""
    folder = tmp_path / "capture"
    folder.mkdir()
    for name in ("x_000.avi", "x_001.avi"):
        (folder / name).write_bytes(FIXTURE_AVI.read_bytes())
    return folder


def test_a_moment_between_two_steps_is_cut_from_the_session_s_video_by_the_replies_frames(
        tmp_path: Path) -> None:
    """The video's last frame is the last one a reply counted: 240 frames ending at frame 240,
    so the stretch after frame 190 begins at the video's frame 190, the second file's 70."""
    folder = _session_video(tmp_path)
    demo = _moment_demo(tmp_path, video=lambda run: folder, moments=(
        d.Moment("boot", "shot"),
        d.Moment("boot", "shot", skip=6, frames=20)))
    run = d.Run(dir=tmp_path, replies=_replies(
        boot={"frame": 190}, shot={"ran": [{"reply": {"frame": 200}}, {"reply": {"frame": 220}}]},
        film={"note": "counts none"}, end={"frame": 240}))
    assert d.cuts(demo, run) == [motion.Cut(folder / "x_001.avi", 70, 30),
                                 motion.Cut(folder / "x_001.avi", 76, 20)]
    still = d.Demo(**{**demo.__dict__, "moments": (d.Moment("shot", "end"),)})
    assert d.cuts(still, d.Run(dir=tmp_path, replies=_replies(
        boot={"frame": 190}, shot={"read": "a step that moved nothing"}, film={"frame": 240},
        end={"note": "nor this one"}))) == [motion.Cut(folder / "x_001.avi", 70, 50)], \
        "a step that counts no frame stands at the last one counted before it"


def test_a_reply_that_names_the_frame_it_ended_at_places_a_moment_as_one_that_counts_frame(
        tmp_path: Path) -> None:
    folder = _session_video(tmp_path)
    demo = _moment_demo(tmp_path, video=lambda run: folder,
                        moments=(d.Moment("boot", "shot"),))
    run = d.Run(dir=tmp_path, replies=_replies(
        boot={"frame_before": 180, "frame_after": 190}, shot={"frame_before": 190,
                                                              "frame_after": 220},
        film={"note": "counts none"}, end={"frame_before": 230, "frame_after": 240}))
    assert d.cuts(demo, run) == [motion.Cut(folder / "x_001.avi", 70, 30)]


@pytest.mark.parametrize(("frames", "why"), [
    ({"boot": {"frame": 100}, "shot": {"frame": 240}, "end": {"frame": 240}},
     "which no one file of"),
    ({"boot": {}, "shot": {"frame": 100}, "end": {"frame": 150}},
     "no reply up to step 'boot' counts a `frame`"),
    ({"boot": {"frame": 190}, "shot": {"frame": 220}, "end": {"note": "moved, uncounted"}},
     "the session's video holds 240 frames and the last reply to count one counts frame 220"),
    ({"boot": {"frame": True}, "shot": {"frame": 100}}, "no reply up to step 'boot' counts a"),
])
def test_a_moment_the_session_s_video_does_not_hold_is_invalid(
        tmp_path: Path, frames: dict[str, Any], why: str) -> None:
    folder = _session_video(tmp_path)
    demo = _moment_demo(tmp_path, video=lambda run: folder,
                        moments=(d.Moment("boot", "shot"),))
    with pytest.raises(verdict.Invalid, match=why):
        d.cuts(demo, d.Run(dir=tmp_path, replies=_replies(**frames)))
    empty = tmp_path / "none"
    empty.mkdir()
    with pytest.raises(verdict.Invalid, match="the session wrote no video"):
        d.cuts(d.Demo(**{**demo.__dict__, "video": lambda run: empty}),
               d.Run(dir=tmp_path, replies=_replies(**frames)))


def test_a_moment_between_two_steps_of_a_demo_with_no_video_is_invalid(tmp_path: Path) -> None:
    demo = _moment_demo(tmp_path, moments=(d.Moment("boot", "shot"),))
    with pytest.raises(verdict.Invalid, match="the demo x names no `video` for its moments"):
        d.cuts(demo, d.Run(dir=tmp_path, replies=_replies(boot={"frame": 1}, shot={"frame": 2})))


def test_a_moment_longer_than_its_stretch_is_invalid_and_one_with_a_skip_ends_with_it(
        tmp_path: Path) -> None:
    folder = _session_video(tmp_path)
    replies = _replies(boot={"frame": 190}, shot={"frame": 220}, end={"frame": 240})
    long = _moment_demo(tmp_path, video=lambda run: folder,
                        moments=(d.Moment("boot", "shot", skip=6, frames=40),))
    with pytest.raises(verdict.Invalid, match="shows frames 6 to 45 of a stretch of 30"):
        d.cuts(long, d.Run(dir=tmp_path, replies=replies))
    whole = d.Demo(**{**long.__dict__, "moments": (d.Moment("boot", "shot", skip=6),)})
    assert d.cuts(whole, d.Run(dir=tmp_path, replies=replies)) == [
        motion.Cut(folder / "x_001.avi", 76, 24)]
    film = {"film": {"path": str(FIXTURE_AVI), "avi_frames": FIXTURE_FRAMES}}
    skipped = _moment_demo(tmp_path, moments=(d.Moment("shot", "film", skip=10),))
    assert d.cuts(skipped, d.Run(dir=tmp_path, replies=_replies(**film))) == [
        motion.Cut(FIXTURE_AVI, 10, FIXTURE_FRAMES - 10)]
    past = _moment_demo(tmp_path, moments=(d.Moment("shot", "film", skip=10,
                                                    frames=FIXTURE_FRAMES),))
    with pytest.raises(verdict.Invalid, match="shows frames 10 to 129 of a stretch of 120"):
        d.cuts(past, d.Run(dir=tmp_path, replies=_replies(**film)))


def test_a_recording_is_given_the_seconds_a_slow_host_needs() -> None:
    args = _film().args
    assert callable(args)
    assert args(d.Run(dir=Path("out")))["seconds"] == d.RECORD_SECONDS == 300


def test_a_moment_that_skips_its_whole_stretch_is_invalid(tmp_path: Path) -> None:
    demo = _moment_demo(tmp_path, moments=(d.Moment("shot", "film",
                                                    skip=FIXTURE_FRAMES),))
    run = d.Run(dir=tmp_path, replies=_replies(film={"path": str(FIXTURE_AVI),
                                                     "avi_frames": FIXTURE_FRAMES}))
    with pytest.raises(verdict.Invalid, match="skips 120 frames of a stretch of 120"):
        d.cuts(demo, run)


def test_a_failed_run_commits_nothing(tmp_path: Path, log: Path) -> None:
    demo = _demo(tmp_path, [*_demo(tmp_path).steps[:2],
                            d.Step("no", "refuse", {}, lambda reply, run: "")])
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_FAIL
    assert not (_folder(demo) / d.FULL_NAME).exists()


def test_a_capture_this_run_did_not_write_commits_nothing(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A picture an earlier run left at the capture's path is not this run's picture."""
    _shot(tmp_path).parent.mkdir(parents=True)
    _shot(tmp_path).write_bytes(b"an old picture")
    demo = _demo(tmp_path, [*_demo(tmp_path).steps[:2]])
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_INVALID
    assert not (_folder(demo) / "screen.png").exists()
    assert "INVALID: the capture" in capsys.readouterr().out


def test_a_volatile_key_is_hidden_and_a_shown_value_is_not(tmp_path: Path, log: Path) -> None:
    assert _run(_demo(tmp_path), tmp_path) == verdict.EXIT_PASS
    whole = (tmp_path / "out" / "transcript.md").read_text()
    norm = _norm(tmp_path)
    assert '"pid": "<volatile>"' in norm and '"pid": "<volatile>"' not in whole
    assert norm.count('"value": 7') == 3, "a shown value was normalised away (one argument, " \
        "two replies)"
    assert '"where": "."' in norm and str(tmp_path) not in norm
    dest = json.dumps("./out/shot.png")
    assert f'"dest": {dest}' in norm, "a Path argument was not sent as its text"


def test_a_demo_declares_its_own_volatile_keys_and_its_arguments_keep_theirs(
        tmp_path: Path, log: Path) -> None:
    steps = [d.Step("boot", "start", {"value": 7}, _said("value"), options=True),
             d.Step("look", "read", {}, _said("value"))]
    demo = _demo(tmp_path, steps, volatile={"value": "the test says so"})
    assert _run(demo, tmp_path) == verdict.EXIT_PASS
    norm = _norm(tmp_path)
    assert '"value": "<volatile>"' in norm, "the reply's value was shown"
    assert '"value": 7' in norm, "the demo's own argument was hidden"


def test_a_step_hides_its_own_volatile_keys_and_no_other_step_does(
        tmp_path: Path, log: Path) -> None:
    steps = [d.Step("boot", "start", {}, _said("value"), volatile={"value": "varies here"}),
             d.Step("look", "read", {}, _said("value"))]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_PASS
    boot, look = _norm(tmp_path).split("**2. ")
    assert '"value": "<volatile>"' in boot and '"value": 7' not in boot.split("```json")[2]
    assert '"pid": "<volatile>"' in boot, "the step's keys replaced the module's list"
    assert '"value": 7' in look, "a step's volatile key was hidden in another step"
    with pytest.raises(ValueError, match="not a mapping"):
        d.main(_demo(tmp_path, [d.Step("s", "start", {}, _said("value"),
                                       volatile={"value"})]), [])  # type: ignore[arg-type]


def test_a_key_a_reply_carries_only_sometimes_is_dropped_whether_it_came_or_not(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where a host-timed stop lands is the host's, and a server says so in `note` only there."""
    def normalised(optional: dict[str, str], note: str) -> str:
        monkeypatch.setenv("DEMO_NOTE", note)
        steps = [d.Step("boot", "start", {}, _said("value")),
                 d.Step("look", "read", {}, _said("value"), optional=optional)]
        assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_PASS
        return _norm(tmp_path)

    landed = "the stop landed in the BIOS idle handler"
    optional = {"note": "the host decides where the stop lands"}
    came = normalised(optional, landed)
    assert landed in (tmp_path / "out" / "transcript.md").read_text(), "the run never sent it"
    assert came == normalised(optional, "") and '"note"' not in came
    assert normalised({}, landed) != normalised({}, ""), "the control could not tell them apart"
    with pytest.raises(ValueError, match="not a mapping"):
        d.main(_demo(tmp_path, [d.Step("s", "start", {}, _said("value"),
                                       optional={"note"})]), [])  # type: ignore[arg-type]


def test_a_host_argument_is_hidden_and_the_demos_own_are_not(tmp_path: Path, log: Path) -> None:
    steps = [d.Step("boot", "start", {"value": 7, "binary": "-set sdl display=1"},
                    _said("value"))]
    # The fixture's `start` echoes `binary` in its reply, so the demo declares that key too.
    demo = _demo(tmp_path, steps, host_args={"binary": "where this host puts a window"},
                 volatile={"binary": "the reply echoes the host's argument"})
    assert _run(demo, tmp_path) == verdict.EXIT_PASS
    norm = _norm(tmp_path)
    assert "display=1" not in norm, "a host value reached the normalised transcript"
    assert '"binary": "<host>"' in norm.split("```json")[1], "the call did not hide it"
    assert '"value": 7' in norm, "the demo's own argument was hidden"
    assert "display=1" in (tmp_path / "out" / "transcript.md").read_text()
    n = d.Normaliser(tmp_path / "r", tmp_path / "h", {}, {"binary": "x"})
    assert n.arguments({"a": [{"binary": "p"}], "binary": "q", "c": str(tmp_path / "r" / "f")}) \
        == {"a": [{"binary": "<host>"}], "binary": "<host>", "c": "./f"}


def test_the_normaliser_matches_whole_path_prefixes_only() -> None:
    m, sep = str(Path(Path.cwd().anchor, "Users", "m")), os.sep
    n = d.Normaliser(Path(m, "repo"), Path(m), d.VOLATILE)
    got = n.reply({"a": [f"{m}{sep}repo{sep}x", f"{m}{sep}y", 3, (m,)],
                   f"{m}{sep}k": {"pid": 9, "b": f"{m}x{sep}f {m}{sep}repo-notes{sep}a"},
                   "c": f"at {m}: here"})
    assert got == {"a": ["./x", "~/y", 3, ["~"]],
                   "~/k": {"pid": "<volatile>", "b": f"{m}x{sep}f ~/repo-notes/a"},
                   "c": "at ~: here"}
    assert d.Normaliser(Path("/"), Path("/"), {}).text("/a/b") == "/a/b"


def test_a_reply_is_a_mapping() -> None:
    reply = d.Reply({"a": 1})
    assert "a" in reply and "b" not in reply and dict(reply) == {"a": 1} and len(reply) == 1


def test_a_text_only_reply_is_still_read(
        tmp_path: Path, log: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A reply with no structured document is read from its text: a JSON document as itself,
    anything else wrapped, and a wrapped one carries no `ok` status."""
    steps = [d.Step("doc", "plain", {"text": '{"status": "ok", "n": 3}'},
                    lambda reply, run: f"n {reply['n']}"),
             d.Step("list", "plain", {"text": "[1, 2]"}, lambda reply, run: "never")]
    assert _run(_demo(tmp_path, steps), tmp_path) == verdict.EXIT_FAIL
    assert capsys.readouterr().out.startswith(
        "OK doc: n 3\nFAIL list: plain answered None: no reason given")
    assert d._document("[1, 2]") == {"value": [1, 2]}
    assert d._document("not json") == {"text": "not json"}


def test_a_block_whose_end_comes_before_its_begin_is_invalid() -> None:
    with pytest.raises(verdict.Invalid, match="<<end comes before <<begin"):
        d.block_of("<<end\n<<begin", "<<begin", "<<end")


def test_first_difference_names_the_line() -> None:
    sides = ("the file", "the run")
    assert d.first_difference("a\nb", "a\nb", sides) == ""
    assert d.first_difference("a\nb", "a\nc", sides) == "line 2: the file has 'b', the run has 'c'"
    assert d.first_difference("a", "a\nb", sides) == "line 2: the file has 1, the run 2"


def test_update_on_a_demo_with_no_folder_is_invalid_and_runs_nothing(
        tmp_path: Path, log: Path) -> None:
    demo = _demo(tmp_path, folder=None)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_INVALID
    assert _calls(log) == []


def test_a_picture_s_size_and_digest_are_hidden_and_other_bytes_are_not(tmp_path: Path) -> None:
    norm = d.Normaliser(tmp_path, Path("/home/nobody-here"), {})
    shown = norm.reply({"image": {"path": "/x/shot.png", "bytes": 10, "sha256": "ab"},
                        "state": {"path": "/x/s.sav", "bytes": 10, "sha256": "ab"}})
    assert shown["image"] == {"path": "/x/shot.png", "bytes": d.VOLATILE_MARK,
                              "sha256": d.VOLATILE_MARK}
    assert shown["state"] == {"path": "/x/s.sav", "bytes": 10, "sha256": "ab"}


def test_a_mark_begins_a_path_and_its_text_is_taken_as_written(tmp_path: Path) -> None:
    norm = d.Normaliser(tmp_path, Path("/home/nobody-here"), {},
                        marks={"/tmp/bench": "C:\\d\\1", "/tmp/s9/": "$TMPDIR"})
    assert norm.text("/var/tmp/bench/a") == "/var/tmp/bench/a"
    assert norm.text("/tmp/bench/a") == "C:\\d\\1/a"
    assert norm.text("/tmp/s9/b") == "$TMPDIR/b"


def test_load_answers_the_demo_a_file_declares_without_running_it(tmp_path: Path) -> None:
    file = tmp_path / "demos" / "y" / "demo.py"
    file.parent.mkdir(parents=True)
    file.write_text("from pathlib import Path\nfrom scry_core.demo import Demo\n"
                    "DEMO = Demo(name='y', root=Path('.'), server=['true'], steps=[])\n")
    assert d.load(file).name == "y"
    file.write_text("DEMO = 3\n")
    with pytest.raises(TypeError, match="not a Demo"):
        d.load(file)
    with pytest.raises(TypeError, match="cannot be imported"):
        d.load(tmp_path / "demo.txt")


def test_a_windows_path_under_the_root_is_spelt_with_forward_slashes() -> None:
    """A block regenerated on Windows reads as the one regenerated on macOS."""
    norm = d.Normaliser(root=Path(r"C:\Users\ann\Code\scry"), home=Path(r"C:\Users\ann"),
                           volatile={})
    assert norm.text(r"path=C:\Users\ann\Code\scry\demos\bricks\bricks.sym, ok") == (
        "path=./demos/bricks/bricks.sym, ok")
    assert norm.text(r"C:\Users\ann\notes.txt") == "~/notes.txt"
    assert norm.text(r"C:\Users\annette\x") == r"C:\Users\annette\x", (
        "a longer name is not under it")


def test_two_paths_joined_by_a_colon_are_each_spelt_from_the_root() -> None:
    m, sep = str(Path(Path.cwd().anchor, "Users", "m")), os.sep
    norm = d.Normaliser(root=Path(m, "proj"), home=Path(m), volatile={})
    assert norm.text(f"{m}{sep}a:{m}{sep}b") == "~/a:~/b"
    assert norm.text(f"x={m}{sep}proj{sep}c&{m}{sep}d|{m}{sep}e") == "x=./c&~/d|~/e"


@pytest.mark.parametrize("option", ["--cwd", "--binary", "--rompath"])
def test_an_option_that_names_a_path_is_refused_empty(
        tmp_path: Path, log: Path, option: str, capsys: pytest.CaptureFixture[str]) -> None:
    demo = _demo(tmp_path, offers=frozenset({"cwd", "rompath"}))
    code = d.main(demo, ["--transcript", str(tmp_path / "t.md"), option, ""])
    assert code == EXIT_INVALID, code
    assert f"{option} names a path" in capsys.readouterr().out


def test_expect_passes_a_true_claim_and_fails_a_false_one_with_its_reason() -> None:
    d.expect(True, "never read")
    with pytest.raises(d.StepFailed, match="the value was not 8"):
        d.expect(False, "the value was not 8")


def test_the_movie_is_the_loop_s_cuts_and_its_sound_in_one_ffmpeg_call(tmp_path: Path) -> None:
    avi, other = tmp_path / "a.avi", tmp_path / "b.avi"
    wav, dest = tmp_path / "s.wav", tmp_path / "loop.webm"
    cuts = (motion.Cut(avi, 10, 20), motion.Cut(avi, 30, 20), motion.Cut(other, 0, 10))
    whole = motion.Box(0, 0, 320, 200, (320, 200))
    argv = d.movie_argv(cuts, wav, whole, dest, "ffmpeg")
    assert argv[:5] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    assert [argv[n + 1] for n, part in enumerate(argv[:-1]) if part == "-i"] == [
        str(avi), str(other), str(wav)]
    graph = argv[argv.index("-filter_complex") + 1]
    assert graph == (
        "[0:v]trim=start_frame=10:end_frame=30,setpts=PTS-STARTPTS[v0];"
        "[0:v]trim=start_frame=30:end_frame=50,setpts=PTS-STARTPTS[v1];"
        "[1:v]trim=start_frame=0:end_frame=10,setpts=PTS-STARTPTS[v2];"
        "[v0][v1][v2]concat=n=3:v=1:a=0[vc];"
        "[vc]crop=320:200:0:0,scale=960:720:flags=neighbor,setsar=1[v]")
    assert argv[argv.index("-map") + 1] == "[v]"
    assert argv[argv.index("-map", argv.index("-map") + 1) + 1] == "2:a", \
        "the sound is the input after every recording"
    assert argv[argv.index("-c:v") + 1] == "libvpx-vp9"
    assert argv[argv.index("-c:a") + 1] == "libopus"
    assert argv[-2:] == ["-shortest", str(dest)]


def test_a_demo_naming_a_sound_step_it_does_not_have_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="as its sound, which is no step of it"):
        d.declared(_moment_demo(tmp_path, sound="heard"))
    with pytest.raises(ValueError, match="names a sound and no moment"):
        d.declared(_demo(tmp_path, sound="end"))
    with pytest.raises(ValueError, match="names a sound and no moment"):
        d.declared(_demo(tmp_path, sound_path=lambda the_run: tmp_path / "capture.wav"))


@needs_loop_programs
def test_the_update_writes_the_loop_s_movie_with_its_sound(tmp_path: Path) -> None:
    import wave

    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    sound = run.dir / "film.wav"
    with wave.open(str(sound), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(b"\x00\x00" * (48000 * FIXTURE_MS // 1000))
    demo = _demo(tmp_path, sound="film")
    run.replies["film"] = d.Reply({"status": "ok", "path": str(sound)})
    shown = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    built = motion.Built(data=b"the webp", cut_ms=(FIXTURE_MS,), lossless=True,
                         kept=motion.Box(0, 0, 8, 8, (8, 8)))
    (dest, data), (original, whole) = d._movies_from(demo, run, _folder(demo), shown, built)
    assert dest == _folder(demo) / d.MOVIE_NAME == tmp_path / "demos" / "x" / "loop.webm"
    assert original == _folder(demo) / d.ORIGINAL_NAME
    assert data[:4] == whole[:4] == b"\x1aE\xdf\xa3", "a matroska header"  # webm and mkv
    assert (run.dir / d.MOVIE_NAME).is_file(), "the movie was built in the run's own directory"


@needs_loop_programs
def test_the_original_keeps_every_frame_of_the_cuts_at_the_recording_s_own_size(
        tmp_path: Path) -> None:
    """Nothing is cropped, scaled or compressed away: the frames decode to the recording's own."""
    source = _banded(tmp_path)
    cut = motion.Cut(source, 0, 60)
    built = motion.build((cut,), tmp_path / "loop")
    sound = _sound(tmp_path / "capture.wav")
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound)
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    _web, (dest, data) = d._movies_from(demo, run, _folder(demo), (cut,), built)
    assert dest.name == d.ORIGINAL_NAME
    original = tmp_path / d.ORIGINAL_NAME
    original.write_bytes(data)
    kept = _decoded(original, tmp_path / "original-frames")
    cuts = _decoded(source, tmp_path / "source-frames")[:60]
    assert [(p.width, p.height) for p in kept] == [(64, 48)] * 60
    assert [p.rgb for p in kept] == [p.rgb for p in cuts], "a frame of the original differs"


@needs_loop_programs
def test_a_light_loop_s_canvas_does_not_size_the_movie(tmp_path: Path, log: Path) -> None:
    """The canvas is the light loop's: the web movie keeps the size the page shows."""
    sound = _sound(tmp_path / "capture.wav")
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound, canvas=(16, 12))
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    loop = _decoded(_folder(demo) / motion.LOOP_NAME, tmp_path / "loop-frames")
    assert (loop[0].width, loop[0].height) == (16, 12)
    box = motion.Box(0, 0, 8, 8, (8, 8))
    columns, rows = box.display(motion.factor(box))
    played = _decoded(_folder(demo) / d.MOVIE_NAME, tmp_path / "movie-frames")
    assert {(p.width, p.height) for p in played} == {(len(columns), len(rows))}
    assert len(columns) > 16, "the movie was fitted to the loop's canvas"


def test_help_tells_what_the_demo_needs(tmp_path: Path,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    about = "Needs a copy of the game in the folder --cwd names.\nThen run it."
    with pytest.raises(SystemExit) as exc:
        d.main(_demo(tmp_path, about=about), ["--help"])
    assert exc.value.code == 0
    said = capsys.readouterr().out
    assert "Needs a copy of the game in the folder --cwd names.\nThen run it." in said


@needs_loop_programs
def test_a_movie_ffmpeg_cannot_write_is_invalid_naming_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    demo = _demo(tmp_path, sound_path=lambda the_run: _sound(tmp_path / "capture.wav"))
    shown = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    built = motion.Built(data=b"", cut_ms=(FIXTURE_MS,), lossless=True,
                         kept=motion.Box(0, 0, 8, 8, (8, 8)))
    monkeypatch.setattr(d, "original_argv", lambda *a, **k: [sys.executable, "-c", "pass"])
    with pytest.raises(verdict.Invalid, match=r"ffmpeg could not write original\.mkv"):
        d._movies_from(demo, run, _folder(demo), shown, built)


@needs_loop_programs
def test_update_without_moments_writes_the_transcript_and_the_picture_only(
        tmp_path: Path, log: Path) -> None:
    demo = _demo(tmp_path)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    assert sorted(f.name for f in _folder(demo).iterdir()) == ["TRANSCRIPT.md", "screen.png"]


def _doubled(source: Path, dest: Path) -> Path:
    """`source` as an emulator that doubles every pixel records it."""
    done = subprocess.run(
        [motion.programs()["ffmpeg"], "-v", "error", "-y", "-i", str(source), "-vf",
         "scale=iw*2:ih*2:flags=neighbor", "-c:v", "ffv1", str(dest)],
        capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return dest


@needs_loop_programs
@pytest.mark.parametrize("canvas", [None, (16, 12)])
def test_a_doubled_recording_gives_the_movie_the_same_picture_as_the_loop(
        tmp_path: Path, canvas: tuple[int, int] | None) -> None:
    """The loop halves a doubled recording before it keeps a box of it: the movie halves it too,
    or the box is cut from the wrong pixels."""
    source = _doubled(_banded(tmp_path), tmp_path / "doubled.avi")
    cut = motion.Cut(source, 0, 60)
    built = motion.build((cut,), tmp_path / "loop", canvas=canvas)
    assert built.halved
    sound = _sound(tmp_path / "capture.wav")
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound, canvas=canvas)
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    (_dest, data), _original = d._movies_from(demo, run, _folder(demo), (cut,), built)
    movie = tmp_path / d.MOVIE_NAME
    movie.write_bytes(data)
    first = _decoded(movie, tmp_path / "movie-frames")[0]
    pixels = [first.rgb[i:i + 3] for i in range(0, len(first.rgb), 3)]
    red = [p for p in pixels if p[0] > 120 and p[1] < 90 and p[2] < 90]
    if canvas is None:
        assert len(red) > 0.9 * len(pixels), "the loop shows the red field alone: so must the movie"
    else:
        assert not (pixels[-1][0] > 120 and pixels[-1][1] < 90), \
            "the whole frame ends in the black band: the movie's last pixel is not it"


def test_a_movie_with_no_sound_file_is_refused(tmp_path: Path) -> None:
    run = d.Run(dir=tmp_path)
    demo = _demo(tmp_path, sound="film")
    shown = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    built = motion.Built(data=b"", cut_ms=(FIXTURE_MS,), lossless=True,
                         kept=motion.Box(0, 0, 8, 8, (8, 8)))
    with pytest.raises(verdict.Invalid, match="names no sound file"):
        d._movies_from(demo, run, _folder(demo), shown, built)


def test_a_movie_needs_a_sound_the_demo_names_and_a_file_the_run_wrote(tmp_path: Path) -> None:
    run = d.Run(dir=tmp_path)
    shown = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    built = motion.Built(data=b"", cut_ms=(FIXTURE_MS,), lossless=True,
                         kept=motion.Box(0, 0, 8, 8, (8, 8)))
    captured = tmp_path / "capture.wav"
    demo = _demo(tmp_path, sound_path=lambda the_run: captured)
    with pytest.raises(verdict.Invalid, match="which this run did not write"):
        d._movies_from(demo, run, _folder(demo), shown, built)


@needs_loop_programs
def test_a_silent_demo_keeps_only_an_original_with_no_sound_in_it(tmp_path: Path) -> None:
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    shown = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    built = motion.Built(data=b"", cut_ms=(FIXTURE_MS,), lossless=True,
                         kept=motion.Box(0, 0, 8, 8, (8, 8)))
    demo = _demo(tmp_path)
    (dest, data), = d._movies_from(demo, run, _folder(demo), shown, built)
    assert dest == _folder(demo) / d.ORIGINAL_NAME
    movie = tmp_path / d.ORIGINAL_NAME
    movie.write_bytes(data)
    probe = subprocess.run([motion.programs()["ffmpeg"], "-hide_banner", "-i", str(movie)],
                           capture_output=True, text=True, check=False).stderr
    assert "Video: vp9" in probe and "Audio:" not in probe, probe


def test_the_original_call_names_no_sound_for_a_silent_demo(tmp_path: Path) -> None:
    cuts = (motion.Cut(FIXTURE_AVI, 0, FIXTURE_FRAMES),)
    silent = d.original_argv(cuts, None, tmp_path / "o.mkv", "ffmpeg")
    heard = d.original_argv(cuts, tmp_path / "s.wav", tmp_path / "o.mkv", "ffmpeg")
    assert "flac" not in silent and "-shortest" not in silent and "a" not in "".join(
        part for part in silent if part.endswith(":a"))
    assert "flac" in heard and "-shortest" in heard


@needs_loop_programs
def test_update_writes_the_movie_from_the_wav_a_demo_s_sound_path_names(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A capture's WAV is no step's reply, so the demo names it from the run."""
    import wave

    captured = tmp_path / "capture.wav"
    with wave.open(str(captured), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(b"\x00\x00" * (48000 * FIXTURE_MS // 1000))
    asked: list[d.Run] = []
    muxed: list[Path] = []
    real_argv = d.movie_argv

    def where(run: d.Run) -> Path:
        asked.append(run)
        return captured

    def spy(cuts: Sequence[motion.Cut], sound: Path, box: motion.Box, dest: Path,
            ffmpeg: str, offset: float = 0.0, halved: bool = False) -> list[str]:
        muxed.append(sound)
        return real_argv(cuts, sound, box, dest, ffmpeg, offset, halved)

    monkeypatch.setattr(d, "movie_argv", spy)
    demo = _moment_demo(tmp_path, sound_path=where)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    assert asked and asked[0].dir == (tmp_path / "out").resolve(), \
        "`sound_path` was not asked with the run"
    assert muxed == [captured], "the movie was muxed with another file than `sound_path` named"
    movie = _folder(demo) / d.MOVIE_NAME
    assert movie.read_bytes()[:4] == b"\x1aE\xdf\xa3", "a matroska header"


#: The colour a decorator paints its mark in, and the share of a lost frame that still reads it.
MARK = (255, 0, 255)


def _painter(index: int) -> motion.Decorator:
    """A decorator that paints a 4 x 4 mark at the top left of the frame `index` of a cut."""
    def draw(n: int, numbers: Sequence[int], pictures: Sequence[motion.Picture],
             rate: Fraction, box: motion.Box) -> list[motion.Picture]:
        out = list(pictures)
        picture = out[index]
        rows = [picture.rgb[y * picture.width * 3:(y + 1) * picture.width * 3]
                for y in range(picture.height)]
        for y in range(min(4, picture.height)):
            row = bytearray(rows[y])
            for x in range(min(4, picture.width)):
                row[x * 3:x * 3 + 3] = bytes(MARK)
            rows[y] = bytes(row)
        out[index] = motion.Picture(picture.width, picture.height, b"".join(rows), picture.ms)
        return out
    return draw


def _decoded(path: Path, folder: Path) -> list[motion.Picture]:
    """Every frame `ffmpeg` decodes from a loop or a movie, in playing order."""
    folder.mkdir(parents=True)
    done = subprocess.run([motion.programs()["ffmpeg"], "-v", "error", "-i", str(path),
                           "-fps_mode", "passthrough", str(folder / "%03d.ppm")],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return [motion.Picture(*motion.read_ppm(file.read_bytes()), 0)
            for file in sorted(folder.glob("*.ppm"))]


def _marked(frames: Sequence[motion.Picture]) -> list[int]:
    """The indexes of the frames whose top left pixel is the decorator's mark, as VP9 keeps it."""
    return [n for n, picture in enumerate(frames)
            if picture.rgb[0] > 200 and picture.rgb[1] < 100 and picture.rgb[2] > 200]


def _sound(path: Path, ms: int = FIXTURE_MS) -> Path:
    """A silent WAV as long as the fixture's recording, at the run's own path."""
    import wave

    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(b"\x00\x00" * (48000 * ms // 1000))
    return path


@needs_loop_programs
def test_a_decorated_loop_and_its_movie_carry_the_same_drawn_picture(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The decorator reaches the movie as well as the webp: one mark at one frame of each,
    because the movie is built from the loop's decorated frames rather than the raw AVI."""
    monkeypatch.setitem(sys.modules, "scry_core.decorate", types.ModuleType("scry_core.decorate"))
    sound = _sound(tmp_path / "capture.wav")
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound,
                        decorator=lambda demo, run, document: _painter(5))
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    loop = _folder(demo) / motion.LOOP_NAME
    movie = _folder(demo) / d.MOVIE_NAME
    shown = _decoded(loop, tmp_path / "webp-frames")
    played = _decoded(movie, tmp_path / "movie-frames")
    assert _marked(shown) == _marked(played) == [5], (len(shown), len(played))
    assert [(p.width, p.height) for p in played] == [(p.width, p.height) for p in shown], \
        "the movie and the loop are not shown at the same size"


def _banded(tmp_path: Path) -> Path:
    """A two-second recording whose border is a solid black band around a red 30x22 field at
    (17, 13) of its 64x48 frames: the loop crops the band, and the movie must too. The odd
    offset keeps the frame from reading as an emulator's doubled one, so the box is in the
    recording's own pixels. ffv1 keeps the band one colour in every frame."""
    source = tmp_path / "banded.avi"
    done = subprocess.run(
        [motion.programs()["ffmpeg"], "-v", "error", "-y", "-f", "lavfi",
         "-i", "color=c=black:s=64x48:r=30:d=2", "-vf",
         "drawbox=x=17:y=13:w=30:h=22:color=red:t=fill", "-c:v", "ffv1", str(source)],
        capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return source


def test_the_sound_starts_where_the_demo_says_and_not_where_the_video_file_does(
        tmp_path: Path) -> None:
    """A session's video file begins long before a film's sound does: the sound is taken from the
    frames between the step it began at and the first cut, never from the cut's place in the
    file."""
    shown = (motion.Cut(FIXTURE_AVI, 5, FIXTURE_FRAMES - 5),)
    run = d.Run(dir=tmp_path)
    run.replies.update({"sound on": d.Reply({"frame": 100}), "mark": d.Reply({"frame": 130})})
    moment = d.Moment("mark", "end", skip=3)
    _, rate = motion.facts(FIXTURE_AVI)
    plain = _demo(tmp_path, moments=(moment,))
    assert d._sound_offset(plain, run, shown) == float(motion.offset_of(shown[0]))
    declared = _demo(tmp_path, moments=(moment,), sound_from="sound on")
    assert d._sound_offset(declared, run, shown) == pytest.approx(float(33 / rate))
    after = _demo(tmp_path, moments=(moment,), sound_from="mark")
    assert d._sound_offset(after, run, shown) == pytest.approx(float(3 / rate))
    with pytest.raises(verdict.Invalid, match="'nowhere' and the first moment"):
        d._sound_offset(_demo(tmp_path, moments=(moment,), sound_from="nowhere"), run, shown)
    late = d.Run(dir=tmp_path)
    late.replies.update({"mark": d.Reply({"frame": 130}), "sound on": d.Reply({"frame": 140})})
    with pytest.raises(verdict.Invalid, match="begins after the first moment"):
        d._sound_offset(declared, late, shown)


@needs_loop_programs
def test_the_original_of_a_recording_at_an_awkward_rate_is_written(tmp_path: Path) -> None:
    """MAME's rate for a screen can be a fraction whose denominator VP9's time base refuses; the
    original is still written, with every frame of the cuts."""
    source = tmp_path / "awkward.avi"
    made = subprocess.run(
        [motion.programs()["ffmpeg"], "-v", "error", "-y", "-f", "lavfi", "-i",
         "color=c=red:s=64x48:r=30:d=4", "-c:v", "ffv1", str(source)],
        capture_output=True, text=True, check=False)
    assert made.returncode == 0, made.stderr
    raw = bytearray(source.read_bytes())
    stream = raw.index(b"strh") + 8
    assert raw[stream:stream + 4] == b"vids"
    raw[stream + 20:stream + 28] = (18141941).to_bytes(4, "little") + \
        (1073741820).to_bytes(4, "little")
    source.write_bytes(raw)
    cut = motion.Cut(source, 0, 100)
    built = motion.build((cut,), tmp_path / "loop")
    demo = _moment_demo(tmp_path)
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    (_dest, data), = d._movies_from(demo, run, _folder(demo), (cut,), built)
    original = tmp_path / d.ORIGINAL_NAME
    original.write_bytes(data)
    assert len(_decoded(original, tmp_path / "awkward-frames")) == 100


@needs_loop_programs
def test_the_movie_shows_the_loops_crop_and_not_the_whole_recording(tmp_path: Path) -> None:
    """The movie is the loop's picture: the recording cropped to the box and scaled as the webp
    is, so a demo whose box is a sub-rectangle does not show the whole frame stretched."""
    source = _banded(tmp_path)
    cut = motion.Cut(source, 0, 60)
    built = motion.build((cut,), tmp_path / "loop")
    assert built.kept == motion.Box(17, 12, 30, 24, (64, 48)), built.kept
    loop = tmp_path / motion.LOOP_NAME
    loop.write_bytes(built.data)
    sound = _sound(tmp_path / "capture.wav")
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound)
    run = d.Run(dir=tmp_path / "out")
    run.dir.mkdir()
    (_dest, data), _original = d._movies_from(demo, run, _folder(demo), (cut,), built)
    movie = _folder(demo) / d.MOVIE_NAME
    movie.write_bytes(data)
    shown = _decoded(loop, tmp_path / "loop-frames")
    played = _decoded(movie, tmp_path / "movie-frames")
    assert {(p.width, p.height) for p in played} == {(p.width, p.height) for p in shown}, \
        "the movie and the loop are not shown at the same size"
    field = shown[0].rgb[0:3]
    assert field[0] > 120 and field[1] < 90 and field[2] < 90, \
        f"the loop's corner is {field.hex()}, not the field it was cropped to"
    for picture in played:
        corner = picture.rgb[0:3]
        assert all(abs(a - b) <= 80 for a, b in zip(corner, field, strict=True)), \
            f"the movie's corner is {corner.hex()}, not the loop's {field.hex()}: the whole " \
            "frame is shown"


@needs_loop_programs
def test_a_demo_with_no_decorator_keeps_its_movie_made_from_the_recordings(
        tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing changes for a demo without a decorator: the movie is the raw cuts and the WAV."""
    sound = _sound(tmp_path / "capture.wav")
    muxed: list[tuple[Sequence[motion.Cut], Path, motion.Box]] = []
    real = d.movie_argv

    def spy(cuts: Sequence[motion.Cut], path: Path, box: motion.Box, dest: Path,
            ffmpeg: str, offset: float = 0.0, halved: bool = False) -> list[str]:
        muxed.append((cuts, path, box))
        return real(cuts, path, box, dest, ffmpeg, offset, halved)

    monkeypatch.setattr(d, "movie_argv", spy)
    monkeypatch.setattr(d, "frames_argv", lambda *a, **k: pytest.fail(
        "a demo with no decorator built its movie from frames nothing drew"))
    demo = _moment_demo(tmp_path, sound_path=lambda run: sound)
    assert _run(demo, tmp_path, "--update") == verdict.EXIT_PASS
    (cuts, path, box), = muxed
    assert [cut.frames for cut in cuts] == [FIXTURE_FRAMES] and path == sound
    assert box == motion.Box(0, 0, 8, 8, (8, 8)), \
        "the movie was built from another box than the loop's"
    movie = _folder(demo) / d.MOVIE_NAME
    assert movie.read_bytes()[:4] == b"\x1aE\xdf\xa3", "a matroska header"
    assert len(_decoded(movie, tmp_path / "movie-frames")) == FIXTURE_FRAMES, \
        "the movie is not the raw cuts at the recording's own rate"


def test_the_movie_of_a_drawn_loop_plays_each_frame_for_its_own_milliseconds(
        tmp_path: Path) -> None:
    frames = (motion.Picture(4, 2, bytes(24), 30), motion.Picture(4, 2, bytes(24), 70))
    work = tmp_path / "work"
    argv = d.frames_argv(frames, tmp_path / "s.wav", work, tmp_path / "m.webm", "ffmpeg")
    assert argv[:5] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    assert argv[argv.index("-vf") + 1] == \
        "settb=tb=1/1000,setpts='gte(N,1)*30+gte(N,2)*70'", "each frame's start is the loop's"
    assert argv[argv.index("-c:v") + 1] == "libvpx-vp9"
    assert argv[argv.index("-c:a") + 1] == "libopus"
    assert argv[-2:] == ["-shortest", str(tmp_path / "m.webm")]
    assert (work / "frames.txt").read_text() == (
        "file 'frame-00000.ppm'\nfile 'frame-00001.ppm'\nfile 'frame-00001.ppm'\n"), \
        "the last frame does not hold the picture until the sound ends"
    d.frames_argv(frames[:1], tmp_path / "s.wav", work, tmp_path / "m.webm", "ffmpeg")
    assert sorted(file.name for file in work.glob("*.ppm")) == ["frame-00000.ppm"], \
        "an earlier call's frames were left for this one"


def _frame_starts(movie: Path) -> list[float]:
    """Each video frame's start in seconds, as ffprobe reads the movie."""
    probe = shutil.which("ffprobe")
    if probe is None:
        pytest.skip("ffprobe reads the movie's frame times")
    done = subprocess.run([probe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "frame=pts_time", "-of", "csv=p=0", str(movie)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return [float(line.strip().rstrip(",")) for line in done.stdout.splitlines() if line.strip()]


@needs_loop_programs
def test_a_loop_of_more_than_a_hundred_kept_frames_makes_its_movie(tmp_path: Path) -> None:
    """ffmpeg's expression parser recurses once per term of a plain sum and runs out past about
    a hundred, and a drawn loop is longer than that: the balanced sum parses, and every frame
    still starts where the loop's durations put it."""
    frames = [motion.Picture(4, 2, bytes(24), 33) for _ in range(126)]
    sound = _sound(tmp_path / "s.wav", 126 * 33)
    movie = tmp_path / "long.webm"
    argv = d.frames_argv(frames, sound, tmp_path / "work", movie, motion.programs()["ffmpeg"])
    done = subprocess.run(argv, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-300:]
    assert movie.is_file(), "the loop of 126 kept frames was not written"
    starts = _frame_starts(movie)
    assert starts[:len(frames)] == pytest.approx([n * 0.033 for n in range(len(frames))],
                                                 abs=0.002)


def test_the_shift_is_a_balanced_tree_and_not_one_long_sum(tmp_path: Path) -> None:
    """The additions are nested in pairs, which is what keeps ffmpeg's recursive parser inside
    its depth: a plain sum of the same terms is the defect this case was written for."""
    frames = (motion.Picture(4, 2, bytes(24), 30), motion.Picture(4, 2, bytes(24), 70),
              motion.Picture(4, 2, bytes(24), 50))
    argv = d.frames_argv(frames, tmp_path / "s.wav", tmp_path / "work",
                         tmp_path / "m.webm", "ffmpeg")
    assert argv[argv.index("-vf") + 1] == (
        "settb=tb=1/1000,setpts='(gte(N,1)*30+gte(N,2)*70)+gte(N,3)*50'"), \
        "the terms are not grouped, so a hundred of them would nest a hundred deep"
