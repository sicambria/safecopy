# safecopy

Copy a directory tree to a target with **silent-corruption detection and automatic resume**.
Built for machines with suspect RAM, flaky USB/SATA paths, and dying disks.

How it works:

- Regular files are hashed during streaming, independently re-read before
  publication, then checked again in a final pass.
- CLI runs a target preflight before copying user files; its probes write
  temporary data.
- GUI Start begins copy/resume after source scanning, without preflight. Use
  **Check target health** to run GUI health checks explicitly.

Stdlib only. Linux-first. CLI (`safe_copy.py`) + Tk GUI (`safe_copy_gui.py`).

## Get the code

```bash
git clone https://github.com/sicambria/safecopy.git
cd safecopy
python3 update_hashes.py --check  # expect all OK before use
```

See [Requirements](#requirements-and-limits). License: GPL-3.0, see
`LICENSE`. Contributions: read `AGENTS.md` first (hash workflow is mandatory).

## Resume, skip, conflicts

Resume is automatic in CLI and GUI; rerun the same command after interruption.

Matching files are skipped:

- Existing regular files are compared by full content hash and skipped when
  they match, regardless of timestamps.
- Unrelated existing files, symlinks, and directories are never replaced:
  content/type conflicts fail the run and preserve destination data.
- Identical symlinks are kept. Resolve conflicts manually or choose a new
  destination.
- Existing matching regular-file mode/mtime are left unchanged.

Interrupted publication can be repaired:

- A regular destination file left by interrupted publication is reclaimed and
  repaired automatically only when a durable `pending` marker in its resume
  directory matches the destination inode, source path, source content hash,
  and hash algorithm.
- Recovery checks saved bytes and publishes only fully verified content;
  invalid bytes are retained separately.
- Missing/damaged markers, changed source content, replaced destination
  inodes, and type conflicts never authorize replacement.
- Completed publication clears the marker. Older runs without markers cannot
  authorize recovery of an existing destination file.

Interrupted copies keep their unpublished data:

- A rerun verifies the entire saved prefix against source, then appends only
  missing bytes.
- Mismatched or oversized partials move to a unique
  `.safecopy-corrupt-<random>` file beside the destination; copying restarts
  from current source, even with `--retries 1`.
- The recovery path is logged. Recovery retains damaged bytes and needs space
  for a full fresh copy.
- Repeated corruption or unsafe resume entries still fail.
- Completed and resumed files still undergo independent verification and the
  final pass.

Logs and space estimates:

- Disk logs contain dated start/end summaries, errors, warnings, and important
  task information; routine file successes/skips/resumes are omitted.
- Preflight space estimates count missing bytes instead of already present data.

## Fault model

| Fault | Detected by | Reaction |
|---|---|---|
| Bit flip in RAM during copy | Stream-hash vs independent re-read (`h_copy != h_src`) | `UNSTABLE`, retry |
| Corrupting disk / USB path / target flash | Tmp-file re-read (`h_src != h_dst`), final full-tree re-read | Retry `CORRUPT` before publication; final mismatch fails run |
| Source file changing mid-copy | Same `h_copy != h_src` check | `UNSTABLE`, retry |
| Dying / read-only / full target | `target_health.assess` preflight + write+verify probe | CLI aborts before copy; GUI health check reports failure |
| Unstable dev machine (this repo) | `update_hashes.py --check` double-read | `UNSTABLE` vs `CORRUPT` distinction |

Tags:

- `UNSTABLE`: streaming and re-read results disagree, or source metadata
  changed. A changing source or RAM/I/O fault can cause it.
- `CORRUPT`: source and temporary-file re-read hashes disagree; it does not
  identify which component failed. Investigate source activity, RAM, and
  storage before trusting a retry.
- `FAIL`: also covers ordinary permission and I/O errors.

Know the limits (no silent over-promising):

- Verification proves DST equals what SRC reads returned, not that SRC equals
  the original truth. A disk returning the *same* wrong bytes on every read
  (cold bit-rot, stuck fault) copies "successfully" — all hashes agree.
- Retries are finite (`--retries`, default 3): persistent faults end as
  reported `FAIL` (exit 1), never as silent acceptance — there is no
  parity/redundancy to rebuild truly lost bytes.
- A live tree is not an atomic snapshot. Detected additions, removals,
  renames, and type changes fail the run; changes after an entry's final
  check remain possible. Quiesce applications or copy a filesystem snapshot
  for a consistent backup.
- A final mismatch is reported as failure; only per-file copy attempts are
  retried.
- Logs are task/error records, not per-file hash manifests. Matching
  destination files are rehashed on every run; cross-run drift auditing needs
  a separately maintained known-good manifest.

## Usage

```bash
# basic copy
python3 safe_copy.py SRC DST

# home backup (valuable files first, caches later), system state bundle, or both
python3 safe_copy.py DST --home
python3 safe_copy.py DST --system
python3 safe_copy.py DST --home --system

# preflight only / skip preflight
python3 safe_copy.py DST --health-only
python3 safe_copy.py SRC DST --skip-health
# tuning: retries, buffer MB, parallel workers, hash algo (default blake2b-256)
python3 safe_copy.py SRC DST --retries 5 --chunk-mb 16 --workers 8
python3 safe_copy.py SRC DST --hash sha256   # algo recorded in log header
python3 safe_copy.py SRC DST --verify-mb 16  # health write+verify size in MB
python3 safe_copy.py DST --health-only --verify-mb 0  # skip write+verify probe

# log control (default: DST/safe_copy-TIMESTAMP.log, written live)
python3 safe_copy.py SRC DST --no-log
python3 safe_copy.py SRC DST --log /path/to/run.log

# GUI
python3 safe_copy_gui.py
```

### GUI layout

- Fits available screen bounds, including 1200×675. Controls reflow and
  content scrolls when height is constrained; primary actions stay visible.
- Bottom bar shows version 0.9 and the GUI script's last modification date
  and time in the local timezone.
- Compact spacing keeps activity visible on smaller screens; the footer
  always remains visible.

### Backup selectors

- Choose Files, System configuration only, or Files + system configuration.
  System-only needs no source and includes the existing LUKS-header backup.
- Start / resume begins without a health check.
- Backup mode, Source context and Copy pass selectors show the selected
  choice's impact beside each control. Help… (or F1 on a selector) explains
  every choice with examples.
- For offline trees choose system for `/mnt/disk`, home for
  `/mnt/disk/home/alice`; auto treats both as folder. Context controls file
  priorities; system configuration always describes the running computer.

### Dashboard

- Fixed positions for phase, current item, speed, remaining time, active
  elapsed time, bytes written, progress bars, and counters.
- Long paths scroll horizontally instead of wrapping or resizing other
  controls. Current item follows the filename at the right end;
  selecting/scanning an unchanged path is preserved across progress updates.
- **Copy path** copies its full absolute value. Source/destination paths
  remain selectable while locked. Capacity and log paths are also selectable
  single-line fields.
- **Open destination** and **Open log** use the desktop application through
  optional `xdg-open`; opener errors appear in activity.

### Task controls

- `Ctrl+Enter` starts/resumes, `Ctrl+P` pauses/resumes, `Esc` stops safely.
- Completion offers **Run again**, stopping offers **Resume copy**, and
  failed starts offer **Try again**.
- **Pause / Resume** suspends work at the next chunk or operation boundary.
- **Stop safely** retains completed files and saved partials; Start / resume
  continues them. Closing during work requests a safe stop and waits before
  exiting.
- Paths and options are locked during a task; health checks and copies cannot
  run simultaneously.
- Waiting phases animate without claiming byte progress. Disk log
  finalization runs in the background with an explicit status; closing waits
  for that final step.

### Progress and ETA

Shows current phase/path, overall and current-pass bars, files processed,
verified/already-present/resumed counts, retries, failures, bytes written,
current-pass throughput, average write throughput, active elapsed time, and
approximate ETA including final file reads.

- Durations use days, hours, minutes, and seconds (for example
  `2d 3h 4m 5s`). Time waiting for pause acknowledgment still counts; actual
  paused time is excluded.
- ETA measures copy/fsync, saved-prefix checks, source reads, and
  destination reads separately. It waits for the required throughput samples
  and becomes unknown during retries. Retries and changing device speeds can
  change estimates.
- Scans and metadata work show an unknown ETA; stalled I/O shows a waiting
  message. Progress reaches 100% only when all passes and log finalization
  finish, including runs that report failures.

### Health checks

- Show source-space scanning, mount/free-space checks, writable probe,
  write/fsync, two independent reads, and SMART status.
- Probe ETA is shown when measurable; scan and total health ETA are unknown.
  SMART displays its 20-second timeout countdown, which is an upper bound
  rather than an estimate.
- Results appear as each check finishes. Health Stop cancels at the next safe
  boundary and cleans up probes; an active SMART process is killed and reaped.

Threading limits:

- An in-flight kernel read/write/fsync cannot be interrupted safely by these
  thread controls. The window stays responsive while pause/stop waits.
- Optional system-state commands retain their existing timeouts (up to 120
  seconds); pause/stop is checked between commands and during file
  verification.
- Scanning, system collection, copying, verification, restore availability
  checks and health checks run in background threads.

### Activity log

- Timestamps, error highlighting, horizontal/vertical scrollbars, optional
  automatic scrolling, clipboard copy, and save to a new log path.
- The pane retains the latest 5,000 lines to bound memory use; exports
  contain those visible lines.
- Automatic disk logs retain task summaries and diagnostics. Copy logs remain
  on destination; their path is shown in the window. Automatic disk logs omit
  routine per-file successes, skips, resumes, and successful system-item rows.
- Start/end summaries and retained diagnostics carry full local dates/times
  with UTC offsets. Summary counts include already-present/resumed files.
- Target free/total capacity is read in a background thread when the target
  changes and every 60 seconds, including while copying; the display shows its
  last update time. An unavailable capacity check does not block the window.

### Safety rails

- DST inside SRC is refused (would recurse forever); an existing
  non-directory DST is refused.
- Symlinks are replicated, never followed.
- Copy is via verified temporary data, `fsync`, and atomic publication
  without replacement, so DST never holds a half-file.
- `--log` inside SRC is excluded from the copy set.
- Logs must use a new path: existing files, symlinks, and hardlink aliases
  are refused without truncation. Log creation failure aborts the run.
- Log paths overlapping copied destination entries are also refused;
  symlinks pointing to a log are still replicated.

### Copy engine

- Inline-hash streaming plus independent re-reads; `POSIX_FADV_DONTNEED`
  requests cache eviction where available. This is best-effort and cannot
  guarantee physical-device reads or bypass drive caches.
- Destination parents are opened component by component with `O_NOFOLLOW`;
  creation and publication use pinned directory descriptors.
- Source/destination paths containing symlink parents are refused; select
  their real paths instead.
- DST may be an ancestor of SRC only when mapped output paths do not overlap
  SRC; source-overwriting mappings and discovered destination mount aliases
  are refused.
- Leaf source symlinks are replicated, including links to directories.
  Ordinary file, directory, and link operations never traverse destination
  symlinks.
- This does not sandbox a hostile owner who can move already-open
  directories or change mount topology during a run.
- `--workers N` (default 4, 1..32) thread pool, lock-guarded logging.

## Exit codes and log tags

| Exit | Meaning |
|---|---|
| `0` | All verified |
| `1` | One or more failures |
| `130` | Interrupted (partial copy kept, re-run to complete) |

Log (live-flushed) tags: `HEALTH`, `SYSSTATE`, `OK <rel> <hash>`,
`RECOVERED`, `CORRUPT`, `UNSTABLE`, `IOERROR`, `FINAL-MISMATCH` (incl.
link-target and dir-type changes), `FINAL-MISSING-DIR`, `FINAL-ERROR`,
`LINK-FAIL`, `MKDIR-FAIL`, `WALK-FAIL`, `STALE-SCAN`, `SKIP-SPECIAL`,
`SKIP-LOG`, `UTIME-WARN`, `CHMOD-WARN`, `DONE`.

## Target health (`target_health.py`)

Runs before CLI copies, or on GUI **Check target health**:

- Mount/options lookup (refuses `ro` mounts).
- Free-space vs materialized file sizes (each hardlink needs its own copy).
- Probe write+fsync, write+verify with re-read hash (default 8 MB,
  `--verify-mb N`, `0` disables; catches a corrupting device/RAM path up
  front), best-effort `smartctl -H`.
- Probes use random, exclusively created private files.
- Health-only mode leaves a missing DST uncreated and probes its nearest
  existing ancestor.
- Preflight is a spot check, not full-media certification.

## System state (`system_state.py`)

`--system` writes `DST/system-state-<stamp>/`:

- Contents: apt selections/manual/sources, enabled units, crontab, uname,
  lsblk, `/etc` vitals, LUKS header backups (`.luks-header.img` mode 600 +
  `luksDump.txt`), plus `restore.sh` and `manifest.txt`.
- Every item is OK/SKIP/FAIL best-effort; a FAIL is reported, never fatal to
  the file copy. Failures count toward CLI exit status and GUI failure
  totals.
- Generation uses a private local staging directory; every artifact,
  including LUKS images, restore script, and manifest, passes verified
  copying and a final comparison into a new mode-700 bundle. Existing bundle
  paths are refused.
- Missing tools/items are `SKIP`; command, permission, and verification
  errors are `FAIL` (an absent user crontab is `SKIP`).

Authentication:

- GUI system backups request administrator authentication through
  polkit/pkexec; configured `SUDO_ASKPASS` or cached noninteractive sudo is
  used when pkexec is unavailable. A desktop polkit authentication agent is
  needed for the native prompt.
- CLI `--system` uses sudo with terminal authentication, or `sudo -n`
  without a terminal; `sudo -v` in the same terminal can authorize it first.
- Passwords are handled by sudo/polkit, never read or stored by safecopy.
- Authentication cancellation or missing support reports one clear failure;
  ordinary file copying remains unprivileged and can continue.

Elevation model:

- Only an isolated collector is elevated. It writes a new root-private
  snapshot under `/tmp`, then hands ownership to the requesting user. The
  unprivileged process verifies/copies that snapshot into destination and
  removes staging.
- The privileged helper never receives a destination path. Original user
  crontab and flatpak state retain that user's context; root's crontab is
  saved separately.
- Pause/stop checkpoints cross the helper boundary; current commands retain
  existing timeouts. Direct library `collect()` stays
  best-effort/unprivileged unless `elevate=True` is requested; CLI and GUI
  request elevation automatically.

Packages:

- New bundles include `packages.json` and original-install package evidence
  when available. `restore.sh` only directs users to selective package
  restore; it no longer replays dpkg selections or overwrites
  repositories/configuration. Old bundles remain readable as
  baseline-unknown inventories.
- System-state collection needs local staging space; it captures the running
  host, not an offline file source, and is not a full operating-system image.

## Priority copying and package restore

File priorities:

- Default file copying runs First then Later, verifying each separately.
  Caches and downloadable APT/Snap/Flatpak payloads are Later; trash, logs,
  temporary files, snapshots and unknown content remain First.
- GUI File priorities offers searchable categories, matching-path preview,
  custom subtree rules and persistent profiles.
- Use `--source-kind home|system|folder` for mounted/offline trees,
  `--profile FILE` to share GUI preferences, and `--pass first|later|all`
  to choose passes. Explicit `--exclude-junk` retains legacy exclusions;
  `--home` no longer implies skipping.
- Private JSON run reports record policy, completed passes and omissions.
- Profiles must be regular files, at most 1 MiB; symlinks and FIFOs are
  refused.
- Malformed inventories and truncated installer evidence report errors; local
  unpublished Snaps require original packages rather than store install
  commands.

Package restore:

- Offers search, filters, visible-row selection, copyable commands and an
  installation terminal using normal sudo prompts.
- Supports APT, Snap and Flatpak while preserving installation scopes and
  channel/branch choices.
- Unknown original-install baselines require explicit selection or an
  imported baseline.
- No automatic repository changes, package removals or configuration
  restoration.
- CLI example: `python3 restore_packages.py BUNDLE --list`, then
  `python3 restore_packages.py BUNDLE --include apt:vim:amd64` to print
  commands; add `--run` to execute after destination checks.

See the [researched file-priority catalog](docs/file-priorities/README.md) and
[selective restore guide](docs/file-priorities/restore.md) for defaults, exact
profiles, recovery exceptions, supported terminals and baseline formats.

## Self-integrity (hashes)

`SHA256SUMS` pins every source and doc file. It is maintained by
`update_hashes.py` and **must be regenerated after every update**:

```bash
python3 update_hashes.py          # rewrite SHA256SUMS
python3 update_hashes.py --check  # verify tree (run before developing)
sha256sum -c SHA256SUMS           # independent cross-check
```

- `--check` reads each file twice: two disagreeing reads report `UNSTABLE`
  (suspect this machine's RAM), a disagreeing hash reports `CORRUPT`
  (file changed on disk). See `AGENTS.md` for the mandatory workflow.

## Regression tests

`python3 test_safecopy.py` runs copy, resume, corruption, policy and restore tests.
Git never pushes hooks, so each clone installs the push gate once:

```bash
sh tools/install-hooks.sh  # pre-push: --check must pass, then full suite
```

- Headless run covers the AGENTS.md checklist. For GUI changes, run the full
  suite with real Tk windows under Xvfb:

```bash
SAFECOPY_TK_TESTS=1 xvfb-run -a -s '-screen 0 1200x675x24' python3 test_safecopy.py
```

- This opens dropdowns and exercises focus, wheel events, Help/F1, dialog
  results and layout. Without `SAFECOPY_TK_TESTS=1`, display tests are
  skipped. Explicitly enabling them without a working display fails.
- Fault-injection tests deliberately emit `UNSTABLE`/`CORRUPT`; the test
  summary must still report OK.
- Optional real-window layout checks:

```bash
xvfb-run -a -s '-screen 0 1200x675x24' env SAFECOPY_TK_TESTS=1 python3 -m unittest test_safecopy.GuiLayoutRegressions
```

These check that long paths, messages, and large counters do not move
controls, that paths remain copyable/scrollable, and that activity/footer
stay visible.

## Developing on faulty RAM

1. Run `python3 update_hashes.py --check` first. `UNSTABLE` -> stop, test the
   machine (memtest86+, reseat DIMMs, try ECC/one-stick), re-run until stable.
2. Run `python3 safe_copy.py DST --health-only` against the target before
   trusting any copy result.
3. `UNSTABLE`/`CORRUPT` retries in test output are signal, not noise: note
   which file and which tag in the bug report.

## Requirements and limits

Platform:

- Python 3.8+ on Linux (`O_NOFOLLOW`, directory-relative filesystem calls,
  `/proc/mounts`).
- Tk is required for GUI/headless GUI tests; `blkid`/`lsblk`,
  `cryptsetup`, and `smartctl` are optional system tools.
- Non-root system backups need sudo or polkit/pkexec (with an authentication
  agent for GUI prompts).

Preservation:

- Thread-pool CLI (`--workers N`, default 4; GUI single-threaded for UI
  progress).
- Ownership/xattrs/ACLs not preserved (mode+mtime only, best-effort;
  setuid/setgid bits are dropped when destination ownership differs from
  source).
- Dir modes intentionally not mirrored (dirs keep default modes so re-runs
  stay writable; file modes best-effort).
- Symlinks replicated, never followed, and dst escapes via planted links
  refused.
- Hardlinks materialized (each link copied as a separate file, `du()` counts
  the inode once by default; preflight uses materialized sizes).

Copy state:

- Private mode-700 `.safecopy-resume-<SHA256 of filename>` directories
  beside destination files, with a `data` file initially mode 600 and a
  durable `pending` marker written before publication. These names are
  reserved for resume state.
- Retained `.safecopy-corrupt-*` files are left for manual
  inspection/removal.
- Linux `flock` prevents simultaneous writers; an active writer causes a
  reported failure rather than a second copy.
- Filesystems must support private directories, locking, and atomic
  publication (`renameat2(RENAME_NOREPLACE)`, or exclusive hardlink
  publication as fallback).
- Health probes use exclusive random `.safecopy-*` names and remove only
  their own files. Old random temporary files from earlier versions cannot
  be resumed and are left untouched.

## License

GPL-3.0-only, see `LICENSE`.
