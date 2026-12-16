#!/usr/bin/env python3
"""Tk GUI for safe_copy.py: progress bar, ETA, live errors, stats, log on target."""
import os, sys, time, queue, threading, datetime, stat, math, shutil, subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font as tkfont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_copy as backend
import target_health
import system_state
import copy_policy

# Match CLI default buffer (--chunk-mb 16) for parity.
backend.CHUNK = 16 * 1024 * 1024


def collect(src, exclude=frozenset(), errors=None, dst=None, checkpoint=None, progress=None):
    jobs = []
    def _onerr(e):
        if errors is not None:
            errors.append(f"{getattr(e, 'filename', e)}: {e}")
    for root, _dirs, files in backend.iter_tree(src, exclude, dst, _onerr):
        if checkpoint:
            checkpoint()
        if progress:
            progress(root, len(jobs))
        for n in files:
            if checkpoint:
                checkpoint()
            s = os.path.join(root, n)
            try:
                if not stat.S_ISREG(backend.entry_mode(s)):
                    continue
            except OSError as e:
                _onerr(e)
                continue
            jobs.append(s)
            if progress:
                progress(s, len(jobs))
    return jobs

def _safe_size(p):
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


class Control:
    def __init__(self):
        self.condition = threading.Condition()
        self.paused = self.stopping = self.waiting = False
        self.started = time.monotonic()
        self.wall_started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        self.pause_started = None
        self.paused_time = 0

    def checkpoint(self):
        with self.condition:
            while self.paused and not self.stopping:
                if not self.waiting:
                    self.waiting = True
                    self.pause_started = time.monotonic()
                self.condition.notify_all()
                self.condition.wait(0.1)
            self.waiting = False
            if self.stopping:
                raise backend.OperationStopped()

    def pause(self):
        with self.condition:
            if not self.paused:
                self.paused = True

    def resume(self):
        with self.condition:
            if self.paused:
                if self.pause_started is not None:
                    self.paused_time += time.monotonic() - self.pause_started
                    self.pause_started = None
                self.paused = False
                self.waiting = False
            self.condition.notify_all()

    def stop(self):
        with self.condition:
            if self.pause_started is not None:
                self.paused_time += time.monotonic() - self.pause_started
                self.pause_started = None
            self.stopping = True
            self.waiting = False
            self.condition.notify_all()

    def elapsed(self):
        with self.condition:
            now = self.pause_started if self.pause_started is not None else time.monotonic()
            return max(0, now - self.started - self.paused_time)


class TransferProgress:
    def __init__(self, q, control):
        self.q, self.control = q, control
        self.total = self.done = self.written = self.skipped = self.resumed = 0
        self.ok = self.retries = self.failed = self.files = self.count = 0
        self.phase, self.path = "Preparing", ""
        self.phase_done = self.size = self.last = 0
        self.phase_started = control.elapsed()
        self.started = None
        self.was_resumed = False
        self.expected = None
        self.processed = dict.fromkeys(("copy", "prefix", "source", "destination"), 0)
        self.seconds = self.processed.copy()
        self.accounted = control.elapsed()
        self.retrying = False

    @staticmethod
    def category(phase):
        if phase in ("Copying", "Flushing saved data (waiting for disk)", "Publishing verified file"):
            return "copy"
        if phase == "Checking saved prefix":
            return "prefix"
        if "source" in phase and phase.startswith(("Existing / ", "Verifying ", "Final / ")):
            return "source"
        if phase in ("Verifying saved data", "Existing / Reading destination", "Final / Reading destination"):
            return "destination"
        return None

    def estimate(self):
        if self.retrying or self.expected is None:
            return None
        eta = 0
        for kind, total in self.expected.items():
            left = max(0, total - self.processed[kind])
            if left:
                if not self.processed[kind] or self.seconds[kind] <= 0:
                    return None
                eta += left * self.seconds[kind] / self.processed[kind]
        return eta if eta > 0 else None

    def file(self, path, size):
        self.path, self.size = path, size
        self.was_resumed = False
        self.phase = ""
        self.retrying = False

    def update(self, phase, amount=0, force=False):
        elapsed = self.control.elapsed()
        previous = self.category(self.phase)
        if previous:
            self.seconds[previous] += max(0, elapsed - self.accounted)
        self.accounted = elapsed
        category = self.category(phase)
        if category:
            self.processed[category] += amount
        changed = phase != self.phase
        if changed:
            self.phase, self.phase_done = phase, 0
            self.phase_started = self.control.elapsed()
        self.phase_done += amount
        self.done += amount
        if amount and self.started is None:
            self.started = self.control.elapsed()
        if phase == "Copying":
            self.written += amount
        if phase == "Already verified" and changed:
            self.skipped += 1
        if phase == "Checking saved prefix" and amount and not self.was_resumed:
            self.resumed += 1
            self.was_resumed = True
        now = time.monotonic()
        if not (force or now - self.last >= 0.1):
            return
        self.last = now
        elapsed = self.control.elapsed()
        duration = elapsed - self.started if self.started is not None else 0
        speed = self.done / duration if duration > 0 else 0
        left = max(0, self.total - self.done)
        eta = self.estimate() if self.expected is not None else (left / speed if speed > 0 and left > 0 else None)
        phase_time = elapsed - self.phase_started
        self.q.put(("transfer", dict(phase=self.phase, path=self.path,
            done=self.done, total=self.total, written=self.written,
            speed=self.phase_done / phase_time if phase_time > 0 else 0,
            write_speed=self.written / duration if duration > 0 else 0,
            eta=eta, elapsed=elapsed, file_done=self.phase_done, file_size=self.size,
            ok=self.ok, retries=self.retries, failed=self.failed,
            skipped=self.skipped, resumed=self.resumed, files=self.files, count=self.count)))


def worker(src, dst, jobs, retries, log_fh, q, exclude=frozenset(), initial_failures=0,
           control=None, finish=True):
    control = control or Control()
    meter = TransferProgress(q, control)
    meter.failed = initial_failures
    try:
        return _worker(src, dst, jobs, retries, log_fh, q, exclude, initial_failures, control, meter, finish)
    except backend.OperationStopped:
        meter.update("Stopped", force=True)
        backend._log(log_fh, "STOPPED partial data retained for resume")
        q.put(("stopped", (meter.ok, meter.retries, meter.failed, control.elapsed())))


