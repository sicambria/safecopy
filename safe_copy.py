#!/usr/bin/env python3
"""Copy SRC dir to DST with silent-corruption detection and resumable copying.

Modes: file copy (SRC DST), --home (save $HOME to DST), --system
(save apt/setup/etc-vitals/LUKS headers + restore.sh to DST).
--home and --system combine.

Usage: safe_copy.py [SRC] DST [--home] [--system] [--retries 3]
Error log: DST/safe_copy-TIMESTAMP.log by default (live, incl. hashes).
Use --no-log to disable or --log PATH to override.
"""
import argparse, datetime, hashlib, os, sys, threading
import concurrent.futures
import contextlib, errno, secrets, stat, fcntl, ctypes
import target_health
import system_state
import copy_policy

CHUNK = 1024 * 1024
HASH_ALGO = "blake2b-256"  # or "sha256"; `--hash` overrides, logged in header
LOG_LOCK = threading.Lock()
PRINT_LOCK = threading.Lock()


def _print_err(msg):
    with PRINT_LOCK:
        print(msg, file=sys.stderr)


def new_hasher():
    if HASH_ALGO == "sha256":
        return hashlib.sha256()
    return hashlib.blake2b(digest_size=32)

HOME = os.path.expanduser("~")
HOME_EXCLUDES = {".cache", ".Trash-1000", ".Trash", "Trash", ".gvfs", "__pycache__"}

def _fadvise_dontneed(f):
    """Request eviction of just-read pages; the kernel/device may retain caches."""
    adv = getattr(os, "posix_fadvise", None)
    if adv is None:
        return
    try:
        adv(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except OSError:
        pass


@contextlib.contextmanager
def safe_parent(path, create=False, root=None):
    """Pin a parent directory; never traverse symlinks, including during mkdir."""
    path = os.path.abspath(path)
    if root is not None and os.path.commonpath([path, os.path.abspath(root)]) != os.path.abspath(root):
        raise OSError(f"dst path escapes target ({path}), refusing")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in os.path.dirname(path).split("/"):
            if not part:
                continue
            if create:
                try:
                    os.mkdir(part, dir_fd=fd)
                    _sync_fd(fd)
                except FileExistsError:
                    pass
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        yield fd, os.path.basename(path) or "."
    finally:
        os.close(fd)


def make_dir(path):
    # A dummy leaf makes safe_parent traverse/create path itself.
    with safe_parent(os.path.join(path, ".safecopy-dir"), create=True):
        pass


@contextlib.contextmanager
def open_regular(path, dir_fd=None):
    """O_NONBLOCK prevents a swapped FIFO from hanging a worker."""
    if dir_fd is None:
        with safe_parent(path) as (parent, name):
            with open_regular(name, parent) as f:
                yield f
        return
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file: {path}")
        f = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with f:
        yield f


class OperationStopped(Exception):
    """Cooperative cancellation; never treated as corruption or retried."""


def file_hash(path, dir_fd=None, checkpoint=None, on_bytes=None):
    h = new_hasher()
    with open_regular(path, dir_fd) as f:
        while True:
            if checkpoint:
                checkpoint()
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
            if on_bytes:
                on_bytes(len(b))
        _fadvise_dontneed(f)
    return h.hexdigest()


def _sync_fd(fd):
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise


def _temp_name():
    return ".safecopy-" + secrets.token_hex(16)


def open_log(path, src=None, dst=None):
    # Never truncate existing files, including source aliases/hardlinks.
    if src and dst:
        relative = os.path.relpath(os.path.abspath(path), os.path.abspath(dst))
        if relative == "." or not (relative == ".." or relative.startswith("../")):
            probe = os.path.abspath(src)
            parts = relative.split(os.sep)
            for i, part in enumerate(parts):
                probe = os.path.join(probe, part)
                if os.path.lexists(probe) and (i == len(parts) - 1 or
                        os.path.islink(probe) or not os.path.isdir(probe)):
                    raise OSError(f"log overlaps copy destination: {path}")
    with safe_parent(path, create=True) as (fd, name):
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                      0o600, dir_fd=fd)
        return os.fdopen(out, "w", buffering=1, encoding="utf-8", errors="backslashreplace")


def fsync_dir(path):
    try:
        with safe_parent(os.path.join(path, ".safecopy-dir")) as (fd, _):
            _sync_fd(fd)
    except OSError:
        pass


def entry_stat(path):
    with safe_parent(path) as (fd, name):
        return os.stat(name, dir_fd=fd, follow_symlinks=False)


def entry_mode(path):
    return entry_stat(path).st_mode


def file_signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def read_link(path):
    with safe_parent(path) as (fd, name):
        return os.readlink(name, dir_fd=fd)


