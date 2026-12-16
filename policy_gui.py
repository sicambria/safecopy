"""Backup category editor; filesystem preview runs outside Tk's event thread."""
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import copy_policy


def show(app):
    win = tk.Toplevel(app.r)
    win.title("File priorities")
    win.geometry("1000x560")
    win.minsize(600, 320)
    win.transient(app.r)
    frame = ttk.Frame(win, padding=10)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(2, weight=1)
    search = tk.StringVar()
    ttk.Label(frame, text="Search categories; select rows, then choose action. Unknown files stay in First.").grid(row=0, column=0, sticky="w")
    ttk.Entry(frame, textvariable=search).grid(row=1, column=0, sticky="ew", pady=5)
    columns = ("action", "description")
    tree = ttk.Treeview(frame, columns=columns, show="tree headings", selectmode="extended")
    tree.heading("#0", text="Category")
    tree.heading("action", text="Pass")
    tree.heading("description", text="Meaning / recovery risk")
    tree.column("#0", width=160)
    tree.column("action", width=65, stretch=False)
    tree.column("description", width=600)
    tree.grid(row=2, column=0, sticky="nsew")
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    scrollbar.grid(row=2, column=1, sticky="ns")
    tree.configure(yscrollcommand=scrollbar.set)
    profile = copy_policy.validate(app.policy_profile)
    def refresh(*_):
        selected = tree.selection()
        tree.delete(*tree.get_children())
        query = search.get().casefold()
        for key, (description, _, _, _) in copy_policy.CATEGORIES.items():
            if query in (key + " " + description).casefold():
                tree.insert("", "end", iid=key, text=key, values=(profile["categories"][key], description))
        tree.selection_set([key for key in selected if tree.exists(key)])
    search.trace_add("write", refresh)
    refresh()
    actions = ttk.Frame(frame)
    actions.grid(row=3, column=0, sticky="ew", pady=8)
    def set_action(action):
        for key in tree.selection():
            profile["categories"][key] = action
        refresh()
    for action in copy_policy.ACTIONS:
        ttk.Button(actions, text="Selected → " + action, command=lambda a=action: set_action(a)).pack(side="left", padx=3)
    output = tk.Text(frame, height=6, wrap="word", state="disabled")
    output.grid(row=4, column=0, sticky="ew")
    events = queue.Queue()
    stop = threading.Event()
    timer = [None]
    def close():
        stop.set()
        if timer[0]:
            win.after_cancel(timer[0])
        win.destroy()
    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Destroy>", lambda event: win.after_cancel(timer[0]) if event.widget == win and timer[0] else None)
    def preview():
        source = app.src.get()
        if not source or not os.path.isdir(source):
            messagebox.showerror("Preview", "Choose a source directory first.", parent=win)
            return
        try:
            read_custom()
            policy = copy_policy.Policy(source, profile, app.source_kind.get(), "all")
        except ValueError as e:
            messagebox.showerror("Profile", str(e), parent=win)
            return
        def scan():
            import safe_copy
            rows = []
            count = 0
            try:
                for root, dirs, files in safe_copy.iter_tree(source, dst=app.dst.get() or None):
                    if stop.is_set():
                        return
                    for name in dirs + files:
                        relative = os.path.relpath(os.path.join(root, name), source)
                        category = policy.category(relative)
                        action = policy.action(relative)
                        if category or action == "skip":
                            rows.append(f"{action}: {relative} [{category or 'runtime/explicit exclusion'}]")
                        count += 1
                        if len(rows) >= 100 or count >= 20000:
                            break
                    # Preview never enters known category subtrees or runtime trees.
                    dirs[:] = [n for n in dirs if not policy.category(os.path.relpath(os.path.join(root, n), source)) and policy.action(os.path.relpath(os.path.join(root, n), source)) != "skip"]
                    if len(rows) >= 100 or count >= 20000:
                        break
                events.put("\n".join(rows) or "No category matches found in preview.")
            except OSError as e:
                events.put(str(e))
        threading.Thread(target=scan, daemon=True).start()
    def poll():
        if stop.is_set():
            return
        try:
            text = events.get_nowait()
            output.configure(state="normal")
            output.delete("1.0", "end")
            output.insert("end", "Bounded preview (up to 100 matches / 20,000 entries):\n" + text)
            output.configure(state="disabled")
        except queue.Empty:
            pass
        timer[0] = win.after(100, poll)
    poll()
    def imported():
        path = filedialog.askopenfilename(parent=win, filetypes=[("JSON profile", "*.json")])
        if path:
            try:
                profile.update(copy_policy.load(path))
                custom.delete("1.0", "end")
                custom.insert("1.0", "\n".join(rule["path"] + "\t" + rule["action"] for rule in profile["rules"]))
                refresh()
            except (OSError, ValueError) as e:
                messagebox.showerror("Profile", str(e), parent=win)
    def export():
        path = filedialog.asksaveasfilename(parent=win, defaultextension=".json")
        if path:
            try:
                read_custom()
                copy_policy.save(path, profile)
            except (OSError, ValueError) as e:
                messagebox.showerror("Profile", str(e), parent=win)
    ttk.Label(frame, text="Custom subtree rules: one source-relative path<TAB>first|later|skip per line; Skip parents prune descendants.").grid(row=5, column=0, sticky="w")
    custom = tk.Text(frame, height=3, wrap="none")
    custom.grid(row=6, column=0, sticky="ew")
    custom.insert("1.0", "\n".join(rule["path"] + "\t" + rule["action"] for rule in profile["rules"]))
    def read_custom():
        rules = []
        for line in custom.get("1.0", "end-1c").splitlines():
            if line.strip():
                parts = line.rsplit("\t", 1)
                if len(parts) != 2:
                    raise ValueError("Separate custom path and action with a Tab")
                rules.append(dict(path=parts[0], action=parts[1]))
        candidate = dict(profile, rules=rules)
        profile.update(copy_policy.validate(candidate))
    def apply():
        try:
            read_custom()
            copy_policy.save(copy_policy.preferences_path(), profile)
            app.policy_profile = copy_policy.validate(profile)
            close()
        except (OSError, ValueError) as e:
            messagebox.showerror("Profile", str(e), parent=win)
    buttons = ttk.Frame(frame)
    buttons.grid(row=7, column=0, sticky="ew", pady=6)
    for label, command in (("Preview paths", preview), ("Import profile", imported), ("Export profile", export), ("Save preferences", apply)):
        ttk.Button(buttons, text=label, command=command).pack(side="left", padx=3)
    if hasattr(app, "fit_dialog"):
        app.fit_dialog(win)
