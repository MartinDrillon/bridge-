"""Fenêtre Tkinter minimaliste du lanceur Linux « Clavicore »."""

from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from functools import partial
from pathlib import Path
from tkinter import ttk
from typing import Any

from .launcher import (
    ENTITY_LABELS,
    Entity,
    EntitySnapshot,
    EntityState,
    LauncherOptions,
    LauncherService,
    SystemBackend,
    bridge_option_flags,
    default_config_path,
    load_options,
    save_options,
)

STATE_COLORS = {
    EntityState.ACTIVE: "#2e9e44",
    EntityState.PENDING: "#d98b00",
    EntityState.WAITING: "#d98b00",
    EntityState.STOPPED: "#8a8a8a",
}


class LauncherApp:
    def __init__(
        self,
        root: tk.Tk,
        *,
        bridge_dir: Path | None = None,
        config_path: Path | None = None,
    ) -> None:
        self.root = root
        self.root.title("Clavicore")
        self.root.minsize(620, 240)
        self._config_path = config_path or default_config_path()
        self._options = load_options(self._config_path)
        self._backend = SystemBackend(bridge_dir=bridge_dir)
        self._service = LauncherService(self._backend, self._current_options)
        self._queue: queue.Queue[str] = queue.Queue()
        self._pending_entities: set[Entity] = set()
        self._options_restart_pending = False
        self._closing = False
        self._destroyed = False
        self._options_visible = False
        self._console_visible = False
        self._console_lines: list[str] = []
        self._rows: dict[Entity, dict[str, Any]] = {}
        self._build_ui()
        self._refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit)
        self.root.after(1000, self._tick)
        self.root.after(100, self._poll_queue)
        self.root.after(150, self._auto_start)

    def _current_options(self) -> LauncherOptions:
        return self._options

    # -- construction de l'interface ---------------------------------------

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        self._main = main

        for entity in (Entity.UVI, Entity.BRIDGE, Entity.CONSOLE):
            row = ttk.Frame(main)
            row.pack(fill="x", pady=4)
            top = ttk.Frame(row)
            top.pack(fill="x")
            ttk.Label(
                top,
                text=ENTITY_LABELS[entity],
                font=("Sans", 10, "bold"),
                width=26,
                anchor="w",
            ).pack(side="left")
            dot = tk.Label(top, text="●", font=("Sans", 13), fg="#8a8a8a")
            dot.pack(side="left", padx=(4, 2))
            state_label = ttk.Label(top, text="arrêté", width=12, anchor="w")
            state_label.pack(side="left")
            button = ttk.Button(
                top,
                text="Démarrer",
                width=10,
                command=partial(self._on_entity_button, entity),
            )
            button.pack(side="right")
            detail = ttk.Label(row, text="", foreground="#666666", wraplength=580)
            detail.pack(fill="x", padx=(4, 0))
            self._rows[entity] = {
                "dot": dot,
                "state": state_label,
                "detail": detail,
                "button": button,
            }

        toggles = ttk.Frame(main)
        toggles.pack(fill="x", pady=(10, 0))
        self._options_toggle = ttk.Button(
            toggles, text="Options ▸", command=self._toggle_options
        )
        self._options_toggle.pack(side="left")
        self._console_toggle = ttk.Button(
            toggles, text="Console bridge ▸", command=self._toggle_console
        )
        self._console_toggle.pack(side="left", padx=(8, 0))

        self._options_frame = ttk.Frame(main, padding=(12, 4, 0, 0))
        self._var_verbose = tk.BooleanVar(value=self._options.verbose)
        self._var_no_console = tk.BooleanVar(value=self._options.no_console)
        self._var_dry_run = tk.BooleanVar(value=self._options.dry_run)
        ttk.Checkbutton(
            self._options_frame,
            text="Verbose (--verbose)",
            variable=self._var_verbose,
            command=self._option_changed,
        ).pack(anchor="w")
        ttk.Checkbutton(
            self._options_frame,
            text="Sans console interactive (--no-console)",
            variable=self._var_no_console,
            command=self._option_changed,
        ).pack(anchor="w")
        ttk.Checkbutton(
            self._options_frame,
            text="Dry-run sans Clavicore (--dry-run)",
            variable=self._var_dry_run,
            command=self._option_changed,
        ).pack(anchor="w")

        self._console_frame = ttk.Frame(main)
        console_bar = ttk.Scrollbar(self._console_frame, orient="vertical")
        self._console_text = tk.Text(
            self._console_frame,
            height=10,
            wrap="none",
            state="disabled",
            background="#111111",
            foreground="#dddddd",
            insertbackground="#dddddd",
            yscrollcommand=console_bar.set,
        )
        console_bar.configure(command=self._console_text.yview)
        console_bar.pack(side="right", fill="y")
        self._console_text.pack(side="top", fill="both", expand=True)
        entry_row = ttk.Frame(self._console_frame)
        entry_row.pack(fill="x", pady=(4, 0))
        self._console_entry_var = tk.StringVar()
        self._console_entry = ttk.Entry(
            entry_row, textvariable=self._console_entry_var
        )
        self._console_entry.pack(side="left", fill="x", expand=True)
        self._console_entry.bind("<Return>", self._on_console_submit)
        ttk.Button(
            entry_row, text="Envoyer", command=self._send_console_line
        ).pack(side="left", padx=(6, 0))

        footer = ttk.Frame(main)
        footer.pack(fill="x", pady=(12, 0))
        self._footer = footer
        self._footer_label = ttk.Label(footer, text="", foreground="#666666")
        self._footer_label.pack(side="left")
        self._quit_button = ttk.Button(
            footer, text="Quitter", command=self.on_quit
        )
        self._quit_button.pack(side="right")

    def _toggle_options(self) -> None:
        self._options_visible = not self._options_visible
        if self._options_visible:
            self._options_frame.pack(fill="x", pady=(4, 0))
            self._options_toggle.configure(text="Options ▾")
        else:
            self._options_frame.pack_forget()
            self._options_toggle.configure(text="Options ▸")

    def _toggle_console(self) -> None:
        self._console_visible = not self._console_visible
        if self._console_visible:
            self._console_frame.pack(
                fill="both", expand=True, pady=(8, 0), before=self._footer
            )
            self._console_toggle.configure(text="Console bridge ▾")
            self._render_console_lines()
            self._console_entry.focus_set()
        else:
            self._console_frame.pack_forget()
            self._console_toggle.configure(text="Console bridge ▸")

    def _render_console_lines(self) -> None:
        self._console_text.configure(state="normal")
        self._console_text.delete("1.0", "end")
        if self._console_lines:
            self._console_text.insert("1.0", "\n".join(self._console_lines) + "\n")
        self._console_text.configure(state="disabled")
        self._console_text.see("end")

    def _append_console_line(self, line: str) -> None:
        self._console_lines.append(line)
        if len(self._console_lines) > 2000:
            del self._console_lines[: len(self._console_lines) - 2000]
        if self._console_visible:
            self._console_text.configure(state="normal")
            self._console_text.insert("end", line + "\n")
            self._console_text.configure(state="disabled")
            self._console_text.see("end")

    def _send_console_line(self) -> None:
        line = self._console_entry_var.get().strip()
        if not line:
            return
        self._console_entry_var.set("")
        self._append_console_line(f"> {line}")
        if self._options.no_console:
            self._append_console_line(
                "[lanceur] console bridge désactivée (--no-console)"
            )
            return
        if not self._backend.is_active(Entity.BRIDGE):
            self._append_console_line("[lanceur] bridge inactif")
            return
        if not self._backend.send_bridge_command(line):
            self._append_console_line(
                "[lanceur] envoi impossible (console bridge indisponible)"
            )

    def _on_console_submit(self, _event: object = None) -> str:
        self._send_console_line()
        return "break"

    def _option_changed(self) -> None:
        previous = self._options
        self._options = LauncherOptions(
            verbose=bool(self._var_verbose.get()),
            no_console=bool(self._var_no_console.get()),
            dry_run=bool(self._var_dry_run.get()),
        )
        try:
            save_options(self._config_path, self._options)
        except OSError as exc:
            self._footer_label.configure(text=f"Config non enregistrée : {exc}")
        if self._options == previous or self._closing:
            return
        flags = " ".join(bridge_option_flags(self._options)) or "aucune option"
        if not self._backend.is_active(Entity.BRIDGE):
            self._append_console_line(
                f"[lanceur] options enregistrées ({flags}) — bridge inactif"
            )
            return
        if Entity.BRIDGE in self._pending_entities:
            self._options_restart_pending = True
            return
        self._restart_bridge_for_options(flags)

    def _restart_bridge_for_options(self, flags: str) -> None:
        self._options_restart_pending = False
        self._append_console_line(
            f"[lanceur] options modifiées ({flags}) — redémarrage du bridge"
        )

        def action() -> None:
            ok = self._service.restart(Entity.BRIDGE)
            message = (
                "[lanceur] bridge redémarré (options actives)"
                if ok
                else "[lanceur] redémarrage du bridge impossible"
            )
            self._queue.put(f"notice:{message}")

        self._run_background(action, tag=Entity.BRIDGE)

    # -- actions -------------------------------------------------------------

    def _run_background(
        self, action: Callable[[], object], *, tag: Entity | None = None
    ) -> None:
        if tag is not None:
            self._pending_entities.add(tag)

        def runner() -> None:
            try:
                action()
            finally:
                self._queue.put(
                    f"done:{tag.value}" if tag is not None else "refresh"
                )

        threading.Thread(target=runner, daemon=True).start()

    def _auto_start(self) -> None:
        if self._closing:
            return
        self._run_background(self._service.start_missing)

    def _on_entity_button(self, entity: Entity) -> None:
        if self._closing or entity in self._pending_entities:
            return
        snapshot = self._service.snapshot(entity)
        if snapshot.state is EntityState.ACTIVE:
            action: Callable[[], object] = lambda: self._service.stop(entity)
        else:
            action = lambda: self._service.start(entity)
        self._run_background(action, tag=entity)
        self._refresh()

    def on_quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._quit_button.configure(state="disabled")
        self._footer_label.configure(text="Arrêt en cours…")
        for widgets in self._rows.values():
            widgets["button"].configure(state="disabled")

        def worker() -> None:
            try:
                self._service.stop_all()
            finally:
                self._queue.put("closed")

        threading.Thread(target=worker, daemon=True).start()

    # -- rafraîchissement ----------------------------------------------------

    def _update_row(self, entity: Entity, snapshot: EntitySnapshot) -> None:
        widgets = self._rows[entity]
        widgets["dot"].configure(fg=STATE_COLORS[snapshot.state])
        widgets["state"].configure(text=snapshot.label)
        widgets["detail"].configure(text=snapshot.detail)
        busy = snapshot.busy or entity in self._pending_entities or self._closing
        widgets["button"].configure(
            text=snapshot.button_label,
            state="disabled" if busy else "normal",
        )

    def _refresh(self) -> None:
        if self._destroyed:
            return
        for entity in (Entity.UVI, Entity.BRIDGE, Entity.CONSOLE):
            self._update_row(entity, self._service.snapshot(entity))

    def _tick(self) -> None:
        if self._destroyed:
            return
        self._refresh()
        if not self._closing:
            self.root.after(1000, self._tick)

    def _poll_queue(self) -> None:
        if self._destroyed:
            return
        for line in self._backend.drain_bridge_output():
            self._append_console_line(line)
        changed = False
        while True:
            try:
                event = self._queue.get_nowait()
            except queue.Empty:
                break
            changed = True
            if event == "closed":
                self._destroyed = True
                self.root.destroy()
                return
            if event.startswith("notice:"):
                self._append_console_line(event.split(":", 1)[1])
                continue
            if event.startswith("done:"):
                tag = event.split(":", 1)[1]
                for entity in Entity:
                    if entity.value == tag:
                        self._pending_entities.discard(entity)
                if (
                    tag == Entity.BRIDGE.value
                    and self._options_restart_pending
                    and not self._closing
                    and self._backend.is_active(Entity.BRIDGE)
                ):
                    flags = (
                        " ".join(bridge_option_flags(self._options))
                        or "aucune option"
                    )
                    self._restart_bridge_for_options(flags)
        if changed:
            self._refresh()
        self.root.after(100, self._poll_queue)


def main(bridge_dir: Path | None = None) -> int:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Clavicore : affichage graphique indisponible : {exc}", file=sys.stderr)
        return 1
    LauncherApp(root, bridge_dir=bridge_dir)
    root.mainloop()
    return 0
