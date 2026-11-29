---
paths:
  - "scripts/windows/**"
---

# The Windows run scripts

The host they drive (the run root, its ssh and `uv` traps, the scheduled task) is described in
the maintainers' own notes on that host; these are the scripts' own contract.

- The recipe, from `scripts/windows/` in scry-core, with `SCRY_WIN_SSH` (user@host) and `SCRY_WIN_ROOT` (the run root) set: `bundle.sh` copies main and tags of the three repos as bundles, with the `sync.sh` of the scry-core `main` it carries, and runs that `sync.sh` to bring the mirrors and clones to them (git only, fine over ssh); a sync that could not bring a repository fails it; `push-tree.sh <repo>` copies a working tree under test over its clone (sync resets the clones); `run-task.sh <step> <secs>` registers the task, waits, confirms none is left and fetches `logs/<step>/`. `scry-run.sh` and `scry-run.cmd` live only on the host. A step is sourced with `$W`, `$step` and `$L` set; before each run it lists the `dosbox`, `mame` and `python` processes, and never starts one over ssh.
- `scripts/windows/msys.sh` runs the bash script on its stdin in the host's MSYS2 login shell;
  `bundle.sh` calls it, so its interface stays `SCRY_WIN_SSH` (user@host) and `MSYSTEM=UCRT64`.
- `scripts/windows/launch.ps1 -Step <step> -Seconds <n>` runs on the host beside the run root:
  it registers `scry-<step>` as an interactive task, waits for `logs\<step>.done` within the
  bound, unregisters it, prints `DONE` or `TIMEOUT` on the first line and the step's log after
  it, and clears the marker before the run. `run-task.sh` parses that first word, so neither the
  names nor the two words may change.
- `scripts/windows/display_scale.py read|set <pct>` sets the primary display's scale through the undocumented `DisplayConfigSetDeviceInfo` (types -3 get, -4 set; `read` matches the registry's `AppliedDPI`). A step that changes it restores the scale the host had in a trap and reads it back afterwards.
