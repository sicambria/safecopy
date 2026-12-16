#!/usr/bin/env python3
"""System-state backup: apt selections, setup, /etc vitals, LUKS headers.

Writes DST/system-state-<stamp>/ + restore.sh. Best-effort per item:
OK / SKIP (absent item/tool) / FAIL. Stdlib only.
"""
import datetime, os, shutil, stat, subprocess, tempfile
import json, pwd, queue, sys, threading

ETC_VITALS = ["fstab", "crypttab", "hostname", "hosts", "timezone",
              "default/grub", "ssh/sshd_config", "netplan", "sudoers.d"]

def run(cmd, out, timeout=60):
    try:
        options = {"env": {**os.environ, "LC_ALL": "C"}}
        caller = os.environ.get("SUDO_UID", os.environ.get("PKEXEC_UID")) if os.geteuid() == 0 else None
        if caller and int(caller) != 0 and cmd[0] == "flatpak":
            user = pwd.getpwuid(int(caller))
            def as_user():
                os.initgroups(user.pw_name, user.pw_gid)
                os.setgid(user.pw_gid)
                os.setuid(user.pw_uid)
            options = dict(env={**os.environ, "HOME": user.pw_dir,
                           "USER": user.pw_name, "LOGNAME": user.pw_name, "LC_ALL": "C"})
            if sys.version_info >= (3, 9):
                options.update(user=user.pw_uid, group=user.pw_gid,
                               extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))
            elif threading.active_count() == 1:
                options["preexec_fn"] = as_user
            else:
                return "FAIL", "Capture user flatpak state through the isolated privileged helper"
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **options)
        except FileNotFoundError:
            return "SKIP", f"{cmd[0]} not installed"
        if r.returncode != 0:
            return ("SKIP" if cmd[0] == "crontab" and r.returncode == 1 and "no crontab" in (r.stderr or r.stdout).lower() else "FAIL"), f"{cmd[0]} exit {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}"
        with open(out, "w") as f:
            f.write(r.stdout)
        return "OK", os.path.basename(out)
    except Exception as e:
        return "FAIL", str(e)[:200]

def copy_tree(src, dst, checkpoint=None, progress=None):
    """Verified per-file publication, including top-level and directory links."""
    import safe_copy as backend
    options = {"checkpoint": checkpoint} if checkpoint else {}
    def check(path):
        if checkpoint:
            checkpoint()
        if progress:
            progress("System state / " + path)
    check(src)
    try:
        mode = backend.entry_mode(src)
    except FileNotFoundError:
        return "SKIP", "absent"
    except OSError as e:
        return "FAIL", str(e)
    try:
        if stat.S_ISLNK(mode):
            error = backend.replicate_symlink(src, dst)
            if error:
                return "FAIL", error
            kind, detail = backend.verify_pair(src, dst, **options)
            return ("OK", os.path.basename(src)) if kind == "ok" else ("FAIL", detail)
        if stat.S_ISREG(mode):
            ok, detail = backend.copy_verified(src, dst, 3, **options)
            if not ok:
                return "FAIL", detail
            kind, detail = backend.verify_pair(src, dst, **options)
            return ("OK", os.path.basename(src)) if kind == "ok" else ("FAIL", detail)
        if not stat.S_ISDIR(mode):
            return "SKIP", "special file"
        if backend.same_directory(src, dst) or backend._is_within(dst, src):
            return "FAIL", "destination is inside source"
        errors, pairs, directories = [], [], []
        def onerror(e):
            errors.append(str(e))
        for root, dirs, files in backend.iter_tree(src, dst=dst, onerror=onerror):
            check(root)
            target = os.path.join(dst, os.path.relpath(root, src))
            backend.protect_source(src, target)
            backend.make_dir(target)
            directories.append((root, target))
            for name in files:
                check(os.path.join(root, name))
                source, dest = os.path.join(root, name), os.path.join(target, name)
                backend.protect_source(src, dest)
                mode = backend.entry_mode(source)
                if stat.S_ISLNK(mode):
                    error = backend.replicate_symlink(source, dest, root=dst)
                    if error:
                        errors.append(error)
                elif stat.S_ISREG(mode):
                    ok, detail = backend.copy_verified(source, dest, 3, root=dst, **options)
                    if not ok:
                        errors.append(detail)
                else:
                    continue
                pairs.append((source, dest))
        fresh, fresh_dirs = set(), set()
        for root, dirs, files in backend.iter_tree(src, dst=dst, onerror=onerror):
            check(root)
            fresh_dirs.add(root)
            fresh_dirs.update(os.path.join(root, name) for name in dirs)
            for name in files:
                source = os.path.join(root, name)
                mode = backend.entry_mode(source)
                if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                    fresh.add(source)
        if fresh != {source for source, _ in pairs} or fresh_dirs != {source for source, _ in directories}:
            errors.append("STALE-SCAN source tree changed during copy")
        for source, dest in pairs:
            kind, detail = backend.verify_pair(source, dest, **options)
            if kind != "ok":
                errors.append(f"{source}: {kind} {detail}")
        for source, dest in directories:
            check(source)
            error = backend.verify_directory(source, dest)
            if error:
                errors.append(error)
        backend.mirror_dir_mtimes(src, dst, onerror=onerror, **options)
        return ("FAIL", "; ".join(errors)) if errors else ("OK", os.path.basename(src))
    except OSError as e:
        return "FAIL", str(e)


