#!/usr/bin/env python3
"""In-tree automated suite for safecopy (stdlib only, headless).

Covers AGENTS.md edge-case checklist. Run: python3 test_safecopy.py
"""
import os
import queue
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(HERE, "safe_copy.py")


def run_cli(*args):
    return subprocess.run(
        [sys.executable, CLI, *args],
        capture_output=True, text=True, timeout=120)


class EdgeCases(unittest.TestCase):
    def test_basic_tree(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(os.path.join(src, "sub", "empty_dir"))
            open(os.path.join(src, "empty"), "wb").close()
            with open(os.path.join(src, "big.bin"), "wb") as f:
                f.write(os.urandom(2 * 1024 * 1024 + 17))
            with open(os.path.join(src, "real.txt"), "w") as f:
                f.write("data")
            os.symlink("real.txt", os.path.join(src, "good_link"))
            os.symlink("nope-missing", os.path.join(src, "broken_link"))
            os.symlink("sub", os.path.join(src, "dir_link"))
            try:
                os.link(os.path.join(src, "real.txt"),
                        os.path.join(src, "hardlink"))
            except OSError:
                pass
            try:
                os.mkfifo(os.path.join(src, "a_fifo"))
            except (OSError, AttributeError):
                pass
            r = run_cli(src, dst, "--skip-health", "--chunk-mb", "1")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("files verified", r.stdout)
            for name in ("good_link", "broken_link", "dir_link"):
                self.assertEqual(os.readlink(os.path.join(src, name)),
                                 os.readlink(os.path.join(dst, name)))
            for name in ("empty", "big.bin", "real.txt"):
                with open(os.path.join(src, name), "rb") as left, open(os.path.join(dst, name), "rb") as right:
                    self.assertEqual(left.read(), right.read())

    def test_dst_inside_src_refused(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            os.makedirs(src)
            r = run_cli(src, os.path.join(src, "inner"), "--skip-health")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("refusing", (r.stdout + r.stderr).lower())

    def test_symlink_vs_existing_dir_kept(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            os.makedirs(os.path.join(dst, "link"))
            with open(os.path.join(dst, "link", "keep.txt"), "w") as f:
                f.write("keep")
            with open(os.path.join(src, "target"), "w") as f:
                f.write("t")
            os.symlink("target", os.path.join(src, "link"))
            r = run_cli(src, dst, "--skip-health")
            self.assertEqual(r.returncode, 1)
            self.assertTrue(os.path.isdir(os.path.join(dst, "link")))
            self.assertFalse(os.path.islink(os.path.join(dst, "link")))
            with open(self._log_of(dst)) as f:
                log_txt = f.read()
            self.assertIn("LINK-FAIL", r.stdout + r.stderr + log_txt)

    def _log_of(self, dst):
        logs = [os.path.join(dst, n) for n in os.listdir(dst)
                if n.startswith("safe_copy-") and n.endswith(".log")]
        self.assertTrue(logs, "no log file written")
        return sorted(logs)[0]

    def test_log_in_src_excluded(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w") as f:
                f.write("a")
            log = os.path.join(src, "run.log")
            r = run_cli(src, dst, "--skip-health", "--log", log)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.exists(os.path.join(dst, "run.log")))

    def test_setuid_copies(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            p = os.path.join(src, "suid.bin")
            with open(p, "wb") as f:
                f.write(b"x")
            try:
                os.chmod(p, 0o4755)
            except OSError:
                self.skipTest("chmod setuid unsupported")
            r = run_cli(src, dst, "--skip-health")
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_du_hardlink_once(self):
        import target_health
        with tempfile.TemporaryDirectory() as t:
            a = os.path.join(t, "a")
            with open(a, "wb") as f:
                f.write(b"y" * 1000)
            try:
                os.link(a, os.path.join(t, "b"))
            except OSError:
                self.skipTest("hardlinks unsupported")
            self.assertEqual(target_health.du(t), 1000)

    def test_system_state_smoke(self):
        import system_state
        with tempfile.TemporaryDirectory() as t:
            import safe_copy
            from unittest.mock import patch
            with patch.object(safe_copy, "_print_err"):
                outdir, res = system_state.collect(t)
            result = subprocess.run(["bash", "-n", os.path.join(outdir, "restore.sh")], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(os.path.join(outdir, "restore.sh")) as script:
                content = script.read()
            self.assertIn("selective package restore", content)
            self.assertNotIn("dselect-upgrade", content)
            self.assertNotIn("sudo cp", content)
            self.assertNotIn("|| true", content)
            self.assertTrue(os.path.isfile(
                os.path.join(outdir, "restore.sh")))
            self.assertTrue(os.path.isfile(
                os.path.join(outdir, "manifest.txt")))
            self.assertTrue(len(res) > 5)

    def test_gui_headless_worker(self):
        import safe_copy_gui as gui
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(os.path.join(src, "empty_dir"))
            with open(os.path.join(src, "f.txt"), "w") as f:
                f.write("hello")
            os.symlink("f.txt", os.path.join(src, "l"))
            os.makedirs(dst)
            jobs = gui.collect(src, frozenset(), [], dst)
            self.assertIn(os.path.join(src, "f.txt"), jobs)
            log_path = os.path.join(dst, "w.log")
            q = queue.Queue()
            with open(log_path, "w") as lf:
                gui.worker(src, dst, jobs, 2, lf, q, frozenset())
            done = None
            errs = []
            while not q.empty():
                kind, p = q.get()
                if kind == "done":
                    done = p
                elif kind == "error":
                    errs.append(p)
            self.assertIsNotNone(done)
            ok_n, _, fail_n, _ = done
            self.assertEqual(fail_n, 0, errs)
            self.assertEqual(ok_n, 1)
            self.assertTrue(os.path.isdir(os.path.join(dst, "empty_dir")))
            self.assertTrue(os.path.islink(os.path.join(dst, "l")))

    def test_empty_src(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            r = run_cli(src, dst, "--skip-health")
            self.assertEqual(r.returncode, 0)
            self.assertIn("0/0", r.stdout)

    def test_dst_is_file_refused(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            os.makedirs(src)
            dstfile = os.path.join(t, "file")
            with open(dstfile, "w") as f:
                f.write("x")
            r = run_cli(src, dstfile, "--skip-health")
            self.assertNotEqual(r.returncode, 0)

    def test_unreadable_src_clean_fail(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root bypasses perms")
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            p = os.path.join(src, "secret.txt")
            with open(p, "w") as f:
                f.write("s")
            os.chmod(p, 0)
            try:
                r = run_cli(src, dst, "--skip-health")
                self.assertEqual(r.returncode, 1)
                self.assertIn("FAIL", r.stdout + r.stderr)
            finally:
                os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)

    def test_exclude_junk_no_crash(self):
        # Regression: boolean exclude flag crashed iter_tree (`in True`).
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(os.path.join(src, ".cache"))
            with open(os.path.join(src, "a.txt"), "w") as f:
                f.write("a")
            with open(os.path.join(src, ".cache", "j"), "w") as f:
                f.write("j")
            r = run_cli(src, dst, "--skip-health", "--exclude-junk")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertFalse(os.path.exists(os.path.join(dst, ".cache", "j")))
            self.assertTrue(os.path.isfile(os.path.join(dst, "a.txt")))

    def test_failed_copy_reported_once(self):
        # A file that fails to copy must not gain a duplicate FINAL row.
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            p = os.path.join(src, "secret.txt")
            with open(p, "w") as f:
                f.write("s")
            os.chmod(p, 0)
            try:
                if hasattr(os, "geteuid") and os.geteuid() == 0:
                    self.skipTest("root bypasses perms")
                r = run_cli(src, dst, "--skip-health")
                self.assertEqual(r.returncode, 1)
                rows = [l for l in (r.stdout + r.stderr).splitlines()
                        if "secret.txt" in l and "FAIL" in l]
                logs = [n for n in os.listdir(dst)
                        if n.startswith("safe_copy-")] if os.path.isdir(dst) else []
                log_txt = ""
                if logs:
                    with open(os.path.join(dst, sorted(logs)[0])) as f:
                        log_txt = f.read()
                n_final = sum(1 for l in log_txt.splitlines()
                              if "secret.txt" in l and "FINAL" in l)
                self.assertEqual(n_final, 0, log_txt)
                self.assertLessEqual(len(rows), 2, r.stdout + r.stderr)
            finally:
                os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)

    def test_symlink_target_change_detected(self):
        import safe_copy
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(src)
            os.makedirs(dst)
            with open(os.path.join(src, "f"), "w") as f:
                f.write("x")
            os.symlink("f", os.path.join(src, "l"))
            self.assertIsNone(safe_copy.replicate_symlink(
                os.path.join(src, "l"), os.path.join(dst, "l"), root=dst))
            kind, _ = safe_copy.verify_pair(
                os.path.join(src, "l"), os.path.join(dst, "l"))
            self.assertEqual(kind, "ok")
            os.unlink(os.path.join(dst, "l"))
            os.symlink("other", os.path.join(dst, "l"))
            kind, _ = safe_copy.verify_pair(
                os.path.join(src, "l"), os.path.join(dst, "l"))
            self.assertEqual(kind, "mismatch")

    def test_dst_symlink_escape_refused(self):
        import safe_copy
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            out = os.path.join(t, "out")
            os.makedirs(src)
            os.makedirs(dst)
            os.makedirs(out)
            with open(os.path.join(src, "f"), "w") as f:
                f.write("x")
            os.symlink(out, os.path.join(dst, "sub"))
            d = os.path.join(dst, "sub", "f")
            self.assertTrue(safe_copy._dst_escapes(d, dst))
            ok, info = safe_copy.copy_verified(
                os.path.join(src, "f"), d, 1, root=dst)
            self.assertFalse(ok)
            self.assertIn("refusing", info)
            self.assertFalse(os.path.exists(os.path.join(out, "f")))

    def test_empty_dir_final_check(self):
        with tempfile.TemporaryDirectory() as t:
            src = os.path.join(t, "src")
            dst = os.path.join(t, "dst")
            os.makedirs(os.path.join(src, "empty_dir"))
            with open(os.path.join(src, "f.txt"), "w") as f:
                f.write("hi")
            r = run_cli(src, dst, "--skip-health")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertTrue(os.path.isdir(os.path.join(dst, "empty_dir")))
            import safe_copy as backend
            os.rmdir(os.path.join(dst, "empty_dir"))
            self.assertIn("FINAL-MISSING-DIR", backend.verify_directory(
                os.path.join(src, "empty_dir"), os.path.join(dst, "empty_dir")))

    def test_health_only(self):
        with tempfile.TemporaryDirectory() as t:
            dst = os.path.join(t, "dst")
            r = run_cli(dst, "--health-only", "--verify-mb", "0")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("HEALTH", r.stdout)


class SafetyRegressions(unittest.TestCase):
    def setUp(self):
        import safe_copy
        self.b = safe_copy
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.src, self.dst = self.root + "/src", self.root + "/dst"
        os.mkdir(self.src)
        os.mkdir(self.dst)
        self.file = self.src + "/file"
        self.put(self.file, b"new data")
        self.target = self.dst + "/file"
        self.put(self.target, b"old data")

    def put(self, path, data):
        with open(path, "wb") as f:
            f.write(data)

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def main(self, *args):
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        import io
        output = io.StringIO()
        with patch.object(sys, "argv", [CLI, *args]), redirect_stdout(output), redirect_stderr(output):
            with self.assertRaises(SystemExit) as result:
                self.b.main()
        return result.exception.code, output.getvalue()

    def gui(self, jobs=None, **kw):
        import io
        import safe_copy_gui as gui
        q = queue.Queue()
        gui.worker(self.src, self.dst, jobs if jobs is not None else gui.collect(self.src),
                   1, io.StringIO(), q, **kw)
        rows = list(q.queue)
        return next(payload for kind, payload in rows if kind == "done"), rows

    def gui_app(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        app = gui.App.__new__(gui.App)
        app.running = app.closing = app.finalizing = False
        app.last_activity = gui.time.monotonic()
        app.control = app.mode = app.last_snapshot = app.log_fh = None
        app.health_counts = {"OK": 0, "FAIL": 0, "SKIP": 0}
        app.widgets = []
        app.path_inputs = []
        app.pass_mode = "determinate"
        app.last_pass_value = 0
        app.health_sample = None
        app.src = SimpleNamespace(get=lambda: self.src)
        app.dst = SimpleNamespace(get=lambda: self.dst)
        app.sysstate = SimpleNamespace(get=lambda: False)
        app.system_only = SimpleNamespace(get=lambda: False)
        import copy_policy
        app.policy_profile = copy_policy.defaults()
        app.source_kind = SimpleNamespace(get=lambda: "auto")
        app.copy_pass = SimpleNamespace(get=lambda: "all")
        app.excl = lambda: frozenset()
        for name in ("status", "stats", "current", "timing", "file_status", "log_info",
                     "errs", "r", "pause_button", "stop_button", "autoscroll", "bar", "file_bar",
                     "start_button", "log_button", "target_button", "overall_value", "rate_value",
                     "eta_value", "elapsed_value", "written_value", "rate_title", "eta_title", "written_title"):
            setattr(app, name, MagicMock())
        app.count_values = [MagicMock() for _ in range(5)]
        app.count_titles = [MagicMock() for _ in range(5)]
        app.count_text = [MagicMock() for _ in range(5)]
        app.errs.index.return_value = "1.0"
        app.q = queue.Queue()
        return app

    def test_log_aliases_never_truncate(self):
        for kind in ("same", "hard", "symlink"):
            with self.subTest(kind=kind):
                log = self.file if kind == "same" else self.src + "/log-" + kind
                if kind == "hard":
                    os.link(self.file, log)
                if kind == "symlink":
                    os.symlink(self.file, log)
                result = run_cli(self.src, self.dst, "--skip-health", "--log", log)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.read(self.file), b"new data")
                self.assertEqual(self.read(self.target), b"old data")

    def test_reserved_names_and_old_pid_files_preserved(self):
        os.unlink(self.target)
        paths = [self.target + ".tmp-corrupt-check-personal",
                 self.target + ".tmp-corrupt-check-123", self.dst + "/.health-probe-123"]
        for path in paths:
            self.put(path, b"valuable")
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        for path in paths:
            self.assertEqual(self.read(path), b"valuable")

    def test_temp_collision_never_removed_or_followed(self):
        os.unlink(self.target)
        from unittest.mock import patch
        planted = self.dst + "/.safecopy-planted"
        os.symlink(self.file, planted)
        with patch.object(self.b, "_resume_name", return_value=".safecopy-planted"):
            self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertTrue(os.path.islink(planted))
        self.assertEqual(self.read(self.file), b"new data")
        self.assertFalse(os.path.lexists(self.target))

    def test_concurrent_same_destination(self):
        import concurrent.futures
        from unittest.mock import patch
        # All workers verify an existing match without opening it for writing.
        self.put(self.target, b"new data")
        before = os.stat(self.target)
        with patch.object(self.b, "_resume_dir", side_effect=AssertionError("must skip")):
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(lambda _: self.b.copy_verified(self.file, self.target, 1), range(12)))
        self.assertTrue(all(ok for ok, _ in results), results)
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(os.stat(self.target).st_mtime_ns, before.st_mtime_ns)

    def test_directory_links_and_absolute_links_survive_rerun(self):
        os.unlink(self.target)
        os.mkdir(self.src + "/sub")
        for name, value in (("directory", "sub"), ("absolute", "/missing/external"), ("broken", "missing")):
            os.symlink(value, self.src + "/" + name)
        for _ in range(2):
            result = run_cli(self.src, self.dst, "--skip-health", "--no-log")
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in ("directory", "absolute", "broken"):
                self.assertEqual(os.readlink(self.src + "/" + name), os.readlink(self.dst + "/" + name))
        done, _ = self.gui()
        self.assertEqual(done[2], 0)
        self.assertEqual(os.readlink(self.dst + "/directory"), "sub")

    def test_parent_escape_does_not_create_outside_directories(self):
        outside = self.root + "/outside"
        os.mkdir(outside)
        os.symlink(outside, self.dst + "/alias")
        path = self.dst + "/alias/new/file"
        self.assertFalse(self.b.copy_verified(self.file, path, 1, root=self.dst)[0])
        os.symlink("file", self.src + "/link")
        self.assertIsNotNone(self.b.replicate_symlink(self.src + "/link", path, root=self.dst))
        self.assertEqual(os.listdir(outside), [])

    def test_parent_swap_during_publication_cannot_redirect_write(self):
        from unittest.mock import patch
        os.mkdir(self.dst + "/sub")
        outside = self.root + "/outside"
        os.mkdir(outside)
        real_publish = self.b._publish_noreplace
        def swap(src_fd, source, dst_fd, dest):
            os.rename(self.dst + "/sub", self.dst + "/original")
            os.symlink(outside, self.dst + "/sub")
            return real_publish(src_fd, source, dst_fd, dest)
        with patch.object(self.b, "_publish_noreplace", side_effect=swap):
            self.assertTrue(self.b.copy_verified(self.file, self.dst + "/sub/file", 1, root=self.dst)[0])
        self.assertEqual(os.listdir(outside), [])
        self.assertEqual(self.read(self.dst + "/original/file"), b"new data")
        self.assertNotEqual(self.b.verify_pair(self.file, self.dst + "/sub/file")[0], "ok")

    def test_io_failures_preserve_partial(self):
        import errno
        from unittest.mock import patch
        os.unlink(self.target)
        for operation, owner, code in (("fsync", os, errno.EIO),
                                       ("_publish_noreplace", self.b, errno.EIO),
                                       ("_publish_noreplace", self.b, errno.ENOSPC)):
            with self.subTest(operation=operation, code=code):
                with patch.object(owner, operation, side_effect=OSError(code, "injected failure")):
                    ok, detail = self.b.copy_verified(self.file, self.target, 2)
                self.assertFalse(ok)
                self.assertIn("attempt 1" if code == errno.ENOSPC else "attempt 2", detail)
                self.assertFalse(os.path.lexists(self.target))
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"new data")

    def test_metadata_failures_are_warnings(self):
        os.unlink(self.target)
        import io
        from unittest.mock import patch
        log = io.StringIO()
        with patch.object(os, "utime", side_effect=PermissionError("injected")), patch.object(os, "chmod", side_effect=PermissionError("injected")):
            self.assertTrue(self.b.copy_verified(self.file, self.target, 1, log)[0])
        self.assertIn("UTIME-WARN", log.getvalue())
        self.assertIn("CHMOD-WARN", log.getvalue())
        self.assertEqual(self.read(self.target), b"new data")

    def test_hash_faults_exhaust_and_recover(self):
        import io
        from unittest.mock import patch
        original = self.b.file_hash
        for fault in ("UNSTABLE", "CORRUPT"):
            for recover in (False, True):
                with self.subTest(fault=fault, recover=recover):
                    log, calls = io.StringIO(), [0]
                    def faulty(path, dir_fd=None):
                        calls[0] += 1
                        value = original(path, dir_fd)
                        relevant = (dir_fd is None) if fault == "UNSTABLE" else (dir_fd is not None)
                        return "0" * 64 if relevant and (not recover or calls[0] <= 2) else value
                    if os.path.exists(self.target): os.unlink(self.target)
                    with patch.object(self.b, "file_hash", side_effect=faulty):
                        ok, detail = self.b.copy_verified(self.file, self.target, 2, log)
                    self.assertEqual(ok, recover)
                    self.assertIn(fault, log.getvalue())
                    if recover:
                        self.assertEqual(self.read(self.target), b"new data")
                    else:
                        self.assertFalse(os.path.lexists(self.target))
                    if recover:
                        self.assertIn("RECOVERED", log.getvalue())

    def test_source_link_and_fifo_never_read(self):
        os.unlink(self.target)
        os.symlink("file", self.src + "/link")
        os.mkfifo(self.src + "/fifo")
        for name in ("link", "fifo"):
            self.assertFalse(self.b.copy_verified(self.src + "/" + name, self.target, 1)[0])
        self.assertFalse(os.path.lexists(self.target))

    def test_final_pass_detects_corruption_deletion_and_type_change(self):
        from unittest.mock import patch
        original = self.b.copy_verified
        for mutation in ("dst-corrupt", "src-delete", "src-fifo", "src-rename", "new-file", "missing-dir"):
            with self.subTest(mutation=mutation):
                self.put(self.file, b"new data")
                if os.path.lexists(self.target): os.unlink(self.target)
                if not os.path.isdir(self.src + "/empty"):
                    os.mkdir(self.src + "/empty")
                def copy(*args, **kw):
                    result = original(*args, **kw)
                    if args[0] != self.file:
                        return result
                    if mutation == "dst-corrupt": self.put(self.target, b"bad")
                    elif mutation == "src-delete": os.unlink(self.file)
                    elif mutation == "src-fifo":
                        os.unlink(self.file)
                        os.mkfifo(self.file)
                    elif mutation == "src-rename": os.rename(self.file, self.src + "/renamed")
                    elif mutation == "new-file": self.put(self.src + "/new", b"extra")
                    elif mutation == "missing-dir": os.rmdir(self.dst + "/empty")
                    return result
                with patch.object(self.b, "copy_verified", side_effect=copy):
                    rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--workers", "1")
                self.assertEqual(rc, 1, output)
                for name in ("file", "renamed", "new"):
                    path = self.src + "/" + name
                    if os.path.lexists(path): os.unlink(path)

    def test_gui_failure_totals_and_final_symlinks(self):
        from unittest.mock import patch
        os.symlink("file", self.src + "/link")
        os.mkdir(self.dst + "/link")
        done, rows = self.gui(initial_failures=2)
        self.assertGreaterEqual(done[2], 3, rows)
        os.rmdir(self.dst + "/link")
        real = self.b.replicate_symlink
        def change(*args, **kw):
            result = real(*args, **kw)
            os.unlink(args[1])
            os.symlink("changed", args[1])
            return result
        with patch.object(self.b, "replicate_symlink", side_effect=change):
            done, rows = self.gui()
        self.assertGreater(done[2], 0, rows)
        self.assertTrue(any("FINAL-" in str(row) for row in rows))

    def test_gui_stale_scan_is_failure(self):
        done, rows = self.gui(jobs=[])
        self.assertGreater(done[2], 0, rows)
        self.assertTrue(any("STALE-SCAN" in str(row) for row in rows))

    def test_missing_source_and_directory_verification(self):
        self.assertEqual(self.b.verify_pair(self.src + "/missing", self.target)[0], "error")
        os.mkdir(self.src + "/empty")
        os.mkdir(self.dst + "/empty")
        self.assertIsNone(self.b.verify_directory(self.src + "/empty", self.dst + "/empty"))
        os.rmdir(self.dst + "/empty")
        self.assertIn("FINAL-MISSING-DIR", self.b.verify_directory(self.src + "/empty", self.dst + "/empty"))

    def test_health_mount_root_and_symlink_resolution(self):
        import io
        import target_health
        from unittest.mock import patch
        mounts = "/dev/root / ext4 ro 0 0\n/dev/data /data ext4 rw 0 0\n"
        with patch("builtins.open", return_value=io.StringIO(mounts)):
            self.assertEqual(target_health.mount_of("/")[:2], ("/", "/dev/root"))
        os.symlink("/data", self.root + "/mount-link")
        with patch("builtins.open", return_value=io.StringIO(mounts)):
            self.assertEqual(target_health.mount_of(self.root + "/mount-link/x")[:2], ("/data", "/dev/data"))

    def test_health_probe_collisions_and_mismatch(self):
        import target_health
        from unittest.mock import patch
        planted = self.dst + "/.safecopy-planted"
        os.symlink(self.file, planted)
        with patch.object(self.b, "_temp_name", return_value=".safecopy-planted"):
            self.assertFalse(target_health.assess(self.dst)[0])
        self.assertTrue(os.path.islink(planted))
        self.assertEqual(self.read(self.file), b"new data")
        with patch.object(target_health, "VERIFY_MB", 1), patch.object(self.b, "file_hash", return_value="wrong"):
            ok, rows = target_health.assess(self.dst)
        self.assertFalse(ok)
        self.assertTrue(any(name == "write-verify" and status == "FAIL" for name, status, _ in rows))

    def test_materialized_space_estimate(self):
        import target_health
        os.link(self.file, self.src + "/hard")
        self.assertEqual(target_health.du(self.src), 8)
        self.assertEqual(target_health.du(self.src, materialized=True), 16)

    def test_system_tree_links_and_verified_failure(self):
        import system_state
        from unittest.mock import patch
        os.mkdir(self.src + "/sub")
        os.symlink("sub", self.src + "/dir-link")
        os.symlink("missing", self.src + "/top-link")
        status, detail = system_state.copy_tree(self.src, self.root + "/bundle")
        self.assertEqual(status, "OK", detail)
        self.assertEqual(os.readlink(self.root + "/bundle/dir-link"), "sub")
        self.assertEqual(system_state.copy_tree(self.src + "/top-link", self.root + "/top")[0], "OK")
        self.assertEqual(os.readlink(self.root + "/top"), "missing")
        with patch.object(self.b, "copy_verified", return_value=(False, "injected corruption")):
            status, detail = system_state.copy_tree(self.src, self.root + "/bad-bundle")
        self.assertEqual(status, "FAIL")
        self.assertIn("injected corruption", detail)

    def test_system_bundle_private_and_refuses_reuse(self):
        import system_state
        from unittest.mock import patch
        def stage(dst, outdir=None):
            self.put(dst + "/restore.sh", b"#!/bin/bash\nset -e\necho restored\n")
            self.put(dst + "/manifest.txt", b"OK fixture\n")
            return dst, [("fixture", "OK", "fixture")]
        with patch.object(system_state, "_collect_stage", side_effect=stage):
            out, results = system_state.collect(self.dst)
            self.assertFalse(any(status == "FAIL" for _, status, _ in results))
            self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)
            r = subprocess.run(["bash", "-n", out + "/restore.sh"], capture_output=True)
            self.assertEqual(r.returncode, 0)
            with self.assertRaises(FileExistsError):
                system_state.collect(self.dst, outdir=out)
        self.assertEqual(self.read(out + "/manifest.txt"), b"OK fixture\n")

    def test_hash_checker_fault_precedence_and_invalid_manifest(self):
        import io
        import update_hashes as hashes
        from unittest.mock import patch
        sums = self.root + "/SHA256SUMS"
        for content in ("bad line\n", ("0" * 64 + "  a\n") * 2):
            self.put(sums, content.encode())
            with patch.object(hashes, "SUMS", sums), patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(hashes.cmd_check(), 1)
        self.put(sums, (("0" * 64 + "  a\n") + ("0" * 64 + "  b\n")).encode())
        self.put(self.root + "/a", b"a")
        self.put(self.root + "/b", b"b")
        for values in ([("1" * 64, False), ("1" * 64, True)], [("1" * 64, True), ("1" * 64, False)]):
            with patch.object(hashes, "SUMS", sums), patch.object(hashes, "HERE", self.root), patch.object(hashes, "TRACKED", ["a", "b"]), patch.object(hashes, "sha_twice", side_effect=values), patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(hashes.cmd_check(), 2)

    def test_interruption_preserves_old_destination(self):
        from unittest.mock import patch
        original = self.b.file_hash
        def interrupted(path, *args, **kwargs):
            if path == self.file:
                raise KeyboardInterrupt
            return original(path, *args, **kwargs)
        with patch.object(self.b, "file_hash", side_effect=interrupted):
            rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--workers", "1")
        self.assertEqual(rc, 130, output)
        self.assertEqual(self.read(self.target), b"old data")
        self.assertFalse(any(name.startswith(".safecopy-") for name in os.listdir(self.dst)))

    def test_long_filename_and_directory_mtime(self):
        os.unlink(self.target)
        name = "x" * 255
        self.put(self.src + "/" + name, b"long")
        os.mkdir(self.src + "/empty")
        stamp = 1_600_000_000_123456789
        os.utime(self.src + "/empty", ns=(stamp, stamp))
        result = run_cli(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.dst + "/" + name), b"long")
        self.assertEqual(os.stat(self.dst + "/empty").st_mtime_ns, stamp)

    def test_source_changes_during_reread(self):
        os.unlink(self.target)
        from unittest.mock import patch
        original = self.b.file_hash
        def changed(path, dir_fd=None):
            if dir_fd is None:
                self.put(self.file, b"changed")
            return original(path, dir_fd)
        with patch.object(self.b, "file_hash", side_effect=changed):
            ok, detail = self.b.copy_verified(self.file, self.target, 1)
        self.assertFalse(ok)
        self.assertIn("unstable source", detail)
        self.assertFalse(os.path.lexists(self.target))

    def test_link_replace_failure_preserves_existing_file(self):
        from unittest.mock import patch
        os.symlink("file", self.src + "/link")
        with patch.object(os, "replace", side_effect=OSError("injected replace failure")):
            self.assertIsNotNone(self.b.replicate_symlink(self.src + "/link", self.target))
        self.assertEqual(self.read(self.target), b"old data")
        self.assertEqual(os.listdir(self.dst), ["file"])

    def test_gui_walk_errors_count_and_log(self):
        from unittest.mock import patch
        original = self.b.iter_tree
        def errors(src, exclude=frozenset(), dst=None, onerror=None):
            if onerror:
                onerror(PermissionError("injected directory error"))
            yield from original(src, exclude, dst, onerror)
        with patch.object(self.b, "iter_tree", side_effect=errors):
            done, rows = self.gui(jobs=[self.file])
        self.assertGreater(done[2], 0, rows)
        self.assertTrue(any("WALK-FAIL" in str(row) for row in rows))

    def test_gui_app_carries_system_failures(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        for crash in (False, True):
            with self.subTest(crash=crash):
                app = self.gui_app()
                app.sysstate = SimpleNamespace(get=lambda: True)
                args = {"side_effect": OSError("injected system crash")} if crash else {"return_value": ("bundle", [("fixture", "FAIL", "injected")])}
                with patch.object(gui.target_health, "assess", side_effect=AssertionError("Start must skip health")) as assess, patch.object(gui.target_health, "du", side_effect=AssertionError("Start must skip health scan")) as du, patch.object(gui.system_state, "collect", **args), patch.object(gui.threading, "Thread", side_effect=lambda target, **kw: SimpleNamespace(start=target)):
                    app.start()
                    assess.assert_not_called()
                    du.assert_not_called()
                done = next(value for kind, value in list(app.q.queue) if kind == "done")
                self.assertGreater(done[2], 0)
                app.log_fh.close()

    def test_health_refuses_readonly_full_and_file_targets(self):
        import target_health
        from types import SimpleNamespace
        from unittest.mock import patch
        for mount, free in ((("/", "/dev/root", "ext4", "ro"), 100), (("/", "/dev/root", "ext4", "rw"), 0)):
            with patch.object(target_health, "mount_of", return_value=mount), patch.object(target_health.shutil, "disk_usage", return_value=SimpleNamespace(free=free)), patch.object(self.b, "_temp_name") as probe:
                self.assertFalse(target_health.assess(self.dst, need_bytes=10)[0])
                probe.assert_not_called()
        self.assertFalse(target_health.assess(self.target)[0])
        self.assertEqual(self.read(self.target), b"old data")
        nested = self.root + "/missing/deep/dst"
        with patch.object(target_health, "VERIFY_MB", 0):
            self.assertTrue(target_health.assess(nested, create=False)[0])
        self.assertFalse(os.path.exists(self.root + "/missing"))

    def test_command_and_luks_failures_are_reported(self):
        import system_state
        from types import SimpleNamespace
        from unittest.mock import patch
        failed = SimpleNamespace(returncode=1, stderr="injected failure", stdout="")
        with patch.object(system_state.subprocess, "run", return_value=failed):
            self.assertEqual(system_state.run(["dpkg", "--get-selections"], self.target)[0], "FAIL")
            self.assertEqual(system_state.run(["crontab", "-l"], self.target)[0], "FAIL")
        self.assertEqual(self.read(self.target), b"old data")
        with patch.object(system_state.shutil, "which", return_value="/tool"), patch.object(system_state.subprocess, "run", return_value=failed):
            self.assertEqual(system_state.backup_luks("/dev/example", self.dst)[0], "FAIL")
        success = SimpleNamespace(returncode=0, stderr="", stdout="header info")
        with patch.object(system_state.shutil, "which", return_value="/tool"), patch.object(system_state.subprocess, "run", side_effect=[success, failed]):
            self.assertEqual(system_state.backup_luks("/dev/example", self.dst)[0], "FAIL")
        with patch.object(system_state.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(system_state.run(["missing-tool"], self.target)[0], "SKIP")

    def test_system_tree_mutation_and_bundle_failure(self):
        import system_state
        from unittest.mock import patch
        original = self.b.copy_verified
        def changed(*args, **kw):
            result = original(*args, **kw)
            self.put(self.src + "/added", b"extra")
            return result
        with patch.object(self.b, "copy_verified", side_effect=changed):
            status, detail = system_state.copy_tree(self.src, self.root + "/changed-bundle")
        self.assertEqual(status, "FAIL")
        self.assertIn("STALE-SCAN", detail)
        with patch.object(system_state, "_collect_stage", return_value=("stage", [])), patch.object(system_state, "copy_tree", return_value=("FAIL", "injected verification failure")):
            _, rows = system_state.collect(self.dst)
        self.assertIn(("bundle-verification", "FAIL", "injected verification failure"), rows)

    def test_hash_write_failure_preserves_old_manifest(self):
        import io
        import update_hashes as hashes
        from unittest.mock import patch
        sums = self.root + "/SHA256SUMS"
        self.put(sums, b"previous manifest")
        for operation in ("replace", "fsync"):
            with patch.object(hashes, "SUMS", sums), patch.object(hashes, "HERE", self.root), patch.object(hashes, "TRACKED", []), patch.object(os, operation, side_effect=OSError("injected error")), patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(hashes.cmd_write(), 1)
            self.assertEqual(self.read(sums), b"previous manifest")
            self.assertFalse(any(name.startswith(".SHA256SUMS-") for name in os.listdir(self.root)))
        with patch.object(hashes, "SUMS", sums), patch.object(hashes, "HERE", self.root), patch.object(hashes, "TRACKED", []), patch.object(hashes.tempfile, "mkstemp", side_effect=PermissionError("injected")), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(hashes.cmd_write(), 1)

    def test_interrupt_cancels_queued_jobs(self):
        import concurrent.futures
        import threading
        from unittest.mock import patch
        for i in range(20):
            self.put(self.src + f"/file-{i}", b"x")
        release = threading.Event()
        calls = []
        def interrupted(*args, **kw):
            calls.append(args[0])
            if len(calls) == 1:
                raise KeyboardInterrupt
            if not release.wait(5):
                raise RuntimeError("shutdown never released active worker")
            return False, "interrupted run"
        real_shutdown = concurrent.futures.ThreadPoolExecutor.shutdown
        def shutdown(pool, *args, **kw):
            release.set()
            return real_shutdown(pool, *args, **kw)
        with patch.object(self.b, "copy_verified", side_effect=interrupted), patch.object(concurrent.futures.ThreadPoolExecutor, "shutdown", new=shutdown):
            rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--workers", "1")
        self.assertEqual(rc, 130, output)
        self.assertLess(len(calls), 21)

    def test_early_interruption_and_unexpected_failure_are_clean(self):
        import target_health
        from unittest.mock import patch
        with patch.object(target_health, "assess", side_effect=KeyboardInterrupt):
            rc, output = self.main(self.src, self.dst)
        self.assertEqual(rc, 130, output)
        with patch.object(self.b.concurrent.futures, "ThreadPoolExecutor", side_effect=RuntimeError("injected pool failure")):
            rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(rc, 1, output)
        self.assertIn("injected pool failure", output)
        self.assertNotIn("Traceback", output)

    def test_final_hash_detects_concurrent_changes(self):
        from unittest.mock import patch
        self.put(self.target, b"new data")
        original = self.b.file_hash
        for path in (self.file, self.target):
            with self.subTest(path=path):
                self.put(self.file, b"new data")
                self.put(self.target, b"new data")
                def changed(name, dir_fd=None):
                    value = original(name, dir_fd)
                    if dir_fd is not None:
                        self.put(path, b"changed after reread")
                    return value
                with patch.object(self.b, "file_hash", side_effect=changed):
                    kind, detail = self.b.verify_pair(self.file, self.target)
                self.assertEqual(kind, "error", detail)
                self.assertIn("changed during verification", detail)

    def test_hash_manifest_publish_verifies_and_roundtrips(self):
        import io
        import update_hashes as hashes
        from unittest.mock import patch
        sums = self.root + "/SHA256SUMS"
        self.put(self.root + "/a", b"fixture")
        with patch.object(hashes, "SUMS", sums), patch.object(hashes, "HERE", self.root), patch.object(hashes, "TRACKED", ["a"]), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(hashes.cmd_write(), 0)
            self.assertEqual(hashes.cmd_check(), 0)
            baseline = self.read(sums)
            for values, expected in ((["0" * 64, "0" * 64], 1), (["0" * 64, "1" * 64], 2)):
                # No tracked inputs here: fault applies to the temporary manifest rereads.
                with patch.object(hashes, "TRACKED", []), patch.object(hashes, "_sha_once", side_effect=values):
                    self.assertEqual(hashes.cmd_write(), expected)
                self.assertEqual(self.read(sums), baseline)
            with patch.object(hashes, "sha_twice", return_value=("0" * 64, False)):
                self.assertEqual(hashes.cmd_write(), 2)
            self.assertEqual(self.read(sums), baseline)
            os.unlink(self.root + "/a")
            self.assertEqual(hashes.cmd_check(), 1)

    def test_cli_options_home_system_and_hash(self):
        os.unlink(self.target)
        import hashlib
        import target_health
        from unittest.mock import patch
        rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--hash", "sha256")
        self.assertEqual(rc, 0, output)
        self.assertEqual(self.b.file_hash(self.target), hashlib.sha256(b"new data").hexdigest())
        with patch.object(self.b, "HOME", self.src):
            rc, output = self.main(self.dst, "--home", "--skip-health", "--no-log")
        self.assertEqual(rc, 0, output)
        with patch.object(self.b.system_state, "collect", return_value=("bundle", [("fixture", "FAIL", "injected")])):
            rc, output = self.main(self.dst, "--system", "--skip-health", "--no-log")
        self.assertEqual(rc, 1, output)
        self.assertIn("SYSSTATE FAIL fixture", output)
        for flag, value in (("--workers", "0"), ("--workers", "33"), ("--retries", "0"), ("--chunk-mb", "65"), ("--verify-mb", "-1")):
            result = run_cli(self.src, self.dst, flag, value)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
        with patch.object(target_health, "assess", return_value=(True, [])) as assess:
            rc, _ = self.main(self.dst, "--health-only", "--skip-health")
            self.assertEqual(rc, 0)
            self.assertFalse(assess.call_args.kwargs["create"])

    def test_gui_done_updates_final_stats_and_closes_log(self):
        import io
        import safe_copy_gui as gui
        from unittest.mock import MagicMock
        app = self.gui_app()
        app.log_fh = io.StringIO()
        app.control = gui.Control()
        app.running = True
        app.q.put(("error", "injected final mismatch"))
        app.q.put(("done", (1, 0, 1, 0.1)))
        handle = app.log_fh
        app.poll()
        app.finalizer.join(1)
        app.poll()
        self.assertFalse(app.running)
        self.assertTrue(handle.closed)
        self.assertIn("failed=1", app.stats.set.call_args.args[0])
        app.bar.__setitem__.assert_called_with("value", 100)

    def test_smart_summary_does_not_confuse_tool_failures(self):
        import target_health
        from types import SimpleNamespace
        from unittest.mock import patch
        for output, expected in (("Read Device Identity failed: permission denied", None),
                                 ("SMART overall-health self-assessment test result: FAILED!", False),
                                 ("SMART Health Status: OK", True),
                                 ("SMART overall-health self-assessment test result: PASSED", True)):
            with self.subTest(output=output), patch.object(target_health.shutil, "which", return_value="/tool"), patch.object(target_health.subprocess, "run", return_value=SimpleNamespace(stdout=output, stderr="")):
                self.assertIs(target_health.smart_status("/dev/example")[0], expected)

    def test_luks_discovery_fallback_and_errors(self):
        import system_state
        from types import SimpleNamespace
        from unittest.mock import patch
        failed = SimpleNamespace(returncode=1, stdout="", stderr="injected failure")
        success = SimpleNamespace(returncode=0, stdout="sda1 crypto_LUKS\n/dev/sdb1 crypto_LUKS\nsda1 crypto_LUKS\n", stderr="")
        with patch.object(system_state.shutil, "which", return_value="/tool"), patch.object(system_state.subprocess, "run", side_effect=[failed, success]):
            self.assertEqual(system_state.luks_devices(), ["/dev/sda1", "/dev/sdb1"])
        with patch.object(system_state.shutil, "which", return_value="/tool"), patch.object(system_state.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(OSError, "discovery inconclusive"):
                system_state.luks_devices()

    def test_destination_file_directory_conflict_keeps_data(self):
        os.mkdir(self.src + "/sub")
        self.put(self.dst + "/sub", b"valuable")
        result = run_cli(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read(self.dst + "/sub"), b"valuable")

    def test_directory_fsync_unsupported_and_io_error(self):
        import errno
        from unittest.mock import patch
        real = os.fsync
        def fsync(fd, code):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(code, "injected directory fsync")
            return real(fd)
        for code, expected in ((errno.EINVAL, True), (errno.EIO, False)):
            if os.path.exists(self.target): os.unlink(self.target)
            with self.subTest(code=code), patch.object(os, "fsync", side_effect=lambda fd: fsync(fd, code)):
                ok, _ = self.b.copy_verified(self.file, self.target, 1)
            self.assertEqual(ok, expected)
            if expected:
                self.assertEqual(self.read(self.target), b"new data")
            else:
                self.assertFalse(os.path.lexists(self.target))

    def test_setid_dropped_if_ownership_would_change_authority(self):
        os.unlink(self.target)
        import io
        from types import SimpleNamespace
        from unittest.mock import patch
        os.chmod(self.file, 0o6755)
        actual = self.b.entry_stat(self.file)
        attrs = {key: getattr(actual, key) for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_atime_ns", "st_mode", "st_uid", "st_gid")}
        attrs.update(st_uid=actual.st_uid + 1, st_gid=actual.st_gid + 1)
        log = io.StringIO()
        original = self.b.entry_stat
        with patch.object(self.b, "entry_stat", side_effect=lambda path: SimpleNamespace(**attrs) if path == self.file else original(path)):
            self.assertTrue(self.b.copy_verified(self.file, self.target, 1, log)[0])
        self.assertEqual(os.stat(self.target).st_mode & 0o6000, 0)
        self.assertIn("CHMOD-WARN", log.getvalue())
        self.assertEqual(self.read(self.target), b"new data")

    def test_system_only_crash_reports_detail_without_log(self):
        from unittest.mock import patch
        with patch.object(self.b.system_state, "collect", side_effect=OSError("injected bundle error")):
            rc, output = self.main(self.dst, "--system", "--skip-health", "--no-log")
        self.assertEqual(rc, 1)
        self.assertIn("FAIL:", output)
        self.assertIn("injected bundle error", output)

    def test_new_log_cannot_overlap_destination_mapping(self):
        os.unlink(self.target)
        result = run_cli(self.src, self.dst, "--skip-health", "--log", self.target)
        self.assertEqual(result.returncode, 1)
        self.assertIn("overlaps copy destination", result.stderr)
        self.assertFalse(os.path.lexists(self.target))
        os.symlink("missing", self.src + "/link")
        result = run_cli(self.src, self.dst, "--skip-health", "--log", self.dst + "/link/run.log")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(os.path.lexists(self.dst + "/link"))

    def test_link_to_source_log_is_replicated(self):
        os.unlink(self.target)
        os.symlink("run.log", self.src + "/log-link")
        result = run_cli(self.src, self.dst, "--skip-health", "--log", self.src + "/run.log")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.dst + "/log-link"), "run.log")
        self.assertFalse(os.path.lexists(self.dst + "/run.log"))

    def test_destination_mount_alias_is_refused_before_file_copy(self):
        from unittest.mock import patch
        os.mkdir(self.src + "/alias")
        original = self.b.same_directory
        def alias(left, right):
            return left == self.src + "/alias" and right == self.dst or original(left, right)
        with patch.object(self.b, "same_directory", side_effect=alias):
            rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(rc, 1, output)
        self.assertIn("destination alias is inside source", output)
        self.assertEqual(self.read(self.target), b"old data")

    def test_source_can_be_inside_destination(self):
        nested = self.dst + "/source"
        os.mkdir(nested)
        self.put(nested + "/nested-file", b"ancestor destination")
        result = run_cli(nested, self.dst, "--skip-health", "--no-log")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.dst + "/nested-file"), b"ancestor destination")

    def test_ancestor_destination_never_overwrites_source(self):
        import io
        import safe_copy_gui as gui
        import system_state
        nested = self.dst + "/source"
        os.makedirs(nested + "/source")
        self.put(nested + "/file", b"original source")
        self.put(nested + "/source/file", b"would overwrite original")
        result = run_cli(nested, self.dst, "--skip-health", "--no-log")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("overlaps source tree", result.stderr)
        self.assertEqual(self.read(nested + "/file"), b"original source")
        q = queue.Queue()
        gui.worker(nested, self.dst, gui.collect(nested), 1, io.StringIO(), q)
        self.assertGreater(next(value for kind, value in list(q.queue) if kind == "done")[2], 0)
        self.assertEqual(self.read(nested + "/file"), b"original source")
        self.assertEqual(system_state.copy_tree(nested, self.dst)[0], "FAIL")
        self.assertEqual(self.read(nested + "/file"), b"original source")

    def test_existing_destination_leaf_link_to_source_is_preserved(self):
        os.unlink(self.target)
        os.symlink(self.file, self.target)
        result = run_cli(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(os.path.islink(self.target))
        self.assertEqual(self.read(self.file), b"new data")
        self.assertEqual(self.read(self.target), b"new data")

    def test_final_directory_type_changes_and_root(self):
        os.mkdir(self.src + "/empty")
        for kind in ("file", "link"):
            path = self.dst + "/" + kind
            if kind == "file":
                self.put(path, b"kept")
            else:
                os.symlink(self.src + "/empty", path)
            self.assertIn("FINAL-MISMATCH", self.b.verify_directory(self.src + "/empty", path))
        self.assertIsNone(self.b.verify_directory(self.src, "/"))

    def test_directory_metadata_failures_warn_without_failing_data(self):
        import io
        from unittest.mock import patch
        log = io.StringIO()
        with patch.object(os, "utime", side_effect=PermissionError("injected metadata failure")):
            self.b.mirror_dir_mtimes(self.src, self.dst, log_fh=log)
        self.assertIn("UTIME-WARN", log.getvalue())
        self.assertEqual(self.read(self.target), b"old data")

class ResumeRegressions(unittest.TestCase):
    setUp = SafetyRegressions.setUp
    put = SafetyRegressions.put
    read = SafetyRegressions.read
    main = SafetyRegressions.main
    gui = SafetyRegressions.gui

    def interrupt_publication(self, damaged=None):
        from unittest.mock import patch
        os.unlink(self.target)
        publish = self.b._publish_noreplace
        def interrupted(*args):
            publish(*args)
            if damaged is not None:
                self.put(self.target, damaged)
            raise KeyboardInterrupt
        with patch.object(self.b, "_publish_noreplace", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.b.copy_verified(self.file, self.target, 1)

    def test_interrupted_destination_recovers_cli_and_gui(self):
        for mode in ("cli", "gui"):
            for damaged in (b"", b"new ", b"new datX", b"wrong extra bytes"):
                with self.subTest(mode=mode, damaged=damaged):
                    self.interrupt_publication(damaged)
                    if mode == "cli":
                        rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--retries", "1")
                        self.assertEqual(rc, 0, output)
                        self.assertIn("RECOVER", output)
                    else:
                        done, rows = self.gui()
                        self.assertEqual(done[2], 0, rows)
                    self.assertEqual(self.read(self.target), b"new data")
                    self.assertFalse(os.path.lexists(self.dst + "/" + self.b._resume_name("file")))

    def test_matching_interrupted_destination_clears_marker(self):
        self.interrupt_publication()
        before = os.stat(self.target)
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(os.listdir(self.dst), ["file"])
        self.put(self.target, b"later unrelated edit")
        self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"later unrelated edit")

    def test_interrupted_marker_does_not_authorize_replaced_destination(self):
        self.interrupt_publication(b"wrong")
        replacement = self.dst + "/replacement"
        self.put(replacement, b"valuable")
        os.replace(replacement, self.target)
        self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"valuable")

    def test_interrupted_marker_requires_same_source(self):
        self.interrupt_publication(b"wrong")
        self.put(self.file, b"different source")
        self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"wrong")

    def test_invalid_interrupted_marker_preserves_destination(self):
        self.interrupt_publication(b"wrong")
        marker = self.dst + "/" + self.b._resume_name("file") + "/pending"
        self.put(marker, b"damaged marker")
        self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"wrong")

    def test_interrupted_marker_link_never_followed(self):
        self.interrupt_publication(b"wrong")
        marker = self.dst + "/" + self.b._resume_name("file") + "/pending"
        os.unlink(marker)
        os.symlink(self.file, marker)
        self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertTrue(os.path.islink(marker))
        self.assertEqual(self.read(self.target), b"wrong")
        self.assertEqual(self.read(self.file), b"new data")

    def test_interrupted_hardlink_publication_recovers(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        os.unlink(self.target)
        unlink = os.unlink
        def interrupted(path, *args, **kwargs):
            if path == "data":
                raise KeyboardInterrupt
            return unlink(path, *args, **kwargs)
        with patch.object(self.b.ctypes, "CDLL", return_value=SimpleNamespace()), \
                patch.object(os, "unlink", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.b.copy_verified(self.file, self.target, 1)
        self.assertEqual(os.stat(self.target).st_nlink, 2)
        self.put(self.target, b"new ")
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"new data")
        self.assertEqual(os.listdir(self.dst), ["file"])

    def test_interrupted_readonly_truncated_destination_recovers(self):
        from unittest.mock import patch
        self.interrupt_publication(b"new ")
        os.chmod(self.target, 0o444)
        original = os.open
        def readonly(path, flags, *args, **kwargs):
            if path == "data" and flags & os.O_RDWR and not flags & os.O_CREAT:
                raise PermissionError("injected read-only saved data")
            return original(path, flags, *args, **kwargs)
        with patch.object(os, "open", side_effect=readonly):
            self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"new data")

    def partial(self, data):
        path = self.dst + "/" + self.b._resume_name("file")
        os.mkdir(path, 0o700)
        self.put(path + "/data", data)
        return path + "/data"

    def test_interrupted_copy_appends_without_rewriting_prefix(self):
        import contextlib
        import io
        from unittest.mock import patch
        os.unlink(self.target)
        original = self.b.open_regular
        calls = [0]
        @contextlib.contextmanager
        def interrupted(path, dir_fd=None):
            with original(path, dir_fd) as f:
                if path == self.file:
                    class Source:
                        def fileno(self): return f.fileno()
                        def read(self, size):
                            calls[0] += 1
                            if calls[0] == 2: raise KeyboardInterrupt
                            return f.read(size)
                    yield Source()
                else:
                    yield f
        with patch.object(self.b, "CHUNK", 4), patch.object(self.b, "open_regular", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.b.copy_verified(self.file, self.target, 1)
        part = self.dst + "/" + self.b._resume_name("file") + "/data"
        self.assertEqual(self.read(part), b"new ")
        before = os.stat(part)
        fdopen = os.fdopen
        writes = []
        def tracked(fd, mode, *args, **kwargs):
            f = fdopen(fd, mode, *args, **kwargs)
            if mode != "r+b": return f
            class Target:
                def __enter__(self): return self
                def __exit__(self, *exc): return f.__exit__(*exc)
                def __getattr__(self, name): return getattr(f, name)
                def write(self, data):
                    writes.append((f.tell(), data))
                    return f.write(data)
            return Target()
        log = io.StringIO()
        with patch.object(os, "fdopen", side_effect=tracked):
            self.assertTrue(self.b.copy_verified(self.file, self.target, 1, log)[0])
        self.assertEqual(writes, [(4, b"data")])
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(self.read(self.target), b"new data")
        self.assertNotIn("RESUME", log.getvalue())
        self.assertEqual(os.listdir(self.dst), ["file"])

    def test_bad_partial_is_preserved_and_copy_restarted(self):
        import io
        os.unlink(self.target)
        part = self.partial(b"wrong")
        log = io.StringIO()
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1, log, rel="file")[0])
        self.assertEqual(self.read(self.target), b"new data")
        self.assertFalse(os.path.lexists(part))
        saved = [name for name in os.listdir(self.dst) if name.startswith(".safecopy-corrupt-")]
        self.assertEqual(len(saved), 1)
        self.assertEqual(self.read(self.dst + "/" + saved[0]), b"wrong")
        self.assertIn("RESTART file:", log.getvalue())
        self.assertIn(saved[0], log.getvalue())

    def test_oversized_partial_is_preserved_and_copy_restarted(self):
        os.unlink(self.target)
        part = self.partial(b"new data extra")
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"new data")
        saved = [name for name in os.listdir(self.dst) if name.startswith(".safecopy-corrupt-")]
        self.assertEqual(len(saved), 1)
        self.assertEqual(self.read(self.dst + "/" + saved[0]), b"new data extra")
        self.assertFalse(os.path.lexists(part))

    def test_corrupted_complete_partial_recovers_cli_and_gui(self):
        for mode in ("cli", "gui"):
            with self.subTest(mode=mode):
                os.unlink(self.target)
                self.partial(b"new datX")
                if mode == "cli":
                    rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log", "--retries", "1")
                    self.assertEqual(rc, 0, output)
                    self.assertIn("RESTART", output)
                else:
                    done, rows = self.gui()
                    self.assertEqual(done[2], 0, rows)
                self.assertEqual(self.read(self.target), b"new data")

    def test_failed_partial_archival_preserves_data(self):
        from unittest.mock import patch
        os.unlink(self.target)
        part = self.partial(b"wrong")
        with patch.object(self.b, "_publish_noreplace", side_effect=OSError("injected archival failure")):
            ok, detail = self.b.copy_verified(self.file, self.target, 1)
        self.assertFalse(ok)
        self.assertIn("injected archival failure", detail)
        self.assertEqual(self.read(part), b"wrong")
        self.assertFalse(os.path.lexists(self.target))

    def test_partial_archive_collision_never_overwrites(self):
        from unittest.mock import patch
        os.unlink(self.target)
        part = self.partial(b"wrong")
        saved = self.dst + "/.safecopy-corrupt-collision"
        self.put(saved, b"keep me")
        with patch.object(self.b.secrets, "token_hex", return_value="collision"):
            self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(saved), b"keep me")
        self.assertEqual(self.read(part), b"wrong")
        self.assertFalse(os.path.lexists(self.target))

    def test_interruption_after_archival_recovers_on_next_run(self):
        os.unlink(self.target)
        self.partial(b"wrong")
        def interrupted(phase, amount):
            if phase == "Preparing file" and any(
                    name.startswith(".safecopy-corrupt-") for name in os.listdir(self.dst)):
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.b.copy_verified(self.file, self.target, 1, progress=interrupted)
        self.assertFalse(os.path.lexists(self.target))
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"new data")
        saved = [name for name in os.listdir(self.dst) if name.startswith(".safecopy-corrupt-")]
        self.assertEqual(len(saved), 1)
        self.assertEqual(self.read(self.dst + "/" + saved[0]), b"wrong")

    def test_repeated_partial_corruption_fails_without_looping(self):
        from unittest.mock import patch
        os.unlink(self.target)
        part = self.partial(b"wrong")
        publish = self.b._publish_noreplace
        def corrupt_again(*args):
            publish(*args)
            self.put(part, b"bad again")
        with patch.object(self.b, "_publish_noreplace", side_effect=corrupt_again) as patched:
            ok, detail = self.b.copy_verified(self.file, self.target, 1)
        self.assertFalse(ok)
        self.assertIn("repeated corruption", detail)
        self.assertEqual(patched.call_count, 1)
        self.assertEqual(self.read(part), b"bad again")
        self.assertFalse(os.path.lexists(self.target))

    def test_partial_links_are_refused(self):
        os.unlink(self.target)
        part = self.partial(b"")
        os.unlink(part)
        for kind in ("symlink", "hardlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink": os.symlink(self.file, part)
                elif kind == "hardlink": os.link(self.file, part)
                else: os.mkfifo(part)
                self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
                self.assertFalse(os.path.lexists(self.target))
                self.assertEqual(self.read(self.file), b"new data")
                os.unlink(part)

    def test_locked_partial_is_preserved(self):
        import fcntl
        os.unlink(self.target)
        part = self.partial(b"new ")
        fd = os.open(os.path.dirname(part), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
            self.assertEqual(self.read(part), b"new ")
        finally:
            os.close(fd)
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])

    def test_existing_conflicts_preserved_cli_and_gui(self):
        from unittest.mock import patch
        before = os.stat(self.target)
        rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log")
        self.assertEqual(rc, 1, output)
        self.assertIn("preserving conflict", output)
        done, _ = self.gui()
        self.assertEqual(done[2], 1)
        self.assertEqual(self.read(self.target), b"old data")
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(os.stat(self.target).st_mtime_ns, before.st_mtime_ns)
        self.put(self.target, b"new data")
        before = os.stat(self.target)
        original_resume = self.b._resume_dir
        def must_skip(fd, name):
            if name == os.path.basename(self.target):
                raise AssertionError("must skip matching data")
            return original_resume(fd, name)
        with patch.object(self.b, "_resume_dir", side_effect=must_skip):
            rc, output = self.main(self.src, self.dst, "--skip-health", "--no-log")
            self.assertEqual(rc, 0, output)
            done, _ = self.gui()
            self.assertEqual(done[2], 0)
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(os.stat(self.target).st_mtime_ns, before.st_mtime_ns)

    def test_publication_race_preserves_new_destination(self):
        from unittest.mock import patch
        os.unlink(self.target)
        publish = self.b._publish_noreplace
        def race(*args):
            self.put(self.target, b"valuable")
            return publish(*args)
        with patch.object(self.b, "_publish_noreplace", side_effect=race):
            self.assertFalse(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(self.read(self.target), b"valuable")
        self.assertEqual(self.read(self.dst + "/" + self.b._resume_name("file") + "/data"), b"new data")

    def test_existing_symlinks_preserved(self):
        os.symlink("missing", self.src + "/link")
        dest = self.dst + "/link"
        os.symlink("different", dest)
        self.assertIsNotNone(self.b.replicate_symlink(self.src + "/link", dest))
        self.assertEqual(os.readlink(dest), "different")
        os.unlink(dest)
        os.symlink("missing", dest)
        before = os.lstat(dest)
        self.assertIsNone(self.b.replicate_symlink(self.src + "/link", dest))
        self.assertEqual(os.lstat(dest).st_ino, before.st_ino)

    def test_readonly_completed_partial_resumes(self):
        os.unlink(self.target)
        os.chmod(self.file, 0o444)
        part = self.partial(b"new data")
        os.chmod(part, 0o444)
        before = os.stat(part)
        self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
        self.assertEqual(os.stat(self.target).st_ino, before.st_ino)
        self.assertEqual(self.read(self.target), b"new data")

    def test_hardlink_fallback_never_clobbers(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        os.unlink(self.target)
        with patch.object(self.b.ctypes, "CDLL", return_value=SimpleNamespace()):
            self.assertTrue(self.b.copy_verified(self.file, self.target, 1)[0])
            self.assertEqual(self.read(self.target), b"new data")
            self.assertEqual(os.listdir(self.dst), ["file"])
            fd = os.open(self.dst, os.O_RDONLY | os.O_DIRECTORY)
            self.put(self.dst + "/other", b"valuable")
            try:
                with self.assertRaises(FileExistsError):
                    self.b._publish_noreplace(fd, "file", fd, "other")
            finally:
                os.close(fd)
        self.assertEqual(self.read(self.dst + "/other"), b"valuable")

    def test_preflight_counts_missing_bytes(self):
        import target_health
        self.assertEqual(target_health.du(self.src, materialized=True, dst=self.dst), 0)
        os.unlink(self.target)
        self.assertEqual(target_health.du(self.src, materialized=True, dst=self.dst), 8)
        self.partial(b"new ")
        self.assertEqual(target_health.du(self.src, materialized=True, dst=self.dst), 4)


class GuiControlRegressions(unittest.TestCase):
    setUp = SafetyRegressions.setUp
    put = SafetyRegressions.put
    read = SafetyRegressions.read
    gui_app = SafetyRegressions.gui_app

    def test_stop_midfile_preserves_prefix_and_resumes(self):
        import io
        import safe_copy_gui as gui
        from unittest.mock import patch
        os.unlink(self.target)
        q, control = queue.Queue(), gui.Control()
        original = self.b.copy_verified
        def interrupted(*args, **kwargs):
            progress = kwargs['progress']
            def report(phase, n):
                progress(phase, n)
                if phase == 'Copying' and n:
                    control.stop()
            kwargs['progress'] = report
            return original(*args, **kwargs)
        with patch.object(self.b, 'CHUNK', 4), patch.object(self.b, 'copy_verified', side_effect=interrupted):
            gui.worker(self.src, self.dst, [self.file], 3, io.StringIO(), q, control=control)
        self.assertIn('stopped', [kind for kind, _ in list(q.queue)])
        self.assertNotIn('done', [kind for kind, _ in list(q.queue)])
        part = self.dst + '/' + self.b._resume_name('file') + '/data'
        self.assertEqual(self.read(part), b'new ')
        self.assertFalse(os.path.exists(self.target))
        q = queue.Queue()
        gui.worker(self.src, self.dst, [self.file], 1, io.StringIO(), q)
        self.assertEqual(self.read(self.target), b'new data')
        done = next(p for kind, p in list(q.queue) if kind == 'done')
        self.assertEqual(done[:3], (1, 0, 0))

    def test_pause_resume_and_stop_while_paused(self):
        import safe_copy_gui as gui
        import threading
        for stop in (False, True):
            with self.subTest(stop=stop):
                control = gui.Control()
                control.pause()
                results = []
                def run():
                    try:
                        control.checkpoint()
                        results.append('continued')
                    except self.b.OperationStopped:
                        results.append('stopped')
                thread = threading.Thread(target=run)
                thread.start()
                with control.condition:
                    self.assertTrue(control.condition.wait_for(lambda: control.waiting, timeout=1))
                self.assertEqual(results, [])
                control.stop() if stop else control.resume()
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertEqual(results, ['stopped' if stop else 'continued'])

    def test_pause_excluded_from_elapsed(self):
        import safe_copy_gui as gui
        import threading
        from unittest.mock import patch
        with patch.object(gui.time, 'monotonic', return_value=100) as clock:
            control = gui.Control()
            clock.return_value = 110
            control.pause()
            clock.return_value = 150
            self.assertEqual(control.elapsed(), 50)  # Pending I/O is still active.
            thread = threading.Thread(target=control.checkpoint)
            thread.start()
            try:
                with control.condition:
                    self.assertTrue(control.condition.wait_for(lambda: control.waiting, timeout=1))
                clock.return_value = 190
                self.assertEqual(control.elapsed(), 50)  # Actual pause time excluded.
            finally:
                control.resume()
                thread.join(1)
            clock.return_value = 200
            self.assertEqual(control.elapsed(), 60)

    def test_final_pass_can_stop(self):
        import io
        import safe_copy_gui as gui
        from unittest.mock import patch
        self.put(self.target, b'new data')
        q, control = queue.Queue(), gui.Control()
        original = self.b.verify_pair
        calls = [0]
        def stop_in_final(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 2:
                control.stop()
            return original(*args, **kwargs)
        with patch.object(self.b, 'verify_pair', side_effect=stop_in_final):
            gui.worker(self.src, self.dst, [self.file], 1, io.StringIO(), q, control=control)
        self.assertIn('stopped', [kind for kind, _ in list(q.queue)])
        self.assertNotIn('done', [kind for kind, _ in list(q.queue)])
        self.assertEqual(self.read(self.target), b'new data')

    def test_eta_reserves_final_reads_and_progress_is_throttled(self):
        import safe_copy_gui as gui
        from unittest.mock import patch
        q = queue.Queue()
        control = gui.Control()
        meter = gui.TransferProgress(q, control)
        meter.total, meter.started = 50, 0
        with patch.object(control, 'elapsed', return_value=10):
            meter.update('Copying', 10, force=True)
            p = q.get()[1]
            self.assertEqual(p['eta'], 40)
            self.assertEqual(p['written'], 10)
            meter.update('Verifying source', 10, force=True)
            meter.update('Verifying saved data', 10, force=True)
            p = list(q.queue)[-1][1]
            self.assertGreater(p['eta'], 0)
            self.assertEqual(p['total'] - p['done'], 20)
        before = q.qsize()
        for _ in range(1000):
            meter.update('Small file phase')
        self.assertEqual(q.qsize(), before)

    def test_health_is_background_and_cancellable(self):
        import threading
        import safe_copy_gui as gui
        from unittest.mock import patch
        app = self.gui_app()
        entered, release = threading.Event(), threading.Event()
        def assess(*args, **kwargs):
            kwargs['progress']('Checking writable probe', 0, 0, None)
            entered.set()
            release.wait(2)
            kwargs['checkpoint']()
            return True, []
        with patch.object(gui.target_health, 'assess', side_effect=assess):
            try:
                app.health()
                self.assertTrue(entered.wait(1))
                self.assertTrue(app.running)
                app.poll()
                self.assertIn('Elapsed', app.timing.set.call_args.args[0])
                app.stop()
            finally:
                release.set()
                app.thread.join(2)
        app.poll()
        self.assertFalse(app.running)
        self.assertIn('STOPPED', app.status.set.call_args.args[0])

    def test_scan_is_background_and_can_stop_before_copy(self):
        import threading
        import safe_copy_gui as gui
        from unittest.mock import patch
        app = self.gui_app()
        entered, release = threading.Event(), threading.Event()
        def scan(*args, **kwargs):
            entered.set()
            release.wait(2)
            kwargs['checkpoint']()
            return []
        with patch.object(gui, 'collect', side_effect=scan), patch.object(gui.target_health, 'assess', side_effect=AssertionError('no automatic health')):
            try:
                app.start()
                self.assertTrue(entered.wait(1))
                app.stop()
            finally:
                release.set()
                app.thread.join(2)
        app.poll()
        if app.finalizing:
            app.finalizer.join(2)
            app.poll()
        self.assertFalse(app.running)
        self.assertEqual(self.read(self.target), b'old data')
        self.assertIsNone(app.log_fh)

    def test_health_reports_steps_and_cleans_probe_on_stop(self):
        import target_health
        from unittest.mock import patch
        phases, rows = [], []
        def progress(phase, done, total, eta):
            phases.append(phase)
            if phase == 'Writing probe' and done:
                raise self.b.OperationStopped()
        before = set(os.listdir(self.dst))
        with patch.object(target_health, 'VERIFY_MB', 1):
            with self.assertRaises(self.b.OperationStopped):
                target_health.assess(self.dst, progress=progress, on_result=rows.append)
        self.assertEqual(set(os.listdir(self.dst)), before)
        self.assertIn('Checking mount', phases)
        self.assertIn('Checking free space', phases)
        self.assertTrue(any(row[0] == 'writable' for row in rows))

    def test_live_health_results_have_counts(self):
        import safe_copy_gui as gui
        app = self.gui_app()
        app.running, app.mode, app.control = True, 'health', gui.Control()
        app.q.put(('health_result', ('mount', 'OK', 'mounted')))
        app.q.put(('health_result', ('smart', 'SKIP', 'unavailable')))
        app.q.put(('health_done', True))
        app.poll()
        self.assertIn('OK 1', app.stats.set.call_args.args[0])
        self.assertIn('Skipped 1', app.stats.set.call_args.args[0])
        self.assertEqual(app.status.set.call_args.args[0], 'HEALTH OK')
        self.assertFalse(app.running)

    def test_smart_stop_kills_and_reaps_process(self):
        import target_health
        from unittest.mock import MagicMock, patch
        process = MagicMock()
        process.poll.return_value = None
        def stop():
            raise self.b.OperationStopped()
        with patch.object(target_health.shutil, 'which', return_value='/tool'), patch.object(target_health.subprocess, 'Popen', return_value=process):
            with self.assertRaises(self.b.OperationStopped):
                target_health.smart_status('/dev/test', checkpoint=stop)
        process.kill.assert_called_once()
        process.communicate.assert_called_once()

    def test_close_waits_for_worker_stop(self):
        import safe_copy_gui as gui
        app = self.gui_app()
        app.running, app.mode, app.control = True, 'copy', gui.Control()
        app.close()
        self.assertTrue(app.control.stopping)
        app.r.destroy.assert_not_called()
        app.q.put(('stopped', (0, 0, 0, 1)))
        app.poll()
        app.r.destroy.assert_called_once()
        self.assertFalse(app.running)

    def test_system_state_cancellation_is_not_swallowed(self):
        import system_state
        from unittest.mock import patch
        calls = [0]
        def checkpoint():
            calls[0] += 1
            if calls[0] == 2:
                raise self.b.OperationStopped()
        with patch.object(system_state, 'run', return_value=('OK', 'test')):
            with self.assertRaises(self.b.OperationStopped):
                system_state._collect_stage(self.root + '/stage', checkpoint=checkpoint)


class GuiInformationRegressions(unittest.TestCase):
    setUp = SafetyRegressions.setUp
    put = SafetyRegressions.put
    read = SafetyRegressions.read
    gui_app = SafetyRegressions.gui_app

    def test_duration_units_and_rounding(self):
        import safe_copy_gui as gui
        for value, expected in ((0, '0s'), (.2, '1s'), (59, '59s'), (60, '1m 0s'),
                                (3661, '1h 1m 1s'), (90061, '1d 1h 1m 1s'),
                                (259200, '3d 0h 0m 0s')):
            self.assertEqual(gui.format_time(value), expected)
        self.assertEqual(gui.format_time(None), 'estimating…')
        self.assertEqual(gui.format_time(float('inf')), 'estimating…')

    def test_eta_uses_separate_device_rates_and_final_pass(self):
        import safe_copy_gui as gui
        from unittest.mock import patch
        control = gui.Control()
        meter = gui.TransferProgress(queue.Queue(), control)
        meter.expected = dict(copy=100, prefix=0, source=200, destination=200)
        meter.total = 500
        meter.accounted = 0
        with patch.object(control, 'elapsed', return_value=0) as clock:
            meter.update('Copying')
            clock.return_value = 10
            meter.update('Copying', 100)
            self.assertIsNone(meter.estimate())  # No measured source/destination rate yet.
            meter.update('Verifying source')
            clock.return_value = 12
            meter.update('Verifying source', 100)
            meter.update('Verifying saved data')
            clock.return_value = 22
            meter.update('Verifying saved data', 100)
            self.assertEqual(meter.estimate(), 12)  # Remaining source 2s + destination 10s.
            meter.retrying = True
            self.assertIsNone(meter.estimate())
            meter.retrying = False
            meter.update('Final / Reading source')
            clock.return_value = 24
            meter.update('Final / Reading source', 100)
            meter.update('Final / Reading destination')
            clock.return_value = 34
            meter.update('Final / Reading destination', 100)
            self.assertIsNone(meter.estimate())  # Metadata still has unknown duration.

    def test_fsync_time_counts_toward_copy_rate(self):
        import safe_copy_gui as gui
        from unittest.mock import patch
        control = gui.Control()
        meter = gui.TransferProgress(queue.Queue(), control)
        meter.accounted = 0
        with patch.object(control, 'elapsed', return_value=0) as clock:
            meter.update('Copying')
            clock.return_value = 1
            meter.update('Copying', 100)
            meter.update('Flushing saved data (waiting for disk)')
            clock.return_value = 11
            meter.update('Verifying source')
        self.assertEqual(meter.seconds['copy'], 11)

    def test_disk_log_has_dates_errors_and_summary_only(self):
        import io
        import re
        import safe_copy_gui as gui
        log = io.StringIO()
        os.unlink(self.target)
        os.symlink('file', self.src + '/link')
        self.b._log(log, 'START source and target')
        q = queue.Queue()
        gui.worker(self.src, self.dst, [self.file], 1, log, q)
        gui.worker(self.src, self.dst, [self.file], 1, log, q)
        self.b._log(log, 'FAIL example')
        self.b._log(log, 'DONE verified=1')
        lines = log.getvalue().splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertIn('START', lines[0])
        self.assertIn('FAIL', lines[1])
        self.assertIn('DONE', lines[2])
        for line in lines:
            self.assertRegex(line, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d ')

    def test_space_refresh_runs_on_minute_timer(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        from unittest.mock import patch, MagicMock
        app = self.gui_app()
        app.space, app.space_busy, app.space_debounce = MagicMock(), False, None
        usage = SimpleNamespace(free=512, total=1024)
        with patch.object(gui.shutil, 'disk_usage', return_value=usage), patch.object(gui.threading, 'Thread', side_effect=lambda target, **kw: SimpleNamespace(start=target)):
            app.space_tick()
        app.r.after.assert_called_with(60000, app.space_tick)
        app.poll()
        self.assertFalse(app.space_busy)
        self.assertIn('512.0 B', app.space.set.call_args.args[0])
        self.assertIn('Updated', app.space.set.call_args.args[0])

    def test_stale_space_result_does_not_replace_new_target(self):
        from unittest.mock import MagicMock
        app = self.gui_app()
        app.space = MagicMock()
        app.refresh_space = MagicMock()
        app.q.put(('space', ('different target', 'stale capacity')))
        app.poll()
        app.space.set.assert_not_called()
        app.refresh_space.assert_called_once()


class PrivilegeRegressions(unittest.TestCase):
    setUp = SafetyRegressions.setUp
    put = SafetyRegressions.put
    read = SafetyRegressions.read

    def test_elevation_commands_are_isolated_and_never_receive_destination(self):
        import system_state as state
        from unittest.mock import patch
        found = {'sudo': '/bin/sudo', 'pkexec': '/bin/pkexec'}
        with patch.object(state.shutil, 'which', side_effect=found.get):
            command = state._elevation_command(True)
            self.assertEqual(command[0], '/bin/pkexec')
            self.assertIn('-I', command)
            self.assertEqual(command[-1], '--privileged-stage')
            self.assertNotIn(self.dst, command)
            with patch.object(state.sys.stdin, 'isatty', return_value=True):
                command = state._elevation_command(False)
            self.assertEqual(command[0], '/bin/sudo')
            self.assertNotIn('-n', command)
        with patch.object(state.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(OSError, 'authentication'):
                state._elevation_command(True)

    @unittest.skipIf(os.geteuid() == 0, "requires an unprivileged requesting user")
    def test_privileged_protocol_handoff_uses_unprivileged_verified_copy(self):
        import system_state as state
        import json
        from unittest.mock import patch
        stage = tempfile.mkdtemp(prefix='safecopy-root-', dir='/tmp')
        self.addCleanup(lambda: os.path.isdir(stage) and __import__('shutil').rmtree(stage))
        self.put(stage + '/protected', b'system snapshot')
        script = "import json,sys; print(json.dumps({'checkpoint':True}),flush=True); assert sys.stdin.readline().strip()=='continue'; print(json.dumps({'result': [" + repr(stage) + ", [['protected','OK','saved']]]}),flush=True)"
        with patch.object(state, '_elevation_command', return_value=[sys.executable, '-c', script]):
            out, results = state.collect(self.dst, elevate=True, graphical=True)
        self.assertEqual(self.read(out + '/protected'), b'system snapshot')
        self.assertEqual(results, [['protected', 'OK', 'saved']])
        self.assertFalse(os.path.exists(stage))
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)

    def test_authentication_denial_is_clear(self):
        import system_state as state
        from unittest.mock import patch
        command = [sys.executable, '-c', 'import sys; print("authentication canceled",file=sys.stderr); sys.exit(126)']
        with patch.object(state, '_elevation_command', return_value=command):
            with self.assertRaisesRegex(OSError, 'authentication canceled'):
                state._privileged_stage(graphical=True)
        self.assertEqual(self.read(self.target), b'old data')

    def test_cancellation_reaches_helper_checkpoint(self):
        import system_state as state
        from unittest.mock import patch
        script = "import json,sys; print(json.dumps({'checkpoint':True}),flush=True); sys.stdin.readline(); print(json.dumps({'progress':'ready to stop'}),flush=True); print(json.dumps({'checkpoint':True}),flush=True); assert sys.stdin.readline().strip()=='stop'; sys.exit(130)"
        stopped = [False]
        def progress(text):
            if text == 'ready to stop': stopped[0] = True
        def checkpoint():
            if stopped[0]: raise self.b.OperationStopped()
        with patch.object(state, '_elevation_command', return_value=[sys.executable, '-c', script]):
            with self.assertRaises(self.b.OperationStopped):
                state._privileged_stage(checkpoint, progress, graphical=True)

    def test_malformed_protocol_does_not_wait_forever(self):
        import system_state as state
        from unittest.mock import patch
        script = 'import sys; print("invalid-json",flush=True); sys.stdin.readline(); sys.exit(1)'
        with patch.object(state, '_elevation_command', return_value=[sys.executable, '-c', script]):
            with self.assertRaisesRegex(OSError, 'Invalid privileged helper response'):
                state._privileged_stage(graphical=True)

    def test_privileged_snapshot_path_and_ownership_checks(self):
        import system_state as state
        with self.assertRaises(OSError):
            state._validate_stage(self.src)
        stage = tempfile.mkdtemp(prefix='safecopy-root-', dir='/tmp')
        self.addCleanup(lambda: __import__('shutil').rmtree(stage))
        os.chmod(stage, 0o755)
        with self.assertRaisesRegex(OSError, 'permissions'):
            state._validate_stage(stage)
        os.chmod(stage, 0o700)
        state._validate_stage(stage)

    def test_root_helper_hands_back_private_stage_without_following_links(self):
        import system_state as state
        import io, json
        from contextlib import redirect_stdout
        from unittest.mock import patch
        import pwd
        user = pwd.getpwuid(os.getuid())
        created = []
        def collect(path, **kwargs):
            created.append(path)
            self.put(path + '/secret', b'protected')
            os.symlink(self.file, path + '/link')
            kwargs['checkpoint']()
            return path, [('secret', 'OK', 'saved')]
        output = io.StringIO()
        with patch.object(state.os, 'geteuid', return_value=0), patch.dict(os.environ, {'SUDO_UID': str(user.pw_uid)}), patch.object(state, '_collect_stage', side_effect=collect), patch.object(state.os, 'chown') as chown, patch.object(state.sys, 'stdin', io.StringIO('continue\ncontinue\ncontinue\ncontinue\n')), redirect_stdout(output):
            self.assertEqual(state._privileged_main(), 0)
        result = json.loads(output.getvalue().splitlines()[-1])['result']
        self.addCleanup(lambda: os.path.isdir(result[0]) and __import__('shutil').rmtree(result[0]))
        self.assertEqual(result[0], created[0])
        self.assertEqual(os.stat(result[0]).st_mode & 0o777, 0o700)
        self.assertTrue(all(call.kwargs == {'follow_symlinks': False} for call in chown.call_args_list))
        self.assertEqual(chown.call_args.args[0], result[0])  # Root directory transferred last.
        self.assertEqual(self.read(self.file), b'new data')

    def test_root_helper_stop_cleans_private_stage(self):
        import system_state as state
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        created = []
        def collect(path, **kwargs):
            created.append(path)
            kwargs['checkpoint']()
        with patch.object(state.os, 'geteuid', return_value=0), patch.dict(os.environ, {'SUDO_UID': str(os.getuid())}), patch.object(state, '_collect_stage', side_effect=collect), patch.object(state.sys, 'stdin', io.StringIO('continue\nstop\n')), redirect_stdout(io.StringIO()):
            self.assertEqual(state._privileged_main(), 130)
        self.assertFalse(os.path.exists(created[0]))

    def test_crontab_permission_error_is_not_reported_absent(self):
        import system_state as state
        from types import SimpleNamespace
        from unittest.mock import patch
        for error, expected in (('permission denied', 'FAIL'), ('no crontab for example', 'SKIP')):
            with patch.object(state.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr=error, stdout='')):
                self.assertEqual(state.run(['crontab', '-l'], self.target)[0], expected)
        self.assertEqual(self.read(self.target), b'old data')


class GuiUsabilityRegressions(unittest.TestCase):
    setUp = SafetyRegressions.setUp
    gui_app = SafetyRegressions.gui_app
    put = SafetyRegressions.put

    def test_system_only_never_scans_source_or_runs_file_worker(self):
        from unittest.mock import patch
        import safe_copy_gui as gui
        app = self.gui_app()
        app.control = gui.Control()
        for status in ("OK", "FAIL"):
            with self.subTest(status=status), patch.object(gui, "collect") as scan, patch.object(gui, "worker") as worker, patch.object(gui.system_state, "collect", return_value=("bundle", [("config", status, "fixture")])) as collect:
                app.copy_run(None, self.dst, frozenset(), True)
                collect.assert_called_once()
                scan.assert_not_called()
                worker.assert_not_called()
                events = []
                while not app.q.empty():
                    events.append(app.q.get())
                self.assertEqual([payload[2] for kind, payload in events if kind == "done"], [int(status == "FAIL")])
                app.log_fh.close()

    def test_unchanged_path_does_not_reset_user_scrolling(self):
        app = self.gui_app()
        app.current.get.return_value = '/already/displayed/path'
        app.set_current('/already/displayed/path')
        app.current.set.assert_not_called()
        app.set_current('/new/path')
        app.current.set.assert_called_once_with('/new/path')

    def test_waiting_pass_does_not_pretend_to_have_byte_progress(self):
        app = self.gui_app()
        app.mode = 'copy'
        snapshot = dict(phase='Flushing saved data (waiting for disk)', path='file',
            done=8, total=40, written=8, speed=0, write_speed=2, eta=None, elapsed=4,
            file_done=0, file_size=8, ok=0, retries=0, failed=0, skipped=0, resumed=0,
            files=0, count=1)
        app.q.put(('transfer', snapshot))
        app.poll()
        self.assertEqual(app.pass_mode, 'indeterminate')
        app.file_bar.start.assert_called_once_with(25)
        self.assertEqual(app.rate_value.set.call_args.args[0], '—')
        snapshot = dict(snapshot, phase='Copying', file_done=4, speed=2, eta=10)
        app.q.put(('transfer', snapshot))
        app.poll()
        self.assertEqual(app.pass_mode, 'determinate')
        app.file_bar.__setitem__.assert_called_with('value', 50)
        self.assertEqual(app.current.set.call_args.args[0], self.file)
        self.assertEqual(app.eta_value.set.call_args.args[0], '10s')

    def test_repeated_stop_is_idempotent(self):
        import safe_copy_gui as gui
        from unittest.mock import MagicMock
        app = self.gui_app()
        app.running, app.mode, app.control = True, 'copy', gui.Control()
        app.activity = MagicMock()
        app.stop()
        app.stop()
        self.assertTrue(app.control.stopping)
        app.activity.assert_called_once()

    def test_completion_and_stop_have_clear_next_action(self):
        app = self.gui_app()
        app.mode = 'copy'
        app.q.put(('done', (1, 0, 0, 1)))
        app.poll()
        self.assertIn('Completed', app.status.set.call_args.args[0])
        app.start_button.configure.assert_called_with(text='Run again')
        self.assertEqual(app.eta_value.set.call_args.args[0], 'Finished')
        self.assertEqual(app.elapsed_value.set.call_args.args[0], '1s')
        app.pass_progress(37)
        app.q.put(('stopped', (1, 0, 0, 2)))
        app.poll()
        app.start_button.configure.assert_called_with(text='Resume copy')
        self.assertEqual(app.eta_value.set.call_args.args[0], 'Stopped')
        self.assertEqual(app.last_pass_value, 37)

    def test_health_probe_total_survives_unknown_smart_phase(self):
        import safe_copy_gui as gui
        app = self.gui_app()
        app.control, app.mode = gui.Control(), 'health'
        app.q.put(('health_progress', ('Second independent probe read', 24, 24, 0)))
        app.poll()
        self.assertEqual(app.written_value.set.call_args.args[0], '24.0 B')
        app.q.put(('health_progress', ('Checking SMART status', 0, 0, None)))
        app.poll()
        self.assertEqual(app.written_value.set.call_args.args[0], '24.0 B')
        self.assertEqual(app.pass_mode, 'indeterminate')

    def test_terminal_error_is_reflected_in_failure_counter(self):
        app = self.gui_app()
        app.mode = 'copy'
        app.q.put(('task_error', 'COPY FAILED: source unavailable'))
        app.poll()
        app.count_values[4].set.assert_called_with('1')
        app.start_button.configure.assert_called_with(text='Try again')
        self.assertIn('COPY FAILED', app.status.set.call_args.args[0])

    def test_slow_log_finalization_keeps_ui_responsive(self):
        import io, threading
        import safe_copy_gui as gui
        entered, release = threading.Event(), threading.Event()
        class SlowLog(io.StringIO):
            def write(self, text):
                entered.set()
                release.wait(2)
                return super().write(text)
        app = self.gui_app()
        app.control, app.running, app.mode = gui.Control(), True, 'copy'
        handle = app.log_fh = SlowLog()
        try:
            app.finish('DONE verified=1', complete=True)
            self.assertTrue(entered.wait(1))
            app.poll()
            self.assertTrue(app.running)
            self.assertTrue(app.finalizing)
            self.assertEqual(app.eta_value.set.call_args.args[0], 'Finalizing…')
            app.close()
            app.r.destroy.assert_not_called()
        finally:
            release.set()
            app.finalizer.join(2)
        app.poll()
        self.assertFalse(app.running)
        self.assertFalse(app.finalizing)
        self.assertTrue(handle.closed)
        self.assertEqual(app.eta_value.set.call_args.args[0], 'Finished')
        app.r.destroy.assert_called_once()

    def test_background_space_and_opener_report_decode_errors(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        from unittest.mock import patch
        app = self.gui_app()
        app.space_busy = False
        app.closing = False
        app.dst.get.return_value = self.dst
        immediate = lambda target, **kw: SimpleNamespace(start=target)
        with patch.object(gui.threading, "Thread", side_effect=immediate), patch.object(gui.shutil, "disk_usage", side_effect=UnicodeError("invalid space result")):
            app.refresh_space()
        kind, (_, detail) = app.q.get_nowait()
        self.assertEqual(kind, "space")
        self.assertIn("unavailable", detail)
        with patch.object(gui.threading, "Thread", side_effect=immediate), patch.object(gui.shutil, "which", return_value="/tool"), patch.object(gui.subprocess, "run", side_effect=UnicodeError("invalid desktop output")):
            app.open_path(self.dst)
        self.assertIn("OPEN-FAIL", app.q.get_nowait()[1])

    def test_file_opener_receives_literal_path_and_reports_failure(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        from unittest.mock import patch
        app = self.gui_app()
        path = self.dst + '/a ; $(no-shell) — file.log'
        with patch.object(gui.shutil, 'which', return_value='/usr/bin/xdg-open'), patch.object(gui.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr='cannot open', stdout='')) as run, patch.object(gui.threading, 'Thread', side_effect=lambda target, **kw: SimpleNamespace(start=target)):
            app.open_path(path)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/xdg-open', path])
        self.assertFalse(run.call_args.kwargs.get('shell', False))
        self.assertIn('OPEN-FAIL', app.q.get()[1])


class AuditBoundaryRegressions(unittest.TestCase):
    def test_cli_preflight_io_error_has_clean_failure(self):
        import contextlib
        import io
        import safe_copy as backend
        from unittest.mock import patch
        error = io.StringIO()
        with tempfile.TemporaryDirectory() as root:
            src, dst = root + "/source", root + "/destination"
            os.mkdir(src)
            with patch.object(sys, "argv", ["safe_copy.py", src, dst]), patch.object(backend.target_health, "du", side_effect=OSError("injected preflight failure")), contextlib.redirect_stderr(error):
                with self.assertRaises(SystemExit) as result:
                    backend.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn("injected preflight failure", error.getvalue())

    def test_missing_system_output_directory_is_failure_not_missing_tool(self):
        import system_state
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root, patch.object(system_state.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="inventory", stderr="")):
            status, detail = system_state.run(["fixture-tool"], root + "/missing/output")
        self.assertEqual(status, "FAIL")
        self.assertNotIn("not installed", detail)

    def test_log_accepts_non_utf8_filesystem_names(self):
        import safe_copy as backend
        with tempfile.TemporaryDirectory() as root:
            path = root + "/run.log"
            with backend.open_log(path) as log:
                backend._log(log, "FAIL " + os.fsdecode(b"bad-\xff-name"))
            with open(path, encoding="utf-8") as log:
                self.assertIn("bad-\\udcff-name", log.read())

    def test_privileged_helper_bad_encoding_and_early_eof_do_not_hang(self):
        scripts = [
            "import sys; sys.stdout.buffer.write(b'\\xff\\n'); sys.stdout.buffer.flush(); sys.stdin.readline()",
            "import os,sys; os.close(1); sys.stdin.readline()",
        ]
        for helper in scripts:
            probe = ("import sys,system_state as s\n"
                     "s._elevation_command = lambda graphical: [sys.executable, '-c', " + repr(helper) + "]\n"
                     "try: s._privileged_stage(graphical=True)\n"
                     "except OSError: print('clean failure')\n"
                     "else: raise AssertionError('invalid helper accepted')\n")
            with self.subTest(helper=helper):
                result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("clean failure", result.stdout)
                self.assertNotIn("Exception in thread", result.stderr)

    def test_smart_decode_error_is_inconclusive(self):
        import target_health
        from unittest.mock import patch
        with patch.object(target_health.shutil, "which", return_value="/tool"), patch.object(target_health.subprocess, "run", side_effect=UnicodeError("invalid SMART output")):
            status, detail = target_health.smart_status("/dev/example")
        self.assertIsNone(status)
        self.assertIn("invalid SMART output", detail)


class GuiLayoutRegressions(unittest.TestCase):
    def setUp(self):
        if os.environ.get("SAFECOPY_TK_TESTS") != "1":
            self.skipTest("Set SAFECOPY_TK_TESTS=1 under Xvfb to run display geometry checks")
        import tkinter as tk
        import safe_copy_gui as gui
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.fail(f"SAFECOPY_TK_TESTS=1 requires a working Tk display: {e}")
        self.addCleanup(self.root.destroy)
        self.callback_errors = []
        self.root.report_callback_exception = lambda typ, value, tb: self.callback_errors.append(value)
        self.app = gui.App(self.root)
        self.root.update()

    def positions(self):
        return [(w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height())
                for w in (self.app.bar, self.app.file_bar, self.app.path_entry,
                          self.app.errs, self.app.space_entry, self.app.log_entry,
                          self.app.start_button, self.app.pause_button)]

    def test_combobox_popdown_focus_wheel_and_choice_help(self):
        from unittest.mock import patch
        import safe_copy_gui as gui
        for selector in self.app.readonly_choices:
            self.root.tk.call("ttk::combobox::Post", str(selector))
            self.root.update()
            popdown = self.root.tk.call("ttk::combobox::PopdownWindow", str(selector))
            internal = popdown + ".f.l"
            # Tk creates these windows without corresponding Python widget objects.
            self.root.tk.call("event", "generate", internal, "<FocusIn>")
            self.root.tk.call("event", "generate", internal, "<MouseWheel>", "-delta", 120)
            self.root.tk.call("event", "generate", internal, "<Button-4>")
            self.root.tk.call("event", "generate", internal, "<Button-5>")
            self.root.update()
            self.root.tk.call("ttk::combobox::Unpost", str(selector))
            row = selector.grid_info()["row"]
            label = selector.master.grid_slaves(row=row, column=2)[0]
            descriptions = set()
            with patch.object(gui.messagebox, "showinfo") as help_dialog:
                for value in selector["values"]:
                    selector.set(value)
                    selector.event_generate("<<ComboboxSelected>>")
                    self.root.update()
                    descriptions.add(self.root.getvar(label.cget("textvariable")))
                    selector.master.grid_slaves(row=row, column=3)[0].invoke()
                    self.assertIn(value + ":", help_dialog.call_args.args[1])
                    selector.focus_force()
                    selector.event_generate("<F1>")
                    self.root.update()
                self.assertEqual(help_dialog.call_count, 2 * len(selector["values"]))
            self.assertEqual(len(descriptions), len(selector["values"]))
        self.assertFalse(self.callback_errors)

    def test_long_paths_messages_and_numbers_do_not_move_layout(self):
        before = self.positions()
        app = self.app
        path = '/source/' + 'long path — directory/' * 80 + 'archive.tar.gz'
        app.set_current(path)
        app.log_info.set('/backup/' + 'long log directory/' * 100 + 'run.log')
        app.space.set('Target free space unavailable: ' + 'device error ' * 200)
        app.status.set(('Very long phase text\n' * 40) + 'details remain in activity')
        app.timing.set('Waiting for current I/O; ' * 100)
        app.eta_value.set('123d 23h 59m 59s')
        app.elapsed_value.set('123d 23h 59m 59s')
        app.rate_value.set('999.9 GiB/s')
        app.written_value.set('999.9 TiB')
        app.show_counts((1000000, 1000000, 1000000, 1000, 1000))
        self.root.update()
        self.assertEqual(before, self.positions())
        self.assertEqual(app.current.get(), path)
        app.copy_text(app.current.get())
        self.assertEqual(self.root.clipboard_get(), path)
        app.path_entry.xview_moveto(0)
        app.set_current(path)
        self.root.update()
        self.assertEqual(app.path_entry.xview()[0], 0)
        self.assertFalse(self.callback_errors)

    def test_controls_and_activity_remain_accessible(self):
        app = self.app
        self.assertGreaterEqual(app.errs.winfo_height(), 80)
        self.assertTrue(self.root.bind('<Control-Return>'))
        self.assertTrue(self.root.bind('<Control-p>'))
        self.assertTrue(self.root.bind('<Escape>'))
        app.mode = 'copy'
        app.busy(True)
        self.assertTrue(all(str(entry['state']) == 'readonly' for entry in app.path_inputs))
        app.busy(False)
        self.assertTrue(all(str(entry['state']) == 'normal' for entry in app.path_inputs))
        footer = self.root.pack_slaves()[0]
        self.assertGreater(footer.winfo_height(), 0)
        self.assertLessEqual(footer.winfo_y() + footer.winfo_height(), self.root.winfo_height())
        self.assertFalse(self.callback_errors)


    def test_resize_and_enlarged_fonts_keep_actions_accessible(self):
        import tkinter.font as tkfont
        font = tkfont.nametofont("TkDefaultFont")
        old_size = font.cget("size")
        try:
            font.configure(size=16)
            self.root.geometry("1100x620")
            self.root.update()
            for button in self.app.start_button.master.winfo_children():
                self.assertGreaterEqual(button.winfo_rootx(), self.root.winfo_rootx())
                self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), self.root.winfo_rootx() + self.root.winfo_width())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), self.root.winfo_rooty() + self.root.winfo_height())
            self.assertGreaterEqual(self.app.errs.winfo_height(), 80)
            self.assertFalse(self.callback_errors)
        finally:
            font.configure(size=old_size)

    def test_malformed_restore_receipt_does_not_stop_dialog_polling(self):
        import json
        import time
        import tkinter as tk
        from tkinter import ttk
        from types import SimpleNamespace
        from unittest.mock import patch
        import restore_gui
        import restore_packages as packages
        def descendants(widget):
            return [child for direct in widget.winfo_children() for child in [direct] + descendants(direct)]
        def wait_until(predicate):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                self.root.update()
                if predicate():
                    return
                time.sleep(.01)
            self.fail("Restore dialog did not process expected result")
        row = dict(packages.validate_row(dict(manager="apt", id="editor", manual=True)), classification="unknown")
        with tempfile.TemporaryDirectory() as directory:
            receipt = directory + "/result.json"
            with patch.object(restore_gui.filedialog, "askdirectory", return_value=directory), patch.object(packages, "load", return_value=([row], {}, packages.empty_baseline())), patch.object(packages.Destination, "status", return_value=("available", "fixture")), patch.object(packages, "launch_terminal", return_value=(SimpleNamespace(), "plan", receipt)):
                restore_gui.show(self.app)
                win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
                widgets = descendants(win)
                buttons = {w.cget("text"): w for w in widgets if isinstance(w, ttk.Button)}
                buttons["Choose bundle…"].invoke()
                tree = next(w for w in widgets if isinstance(w, ttk.Treeview))
                wait_until(lambda: bool(tree.get_children()) and tree.item("apt:editor", "values")[4] == "fixture")
                buttons["Select visible"].invoke()
                buttons["Open installation terminal"].invoke()
                with open(receipt, "w") as f:
                    json.dump([], f)
                def status_contains(text):
                    return any(text in str(self.root.getvar(w.cget("textvariable"))) for w in widgets
                               if isinstance(w, ttk.Label) and w.cget("textvariable"))
                wait_until(lambda: status_contains("Cannot read installation result") or bool(self.callback_errors))
                self.assertFalse(self.callback_errors)
                with open(receipt, "w") as f:
                    json.dump(dict(status="complete"), f)
                wait_until(lambda: status_contains("Installation result: complete"))
                win.destroy()
        self.assertFalse(self.callback_errors)

    def test_dialogs_fit_and_restore_selections_survive_filtering(self):
        import time
        import tkinter as tk
        from tkinter import ttk
        from unittest.mock import patch
        import restore_gui
        import restore_packages
        import policy_gui
        def descendants(widget):
            return [child for direct in widget.winfo_children() for child in [direct] + descendants(direct)]
        with patch.object(restore_gui.filedialog, "askdirectory", return_value="/fixture"), patch.object(restore_packages, "load", return_value=([
            dict(restore_packages.validate_row(dict(manager="apt", id="alpha", manual=True)), classification="unknown"),
            dict(restore_packages.validate_row(dict(manager="apt", id="beta", manual=True)), classification="unknown")
        ], {}, restore_packages.empty_baseline())), patch.object(restore_packages.Destination, "status", return_value=("available", "fixture")):
            restore_gui.show(self.app)
            self.root.update()
            win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
            widgets = descendants(win)
            choose = next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "Choose bundle…")
            choose.invoke()
            tree = next(w for w in widgets if isinstance(w, ttk.Treeview))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                self.root.update()
                if tree.get_children() and all(tree.item(key, "values")[4] == "fixture" for key in tree.get_children()):
                    break
                time.sleep(.01)
            self.assertEqual(len(tree.get_children()), 2)
            self.assertTrue(all(tree.item(key, "values")[0] == "" for key in tree.get_children()))
            entry = next(w for w in widgets if isinstance(w, ttk.Entry) and not isinstance(w, ttk.Combobox))
            entry.insert(0, "alpha")
            self.root.update()
            select = next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "Select visible")
            select.invoke()
            entry.delete(0, "end")
            entry.insert(0, "beta")
            self.root.update()
            output = next(w for w in widgets if isinstance(w, tk.Text))
            self.assertIn("alpha", output.get("1.0", "end"))
            self.assertNotIn("beta", output.get("1.0", "end"))
            entry.delete(0, "end")
            self.root.update()
            self.assertEqual(tree.item("apt:alpha", "values")[0], "yes")
            self.assertEqual(tree.item("apt:beta", "values")[0], "")
            self.assertLessEqual(win.winfo_width(), self.root.winfo_screenwidth())
            self.assertLessEqual(win.winfo_height(), self.root.winfo_screenheight())
            win.event_generate("<<Close>>")
            win.destroy()
        policy_gui.show(self.app)
        self.root.update()
        win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        self.assertLessEqual(win.winfo_height(), self.root.winfo_screenheight())
        win.destroy()
        self.assertFalse(self.callback_errors)


from test_features import PriorityRegressions, PackageRestoreRegressions

if __name__ == "__main__":
    unittest.main(verbosity=2)
