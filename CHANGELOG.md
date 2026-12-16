# Changelog — safecopy

Format: error -> fix (files). Newest first.

## Unreleased

- Published publicly at `https://github.com/sicambria/safecopy` (public repo,
  `main` tracks `origin/main`). README clone URL points at it.
- README reformatted -> dense paragraphs split into headed subsections
  (GUI layout/selectors/dashboard/controls/progress/health/activity,
  resume/skip/conflicts, limits, preservation/state lists); exit codes as a
  table; duplicate requirements/test paragraphs consolidated. No content or
  behavior change. (`README.md`)
- Push gate for contributors -> `tools/pre-push` (self-check, then full
  suite) plus `tools/install-hooks.sh`; README documents one-time install.
  (`.git/hooks/pre-push` itself is local-only and never pushed.)
  (`tools/pre-push`, `tools/install-hooks.sh`, `README.md`,
  `update_hashes.py`)
- Public publish prep -> standalone repo layout; `.gitignore` covers
  bytecode, venvs, test caches, editor cruft, logs, and local notes;
  removed personal `wd.txt` mount-path note; added `LICENSE` (GPL-3.0) and
  tracked it in `update_hashes.py`; README gains clone/requirements/license
  section. (`README.md`, `.gitignore`, `update_hashes.py`, `LICENSE`)
- Dropdown regression checks sent events to hidden windows -> open real Tk
  popdowns before focus/wheel events, exercise every choice and Help/F1, and
  verify removing widget guards reproduces the reported AttributeError.
  Require Xvfb GUI checks for GUI changes; explicit display-test requests fail
  on unavailable displays (`test_safecopy.py`, `AGENTS.md`, `README.md`).
- Privileged helper EOF/invalid UTF-8 could deadlock while stdin stayed open ->
  close stdin at stdout EOF and decode protocol text safely; add subprocess
  timeout regressions. Add cancellation checkpoints to system-tree rechecks
  (`system_state.py`, `test_safecopy.py`).
- Profile FIFOs could hang startup; oversized/deep JSON and malformed Snap
  metadata escaped validation -> bound regular-file profile reads, normalize
  parser recursion errors, validate bounded Snap metadata, and retain errors
  for truncated/invalid gzip installer evidence (`copy_policy.py`,
  `restore_packages.py`, `test_features.py`, `README.md`).
- Restore accepted unavailable Snap channels and generated store commands for
  unpublished local Snaps -> reject both. Terminal input EOF/interrupt now
  records cancellation; malformed receipts no longer stop dialog polling.
  Fall back to regular vendor OS-release metadata when /etc/os-release is a
  symlink (`restore_packages.py`, `restore_gui.py`, `test_features.py`,
  `test_safecopy.py`).
- Preflight I/O errors, non-UTF-8 filenames and background decoding failures
  could escape error reporting -> report CLI failure cleanly, escape filenames
  in UTF-8 logs, preserve undecodable mount paths, and handle SMART/desktop/
  space-query decoding failures. Missing capture output directories now FAIL
  instead of reporting missing tools (`safe_copy.py`, `safe_copy_gui.py`,
  `target_health.py`, `system_state.py`, `test_safecopy.py`).

- GUI choices lacked context and focus on Tk internal popdowns raised AttributeError ->
  enlarge and label selectors; add live impact descriptions and Help/F1 examples;
  ignore non-widget focus/wheel events (`safe_copy_gui.py`, `README.md`).

- Single-pass copies delayed unique files behind caches and package payloads ->
  share path-scoped First/Later/Skip policy across CLI/GUI, space estimates,
  verification, stale scans and metadata handling. Verify First before Later;
  retain successful First when Later cannot fit. Add profiles, source contexts,
  custom subtree rules, private pass reports, and fatal-destination stop handling
  (`copy_policy.py`, `policy_gui.py`, `safe_copy.py`, `safe_copy_gui.py`).
- Restore replayed all dpkg selections and old repositories -> capture structured
  APT/Snap/Flatpak inventories and baseline evidence; offer searchable/selectable
  restore, copyable install-only commands and an unprivileged terminal runner
  with normal sudo prompts. Preserve scopes/channels; reject malformed identities,
  mismatched remotes, unavailable packages and unapproved classic/devmode Snaps.
  New restore.sh is guidance only; legacy inventories remain readable
  (`restore_packages.py`, `restore_gui.py`, `system_state.py`).