def luks_devices():
    errors = []
    if shutil.which("blkid"):
        try:
            r = subprocess.run(["blkid", "-t", "TYPE=crypto_LUKS", "-o", "device"],
                               capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                devices = [d for d in r.stdout.split() if d.startswith("/dev/")]
                if devices:
                    return devices
            else:
                errors.append(f"blkid exit {r.returncode}: {r.stderr.strip()[:160]}")
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(str(e))
    if shutil.which("lsblk"):
        try:
            r = subprocess.run(["lsblk", "-rno", "NAME,FSTYPE"], capture_output=True,
                               text=True, timeout=30)
            if r.returncode == 0:
                devices = []
                for line in r.stdout.splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == "crypto_LUKS":
                        name = parts[0]
                        dev = name if name.startswith("/dev/") else "/dev/" + name
                        if dev not in devices:
                            devices.append(dev)
                return devices
            errors.append(f"lsblk exit {r.returncode}: {r.stderr.strip()[:160]}")
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(str(e))
    if errors:
        raise OSError("LUKS discovery inconclusive: " + "; ".join(errors))
    return []


def backup_luks(dev, outdir):
    """Header backup needs root. Returns (status, detail)."""
    safe = dev.replace("/", "_").lstrip("_") or "luks"
    img = os.path.join(outdir, safe + ".luks-header.img")
    dump = os.path.join(outdir, safe + ".luksDump.txt")
    if not shutil.which("cryptsetup"):
        return "SKIP", "cryptsetup not installed"
    try:
        r = subprocess.run(["cryptsetup", "luksDump", dev], capture_output=True,
                           text=True, timeout=30)
    except FileNotFoundError:
        return "SKIP", "cryptsetup not installed"
    except Exception as e:
        return "FAIL", str(e)[:200]
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()[:160]
        return "FAIL", f"{dev}: luksDump failed ({err})"
    try:
        with open(dump, "w") as f:
            f.write(r.stdout)
    except OSError as e:
        return "FAIL", str(e)[:200]
    try:
        r = subprocess.run(["cryptsetup", "luksHeaderBackup", dev,
                            "--header-backup-file", img],
                           capture_output=True, text=True, timeout=120)
    except Exception as e:
        return "FAIL", str(e)[:200]
    if r.returncode != 0:
        return "FAIL", f"{dev}: header backup failed ({(r.stderr or '').strip()[:120]})"
    try:
        os.chmod(img, 0o600)
    except OSError:
        pass
    return "OK", f"{dev} -> {safe}.luks-header.img"

def _collect_stage(dst, outdir=None, checkpoint=None, progress=None):
    """Dump system state under DST. Returns (outdir, [(name, status, detail)])."""
    import safe_copy as backend
    def step(function, *args, **kwargs):
        if checkpoint:
            checkpoint()
        if progress:
            progress("System state / " + str(args[0] if args else function.__name__))
        if function is copy_tree and checkpoint:
            kwargs.update(checkpoint=checkpoint, progress=progress)
        result = function(*args, **kwargs)
        if checkpoint:
            checkpoint()
        return result
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    outdir = outdir or os.path.join(dst, f"system-state-{stamp}")
    res = []
    apt = os.path.join(outdir, "apt")
    os.makedirs(apt, exist_ok=True)
    for cmd, fn in [(["dpkg", "--get-selections"], "dpkg-selections.txt"),
                    (["apt-mark", "showmanual"], "apt-manual.txt"),
                    (["snap", "list"], "snap-list.txt"),
                    (["flatpak", "list"], "flatpak-list.txt")]:
        st, d = step(run, cmd, os.path.join(apt, fn))
        res.append((fn, st, d))
    import restore_packages
    res.extend(step(restore_packages.capture, outdir, run, checkpoint=checkpoint))
    st, d = step(copy_tree, "/etc/apt/sources.list", os.path.join(apt, "sources.list"))
    res.append(("apt-sources", st, d))
    st, d = step(copy_tree, "/etc/apt/sources.list.d", os.path.join(apt, "sources.list.d"))
    res.append(("apt-sources.d", st, d))
    setup = os.path.join(outdir, "setup")
    os.makedirs(setup, exist_ok=True)
    st, d = step(run, ["systemctl", "list-unit-files", "--state=enabled"],
                os.path.join(setup, "enabled-units.txt"))
    res.append(("enabled-units", st, d))
    caller = os.environ.get("SUDO_UID", os.environ.get("PKEXEC_UID")) if os.geteuid() == 0 else None
    cron = ["crontab", "-u", pwd.getpwuid(int(caller)).pw_name, "-l"] if caller else ["crontab", "-l"]
    st, d = step(run, cron, os.path.join(setup, "crontab.txt"))
    res.append(("crontab", st, d))
    if caller and int(caller) != 0:
        st, d = step(run, ["crontab", "-l"], os.path.join(setup, "root-crontab.txt"))
        res.append(("root-crontab", st, d))
    st, d = step(run, ["uname", "-a"], os.path.join(setup, "uname.txt"))
    res.append(("uname", st, d))
    st, d = step(run, ["lsblk", "-o", "NAME,FSTYPE,SIZE,MOUNTPOINT"], os.path.join(setup, "lsblk.txt"))
    res.append(("lsblk", st, d))
    ev = os.path.join(outdir, "etc-vitals")
    for rel in ETC_VITALS:
        st, d = step(copy_tree, os.path.join("/etc", rel), os.path.join(ev, rel))
        res.append((rel, st, d))
    lk = os.path.join(outdir, "luks")
    os.makedirs(lk, exist_ok=True)
    try:
        devs = step(luks_devices)
    except backend.OperationStopped:
        raise
    except Exception as e:
        devs = None
        res.append(("luks", "FAIL", str(e)[:200]))
    if devs == []:
        res.append(("luks", "SKIP", "no crypto_LUKS devices found, or discovery tools unavailable"))
    for dev in devs or []:
        try:
            st, d = step(backup_luks, dev, lk)
        except backend.OperationStopped:
            raise
        except Exception as e:
            st, d = "FAIL", str(e)[:200]
        res.append((f"luks:{dev}", st, d))
    with open(os.path.join(outdir, "restore.sh"), "w") as f:
        f.write("""#!/bin/sh
# Inventory and configuration are data. Never replay old dpkg selections blindly.
# Open Safe Copy -> Restore packages, choose this bundle, review selections.
# CLI: python3 /path/to/safecopy/restore_packages.py /path/to/this/bundle --list
# Then select exact displayed keys with --include and copy commands or use --run.
# Sources, keys, configuration, units and LUKS headers require manual review.
printf '%s\\n' 'Use Safe Copy selective package restore; see README.md.'
""")
    try:
        os.chmod(os.path.join(outdir, "restore.sh"), 0o755)
    except OSError:
        pass  # best-effort; content matters, exec bit doesn't
    try:
        host = os.uname().nodename
    except (AttributeError, OSError):
        host = "unknown"
    try:
        with open(os.path.join(outdir, "manifest.txt"), "w") as f:
            f.write(f"date={stamp} host={host}\n")
            for n, s, d in res:
                f.write(f"{s:4} {n}: {d}\n")
    except OSError as e:
        res.append(("manifest", "FAIL", str(e)[:200]))
    return outdir, res


def _elevation_command(graphical):
    helper = [sys.executable, "-I", os.path.abspath(__file__), "--privileged-stage"]
    if graphical and shutil.which("pkexec"):
        return [shutil.which("pkexec"), *helper]
    sudo = shutil.which("sudo")
    if not sudo:
        raise OSError("System backup needs administrator authentication; install sudo or polkit/pkexec")
    if graphical and os.environ.get("SUDO_ASKPASS"):
        return [sudo, "-A", "--", *helper]
    return [sudo, *([] if not graphical and sys.stdin.isatty() else ["-n"]), "--", *helper]


def _privileged_stage(checkpoint=None, progress=None, graphical=False):
    """Elevate collection only; root never receives or opens the destination."""
    import safe_copy as backend
    if progress:
        progress("Administrator authentication required for system backup")
    if checkpoint:
        checkpoint()
    command = _elevation_command(graphical)
    messages = queue.Queue(maxsize=256)
    with tempfile.TemporaryFile(mode="w+t") as errors:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=errors if graphical else None, text=True, encoding="utf-8", errors="replace", bufsize=1)
        def read():
            try:
                for line in proc.stdout:
                    messages.put(line)
            finally:
                messages.put(None)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        stopped = False
        ready = False
        result = None
        problem = None
        aborting = False
        try:
            while True:
                if not stopped and not aborting and checkpoint:
                    try:
                        checkpoint()
                    except backend.OperationStopped:
                        stopped = True
                        try:
                            proc.stdin.write("stop\n")
                            proc.stdin.flush()
                            if not ready:
                                proc.terminate()  # Authentication has not handed control to helper.
                        except (OSError, BrokenPipeError):
                            pass
                try:
                    line = messages.get(timeout=.1)
                except queue.Empty:
                    continue
                if line is None:
                    proc.stdin.close()  # Release a helper waiting on input after stdout closes.
                    break
                try:
                    message = json.loads(line)
                    if (not isinstance(message, dict) or len(message) != 1 or
                            not set(message).issubset({"checkpoint", "progress", "result", "error"}) or
                            ("checkpoint" in message and message["checkpoint"] is not True) or
                            any(key in message and not isinstance(message[key], str) for key in ("progress", "error"))):
                        raise ValueError("Invalid message")
                except (ValueError, TypeError):
                    problem = "Invalid privileged helper response"
                    aborting = True
                    proc.stdin.close()  # EOF stops helper at its next checkpoint.
                    continue
                if message.get("checkpoint"):
                    ready = True
                    if not stopped and not aborting:
                        try:
                            if checkpoint:
                                checkpoint()
                        except backend.OperationStopped:
                            stopped = True
                        try:
                            proc.stdin.write("stop\n" if stopped else "continue\n")
                            proc.stdin.flush()
                        except (OSError, BrokenPipeError):
                            pass
                elif "progress" in message and progress and not aborting:
                    progress(message["progress"])
                elif "result" in message:
                    result = message["result"]
                elif "error" in message:
                    problem = message["error"]
            code = proc.wait()
        finally:
            proc.stdin.close()
            proc.stdout.close()
            # EOF requests cooperative cleanup if the caller raised unexpectedly.
            if proc.poll() is None:
                proc.wait()
            reader.join()
        if stopped:
            if isinstance(result, list) and len(result) == 2 and isinstance(result[0], str):
                _remove_stage(result[0])
            raise backend.OperationStopped()
        if code != 0 or result is None or problem:
            errors.seek(0)
            detail = problem or errors.read(2000).strip()
            raise OSError("Administrator authentication canceled/unavailable or system collector failed"
                          + (f": {detail}" if detail else "")
                          + ". GUI: use a polkit agent or configured SUDO_ASKPASS; CLI: run sudo -v in a terminal, then retry.")
        if (not isinstance(result, list) or len(result) != 2 or not isinstance(result[0], str)
                or not isinstance(result[1], list) or any(
                    not isinstance(row, list) or len(row) != 3 or
                    not all(isinstance(value, str) for value in row) or row[1] not in ("OK", "FAIL", "SKIP")
                    for row in result[1])):
            raise OSError("Invalid privileged snapshot result")
        path, results = result
        _validate_stage(path)
        return path, results


