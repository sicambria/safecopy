# AGENTS.md — safecopy contributor rules

Read this before touching code in this directory. The target deployment has
unreliable RAM and disks; the workflow below is mandatory, not advisory.

## Repo map

- `safe_copy.py` — CLI: verified copy (`copy_verified`), symlink replication,
  `_walk` with DST-pruning, final re-read pass, log handling.
- `safe_copy_gui.py` — Tk GUI: `collect` (pre-scan), `worker` (symlinks, copy,
  final pass, dir-mtime mirror, stale-scan warn), `App`.
- `target_health.py` — preflight: `mount_of`, hardlink-aware `du`, `assess`
  (space, writable probe, write+verify, SMART).
- `system_state.py` — `--system` bundle: `run`, `copy_tree`, `luks_devices`,
  `backup_luks`, `collect` (+ `restore.sh`, `manifest.txt`).
- `update_hashes.py` — maintains/verifies `SHA256SUMS` (double-read).
- `SHA256SUMS` — pinned hashes. Regenerate after EVERY change (below).
- `README.md` — user docs. `CHANGELOG.md` — audit trail.

## Mandatory workflow (every change)

1. **Self-check first:** `python3 update_hashes.py --check`.
   `UNSTABLE` = this machine flapping. Stop, re-run; if persistent, test RAM
   before trusting any edit or test result.
2. Make the smallest diff that fixes the problem. Stdlib only, no new deps.
3. `python3 -m py_compile safe_copy.py safe_copy_gui.py system_state.py target_health.py`
4. Run the edge-case checklist (below); note any `UNSTABLE`/`CORRUPT` output.
5. **Update hashes:** `python3 update_hashes.py`, then
   `python3 update_hashes.py --check` (expect all `OK`) and
   `sha256sum -c SHA256SUMS`.
6. Append to `CHANGELOG.md` under Unreleased (error, fix, files).

Never commit with a stale `SHA256SUMS` or a failing `--check`.

## Invariants (do not break)

- Symlinks never followed (`followlinks=False`, `islink` first). Copy via
  persistent temporary data + fsync + atomic no-replace publication. Existing
  destination entries preserved unless a durable pending-publication marker
  matches the regular destination inode, source path/content, and hash algorithm.
  Only that interrupted file may be reclaimed for verified repair. Matching
  content verified and skipped; matching pending publications cleaned up.
  Saved prefixes verified before append; mismatched/oversized partials retained
  separately before restarting once. Unsafe or repeatedly invalid partials FAIL.
  DST never holds a half-file.
- Never delete user data to force a copy: DST real dir vs symlink/file
  mismatch = reported `FAIL`, never `rmtree`.
- Metadata (utime/chmod) is best-effort: log `UTIME-WARN`/`CHMOD-WARN`, never
  fail verified data.
- `copy_verified` returns `(False, "src: last-error")` — keep the last error.
- DST-inside-SRC refused; defense-in-depth prune kept in `_walk`,
  `collect`, `worker` (with the dst-is-ancestor exemption).
- `--log` inside SRC excluded from copy and final pass.
- Final pass flags dst type-change (link/dir where a file is expected).
- `target_health.du` counts hardlinks once via `(st_dev, st_ino)`.
- `_is_within` catches `(ValueError, OSError)`.
- Keep CLI/GUI parity: symlink rule, best-effort metadata, inline-hash
  verify, final pass, dir-mtime mirror. Hash algo is a `HASH_ALGO` global in
  `safe_copy.py` (`new_hasher()`/`file_hash()`); logging is `LOG_LOCK`-guarded,
  stderr `PRINT_LOCK`-guarded — keep both, workers depend on them.

## Edge-case checklist (manual, must pass)

Basic tree (empty file, large binary, good+broken symlink, dir symlink,
hardlink, fifo skipped) rc 0; DST-inside-SRC refused; symlink-vs-existing-dir
kept with FAIL; `--log` in SRC not copied; setuid file copies rc 0; `du`
hardlink counted once; `system_state.collect` smoke (restore.sh+manifest);
GUI headless `worker` (links, empty dirs, mtime); empty src `0/0` rc 0;
DST-is-file refused; unreadable src clean FAIL with detail (rc 1, no crash);
`--health-only` rc 0.

Run the checklist and fault-injection regressions with
`python3 test_safecopy.py`. Tests use temporary directories and headless GUI
workers; injected `UNSTABLE`/`CORRUPT` tags are expected in fault tests.
For GUI changes also run
`SAFECOPY_TK_TESTS=1 xvfb-run -a -s '-screen 0 1200x675x24' python3 test_safecopy.py`.
This enables real dropdown focus/wheel, help, dialog and layout regressions;
a missing display must fail rather than silently skip these checks.

## Prose rules for docs

Terse, stdlib-exact terms. Update `README.md` only for user-visible behavior,
`CHANGELOG.md` for every fix. Hashes always via the script, never by hand.
