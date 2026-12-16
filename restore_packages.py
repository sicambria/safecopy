#!/usr/bin/env python3
"""Capture package identity and generate reviewed, install-only restore commands."""
import argparse
import contextlib
import datetime
import gzip
import http.client
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import zlib

MANAGERS = ("apt", "snap", "flatpak")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\Z")
APT_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*\Z")


def token(value, label="identifier"):
    if not isinstance(value, str) or not TOKEN.fullmatch(value) or len(value) > 255:
        raise ValueError("Invalid " + label)
    return value


def validate_row(row):
    if not isinstance(row, dict) or row.get("manager") not in MANAGERS:
        raise ValueError("Invalid package manager")
    row = dict(row)
    manager = row["manager"]
    name = token(row.get("id"), "package identifier")
    if manager == "apt" and not APT_NAME.fullmatch(name):
        raise ValueError("Invalid APT package identifier")
    if manager == "apt" and name.endswith("-"):
        raise ValueError("APT removal suffix is forbidden")
    for key in ("architecture", "branch", "origin"):
        value = row.get(key, "")
        if not isinstance(value, str):
            raise ValueError("Invalid package " + key)
        if value:
            token(value, key)
        row[key] = value
    row.setdefault("scope", "system")
    token(row["scope"], "installation scope")
    if manager != "flatpak" and row["scope"] != "system":
        raise ValueError("Invalid installation scope")
    channel = row.get("channel", "")
    if not isinstance(channel, str) or (channel and (len(channel) > 255 or any(not TOKEN.fullmatch(p) for p in channel.split("/")))):
        raise ValueError("Invalid Snap channel")
    row["channel"] = channel
    confinement = row.get("confinement", "strict")
    if confinement not in ("strict", "classic", "devmode"):
        raise ValueError("Invalid Snap confinement")
    row["confinement"] = confinement
    if not isinstance(row.get("manual", False), bool):
        raise ValueError("Invalid manual package flag")
    row.setdefault("manual", False)
    if not isinstance(row.get("local", False), bool):
        raise ValueError("Invalid local Snap flag")
    for key in ("description", "version", "origin_url"):
        value = row.get(key, "")
        if not isinstance(value, str) or len(value) > 10000 or any(ord(c) < 32 for c in value):
            raise ValueError("Invalid package " + key)
        row[key] = value
    return row


def identity(row):
    manager = row["manager"]
    if manager == "apt":
        return "apt:" + row["id"] + (":" + row["architecture"] if row.get("architecture") else "")
    if manager == "snap":
        return "snap:" + row["id"]
    return "flatpak:" + row["scope"] + ":" + row["id"] + "/" + row.get("architecture", "") + "/" + row.get("branch", "")


