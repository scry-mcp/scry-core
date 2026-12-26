---
paths:
  - "tests/**"
  - "scripts/**"
  - "src/scry_core/probe*"
---

# Runs beyond the plain battery

## Fresh-session checks

- The emulator servers are declared user-wide, so a `claude --print` from any directory loads
  them; name the tools in `--allowedTools`, or every check is BLOCKED with "no matching deferred
  tools".
- To check uncommitted core work, the servers' `uv run` start syncs and puts the pinned core back
  and both come up `CONNECTION_CLOSED`: export `UV_NO_SYNC=1` after
  `uv pip install -e ../scry-core` in each server, and print `scry_core.__file__` before and
  after.
- A probe suspect is judged with the whole task set at `--runs 15`: `scry_core.probe` refuses a
  partial task directory (every tool needs a task, and one CANNOT task).

## Linux

A repository's battery runs in a Linux container (the `ghcr.io/astral-sh/uv` bookworm image)
before any GitHub run: clone inside the container, copy scry-core beside it, rewrite its URL with
`git config --global url."file://<copy>".insteadOf https://github.com/scry-mcp/scry-core`, then run
as a non-root user. On colima only the home is shared, so feed a script on stdin; root reads a
mode-0 file, which breaks the unreadable-file tests; Debian ships an older nasm and `lua5.4` with
no `lua`, so install what the suites look up with `shutil.which`.

## Windows

Over ssh `uv` cannot read its interpreter and MAME cannot open a window (only headless DOSBox-X
runs there). While scry-core is private the host resolves it from a mirror, which answers
`not our ref` for a commit no bundle carried: run `bundle.sh` before a run, so the clones carry the
core tag the servers pin. Windows runs the batteries with `--no-cov`, because the macOS-only cases
it skips keep it under the floor.