- Documented researched Ubuntu/Linux file priorities, reconstruction prerequisites,
  protected data and category exceptions under `docs/file-priorities/`; update CLI
  and GUI docs. Extend hash tracking to new modules/docs and add pass-order,
  omission, space, selection, inventory and terminal-failure regressions
  (`README.md`, `update_hashes.py`, `test_features.py`, `test_safecopy.py`).
- Small screens and enlarged fonts could hide actions -> keep actions fixed,
  reflow buttons, scroll constrained content, clamp dialogs, and re-clamp windows
  when screen dimensions change. Cancel window callbacks on destruction
  (`safe_copy_gui.py`, `policy_gui.py`, `restore_gui.py`, `test_safecopy.py`).

- GUI required a source for system-only backups and collapsed activity on
  1200×675 screens -> allow destination-only system collection and scroll
  constrained content. Test collection success/failure without file workers
  and screen geometry (`safe_copy_gui.py`, `test_safecopy.py`, `README.md`).

- Crash-damaged published destinations could only fail -> persist a publication
  marker before exposing each file. Reclaim a mismatched regular destination
  only when its inode, source path/content, and hash algorithm match that marker;
  resume/restart and verify before republication. Clear markers on completion;
  preserve unrelated conflicts. Cover CLI/GUI, stale/damaged/link markers,
  changed sources/inodes, hardlink fallback, and read-only truncated recovery.
  (`safe_copy.py`, `test_safecopy.py`, `README.md`, `AGENTS.md`)

- Crash-damaged or oversized resume data blocked subsequent runs -> retain
  invalid data in a unique `.safecopy-corrupt-*` file and restart from source
  without consuming a retry. Limit recovery to once per file invocation;
  unsafe entries and existing destination conflicts still fail. Added CLI/GUI
  recovery and archival/repeated-corruption fault regressions.
  (`safe_copy.py`, `test_safecopy.py`, `README.md`, `AGENTS.md`)

- Dynamic labels wrapped and moved controls -> fixed dashboard slots, separate
  metric cards/counters, selectable horizontally scrolling full paths, and
  stable capacity/log rows. Preserve path scrolling until the item changes;
  use compact spacing on smaller screens and reserve footer space.
- Ambiguous progress/actions -> animate unknown passes, show final speed and
  counts, offer Resume copy / Run again / Try again, count terminal failures,
  add keyboard shortcuts, Copy path, and desktop destination/log opening.
- End-log writes could block Tk -> finalize logs in a background thread, keep
  controls busy and window responsive, and wait safely when closing.
  Added usability, stalled-log, and opt-in real-window geometry regressions.
  (`safe_copy_gui.py`, `test_safecopy.py`, `README.md`)

- Routine per-file disk logging -> keep dated task starts/ends, errors,
  warnings, recovery and important task information; omit successful file/link,
  skip/resume, and successful system-item rows. Keep aggregate resume counts.
- Mixed-throughput ETA -> estimate copy/fsync, prefix, source-read, and target-read
  time separately, reserve final verification, and show unknown while sampling
  or retrying. Format all GUI durations as days/hours/minutes/seconds. Health
  probe ETA now measures the current phase instead of blending read/write rates.
- Missing target capacity display -> background free/total refresh on target
  changes and every minute, with update timestamp and stale-result rejection.
- Permission failures in system backups -> native GUI authentication or terminal
  sudo for an isolated root collector, private snapshot ownership handoff, and
  unprivileged verified destination copying. Handle auth denial/cancellation,
  propagate pause/stop, preserve requesting-user crontab/flatpak context, and
  save root crontab separately. Crontab permission errors no longer count as absent.
  Added logging, duration, ETA, capacity, privilege protocol, handoff and cleanup
  regressions; privilege tests simulate elevation without accessing protected data.
  (`safe_copy.py`, `safe_copy_gui.py`, `system_state.py`, `target_health.py`,
  `test_safecopy.py`, `README.md`)