def _worker(src, dst, jobs, retries, log_fh, q, exclude, initial_failures, control, meter, finish=True):
    t0 = time.monotonic()
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    jobs = [os.path.abspath(source) for source in jobs]
    ok_n = retry_n = 0
    fail_n = initial_failures
    failed_srcs = set()
    expected_links = set()
    expected_dirs = {src}
    def error(msg):
        nonlocal fail_n
        fail_n += 1
        meter.failed = fail_n
        q.put(("error", msg))
        backend._log(log_fh, msg)
    def onerror(e):
        error(f"WALK-FAIL {e}")
    if backend.same_directory(src, dst) or backend._is_within(dst, src):
        error("refusing: destination is inside source")
        q.put(("done", (0, 0, fail_n, time.monotonic() - t0)))
        return
    meter.update("Preparing directories and links")
    for root, dirs, files in backend.iter_tree(src, exclude, dst, onerror):
        control.checkpoint()
        meter.path = root
        meter.update("Preparing directories and links")
        expected_dirs.add(root)
        expected_dirs.update(os.path.join(root, sub) for sub in dirs)
        ddir = os.path.join(dst, os.path.relpath(root, src))
        try:
            backend.protect_source(src, ddir)
            backend.make_dir(ddir)
        except OSError as e:
            error(f"MKDIR-FAIL {ddir}: {e}")
            dirs[:] = []
            continue
        for name in files:
            control.checkpoint()
            source = os.path.join(root, name)
            try:
                if not stat.S_ISLNK(backend.entry_mode(source)):
                    continue
            except OSError as e:
                error(f"SCAN-FAIL {source}: {e}")
                continue
            expected_links.add(source)
            try:
                backend.protect_source(src, os.path.join(ddir, name))
                err = backend.replicate_symlink(source, os.path.join(ddir, name), root=dst)
            except OSError as e:
                err = str(e)
            if err:
                failed_srcs.add(source)
                error(f"LINK-FAIL {err}")
    plans = {}
    for source in jobs:
        control.checkpoint()
        target = os.path.join(dst, os.path.relpath(source, src))
        size = _safe_size(source)
        present = os.path.lexists(target)
        missing = min(size, backend.remaining_bytes(source, target)) if not present else 0
        plans[source] = dict(copy=missing, prefix=size - missing if not present else 0,
                             source=2 * size, destination=2 * size)
    meter.expected = {kind: sum(plan[kind] for plan in plans.values()) for kind in meter.processed}
    meter.total = sum(meter.expected.values())
    meter.count = len(jobs)
    meter.started = control.elapsed()
    for i, source in enumerate(jobs):
        control.checkpoint()
        rel = os.path.relpath(source, src)
        size = _safe_size(source)
        meter.file(rel, size)
        start_work = meter.processed.copy()
        def retry(_kind, msg):
            nonlocal retry_n
            retry_n += 1
            meter.retries = retry_n
            meter.retrying = True
            q.put(("error", msg))
        try:
            backend.protect_source(src, os.path.join(dst, rel))
            ok, info = backend.copy_verified(source, os.path.join(dst, rel), retries,
                                             log_fh, rel, on_retry=retry, root=dst,
                                             checkpoint=control.checkpoint, progress=meter.update)
        except backend.OperationStopped:
            raise
        except Exception as e:
            ok, info = False, f"{source}: worker crash: {e}"
        if ok:
            ok_n += 1
            meter.ok = ok_n
        else:
            failed_srcs.add(source)
            error(f"FAIL {info}")
            if backend.fatal_copy_error(info):
                raise OSError(info)
        meter.files = i + 1
        # Replace this file's estimate with actual work; reserve final reads.
        size = _safe_size(source)
        for kind in meter.expected:
            final = size if ok and kind in ("source", "destination") else 0
            meter.expected[kind] += meter.processed[kind] - start_work[kind] + final - plans[source][kind]
        meter.total = sum(meter.expected.values())
        meter.retrying = False
        meter.update(meter.phase)
    for source in sorted((set(jobs) | expected_links) - failed_srcs):
        control.checkpoint()
        meter.file(os.path.relpath(source, src), _safe_size(source))
        rel = os.path.relpath(source, src)
        try:
            kind, detail = backend.verify_pair(source, os.path.join(dst, rel),
                checkpoint=control.checkpoint, progress=lambda phase, n: meter.update("Final / " + phase, n))
        except backend.OperationStopped:
            raise
        except Exception as e:
            kind, detail = "error", str(e)
        if kind == "mismatch-type":
            error(f"FINAL-MISMATCH {rel} (dst type changed): {detail}")
        elif kind == "mismatch":
            error(f"FINAL-MISMATCH {rel}: {detail}")
        elif kind != "ok":
            error(f"FINAL-ERROR {rel}: {detail}")
    meter.update("Checking source tree changes")
    fresh, fresh_dirs = set(), set()
    for root, dirs, files in backend.iter_tree(src, exclude, dst, onerror):
        control.checkpoint()
        meter.path = root
        meter.update("Checking source tree changes")
        fresh_dirs.add(root)
        fresh_dirs.update(os.path.join(root, sub) for sub in dirs)
        for name in files:
            control.checkpoint()
            source = os.path.join(root, name)
            try:
                mode = backend.entry_mode(source)
                if stat.S_ISLNK(mode) or stat.S_ISREG(mode):
                    fresh.add(source)
            except OSError as e:
                error(f"SCAN-FAIL {source}: {e}")
    if fresh != set(jobs) | expected_links or fresh_dirs != expected_dirs:
        error("STALE-SCAN source tree changed during copy; re-run")
    meter.update("Checking directories and mirroring timestamps")
    for directory in sorted(expected_dirs):
        control.checkpoint()
        msg = backend.verify_directory(directory, os.path.join(dst, os.path.relpath(directory, src)))
        if msg:
            error(msg)
    backend.mirror_dir_mtimes(src, dst, exclude, onerror, log_fh, checkpoint=control.checkpoint)
    meter.update("Complete", force=True)
    result = (ok_n, retry_n, fail_n, control.elapsed())
    if finish:
        q.put(("done", result))
    return result

