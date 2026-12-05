"""The debugger commands that start or stop a capture, and the file each one names.

DOSBox-X names the file in the line the debugger prints: on the build this server drives, the
stop line gives it for audio and video, its writer choosing the name as it closes.
MAME's console has no capture command; `wavwrite` and `aviwrite` are options, and the shape
waits for a console that gains it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

DOSBOX_KINDS = {"WAV": "wav", "OPL": "dro", "MIDI": "mid", "VIDEO": "avi"}
MAME_WRITERS = {"wavwrite": "wav", "aviwrite": "avi"}
_LINE = re.compile(r"^DEBUG: CAPTURE (?P<kind>\S+) (?P<state>on|off) path=(?P<path>.*)$")
LINE_CUT = 511


@dataclass(frozen=True)
class CaptureCommand:
    """A capture command; `path` is the file it names, if any."""

    kind: str
    starting: bool
    path: Path | None = None


def parse(command: str, *, write_dir: Path | None = None,
          lines: Sequence[str] = ()) -> CaptureCommand | None:
    """The capture `command` starts or stops, else None; `lines` is the debugger's answer."""
    words = command.split()
    if not words:
        return None
    if words[0].upper() == "CAPTURE":
        return _dosbox(words, write_dir, lines)
    return _mame(command, words, write_dir)


def _dosbox(words: list[str], write_dir: Path | None,
            lines: Sequence[str]) -> CaptureCommand | None:
    """`CAPTURE <KIND> ON|OFF`; other shapes list or are refused."""
    if len(words) != 3:
        return None
    word, state = words[1].upper(), words[2].upper()
    kind = DOSBOX_KINDS.get(word)
    if kind is None or state not in ("ON", "OFF"):
        return None
    starting = state == "ON"
    return CaptureCommand(kind, starting, _answered(word, state.lower(), write_dir, lines))


def _answered(word: str, state: str, write_dir: Path | None,
              lines: Sequence[str]) -> Path | None:
    """The file the line names, if any."""
    for line in lines:
        if len(line) >= LINE_CUT:
            continue
        found = _LINE.match(line.strip())
        if found is not None and found["kind"] == word and found["state"] == state:
            return _file(found["path"], write_dir)
    return None


def _mame(command: str, words: list[str], write_dir: Path | None) -> CaptureCommand | None:
    """`wavwrite <file>` and `aviwrite <file>` start; the bare word stops."""
    kind = MAME_WRITERS.get(words[0].lower())
    if kind is None:
        return None
    rest = command.strip()[len(words[0]):].strip()
    if not rest:
        return CaptureCommand(kind, False)
    return CaptureCommand(kind, True, _file(rest, write_dir))


def _file(text: str, write_dir: Path | None) -> Path | None:
    """`text` as an absolute path, `-` and empty being none, quoted or not."""
    name = text.strip()
    if len(name) > 1 and name[0] == name[-1] and name[0] in ("'", '"'):
        name = name[1:-1]
    if name in ("", "-"):
        return None
    path = Path(name)
    if path.is_absolute():
        return path
    return write_dir / path if write_dir is not None else None