def _is_within(child, parent):
    """True if child == parent or child is inside parent (symlink-aware)."""
    try:
        child = os.path.realpath(child)
        parent = os.path.realpath(parent)
        return child == parent or \
            os.path.commonpath([child, parent]) == parent
    except (ValueError, OSError):
        return False


def _dst_escapes(dst, root=None):
    """Check parent containment; leaf symlinks are never followed."""
    try:
        if root is not None and os.path.abspath(dst) == os.path.abspath(root):
            with safe_parent(os.path.join(dst, ".safecopy-dir")):
                pass
            return False
        parent = os.path.dirname(os.path.abspath(dst))
        if root is not None and not _is_within(parent, root):
            return True
        with safe_parent(dst, root=root):
            pass
        return False
    except (ValueError, OSError):
        return True


def protect_source(src, target):
    if (os.path.commonpath([os.path.abspath(target), os.path.abspath(src)]) == os.path.abspath(src)
            or _is_within(os.path.dirname(os.path.abspath(target)), src)):
        raise OSError(f"refusing: destination mapping overlaps source tree: {target}")


def same_directory(left, right):
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def iter_tree(src, exclude=frozenset(), dst=None, onerror=None):
    """Yield (root, dirs, files) with exclude filter + dst pruning."""
    dis = _is_within(dst, src) if dst else False
    sid = _is_within(src, dst) if dst else False
    sreal = os.path.realpath(src)
    for root, dirs, files in os.walk(src, onerror=onerror, followlinks=False):
        try:
            with safe_parent(os.path.join(root, ".safecopy-dir")):
                pass
        except OSError as e:
            if onerror:
                onerror(e)
            dirs[:] = []
            continue
        if exclude and not hasattr(exclude, "filter"):
            dirs[:] = [d for d in dirs if d not in exclude]
        for d in list(dirs):
            if os.path.islink(os.path.join(root, d)):
                dirs.remove(d)
                files.append(d)
            elif dst and same_directory(os.path.join(root, d), dst):
                raise OSError(f"refusing: destination alias is inside source: {os.path.join(root, d)}")
        if dst and (dis or not sid):
            for d in list(dirs):
                full = os.path.join(root, d)
                try:
                    if _is_within(full, dst) and os.path.realpath(full) != sreal:
                        dirs.remove(d)
                except OSError:
                    pass
        if hasattr(exclude, "filter"):
            exclude.filter(root, dirs, files)
        yield root, dirs, files


