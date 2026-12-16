# File-priority catalog

Research date: 2026-12-16. Paths are conventional Linux defaults, relative to a
selected Linux root or a user's home. Applications can override them. Sources
explain semantics; Safe Copy's First/Later defaults are its recovery policy.

## Automatic categories

| Category | Typical paths | Default | Reconstruction and exceptions |
| --- | --- | --- | --- |
| `user-cache` | `~/.cache/`, `~/.npm/_cacache/`, `~/.cargo/registry/cache/`, `~/.gradle/caches/` | Later | Re-download/rebuild with owning application. Retain configuration, credentials, local source and unpublished artifacts. |
| `system-cache` | `/var/cache/`, `/var/lib/apt/lists/` | Later | Applications recreate caches; APT indexes require configured repositories and `sudo apt update`. Do not generalize to `/var/lib/`. |
| `snap-payload` | `/var/lib/snapd/snaps/`, `/snap/` | Later | Reinstall store software using inventory/channel; local snaps and old revisions may no longer be obtainable. Mounted payloads duplicate archive content. |
| `flatpak-payload` | `/var/lib/flatpak/{app,runtime,repo/objects,repo/tmp}`, corresponding `~/.local/share/flatpak/` paths | Later | Reinstall application refs from original remotes; dependencies supply runtimes. Repository configuration, overrides and user app state stay First. |
| `flatpak-cache` | `~/.var/app/*/cache/` | Later | Recreated by app. Sibling `config` and `data` stay First. |
| `python-cache` | `__pycache__/` at any depth | Later | Python can regenerate bytecode from source; retain if source/interpreter is unavailable. |
| `trash` | `~/.local/share/Trash/`, `~/.Trash`, `~/.Trash-*` | First | Trash may be the only copy of deleted work. Review files and recovery metadata before skipping. |
| `temporary` | `/tmp/`, `/var/tmp/` | First | May contain unsaved work, recovery files or long-running jobs. Reboot lifetime does not establish recovery value. |
| `logs` | `/var/log/`, including journals | First | Unique history/audit evidence cannot be downloaded. Defer/skip only by policy. |
| `crash` | `/var/crash/`, `/var/lib/systemd/coredump/` | First | Unique diagnostic state, potentially containing secrets. |
| `snap-snapshots` | `/var/lib/snapd/snapshots/` | First | User/config recovery archives, not merely copies of software downloads. |