def _validate_stage(path):
    import safe_copy as backend
    if (not isinstance(path, str) or os.path.dirname(path) != "/tmp" or
            not os.path.basename(path).startswith("safecopy-root-")):
        raise OSError("Invalid privileged snapshot location")
    with backend.safe_parent(os.path.join(path, ".snapshot")) as (fd, _):
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise OSError("Privileged snapshot ownership/permissions are unsafe")


def _remove_stage(path):
    _validate_stage(path)
    shutil.rmtree(path)


def _privileged_main():
    """Private protocol over stdin/stdout; passwords stay with sudo/polkit."""
    import safe_copy as backend
    if os.geteuid() != 0:
        raise OSError("Privileged collector must run as root")
    uid = int(os.environ.get("SUDO_UID", os.environ.get("PKEXEC_UID", "0")))
    user = pwd.getpwuid(uid)
    stage = None
    handed_off = False
    def send(message):
        print(json.dumps(message), flush=True)
    def checkpoint():
        send({"checkpoint": True})
        if sys.stdin.readline().strip() != "continue":
            raise backend.OperationStopped()
    try:
        checkpoint()
        stage = tempfile.mkdtemp(prefix="safecopy-root-", dir="/tmp")
        _, results = _collect_stage(stage, outdir=stage, checkpoint=checkpoint,
            progress=lambda text: send({"progress": text}))
        checkpoint()
        # Private root directory stays root-owned until every descendant is handed over.
        for root, dirs, files in os.walk(stage, followlinks=False):
            checkpoint()
            for name in dirs + files:
                os.chown(os.path.join(root, name), uid, user.pw_gid, follow_symlinks=False)
        os.chown(stage, uid, user.pw_gid, follow_symlinks=False)
        send({"result": [stage, results]})
        handed_off = True
    except backend.OperationStopped:
        send({"error": "System backup stopped"})
        return 130
    finally:
        if stage and not handed_off:
            shutil.rmtree(stage)
    return 0