def read_json(path):
    import safe_copy as backend
    # Do not follow bundle/profile symlinks or accept FIFOs/devices.
    with backend.open_regular(path) as f:
        data = f.read(32 * 1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024:
        raise ValueError("Inventory exceeds 32 MiB")
    try:
        return json.loads(data)
    except RecursionError as e:
        raise ValueError("Inventory nesting exceeds parser limit") from e


def baseline_validate(data):
    if (not isinstance(data, dict) or data.get("version") != 1 or
            not isinstance(data.get("managers"), list) or not all(isinstance(m, str) for m in data["managers"]) or set(data["managers"]) - set(MANAGERS) or
            not isinstance(data.get("packages"), list) or not all(isinstance(p, str) and len(p) <= 1024 for p in data["packages"])):
        raise ValueError("Invalid version 1 package baseline")
    for key in data["packages"]:
        if key.split(":", 1)[0] not in data["managers"] or any(ord(c) < 32 for c in key):
            raise ValueError("Invalid baseline package identity")
    return data


def classification(row, baseline):
    if row["manager"] not in baseline["managers"]:
        return "unknown"
    keys = set(baseline["packages"])
    original = identity(row) in keys or (row["manager"] == "apt" and "apt:" + row["id"] in keys)
    return "original" if original else "added"


def empty_baseline():
    return dict(version=1, managers=[], packages=[], provenance="No original-install evidence")


def _text(path):
    import safe_copy as backend
    with backend.open_regular(path) as f:
        return f.read(32 * 1024 * 1024).decode("utf-8", errors="replace")


def _apt_rows(text, manual):
    rows = []
    for line in text.splitlines():
        fields = line.split("\t", 4)
        if len(fields) != 5 or fields[0] != "installed":
            continue
        _, name, arch, version, description = fields
        name = name.split(":")[0]
        rows.append(dict(manager="apt", id=name, architecture=arch, version=version,
                         description=description, manual=name in manual or name + ":" + arch in manual))
    return rows


def _snap_rows(text):
    rows = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 6 or "disabled" in fields[-1].split(","):
            continue
        name, version, revision, channel = fields[:4]
        notes = fields[-1].split(",")
        rows.append(dict(manager="snap", id=name, version=version, channel="" if channel == "-" else channel,
                         confinement="classic" if "classic" in notes else "devmode" if "devmode" in notes else "strict",
                         manual=True, description="Local/unpublished snap" if revision.startswith("x") else "Snap application",
                         local=revision.startswith("x")))
    return rows


def _flatpak_rows(text):
    rows = []
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        name, arch, branch, origin, scope, version, description = fields
        rows.append(dict(manager="flatpak", id=name, architecture=arch, branch=branch,
                         origin=origin, scope=scope, version=version, description=description, manual=True))
    return rows


class _SnapConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/run/snapd.socket")


def snap_metadata():
    connection = _SnapConnection("localhost", timeout=5)
    try:
        connection.request("GET", "/v2/snaps")
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("snapd inventory unavailable")
        raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("snapd inventory exceeds 8 MiB")
        try:
            data = json.loads(raw)
        except RecursionError as e:
            raise ValueError("snapd inventory nesting exceeds parser limit") from e
        if not isinstance(data, dict) or not isinstance(data.get("result"), list):
            raise ValueError("Invalid snapd inventory")
        result = {}
        for row in data["result"]:
            if not isinstance(row, dict):
                raise ValueError("Invalid snapd package metadata")
            name = token(row.get("name"), "Snap name")
            if name in result or any(key in row and not isinstance(row[key], str)
                                     for key in ("type", "summary", "tracking-channel")):
                raise ValueError("Invalid snapd package metadata")
            result[name] = row
        return result
    finally:
        connection.close()


def capture(outdir, run, checkpoint=None):
    """Called in the existing isolated collector. run writes command output safely."""
    rows, results, complete = [], [], []
    apt_dir = os.path.join(outdir, "apt")
    commands = [
        ("apt", ["dpkg-query", "-W", "-f=${db:Status-Status}\t${Package}\t${Architecture}\t${Version}\t${binary:Summary}\n"], "packages.tsv"),
        ("snap", ["snap", "list", "--all"], "snap-all.txt"),
        ("flatpak", ["flatpak", "list", "--app", "--columns=application,arch,branch,origin,installation,version,description"], "flatpak-apps.tsv"),
    ]
    manual_path = os.path.join(apt_dir, "apt-manual.txt")
    manual = set(_text(manual_path).split()) if os.path.isfile(manual_path) else set()
    for manager, cmd, filename in commands:
        if checkpoint:
            checkpoint()
        status, detail = run(cmd, os.path.join(apt_dir, filename))
        results.append((filename, status, detail))
        if status != "OK":
            continue
        text = _text(os.path.join(apt_dir, filename))
        try:
            entries = _apt_rows(text, manual) if manager == "apt" else _snap_rows(text) if manager == "snap" else _flatpak_rows(text)
            if manager == "snap":
                try:
                    metadata = snap_metadata()
                    entries = [r for r in entries if metadata.get(r["id"], {}).get("type", "app") == "app"]
                    for row in entries:
                        meta = metadata.get(row["id"], {})
                        row["description"] = meta.get("summary", row["description"])
                        row["channel"] = meta.get("tracking-channel", row["channel"])
                except (OSError, ValueError, KeyError, http.client.HTTPException):
                    results.append(("snap-types", "SKIP", "snapd metadata unavailable; review base/runtime entries manually"))
            rows.extend(validate_row(row) for row in entries)
            complete.append(manager)
        except ValueError as e:
            results.append((manager + "-inventory", "FAIL", str(e)))
    # Remotes remain inventory only: never turn backup URLs into automatic remote-add commands.
    for scope in sorted({r["scope"] for r in rows if r["manager"] == "flatpak"}):
        remote_path = os.path.join(apt_dir, "flatpak-remotes-" + token(scope) + ".tsv")
        status, detail = run(["flatpak", "remotes", *scope_args(scope), "--columns=name,url"], remote_path)
        results.append(("flatpak-remotes-" + scope, status, detail))
        if status == "OK":
            remotes = dict(line.split("\t", 1) for line in _text(remote_path).splitlines() if "\t" in line)
            for row in rows:
                if row["manager"] == "flatpak" and row["scope"] == scope:
                    row["origin_url"] = remotes.get(row["origin"], "")
    baseline = empty_baseline()
    initial = "/var/log/installer/initial-status.gz"
    if os.path.isfile(initial):
        try:
            import safe_copy as backend
            with backend.open_regular(initial) as f, gzip.GzipFile(fileobj=f) as zipped:
                raw = zipped.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError("Original-install evidence too large")
            keys = []
            for paragraph in raw.decode("utf-8").split("\n\n"):
                fields = dict(line.split(": ", 1) for line in paragraph.splitlines() if ": " in line and not line.startswith(" "))
                if "Package" in fields:
                    token(fields["Package"])
                    keys.append("apt:" + fields["Package"])
            if not keys:
                raise ValueError("Empty original-install evidence")
            baseline = dict(version=1, managers=["apt"], packages=sorted(set(keys)), provenance=initial)
            shutil.copyfile(initial, os.path.join(apt_dir, "initial-status.gz"))
        except (OSError, ValueError, EOFError, zlib.error) as e:
            results.append(("initial-package-baseline", "FAIL", str(e)))
    os_release = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            text = _text(path)
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith(("ID=", "VERSION_ID=")):
                key, value = line.split("=", 1)
                os_release[key] = value.strip('"')
        break
    inventory = dict(version=1, packages=rows, baseline=baseline, complete_managers=complete,
                     os_release=os_release, captured=datetime.datetime.now().astimezone().isoformat())
    with open(os.path.join(outdir, "packages.json"), "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2)
        f.write("\n")
    results.append(("packages.json", "OK", f"{len(rows)} package identities; baseline evidence retained"))
    return results


def load(bundle, baseline_path=None):
    path = os.path.join(bundle, "packages.json")
    if os.path.lexists(path):
        data = read_json(path)
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("packages"), list):
            raise ValueError("Invalid version 1 package inventory")
        release = data.get("os_release", {})
        if not isinstance(release, dict) or set(release) - {"ID", "VERSION_ID"} or any(not isinstance(value, str) or not TOKEN.fullmatch(value) for value in release.values()):
            raise ValueError("Invalid backup OS release")
        complete = data.get("complete_managers", [])
        if not isinstance(complete, list) or not all(isinstance(m, str) and m in MANAGERS for m in complete):
            raise ValueError("Invalid completed inventory managers")
        rows = [validate_row(r) for r in data["packages"]]
        baseline = baseline_validate(data.get("baseline", empty_baseline()))
    else:
        rows = []
        apt_dir = os.path.join(bundle, "apt")
        manual_path = os.path.join(apt_dir, "apt-manual.txt")
        if os.path.lexists(manual_path):
            for name in _text(manual_path).split():
                parts = name.split(":")
                rows.append(dict(manager="apt", id=parts[0], architecture=parts[1] if len(parts) == 2 else "", manual=True))
        snap = os.path.join(apt_dir, "snap-list.txt")
        if os.path.lexists(snap):
            rows.extend(_snap_rows(_text(snap)))
        # Old Flatpak human-readable output lacks scope/origin/branch reliably.
        flatpak = os.path.join(apt_dir, "flatpak-list.txt")
        if os.path.lexists(flatpak):
            for line in _text(flatpak).splitlines():
                fields = line.split("\t")
                if len(fields) >= 2 and "." in fields[1]:
                    rows.append(dict(manager="flatpak", id=fields[1], scope="unknown", manual=True,
                                     description="Legacy inventory: scope/origin/branch unknown"))
        rows = [validate_row(r) for r in rows]
        if not rows:
            raise ValueError("No usable package inventory in selected bundle")
        baseline, data = empty_baseline(), {}
    if baseline_path:
        baseline = baseline_validate(read_json(baseline_path))
    seen = set()
    for row in rows:
        key = identity(row)
        if key in seen:
            raise ValueError("Duplicate package identity: " + key)
        seen.add(key)
        row["classification"] = classification(row, baseline)
    return rows, data, baseline


def query(cmd, timeout=30):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                            env={**os.environ, "LC_ALL": "C"}, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise OSError((result.stderr or result.stdout).strip()[:500] or f"{cmd[0]} exit {result.returncode}")
    return result.stdout


class Destination:
    """Read-only destination probes, cached per restore dialog/CLI invocation."""
    def __init__(self):
        self.cache = {}

    def ask(self, cmd):
        key = tuple(cmd)
        if key not in self.cache:
            self.cache[key] = query(cmd)
        return self.cache[key]

    def status(self, row):
        manager = row["manager"]
        tool = "apt-cache" if manager == "apt" else manager
        if not shutil.which(tool):
            return "blocked", manager + " is not installed"
        try:
            if manager == "apt":
                name = row["id"] + (":" + row["architecture"] if row["architecture"] else "")
                archs = self.ask(["dpkg", "--print-architecture"]).split() + self.ask(["dpkg", "--print-foreign-architectures"]).split() + ["all"]
                if row["architecture"] and row["architecture"] not in archs:
                    return "blocked", "Architecture not enabled: " + row["architecture"]
                text = self.ask(["apt-cache", "policy", name])
                installed = re.search(r"^\s*Installed:\s*(\S+)", text, re.M)
                if installed and installed[1] != "(none)":
                    return "installed", "Already installed"
                candidate = re.search(r"^\s*Candidate:\s*(\S+)", text, re.M)
                if not candidate or candidate[1] == "(none)":
                    return "blocked", "No candidate in destination APT sources; configure repository manually"
                return "available", "Destination APT candidate " + candidate[1]
            if manager == "snap":
                installed = self.ask(["snap", "list"])
                if any(line.split() and line.split()[0] == row["id"] for line in installed.splitlines()[1:]):
                    return "installed", "Already installed"
                if row.get("local"):
                    return "blocked", "Local/unpublished Snap: supply original package manually"
                text = self.ask(["snap", "info", row["id"]])
                channel = row.get("channel") or "stable"
                # Presence of a store entry alone does not establish channel availability.
                channel = channel if "/" in channel else "latest/" + channel
                entry = re.search(r"^\s*" + re.escape(channel) + r":[ \t]+(\S+)", text, re.M)
                if not entry or entry[1] in ("–", "↑", "-", "—"):
                    return "blocked", "Requested Snap channel unavailable: " + channel
                return "available", "Store channel " + channel
            scope = row["scope"]
            if scope == "unknown":
                return "blocked", "Legacy Flatpak scope/origin unknown; restore manually"
            args = scope_args(scope)
            installed = self.ask(["flatpak", "list", *args, "--app", "--columns=ref"]).splitlines()
            ref = flatpak_ref(row)
            if ref in installed:
                return "installed", "Already installed"
            if not row["origin"] or not row["branch"] or not row["architecture"]:
                return "blocked", "Flatpak origin, architecture or branch missing"
            remotes = self.ask(["flatpak", "remotes", *args, "--columns=name,url"])
            urls = dict(line.split("\t", 1) for line in remotes.splitlines() if "\t" in line)
            if row["origin"] not in urls:
                return "blocked", "Missing destination remote: " + row["origin"]
            if row.get("origin_url") and urls[row["origin"]].rstrip("/") != row["origin_url"].rstrip("/"):
                return "blocked", "Destination remote URL differs from backup; review repository manually"
            self.ask(["flatpak", "remote-info", *args, row["origin"], ref])
            return "available", "Available in destination remote"
        except (OSError, subprocess.SubprocessError, UnicodeError) as e:
            return "blocked", str(e)


def scope_args(scope):
    token(scope, "scope")
    return ["--" + scope] if scope in ("user", "system") else ["--installation=" + scope]


def flatpak_ref(row):
    return "app/" + row["id"] + "/" + row.get("architecture", "") + "/" + row.get("branch", "")


def commands(rows, allow_unconfined=False):
    rows = [validate_row(row) for row in rows]
    result, apt = [], []
    for row in rows:
        manager = row["manager"]
        if manager == "apt":
            apt.append(row["id"] + (":" + row["architecture"] if row["architecture"] else ""))
        elif manager == "snap":
            if row.get("local"):
                raise ValueError("Local/unpublished Snap requires the original package: " + row["id"])
            if row["confinement"] != "strict" and not allow_unconfined:
                raise ValueError("Explicit confirmation required for classic/devmode Snap: " + row["id"])
            cmd = ["sudo", "snap", "install", row["id"]]
            if row["channel"]:
                cmd.append("--channel=" + row["channel"])
            if row["confinement"] != "strict":
                cmd.append("--" + row["confinement"])
            result.append(cmd)
        else:
            if not row["origin"] or not row["branch"] or not row["architecture"] or row["scope"] == "unknown":
                raise ValueError("Incomplete Flatpak restore identity")
            result.append((["sudo"] if row["scope"] != "user" else []) +
                          ["flatpak", "install", *scope_args(row["scope"]), row["origin"], flatpak_ref(row)])
    # Bound argv size and keep dependency resolution together for ordinary selections.
    if apt:
        result.insert(0, ["sudo", "apt", "install", "--no-remove", *apt])
    if sum(len(arg) + 1 for cmd in result for arg in cmd) > 100000:
        raise ValueError("Selection too large for one restore; select a smaller group")
    return result


def display(commands_):
    return "\n".join(" ".join(shlex.quote(arg) for arg in cmd) for cmd in commands_)


def execute(rows, allow_unconfined=False, receipt=None):
    rows = [validate_row(row) for row in rows]
    cmds = commands(rows, allow_unconfined)
    statuses = []
    destination = Destination()
    for row in rows:
        state, detail = destination.status(row)
        if state != "available":
            raise ValueError(identity(row) + ": " + detail + "; refresh selection before execution")
    apt = [r for r in rows if r["manager"] == "apt"]
    if apt:
        # Read-only dependency resolution; --no-remove forbids a removal solution.
        query(["apt-get", "--simulate", "--no-remove", "install", *[r["id"] + (":" + r["architecture"] if r["architecture"] else "") for r in apt]], timeout=120)
    try:
        for cmd in cmds:
            print("\n" + display([cmd]), flush=True)
            code = subprocess.call(cmd)  # Interactive sudo and package-manager confirmation.
            statuses.append(dict(command=cmd, returncode=code))
            if code:
                return code
        return 0
    finally:
        if receipt:
            with open(receipt, "x", encoding="utf-8") as f:
                json.dump(dict(status="complete" if len(statuses) == len(cmds) and all(r["returncode"] == 0 for r in statuses) else "failed", commands=statuses), f, indent=2)


def launch_terminal(rows, allow_unconfined=False):
    commands(rows, allow_unconfined)  # Validate before making the reviewed snapshot.
    terminal = next((shutil.which(name) for name in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm") if shutil.which(name)), None)
    if not terminal:
        raise OSError("No supported terminal found; copy the displayed commands instead")
    directory = tempfile.mkdtemp(prefix="safecopy-restore-")
    plan, receipt = os.path.join(directory, "selection.json"), os.path.join(directory, "result.json")
    with open(plan, "x", encoding="utf-8") as f:
        os.chmod(plan, 0o600)
        json.dump(dict(version=1, rows=rows, allow_unconfined=allow_unconfined), f)
    flag = "--" if os.path.basename(terminal) == "gnome-terminal" else "-e"
    try:
        process = subprocess.Popen([terminal, flag, sys.executable, "-I", os.path.abspath(__file__), "--execute-plan", plan], start_new_session=True)
    except OSError:
        shutil.rmtree(directory)
        raise
    return process, plan, receipt


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle", nargs="?")
    ap.add_argument("--baseline", help="explicit version 1 original-install baseline JSON")
    ap.add_argument("--save-baseline", help="export selected inventory as a baseline for a known clean installation")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--search", default="")
    ap.add_argument("--manager", choices=MANAGERS)
    ap.add_argument("--classification", choices=("added", "original", "unknown"))
    ap.add_argument("--include", action="append", default=[], help="exact displayed package key; repeat to select")
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--allow-unconfined", action="store_true", help="explicitly approve classic/devmode Snap selections")
    ap.add_argument("--execute-plan", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.execute_plan:
        data = read_json(a.execute_plan)
        if (not isinstance(data, dict) or set(data) != {"version", "rows", "allow_unconfined"} or data["version"] != 1 or
                not isinstance(data["rows"], list) or not data["rows"] or not isinstance(data["allow_unconfined"], bool)):
            ap.error("Invalid reviewed selection")
        rows = [validate_row(r) for r in data["rows"]]
        print("Reviewed package selection:\n" + display(commands(rows, data["allow_unconfined"])))
        receipt = os.path.join(os.path.dirname(a.execute_plan), "result.json")
        try:
            approved = input("Install these packages? Type INSTALL: ") == "INSTALL"
        except (EOFError, KeyboardInterrupt):
            approved = False
        if not approved:
            with open(receipt, "x", encoding="utf-8") as f:
                json.dump(dict(status="cancelled", commands=[]), f)
            return 1
        try:
            result = execute(rows, data["allow_unconfined"], os.path.join(os.path.dirname(a.execute_plan), "result.json"))
            print("\nResult:", result)
            with contextlib.suppress(EOFError):
                input("Press Enter to close this terminal.")
            return result
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            print("Restore failed:", e, file=sys.stderr)
            if not os.path.exists(receipt):
                with open(receipt, "x", encoding="utf-8") as f:
                    json.dump(dict(status="failed", error=str(e), commands=[]), f)
            with contextlib.suppress(EOFError):
                input("Press Enter to close this terminal.")
            return 1
    if not a.bundle:
        ap.error("Choose a system-state bundle")
    rows, data, baseline = load(a.bundle, a.baseline)
    backup_release = data.get("os_release", {})
    if backup_release:
        print("Backup OS: " + str(backup_release) + "; destination repositories determine installed versions.", file=sys.stderr)
    if a.save_baseline:
        managers = data.get("complete_managers", [])
        if not managers:
            ap.error("A clean baseline requires a complete structured inventory; legacy lists are insufficient")
        baseline = dict(version=1, managers=managers,
                        packages=[identity(r) for r in rows if r["manager"] in managers], provenance="User-declared clean installation")
        with open(a.save_baseline, "x", encoding="utf-8") as f:
            json.dump(baseline, f, indent=2)
        return 0
    visible = [r for r in rows if (not a.manager or r["manager"] == a.manager) and
               (not a.classification or r["classification"] == a.classification) and
               a.search.casefold() in (r["id"] + " " + r["description"]).casefold()]
    by_key = {identity(r): r for r in rows}
    if set(a.include + a.exclude) - set(by_key):
        ap.error("Unknown package selection key")
    if a.list or not a.include:
        for row in visible:
            print(identity(row), row["classification"], row["description"], sep="\t")
        if a.run:
            ap.error("--run requires explicit --include selections")
        return 0
    chosen = [by_key[key] for key in dict.fromkeys(a.include) if key not in a.exclude]
    if not chosen:
        ap.error("Empty package selection")
    # Filters govern listing, never silently change explicit selections.
    print(display(commands(chosen, a.allow_unconfined)))
    if a.run:
        return execute(chosen, a.allow_unconfined)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print("RESTORE-FAIL:", e, file=sys.stderr)
        sys.exit(1)
