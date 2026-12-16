"""Searchable package restore selection. Tk stays unprivileged."""
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import restore_packages as packages


def show(app):
    win = tk.Toplevel(app.r)
    win.title("Restore selected packages")
    win.geometry("1120x610")
    win.transient(app.r)
    frame = ttk.Frame(win, padding=10)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(3, weight=1)
    controls = ttk.Frame(frame)
    controls.grid(row=0, column=0, sticky="ew")
    bundle, baseline = tk.StringVar(), tk.StringVar()
    status = tk.StringVar(value="Choose a system-state bundle. Original-install evidence is required for automatic selection.")
    query, manager, category, installed, selection = (tk.StringVar(value=value) for value in ("", "all", "all", "all", "all"))
    rows, selected, touched = {}, set(), set()
    events, stopped = queue.Queue(), threading.Event()
    state = dict(generation=0, checking=False, baseline=None, data={}, receipts=[])
    def close():
        stopped.set()
        if state.get("timer"):
            win.after_cancel(state["timer"])
        win.destroy()
    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Destroy>", lambda event: win.after_cancel(state["timer"]) if event.widget == win and state.get("timer") else None)
    def pick_bundle():
        path = filedialog.askdirectory(parent=win, title="Choose system-state bundle")
        if path:
            bundle.set(path)
            baseline.set("")
            load()
    def pick_baseline():
        path = filedialog.askopenfilename(parent=win, title="Original-install baseline JSON", filetypes=[("JSON", "*.json")])
        if path:
            baseline.set(path)
            load()
    ttk.Button(controls, text="Choose bundle…", command=pick_bundle).pack(side="left", padx=3)
    ttk.Button(controls, text="Import baseline…", command=pick_baseline).pack(side="left", padx=3)
    ttk.Button(controls, text="Refresh destination", command=lambda: load(preserve=True)).pack(side="left", padx=3)
    ttk.Label(controls, textvariable=bundle, width=1).pack(side="left", fill="x", expand=True)
    filters = ttk.Frame(frame)
    filters.grid(row=1, column=0, sticky="ew", pady=5)
    ttk.Label(filters, text="Search").pack(side="left")
    ttk.Entry(filters, textvariable=query, width=24).pack(side="left", fill="x", expand=True, padx=4)
    for variable, values, width in ((manager, ("all", *packages.MANAGERS), 8),
                                    (category, ("all", "added", "original", "unknown"), 9),
                                    (installed, ("all", "available", "installed", "blocked", "checking"), 10),
                                    (selection, ("all", "selected", "unselected"), 10)):
        ttk.Combobox(filters, textvariable=variable, values=values, width=width, state="readonly").pack(side="left", padx=3)
    ttk.Label(frame, textvariable=status, width=1, wraplength=1040).grid(row=2, column=0, sticky="ew", pady=4)
    area = ttk.Frame(frame)
    area.grid(row=3, column=0, sticky="nsew")
    area.columnconfigure(0, weight=1)
    area.rowconfigure(0, weight=1)
    columns = ("choose", "manager", "baseline", "scope", "status", "description")
    tree = ttk.Treeview(area, columns=columns, show="tree headings", selectmode="extended")
    tree.heading("#0", text="Package (double-click / Space to toggle)")
    tree.column("#0", width=230)
    for col, width in (("choose", 55), ("manager", 65), ("baseline", 85), ("scope", 65), ("status", 180), ("description", 280)):
        tree.heading(col, text=col.title())
        tree.column(col, width=width, stretch=col in ("status", "description"))
    tree.grid(row=0, column=0, sticky="nsew")
    vertical = ttk.Scrollbar(area, orient="vertical", command=tree.yview)
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal = ttk.Scrollbar(area, orient="horizontal", command=tree.xview)
    horizontal.grid(row=1, column=0, sticky="ew")
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    buttons = ttk.Frame(frame)
    buttons.grid(row=4, column=0, sticky="ew", pady=5)
    output = tk.Text(frame, height=5, wrap="word", state="disabled")
    output.grid(row=5, column=0, sticky="ew")
    def visible(row, key):
        return (query.get().casefold() in (row["id"] + " " + row["description"]).casefold() and
                (manager.get() == "all" or manager.get() == row["manager"]) and
                (category.get() == "all" or category.get() == row["classification"]) and
                (installed.get() == "all" or installed.get() == row.get("state")) and
                (selection.get() == "all" or (selection.get() == "selected") == (key in selected)))
    def preview():
        chosen = [rows[k] for k in sorted(selected)]
        try:
            text = packages.display(packages.commands(chosen, allow_unconfined=True)) if chosen else "No packages selected."
        except ValueError as e:
            text = str(e)
        output.configure(state="normal")
        output.delete("1.0", "end")
        output.insert("end", text)
        output.configure(state="disabled")
    def refresh(*_):
        highlight = tree.selection()
        position = tree.yview()[0]
        tree.delete(*tree.get_children())
        for key, row in rows.items():
            if visible(row, key):
                tree.insert("", "end", iid=key, text=row["id"], values=("yes" if key in selected else "", row["manager"], row["classification"], row["scope"], row.get("detail", "checking"), row["description"]))
        tree.selection_set([key for key in highlight if tree.exists(key)])
        tree.yview_moveto(position)
        preview()
    for variable in (query, manager, category, installed, selection):
        variable.trace_add("write", refresh)
    def toggle(event=None):
        for key in tree.selection():
            touched.add(key)
            if key in selected:
                selected.remove(key)
            elif rows[key].get("state") == "available":
                selected.add(key)
        refresh()
        return "break"
    tree.bind("<Double-1>", toggle)
    tree.bind("<space>", toggle)
    def bulk(enabled):
        for key in tree.get_children():
            touched.add(key)
            if enabled and rows[key].get("state") == "available":
                selected.add(key)
            else:
                selected.discard(key)
        refresh()
    ttk.Button(buttons, text="Select visible", command=lambda: bulk(True)).pack(side="left", padx=3)
    ttk.Button(buttons, text="Deselect visible", command=lambda: bulk(False)).pack(side="left", padx=3)
    def copy():
        app.copy_text(output.get("1.0", "end-1c"))
    ttk.Button(buttons, text="Copy commands", command=copy).pack(side="left", padx=3)
    def launch():
        chosen = [rows[k] for k in sorted(selected)]
        if not chosen:
            messagebox.showerror("Restore", "Select available packages first.", parent=win)
            return
        unsafe = any(r.get("confinement") in ("classic", "devmode") for r in chosen if r["manager"] == "snap")
        if unsafe and not messagebox.askyesno("Snap confinement", "Selection includes classic/devmode Snaps with reduced isolation. Approve these installations?", parent=win):
            return
        try:
            process, plan, receipt = packages.launch_terminal(chosen, allow_unconfined=unsafe)
            state["receipts"].append((process, plan, receipt))
            status.set("Installation terminal launched; installation is not yet complete. Closing GUI leaves package transactions running. Result: " + receipt)
        except (OSError, ValueError) as e:
            messagebox.showerror("Restore", str(e), parent=win)
    ttk.Button(buttons, text="Open installation terminal", command=launch).pack(side="right", padx=3)
    def export_baseline():
        if not rows:
            return
        managers = state["data"].get("complete_managers", [])
        if not managers:
            messagebox.showerror("Baseline", "A clean baseline requires a complete structured inventory; legacy lists are insufficient.", parent=win)
            return
        if not messagebox.askyesno("Original installation baseline", "Export only if this bundle represents a known original installation. Declare it as a baseline?", parent=win):
            return
        path = filedialog.asksaveasfilename(parent=win, defaultextension=".json")
        if path:
            import json
            try:
                with open(path, "x", encoding="utf-8") as f:
                    json.dump(dict(version=1, managers=managers, packages=[key for key, row in rows.items() if row["manager"] in managers], provenance="User-declared clean installation"), f, indent=2)
            except OSError as e:
                messagebox.showerror("Baseline", str(e), parent=win)
    ttk.Button(buttons, text="Export clean baseline…", command=export_baseline).pack(side="left", padx=3)
    def load(preserve=False):
        if not bundle.get():
            return
        state["generation"] += 1
        generation = state["generation"]
        path, evidence = bundle.get(), baseline.get() or None
        previous = set(selected) if preserve else set()
        rows.clear()
        selected.clear()
        touched.clear()
        status.set("Loading inventory and checking destination availability; network checks may take time…")
        refresh()
        def work():
            try:
                loaded, data, source_baseline = packages.load(path, evidence)
                events.put((generation, "loaded", (loaded, data, source_baseline)))
                destination = packages.Destination()
                for row in loaded:
                    if stopped.is_set() or generation != state["generation"]:
                        return
                    key = packages.identity(row)
                    available, detail = destination.status(row)
                    events.put((generation, "status", (key, available, detail, key in previous, not preserve)))
                events.put((generation, "done", None))
            except (OSError, ValueError) as e:
                events.put((generation, "error", str(e)))
        threading.Thread(target=work, daemon=True).start()
    def poll():
        if stopped.is_set():
            return
        changed = False
        for _ in range(100):
            try:
                generation, kind, value = events.get_nowait()
            except queue.Empty:
                break
            if generation != state["generation"]:
                continue
            changed = True
            if kind == "loaded":
                loaded, state["data"], state["baseline"] = value
                for row in loaded:
                    row["state"] = "checking"
                    rows[packages.identity(row)] = row
            elif kind == "status":
                key, available, detail, was_selected, allow_default = value
                rows[key].update(state=available, detail=detail)
                if key not in touched and available == "available" and (was_selected or (allow_default and rows[key]["classification"] == "added" and rows[key]["manual"])):
                    selected.add(key)
            elif kind == "done":
                release = state["data"].get("os_release", {})
                status.set(f"{len(rows)} packages checked. Baseline: {state['baseline'].get('provenance', 'imported evidence')}. Backup OS: {release}. Review release/repository differences before installing.")
            elif kind == "error":
                status.set("Restore inventory failed: " + value)
        for process, plan, receipt in list(state["receipts"]):
            if os.path.exists(receipt):
                try:
                    result = packages.read_json(receipt)
                    if not isinstance(result, dict) or result.get("status") not in ("complete", "failed", "cancelled"):
                        raise ValueError("Invalid installation result")
                    status.set("Installation result: " + result["status"] + ". Details retained at " + receipt)
                    state["receipts"].remove((process, plan, receipt))
                except (OSError, ValueError, KeyError) as e:
                    status.set("Cannot read installation result: " + str(e))
        if changed:
            refresh()
        state["timer"] = win.after(150, poll)
    poll()
    app.fit_dialog(win)
