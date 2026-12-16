# Selective package reconstruction

Research checked 2026-12-16. Package inventories describe software; they are not
authority to overwrite repositories, keys, configuration or package selections.
The GUI and CLI run unprivileged. Only individual install commands invoke sudo.

## Capture and original-install evidence

System-state bundles contain `packages.json` plus human-readable inventories.
APT records installed identity, architecture, version, summary and manual flags.
Snap records active software, tracking channel and confinement; local revisions
are marked and not treated as store-downloadable. Snapd metadata distinguishes
application snaps from base/runtime packages when available. Flatpak records app
refs, scope, origin and remote URL; dependencies supply runtimes on restoration.
[dpkg-query fields](https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html),
[Snap API](https://staging-api.snapcraft.io/docs/snapd-api),
[Flatpak command reference](https://docs.flatpak.org/en/latest/flatpak-command-reference.html).

APT manual flags prevent automatic removal; they do not prove installation after
the operating system was installed. Safe Copy uses original installer package
status when `/var/log/installer/initial-status.gz` exists, retaining that evidence.
Some Ubuntu installers/releases do not leave this file. Missing evidence is
**unknown**, not an empty original installation.
[APT manual semantics](https://manpages.ubuntu.com/manpages/noble/man8/apt-mark.8.html),
[reported installer-layout differences](https://askubuntu.com/questions/1554627/what-happened-to-var-log-installer-initial-status-gz).

Import an explicit baseline from a known original installation to classify added
software reliably, including Snap/Flatpak. No online “standard Ubuntu” list is
substituted: flavors, minimal/full choices, architectures, OEM images and release
versions differ. GUI **Export clean baseline…** and CLI `--save-baseline FILE`
require the user to identify a bundle captured from a clean installation.

Baseline format:

```json
{
  "version": 1,
  "managers": ["apt", "snap", "flatpak"],
  "packages": [
    "apt:bash:amd64",
    "snap:firefox",
    "flatpak:user:org.example.App/x86_64/stable"
  ],
  "provenance": "Known clean install, release/flavor recorded separately"
}
```

Only listed managers have complete baseline evidence. `apt:NAME` without an
architecture matches that package across architectures, as Ubuntu initial status
is used by name. Imported baselines must describe the original installation of
the backed-up machine; destination installed packages are not baseline evidence.

`--system` always captures the running host, including when file source points to
an offline root. To collect an old host's inventories, boot/run the collector on
that host or retain its previous bundle; do not mistake current-host state for
an offline source inventory.

## Choose and install

GUI: **Restore packages…**, choose bundle, optionally import baseline, search and
filter, then choose individual packages or **Select visible**/**Deselect visible**.
Hidden selections persist and appear in command preview. Unknown-baseline packages
require selection; only missing, available, manually requested Added software is
automatically selected. Already-installed rows are not selected for reinstall.

```sh
python3 restore_packages.py /backup/system-state-STAMP --list --search editor
python3 restore_packages.py BUNDLE --baseline original.json --manager apt --classification added --list
python3 restore_packages.py BUNDLE --include apt:vim:amd64
python3 restore_packages.py BUNDLE --include apt:vim:amd64 --run
```

Exact displayed identity keys avoid ambiguity. Repeated `--include` selects a
set; `--exclude` removes exact keys. Search/manager/classification affect listing,
not explicit selections. Without `--run`, selected commands are printed only.
Legacy bundles are read conservatively; old Flatpak inventories can lack origin,
branch and scope, requiring manual restoration.

**Copy commands** supplies shell-quoted commands, including `sudo apt install
--no-remove ...`. **Open installation terminal** launches a supported existing
terminal and a private reviewed selection. The terminal asks for `INSTALL`, then
uses normal sudo and package-manager prompts. No password passes through Tk.
Classic/devmode Snaps require explicit approval because they relax isolation.
[Snap confinement](https://snapcraft.io/docs/explanation/security/snap-confinement/).

Execution rechecks destination availability, simulates APT dependencies with
`apt-get --simulate --no-remove`, then installs without automatic yes, removal,
purge, autoremove or dselect replay. Stop on first failed command; completed
installs are not rolled back. Dependencies and possible upgrades are presented
by the package manager. Exact old versions are recorded but not forced.
[APT simulation/removal controls](https://manpages.ubuntu.com/manpages/noble/man8/apt-get.8.html).

Flatpak commands retain installation scope, app architecture/branch and remote.
Missing/changed remotes, unsupported custom installations, unavailable refs,
foreign APT architectures, and local unpublished Snaps need manual resolution.
Source inventories do not automatically add repositories, keys or architectures.
Review backup/destination releases and repository differences before installing.
Availability probes use existing destination configuration and may require network.

Terminal launch is not completion. Private selection and result files are retained
under `/tmp/safecopy-restore-*`; GUI shows result when the runner writes its receipt.
Closing the GUI does not stop a package transaction. Use the terminal for package
manager interaction; never force-kill dpkg to cancel. A missing terminal falls
back to copying commands. If a terminal closes/crashes without a result, completion
is unknown; inspect package-manager state before retrying. Remove retained temporary
selection/results manually once no runner uses them.

Restore does not execute bundled `restore.sh`, reinstate old sources, copy system
configuration, enable services, restore LUKS headers or make a machine bootable.
Those artifacts remain available for deliberate manual recovery. Treat downloaded
or untrusted bundles as untrusted data; checksums establish integrity, not origin.
