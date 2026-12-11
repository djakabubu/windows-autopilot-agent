"""Always-on-top Winzi status and approval panel for Windows."""

from __future__ import annotations

import ctypes
import queue
import threading
import traceback
from typing import Any, Optional


class WinziOverlay:
    """Display task events in a small, non-activating Windows panel."""

    def __init__(self, bridge: Any) -> None:
        self._bridge = bridge
        self._events = bridge.subscribe_overlay_events()
        self._ready = threading.Event()
        self._startup_error: Optional[BaseException] = None
        self._thread = threading.Thread(
            target=self._run,
            name="winzi-status-overlay",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(5):
            self.close()
            raise RuntimeError("Timeout durante l'avvio del pannello Winzi.")
        if self._startup_error is not None:
            raise RuntimeError("Impossibile inizializzare il pannello Winzi.") from self._startup_error

    def close(self) -> None:
        if self._thread.is_alive():
            self._events.put({"type": "_close"})
            self._thread.join(timeout=2)

    def _run(self) -> None:
        try:
            self._run_tk()
        except Exception as exc:
            was_ready = self._ready.is_set()
            self._startup_error = exc
            self._ready.set()
            if was_ready:
                from desktop_server import write_error_log

                write_error_log("Winzi status overlay failed", traceback.format_exc())
        finally:
            self._bridge.unsubscribe_overlay_events(self._events)

    def _run_tk(self) -> None:
        import tkinter as tk

        self._root = tk.Tk()
        self._root.title("Winzi - Attività")
        self._root.overrideredirect(True)
        self._root.attributes("-topmost", True)
        self._root.configure(bg="#fffaf2")
        self._root.geometry(self._initial_geometry())

        panel = tk.Frame(
            self._root,
            bg="#fffaf2",
            highlightbackground="#d9c8ac",
            highlightthickness=1,
        )
        panel.pack(fill="both", expand=True)
        header = tk.Label(
            panel,
            text="WINZI",
            bg="#f2e6d3",
            fg="#493723",
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=9,
            anchor="w",
        )
        header.pack(fill="x")
        header.bind("<ButtonPress-1>", self._drag_start)
        header.bind("<B1-Motion>", self._drag_move)

        self._status = tk.Label(
            panel,
            text="",
            bg="#fffaf2",
            fg="#493723",
            font=("Segoe UI", 11, "bold"),
            padx=14,
            pady=10,
            anchor="w",
            justify="left",
            wraplength=380,
        )
        self._status.pack(fill="x")
        self._detail = tk.Label(
            panel,
            text="",
            bg="#fffaf2",
            fg="#5b5146",
            font=("Segoe UI", 9),
            padx=14,
            pady=2,
            anchor="w",
            justify="left",
            wraplength=380,
        )
        self._detail.pack(fill="x")

        self._approval_frame = tk.Frame(panel, bg="#fffaf2", padx=14, pady=8)
        self._approval_reason = tk.Label(
            self._approval_frame,
            text="",
            bg="#fffaf2",
            fg="#5b5146",
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=380,
        )
        self._approval_reason.pack(fill="x", pady=(0, 5))

        command_frame = tk.Frame(self._approval_frame, bg="#fffaf2")
        command_frame.pack(fill="x")
        self._command = tk.Text(
            command_frame,
            height=4,
            wrap="word",
            bg="#f4eee5",
            fg="#362f27",
            font=("Consolas", 9),
            relief="flat",
            padx=7,
            pady=6,
        )
        self._command.pack(side="left", fill="both", expand=True)
        command_scroll = tk.Scrollbar(command_frame, command=self._command.yview)
        command_scroll.pack(side="right", fill="y")
        self._command.configure(yscrollcommand=command_scroll.set, state="disabled")

        actions = tk.Frame(self._approval_frame, bg="#fffaf2")
        actions.pack(fill="x", pady=(8, 0))
        tk.Button(
            actions,
            text="Rifiuta",
            command=lambda: self._decide(False),
            bg="#eee5d9",
            fg="#493723",
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right", padx=(8, 0))
        tk.Button(
            actions,
            text="Approva",
            command=lambda: self._decide(True),
            bg="#8c5c26",
            fg="white",
            relief="flat",
            padx=14,
            pady=7,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")
        self._approval_frame.pack_forget()

        self._approval: Optional[dict[str, Any]] = None
        self._hide_after: Optional[str] = None
        self._drag_offset: Optional[tuple[int, int]] = None
        self._root.withdraw()
        self._set_non_activating()
        self._ready.set()
        self._root.after(100, self._poll_events)
        self._root.mainloop()

    def _initial_geometry(self) -> str:
        screen_width = self._root.winfo_screenwidth()
        screen_height = self._root.winfo_screenheight()
        width, height = 430, 250
        return f"{width}x{height}+{max(0, screen_width - width - 18)}+{max(0, screen_height - height - 58)}"

    def _set_non_activating(self, click_through: bool = True) -> None:
        self._root.update_idletasks()
        hwnd = ctypes.c_void_p(self._root.winfo_id())
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        set_position = user32.SetWindowPos
        set_position.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        set_position.restype = ctypes.c_int

        style = get_long(hwnd, -20)
        no_activate = 0x08000000
        tool_window = 0x00000080
        layered = 0x00080000
        transparent = 0x00000020
        extended_style = style | no_activate | tool_window | layered
        if click_through:
            extended_style |= transparent
        else:
            extended_style &= ~transparent
        ctypes.set_last_error(0)
        if set_long(hwnd, -20, extended_style) == 0:
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)
        set_layered = user32.SetLayeredWindowAttributes
        set_layered.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_ubyte, ctypes.c_uint]
        set_layered.restype = ctypes.c_int
        ctypes.set_last_error(0)
        if not set_layered(hwnd, 0, 255, 0x00000002):
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)
        hwnd_topmost = ctypes.c_void_p(-1)
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0020
        ctypes.set_last_error(0)
        if not set_position(hwnd, hwnd_topmost, 0, 0, 0, 0, flags):
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)

    def _show(self, click_through: bool = True) -> None:
        if self._hide_after is not None:
            self._root.after_cancel(self._hide_after)
            self._hide_after = None
        self._root.deiconify()
        self._root.attributes("-topmost", True)
        self._set_non_activating(click_through=click_through)

    def _hide_later(self) -> None:
        if self._hide_after is not None:
            self._root.after_cancel(self._hide_after)
        self._hide_after = self._root.after(6000, self._hide)

    def _hide(self) -> None:
        if self._approval is None:
            self._root.withdraw()
        self._hide_after = None

    def _poll_events(self) -> None:
        try:
            while True:
                event = self._events.get_nowait()
                if event.get("type") == "_close":
                    self._root.destroy()
                    return
                self._handle_event(event)
        except queue.Empty:
            pass
        self._root.after(100, self._poll_events)

    def _handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "status":
            status = event.get("status")
            step = event.get("step")
            max_steps = event.get("max_steps")
            progress = f" · passaggio {step}/{max_steps}" if step and max_steps else ""
            labels = {
                "thinking": "Sto ragionando" + progress,
                "acting": "Sto lavorando sul computer" + progress,
                "success": "Attività completata",
                "idle": "Attività fermata",
            }
            if status in labels:
                self._status.configure(text=labels[status])
                if status == "thinking":
                    self._detail.configure(text="")
                self._show()
                if status in {"success", "idle"}:
                    self._hide_later()
        elif event_type == "message":
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "approval":
            self._approval = event
            risk = str(event.get("risk") or "CAUTION")
            self._status.configure(text=f"Conferma richiesta · rischio {risk}")
            reason = str(event.get("reason") or "")
            reasons = event.get("reasons") or []
            if reasons:
                reason += ("\n" if reason else "") + "\n".join(f"• {item}" for item in reasons)
            self._approval_reason.configure(text=reason)
            self._command.configure(state="normal")
            self._command.delete("1.0", "end")
            self._command.insert("1.0", str(event.get("command") or ""))
            self._command.configure(state="disabled")
            self._detail.configure(text="Approva o rifiuta qui: la finestra dell'attività resta sullo sfondo.")
            self._approval_frame.pack(fill="x")
            self._show(click_through=False)
        elif event_type == "approval_decided":
            if self._approval and self._approval.get("id") == event.get("id"):
                self._approval = None
                self._approval_frame.pack_forget()
                self._status.configure(
                    text="Conferma registrata" if event.get("approved") else "Azione rifiutata"
                )
                self._show()
        elif event_type == "command_result":
            code = event.get("code", 1)
            self._status.configure(
                text="Azione completata" if code == 0 else
                "Comando rifiutato" if code == 125 else "Azione non riuscita"
            )
            if not self._detail.cget("text"):
                self._detail.configure(
                    text=self._short_text(str(event.get("command") or ""))
                )
            self._show()
        elif event_type == "notice":
            self._status.configure(text="Nota")
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "error":
            self._status.configure(text="Si è verificato un problema")
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "task_finished":
            self._approval = None
            self._approval_frame.pack_forget()
            if self._status.cget("text") not in {
                "Attività completata",
                "Comando rifiutato",
                "Azione non riuscita",
                "Si è verificato un problema",
            }:
                self._status.configure(text="Attività terminata")
            self._show()
            self._hide_later()

    def _decide(self, approved: bool) -> None:
        approval = self._approval
        if approval is None:
            return
        result = self._bridge.respond_to_approval(
            str(approval.get("id") or ""),
            approved,
        )
        if not result.get("ok"):
            self._detail.configure(
                text=str(result.get("error") or "Impossibile inviare la decisione.")
            )

    @staticmethod
    def _short_text(text: str, limit: int = 320) -> str:
        clean = " ".join(str(text).split())
        return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"

    def _drag_start(self, event: Any) -> None:
        self._drag_offset = (
            event.x_root - self._root.winfo_x(),
            event.y_root - self._root.winfo_y(),
        )

    def _drag_move(self, event: Any) -> None:
        if self._drag_offset is None:
            return
        x = event.x_root - self._drag_offset[0]
        y = event.y_root - self._drag_offset[1]
        self._root.geometry(f"+{x}+{y}")
