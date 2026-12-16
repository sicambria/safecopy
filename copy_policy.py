"""Path-scoped backup categories and pass membership. Stdlib only."""
import fnmatch
import json
import os
import tempfile

# id: (description, default action, home paths, system paths)
CATEGORIES = {
    "user-cache": ("User caches, thumbnails and downloader caches", "later",
                   (".cache", ".npm/_cacache", ".cargo/registry/cache", ".gradle/caches"), ()),
    "system-cache": ("System caches and APT downloadable indexes", "later", (),
                     ("var/cache", "var/lib/apt/lists")),
    "snap-payload": ("Snap archives and mounted software; old/local versions may be unavailable", "later", (),
                     ("var/lib/snapd/snaps", "snap")),
    "flatpak-payload": ("Flatpak apps, runtimes and repository objects; retain remotes and overrides", "later",
                        tuple(".local/share/flatpak/" + p for p in ("app", "runtime", "repo/objects", "repo/tmp")),
                        tuple("var/lib/flatpak/" + p for p in ("app", "runtime", "repo/objects", "repo/tmp"))),
    "flatpak-cache": ("Flatpak per-app caches; config/data are preserved", "later", (".var/app/*/cache",), ()),
    "python-cache": ("Python bytecode caches; source may no longer be present", "later", (), ()),
    "trash": ("Deleted files may be unique recovery copies", "first",
              (".local/share/Trash", ".Trash", ".Trash-*"), ()),
    "temporary": ("Temporary files may contain unsaved work", "first", (), ("tmp", "var/tmp")),
    "logs": ("Logs and journals may be needed for diagnosis/audit", "first", (), ("var/log",)),
    "crash": ("Crash/core reports may contain diagnostic data and secrets", "first", (), ("var/crash", "var/lib/systemd/coredump")),
    "snap-snapshots": ("Snap snapshots contain user/configuration recovery data", "first", (), ("var/lib/snapd/snapshots",)),
}
ACTIONS = ("first", "later", "skip")
RUNTIME = ("proc", "sys", "dev", "run")


def defaults():
    return {"version": 1, "categories": {key: value[1] for key, value in CATEGORIES.items()}, "rules": []}


def validate(profile):
    if not isinstance(profile, dict) or not {"version", "categories"}.issubset(profile) or set(profile) - {"version", "categories", "rules"} or profile["version"] != 1:
        raise ValueError("Invalid copy profile: expected version 1 and categories")
    values = profile["categories"]
    if not isinstance(values, dict) or set(values) - set(CATEGORIES):
        raise ValueError("Unknown copy category")
    if any(value not in ACTIONS for value in values.values()):
        raise ValueError("Category action must be first, later or skip")
    rules = profile.get("rules", [])
    if not isinstance(rules, list):
        raise ValueError("Custom rules must be a list")
    for rule in rules:
        if (not isinstance(rule, dict) or set(rule) != {"path", "action"} or
                not isinstance(rule["path"], str) or not rule["path"] or rule["path"].startswith("/") or
                any(p in ("", ".", "..") for p in rule["path"].split("/")) or
                any(ord(c) < 32 for c in rule["path"]) or rule["action"] not in ACTIONS):
            raise ValueError("Custom rule requires a source-relative path and first/later/skip action")
    result = defaults()
    result["rules"] = [dict(rule) for rule in rules]
    result["categories"].update(values)
    return result


def load(path):
    import safe_copy as backend
    with backend.open_regular(path) as f:
        data = f.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Copy profile exceeds 1 MiB")
    try:
        return validate(json.loads(data))
    except RecursionError as e:
        raise ValueError("Copy profile nesting exceeds parser limit") from e


def preferences_path():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "safecopy", "copy-profile.json")


def save(path, profile):
    profile = validate(profile)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".profile-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(profile, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _prefix(path, pattern):
    parts, rule = path.split("/"), pattern.split("/")
    return len(parts) >= len(rule) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(parts, rule))