def verify_pair(s, d, checkpoint=None, progress=None):
    """Re-read a regular file or compare the exact symlink text."""
    try:
        source_before = entry_stat(s)
        mode = source_before.st_mode
        with safe_parent(d) as (fd, name):
            dt = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(mode):
                if not stat.S_ISLNK(dt.st_mode):
                    return "mismatch-type", "dst link missing/replaced"
                matches = read_link(s) == os.readlink(name, dir_fd=fd)
                if file_signature(source_before) != file_signature(entry_stat(s)) or file_signature(dt) != file_signature(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                    return "error", "link changed during verification"
                return ("ok", "") if matches else ("mismatch", "link target changed")
            if not stat.S_ISREG(mode):
                return "error", "source is no longer a regular file"
            if not stat.S_ISREG(dt.st_mode):
                return "mismatch-type", "dst is no longer a regular file"
            def digest(path, parent, phase):
                options = {}
                if checkpoint:
                    options["checkpoint"] = checkpoint
                if progress:
                    progress(phase, 0)
                    options["on_bytes"] = lambda n: progress(phase, n)
                return file_hash(path, dir_fd=parent, **options)
            h_s = digest(s, None, "Reading source")
            h_d = digest(name, fd, "Reading destination")
            now = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if file_signature(dt) != file_signature(now):
                return "error", "dst changed during verification"
            if file_signature(source_before) != file_signature(entry_stat(s)):
                return "error", "source changed during verification"
            return ("ok", h_s) if h_s == h_d else ("mismatch", f"{h_s} {h_d}")
    except OSError as e:
        return "error", str(e)


def verify_directory(src, dst):
    try:
        if not stat.S_ISDIR(entry_mode(src)):
            return f"FINAL-MISMATCH {src} (source dir type changed)"
        if not stat.S_ISDIR(entry_mode(dst)):
            return f"FINAL-MISMATCH {src} (dst dir type changed)"
        with safe_parent(os.path.join(dst, ".safecopy-dir")):
            pass
    except NotADirectoryError as e:
        return f"FINAL-MISMATCH {src} (dst dir type changed): {e}"
    except OSError as e:
        return f"FINAL-MISSING-DIR {src}: {e}"
    return None


def mirror_dir_mtimes(src, dst, exclude=frozenset(), onerror=None, log_fh=None, checkpoint=None):
    for root, _dirs, _files in iter_tree(src, exclude, dst, onerror):
        if checkpoint:
            checkpoint()
        ddir = os.path.join(dst, os.path.relpath(root, src))
        try:
            with safe_parent(os.path.join(ddir, ".safecopy-dir")) as (fd, _):
                st = entry_stat(root)
                os.utime(fd, ns=(st.st_atime_ns, st.st_mtime_ns))
        except OSError as e:
            _log(log_fh, f"UTIME-WARN {ddir}: {e}")


def replicate_symlink(s, d, root=None):
    """Create missing links; preserve every existing destination entry."""
    try:
        target = read_link(s)
        with safe_parent(d, create=True, root=root) as (fd, name):
            try:
                os.symlink(target, name, dir_fd=fd)
                _sync_fd(fd)
            except FileExistsError:
                kind, detail = verify_pair(s, d)
                if kind != "ok":
                    raise OSError(f"destination exists; preserving conflict: {detail}")
        return None
    except OSError as e:
        return f"{s}: {e}; refusing unsafe replacement"


def _log(log_fh, msg):
    if not log_fh or msg.startswith(("OK ", "LINK ", "SKIP-VERIFIED ", "RESUME ", "SKIP-LOG ", "SKIP-SPECIAL ", "SYSSTATE OK")):
        return
    with LOG_LOCK:
        try:
            stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            log_fh.write(f"{stamp} {msg}\n")
            log_fh.flush()
        except OSError:
            pass


def _publish_noreplace(src_fd, source, dst_fd, name):
    """Atomic publication, including filesystems without hardlink support."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is not None:
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        if rename(src_fd, os.fsencode(source), dst_fd, os.fsencode(name), 1) == 0:
            return
        code = ctypes.get_errno()
        if code not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(code, os.strerror(code), name)
    os.link(source, name, src_dir_fd=src_fd, dst_dir_fd=dst_fd, follow_symlinks=False)
    _sync_fd(dst_fd)
    os.unlink(source, dir_fd=src_fd)


def _resume_name(name):
    return ".safecopy-resume-" + hashlib.sha256(os.fsencode(name)).hexdigest()


@contextlib.contextmanager
def _resume_dir(fd, name):
    """Private persistent state, locked across processes; never follow links."""
    state = _resume_name(name)
    try:
        os.mkdir(state, 0o700, dir_fd=fd)
        _sync_fd(fd)
    except FileExistsError:
        pass
    parent = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        st = os.fstat(parent)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise OSError("unsafe resume directory; preserving it")
        fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = os.stat(state, dir_fd=fd, follow_symlinks=False)
        if (st.st_dev, st.st_ino) != (current.st_dev, current.st_ino):
            raise OSError("resume directory changed; retry")
        yield parent
    finally:
        os.close(parent)


def _publication_record(src, content_hash, st):
    identity = f"{HASH_ALGO}:{content_hash}:{st.st_dev}:{st.st_ino}".encode()
    return hashlib.sha256(os.fsencode(os.path.abspath(src)) + b"\0" + identity).hexdigest().encode()


def _record_publication(state_fd, src, content_hash, st):
    temporary = _temp_name()
    out = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                  0o600, dir_fd=state_fd)
    try:
        with os.fdopen(out, "wb") as f:
            f.write(_publication_record(src, content_hash, st))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, "pending", src_dir_fd=state_fd, dst_dir_fd=state_fd)
        _sync_fd(state_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=state_fd)
        except FileNotFoundError:
            pass


def _interrupted_publication(src, fd, name, existing, source_hash, repair=False):
    """Only reclaim a destination tied to a durable, unfinished publication."""
    try:
        os.stat(_resume_name(name), dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    with _resume_dir(fd, name) as state_fd:
        try:
            with open_regular("pending", state_fd) as f:
                marker = os.fstat(f.fileno())
                if marker.st_uid != os.geteuid() or marker.st_nlink != 1:
                    return False
                if f.read(65) != _publication_record(src, source_hash, existing):
                    return False
        except FileNotFoundError:
            return False
        if file_signature(existing) != file_signature(os.stat(name, dir_fd=fd, follow_symlinks=False)):
            raise OSError("destination changed before interrupted-copy recovery")
        try:
            data = os.stat("data", dir_fd=state_fd, follow_symlinks=False)
        except FileNotFoundError:
            data = None
        linked = data is not None and (data.st_dev, data.st_ino) == (existing.st_dev, existing.st_ino)
        if existing.st_nlink != (2 if linked else 1) or (data is not None and not linked):
            return False
        if repair:
            if linked:
                os.unlink(name, dir_fd=fd)
            else:
                _publish_noreplace(fd, name, state_fd, "data")
            _sync_fd(state_fd)
            _sync_fd(fd)
        else:
            if linked:
                os.unlink("data", dir_fd=state_fd)
            os.unlink("pending", dir_fd=state_fd)
            _sync_fd(state_fd)
            os.rmdir(_resume_name(name), dir_fd=fd)
            _sync_fd(fd)
        return True


def remaining_bytes(src, dst):
    """Missing destination bytes; existing conflicts allocate nothing and fail."""
    size = entry_stat(src).st_size
    try:
        with safe_parent(dst) as (fd, name):
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                return 0
            except FileNotFoundError:
                pass
        part = os.path.join(os.path.dirname(os.path.abspath(dst)), _resume_name(name), "data")
        with safe_parent(part) as (fd, name):
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                return max(0, size - st.st_size)
    except OSError:
        pass
    return size


def copy_verified(src, dst, retries, log_fh=None, rel=None, on_retry=None,
                  root=None, checkpoint=None, progress=None):
    """Verify existing data, append verified partials, publish without replacement."""
    def report(phase, amount=0):
        if checkpoint:
            checkpoint()
        if progress:
            progress(phase, amount)
    def digest(path, parent, phase):
        report(phase)
        options = {}
        if checkpoint:
            options["checkpoint"] = checkpoint
        if progress:
            options["on_bytes"] = lambda n: progress(phase, n)
        return file_hash(path, dir_fd=parent, **options)
    tag = rel or src
    last_err = "retries must be >= 1"
    attempt = 1
    restarted_partial = False
    recovered_destination = False
    while attempt <= retries:
        kind = "IOERROR"
        report("Preparing file")
        try:
            with safe_parent(dst, create=True, root=root) as (fd, name):
                try:
                    existing = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    report("Checking existing file")
                    options = {}
                    if checkpoint:
                        options["checkpoint"] = checkpoint
                    if progress:
                        options["progress"] = lambda phase, n: progress("Existing / " + phase, n)
                    result, detail = verify_pair(src, dst, **options)
                    if result != "ok":
                        if (result == "mismatch" and stat.S_ISREG(existing.st_mode)
                                and not recovered_destination
                                and _interrupted_publication(src, fd, name, existing,
                                                             detail.split()[0], repair=True)):
                            recovered_destination = True
                            msg = f"RECOVER {tag}: reclaiming interrupted destination for verified resume"
                            _print_err(msg)
                            _log(log_fh, msg)
                            continue
                        raise OSError(f"destination exists; preserving conflict: {detail}")
                    _interrupted_publication(src, fd, name, existing, detail)
                    report("Already verified")
                    return True, detail
                with _resume_dir(fd, name) as state_fd:
                    read_only = False
                    try:
                        out = os.open("data", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                      0o600, dir_fd=state_fd)
                    except FileExistsError:
                        try:
                            out = os.open("data", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state_fd)
                        except PermissionError:
                            out = os.open("data", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state_fd)
                            read_only = True
                    with os.fdopen(out, "r+b") as d, open_regular(src) as source:
                        _sync_fd(state_fd)
                        partial = os.fstat(d.fileno())
                        if (not stat.S_ISREG(partial.st_mode) or partial.st_nlink != 1
                                or partial.st_uid != os.geteuid()):
                            raise OSError("unsafe resume data; preserving it")
                        before = os.fstat(source.fileno())
                        invalid = ("saved partial is larger than source"
                                   if partial.st_size > before.st_size else None)
                        if read_only and partial.st_size < before.st_size:
                            invalid = "saved partial cannot be extended (read-only)"
                        h = new_hasher()
                        remaining = partial.st_size
                        report("Checking saved prefix")
                        while remaining and not invalid:
                            report("Checking saved prefix")
                            b = source.read(min(CHUNK, remaining))
                            if not b or d.read(len(b)) != b:
                                invalid = "saved partial differs from source"
                                break
                            h.update(b)
                            remaining -= len(b)
                            if progress:
                                progress("Checking saved prefix", len(b))
                        if invalid:
                            if restarted_partial:
                                raise OSError(f"{invalid}; preserving it after repeated corruption")
                            saved = ".safecopy-corrupt-" + secrets.token_hex(16)
                            os.fsync(d.fileno())
                            _publish_noreplace(state_fd, "data", fd, saved)
                            _sync_fd(fd)
                            _sync_fd(state_fd)
                            restarted_partial = True
                            msg = f"RESTART {tag}: {invalid}; retained at {os.path.join(os.path.dirname(dst), saved)}"
                            _print_err(msg)
                            _log(log_fh, msg)
                            continue
                        try:
                            while True:
                                report("Copying")
                                b = source.read(CHUNK)
                                if not b:
                                    break
                                h.update(b)
                                d.write(b)
                                if progress:
                                    progress("Copying", len(b))
                        finally:
                            if progress:
                                progress("Flushing saved data (waiting for disk)", 0)
                            d.flush()
                            os.fsync(d.fileno())
                        _fadvise_dontneed(d)
                        _fadvise_dontneed(source)
                    h_src = digest(src, None, "Verifying source")
                    h_dst = digest("data", state_fd, "Verifying saved data")
                    st = entry_stat(src)
                    if h.hexdigest() != h_src or file_signature(before) != file_signature(st):
                        kind = "UNSTABLE"
                        raise OSError("unstable source (changed/flipped during copy)")
                    if h_src != h_dst:
                        kind = "CORRUPT"
                        raise OSError(f"hash mismatch src={h_src} dst={h_dst}")
                    mode = st.st_mode & 0o7777
                    owner = os.stat("data", dir_fd=state_fd, follow_symlinks=False)
                    if st.st_uid != owner.st_uid:
                        mode &= ~stat.S_ISUID
                    if st.st_gid != owner.st_gid:
                        mode &= ~stat.S_ISGID
                    if mode != st.st_mode & 0o7777:
                        _log(log_fh, f"CHMOD-WARN {tag}: setuid/setgid dropped because ownership differs")
                    for action, tag_warn in ((lambda: os.utime("data", ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=state_fd, follow_symlinks=False), "UTIME-WARN"),
                                             (lambda: os.chmod("data", mode, dir_fd=state_fd, follow_symlinks=False), "CHMOD-WARN")):
                        try:
                            action()
                        except OSError as e:
                            _log(log_fh, f"{tag_warn} {tag}: {e}")
                    _record_publication(state_fd, src, h_src, owner)
                    report("Publishing verified file")
                    _publish_noreplace(state_fd, "data", fd, name)
                    _sync_fd(fd)
                    os.unlink("pending", dir_fd=state_fd)
                    _sync_fd(state_fd)
                    os.rmdir(_resume_name(name), dir_fd=fd)
                    _sync_fd(fd)
                    if attempt > 1:
                        _log(log_fh, f"RECOVERED {tag} attempts={attempt} hash={h_src}")
                    return True, h_src
        except OSError as e:
            last_err = f"{e}; refusing unsafe or unverified copy, attempt {attempt}"
            msg = f"{kind} {tag}: {last_err}"
            _print_err(msg)
            _log(log_fh, msg)
            if on_retry:
                on_retry(kind, msg)
            if e.errno in (errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.ENODEV):
                break
            attempt += 1
    _log(log_fh, f"FAIL {tag} after {min(attempt, retries)} attempts")
    return False, f"{src}: {last_err}"


def fatal_copy_error(detail):
    return any(f"[Errno {number}]" in str(detail) for number in (errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.ENODEV))


def _main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", nargs="?")
    ap.add_argument("dst", nargs="?")
    ap.add_argument("--home", action="store_true", help="save current user's home dir ($HOME) to DST")
    ap.add_argument("--system", action="store_true", help="save system state (apt, setup, etc-vitals, LUKS headers, restore.sh) to DST")
    ap.add_argument("--exclude-junk", action="store_true", help="skip legacy cache/trash directory names explicitly")
    ap.add_argument("--profile", help="version 1 JSON category profile")
    ap.add_argument("--source-kind", choices=("auto", "folder", "home", "system"), default="auto")
    ap.add_argument("--pass", dest="copy_pass", choices=("first", "later", "all"), default="all")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--chunk-mb", type=int, default=16)
    ap.add_argument("--workers", type=int, default=4,
                    help="parallel file workers (1..32, threads; GIL released on I/O+hash)")
    ap.add_argument("--hash", choices=["blake2b-256", "sha256"], default="blake2b-256",
                    help="file hash (default blake2b-256; logged in header)")
    ap.add_argument("--verify-mb", type=int, default=8,
                    help="MB written+re-read by health preflight (0 skips write-verify)")
    ap.add_argument("--skip-health", action="store_true", help="skip target health preflight")
    ap.add_argument("--health-only", action="store_true", help="only assess target, no copy")
    ap.add_argument("--log", default=None, help="log path (default: DST/safe_copy-TIMESTAMP.log)")
    ap.add_argument("--no-log", action="store_true", help="disable live error log on target")
    a = ap.parse_args()
    # Allow single-positional form: `safe_copy.py DST --home/--system/--health-only`
    # (argparse fills src first, leaving dst empty).
    if a.dst is None and a.src is not None and (a.home or a.system or a.health_only):
        a.dst, a.src = a.src, None
    if not a.dst:
        sys.exit("need DST (usage: safe_copy.py [SRC] DST [--home] [--system])")
    if a.retries is None or a.retries < 1:
        sys.exit("--retries must be >= 1")
    if a.chunk_mb is None or a.chunk_mb < 1 or a.chunk_mb > 64:
        sys.exit("--chunk-mb must be 1..64 (buffer is allocated per file)")
    if a.verify_mb is None or a.verify_mb < 0 or a.verify_mb > 64:
        sys.exit("--verify-mb must be 0..64")
    if a.workers is None or a.workers < 1 or a.workers > 32:
        sys.exit("--workers must be 1..32")
    global CHUNK, HASH_ALGO
    CHUNK = a.chunk_mb * 1024 * 1024
    HASH_ALGO = a.hash
    target_health.VERIFY_MB = a.verify_mb
    if a.home:
        src = os.path.abspath(HOME)
    elif not a.src:
        src = None  # system-state only / health-only, no file copy
    else:
        src = os.path.abspath(a.src)
    if src is None and not (a.system or a.health_only or a.home):
        sys.exit("need SRC or --home or --system")
    dst = os.path.abspath(a.dst)
    try:
        profile = copy_policy.load(a.profile) if a.profile else copy_policy.defaults()
        policy = copy_policy.Policy(src, profile, a.source_kind, legacy=HOME_EXCLUDES if a.exclude_junk else ()) if src else None
    except (OSError, ValueError) as e:
        ap.error(str(e))
    phases = ("first", "later") if a.copy_pass == "all" else (a.copy_pass,)
    junk = policy.for_pass(phases[0]) if policy else frozenset()
    if src and not os.path.isdir(src):
        sys.exit(f"src not a dir: {src}")
    if src:
        if same_directory(src, dst) or _is_within(dst, src):
            sys.exit(f"refusing: DST ({dst}) is inside SRC ({src}) — would recurse forever")
        if os.path.lexists(dst) and not os.path.isdir(dst) and not a.health_only:
            sys.exit(f"dst exists and is not a dir: {dst}")
    if not a.skip_health:
        need = target_health.du(src, junk, materialized=True, dst=dst) if src else 0
        ok, results = target_health.assess(dst, need, create=not a.health_only)
        health_lines = [f"HEALTH {st:4} {name}: {detail}" for name, st, detail in results]
        for line in health_lines:
            print(line)
        if a.health_only:
            sys.exit(0 if ok else 1)
        if not ok:
            sys.exit("target FAILED health check, aborting (use --skip-health to override)")
    elif a.health_only:
        ok, results = target_health.assess(dst, 0, create=False)
        for name, st, detail in results:
            print(f"HEALTH {st:4} {name}: {detail}")
        sys.exit(0 if ok else 1)
    else:
        health_lines = []
    try:
        make_dir(dst)
    except OSError as e:
        sys.exit(f"cannot create dst {dst}: {e}")
    log_fh, log_path = None, None
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if not a.no_log:
        log_path = a.log or os.path.join(dst, f"safe_copy-{stamp}.log")
        try:
            log_fh = open_log(log_path, src, dst)
            _log(log_fh, f"START src={src} dst={dst} start={stamp} retries={a.retries} hash={a.hash} workers={a.workers}")
            for line in health_lines:
                _log(log_fh, line)
        except OSError as e:
            print(f"LOG-FAIL {log_path}: {e}", file=sys.stderr)
            sys.exit(1)
    bad, total, fixed, skipped = [], 0, 0, 0
    walk_errors = []
    def _onerr(e):
        walk_errors.append(f"{getattr(e, 'filename', e)}: {e}")
    # If --log points inside SRC the log itself would be copied while it
    # grows (UNSTABLE retries, then FAIL). Exclude that one file.
    log_real = None
    if log_path:
        try:
            log_real = os.path.realpath(log_path)
        except OSError:
            log_real = None
    def _is_log_file(p):
        if not log_real:
            return False
        try:
            if os.path.islink(p):
                return False  # Replicate a link to the log; never read its content.
            return os.path.realpath(p) == log_real or os.path.samefile(p, log_path)
        except OSError:
            return False
    if a.system:
        try:
            outdir, sysres = system_state.collect(dst, elevate=True)
        except KeyboardInterrupt:
            _log(log_fh, "INTERRUPTED system-state collection; partial data retained")
            if log_fh:
                log_fh.close()
            sys.exit(130)
        except Exception as e:
            bad.append(f"system-state collect crashed: {e}")
            _log(log_fh, f"SYSSTATE FAIL collect: {e}")
            sysres = []
            outdir = "?"
        else:
            for name, st, detail in sysres:
                print(f"SYSSTATE {st:4} {name}: {detail}")
                _log(log_fh, f"SYSSTATE {st:4} {name}: {detail}")
                if st == "FAIL":
                    bad.append(f"system-state {name}: {detail}")
            print(f"system state -> {outdir}")
            _log(log_fh, f"system-state -> {outdir}")
    if not src:
        print(f"0/0 files verified, {len(bad)} failures")
        for detail in bad:
            _print_err(f"FAIL: {detail}")
            _log(log_fh, f"FAIL: {detail}")
        if log_fh:
            _log(log_fh, f"DONE verified=0 total=0 failures={len(bad)} log={log_path}")
            try:
                log_fh.close()
            except OSError:
                pass
            print(f"log -> {log_path}")
        sys.exit(1 if bad else 0)

    def _walk():
        # Defense in depth: DST-inside-SRC refused above, prune any dir
        # resolving inside dst anyway (bind mounts, symlink races).
        # Ancestor-dst exempt (e.g. dst="/"): else whole walk prunes away.
        yield from iter_tree(src, junk, dst, _onerr)

    def _verify_one(s):
        # Final-pass worker: returns (s, kind, detail). Main thread
        # aggregates into bad[] and the log; threads only read + hash.
        # Never raises: unexpected errors become ("error", detail).
        try:
            d = os.path.join(dst, os.path.relpath(s, src))
        except (ValueError, OSError) as e:
            return (s, "error", str(e))
        try:
            kind, detail = verify_pair(s, d)
        except Exception as e:
            return (s, "error", f"worker crash: {e}")
        return (s, kind, detail)

    fatal_target = threading.Event()
    def _copy_one(j):
        # Never raises: unexpected errors become a FAIL row, not a dead pool.
        try:
            if fatal_target.is_set():
                return (j, False, "destination unavailable; copy not started")
            result = copy_verified(j[0], j[1], a.retries, log_fh, j[2], root=dst)
            if not result[0] and fatal_copy_error(result[1]):
                fatal_target.set()
            return (j, *result)
        except Exception as e:
            return (j, False, f"{j[0]}: worker crash: {e}")

    ex = None
    try:
        report = policy.report()
        report.update(requested_pass=a.copy_pass, completed_passes=[], status="started")
        copy_policy.write_report(dst, src, f"safe_copy-{stamp}-started.json", report)
        for pass_index, phase in enumerate(phases):
            if pass_index and bad:
                break
            junk = policy.for_pass(phase)
            _log(log_fh, f"PASS {phase}: verifying selected content; later content has separate totals")
            print(f"pass: {phase}")
            if pass_index and not a.skip_health:
                need = target_health.du(src, junk, materialized=True, dst=dst)
                ok, checks = target_health.assess(dst, need, create=False)
                if not ok:
                    bad.extend(f"HEALTH {name}: {detail}" for name, state, detail in checks if state == "FAIL")
                    break
            # Phase 1 (sequential, cheap): tree walk, dir creation, symlinks.
            jobs = []
            expected = set()
            expected_dirs = {src}
            fsync_dirs = set()
            failed_links = set()
            for root, dirs, files in _walk():
                expected_dirs.add(root)
                expected_dirs.update(os.path.join(root, sub) for sub in dirs)
                rel = os.path.relpath(root, src)
                ddir = dst if rel == "." else os.path.join(dst, rel)
                protect_source(src, ddir)
                try:
                    make_dir(ddir)
                except OSError as e:
                    bad.append(f"{ddir}: {e}")
                    _log(log_fh, f"MKDIR-FAIL {ddir}: {e}")
                    continue
                for name in files:
                    s, d = os.path.join(root, name), os.path.join(ddir, name)
                    protect_source(src, d)
                    if _is_log_file(s):
                        skipped += 1  # our own --log file lives inside SRC; never copy it
                        _log(log_fh, f"SKIP-LOG {s}")
                        continue
                    try:
                        mode = entry_mode(s)
                        if stat.S_ISLNK(mode):  # replicate link itself, never follow
                            expected.add(s)
                            err = replicate_symlink(s, d, root=dst)
                            if err:
                                bad.append(err)
                                failed_links.add(s)
                                _log(log_fh, f"LINK-FAIL {err}")
                            continue
                        if not stat.S_ISREG(mode):
                            skipped += 1  # sockets, fifos, devices: not copyable
                            _log(log_fh, f"SKIP-SPECIAL {s}")
                            continue
                    except OSError as e:
                        bad.append(f"{s}: {e}")
                        _log(log_fh, f"LINK-FAIL {s}: {e}")
                        continue
                    expected.add(s)
                    total += 1
                    jobs.append((s, d, os.path.relpath(s, src)))
                fsync_dirs.add(ddir)
            # Phase 2 (parallel): verified file copies. GIL is released on
            # I/O and hashing, so threads scale on fast media.
            ex = concurrent.futures.ThreadPoolExecutor(max_workers=a.workers)
            failed_srcs = set()
            pending = []
            try:
                for job in jobs:
                    pending.append(ex.submit(_copy_one, job))
                for future in pending:
                    (s, _d, _rel), ok, info = future.result()
                    if ok:
                        fixed += 1
                    else:
                        bad.append(info or s)
                        failed_srcs.add(s)
                        if fatal_target.is_set():
                            raise OSError(info)
                for ddir in sorted(fsync_dirs):
                    fsync_dir(ddir)
                # Final full-tree re-read: catches corruption that landed after per-file check.
                # Files that already failed to copy have no dst; re-checking them
                # would only add a duplicate row, so skip them here.
                verify_jobs = sorted(expected - failed_srcs - failed_links)
                verify_futures = []
                for source in verify_jobs:
                    future = ex.submit(_verify_one, source)
                    pending.append(future)
                    verify_futures.append(future)
                for future in verify_futures:
                    s, kind, detail = future.result()
                    if kind == "skip" or kind == "ok":
                        continue
                    if kind == "mismatch-type":
                        bad.append(f"FINAL-MISMATCH {s} (dst type changed)")
                        _log(log_fh, f"FINAL-MISMATCH {os.path.relpath(s, src)} (dst type changed)")
                    elif kind == "mismatch":
                        if os.path.islink(s):
                            bad.append(f"FINAL-MISMATCH {s} (link target changed)")
                            _log(log_fh, f"FINAL-MISMATCH {os.path.relpath(s, src)} link={detail}")
                        else:
                            h_s, h_d = detail.split(" ", 1) if " " in detail else (detail, "")
                            bad.append(f"FINAL-MISMATCH {s}")
                            _log(log_fh, f"FINAL-MISMATCH {os.path.relpath(s, src)} src={h_s} dst={h_d}")
                    else:
                        bad.append(f"{s}: {detail}")
                        _log(log_fh, f"FINAL-ERROR {s}: {detail}")
                fresh = set()
                fresh_dirs = set()
                for root, dirs, files in _walk():
                    fresh_dirs.add(root)
                    fresh_dirs.update(os.path.join(root, sub) for sub in dirs)
                    for name in files:
                        path = os.path.join(root, name)
                        if not _is_log_file(path):
                            try:
                                mode = entry_mode(path)
                                if stat.S_ISLNK(mode) or stat.S_ISREG(mode):
                                    fresh.add(path)
                            except OSError as e:
                                _onerr(e)
                if fresh != expected or fresh_dirs != expected_dirs:
                    bad.append("STALE-SCAN: source tree changed during copy; re-run")
                    _log(log_fh, "STALE-SCAN source tree changed during copy")
                # Empty dirs: files-only check above never sees them. Every src
                # dir must exist as a real dir in dst.
                for directory in sorted(expected_dirs):
                    d = os.path.join(dst, os.path.relpath(directory, src))
                    error = verify_directory(directory, d)
                    if error:
                        bad.append(error)
                        _log(log_fh, error)
            finally:
                for future in pending:
                    future.cancel()
                ex.shutdown(wait=True)
                ex = None
            mirror_dir_mtimes(src, dst, junk, _onerr, log_fh)
            for e in dict.fromkeys(walk_errors):
                bad.append(f"WALK: {e}")
                _log(log_fh, f"WALK-FAIL {e}")
            if not bad:
                report["completed_passes"].append(phase)
            copy_policy.write_report(dst, src, f"safe_copy-{stamp}-{phase}.json", dict(report, status="failed" if bad else "selected pass verified"))
        copy_policy.write_report(dst, src, f"safe_copy-{stamp}-result.json", dict(report, status="failed" if bad else "selected passes verified", failures=bad))
    except KeyboardInterrupt:
        if ex is not None:
            ex.shutdown(wait=True)
        _log(log_fh, "INTERRUPTED by user")
        print("interrupted, partial copy kept (re-run to complete)", file=sys.stderr)
        if log_fh:
            try:
                log_fh.close()
            except OSError:
                pass
            print(f"log -> {log_path}")
        sys.exit(130)
    except Exception as e:
        bad.append(f"copy operation crashed: {e}")
    print(f"{fixed}/{total} files verified, {skipped} skipped, {len(bad)} failures")
    for b in bad:
        print("FAIL:", b, file=sys.stderr)
        _log(log_fh, f"FAIL: {b}")
    if log_fh:
        _log(log_fh, f"DONE verified={fixed} total={total} skipped={skipped} failures={len(bad)} log={log_path}")
        try:
            log_fh.close()
        except OSError:
            pass
        print(f"log -> {log_path}")
    sys.exit(1 if bad else 0)

def main():
    try:
        _main()
    except (OSError, ValueError) as e:
        _print_err(f"FAIL: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        _print_err("interrupted, partial copy kept (re-run to complete)")
        sys.exit(130)


if __name__ == "__main__":
    main()
