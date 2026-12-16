#!/usr/bin/env python3
"""Maintain and verify SHA256SUMS for safecopy sources and docs.

Stdlib only. Two modes:

  python3 update_hashes.py          regenerate SHA256SUMS (run after EVERY code/doc update)
  python3 update_hashes.py --check  verify tree against SHA256SUMS

Faulty-RAM aware: every file is read TWICE. If the two reads disagree the
file is reported UNSTABLE (suspected RAM / I/O-path fault) instead of
CORRUPT (on-disk content differs from recorded hash). UNSTABLE means
re-run the check / test the machine before trusting any result.

Exit codes: 0 = all OK, 1 = CORRUPT/MISSING, 2 = UNSTABLE (possible RAM fault).
"""
import argparse
import hashlib
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SUMS = os.path.join(HERE, "SHA256SUMS")

TRACKED = [
    "safe_copy.py",
    "safe_copy_gui.py",
    "copy_policy.py",
    "policy_gui.py",
    "restore_packages.py",
    "restore_gui.py",
    "test_features.py",
    "docs/file-priorities/README.md",
    "docs/file-priorities/catalog.md",
    "docs/file-priorities/restore.md",
    "system_state.py",
    "target_health.py",
    "update_hashes.py",
    "test_safecopy.py",
    "README.md",
    "AGENTS.md",
    "CHANGELOG.md",
    ".gitignore",
    "LICENSE",
    "tools/install-hooks.sh",
    "tools/pre-push",
]

CHUNK = 1024 * 1024


def _sha_once(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(CHUNK):
            h.update(b)
        advise = getattr(os, "posix_fadvise", None)
        if advise is not None:
            try:
                advise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass
    return h.hexdigest()


def sha_twice(path):
    """Return (hexdigest, stable). stable=False means two back-to-back reads
    disagreed -> the storage/RAM path itself is unreliable right now."""
    h1 = _sha_once(path)
    h2 = _sha_once(path)
    return h1, h1 == h2


def cmd_write():
    lines = []
    for name in TRACKED:
        p = os.path.join(HERE, name)
        if not os.path.isfile(p):
            print(f"MISSING {name}: tracked file not found, refusing to write sums")
            return 1
        try:
            h, stable = sha_twice(p)
        except OSError as e:
            print(f"ERROR {name}: {e}")
            return 1
        if not stable:
            print(f"UNSTABLE {name}: two reads disagree (possible RAM fault), "
                  f"SHA256SUMS left untouched - fix the machine, then re-run")
            return 2
        lines.append(f"{h}  {name}\n")
    try:
        fd, tmp = tempfile.mkstemp(prefix=".SHA256SUMS-", dir=HERE)
    except OSError as e:
        print(f"ERROR creating SHA256SUMS temp: {e}")
        return 1
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        want = hashlib.sha256("".join(lines).encode()).hexdigest()
        first, second = _sha_once(tmp), _sha_once(tmp)
        if first != second:
            print("UNSTABLE SHA256SUMS temp: independent re-reads disagree; old manifest kept")
            return 2
        if first != want:
            print("CORRUPT SHA256SUMS temp: written contents disagree; old manifest kept")
            return 1
        os.replace(tmp, SUMS)
        fd = os.open(HERE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as e:
        print(f"ERROR writing SHA256SUMS: {e}")
        return 1
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    print(f"wrote {os.path.basename(SUMS)} ({len(lines)} files)")
    return 0


def cmd_check():
    if not os.path.isfile(SUMS):
        print(f"MISSING {os.path.basename(SUMS)}: run `python3 update_hashes.py` first")
        return 1
    recorded = {}
    try:
        with open(SUMS) as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                parts = line.split()
                if (len(parts) != 2 or len(parts[0]) != 64 or
                        any(c not in "0123456789abcdef" for c in parts[0]) or
                        parts[1] in recorded):
                    print(f"INVALID SHA256SUMS line {number}")
                    return 1
                recorded[parts[1]] = parts[0]
    except (OSError, UnicodeError) as e:
        print(f"ERROR reading SHA256SUMS: {e}")
        return 1
    saw_unstable = saw_bad = False
    for name in TRACKED:
        p = os.path.join(HERE, name)
        want = recorded.get(name)
        if want is None:
            print(f"MISSING-SUM {name}: no recorded hash")
            saw_bad = True
            continue
        if not os.path.isfile(p):
            print(f"MISSING {name}: file gone")
            saw_bad = True
            continue
        try:
            h, stable = sha_twice(p)
        except OSError as e:
            print(f"ERROR {name}: {e}")
            saw_bad = True
            continue
        if not stable:
            print(f"UNSTABLE {name}: two reads disagree (possible RAM fault) - "
                  f"do not trust this machine, re-test before developing")
            saw_unstable = True
        elif h != want:
            print(f"CORRUPT {name}: on-disk hash {h[:12]} != recorded {want[:12]}")
            saw_bad = True
        else:
            print(f"OK {name} {h[:12]}")
    extra = [k for k in recorded if k not in TRACKED]
    for name in extra:
        print(f"STALE-SUM {name}: recorded but no longer tracked")
        saw_bad = True
    rc = 2 if saw_unstable else (1 if saw_bad else 0)
    print("self-check: " + ("OK" if rc == 0 else
                            "UNSTABLE (RAM suspected)" if rc == 2 else "FAILED"))
    return rc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        sys.exit(cmd_check())
    sys.exit(cmd_write())


if __name__ == "__main__":
    main()