- GUI froze during scans/preflight and lacked copy controls -> background
  scanning, system-state collection, and health checks; cooperative Pause,
  Resume, Stop, and safe window close. Checkpoints cover copy/hash chunks,
  final verification, tree walks, and system-state command boundaries.
  Stop preserves partial copies, cleans health probes, and reaps SMART.
- File-only progress and premature ETA 0 -> throttled chunk progress,
  current phase/path/pass throughput, bytes written, skipped/resumed counts,
  active elapsed time, and approximate ETA reserving final file reads.
  Health emits live per-step results, probe ETA, and SMART timeout countdown;
  unknown/stalled phases remain explicit. Resizable screen-sized layout,
  scrollable activity/errors, follow toggle, clipboard and activity export.
  Added control, cancellation, ETA, responsiveness, and cleanup regressions.
  (`safe_copy_gui.py`, `safe_copy.py`, `target_health.py`, `system_state.py`,
  `test_safecopy.py`, `README.md`)

- GUI Start delayed copying with automatic target health checks -> remove
  preflight and its space scan from Start; retain explicit Check target health.
  (`safe_copy_gui.py`, `test_safecopy.py`, `README.md`)

- Reruns recopied and replaced existing files -> verify and skip matching
  files/links; report conflicts without replacing any destination entry.
  Interrupted copies retain locked private state, verify saved prefixes, and
  append missing bytes without truncation. Atomic no-replace publication also
  preserves entries created concurrently. Preflight counts missing bytes.
  Added interruption, conflict, race, locking, unsafe-state, and space regressions.
  (`safe_copy.py`, `safe_copy_gui.py`, `target_health.py`, `test_safecopy.py`,
  `README.md`, `AGENTS.md`)

- GUI bottom bar: show version 0.9 and GUI script modification date/time,
  including local timezone; unavailable file metadata displays `unknown`.
  (`safe_copy_gui.py`, `README.md`)

- Safety remediation + adversarial review (2026-12-15):
  - Source/log alias truncation and log/output collisions -> exclusively create
    logs; refuse existing paths and copied destination entries. Preserve links
    pointing to an excluded source log. Log creation failure aborts.
    (`safe_copy.py:open_log/main`, `safe_copy_gui.py:App.start`)
  - Broad temporary cleanup deleted user files/active runs -> exclusive random
    mode-600 temporary/probe files; only owner-operation cleanup, no stale sweep.
    Parent creation, file/link replacement, reads, and directory metadata use
    pinned no-follow directory descriptors. Links publish atomically.
    (`safe_copy.py`, `target_health.py`)
  - Directory links missing; absolute-link reruns refused; deleted/type-changed
    entries missed -> move directory links into non-traversed file entries,
    verify original copy inventory, compare tree membership, and check inode,
    size, mtime/ctime during final verification. Preserve ordinary ancestor DST;
    reject source-overwriting mappings and discovered destination mount aliases.
    (`safe_copy.py`, `safe_copy_gui.py`, `system_state.py`)
  - GUI errors absent from totals/final checks -> count mkdir/walk/link/scan/
    system errors, verify links, update final stats, capture Tk options before
    background execution. Preserve final error details and shared log tags.
    (`safe_copy_gui.py`)
  - Unverified system artifacts -> private local generation and verified copy
    plus final comparisons into fresh mode-700 bundles; refuse bundle reuse.
    Command/LUKS discovery failures report FAIL. Restore config copies retain
    numbered backups and stop on copy errors. (`system_state.py`)
  - Root/symlink mount lookup and hardlink capacity underestimate -> select
    actual resolved mount, size materialized files for preflight, retain inode-
    counting `du()` default. SMART tool errors remain inconclusive, distinct
    from failed health summaries. Reject known-full/read-only targets before
    probes. (`target_health.py`, CLI/GUI preflight)
  - Interruption queued all copies and used a Python-3.9-only shutdown option
    -> cancel queued futures, wait for active work, clean private temporaries,
    report exit 130 including early interruptions. (`safe_copy.py`)
  - Copying setuid/setgid files under changed ownership could grant unintended
    authority -> clear affected bits with CHMOD-WARN; verified data still succeeds.
    (`safe_copy.py:copy_verified`)
  - Hash manifest writes unverified; malformed/duplicate rows accepted ->
    strict parsing, atomic exclusive temporary writes, fsync and independent
    output verification. Old manifest survives pre-publication failures.
    (`update_hashes.py`)
  - Tests 17 -> 68: strengthen byte/link assertions; actually remove final-test
    empty directory; add corruption/recovery, I/O, metadata, concurrency,
    containment races, source mutation, CLI/GUI accounting, LUKS/SMART, hash
    failure and restore syntax regressions. Real host system-state smoke remains
    best-effort: inaccessible items report FAIL; no restore commands executed.
    (`test_safecopy.py`)
  - Correct fault attribution, cache/read guarantees, Linux requirements,
    live-tree limits, temporary ownership, staging, and log behavior docs.
    (`README.md`, `AGENTS.md`, `.gitignore`)
  Validation: 68 tests pass on Python 3.14; Python 3.8 syntax checked, runtime
  not installed. Injected UNSTABLE/CORRUPT/IOERROR expected in fault tests;
  no spontaneous instability observed. Hashes regenerated and independently checked.

