"""Always-on-top Winzi mascot overlay for Windows.

A small Clippy-style companion: the amber mascot floats in the corner and a
speech bubble above it reports what Winzi is doing and asks for approvals.
The window never activates itself, so it cannot steal focus from the window
being automated; while it is only reporting status it also lets mouse clicks
pass through to the windows underneath.

Run as its own process (``python desktop_overlay.py``). It talks to the local
desktop server over HTTP: it polls ``/api/overlay-events`` for task events and
posts approval decisions to ``/api/approval``.
"""

from __future__ import annotations

import ctypes
import json
import math
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Optional

HOST = "127.0.0.1"
PORT = 43127
BASE_URL = f"http://{HOST}:{PORT}"
POLL_SECONDS = 0.15
SERVER_WAIT_SECONDS = 30

# Palette shared with the React mascot (ui/src/Mascot.tsx).
AMBER_LIGHT = "#f4cb70"
AMBER_MID = "#d99a3b"
AMBER_DARK = "#b9702f"
INK = "#332d26"
BROWN = "#75532f"
BUBBLE_BG = "#fffdf7"
BUBBLE_BORDER = "#c9a86a"
TEXT_DARK = "#362f27"
TEXT_SOFT = "#5b5146"
SUCCESS_GREEN = "#5f886f"
ERROR_RED = "#bd765c"

# Mascot geometry on a 120x120 canvas: the amber blob path from
# ui/public/winzi.svg sampled along its Bézier curves and scaled by 0.45.
MASCOT_W = 120
MASCOT_H = 120
BODY_POINTS = [
    (6, 73), (7, 66), (8, 60), (8, 54), (9, 48), (9, 42), (10, 37),
    (11, 31), (13, 26), (17, 22), (19, 18), (22, 14), (26, 11), (30, 8),
    (34, 6), (38, 5), (42, 4), (47, 4), (51, 5), (55, 6), (58, 8),
    (61, 11), (63, 14), (64, 17), (64, 20), (64, 24), (62, 27), (61, 30),
    (59, 32), (56, 34), (53, 36), (50, 37), (46, 37), (42, 37), (39, 37),
    (36, 36), (34, 36), (31, 36), (29, 36), (26, 38), (24, 40), (22, 42),
    (21, 46), (20, 49), (20, 52), (21, 55), (22, 59), (24, 62), (27, 65),
    (30, 68), (34, 70), (38, 71), (43, 72), (48, 71), (53, 71), (57, 69),
    (61, 67), (65, 64), (69, 60), (73, 56), (76, 53), (79, 49), (81, 44),
    (84, 39), (86, 34), (88, 29), (86, 38), (85, 48), (82, 55), (79, 61),
    (74, 67), (70, 72), (65, 78), (59, 82), (53, 85), (47, 88), (40, 90),
    (33, 91), (26, 91), (21, 90), (15, 88), (11, 85), (9, 83), (8, 81),
    (8, 78), (7, 75), (7, 72), (7, 69), (6, 66),
]
EYE_LEFT = (27, 26)
EYE_RIGHT = (39, 25)
MOUTH_Y = 37
# Transparent color key: magenta never appears in the UI, unlike black.
TRANSPARENT = "#ff00ff"
TRANSPARENT_RGB = 0xFF00FF
# Warm gradient halo behind the mascot (concentric ovals, light to dark).
HALO_COLORS = ["#fbeecd", "#f7e3b8", "#f2d69c", "#eec987", "#e9bc72"]


def _request_json(path: str, body: Optional[dict[str, Any]] = None) -> Any:
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        BASE_URL + path,
        data=data,
        headers=headers,
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def _server_ready() -> bool:
    try:
        payload = _request_json("/api/health")
        return isinstance(payload, dict) and payload.get("ok") is True
    except (OSError, ValueError, urllib.error.URLError):
        return False


