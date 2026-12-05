"""The debugger commands that start or stop a capture, and the file each one names."""

from __future__ import annotations

from pathlib import Path

import pytest

from scry_core import capture_commands
from scry_core.capture_commands import CaptureCommand

WRITE_DIR = Path("/captures")


def parse(command: str, *lines: str, write_dir: Path | None = WRITE_DIR) -> CaptureCommand | None:
    return capture_commands.parse(command, write_dir=write_dir, lines=lines)


@pytest.mark.parametrize(("word", "kind"), [("WAV", "wav"), ("OPL", "dro"), ("MIDI", "mid"),
                                            ("VIDEO", "avi")])
def test_a_kind_turned_on_starts_that_capture(word: str, kind: str) -> None:
    got = parse(f"CAPTURE {word} ON")
    assert got == CaptureCommand(kind, True, None), got


@pytest.mark.parametrize(("word", "kind"), [("WAV", "wav"), ("OPL", "dro"), ("MIDI", "mid"),
                                            ("VIDEO", "avi")])
def test_the_debuggers_own_line_names_the_file_a_kind_writes(word: str, kind: str) -> None:
    got = parse(f"CAPTURE {word} ON", f"DEBUG: CAPTURE {word} on path=/captures/game_0001.wav")
    assert got == CaptureCommand(kind, True, Path("/captures/game_0001.wav")), got


def test_a_line_whose_path_is_a_dash_names_no_file() -> None:
    got = parse("CAPTURE WAV ON", "DEBUG: CAPTURE WAV on path=-")
    assert got == CaptureCommand("wav", True, None), got


def test_a_relative_path_in_the_line_is_resolved_against_the_write_directory() -> None:
    got = parse("CAPTURE OPL ON", "DEBUG: CAPTURE OPL on path=game_0002.dro")
    assert got == CaptureCommand("dro", True, Path("/captures/game_0002.dro")), got


def test_a_line_the_debuggers_buffer_cut_names_no_file() -> None:
    line = "DEBUG: CAPTURE WAV on path=/captures/" + "a" * capture_commands.LINE_CUT
    assert len(line) >= capture_commands.LINE_CUT
    assert parse("CAPTURE WAV ON", line) == CaptureCommand("wav", True, None)


def test_a_path_with_spaces_keeps_them() -> None:
    got = parse("CAPTURE MIDI ON", "DEBUG: CAPTURE MIDI on path=/captures/my song.mid")
    assert got == CaptureCommand("mid", True, Path("/captures/my song.mid")), got


@pytest.mark.parametrize("word", ["WAV", "OPL", "MIDI", "VIDEO"])
def test_a_kind_turned_off_is_a_stop_whose_line_names_the_file(word: str) -> None:
    got = parse(f"CAPTURE {word} OFF", f"DEBUG: CAPTURE {word} off path=/captures/done")
    assert got == CaptureCommand(capture_commands.DOSBOX_KINDS[word], False,
                                  Path("/captures/done")), got


def test_a_relative_path_in_the_stop_line_is_resolved_against_the_write_directory() -> None:
    got = parse("CAPTURE WAV OFF", "DEBUG: CAPTURE WAV off path=game_0001.wav")
    assert got == CaptureCommand("wav", False, Path("/captures/game_0001.wav")), got


def test_a_stop_line_whose_path_is_a_dash_names_no_file() -> None:
    got = parse("CAPTURE OPL OFF", "DEBUG: CAPTURE OPL off path=-")
    assert got == CaptureCommand("dro", False, None), got


def test_a_line_for_the_other_state_does_not_name_the_file() -> None:
    """A stale line from the other state must not lend its path to this command."""
    got = parse("CAPTURE WAV OFF", "DEBUG: CAPTURE WAV on path=/captures/started.wav")
    assert got == CaptureCommand("wav", False, None), got


def test_the_command_alone_lists_and_is_no_capture() -> None:
    assert parse("CAPTURE") is None


def test_a_kind_without_a_state_is_the_debuggers_refusal_and_no_capture() -> None:
    assert parse("CAPTURE WAV") is None
    assert parse("CAPTURE TAPE ON") is None


def test_the_command_is_read_in_either_case() -> None:
    assert parse("capture wav on") == CaptureCommand("wav", True, None)


def test_a_mame_writer_names_its_file() -> None:
    assert parse("wavwrite /tmp/song.wav") == CaptureCommand("wav", True, Path("/tmp/song.wav"))
    assert parse("aviwrite /tmp/film.avi") == CaptureCommand("avi", True, Path("/tmp/film.avi"))


def test_a_mame_relative_file_is_resolved_against_the_write_directory() -> None:
    assert parse("wavwrite song.wav") == CaptureCommand("wav", True, WRITE_DIR / "song.wav")
    assert parse("aviwrite sub/film.avi") == CaptureCommand("avi", True,
                                                            WRITE_DIR / "sub/film.avi")


def test_a_mame_path_with_spaces_keeps_them() -> None:
    assert parse("wavwrite my song.wav") == CaptureCommand("wav", True,
                                                           WRITE_DIR / "my song.wav")


def test_a_mame_path_may_be_quoted() -> None:
    assert parse('wavwrite "my song.wav"') == CaptureCommand("wav", True,
                                                             WRITE_DIR / "my song.wav")


@pytest.mark.parametrize("command", ["wavwrite", "aviwrite"])
def test_the_bare_mame_word_stops_the_writer(command: str) -> None:
    got = parse(command)
    assert got is not None and got.starting is False and got.path is None, got


@pytest.mark.parametrize("command", ['wavwrite "-"', 'wavwrite ""', "aviwrite '-'",
                                     "aviwrite ''"])
def test_a_quoted_sentinel_names_no_file(command: str) -> None:
    got = parse(command)
    assert got is not None and got.starting is True and got.path is None, got


@pytest.mark.parametrize("path", ['"-"', '""', "'-'"])
def test_a_quoted_sentinel_in_the_debuggers_line_names_no_file(path: str) -> None:
    got = parse("CAPTURE WAV ON", f"DEBUG: CAPTURE WAV on path={path}")
    assert got == CaptureCommand("wav", True, None), got


def test_a_relative_path_with_no_write_directory_is_no_path() -> None:
    assert parse("wavwrite song.wav", write_dir=None) == CaptureCommand("wav", True, None)


@pytest.mark.parametrize("command", ["dump 2A40,30", "print pc", "CAPTUREX WAV ON", ""])
def test_another_command_starts_no_capture(command: str) -> None:
    assert parse(command) is None