def collect(dst, outdir=None, checkpoint=None, progress=None, elevate=False, graphical=False):
    """Generate privately, then verify every artifact into a new private bundle."""
    import safe_copy as backend
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    outdir = os.path.abspath(outdir or os.path.join(dst, f"system-state-{stamp}"))
    # Never merge a new status manifest with stale artifacts from an earlier run.
    with backend.safe_parent(outdir, create=True, root=dst) as (fd, name):
        os.mkdir(name, 0o700, dir_fd=fd)
    options = {}
    if checkpoint:
        options["checkpoint"] = checkpoint
    if progress:
        options["progress"] = progress
    if elevate and os.geteuid() != 0:
        stage, results = _privileged_stage(checkpoint, progress, graphical)
        try:
            status, detail = copy_tree(stage, outdir, **options)
        finally:
            _remove_stage(stage)
    else:
        with tempfile.TemporaryDirectory(prefix="safecopy-system-") as stage:
            _, results = _collect_stage(stage, outdir=stage, **options)
            status, detail = copy_tree(stage, outdir, **options)
    if status != "OK":
        results.append(("bundle-verification", "FAIL", detail))
    return outdir, results


if __name__ == "__main__":
    # -I avoids inherited Python paths; explicitly load this application's modules.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if sys.argv[1:] != ["--privileged-stage"]:
        sys.exit("Internal system-state helper; use safe_copy.py --system or the GUI")
    try:
        sys.exit(_privileged_main())
    except Exception as e:
        print(json.dumps({"error": str(e)}), flush=True)
        sys.exit(1)