def format_bytes(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024


def format_time(seconds):
    if seconds is None or not math.isfinite(seconds):
        return "estimating…"
    seconds = max(0, math.ceil(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if days or hours:
        parts.append(f"{hours}h")
    if days or hours or minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


class App:
    def __init__(self, r):
        self.r, self.q = r, queue.Queue(maxsize=2000)
        self.jobs, self.log_fh, self.running = [], None, False
        self.control, self.mode, self.closing = None, None, False
        self.finalizing = False
        self.last_snapshot = None
        self.last_activity = time.monotonic()
        self.widgets = []
        self.path_inputs = []
        self.space_busy = False
        self.space_debounce = None
        self.pass_mode = "determinate"
        self.last_pass_value = 0
        self.health_sample = None
        r.title("Safe Copy — verified copy and resume")
        width, height = r.winfo_screenwidth(), r.winfo_screenheight()
        window_w, window_h = min(1400, width - 40), height - 60
        compact = window_h < 800
        r.geometry(f"{window_w}x{window_h}+{(width-window_w)//2}+{(height-window_h)//2}")
        r.minsize(min(960, window_w), min(700, window_h))
        r.protocol("WM_DELETE_WINDOW", self.close)
        def cancel_callbacks(event):
            if event.widget == r:
                for pending in r.tk.call("after", "info"):
                    r.after_cancel(pending)
        r.bind("<Destroy>", cancel_callbacks, add="+")
        r.bind("<Control-Return>", lambda _: self.start())
        r.bind("<Control-p>", lambda _: self.pause())
        r.bind("<Escape>", lambda _: self.stop())
        style = ttk.Style(r)
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        fixed = tkfont.nametofont("TkFixedFont").actual("family")
        style.configure("CopyHeading.TLabel", font=(family, 12, "bold"))
        style.configure("CopyMetric.TLabel", font=(fixed, 14 if compact else 16, "bold"))
        style.configure("CopyCount.TLabel", font=(fixed, 11, "bold"))
        viewport = ttk.Frame(r)
        viewport.pack(fill="both", expand=True)
        canvas = tk.Canvas(viewport, highlightthickness=0)
        scroll = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        f = ttk.Frame(canvas, padding=10)
        content = canvas.create_window(0, 0, window=f, anchor="nw")
        def fit(event=None):
            canvas.itemconfigure(content, width=max(1, canvas.winfo_width()),
                                 height=max(canvas.winfo_height(), f.winfo_reqheight()))
            canvas.configure(scrollregion=canvas.bbox("all"))
        canvas.bind("<Configure>", fit)
        f.bind("<Configure>", fit)
        def wheel(event):
            if not isinstance(event.widget, tk.Misc) or event.widget.winfo_toplevel() != r:
                return
            if isinstance(event.widget, (tk.Text, ttk.Treeview, tk.Listbox)):
                return
            if event.num in (4, 5):
                canvas.yview_scroll(-1 if event.num == 4 else 1, "units")
            elif event.delta:
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        def reveal(event):
            if not isinstance(event.widget, tk.Misc) or event.widget.winfo_toplevel() != r or not str(event.widget).startswith(str(f) + "."):
                return
            top = event.widget.winfo_rooty() - f.winfo_rooty()
            bottom = top + event.widget.winfo_height()
            visible_top = canvas.canvasy(0)
            if top < visible_top or bottom > visible_top + canvas.winfo_height():
                canvas.yview_moveto(max(0, top - 8) / max(1, f.winfo_height()))
        r.bind_all("<FocusIn>", reveal, add="+")
        canvas.bind_all("<MouseWheel>", wheel, add="+")
        canvas.bind_all("<Button-4>", wheel, add="+")
        canvas.bind_all("<Button-5>", wheel, add="+")
        f.columnconfigure(1, weight=1)
        f.rowconfigure(8, weight=1)
        self.src, self.dst = tk.StringVar(), tk.StringVar()
        for row, title, var in ((0, "Source", self.src), (1, "Destination", self.dst)):
            ttk.Label(f, text=title).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
            entry = ttk.Entry(f, textvariable=var, width=1)
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            entry.bind("<Control-a>", lambda e: self.select_path(e.widget))
            button = ttk.Button(f, text="Browse…", command=lambda v=var: self.pick(v))
            button.grid(row=row, column=2, padx=(8, 0), pady=2)
            self.widgets.extend((entry, button))
            self.path_inputs.append(entry)
            if row == 0:
                self.source_widgets = (entry, button)
        actions = ttk.Frame(r, padding=(10, 4))
        actions.pack(fill="x", before=viewport)
        self.start_button = ttk.Button(actions, text="Start / resume", width=16, command=self.start)
        self.start_button.pack(side="left", padx=(0, 8))
        self.pause_button = ttk.Button(actions, text="Pause", width=10, command=self.pause, state="disabled")
        self.pause_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(actions, text="Stop safely", width=12, command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 8))
        self.health_button = ttk.Button(actions, text="Check target health", command=self.health)
        self.health_button.pack(side="left", padx=(0, 8))
        home = ttk.Button(actions, text="My home", command=self.home)
        home.pack(side="left")
        self.target_button = ttk.Button(actions, text="Open destination", state="disabled", command=lambda: self.open_path(self.dst.get()))
        self.target_button.pack(side="right")
        self.widgets.extend((self.start_button, self.health_button, home))
        def fit_actions(event):
            x = y = row_height = 0
            for button in actions.winfo_children():
                button.pack_forget()
            for button in actions.winfo_children():
                w, h = button.winfo_reqwidth(), button.winfo_reqheight()
                if x and x + w + 10 > event.width:
                    y += row_height + 4
                    x = row_height = 0
                button.place(x=x, y=y, width=w, height=h)
                x += w + 8
                row_height = max(row_height, h)
            actions.configure(height=y + row_height + 10)
        actions.bind("<Configure>", fit_actions)

        self.junk, self.sysstate = tk.BooleanVar(value=False), tk.BooleanVar(value=False)
        self.system_only = tk.BooleanVar(value=False)
        options = ttk.Frame(f)
        options.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 4))
        self.backup_mode = tk.StringVar(value="Files")
        self.source_kind = tk.StringVar(value="auto")
        self.copy_pass = tk.StringVar(value="all")
        try:
            self.policy_profile = copy_policy.load(copy_policy.preferences_path()) if os.path.exists(copy_policy.preferences_path()) else copy_policy.defaults()
        except (OSError, ValueError) as e:
            self.policy_profile = None
            r.after_idle(lambda error=str(e): messagebox.showerror("Invalid saved profile", error + "\nOpen File priorities and save a valid profile before copying.", parent=r))
        explanations = {
            "Backup mode": {
                "Files": "Copy selected source with verification and resume. Example: Documents → backup disk.",
                "System configuration only": "Save this running computer's system configuration and LUKS headers; no source needed. Does not copy your files.",
                "Files + system configuration": "Copy selected source and save this running computer's system configuration. Example: home backup plus package/configuration inventories.",
            },
            "Source context": {
                "auto": "Use system for /, home for current user's home, folder otherwise. Mounted/offline trees need an explicit context.",
                "folder": "Treat source as an ordinary folder; no home/system path categories. Custom rules and Python-cache detection still apply.",
                "home": "Treat source as one user's home: recognize caches, trash and Flatpak paths. Example: /mnt/disk/home/alice.",
                "system": "Treat source as Linux root: recognize system and user-home paths; always skip proc, sys, dev and run. Example: /mnt/disk.",
            },
            "Copy pass": {
                "all": "Copy and verify First, then Later; Skip stays excluded. Example: documents before caches with default priorities.",
                "first": "Copy only paths assigned First. Later and Skip are excluded. Example: rescue priority files before disk failure.",
                "later": "Copy only paths assigned Later. First and Skip are excluded. Example: recover deferred caches after a successful First pass.",
            },
        }
        def choice(row, title, variable, width, extra=""):
            ttk.Label(options, text=title).grid(row=row, column=0, sticky="nw", pady=4)
            selector = ttk.Combobox(options, textvariable=variable, state="readonly",
                                    values=tuple(explanations[title]), width=width)
            selector.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
            detail = tk.StringVar()
            label = ttk.Label(options, textvariable=detail, wraplength=420, justify="left", width=1)
            label.grid(row=row, column=2, sticky="ew", padx=4)
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(1, e.width)))
            def refresh(*_):
                detail.set(explanations[title][variable.get()])
            variable.trace_add("write", refresh)
            refresh()
            help_text = "\n\n".join(f"{value}: {text}" for value, text in explanations[title].items())
            ttk.Button(options, text="Help…", command=lambda: messagebox.showinfo(
                title, help_text + extra, parent=r)).grid(row=row, column=3, padx=(8, 0), sticky="n", pady=4)
            selector.bind("<F1>", lambda _: messagebox.showinfo(title, help_text + extra, parent=r))
            return selector
        mode = choice(0, "Backup mode", self.backup_mode, 36,
                      "\n\nSystem configuration describes the running computer, even when source is an offline disk. Administrator authentication may be requested.")
        kind = choice(1, "Source context", self.source_kind, 20,
                      "\n\nContext changes how File priorities categorizes relative paths; it does not select a source or enable system-configuration backup. Auto does not inspect mounted trees. Cache categories default to Later; trash defaults to First. Edit assignments in File priorities.")
        passes = choice(2, "Copy pass", self.copy_pass, 20,
                        "\n\nFirst/Later/Skip assignments come from File priorities, including custom rules. First does not guarantee every valuable file: review assignments. Existing matching files are verified and skipped; conflicting data is preserved. Source context and copy pass have no effect in System configuration only mode.")
        def mode_changed(*_):
            self.system_only.set(self.backup_mode.get() == "System configuration only")
            self.sysstate.set(self.backup_mode.get() == "Files + system configuration")
            for widget in self.source_widgets:
                widget.configure(state="disabled" if self.system_only.get() else "normal")
        self.backup_mode.trace_add("write", mode_changed)
        options.columnconfigure(2, weight=1)
        def priorities():
            import policy_gui
            if self.policy_profile is None:
                self.policy_profile = copy_policy.defaults()
            policy_gui.show(self)
        settings = ttk.Button(options, text="File priorities…", command=priorities)
        settings.grid(row=3, column=1, sticky="w", padx=8, pady=4)
        junk = ttk.Checkbutton(options, text="Legacy skip caches/trash", variable=self.junk)
        junk.grid(row=3, column=0, sticky="w")
        restore = ttk.Button(options, text="Restore packages…", command=self.restore_packages)
        restore.grid(row=3, column=2, columnspan=2, sticky="e")
        self.widgets.extend((mode, kind, passes, settings, junk, restore))
        self.readonly_choices = (mode, kind, passes)
        self.status = tk.StringVar(value="Ready — choose source and destination, then Start / resume.")
        self.current = tk.StringVar()
        self.stats = tk.StringVar(value="Existing files are verified; conflicting data is preserved.")
        self.timing = tk.StringVar(value="ETA includes final verification. Pause and stop keep resume data.")
        self.file_status = tk.StringVar(value="Current pass — waiting to start")
        self.overall_value = tk.StringVar(value="Ready")
        self.rate_value = tk.StringVar(value="—")
        self.rate_title = tk.StringVar(value="Current pass speed")
        self.eta_value = tk.StringVar(value="—")
        self.elapsed_value = tk.StringVar(value="0s")
        self.written_value = tk.StringVar(value="0 B")
        self.eta_title = tk.StringVar(value="Estimated remaining")
        self.written_title = tk.StringVar(value="Written this run")
        info = ttk.Frame(f, padding=8, relief="groove")
        info.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        info.columnconfigure(0, weight=1)
        # Reserve two lines. Path lengths and status wrapping cannot resize the dashboard.
        headline = ttk.Frame(info, height=tkfont.nametofont("TkDefaultFont").metrics("linespace") * 2 + 4)
        headline.grid(row=0, column=0, sticky="ew")
        headline.grid_propagate(False)
        headline.columnconfigure(0, weight=1)
        headline.rowconfigure(0, weight=1)
        status = ttk.Label(headline, textvariable=self.status, width=1, anchor="w", justify="left", style="CopyHeading.TLabel")
        status.grid(row=0, column=0, sticky="nsew")
        status.bind("<Configure>", lambda e: status.configure(wraplength=max(1, e.width)))
        path_row = ttk.Frame(info)
        path_row.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        path_row.columnconfigure(1, weight=1)
        ttk.Label(path_row, text="Current item").grid(row=0, column=0, padx=(0, 8))
        self.path_entry = ttk.Entry(path_row, textvariable=self.current, state="readonly", width=1)
        self.path_entry.grid(row=0, column=1, sticky="ew")
        self.path_entry.bind("<Control-a>", lambda e: self.select_path(e.widget))
        self.current.trace_add("write", lambda *_: r.after_idle(lambda: self.path_entry.xview_moveto(1)))
        ttk.Button(path_row, text="Copy path", command=lambda: self.copy_text(self.current.get())).grid(row=0, column=2, padx=(8, 0))
        metrics = ttk.Frame(info)
        metrics.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        for column, title, variable in ((0, self.rate_title, self.rate_value),
                                        (1, self.eta_title, self.eta_value),
                                        (2, "Active elapsed", self.elapsed_value),
                                        (3, self.written_title, self.written_value)):
            metrics.columnconfigure(column, weight=1, uniform="metric")
            card = ttk.Frame(metrics, padding=(8, 3), relief="groove")
            card.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 6, 0))
            card.columnconfigure(0, weight=1)
            label = ttk.Label(card, width=1, anchor="w", **({"text": title} if isinstance(title, str) else {"textvariable": title}))
            label.grid(row=0, column=0, sticky="ew")
            ttk.Label(card, textvariable=variable, width=1, anchor="w", style="CopyMetric.TLabel").grid(row=1, column=0, sticky="ew", pady=(3, 0))
        progress = ttk.Frame(info)
        progress.grid(row=3, column=0, sticky="ew")
        progress.columnconfigure(0, weight=1)
        self.bar = ttk.Progressbar(progress, mode="determinate", maximum=100)
        self.bar.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        ttk.Label(progress, textvariable=self.overall_value, width=26, anchor="e", font="TkFixedFont").grid(row=0, column=1)
        ttk.Label(info, textvariable=self.file_status, width=1, anchor="w").grid(row=4, column=0, sticky="ew", pady=(4, 2))
        self.file_bar = ttk.Progressbar(info, mode="determinate", maximum=100)
        self.file_bar.grid(row=5, column=0, sticky="ew")
        counters = ttk.Frame(info)
        counters.grid(row=6, column=0, sticky="ew", pady=(4, 0))
        self.count_values = [tk.StringVar(value="0") for _ in range(5)]
        self.count_text = [tk.StringVar(value=title + " 0") for title in ("Verified", "Existing", "Resumed", "Retries", "Failures")]
        self.count_titles = [tk.StringVar(value=title) for title in ("Verified", "Already present", "Resumed", "Retries", "Failures")]
        for column, (title, value) in enumerate(zip(self.count_titles, self.count_values)):
            counters.columnconfigure(column, weight=1, uniform="counter")
            cell = ttk.Frame(counters)
            cell.grid(row=0, column=column, sticky="ew")
            cell.columnconfigure(0, weight=1)
            if compact:
                ttk.Label(cell, textvariable=self.count_text[column], width=1, anchor="w", style="CopyCount.TLabel").grid(row=0, column=0, sticky="ew")
            else:
                ttk.Label(cell, textvariable=title, width=1, anchor="w").grid(row=0, column=0, sticky="ew")
                ttk.Label(cell, textvariable=value, width=1, anchor="w", style="CopyCount.TLabel").grid(row=1, column=0, sticky="ew")
        ttk.Label(info, textvariable=self.timing, width=1, anchor="w").grid(row=7, column=0, sticky="ew")
        details = ttk.Frame(f)
        details.grid(row=5, column=0, columnspan=3, sticky="ew")
        details.columnconfigure(1, weight=1)
        self.space = tk.StringVar(value="Choose a destination to see free space.")
        ttk.Label(details, text="Target capacity").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=1)
        self.space_entry = ttk.Entry(details, textvariable=self.space, state="readonly", width=1)
        self.space_entry.grid(row=0, column=1, columnspan=2, sticky="ew", pady=1)
        self.dst.trace_add("write", self.target_changed)
        self.log_info = tk.StringVar(value="Copy log is created on destination when copying starts.")
        ttk.Label(details, text="Copy log").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=1)
        self.log_entry = ttk.Entry(details, textvariable=self.log_info, state="readonly", width=1)
        self.log_entry.grid(row=1, column=1, sticky="ew", pady=1)
        for entry in (self.space_entry, self.log_entry):
            entry.bind("<Control-a>", lambda e: self.select_path(e.widget))
        self.log_button = ttk.Button(details, text="Open log", state="disabled", command=lambda: self.open_path(getattr(self, "log_path", "")))
        self.log_button.grid(row=1, column=2, padx=(8, 0), pady=1)
        tools = ttk.Frame(f)
        tools.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ttk.Label(tools, text="Activity and errors", style="CopyHeading.TLabel").pack(side="left")
        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(tools, text="Follow activity", variable=self.autoscroll).pack(side="left", padx=12)
        ttk.Button(tools, text="Copy activity", command=self.copy_activity).pack(side="right")
        ttk.Button(tools, text="Save activity…", command=self.save_activity).pack(side="right", padx=8)
        ttk.Label(f, text="Ctrl+Enter: start / resume   ·   Ctrl+P: pause / resume   ·   Esc: stop safely   |   Existing files are never overwritten.", width=1).grid(row=7, column=0, columnspan=3, sticky="ew", pady=3)
        activity = ttk.Frame(f)
        activity.grid(row=8, column=0, columnspan=3, sticky="nsew")
        activity.rowconfigure(0, weight=1)
        activity.columnconfigure(0, weight=1)
        self.errs = tk.Text(activity, wrap="none", state="disabled", height=8, width=1)
        self.errs.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(activity, orient="vertical", command=self.errs.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(activity, orient="horizontal", command=self.errs.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.errs.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.errs.tag_configure("error", foreground="#b32020")
        self.errs.tag_configure("ok", foreground="#227034")
        try:
            modified = datetime.datetime.fromtimestamp(os.path.getmtime(__file__)).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        except OSError:
            modified = "unknown"
        ttk.Label(r, text=f"Safe Copy 0.9 | Last modified: {modified}", width=1,
                  anchor="w", relief="sunken", padding=(12, 3)).pack(side="bottom", fill="x", before=viewport)
        self.screen_bounds = (width, height)
        def screen_changed():
            if self.closing:
                return
            bounds = (r.winfo_screenwidth(), r.winfo_screenheight())
            if bounds != self.screen_bounds:
                self.screen_bounds = bounds
                w, h = bounds[0] - 40, bounds[1] - 60
                r.minsize(min(960, w), min(500, h))
                current_w, current_h = min(r.winfo_width(), w), min(r.winfo_height(), h)
                x = max(0, min(r.winfo_x(), bounds[0] - current_w - 20))
                y = max(0, min(r.winfo_y(), bounds[1] - current_h - 40))
                r.geometry(f"{current_w}x{current_h}+{x}+{y}")
                for child in r.winfo_children():
                    if isinstance(child, tk.Toplevel):
                        self.fit_dialog(child)
            r.after(1000, screen_changed)
        r.after(1000, screen_changed)
        r.after(100, self.poll)
        r.after(60000, self.space_tick)

    @staticmethod
    def select_path(widget):
        widget.selection_range(0, "end")
        return "break"

    def copy_text(self, text):
        if text:
            self.r.clipboard_clear()
            self.r.clipboard_append(text)

    def open_path(self, path):
        if not path:
            return
        opener = shutil.which("xdg-open")
        if not opener:
            messagebox.showerror("Cannot open location", "No xdg-open application opener is installed. Copy the path into your file manager.", parent=self.r)
            return
        path = os.path.abspath(path)
        def open_in_desktop():
            try:
                result = subprocess.run([opener, path], capture_output=True, text=True)
                if result.returncode:
                    self.q.put(("error", f"OPEN-FAIL {path}: {(result.stderr or result.stdout).strip()[:300]}"))
            except (OSError, ValueError) as e:
                self.q.put(("error", f"OPEN-FAIL {path}: {e}"))
        threading.Thread(target=open_in_desktop, daemon=True).start()

    def set_current(self, path):
        # Do not reset horizontal scrolling while the user inspects an unchanged path.
        if self.current.get() != path:
            self.current.set(path)

    def show_counts(self, values, health=False):
        titles = ("Passed", "Failed", "Skipped", "—", "—") if health else ("Verified", "Already present", "Resumed", "Retries", "Failures")
        for variable, title, number, value, compact in zip(self.count_titles, titles, self.count_values, values, self.count_text):
            variable.set(title)
            number.set(str(value))
            compact.set(f"{'Existing' if title == 'Already present' else title} {value}")

    def pass_progress(self, value=None):
        mode = "indeterminate" if value is None else "determinate"
        if self.pass_mode != mode:
            self.file_bar.stop()
            self.file_bar.configure(mode=mode)
            if value is None:
                self.file_bar.start(25)
            self.pass_mode = mode
        if value is not None:
            self.last_pass_value = max(0, min(100, value))
            self.file_bar["value"] = self.last_pass_value

    def target_changed(self, *_):
        self.target_button.configure(state="normal" if self.dst.get() else "disabled")
        if self.space_debounce is not None:
            self.r.after_cancel(self.space_debounce)
        self.space.set("Target free space: checking…" if self.dst.get() else "Target free space: choose a destination")
        self.space_debounce = self.r.after(500, self.refresh_space)

    def space_tick(self):
        self.refresh_space()
        self.r.after(60000, self.space_tick)

    def refresh_space(self):
        self.space_debounce = None
        target = self.dst.get()
        if self.space_busy or not target or self.closing:
            return
        self.space_busy = True
        def read():
            try:
                anchor = os.path.abspath(target)
                while not os.path.exists(anchor):
                    parent = os.path.dirname(anchor)
                    if parent == anchor:
                        break
                    anchor = parent
                usage = shutil.disk_usage(anchor)
                value = f"Target free: {format_bytes(usage.free)} / {format_bytes(usage.total)} total   Updated {datetime.datetime.now():%Y-%m-%d %H:%M:%S}"
            except (OSError, ValueError) as e:
                value = f"Target free space unavailable: {e}"
            self.q.put(("space", (target, value)))
        threading.Thread(target=read, daemon=True).start()

    def pick(self, v):
        d = filedialog.askdirectory(parent=self.r)
        if d:
            v.set(d)

    def home(self):
        self.src.set(backend.HOME)

    def excl(self):
        return backend.HOME_EXCLUDES if self.junk.get() else frozenset()

    def activity(self, line, tag=""):
        self.errs.configure(state="normal")
        self.errs.insert("end", f"{datetime.datetime.now():%H:%M:%S} {line}\n", tag)
        if int(self.errs.index("end-1c").split(".")[0]) > 5000:
            self.errs.delete("1.0", "2.0")
        self.errs.configure(state="disabled")
        if self.autoscroll.get():
            self.errs.see("end")

    def copy_activity(self):
        self.r.clipboard_clear()
        self.r.clipboard_append(self.errs.get("1.0", "end-1c"))

    def save_activity(self):
        path = filedialog.asksaveasfilename(parent=self.r, defaultextension=".log",
            initialfile="safe_copy-activity.log", filetypes=[("Log", "*.log"), ("All files", "*")])
        if path:
            try:
                # Preserve existing paths, including symlinks, even after file picker confirmation.
                with open(path, "x") as f:
                    f.write(self.errs.get("1.0", "end-1c"))
            except OSError as e:
                messagebox.showerror("Cannot save activity", str(e), parent=self.r)

    def busy(self, active):
        for widget in self.widgets:
            widget.configure(state=("readonly" if widget in self.path_inputs else "disabled") if active else "normal")
        if not active:
            for widget in getattr(self, "readonly_choices", ()):
                widget.configure(state="readonly")
            if getattr(self, "system_only", None) and self.system_only.get():
                for widget in getattr(self, "source_widgets", ()):
                    widget.configure(state="disabled")
        self.pause_button.configure(state="normal" if active and self.mode == "copy" else "disabled", text="Pause")
        self.stop_button.configure(state="normal" if active else "disabled")

    def begin(self, mode):
        if self.running:
            return False
        self.running, self.mode, self.control = True, mode, Control()
        self.last_snapshot = None
        self.health_counts = {"OK": 0, "FAIL": 0, "SKIP": 0}
        self.last_activity = time.monotonic()
        self.busy(True)
        self.bar.stop()
        self.bar.configure(mode="indeterminate")
        self.bar.start(20)
        self.pass_progress(0)
        self.file_status.set("Current pass — waiting to start")
        self.rate_title.set("Current pass speed")
        self.rate_value.set("—")
        self.eta_title.set("Current step remaining" if mode == "health" else "Estimated remaining")
        self.eta_value.set("Estimating…")
        self.elapsed_value.set("0s")
        self.written_title.set("Probe processed" if mode == "health" else "Written this run")
        self.written_value.set("0 B")
        self.overall_value.set("Checking…" if mode == "health" else "Scanning…")
        self.health_sample = None
        self.show_counts((0, 0, 0, "—", "—") if mode == "health" else (0, 0, 0, 0, 0), health=mode == "health")
        self.log_button.configure(state="disabled")
        self.stats.set("Health checks: OK 0   Failed 0   Skipped 0" if mode == "health" else
                       "Verified 0   Already present 0   Resumed 0   Retries 0   Failed 0")
        self.status.set("Starting health check…" if mode == "health" else "Preparing copy / resume…")
        self.current.set("")
        self.log_info.set("Health check — activity can be saved." if mode == "health" else "Preparing copy log…")
        self.activity("HEALTH START" if mode == "health" else "COPY / RESUME START")
        return True

    def emit_stage(self, phase, path=""):
        self.q.put(("stage", (phase, path)))

    def health(self):
        src, dst = self.src.get(), self.dst.get()
        if self.system_only.get():
            src = ""
        try:
            exclude = self.active_policy(src) if src else frozenset()
        except (ValueError, OSError) as e:
            self.status.set(str(e))
            return
        if not dst:
            self.status.set("Choose a destination first.")
            return
        if not self.begin("health"):
            return
        def run():
            try:
                self.emit_stage("Scanning source for space estimate — ETA unavailable", src)
                last = [0.0]
                def scanned(path, count, size):
                    now = time.monotonic()
                    if now - last[0] >= .1:
                        last[0] = now
                        self.emit_stage(f"Scanning source: {count} files, {format_bytes(size)} missing — ETA unavailable", path)
                if isinstance(exclude, copy_policy.Policy):
                    exclude.phase = "first" if exclude.phase == "all" else exclude.phase
                need = target_health.du(src, exclude, materialized=True, dst=dst,
                    checkpoint=self.control.checkpoint, progress=scanned) if src and os.path.isdir(src) else 0
                def progress(phase, done, total, eta):
                    self.q.put(("health_progress", (phase, done, total, eta)))
                def result(row):
                    name, status, detail = row
                    self.q.put(("health_result", row))
                self.emit_stage("Assessing target", dst)
                ok, _ = target_health.assess(dst, need, create=False,
                    checkpoint=self.control.checkpoint, progress=progress, on_result=result)
                self.q.put(("health_done", ok))
            except backend.OperationStopped:
                self.q.put(("stopped", (0, 0, 0, self.control.elapsed())))
            except Exception as e:
                self.q.put(("task_error", f"HEALTH FAILED: {e}"))
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def start(self):
        src, dst = self.src.get(), self.dst.get()
        system_only = self.system_only.get()
        if not dst or (not src and not system_only):
            self.status.set("Choose destination and a source, or system configuration only.")
            return
        try:
            exclude = self.active_policy(src) if not system_only else frozenset()
        except (ValueError, OSError) as e:
            self.status.set(str(e))
            return
        include_system = self.sysstate.get() or system_only
        if not self.begin("copy"):
            return
        def run():
            try:
                self.copy_run(None if system_only else os.path.abspath(src), os.path.abspath(dst), exclude, include_system)
            except backend.OperationStopped:
                self.q.put(("stopped", (0, 0, 0, self.control.elapsed())))
            except Exception as e:
                self.q.put(("task_error", f"COPY FAILED: {e}"))
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def copy_run(self, src, dst, exclude, include_system):
        self.emit_stage("Validating paths", src)
        self.control.checkpoint()
        if src and not os.path.isdir(src):
            raise ValueError("Source is not a directory")
        if src and (backend.same_directory(src, dst) or backend._is_within(dst, src)):
            raise ValueError("Refusing: destination is inside source")
        if os.path.lexists(dst) and not os.path.isdir(dst):
            raise ValueError("Destination exists and is not a directory")
        backend.make_dir(dst)
        self.emit_stage("Scanning source — ETA unavailable", src)
        errors, last = [], [0.0]
        def scanned(path, count):
            now = time.monotonic()
            if now - last[0] >= .1:
                last[0] = now
                self.emit_stage(f"Scanning source: {count} files — ETA unavailable", path)
        self.jobs = []
        for e in errors:
            self.q.put(("error", f"WALK-FAIL {e}"))
        self.control.checkpoint()
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.log_path = os.path.join(dst, f"safe_copy-{stamp}.log")
        self.log_fh = backend.open_log(self.log_path, src, dst)
        self.q.put(("log", self.log_path))
        backend._log(self.log_fh, f"START src={src} dst={dst} files={len(self.jobs)} start={self.control.wall_started} retries=3 hash={backend.HASH_ALGO} workers=1")
        failures = len(errors)
        if include_system:
            self.emit_stage("Collecting system state — waiting for current command; ETA unavailable")
            try:
                outdir, results = system_state.collect(dst, checkpoint=self.control.checkpoint,
                    progress=lambda text: self.emit_stage(text), elevate=True, graphical=True)
                backend._log(self.log_fh, f"system-state -> {outdir}")
                for name, status, detail in results:
                    line = f"SYSSTATE {status:4} {name}: {detail}"
                    self.q.put(("activity", line))
                    backend._log(self.log_fh, line)
                    failures += status == "FAIL"
            except backend.OperationStopped:
                raise
            except Exception as e:
                failures += 1
                self.q.put(("error", f"SYSSTATE FAIL collect: {e}"))
                backend._log(self.log_fh, f"SYSSTATE FAIL collect: {e}")
        self.control.checkpoint()
        if not src:
            self.q.put(("done", (0, 0, failures, self.control.elapsed())))
            return
        phases = ("first", "later") if isinstance(exclude, copy_policy.Policy) and exclude.phase == "all" else (exclude.phase if isinstance(exclude, copy_policy.Policy) else "first",)
        report = exclude.report() if isinstance(exclude, copy_policy.Policy) else dict(version=1, source=src)
        report.update(completed_passes=[], requested_pass=list(phases), status="started")
        copy_policy.write_report(dst, src, f"safe_copy-{stamp}-started.json", report)
        copied = retries = 0
        for index, phase in enumerate(phases):
            if index and failures:
                break
            selection = exclude.for_pass(phase) if isinstance(exclude, copy_policy.Policy) else exclude
            self.emit_stage(f"{phase.title()} pass — scanning selected content; ETA is per pass", src)
            errors = []
            self.jobs = collect(src, selection, errors, dst, checkpoint=self.control.checkpoint, progress=scanned)
            for error in errors:
                self.q.put(("error", "WALK-FAIL " + error))
            if index:
                need = target_health.du(src, selection, materialized=True, dst=dst, checkpoint=self.control.checkpoint)
                if shutil.disk_usage(dst).free < need:
                    failures += 1
                    self.q.put(("error", "SPACE-FAIL later pass does not fit; first pass retained"))
                    break
            result = worker(src, dst, self.jobs, 3, self.log_fh, self.q, selection,
                            failures + len(errors), control=self.control, finish=False)
            if result is None:
                return  # worker already emitted stopped
            ok, retry, failures, _ = result
            copied += ok
            retries += retry
            if not failures:
                report["completed_passes"].append(phase)
            report["status"] = "failed" if failures else "selected pass verified"
            copy_policy.write_report(dst, src, f"safe_copy-{stamp}-{phase}.json", report)
        copy_policy.write_report(dst, src, f"safe_copy-{stamp}-result.json", dict(report, status="failed" if failures else "selected passes verified", failures=failures))
        self.q.put(("activity", "Selected passes finished; see report for category skips and runtime omissions."))
        self.q.put(("done", (copied, retries, failures, self.control.elapsed())))

    def active_policy(self, src):
        if self.policy_profile is None:
            raise ValueError("Invalid saved profile: open File priorities before copying")
        return copy_policy.Policy(src, self.policy_profile, self.source_kind.get(), self.copy_pass.get(), self.excl())

    def restore_packages(self):
        import restore_gui
        restore_gui.show(self)

    def fit_dialog(self, win):
        win.update_idletasks()
        width, height = self.r.winfo_screenwidth(), self.r.winfo_screenheight()
        w, h = min(win.winfo_width(), width - 40), min(win.winfo_height(), height - 60)
        win.minsize(min(600, w), min(320, h))
        win.geometry(f"{w}x{h}+{max(0, (width-w)//2)}+{max(0, (height-h)//2)}")

    def pause(self):
        if not self.running or self.finalizing or self.mode != "copy" or self.control.stopping:
            return
        if self.control.paused:
            self.control.resume()
            if str(self.bar["mode"]) == "indeterminate":
                self.bar.start(20)
            if self.pass_mode == "indeterminate":
                self.file_bar.start(25)
            self.pause_button.configure(text="Pause")
            self.activity("RESUMED")
            if self.last_snapshot:
                self.status.set(self.last_snapshot["phase"])
        else:
            self.control.pause()
            if str(self.bar["mode"]) == "indeterminate":
                self.bar.stop()
            if self.pass_mode == "indeterminate":
                self.file_bar.stop()
            self.pause_button.configure(text="Resume")
            self.status.set("Pause requested — waiting for current I/O boundary")
            self.activity("PAUSE requested")

    def stop(self):
        if not self.running or self.finalizing or self.control.stopping:
            return
        self.control.stop()
        self.pause_button.configure(state="disabled")
        self.stop_button.configure(state="disabled")
        self.status.set("Stopping safely — waiting for current I/O; saved data will be kept")
        self.activity("STOP requested; partial data retained")

    def close(self):
        if self.running:
            self.closing = True
            self.stop()
        else:
            self.r.destroy()

    def finish(self, text, complete=False, display=None):
        handle = self.log_fh
        if handle and not handle.closed:
            self.log_fh = None
            self.finalizing = True
            self.status.set("Finishing log — waiting for target disk…")
            self.eta_value.set("Finalizing…")
            self.file_status.set("Finalizing disk log; verified data is safe.")
            self.pass_progress()
            self.pause_button.configure(state="disabled")
            self.stop_button.configure(state="disabled")
            def close_log():
                try:
                    backend._log(handle, text)
                    handle.close()
                except OSError as e:
                    self.q.put(("error", f"LOG-WARN cannot finalize log: {e}"))
                finally:
                    self.q.put(("finished", (text, complete, display)))
            self.finalizer = threading.Thread(target=close_log, daemon=True)
            self.finalizer.start()
        else:
            self.finish_ui(text, complete, display)

    def finish_ui(self, text, complete=False, display=None):
        self.finalizing = False
        self.running = False
        self.eta_value.set("Finished" if complete else "Stopped" if "STOPPED" in text else "Unavailable")
        if self.control:
            self.elapsed_value.set(format_time(self.control.elapsed()))
        if self.mode == "copy":
            self.file_status.set("All verification passes finished" if complete else "Saved data kept for resume" if "STOPPED" in text else "Task failed; inspect activity below")
            if self.last_snapshot:
                self.rate_title.set("Average write speed")
                self.rate_value.set(f"{format_bytes(self.last_snapshot['write_speed'])}/s" if self.last_snapshot['written'] else "—")
        self.bar.stop()
        self.bar.configure(mode="determinate")
        self.pass_progress(100 if complete else self.last_pass_value if "STOPPED" in text else 0)
        if complete:
            self.bar["value"] = 100
            self.overall_value.set("100% · finished")
        else:
            self.overall_value.set("Stopped" if "STOPPED" in text else "Needs attention")
        self.busy(False)
        if self.mode == "copy":
            self.start_button.configure(text="Resume copy" if "STOPPED" in text else "Run again" if complete else "Try again")
        self.status.set(display or text)
        self.activity(text, "error" if "FAIL" in text else "")
        if self.closing:
            self.r.destroy()

    def poll(self):
        try:
            # Bound each drain so continuous events cannot starve Tk input/painting.
            for _ in range(200):
                if self.closing and not self.running:
                    break
                try:
                    kind, p = self.q.get_nowait()
                except queue.Empty:
                    break
                if kind != "space":
                    self.last_activity = time.monotonic()
                if kind == "space":
                    self.space_busy = False
                    target, value = p
                    if target == self.dst.get():
                        self.space.set(value)
                    else:
                        self.refresh_space()
                elif kind == "stage":
                    phase, path = p
                    self.last_snapshot = None
                    self.status.set(phase)
                    self.set_current(path)
                    self.eta_value.set("Unavailable")
                    self.rate_value.set("—")
                    self.pass_progress()
                elif kind == "transfer":
                    self.last_snapshot = p
                    self.bar.stop()
                    self.bar.configure(mode="determinate")
                    percent = min(99.9, 100 * p["done"] / max(p["total"], 1))
                    self.bar["value"] = percent
                    self.overall_value.set(f"{percent:.1f}% · {p['files']}/{p['count']} files")
                    self.status.set(p['phase'])
                    self.set_current(os.path.join(os.path.abspath(self.src.get()), p["path"]))
                    measurable = p['phase'] in ("Copying", "Checking saved prefix", "Verifying source", "Verifying saved data") or p['phase'].startswith(("Final / ", "Existing / "))
                    self.pass_progress(100 * p["file_done"] / max(p["file_size"], 1) if measurable else None)
                    self.file_status.set(f"Current pass: {format_bytes(p['file_done'])} / {format_bytes(p['file_size'])}" if measurable else p['phase'])
                    self.rate_value.set(f"{format_bytes(p['speed'])}/s" if measurable else "—")
                    self.written_value.set(format_bytes(p['written']))
                    self.eta_value.set(format_time(p['eta']))
                    self.stats.set(f"Verified {p['ok']}   Already present {p['skipped']}   Resumed {p['resumed']}   Retries {p['retries']}   Failed {p['failed']}")
                    self.show_counts((p["ok"], p["skipped"], p["resumed"], p["retries"], p["failed"]))
                elif kind == "health_progress":
                    phase, done, total, eta = p
                    self.status.set(phase)
                    self.file_status.set(f"Probe: {format_bytes(done)} / {format_bytes(total)}   Step ETA {format_time(eta)}" if total else "Step ETA unavailable")
                    self.pass_progress(100 * done / total if total else None)
                    self.eta_value.set(format_time(eta) if total else "Unavailable")
                    if total:
                        self.written_value.set(format_bytes(done))
                    now = self.control.elapsed()
                    previous = self.health_sample
                    if previous and previous[0] == phase and done > previous[1] and now > previous[2]:
                        self.rate_value.set(f"{format_bytes((done-previous[1])/(now-previous[2]))}/s")
                    elif not total:
                        self.rate_value.set("—")
                    self.health_sample = (phase, done, now)
                elif kind == "health_result":
                    name, status, detail = p
                    self.health_counts[status] += 1
                    counts = self.health_counts
                    self.stats.set(f"Health checks: OK {counts['OK']}   Failed {counts['FAIL']}   Skipped {counts['SKIP']}")
                    self.show_counts((counts["OK"], counts["FAIL"], counts["SKIP"], "—", "—"), health=True)
                    self.activity(f"HEALTH {status:4} {name}: {detail}", "error" if status == "FAIL" else "ok" if status == "OK" else "")
                elif kind in ("error", "activity"):
                    self.activity(p, "error" if kind == "error" or "FAIL" in p else "ok" if " OK " in p else "")
                elif kind == "log":
                    self.log_info.set(p)
                    self.log_button.configure(state="normal")
                elif kind in ("done", "stopped"):
                    ok, rt, fl, el = p
                    stopped = kind == "stopped"
                    self.elapsed_value.set(format_time(el))
                    self.eta_value.set("Stopped" if stopped else "Finished")
                    if stopped and self.mode == "health":
                        self.timing.set(f"Elapsed {format_time(el)}   Stopped")
                        self.file_status.set("Health check stopped")
                        self.finish("HEALTH STOPPED — temporary probe cleaned up")
                        continue
                    text = f"{'STOPPED — resume data kept' if stopped else 'DONE' if not fl else 'DONE WITH FAILURES'}: verified={ok} retries={rt} failed={fl} elapsed={format_time(el)}"
                    extra = ""
                    transfer = ""
                    if self.last_snapshot:
                        snap = self.last_snapshot
                        extra = f" already-present={snap['skipped']} resumed={snap['resumed']}"
                        transfer = f"   Written {format_bytes(snap['written'])}   Write avg {format_bytes(snap['write_speed'])}/s"
                    self.stats.set(f"verified={ok} retries={rt} failed={fl}{extra}")
                    self.show_counts((ok, self.last_snapshot["skipped"] if self.last_snapshot else 0, self.last_snapshot["resumed"] if self.last_snapshot else 0, rt, fl))
                    self.timing.set(f"Elapsed {format_time(el)}   {'Stopped; Start / resume to continue' if stopped else 'Finished'}{transfer}")
                    self.file_status.set("Saved data kept for resume" if stopped else "Selected passes finished")
                    if not stopped:
                        self.file_bar["value"] = 100
                    if self.last_snapshot:
                        self.rate_title.set("Average write speed")
                        self.rate_value.set(f"{format_bytes(snap['write_speed'])}/s" if snap['written'] else "—")
                        self.written_value.set(format_bytes(snap['written']))
                    display = "STOPPED — saved data is ready to resume." if stopped else (f"Completed with {fl} failures — inspect activity and log." if fl else "Completed — selected passes verified; see report for omissions.")
                    self.finish(text + extra + transfer, complete=not stopped, display=display)
                elif kind == "health_done":
                    self.file_status.set("All health steps finished")
                    self.pass_progress(100)
                    self.elapsed_value.set(format_time(self.control.elapsed()))
                    self.eta_value.set("Finished")
                    self.timing.set("Health check finished; individual results are listed below.")
                    self.finish("HEALTH OK" if p else "HEALTH FAILED — see results", complete=True)
                elif kind == "finished":
                    self.finish_ui(*p)
                elif kind == "task_error":
                    if self.mode == "health":
                        self.health_counts["FAIL"] += 1
                        counts = self.health_counts
                        self.show_counts((counts["OK"], counts["FAIL"], counts["SKIP"], "—", "—"), health=True)
                    else:
                        snapshot = self.last_snapshot or dict(ok=0, skipped=0, resumed=0, retries=0, failed=0)
                        self.show_counts((snapshot["ok"], snapshot["skipped"], snapshot["resumed"], snapshot["retries"], snapshot["failed"] + 1))
                    self.eta_value.set("Unavailable")
                    self.rate_value.set("—")
                    self.finish(p)
            if self.running:
                elapsed = self.control.elapsed()
                self.elapsed_value.set(format_time(elapsed))
                silent = time.monotonic() - self.last_activity
                if self.finalizing:
                    note = "Finishing log; waiting for target disk. The window remains responsive."
                    self.eta_value.set("Finalizing…")
                    self.rate_value.set("—")
                elif self.control.stopping:
                    note = "Stopping safely; waiting for current I/O"
                    self.eta_value.set("Stopping…")
                    self.rate_value.set("—")
                elif self.control.paused:
                    note = "Paused" if self.control.waiting else "Pause requested; waiting for current I/O"
                    self.eta_value.set("Paused" if self.control.waiting else "Pausing…")
                    self.rate_value.set("—")
                elif self.last_snapshot:
                    p = self.last_snapshot
                    eta = p["eta"]
                    # No zero ETA during final metadata work or a stalled device.
                    if silent >= 2:
                        note = f"Waiting for I/O {format_time(silent)}; ETA updating…"
                        self.eta_value.set("Waiting for I/O")
                        self.rate_value.set("—")
                    else:
                        note = "Approximate remaining time includes final verification."
                        self.eta_value.set(format_time(eta))

                else:
                    note = "Total ETA unavailable; probe ETA shown above when measurable" if self.mode == "health" else "ETA unavailable for this phase"
                if self.control.stopping or self.control.paused:
                    self.status.set(note)
                state = "paused" if self.control.waiting else "active"
                self.timing.set(f"Elapsed {format_time(elapsed)}   {note}   • {state}")
        finally:
            if not self.closing or self.running:
                self.r.after(100, self.poll)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