- Audit 2026-12-15 (score 78 -> 94): fixed all found issues, +5 regression tests.
  - `--exclude-junk`/`--home` crashed -> set excludes.
    `junk` was a bool; `iter_tree(exclude=True)` evaluated `d not in True`
    -> `TypeError`. Now `HOME_EXCLUDES` set or `frozenset()`.
    (`safe_copy.py:main`)
  - Final pass blind to symlinks/empty dirs -> verified.
    `verify_pair` skipped every symlink, so a swapped link target copied
    "OK"; empty dirs never re-checked. Now links compare `readlink`
    targets (mismatch vs type-change), dirs get a FINAL-MISSING-DIR /
    dir-type-change pass in CLI and GUI.
    (`safe_copy.py:verify_pair/main`, `safe_copy_gui.py:worker`)
  - One fault reported twice -> single row.
    Failed copies and refused links were re-flagged by the final pass
    (symlink-vs-dir yielded 2 FAILs for 1 fault). `failed_srcs` /
    `failed_links` sets skip them in the final sweep (CLI); GUI tracks
    `failed_srcs` the same way.
    (`safe_copy.py:main`, `safe_copy_gui.py:worker`)
  - DST symlink escape unguarded -> refused.
    A planted link inside DST (`dst/sub -> /etc`) silently redirected file,
    link, and dir creation outside the target. New `_dst_escapes(path,
    root)` (realpath containment) enforced on dir creation, `copy_verified`
    (`root=` param), and `replicate_symlink` (`root=` param) in CLI and GUI;
    `mirror_dir_mtimes` skips dst links instead of utime-through.
    (`safe_copy.py:_dst_escapes/copy_verified/replicate_symlink/main`,
    `safe_copy_gui.py:worker`)
  - Worker crash killed the pool silently -> contained.
    Bare `ex.map` lambdas let an unexpected exception escape, skipping
    shutdown and the log tail. `_copy_one`/`_verify_one` never raise
    (error tuples), pool shutdown in `finally`; GUI per-file `try/except`.
    (`safe_copy.py:main`, `safe_copy_gui.py:worker`)
  - `update_hashes --check` lost UNSTABLE -> flags.
    `rc=1` on CORRUPT overwrote an earlier 2 (and vice versa), so a
    flapping machine could report plain FAILED. Now `saw_unstable` dominates
    (`2 if unstable else 1 if bad else 0`).
    (`update_hashes.py:cmd_check`)
  - Docs stale -> corrected.
    Fault-model table still named the removed pre-hash (`h_pre`);
    `--hash`/`--verify-mb` examples were fused on one line; requirements
    still claimed single-threaded CLI; dir modes now documented as
    intentionally unmirrored (re-run writability); new log tags
    (`FINAL-MISSING-DIR`, link/dir mismatch) listed.
    (`README.md`)
  - Parity gaps closed -> GUI matches CLI.
    Stale-scan compared counts only (same-count swaps missed) -> set
    compare; log header gains `retries/hash/workers`; created dirs fsynced;
    escape checks + dir final pass shared with backend.
    (`safe_copy_gui.py:worker/App.start`)
  - Robustness: `du` tolerates falsy `exclude`; SMART match is
    case-insensitive; phase-1 dir-escape prunes the subtree.
    (`target_health.py:du/smart_status`, `safe_copy.py:main`)
  Residual limits (documented, not bugs): no ground-truth baseline (uniform
  misread copies "OK"); pseudo-filesystems (`/proc`, `/sys`) on a `/` copy
  become loud per-file FAILs rather than skipped; ownership/xattrs/ACLs and
  dir modes not preserved; write+verify is a spot check, not full-media proof.

