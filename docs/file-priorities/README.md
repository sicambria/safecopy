# Ubuntu/Linux backup priorities

Research checked 2026-12-16. Defaults prioritize recovery of unique data, not a
bootable disk image. Default **all** copies First, verifies it, then copies and
verifies Later. Nothing is deleted to save space. **Skip** requires a user choice.

Use [catalog.md](catalog.md) to understand each category and its exceptions.
Use [restore.md](restore.md) for software reconstruction and baseline evidence.
The executable rule catalog is `copy_policy.CATEGORIES`; documentation includes
additional paths that require explicit custom rules instead of automatic guesses.

## Configure

GUI: **File priorities…**, search categories, select rows, choose First/Later/Skip,
preview matching paths, then **Save preferences**. Preferences live in
`$XDG_CONFIG_HOME/safecopy/copy-profile.json`, defaulting to
`~/.config/safecopy/copy-profile.json`. Import/export shares settings with CLI.
GUI refuses malformed saved preferences until repaired in the editor.

CLI defaults to built-in categories; use `--profile FILE` to use saved GUI choices.
`--pass first` copies valuable files only; `--pass later` copies deferred files
only; `--pass all` runs both. To copy content previously marked Skip, change its
category/rule to Later and run Later. Existing destination content is verified,
never removed merely because a rule changed.

```json
{
  "version": 1,
  "categories": {"user-cache": "later", "trash": "first"},
  "rules": [
    {"path": "projects/app/build", "action": "later"},
    {"path": "Downloads/old-images", "action": "skip"},
    {"path": ".cache/irreplaceable", "action": "first"}
  ]
}
```

Unspecified categories use built-in defaults. Custom paths are relative to source,
match a subtree, and may use component wildcards (`*`, `?`, `[...]`). More-specific
custom rules win; custom rules precede category rules. A Skip parent prunes the
whole subtree, including child exceptions. First exceptions under Later parents
remain reachable in First. Runtime omissions and explicit legacy exclusions
cannot be overridden by custom rules. Rules must not contain absolute paths or
`.`/`..` components.

Select source context explicitly for offline trees:

```sh
python3 safe_copy.py /mnt/old-home /media/backup/home --source-kind home --pass all
python3 safe_copy.py /mnt/old-root /media/backup/root --source-kind system --pass first
python3 safe_copy.py SRC DST --profile ~/.config/safecopy/copy-profile.json --pass later
```

`auto` recognizes actual `/` and current home; other paths are ordinary folders.
System context recognizes conventional `/home/*` and `/root` layouts inside the
source. Back up nonstandard home locations separately using home context, or add
explicit rules. Host XDG cache overrides are used only for the actual current
home, never guessed for offline users. Source-relative custom rules handle other
cache locations. An ordinary folder does not receive broad `/var` or home rules.

## Safety and completeness

Linux-root context omits runtime `/proc`, `/sys`, `/dev`, `/run` trees. Other
mounts remain eligible, including a separate home filesystem. Symlinks are copied
as links and never followed. Existing destination-inside-source refusal remains:
copy a mounted old root to an external sibling destination; copying live `/` to
its own descendant is refused. This tool does not produce a bootable system image.

Only selected-pass content is scanned for the initial space estimate and stale
scan checks. First verification finishes before Later scanning starts. Later
traverses First ancestors to locate deferred content. GUI target health remains
an explicit action; Later checks free space automatically. CLI retains its health
preflight and `--skip-health` override. Estimates cannot reserve space against
other writers and do not include an exact system-bundle staging estimate.

First-pass failures prevent Later. Destination exhaustion/read-only/disappearance
stops copying; ordinary conflicts are reported without deleting them. Pause/stop
retain resume data. Re-running verifies source, saved prefixes and destination;
run reports never authorize bypassing integrity checks.

Private `safe_copy-*-started.json`, per-pass JSON and result JSON record policy,
completed passes, explicit legacy exclusions and runtime omissions. A started
report without a result indicates interruption or failure, not success. Reports
list rules, not an exhaustive skipped-file inventory: excluded trees are not
scanned just to count them. “Selected passes verified” is not a claim that skipped
content was saved. Progress/ETA is per pass; Later totals become known later.

**Copy order cannot prove recoverability.** An old repository, private server or
store revision may disappear; a cache may be its last surviving copy. Default
Later preserves it in the same run. Choose Skip only after reviewing recovery
requirements. Stop applications or use filesystem snapshots for consistent
SQLite databases, mail, VM disks and other actively changing data.
