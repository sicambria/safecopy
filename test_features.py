"""Priority, selective restore and trust-boundary regressions; no real installs."""
import contextlib
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import copy_policy
import restore_packages as packages
import safe_copy as backend


class PriorityRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.src, self.dst = (os.path.join(self.temp.name, name) for name in ("source", "target"))
        os.mkdir(self.src)
        os.mkdir(self.dst)
        self.put("document", b"valuable")
        self.put(".cache/payload", b"downloadable")
        self.put(".local/share/Trash/files/recovery", b"unique")

    def put(self, path, data):
        path = os.path.join(self.src, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def files(self, policy):
        return {os.path.relpath(os.path.join(root, name), self.src)
                for root, dirs, files in backend.iter_tree(self.src, policy) for name in files}

    def test_profiles_refuse_symlinks_fifos_and_excessive_nesting(self):
        path = self.temp.name + "/profile.json"
        copy_policy.save(path, copy_policy.defaults())
        os.symlink(path, path + ".link")
        with self.assertRaises(OSError):
            copy_policy.load(path + ".link")
        os.mkfifo(path + ".fifo")
        result = subprocess.run([sys.executable, "-c", "import copy_policy,sys; copy_policy.load(sys.argv[1])", path + ".fifo"], capture_output=True, timeout=3)
        self.assertNotEqual(result.returncode, 0)
        with open(path, "w") as f:
            f.write("[" * 100000 + "]" * 100000)
        with self.assertRaises(ValueError):
            copy_policy.load(path)

    def test_first_scan_and_estimate_never_enter_deferred_tree(self):
        import target_health
        policy = copy_policy.Policy(self.src, kind="home")
        real_walk = os.walk
        def guarded(*args, **kwargs):
            for row in real_walk(*args, **kwargs):
                self.assertNotIn("/.cache", row[0])
                yield row
        with patch.object(backend.os, "walk", guarded):
            self.assertEqual(self.files(policy), {"document", ".local/share/Trash/files/recovery"})
            self.assertEqual(target_health.du(self.src, policy), len(b"valuableunique"))

    def test_scoped_rules_keep_app_data_and_unknown_files(self):
        root = copy_policy.Policy(self.src, kind="system")
        cases = {"home/a/.var/app/org.a.App/cache/x": "later",
                 "home/a/.var/app/org.a.App/data/database": "first",
                 "home/a/.var/app/org.a.App/config/settings": "first",
                 "var/snap/app/common/db": "first", "var/lib/docker/volumes/db": "first",
                 "usr/local/bin/custom": "first", "var/lib/flatpak/repo/config": "first",
                 "var/lib/flatpak/repo/objects/aa/x": "later", "proc/self/mem": "skip",
                 "var/tmp/unsaved": "first", "var/lib/snapd/snapshots/backup.zip": "first"}
        for path, action in cases.items():
            with self.subTest(path=path):
                self.assertEqual(root.action(path), action)
        self.assertEqual(copy_policy.Policy(self.src, kind="folder").action("var/cache/database"), "first")

    def test_offline_home_does_not_use_host_xdg_cache(self):
        with patch.dict(os.environ, XDG_CACHE_HOME=self.src + "/documents"):
            policy = copy_policy.Policy(self.src, kind="home")
            self.assertEqual(policy.action("documents/unique"), "first")

    def test_profile_validation_and_skip(self):
        for profile in ({}, {"version": 2, "categories": {}}, {"version": 1, "categories": {"unknown": "skip"}}, {"version": 1, "categories": {"trash": "delete"}}):
            with self.assertRaises(ValueError):
                copy_policy.validate(profile)
        profile = copy_policy.defaults()
        profile["categories"]["user-cache"] = "skip"
        policy = copy_policy.Policy(self.src, profile, "home", "all")
        self.assertNotIn(".cache/payload", self.files(policy))
        copy_policy.save(self.temp.name + "/settings/profile.json", profile)
        self.assertEqual(copy_policy.load(self.temp.name + "/settings/profile.json"), profile)

    def test_cli_verifies_first_before_copying_later_and_can_resume(self):
        events = []
        copy, verify = backend.copy_verified, backend.verify_pair
        def copied(src, *args, **kwargs):
            events.append(("copy", os.path.relpath(src, self.src)))
            return copy(src, *args, **kwargs)
        def verified(src, *args, **kwargs):
            events.append(("verify", os.path.relpath(src, self.src)))
            return verify(src, *args, **kwargs)
        args = ["safe_copy.py", self.src, self.dst, "--source-kind", "home", "--skip-health", "--no-log", "--workers", "1"]
        with patch.object(sys, "argv", args), patch.object(backend, "copy_verified", copied), patch.object(backend, "verify_pair", verified), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as result:
                backend._main()
        self.assertEqual(result.exception.code, 0)
        self.assertLess(events.index(("verify", "document")), events.index(("copy", ".cache/payload")))
        reports = [name for name in os.listdir(self.dst) if name.endswith("-result.json")]
        with open(os.path.join(self.dst, reports[0])) as f:
            self.assertEqual(json.load(f)["completed_passes"], ["first", "later"])
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as result:
                backend._main()
        self.assertEqual(result.exception.code, 0)

    def test_custom_first_exception_is_reachable_under_later_parent(self):
        self.put(".cache/unique/notes", b"recovery")
        profile = copy_policy.defaults()
        profile["rules"] = [dict(path=".cache/unique", action="first")]
        policy = copy_policy.Policy(self.src, profile, "home", "first")
        self.assertIn(".cache/unique/notes", self.files(policy))
        self.assertNotIn(".cache/payload", self.files(policy))
        for path in ("../outside", "/absolute", "a/../b", "", "a//b"):
            profile["rules"] = [dict(path=path, action="skip")]
            with self.subTest(path=path), self.assertRaises(ValueError):
                copy_policy.validate(profile)

    def gui_copy(self, profile=None):
        import safe_copy_gui as gui
        app = gui.App.__new__(gui.App)
        app.q, app.control, app.log_fh = queue.Queue(), gui.Control(), None
        app.emit_stage = lambda *args: None
        try:
            app.copy_run(self.src, self.dst, copy_policy.Policy(self.src, profile, "home", "all"), False)
        finally:
            if app.log_fh:
                app.log_fh.close()
        return app

    def test_gui_runs_both_passes_and_stale_scan_is_pass_scoped(self):
        app = self.gui_copy()
        done = []
        while not app.q.empty():
            kind, payload = app.q.get()
            if kind == "done":
                done.append(payload)
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0][2], 0)
        self.assertTrue(os.path.isfile(self.dst + "/.cache/payload"))

    def test_first_failure_prevents_later_without_removing_conflict(self):
        with open(self.dst + "/document", "wb") as f:
            f.write(b"conflict")
        app = self.gui_copy()
        self.assertFalse(os.path.exists(self.dst + "/.cache/payload"))
        with open(self.dst + "/document", "rb") as f:
            self.assertEqual(f.read(), b"conflict")
        self.assertTrue(any(kind == "done" and payload[2] > 0 for kind, payload in list(app.q.queue)))

    def test_later_space_failure_keeps_first_and_reports_failure(self):
        import safe_copy_gui as gui
        from types import SimpleNamespace
        with patch.object(gui.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            app = self.gui_copy()
        self.assertTrue(os.path.isfile(self.dst + "/document"))
        self.assertFalse(os.path.exists(self.dst + "/.cache/payload"))
        self.assertTrue(any(kind == "done" and payload[2] > 0 for kind, payload in list(app.q.queue)))

    def test_symlink_to_deferred_directory_is_never_followed(self):
        os.symlink(".cache", self.src + "/alias")
        app = self.gui_copy()
        self.assertTrue(os.path.islink(self.dst + "/alias"))
        self.assertFalse(any(kind == "error" for kind, _ in list(app.q.queue)))


class PackageRestoreRegressions(unittest.TestCase):
    def row(self, manager="apt", **fields):
        return packages.validate_row(dict(manager=manager, id="editor", manual=True, **fields))

    def test_snap_metadata_rejects_malformed_response(self):
        from unittest.mock import MagicMock
        for data in (None, {}, {"result": None}, {"result": [None]}, {"result": [{}]}, {"result": [{"name": []}]}):
            connection = MagicMock()
            response = connection.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(data).encode()
            with self.subTest(data=data), patch.object(packages, "_SnapConnection", return_value=connection):
                with self.assertRaises(ValueError):
                    packages.snap_metadata()
                connection.close.assert_called_once()
        for row in ({"name": "editor", "summary": None}, {"name": "editor", "type": []}, {"name": "editor", "tracking-channel": 1}):
            response.read.return_value = json.dumps({"result": [row]}).encode()
            with self.subTest(row=row), patch.object(packages, "_SnapConnection", return_value=connection), self.assertRaises(ValueError):
                packages.snap_metadata()

    def test_destination_blocks_decode_errors_and_empty_snap_channels(self):
        destination = packages.Destination()
        with patch.object(packages.shutil, "which", return_value="/tool"), patch.object(destination, "ask", side_effect=UnicodeError("invalid tool output")):
            self.assertEqual(destination.status(self.row())[0], "blocked")
        for version in ("–", "↑", "-", "1.2"):
            with self.subTest(version=version), patch.object(packages.shutil, "which", return_value="/tool"), patch.object(destination, "ask", side_effect=["Name Version Rev Tracking Publisher Notes\n", "channels:\n  latest/stable: " + version]):
                self.assertEqual(destination.status(self.row("snap"))[0], "available" if version == "1.2" else "blocked")

    def test_inventory_excessive_nesting_is_validation_error(self):
        with tempfile.TemporaryDirectory() as root:
            path = root + "/packages.json"
            with open(path, "w") as f:
                f.write("[" * 100000 + "]" * 100000)
            with self.assertRaises(ValueError):
                packages.read_json(path)

    def test_missing_baseline_does_not_treat_manual_as_added(self):
        row = self.row()
        self.assertEqual(packages.classification(row, packages.empty_baseline()), "unknown")
        baseline = dict(version=1, managers=["apt"], packages=["apt:base"])
        self.assertEqual(packages.classification(row, baseline), "added")
        baseline["packages"].append("apt:editor")
        self.assertEqual(packages.classification(row, baseline), "original")

    def test_command_arguments_reject_injection_and_removal_suffixes(self):
        for value in ("--purge", "editor-", "pkg;touch /tmp/x", "$(id)", "foo=1", "foo\nbar", "../local.deb"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                packages.commands([dict(manager="apt", id=value)])
        apt = packages.commands([self.row(architecture="amd64")])[0]
        self.assertEqual(apt, ["sudo", "apt", "install", "--no-remove", "editor:amd64"])
        self.assertNotIn("-y", apt)

    def test_scope_and_unconfined_snap_choices_are_preserved(self):
        snap = self.row("snap", channel="2/stable", confinement="classic")
        with self.assertRaises(ValueError):
            packages.commands([snap])
        self.assertIn("--classic", packages.commands([snap], True)[0])
        for scope in ("user", "system", "custom"):
            row = self.row("flatpak", scope=scope, architecture="x86_64", branch="stable", origin="flathub")
            cmd = packages.commands([row])[0]
            self.assertEqual(cmd[0] == "sudo", scope != "user")
            self.assertIn("app/editor/x86_64/stable", cmd)
            self.assertIn("--" + scope if scope in ("user", "system") else "--installation=custom", cmd)

    def test_legacy_inventory_stays_unknown_and_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/apt")
            with open(root + "/apt/apt-manual.txt", "w") as f:
                f.write("editor:amd64\n")
            rows, _, _ = packages.load(root)
            self.assertEqual(rows[0]["classification"], "unknown")
            os.symlink("apt/apt-manual.txt", root + "/packages.json")
            with self.assertRaises(OSError):
                packages.load(root)

    def test_destination_blocks_missing_remotes_and_foreign_arch(self):
        destination = packages.Destination()
        with patch.object(packages.shutil, "which", return_value="/tool"), patch.object(destination, "ask", side_effect=["amd64", ""]):
            state, detail = destination.status(self.row(architecture="arm64"))
        self.assertEqual(state, "blocked")
        self.assertIn("Architecture", detail)
        row = self.row("flatpak", scope="user", architecture="x86_64", branch="stable", origin="missing")
        with patch.object(packages.shutil, "which", return_value="/tool"), patch.object(destination, "ask", side_effect=["", "flathub\thttps://flathub.org/repo"]):
            self.assertEqual(destination.status(row)[0], "blocked")

    def test_destination_rejects_remote_with_same_name_and_different_url(self):
        row = self.row("flatpak", scope="user", architecture="x86_64", branch="stable", origin="flathub", origin_url="https://original.invalid/repo")
        destination = packages.Destination()
        with patch.object(packages.shutil, "which", return_value="/tool"), patch.object(destination, "ask", side_effect=["", "flathub\thttps://different.invalid/repo"]):
            self.assertIn("differs", destination.status(row)[1])

    def test_execution_simulates_then_stops_on_first_failed_command(self):
        rows = [self.row(), self.row("snap")]
        with patch.object(packages.Destination, "status", return_value=("available", "fixture")), patch.object(packages, "query") as query, patch.object(packages.subprocess, "call", return_value=1) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(packages.execute(rows), 1)
        self.assertIn("--simulate", query.call_args.args[0])
        self.assertIn("--no-remove", query.call_args.args[0])
        self.assertEqual(call.call_count, 1)
        self.assertFalse(call.call_args.kwargs.get("shell", False))

    def test_no_terminal_falls_back_without_writing_selection(self):
        with patch.object(packages.shutil, "which", return_value=None), patch.object(packages.tempfile, "mkdtemp") as mkdir:
            with self.assertRaises(OSError):
                packages.launch_terminal([self.row()])
            mkdir.assert_not_called()

    def test_terminal_uses_private_data_and_argument_array(self):
        from types import SimpleNamespace
        with patch.object(packages.shutil, "which", side_effect=lambda name: "/usr/bin/xterm" if name == "xterm" else None), patch.object(packages.subprocess, "Popen", return_value=SimpleNamespace()) as popen:
            process, plan, receipt = packages.launch_terminal([self.row()])
        self.addCleanup(shutil.rmtree, os.path.dirname(plan))
        self.assertEqual(os.stat(plan).st_mode & 0o777, 0o600)
        args = popen.call_args.args[0]
        self.assertEqual(args[:2], ["/usr/bin/xterm", "-e"])
        self.assertIn("--execute-plan", args)
        self.assertFalse(popen.call_args.kwargs.get("shell", False))
        self.assertFalse(os.path.exists(receipt))
        self.assertEqual(packages.read_json(plan)["rows"][0]["id"], "editor")

    def test_cancelled_terminal_writes_receipt_without_installing(self):
        with tempfile.TemporaryDirectory() as root:
            plan = root + "/selection.json"
            with open(plan, "w") as f:
                json.dump(dict(version=1, rows=[self.row()], allow_unconfined=False), f)
            with patch.object(sys, "argv", ["restore_packages.py", "--execute-plan", plan]), patch("builtins.input", return_value="cancel"), patch.object(packages.subprocess, "call") as install, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(packages.main(), 1)
            install.assert_not_called()
            self.assertEqual(packages.read_json(root + "/result.json")["status"], "cancelled")

    def test_availability_change_reports_failed_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            plan = root + "/selection.json"
            with open(plan, "w") as f:
                json.dump(dict(version=1, rows=[self.row()], allow_unconfined=False), f)
            with patch.object(sys, "argv", ["restore_packages.py", "--execute-plan", plan]), patch("builtins.input", side_effect=["INSTALL", ""]), patch.object(packages.Destination, "status", return_value=("blocked", "repository missing")), patch.object(packages.subprocess, "call") as install, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(packages.main(), 1)
            install.assert_not_called()
            receipt = packages.read_json(root + "/result.json")
            self.assertEqual(receipt["status"], "failed")
            self.assertIn("repository missing", receipt["error"])

    def test_terminal_input_eof_records_cancellation(self):
        with tempfile.TemporaryDirectory() as root:
            plan = root + "/selection.json"
            with open(plan, "w") as f:
                json.dump(dict(version=1, rows=[self.row()], allow_unconfined=False), f)
            with patch.object(sys, "argv", ["restore_packages.py", "--execute-plan", plan]), patch("builtins.input", side_effect=EOFError), patch.object(packages, "execute") as install, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(packages.main(), 1)
            install.assert_not_called()
            self.assertEqual(packages.read_json(root + "/result.json")["status"], "cancelled")

    def test_capture_uses_regular_vendor_os_release_when_etc_is_link(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/apt")
            original_text = packages._text
            def text(path):
                if path == "/etc/os-release":
                    raise OSError("symlink refused")
                if path == "/usr/lib/os-release":
                    return 'ID=fixture\nVERSION_ID="1.2"\n'
                return original_text(path)
            with patch.object(packages, "_text", side_effect=text), patch.object(packages.os.path, "isfile", return_value=False):
                packages.capture(root, lambda *args: ("SKIP", "fixture tool missing"))
            self.assertEqual(packages.read_json(root + "/packages.json")["os_release"], dict(ID="fixture", VERSION_ID="1.2"))

    def test_truncated_installer_evidence_does_not_abort_capture(self):
        initial = "/var/log/installer/initial-status.gz"
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/apt")
            truncated = root + "/truncated.gz"
            with open(truncated, "wb") as f:
                f.write(b"\x1f\x8b")
            original_open = backend.open_regular
            original_isfile = os.path.isfile
            with patch.object(packages.os.path, "isfile", side_effect=lambda path: path == initial or original_isfile(path)), patch.object(backend, "open_regular", side_effect=lambda path, *args, **kwargs: original_open(truncated if path == initial else path, *args, **kwargs)):
                results = packages.capture(root, lambda *args: ("SKIP", "fixture tool missing"))
            self.assertTrue(any(name == "initial-package-baseline" and status == "FAIL" for name, status, detail in results))
            self.assertTrue(os.path.isfile(root + "/packages.json"))

    def test_local_snap_has_no_misleading_store_restore_command(self):
        with self.assertRaisesRegex(ValueError, "Local/unpublished"):
            packages.commands([self.row("snap", local=True)])

    def test_capture_records_scoped_flatpak_and_snap_channels(self):
        def writer(cmd, path):
            if cmd[0] == "dpkg-query":
                text = "installed\teditor\tamd64\t1.2\tEditor\n"
            elif cmd[:2] == ["snap", "list"]:
                text = "Name Version Rev Tracking Publisher Notes\neditor 2 10 latest/stable publisher classic\nold 1 5 latest/stable publisher disabled\n"
            elif cmd[:2] == ["flatpak", "list"]:
                text = "org.example.App\tx86_64\tstable\tflathub\tuser\t1\tExample\n"
            else:
                self.assertIn("--user", cmd)
                self.assertEqual(cmd[-1], "--columns=name,url")
                text = "flathub\thttps://flathub.org/repo\n"
            with open(path, "w") as f:
                f.write(text)
            return "OK", "fixture"
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/apt")
            with open(root + "/apt/apt-manual.txt", "w") as f:
                f.write("editor\n")
            # Missing installer evidence is a supported state, not an empty baseline.
            real_isfile = os.path.isfile
            with patch.object(packages, "snap_metadata", return_value={"editor": {"type": "app", "tracking-channel": "latest/stable"}}), patch.object(packages.os.path, "isfile", side_effect=lambda path: False if path == "/var/log/installer/initial-status.gz" else real_isfile(path)):
                packages.capture(root, writer)
            rows, _, baseline = packages.load(root)
            self.assertEqual(baseline["managers"], [])
            self.assertEqual({r["manager"] for r in rows}, {"apt", "snap", "flatpak"})
            snap = next(r for r in rows if r["manager"] == "snap")
            self.assertEqual(snap["channel"], "latest/stable")
            self.assertEqual(snap["confinement"], "classic")
            flatpak = next(r for r in rows if r["manager"] == "flatpak")
            self.assertEqual(flatpak["origin_url"], "https://flathub.org/repo")
            self.assertEqual(flatpak["scope"], "user")

    def test_imported_baseline_classifies_and_invalid_fields_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as root:
            inventory = dict(version=1, packages=[self.row()], baseline=packages.empty_baseline())
            with open(root + "/packages.json", "w") as f:
                json.dump(inventory, f)
            with open(root + "/baseline.json", "w") as f:
                json.dump(dict(version=1, managers=["apt"], packages=[]), f)
            rows, _, _ = packages.load(root, root + "/baseline.json")
            self.assertEqual(rows[0]["classification"], "added")
        for field in ("architecture", "branch", "origin", "channel"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.row(**{field: []})
        with self.assertRaises(ValueError):
            packages.baseline_validate(dict(version=1, managers=[{}], packages=[]))

    def test_simulation_refuses_removal_solution_before_install(self):
        with patch.object(packages.Destination, "status", return_value=("available", "fixture")), patch.object(packages, "query", side_effect=OSError("Packages would be removed")), patch.object(packages.subprocess, "call") as install:
            with self.assertRaises(OSError):
                packages.execute([self.row()])
            install.assert_not_called()

    def test_baseline_export_only_certifies_complete_managers(self):
        with tempfile.TemporaryDirectory() as root:
            with open(root + "/packages.json", "w") as f:
                json.dump(dict(version=1, packages=[self.row(), self.row("snap")], complete_managers=["apt"]), f)
            with patch.object(sys, "argv", ["restore_packages.py", root, "--save-baseline", root + "/baseline.json"]):
                self.assertEqual(packages.main(), 0)
            baseline = packages.baseline_validate(packages.read_json(root + "/baseline.json"))
            self.assertEqual(baseline["managers"], ["apt"])
            self.assertEqual(baseline["packages"], ["apt:editor"])

    def test_legacy_inventory_cannot_be_exported_as_complete_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(root + "/apt")
            with open(root + "/apt/apt-manual.txt", "w") as f:
                f.write("editor\n")
            with patch.object(sys, "argv", ["restore_packages.py", root, "--save-baseline", root + "/baseline.json"]), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    packages.main()
                self.assertEqual(result.exception.code, 2)
            self.assertFalse(os.path.exists(root + "/baseline.json"))