- Chisle audit dedup -> shared backend.
  GUI `worker` reimplemented copy/verify/mtime/symlink/prune (~150 lines)
  -> delegates to `backend.copy_verified` (+`on_retry` for UI errors),
  `verify_pair`, `mirror_dir_mtimes`, `replicate_symlink`, `iter_tree`;
  `copy_verified` returns verified hash so GUI `OK` log needs no extra
  re-read. `walk_files` + `sha256` alias + GUI `_safe_*` wrappers +
  `if True` + local imports removed; GUI `CHUNK` 4→16 MB to match CLI.
  (`safe_copy.py:iter_tree/verify_pair/mirror_dir_mtimes/copy_verified`,
  `safe_copy_gui.py:collect/worker`)
- Docs trimmed -> terse.
  Stale `98/100` score header, stale `4 MB` buffer comment, 5-line copy
  engine paragraph -> deleted/compressed.
  (`CHANGELOG.md`, `safe_copy_gui.py`, `README.md`)

- Optimized copy engine, same guarantees (plain Python, stdlib only):
  inline-hash streaming pass drops the pre-hash read (stream hash vs re-read
  keeps UNSTABLE detection); default hash blake2b-256 (`--hash sha256`
  available, algo in log header); `POSIX_FADV_DONTNEED` after hash reads so
  re-reads hit the device; `--workers N` (default 4, 1..32) thread pool for
  copy + final pass with `LOG_LOCK`/`PRINT_LOCK`-guarded output;
  `--chunk-mb` default 4→16. Measured 256 MB/8 files: 2.0 s (1 worker) vs
  0.6 s (4 workers). GUI worker adopts inline-hash + `file_hash` + fadvise
  (stays single-threaded: UI progress model). CLI/GUI `--verify-mb` and
  PID-suffixed tmp files predate this change and are kept as-is.
- README: documented verification limits (no ground-truth baseline,
  consistent-misread undetectable, finite retries end as loud FAIL,
  per-file success hashes GUI-log only).
- Fixed tmp/probe collisions -> PID-suffixed.
  Fixed `dst.tmp-corrupt-check` shared by concurrent runs (data mixed/
  clobbered) -> `dst.tmp-corrupt-check-<pid>` + best-effort sweep of
  stale `*.tmp-corrupt-check-*` on first attempt; same for GUI worker
  (now via `backend._tmp_for`/`_clean_stale_tmps`/`_safe_unlink`);
  `.health-probe`/`.health-verify` -> `.health-*-<pid>`.
  (`safe_copy.py:copy_verified`, `safe_copy_gui.py:worker`,
  `target_health.py:assess`)
- Health probe tunable -> `--verify-mb`.
  8 MB verify unbypassable except `--skip-health` (slow on tiny targets,
  none on huge) -> `--verify-mb N` (0 skips with SKIP status).
  (`safe_copy.py:main`, `target_health.py:assess`)
- GUI/CLI buffer parity -> 4 MB.
  GUI used 1 MB default while CLI defaulted 4 MB -> GUI sets
  `backend.CHUNK` to CLI default; GUI log now records full src/dst
  hashes on CORRUPT like CLI.
  (`safe_copy_gui.py`)
- Repo hygiene -> `.gitignore`.
  `__pycache__/`, `*.tmp-corrupt-check-*`, `.health-*`, logs,
  `system-state-*/` untracked noise -> ignored; tracked in SHA256SUMS.
  (`.gitignore`, `update_hashes.py:TRACKED`)
- No automated suite -> `test_safecopy.py`.
  Manual checklist only -> 12-test stdlib unittest (headless, incl. GUI
  `worker` without Tk) covering every AGENTS.md edge case.
  (`test_safecopy.py`, `README.md`)