class WinziOverlay:
    """Floating mascot plus speech bubble, driven by server events."""

    def __init__(self) -> None:
        self._approval: Optional[dict[str, Any]] = None
        self._hide_after: Optional[str] = None
        self._drag_offset: Optional[tuple[int, int]] = None
        self._state = "idle"
        self._blink = False
        self._bob_phase = 0.0
        self._gaze = (0, 0)
        self._closing = False
        self._capturing = False
        self._server_seen = False

    # ------------------------------------------------------------------ UI

    def run(self) -> None:
        import tkinter as tk

        self._tk = tk
        self._root = tk.Tk()
        self._root.title("Winzi")
        self._root.overrideredirect(True)
        self._root.attributes("-topmost", True)
        self._root.configure(bg=TRANSPARENT)

        self._bubble = tk.Frame(
            self._root,
            bg="#fdf3df",
            highlightbackground=BUBBLE_BORDER,
            highlightthickness=2,
        )
        self._bubble.pack(fill="x", padx=6, pady=(6, 0))

        self._status = tk.Label(
            self._bubble,
            text="",
            bg=BUBBLE_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 11, "bold"),
            padx=12,
            pady=6,
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self._status.pack(fill="x")
        self._detail = tk.Label(
            self._bubble,
            text="",
            bg=BUBBLE_BG,
            fg=TEXT_SOFT,
            font=("Segoe UI", 9),
            padx=12,
            pady=2,
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self._detail.pack(fill="x")

        self._approval_frame = tk.Frame(self._bubble, bg=BUBBLE_BG, padx=12, pady=6)
        self._approval_reason = tk.Label(
            self._approval_frame,
            text="",
            bg=BUBBLE_BG,
            fg=TEXT_SOFT,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self._approval_reason.pack(fill="x", pady=(0, 5))

        command_frame = tk.Frame(self._approval_frame, bg=BUBBLE_BG)
        command_frame.pack(fill="x")
        self._command = tk.Text(
            command_frame,
            height=4,
            wrap="word",
            bg="#f4eee5",
            fg=TEXT_DARK,
            font=("Consolas", 9),
            relief="flat",
            padx=7,
            pady=6,
        )
        self._command.pack(side="left", fill="both", expand=True)
        command_scroll = tk.Scrollbar(command_frame, command=self._command.yview)
        command_scroll.pack(side="right", fill="y")
        self._command.configure(yscrollcommand=command_scroll.set, state="disabled")

        actions = tk.Frame(self._approval_frame, bg=BUBBLE_BG)
        actions.pack(fill="x", pady=(8, 2))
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
            cursor="hand2",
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
            cursor="hand2",
        ).pack(side="right")
        self._approval_frame.pack_forget()

        # Speech-bubble tail pointing down at the mascot.
        self._tail = tk.Canvas(self._root, width=36, height=16, bg=TRANSPARENT, highlightthickness=0)
        self._tail.pack(anchor="e", padx=34, pady=0)
        self._tail.create_polygon(
            4, 0, 32, 0, 18, 15,
            fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=2,
        )
        self._tail.create_line(6, 1, 30, 1, fill=BUBBLE_BG, width=3)

        self._canvas = tk.Canvas(
            self._root,
            width=MASCOT_W,
            height=MASCOT_H,
            bg=TRANSPARENT,
            highlightthickness=0,
        )
        self._canvas.pack(anchor="e", padx=10, pady=(0, 4))
        self._draw_mascot()

        self._root.bind("<Motion>", self._track_gaze)
        self._canvas.bind("<ButtonPress-1>", self._drag_start)
        self._canvas.bind("<B1-Motion>", self._drag_move)
        self._tail.bind("<ButtonPress-1>", self._drag_start)
        self._tail.bind("<B1-Motion>", self._drag_move)

        self._root.geometry(self._initial_geometry())
        self._root.withdraw()
        self._set_non_activating()
        self._root.after(120, self._poll_events)
        self._root.after(400, self._schedule_blink)
        self._root.after(90, self._animate)
        self._root.mainloop()

    def _draw_mascot(self) -> None:
        canvas = self._canvas
        canvas.delete("all")
        bob = 0 if self._state == "error" else int(2 * math.sin(self._bob_phase))
        # Warm gradient halo behind the mascot.
        cx, cy = 47, 48 + bob
        for index, color in enumerate(HALO_COLORS):
            radius = 50 - index * 7
            canvas.create_oval(
                cx - radius, cy - radius,
                cx + radius, cy + radius,
                fill=color, outline="",
            )
        points: list[int] = []
        for x, y in BODY_POINTS:
            points.extend([x, y + bob])
        canvas.create_polygon(
            points,
            fill=AMBER_MID,
            outline=AMBER_DARK,
            width=2,
        )
        # Soft highlight on the upper-left of the body.
        canvas.create_oval(18, 25 + bob, 39, 43 + bob, fill=AMBER_LIGHT, outline="")
        canvas.create_oval(21, 27 + bob, 36, 40 + bob, fill="#f7dc9a", outline="")

        gaze_x, gaze_y = self._gaze
        for cx, cy in (EYE_LEFT, EYE_RIGHT):
            if self._blink:
                canvas.create_line(cx - 3, cy + bob, cx + 3, cy + bob, fill=INK, width=2)
            else:
                canvas.create_oval(
                    cx - 2 + gaze_x, cy - 3 + bob + gaze_y,
                    cx + 2 + gaze_x, cy + 3 + bob + gaze_y,
                    fill=INK, outline="",
                )

        if self._state == "error":
            canvas.create_line(24, 22 + bob, 30, 24 + bob, fill=BROWN, width=2)
            canvas.create_line(37, 24 + bob, 43, 22 + bob, fill=BROWN, width=2)
            canvas.create_arc(
                29, MOUTH_Y - 3 + bob, 38, MOUTH_Y + 3 + bob,
                start=200, extent=140, style="arc", fill=INK, width=2,
            )
        elif self._state in {"thinking", "approval"}:
            canvas.create_line(24, 22 + bob, 30, 21 + bob, fill=BROWN, width=2)
            canvas.create_line(37, 21 + bob, 43, 22 + bob, fill=BROWN, width=2)
            canvas.create_oval(
                32, MOUTH_Y - 2 + bob, 36, MOUTH_Y + 2 + bob,
                fill=INK, outline="",
            )
        elif self._state == "speaking":
            canvas.create_oval(
                31, MOUTH_Y - 3 + bob, 37, MOUTH_Y + 3 + bob,
                fill=INK, outline="",
            )
        else:
            canvas.create_arc(
                29, MOUTH_Y - 3 + bob, 38, MOUTH_Y + 3 + bob,
                start=200, extent=140, style="arc", fill=INK, width=2,
            )

        if self._state in {"thinking", "approval"}:
            for index, (cx, cy) in enumerate(((84, 42), (88, 39), (93, 42))):
                radius = 2 if (int(self._bob_phase) + index) % 3 == 0 else 1
                canvas.create_oval(
                    cx - radius, cy - radius + bob,
                    cx + radius, cy + radius + bob,
                    fill="#8d632f", outline="",
                )
        elif self._state == "success":
            canvas.create_oval(86, 38, 100, 52, fill=SUCCESS_GREEN, outline="")
            canvas.create_line(89, 45, 92, 48, fill="white", width=2)
            canvas.create_line(92, 48, 97, 41, fill="white", width=2)
        elif self._state == "error":
            canvas.create_oval(86, 38, 100, 52, fill=ERROR_RED, outline="")
            canvas.create_line(93, 41, 93, 47, fill="white", width=2)
            canvas.create_oval(92, 48, 94, 50, fill="white", outline="")

    # ------------------------------------------------------------- animation

    def _animate(self) -> None:
        if self._closing:
            return
        self._bob_phase += 0.35
        if self._state == "thinking":
            self._bob_phase += 0.25
        self._draw_mascot()
        self._root.after(90, self._animate)

    def _schedule_blink(self) -> None:
        if self._closing:
            return
        self._blink = True
        self._draw_mascot()
        self._root.after(150, self._end_blink)

    def _end_blink(self) -> None:
        if self._closing:
            return
        self._blink = False
        self._draw_mascot()
        self._root.after(2800 + int(2000 * random.random()), self._schedule_blink)

    def _track_gaze(self, event: Any) -> None:
        try:
            pointer_x = self._root.winfo_pointerx()
            pointer_y = self._root.winfo_pointery()
            mascot_x = self._root.winfo_x() + MASCOT_W
            mascot_y = self._root.winfo_y() + self._root.winfo_height() - 40
            dx = pointer_x - mascot_x
            dy = pointer_y - mascot_y
            self._gaze = (
                max(-2, min(2, int(dx / 120))),
                max(-1, min(2, int(dy / 160))),
            )
        except Exception:
            pass

    # ------------------------------------------------------------ window bits

    def _initial_geometry(self) -> str:
        screen_width = self._root.winfo_screenwidth()
        screen_height = self._root.winfo_screenheight()
        width = 320
        height = 330
        return f"{width}x{height}+{max(0, screen_width - width - 14)}+{max(0, screen_height - height - 52)}"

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
        # Color-key transparency on magenta: that exact color is see-through,
        # so the window background disappears over other windows without
        # punching holes in dark text or outlines.
        if not set_layered(hwnd, TRANSPARENT_RGB, 0, 0x00000001):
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
        # Exclude this window from screen capture so screenshots taken by
        # Winzi do not contain the mascot/bubble. WDA_EXCLUDEFROMCAPTURE
        # (0x11) needs Windows 10 2004+; fall back to WDA_MONITOR (0x1),
        # which still hides the window from BitBlt captures on older builds.
        # Never let this optional hardening crash the overlay.
        try:
            set_affinity = user32.SetWindowDisplayAffinity
            set_affinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            set_affinity.restype = ctypes.c_int
            ctypes.set_last_error(0)
            if not set_affinity(hwnd, 0x00000011):
                ctypes.set_last_error(0)
                set_affinity(hwnd, 0x00000001)
        except Exception:
            pass

    def _show(self, click_through: bool = True) -> None:
        if self._capturing:
            return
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

    def _close(self) -> None:
        self._closing = True
        self._root.destroy()

    # ---------------------------------------------------------------- events

    def _poll_events(self) -> None:
        if self._closing:
            return
        try:
            events = _request_json("/api/overlay-events")
        except (OSError, ValueError, urllib.error.URLError):
            events = None
        if events is None:
            if self._server_seen:
                self._close()
                return
        else:
            self._server_seen = True
            if isinstance(events, list):
                for event in events:
                    if isinstance(event, dict):
                        self._handle_event(event)
        self._root.after(int(POLL_SECONDS * 1000), self._poll_events)

    def _handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "capture_starting":
            # Hide so the mascot/bubble are not captured in the screenshot.
            self._capturing = True
            if self._hide_after is not None:
                self._root.after_cancel(self._hide_after)
                self._hide_after = None
            self._root.withdraw()
            self._root.update_idletasks()
            time.sleep(0.25)
        elif event_type == "capture_finished":
            self._capturing = False
            if self._approval is None:
                self._show()
        elif event_type == "status":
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
                self._state = status
                self._status.configure(text=labels[status])
                if status == "thinking":
                    self._detail.configure(text="")
                self._show()
                if status in {"success", "idle"}:
                    self._hide_later()
        elif event_type == "message":
            self._state = "speaking"
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "approval":
            self._state = "approval"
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
                self._state = "acting" if event.get("approved") else "error"
                self._status.configure(
                    text="Conferma registrata" if event.get("approved") else "Azione rifiutata"
                )
                self._show()
        elif event_type == "command_result":
            code = event.get("code", 1)
            self._state = "success" if code == 0 else "error"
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
            self._state = "speaking"
            self._status.configure(text="Nota")
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "error":
            self._state = "error"
            self._status.configure(text="Si è verificato un problema")
            self._detail.configure(text=self._short_text(event.get("text", "")))
            self._show()
        elif event_type == "task_finished":
            self._approval = None
            self._approval_frame.pack_forget()
            if self._state not in {"success", "error"}:
                self._state = "success"
                self._status.configure(text="Attività terminata")
            self._show()
            self._hide_later()

    def _decide(self, approved: bool) -> None:
        approval = self._approval
        if approval is None:
            return

        def send() -> None:
            try:
                result = _request_json(
                    "/api/approval",
                    {"approvalId": str(approval.get("id") or ""), "approved": approved},
                )
            except (OSError, ValueError, urllib.error.URLError) as exc:
                result = {"ok": False, "error": str(exc)}
            if not result.get("ok"):
                self._root.after(
                    0,
                    lambda: self._detail.configure(
                        text=str(result.get("error") or "Impossibile inviare la decisione.")
                    ),
                )

        threading.Thread(target=send, name="winzi-overlay-decision", daemon=True).start()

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


def main() -> int:
    if sys.platform != "win32":
        return 0
    deadline = time.monotonic() + SERVER_WAIT_SECONDS
    while time.monotonic() < deadline:
        if _server_ready():
            break
        time.sleep(0.25)
    else:
        return 0
    WinziOverlay().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