class Policy:
    def __init__(self, src, profile=None, kind="auto", phase="first", legacy=()):
        self.src = os.path.abspath(src)
        self.profile = validate(profile if profile is not None else defaults())
        if kind == "auto":
            kind = "system" if self.src == "/" else "home" if self.src == os.path.expanduser("~") else "folder"
        if kind not in ("folder", "home", "system") or phase not in ("first", "later", "all"):
            raise ValueError("Invalid source kind or pass")
        self.kind, self.phase, self.legacy = kind, phase, frozenset(legacy)
        self.custom = sorted(self.profile["rules"], key=lambda rule: len(rule["path"].split("/")), reverse=True)
        self.rules = []
        for category, (_, _, home, system) in CATEGORIES.items():
            if kind == "home":
                self.rules.extend((p, category) for p in home)
                # Respect custom XDG locations only for the running user's actual home.
                if category == "user-cache" and self.src == os.path.expanduser("~"):
                    cache = os.environ.get("XDG_CACHE_HOME")
                    if cache and os.path.isabs(cache):
                        relative = os.path.relpath(cache, self.src)
                        if relative != ".." and not relative.startswith("../"):
                            self.rules.append((relative, category))
            elif kind == "system":
                self.rules.extend((p, category) for p in system)
                self.rules.extend((base + "/" + p, category) for base in ("home/*", "root") for p in home)
        # Most specific path wins, so app caches can override broad user-cache policy.
        self.rules.sort(key=lambda item: len(item[0].split("/")), reverse=True)

    def category(self, relative):
        relative = relative.replace(os.sep, "/")
        for pattern, category in self.rules:
            if _prefix(relative, pattern):
                return category
        if "__pycache__" in relative.split("/"):
            return "python-cache"
        return None

    def action(self, relative):
        parts = relative.split("/")
        if self.kind == "system" and parts[0] in RUNTIME:
            return "skip"
        if any(part in self.legacy for part in parts):
            return "skip"
        for rule in self.custom:
            if _prefix(relative, rule["path"]):
                return rule["action"]
        category = self.category(relative)
        return self.profile["categories"][category] if category else "first"

    def filter(self, root, dirs, files):
        def relative(name):
            return os.path.relpath(os.path.join(root, name), self.src).replace(os.sep, "/")
        def first_descendant(name):
            parts = relative(name).split("/")
            return any(rule["action"] == "first" and len(rule["path"].split("/")) > len(parts) and
                       all(fnmatch.fnmatchcase(a, b) for a, b in zip(parts, rule["path"].split("/"))) for rule in self.custom)
        # Later traverses First ancestors; only selected file/link entries are returned.
        dirs[:] = [name for name in dirs if self.action(relative(name)) != "skip" and
                   (self.phase != "first" or self.action(relative(name)) == "first" or first_descendant(name))]
        files[:] = [name for name in files if self.action(relative(name)) != "skip" and
                    (self.phase == "all" or self.action(relative(name)) == self.phase)]

    def for_pass(self, phase):
        return Policy(self.src, self.profile, self.kind, phase, self.legacy)

    def report(self):
        return dict(version=1, source=self.src, source_kind=self.kind, profile=self.profile,
                    legacy_exclusions=sorted(self.legacy), runtime_omissions=list(RUNTIME) if self.kind == "system" else [])


def write_report(dst, src, name, report):
    import safe_copy as backend
    target = os.path.join(dst, name)
    if src and os.path.lexists(os.path.join(src, name)):
        raise OSError("report overlaps copy destination: " + target)
    # Generated metadata gets the same verified, fsynced, no-replace publication
    # as copied data. A crash must not expose a half-written JSON report.
    with tempfile.TemporaryDirectory(prefix="safecopy-report-") as stage:
        source = os.path.join(stage, name)
        with open(source, "x", encoding="utf-8") as f:
            os.chmod(source, 0o600)
            json.dump(report, f, indent=2)
            f.write("\n")
        ok, detail = backend.copy_verified(source, target, 3, root=dst)
        if not ok:
            raise OSError("report publication failed: " + detail)
        kind, detail = backend.verify_pair(source, target)
        if kind != "ok":
            raise OSError("report verification failed: " + detail)