- Hardlink space estimate clarified -> docs.
  Links materialized as separate files but `du` counts inode once
  (invariant) -> documented as lower-bound in README limits.
  (`README.md`)

## 2026-12-15 — corruption-safety audit + hash tooling

Added:

- `update_hashes.py` (new): maintains/verifies `SHA256SUMS`. Double-read
  per file: reads disagree -> `UNSTABLE` (RAM suspected), hash differs ->
  `CORRUPT`. Exit 0 OK / 1 corrupt-missing / 2 unstable.
- `SHA256SUMS` (new): pinned hashes for all sources + docs.
- `README.md`, `AGENTS.md`, `CHANGELOG.md` (new): fault model, mandatory
  hash-update workflow, this audit trail.

Fixed (audit of 2026-12-15, all verified with edge-case runs):

1. Symlink replication deleted user data -> refuse with FAIL.
   `replicate_symlink` called `shutil.rmtree(d)` when DST held a real
   directory and SRC held a symlink; same pattern inline in GUI `worker`.
   Now returns / reports `LINK-FAIL ... refusing to replace`, DST intact.
   (`safe_copy.py:replicate_symlink`, `safe_copy_gui.py:worker`)
2. Good data failed on metadata errors -> best-effort metadata.
   `os.utime`/`os.chmod` failures (setuid bits as non-root, read-only fs)
   sent verified bytes into retry/FAIL. Now logged as `UTIME-WARN` /
   `CHMOD-WARN`, copy succeeds. CLI + GUI worker.
   (`safe_copy.py:copy_verified`, `safe_copy_gui.py:worker`)
3. Failures lost their cause -> last error kept.
   `copy_verified` returned `(False, src)` with no detail. Now returns
   `(False, "src: last-error")` incl. attempt number; confirmed in T12 run.
   (`safe_copy.py:copy_verified`)
4. `os.replace` failure retried silently inside metadata block -> now its own
   guarded step with `IOERROR ... replace failed` + tmp cleanup. Same in GUI.
   (`safe_copy.py:copy_verified`, `safe_copy_gui.py:worker`)
5. `--log` inside SRC copied itself -> excluded.
   Growing log hashed as `UNSTABLE` then `FAIL`. `_is_log_file` (realpath)
   skips it in copy + final pass, counts `SKIP-LOG`.
   (`safe_copy.py:main`)
6. Final pass followed dst type-changes -> flagged.
   `sha256(d)` followed a dst symlink / read a dst dir. Now `islink(d)` or
   non-file `lexists(d)` reports `FINAL-MISMATCH (dst type changed)`. GUI too.
   (`safe_copy.py:main`, `safe_copy_gui.py:worker`)
7. Unhandled Ctrl-C left log open / traceback -> clean interrupt.
   Copy + final + mtime passes wrapped; `INTERRUPTED` logged, exit 130.
   (`safe_copy.py:main`)
8. `du` double-counted hardlinks -> inode-tracked.
   Two links to one inode summed twice, risking false no-space `FAIL`. Now
   `(st_dev, st_ino)` set; verified 1000 B not 2000 B for a linked pair.
   (`target_health.py:du`)
9. `system_state.collect` crashed on manifest/chmod errors -> best-effort.
   `restore.sh` chmod and `manifest.txt` write now guarded; manifest failure
   appends a `FAIL` entry instead of raising.
   (`system_state.py:collect`)
10. `_is_within` missed `OSError` -> catches `(ValueError, OSError)`.
    (`safe_copy.py:_is_within`)
11. GUI lacked CLI parity -> closed.
    Dir-mtime mirror pass added; stale-scan warn kept; unused `shutil`
    import removed.
    (`safe_copy_gui.py`)

Verified (all pass, 2026-12-15): basic tree incl. broken symlink / hardlink /
fifo-skip; DST-inside-SRC refused; symlink-vs-dir preserved + FAIL; log-in-SRC
excluded; setuid copy rc 0; `du` single-count; `system_state` smoke;
GUI headless worker; empty src `0/0`; DST-is-file refused; unreadable src
clean FAIL rc 1.