XDG defines cache as non-essential data, while config/data/state have different
roles. Respect `XDG_CACHE_HOME` when backing up the current home, but do not infer
that every application complies. Thumbnail and many browser caches fall under
`~/.cache`; desktop state and recent-file lists do not automatically qualify.
[XDG specification](https://specifications.freedesktop.org/basedir/latest/).

Linux hierarchy distinguishes persistent cache from private application state.
Package databases, service databases, queues and spools can be irreplaceable.
`/var/cache` has a reconstruction contract; arbitrary application misuse remains
possible. `/tmp` and `/var/tmp` serve temporary work with different persistence
expectations. [systemd hierarchy](https://www.freedesktop.org/software/systemd/man/latest/file-hierarchy.html),
[temporary directories](https://github.com/systemd/systemd/blob/main/docs/TEMPORARY_DIRECTORIES.md).

APT archives under `/var/cache/apt/archives` are downloaded `.deb` files. `apt-get
clean` removes cached archives; that is evidence of cache semantics, not an action
Safe Copy runs. Preserve `/var/lib/dpkg`, `/var/lib/apt/extended_states`, repository
sources/preferences and signing configuration. Index reconstruction requires
network access and still-available repositories.
[APT operations](https://manpages.ubuntu.com/manpages/noble/man8/apt-get.8.html),
[APT manual/automatic flags](https://manpages.ubuntu.com/manpages/noble/man8/apt-mark.8.html).

Snap separates package archives/cache from writable `/var/snap/<name>` and
`~/snap/<name>/{revision,common}`. Preserve the latter, including user databases.
Snapshots can retain data from removed apps. Do not blanket-skip `snap`, `snapd`
or all disabled revisions without understanding their role. Safe Copy never
invokes removal/purge/snapshot-forget commands.
[Snap data locations](https://snapcraft.io/docs/reference/administration/data-locations/),
[Snap snapshot management](https://snapcraft.io/docs/how-to-guides/manage-snaps/create-data-snapshots/).

Flatpak application state lives under `~/.var/app/<ID>`, whose cache, config and
data are distinct. Repositories/deployments provide software, but local builds
and removed remotes may make payloads unique. Preserve remote configuration and
permission overrides. Runtime cleanup commands do not imply that app data is
expendable. [Sandbox mapping](https://docs.flatpak.org/en/latest/sandbox-permissions.html),
[Flatpak operations](https://docs.flatpak.org/en/latest/using-flatpak.html).

Python bytecode is normally regenerated during imports. Sourceless deployments
are an exception; a `.pyc` can have value without a matching `.py`.
[Python bytecode cache rules](https://docs.python.org/3/reference/import.html#cached-bytecode-invalidation).

Trash implementations store both files and metadata needed to restore original
locations. Filesystem-root `.Trash`/`.Trash-UID` directories outside conventional
home paths require custom rules. Never equate “deleted” with “recoverable from
elsewhere.” [Trash specification](https://specifications.freedesktop.org/trash/latest/).

Journals can contain both current and archived history. Vacuuming is a separate,
destructive administration task; Safe Copy only copies/skips according to policy.
[journalctl](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html).
Core dumps contain process memory and are diagnostic rather than downloadable.
[systemd-coredump](https://www.freedesktop.org/software/systemd/man/latest/systemd-coredump.html).

## Review-only paths: use explicit custom rules

These are not blanket default exclusions. Set an exact source-relative subtree
rule when provenance and regeneration requirements are understood.

| Data | Candidate paths | Keep / reconstruction requirements |
| --- | --- | --- |
| Browser downloads/cache | Cache subdirectories outside XDG cache, HTTP cache, GPU/shader caches | Preserve full browser profiles, cookies, passwords, bookmarks, sessions, extensions and offline web-app storage. |
| pip | Custom `PIP_CACHE_DIR` | `pip cache dir` identifies location; package indexes, credentials and compatible artifacts must remain available. Preserve environments/requirements/source separately. |
| npm | Custom cache, project `node_modules` | Cache is reconstructible; project dependencies may contain patches, generated files or unavailable packages. Keep lockfiles, `.npmrc`, source and local tarballs. |
| Cargo | Custom `CARGO_HOME`, `registry/src`, `git/db`, project `target` | Preserve config, credentials, installed custom binaries, local modifications, source and lockfiles. Registry/git availability is required. |
| Gradle/Maven | Custom Gradle caches, `.gradle` project state, `build`, `~/.m2/repository` | Preserve Gradle configuration/init scripts/credentials; Maven repository can contain locally published artifacts. Rebuild only with matching toolchains and accessible repositories. |
| Other development | `.venv`, `venv`, `build`, `dist`, generated assets, compiler caches | Names do not establish disposability. Dependencies can be unpublished or modified; generated output can be the only delivered artifact. |
| Flatpak indexes/exports | Appstream data, generated exported launchers | May be regenerated, but exact locations vary; avoid deleting overrides or repository configuration. |
| Container images | Docker/Podman image layers and build caches | Re-pull only published/tagged/digest-addressable images. Writable layers, local images, named/anonymous volumes and bind-mounted databases are unique state. |
| OS payloads | Package-owned files under `/usr`, `/lib`, `/bin`, `/sbin`; old kernels | Package availability alone does not detect local edits. No blanket automatic downgrade. Retain `/usr/local`, `/opt`, `/boot`, firmware changes and custom binaries. |
| Swap/hibernation | Swap files, swap partitions, hibernation image | Usually runtime state, but may be needed for forensic/recovery goals. Custom Skip rule only for a known swap file; never classify by filename alone. |
| Backups/snapshots | Editor recovery, Timeshift, VM snapshots, app backups | May be last good copy; dependencies between snapshots matter. Keep by default. |
| Downloads/media | `Downloads`, ISO images, installers, Steam/game data | User-created files and unavailable versions can coexist with downloads. Classify exact subtrees, not file extensions. |

Firefox profiles contain bookmarks, passwords and other user state; application
reinstallation does not recreate them. Browser cache directories must not be used
as an excuse to omit the whole profile.
[Mozilla profile guide](https://support.mozilla.org/en-US/kb/profiles-where-firefox-stores-user-data).

pip's Linux cache normally uses `~/.cache/pip` and honors overrides; query the
installed pip rather than assuming a custom location. Retaining cache can be
valuable for offline recovery.
[pip caching](https://pip.pypa.io/en/stable/topics/caching/).

npm documents its cache as replaceable and unreliable as permanent storage.
That contract does not cover every directory in a JavaScript project.
[npm cache](https://docs.npmjs.com/cli/v11/commands/npm-cache/).

Cargo home mixes caches with configuration and installed tools. Its archive/source
cache roles differ from user-managed source trees.
[Cargo home](https://doc.rust-lang.org/cargo/guide/cargo-home.html).
Gradle similarly separates caches from properties and initialization scripts.
[Gradle directories](https://docs.gradle.org/current/userguide/directory_layout.html).

Docker volumes persist independently of container deletion; image downloadability
says nothing about volume contents. Container writable layers can also contain
application changes. A consistent database backup needs application coordination.
[Docker storage](https://docs.docker.com/engine/storage/),
[Docker volumes](https://docs.docker.com/engine/storage/volumes/).

## Runtime trees

Linux-root context always omits `/proc`, `/sys`, `/dev`, `/run`. These describe
running kernel/devices/session state and must not be traversed as ordinary backup
data. Real persistent mounts such as `/home` remain eligible. The tool does not
recreate device nodes or synthesize an operating-system installation.
[Linux hierarchy](https://www.freedesktop.org/software/systemd/man/latest/file-hierarchy.html).
