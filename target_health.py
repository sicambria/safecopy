#!/usr/bin/env python3
"""Target-device health preflight for safe_copy. Stdlib only, Linux-first."""
import os, shutil, stat, subprocess, time

VERIFY_MB = 8

def _unescape_mount(s):
    return (s.replace("\\040", " ").replace("\\011", "\t")
             .replace("\\012", "\n").replace("\\134", "\\"))


def mount_of(path):
    path = os.path.realpath(path)
    best = ("/", "unknown", "unknown", "")
    try:
        with open("/proc/mounts", encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                p = line.split()
                if len(p) < 4:
                    continue
                dev, mnt, fstype, opts = p[0], _unescape_mount(p[1]), p[2], p[3]
                if path == mnt or path.startswith(mnt.rstrip("/") + "/"):
                    if len(mnt) >= len(best[0]):
                        best = (mnt, dev, fstype, opts)
    except OSError:
        pass
    return best  # (mountpoint, device, fstype, opts)

def du(path, exclude=frozenset(), materialized=False, dst=None, checkpoint=None, progress=None):
    total = 0
    seen = set()  # (st_dev, st_ino): don't double-count hardlinks
    def _onerr(e):
        pass
    import safe_copy as backend
    count = 0
    for root, dirs, files in backend.iter_tree(path, exclude, dst, _onerr):
        if checkpoint:
            checkpoint()
        if progress:
            progress(root, count, total)
        for n in files:
            if checkpoint:
                checkpoint()
            p = os.path.join(root, n)
            try:
                if os.path.islink(p):
                    continue
                st = os.stat(p)
                if not stat.S_ISREG(st.st_mode):
                    continue
                key = (st.st_dev, st.st_ino)
                if not materialized and key in seen:
                    continue
                seen.add(key)
                target = os.path.join(dst, os.path.relpath(p, path)) if dst else None
                total += backend.remaining_bytes(p, target) if target else st.st_size
                count += 1
                if progress:
                    progress(p, count, total)
            except OSError:
                pass
    return total

def smart_status(dev, checkpoint=None, progress=None):
    """Best-effort: needs smartctl + permissions. Returns (ok|None, detail)."""
    if not shutil.which("smartctl") or not dev.startswith("/dev/"):
        return None, "smartctl unavailable, skipped"
    try:
        if checkpoint is None:
            r = subprocess.run(["smartctl", "-H", dev], capture_output=True, text=True, timeout=20)
        else:
            proc = subprocess.Popen(["smartctl", "-H", dev], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 20
            try:
                while True:
                    checkpoint()
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise subprocess.TimeoutExpired(proc.args, 20)
                    if progress:
                        progress(f"SMART status; timeout in {left:.0f}s", 0, 0, None)
                    try:
                        stdout, stderr = proc.communicate(timeout=min(0.2, left))
                        r = subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()
        for line in (r.stdout + r.stderr).splitlines():
            value = line.upper().strip()
            if ("SMART OVERALL-HEALTH SELF-ASSESSMENT TEST RESULT:" in value or
                    "SMART HEALTH STATUS:" in value):
                result = value.rsplit(":", 1)[-1].strip()
                if result.startswith(("FAILED", "FAILURE")):
                    return False, "SMART FAILED: " + line.strip()[:160]
                if result in ("PASSED", "OK"):
                    return True, "SMART PASSED"
        return None, "SMART inconclusive, skipped"
    except (OSError, subprocess.SubprocessError, UnicodeError) as e:
        return None, f"SMART skipped: {e}"

def assess(dst, need_bytes=0, create=True, checkpoint=None, progress=None, on_result=None):
    """Returns (ok, [(name, status, detail)]). status: OK/FAIL/SKIP."""
    res = []
    def add(row):
        res.append(row)
        if on_result:
            on_result(row)
    def stage(name, done=0, total=0, eta=None):
        if checkpoint:
            checkpoint()
        if progress:
            progress(name, done, total, eta)
    stage("Checking mount")
    if not isinstance(VERIFY_MB, int) or not 0 <= VERIFY_MB <= 64:
        return False, [("write-verify", "FAIL", "verify size must be 0..64 MB")]
    dst_abs = os.path.abspath(dst)
    parent = dst_abs if os.path.isdir(dst_abs) else os.path.dirname(dst_abs) or "."
    # Nearest existing ancestor for space check (dst may not exist yet).
    anchor = parent
    while anchor and not os.path.exists(anchor):
        nxt = os.path.dirname(anchor)
        if nxt == anchor:
            break
        anchor = nxt
    if not anchor:
        anchor = "/"
    mnt, dev, fstype, opts = mount_of(dst_abs)
    add(("mount", "OK", f"{dev} on {mnt} ({fstype})"))
    if "ro" in opts.split(","):
        add(("read-write", "FAIL", "target mounted read-only"))
    stage("Checking free space")
    try:
        u = shutil.disk_usage(anchor)
        add(("space", "OK" if u.free >= need_bytes else "FAIL",
                    f"free={u.free//1048576}MB need={need_bytes//1048576}MB"))
    except OSError as e:
        add(("space", "FAIL", str(e)))
    if any(status == "FAIL" for _, status, _ in res):
        return False, res
    # Exclusive random probes never truncate an existing path or share a PID slot.
    import safe_copy as backend
    probe_dir = dst_abs if create or os.path.isdir(dst_abs) else anchor
    if os.path.lexists(dst_abs) and not os.path.isdir(dst_abs):
        add(("writable", "FAIL", "destination exists and is not a directory"))
        return False, res
    stage("Writable probe / fsync (waiting for disk)")
    try:
        if create:
            backend.make_dir(dst_abs)
        with backend.safe_parent(os.path.join(probe_dir, ".probe")) as (fd, _):
            name = backend._temp_name()
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "wb") as f:
                    f.write(b"ok")
                    f.flush()
                    os.fsync(f.fileno())
                add(("writable", "OK", "probe write+fsync ok"))
            finally:
                os.unlink(name, dir_fd=fd)
            if not VERIFY_MB:
                add(("write-verify", "SKIP", "disabled (--verify-mb 0)"))
            else:
                name = backend._temp_name()
                out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=fd)
                try:
                    stage("Preparing random verification data")
                    data = os.urandom(VERIFY_MB * 1048576)
                    want = backend.new_hasher()
                    want.update(data)
                    t0 = time.monotonic()
                    with os.fdopen(out, "wb") as f:
                        out = None
                        completed = 0
                        total = len(data) * 3
                        phase_done = 0
                        phase_started = time.monotonic()
                        def begin_phase(phase):
                            nonlocal phase_done, phase_started
                            phase_done = 0
                            phase_started = time.monotonic()
                            stage(phase, completed, total)
                        def advanced(n, phase="Verifying probe"):
                            nonlocal completed, phase_done
                            completed += n
                            phase_done += n
                            elapsed = max(time.monotonic() - phase_started, 0.000001)
                            eta = max(0, len(data) - phase_done) * elapsed / phase_done if phase_done else None
                            stage(phase, completed, total, eta)
                        begin_phase("Writing probe")
                        for offset in range(0, len(data), 1048576):
                            stage("Writing probe", completed, total)
                            block = data[offset:offset + 1048576]
                            f.write(block)
                            advanced(len(block), "Writing probe")
                        stage("Probe fsync (waiting for disk)", completed, total)
                        f.flush()
                        os.fsync(f.fileno())
                        backend._fadvise_dontneed(f)
                    options = {}
                    if checkpoint:
                        options["checkpoint"] = checkpoint
                    if progress:
                        options["on_bytes"] = lambda n: advanced(n, "First independent probe read")
                    begin_phase("First independent probe read")
                    first = backend.file_hash(name, dir_fd=fd, **options)
                    if progress:
                        options["on_bytes"] = lambda n: advanced(n, "Second independent probe read")
                    begin_phase("Second independent probe read")
                    second = backend.file_hash(name, dir_fd=fd, **options)
                    if first != want.hexdigest() or second != first:
                        add(("write-verify", "FAIL", "hash mismatch on independent re-reads"))
                    else:
                        dt = max(time.monotonic() - t0, 0.000001)
                        add(("write-verify", "OK", f"{VERIFY_MB}MB verified, {VERIFY_MB/dt:.0f}MB/s"))
                finally:
                    if out is not None:
                        os.close(out)
                    os.unlink(name, dir_fd=fd)
    except OSError as e:
        add(("probe", "FAIL", str(e)))
        return False, res
    stage("Checking SMART status (20 s timeout)")
    options = {"checkpoint": checkpoint, "progress": progress} if checkpoint or progress else {}
    s, d = smart_status(dev, **options)
    add(("smart", "OK" if s else ("FAIL" if s is False else "SKIP"), d))
    ok = all(s != "FAIL" for _, s, _ in res)
    return ok, res
