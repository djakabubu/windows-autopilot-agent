"""Winzi desktop overlay for Windows: an antialiased mascot and a speech bubble.

The mascot is a per-pixel alpha layered window: it is rendered in software with
smooth edges and a soft halo, then pushed with UpdateLayeredWindow, so there is
no colour-key fringe. The speech bubble is an ordinary Tk window that is
click-through while Winzi only reports progress and accepts clicks only while
an approval is pending. Neither window activates itself, so focus stays on the
window being automated.

Runs as its own process (``python desktop_overlay.py``) and talks to the local
desktop server over HTTP: it polls ``/api/overlay-events``, posts approval
decisions to ``/api/approval`` and acknowledges a hide for a screen capture via
``/api/overlay-ack``.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import random
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Optional

from computer_control import BITMAPINFO

HOST = "127.0.0.1"
PORT = 43127
BASE_URL = f"http://{HOST}:{PORT}"
POLL_MS = 150
FRAME_MS = 70
SERVER_WAIT_SECONDS = 30
EDGE_RIGHT = 14
EDGE_BOTTOM = 52

MASCOT_SIZE = 120
BUBBLE_WIDTH = 300
BUBBLE_PAD = 14
TAIL_HEIGHT = 12
HIDE_DELAY_MS = 6000

CREAM = "#fffaf0"
CREAM_EDGE = "#d9b779"
TEXT = "#3b2f22"
TEXT_SOFT = "#6d5d4b"
CODE_BG = "#f4ead8"
ACCENT = "#b8742a"
NEUTRAL_BUTTON = "#efe5d3"
NEUTRAL_TEXT = "#5a4630"
SUCCESS = "#5f886f"
ERROR = "#bd765c"
RISK_COLORS = {"SAFE": "#5f886f", "CAUTION": "#c9892b", "DANGEROUS": "#b5523b"}
FONT_TITLE = ("Segoe UI Semibold", 11)
FONT_BODY = ("Segoe UI", 9)
FONT_CODE = ("Consolas", 9)
FONT_BUTTON = ("Segoe UI Semibold", 9)

# Mascot palette (RGB) and geometry on a 120 px canvas, traced from
# ui/public/winzi.svg (the same amber blob as the React mascot).
AMBER_TOP = (244, 203, 112)
AMBER_BOTTOM = (185, 112, 47)
HIGHLIGHT = (255, 242, 200)
HALO_INNER = (255, 247, 226)
HALO_OUTER = (246, 222, 170)
INK = (51, 45, 38)
BROWN = (117, 83, 47)
DOT = (141, 99, 47)
WHITE = (255, 255, 255)
SUCCESS_RGB = (95, 136, 111)
ERROR_RGB = (189, 118, 92)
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
EYE_LEFT = (38.0, 30.0)
EYE_RIGHT = (51.0, 29.0)
MOUTH_CENTER = (44.0, 40.0)
BADGE_CENTER = (104.0, 16.0)
DOTS = [(106.0, 34.0), (111.0, 28.0), (116.0, 34.0)]

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_FLAGS = 0x0001 | 0x0002 | 0x0010 | 0x0020  # NOSIZE | NOMOVE | NOACTIVATE | FRAMECHANGED
ULW_ALPHA = 0x00000002
AC_SRC_ALPHA = 0x01


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


# ------------------------------------------------------------- rasterization

def _blend(buf: bytearray, offset: int, rgb: tuple[int, ...], alpha: float) -> None:
    """Composite a straight-colour source over premultiplied BGRA pixels."""
    inv = 1.0 - alpha
    r, g, b = rgb
    buf[offset] = min(255, int(b * alpha + buf[offset] * inv))
    buf[offset + 1] = min(255, int(g * alpha + buf[offset + 1] * inv))
    buf[offset + 2] = min(255, int(r * alpha + buf[offset + 2] * inv))
    buf[offset + 3] = min(255, int(255 * alpha + buf[offset + 3] * inv))


def _ellipse(buf: bytearray, size: int, cx: float, cy: float, rx: float, ry: float,
             rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    x0, x1 = max(0, int(cx - rx - 1)), min(size - 1, int(cx + rx + 1))
    y0, y1 = max(0, int(cy - ry - 1)), min(size - 1, int(cy + ry + 1))
    edge = min(rx, ry)
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            dx = (x + 0.5 - cx) / rx
            dy = (y + 0.5 - cy) / ry
            coverage = max(0.0, min(1.0, (1.0 - math.hypot(dx, dy)) * edge + 0.5)) * alpha
            if coverage > 0:
                _blend(buf, (y * size + x) * 4, rgb, coverage)


def _disc(buf: bytearray, size: int, cx: float, cy: float, radius: float,
          rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    _ellipse(buf, size, cx, cy, radius, radius, rgb, alpha)


def _stroke(buf: bytearray, size: int, points: list[tuple[float, float]], width: float,
            rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        steps = max(1, int(math.hypot(x1 - x0, y1 - y0) * 2))
        for step in range(steps + 1):
            t = step / steps
            _disc(buf, size, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, width / 2, rgb, alpha)


def _arc(cx: float, cy: float, rx: float, ry: float, start: float, end: float,
         steps: int = 16) -> list[tuple[float, float]]:
    points = []
    for index in range(steps + 1):
        angle = math.radians(start + (end - start) * index / steps)
        points.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
    return points


def _lerp(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, ...]:
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def _polygon_coverage(points: list[tuple[float, float]], size: int, samples: int = 4) -> list[float]:
    """Exact-area coverage per pixel using horizontal sub-scanlines."""
    coverage = [0.0] * (size * size)
    count = len(points)
    for row in range(size):
        for sample in range(samples):
            y = row + (sample + 0.5) / samples
            crossings = []
            for index in range(count):
                x1, y1 = points[index]
                x2, y2 = points[(index + 1) % count]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    crossings.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            crossings.sort()
            for left, right in zip(crossings[0::2], crossings[1::2]):
                left = max(0.0, left)
                right = min(float(size), right)
                pixel = int(left)
                while pixel < right and pixel < size:
                    overlap = min(right, pixel + 1) - max(left, pixel)
                    if overlap > 0:
                        coverage[row * size + pixel] += overlap / samples
                    pixel += 1
    return coverage


def _render_base() -> bytearray:
    """Static mascot: soft halo behind an antialiased amber body."""
    size = MASCOT_SIZE
    buf = bytearray(size * size * 4)
    center, radius = 47.0, 58.0
    for y in range(size):
        for x in range(size):
            distance = math.hypot(x + 0.5 - center, y + 0.5 - center) / radius
            if distance < 1.0:
                alpha = (1.0 - distance) ** 1.8 * 0.9
                _blend(buf, (y * size + x) * 4, _lerp(HALO_INNER, HALO_OUTER, distance), alpha)
    for index, cov in enumerate(_polygon_coverage(BODY_POINTS, size)):
        if cov <= 0:
            continue
        x, y = index % size, index // size
        base = _lerp(AMBER_TOP, AMBER_BOTTOM, max(0.0, min(1.0, (y - 4) / 88.0)))
        glow = math.exp(-((x + 0.5 - 34) ** 2 + (y + 0.5 - 30) ** 2) / (2 * 9.0 ** 2)) * 0.6
        _blend(buf, index * 4, _lerp(base, HIGHLIGHT, glow), min(1.0, cov))
    return buf


# ------------------------------------------------------------------ win32

class _LayeredWindow:
    """Pushes premultiplied BGRA frames to a per-pixel alpha window via GDI."""

    def __init__(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._user32.GetDC.restype = ctypes.c_void_p
        self._user32.GetDC.argtypes = [ctypes.c_void_p]
        self._user32.UpdateLayeredWindow.restype = wintypes.BOOL
        self._user32.UpdateLayeredWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
            ctypes.c_void_p, ctypes.POINTER(_POINT), wintypes.DWORD,
            ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
        ]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.DWORD,
        ]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        self._screen_dc = self._user32.GetDC(None)
        self._memory_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(info.bmiHeader)
        info.bmiHeader.biWidth = MASCOT_SIZE
        info.bmiHeader.biHeight = -MASCOT_SIZE  # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(
            self._memory_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0,
        )
        if not bitmap or not bits.value:
            raise OSError("Impossibile creare il buffer del pannello Winzi.")
        self._bits = bits.value
        gdi32.SelectObject(self._memory_dc, bitmap)

    def push(self, hwnd: int, x: int, y: int, pixels: bytes) -> bool:
        ctypes.memmove(self._bits, pixels, len(pixels))
        destination = _POINT(int(x), int(y))
        size = _SIZE(MASCOT_SIZE, MASCOT_SIZE)
        source = _POINT(0, 0)
        blend = _BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        return bool(self._user32.UpdateLayeredWindow(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(self._screen_dc),
            ctypes.byref(destination), ctypes.byref(size),
            ctypes.c_void_p(self._memory_dc), ctypes.byref(source),
            0, ctypes.byref(blend), ULW_ALPHA,
        ))


def _style_window(hwnd: int, layered: bool, click_through: bool) -> None:
    """Make a Tk toplevel non-activating and optionally click-through."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    extended = get_long(hwnd, GWL_EXSTYLE) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    if layered:
        extended |= WS_EX_LAYERED
    if click_through:
        extended |= WS_EX_TRANSPARENT
    else:
        extended &= ~WS_EX_TRANSPARENT
    set_long(hwnd, GWL_EXSTYLE, extended)
    user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, SWP_FLAGS)


# ---------------------------------------------------------------- server io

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


# ------------------------------------------------------------------ overlay

class WinziOverlay:
    """Mascot plus speech bubble, driven by server events."""

    def __init__(self) -> None:
        self._base = _render_base()
        self._layer: Optional[_LayeredWindow] = None
        self._state = "idle"
        self._title = "Winzi"
        self._detail = ""
        self._approval: Optional[dict[str, Any]] = None
        self._blink = False
        self._phase = 0.0
        self._visible = False
        self._capturing = False
        self._closing = False
        self._server_seen = False
        self._hide_job: Optional[str] = None
        self._drag: Optional[tuple[int, int]] = None
        self._mascot_x = 0
        self._mascot_y = 0
        self._screen_w = 0
        self._bubble_total = 0

    def run(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        self._root = root
        root.withdraw()
        self._screen_w = root.winfo_screenwidth()
        self._mascot_x = self._screen_w - MASCOT_SIZE - EDGE_RIGHT
        self._mascot_y = root.winfo_screenheight() - MASCOT_SIZE - EDGE_BOTTOM

        self._mascot = tk.Toplevel(root)
        self._mascot.overrideredirect(True)
        self._mascot.attributes("-topmost", True)
        self._mascot.geometry(f"{MASCOT_SIZE}x{MASCOT_SIZE}+{self._mascot_x}+{self._mascot_y}")
        self._mascot.bind("<ButtonPress-1>", self._on_press)
        self._mascot.bind("<B1-Motion>", self._on_drag)
        self._mascot.bind("<ButtonRelease-1>", self._on_release)
        self._mascot.withdraw()

        self._bubble = tk.Toplevel(root)
        self._bubble.overrideredirect(True)
        self._bubble.attributes("-topmost", True)
        self._canvas = tk.Canvas(
            self._bubble, width=BUBBLE_WIDTH, height=120,
            bg=CREAM, highlightthickness=0, bd=0,
        )
        self._canvas.pack()
        self._canvas.tag_bind("approve", "<ButtonPress-1>", lambda _event: self._decide(True))
        self._canvas.tag_bind("reject", "<ButtonPress-1>", lambda _event: self._decide(False))
        self._bubble.withdraw()

        root.after(POLL_MS, self._poll)
        root.after(FRAME_MS, self._frame)
        root.after(400, self._schedule_blink)
        root.mainloop()

    # ------------------------------------------------------------ windows

    def _show(self, click_through: bool = True) -> None:
        if self._capturing:
            return
        self._cancel_hide()
        self._visible = True
        if self._layer is None:
            self._layer = _LayeredWindow()
        self._mascot.deiconify()
        self._bubble.deiconify()
        self._root.update_idletasks()
        _style_window(self._hwnd(self._mascot), layered=True, click_through=False)
        _style_window(self._hwnd(self._bubble), layered=False, click_through=click_through)
        self._layout()
        self._paint_mascot()

    def _hide(self) -> None:
        self._hide_job = None
        if self._approval is None:
            self._visible = False
            self._mascot.withdraw()
            self._bubble.withdraw()

    def _hide_later(self) -> None:
        self._cancel_hide()
        self._hide_job = self._root.after(HIDE_DELAY_MS, self._hide)

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            self._root.after_cancel(self._hide_job)
            self._hide_job = None

    def _hwnd(self, window: Any) -> int:
        return int(window.wm_frame(), 16)

    def _refresh(self, click_through: bool = True) -> None:
        self._layout()
        self._show(click_through)

    def _layout(self) -> None:
        """Redraw the bubble for the current content and place it above the mascot."""
        canvas = self._canvas
        canvas.delete("all")
        inner_left = BUBBLE_PAD
        inner_width = BUBBLE_WIDTH - 2 * BUBBLE_PAD
        y = BUBBLE_PAD
        canvas.create_oval(inner_left, y + 5, inner_left + 10, y + 15,
                           fill=self._status_color(), outline="")
        title = canvas.create_text(inner_left + 18, y, text=self._title, anchor="nw",
                                   font=FONT_TITLE, fill=TEXT, width=inner_width - 18)
        y = self._bottom(title) + 6
        if self._detail:
            detail = canvas.create_text(inner_left, y, text=self._detail, anchor="nw",
                                        font=FONT_BODY, fill=TEXT_SOFT, width=inner_width)
            y = self._bottom(detail) + 8
        if self._approval:
            y = self._draw_approval(inner_left, y, inner_width)
        body_bottom = y + BUBBLE_PAD - 4

        bubble_x = self._screen_w - BUBBLE_WIDTH - EDGE_RIGHT
        tail_x = self._mascot_x + MASCOT_SIZE // 2 - bubble_x
        tail_x = max(24, min(BUBBLE_WIDTH - 24, tail_x))
        canvas.create_polygon(
            tail_x - 12, body_bottom - 2, tail_x + 12, body_bottom - 2, tail_x, body_bottom + TAIL_HEIGHT - 1,
            fill=CREAM, outline=CREAM_EDGE, width=2, tags="bg",
        )
        canvas.create_rectangle(1, 1, BUBBLE_WIDTH - 1, body_bottom, fill=CREAM,
                                outline=CREAM_EDGE, width=2, tags="bg")
        canvas.tag_lower("bg")

        total = body_bottom + TAIL_HEIGHT
        self._bubble_total = total
        canvas.configure(height=total)
        bubble_y = max(0, self._mascot_y + 4 - total)
        self._bubble.geometry(f"{BUBBLE_WIDTH}x{total}+{bubble_x}+{bubble_y}")

    def _draw_approval(self, left: int, y: float, width: int) -> float:
        canvas = self._canvas
        approval = self._approval or {}
        reason = str(approval.get("reason") or "")
        reasons = [f"• {item}" for item in approval.get("reasons") or []]
        text = "\n".join(part for part in [reason] + reasons if part)
        if text:
            item = canvas.create_text(left, y, text=text, anchor="nw", font=FONT_BODY,
                                      fill=TEXT_SOFT, width=width)
            y = self._bottom(item) + 10
        command = self._short(str(approval.get("command") or ""), 420)
        code = canvas.create_text(left + 10, y + 8, text=command, anchor="nw",
                                  font=FONT_CODE, fill=TEXT, width=width - 20)
        box_bottom = self._bottom(code) + 8
        box = self._rounded(left, y, left + width, box_bottom, 10, fill=CODE_BG, outline="")
        canvas.tag_lower(box, code)
        y = box_bottom + 12
        button_w, button_h = 96, 30
        right = left + width
        self._button(right - button_w, y, button_w, button_h, "Approva", ACCENT, "#ffffff", "approve")
        self._button(right - 2 * button_w - 8, y, button_w, button_h, "Rifiuta",
                     NEUTRAL_BUTTON, NEUTRAL_TEXT, "reject")
        return y + button_h

    def _button(self, x: float, y: float, width: int, height: int, label: str,
                fill: str, text_color: str, tag: str) -> None:
        self._rounded(x, y, x + width, y + height, height / 2, fill=fill, outline="",
                      tags=("btn", tag))
        self._canvas.create_text(x + width / 2, y + height / 2, text=label,
                                 font=FONT_BUTTON, fill=text_color, tags=("btn", tag))

    def _rounded(self, x0: float, y0: float, x1: float, y1: float, radius: float,
                 **options: Any) -> int:
        radius = min(radius, (x1 - x0) / 2, (y1 - y0) / 2)
        points = [
            x0 + radius, y0, x1 - radius, y0, x1, y0, x1, y0 + radius,
            x1, y1 - radius, x1, y1, x1 - radius, y1, x0 + radius, y1,
            x0, y1, x0, y1 - radius, x0, y0 + radius, x0, y0,
        ]
        return self._canvas.create_polygon(points, smooth=True, splinesteps=12, **options)

    def _bottom(self, item: int) -> float:
        box = self._canvas.bbox(item)
        return box[3] if box else 0

    def _status_color(self) -> str:
        if self._approval:
            return RISK_COLORS.get(str(self._approval.get("risk")), ACCENT)
        return {
            "success": SUCCESS, "error": ERROR, "thinking": ACCENT,
            "acting": ACCENT, "speaking": ACCENT,
        }.get(self._state, TEXT_SOFT)

    @staticmethod
    def _short(text: str, limit: int) -> str:
        clean = " ".join(text.split())
        return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"

    # ------------------------------------------------------------- mascot

    def _paint_mascot(self) -> None:
        if not self._visible or self._capturing or self._layer is None:
            return
        bob = 0 if self._state == "error" else round(1.5 * math.sin(self._phase))
        frame = self._compose_frame()
        self._layer.push(self._hwnd(self._mascot), self._mascot_x, self._mascot_y + bob, frame)

    def _compose_frame(self) -> bytes:
        size = MASCOT_SIZE
        buffer = bytearray(self._base)
        gaze_x, gaze_y = self._gaze()
        for eye_x, eye_y in (EYE_LEFT, EYE_RIGHT):
            if self._blink:
                _stroke(buffer, size, [(eye_x - 3, eye_y), (eye_x + 3, eye_y)], 2.0, INK)
            else:
                _ellipse(buffer, size, eye_x + gaze_x, eye_y + gaze_y, 2.4, 3.4, INK)
                _disc(buffer, size, eye_x + gaze_x + 0.9, eye_y + gaze_y - 1.3, 0.9, WHITE, 0.9)
        mouth_x, mouth_y = MOUTH_CENTER
        if self._state == "error":
            _stroke(buffer, size, [(24, 22), (30, 24)], 2.0, BROWN)
            _stroke(buffer, size, [(37, 24), (43, 22)], 2.0, BROWN)
            _stroke(buffer, size, _arc(mouth_x, mouth_y + 5, 6, 4, 200, 340), 1.8, INK)
        elif self._state in {"thinking", "approval"}:
            _stroke(buffer, size, [(24, 22), (30, 21)], 2.0, BROWN)
            _stroke(buffer, size, [(37, 21), (43, 22)], 2.0, BROWN)
            _ellipse(buffer, size, mouth_x, mouth_y, 1.8, 2.2, INK)
        elif self._state == "speaking":
            opening = 1.2 + abs(math.sin(self._phase * 3)) * 1.6
            _ellipse(buffer, size, mouth_x, mouth_y, 2.4, opening, INK)
        else:
            _stroke(buffer, size, _arc(mouth_x, mouth_y - 2, 6, 3.5, 20, 160), 1.8, INK)
        if self._state in {"thinking", "approval"}:
            for index, (dot_x, dot_y) in enumerate(DOTS):
                radius = 2.0 if (int(self._phase) + index) % 3 == 0 else 1.4
                _disc(buffer, size, dot_x, dot_y, radius, DOT)
        if self._state == "success":
            _disc(buffer, size, *BADGE_CENTER, 8, SUCCESS_RGB)
            _stroke(buffer, size, [(99, 16), (102, 19), (109, 12)], 2.0, WHITE)
        elif self._state == "error":
            _disc(buffer, size, *BADGE_CENTER, 8, ERROR_RGB)
            _stroke(buffer, size, [(104, 11), (104, 17)], 2.0, WHITE)
            _disc(buffer, size, 104, 21, 1.1, WHITE)
        return bytes(buffer)

    def _gaze(self) -> tuple[float, float]:
        try:
            pointer_x = self._root.winfo_pointerx()
            pointer_y = self._root.winfo_pointery()
        except Exception:
            return 0.0, 0.0
        dx = pointer_x - (self._mascot_x + MASCOT_SIZE / 2)
        dy = pointer_y - (self._mascot_y + 40)
        return max(-1.6, min(1.6, dx / 120)), max(-1.0, min(1.0, dy / 160))

    def _frame(self) -> None:
        if self._closing:
            return
        self._phase += 0.35 + (0.2 if self._state == "thinking" else 0.0)
        self._paint_mascot()
        self._root.after(FRAME_MS, self._frame)

    def _schedule_blink(self) -> None:
        if self._closing:
            return
        self._blink = True
        self._root.after(140, self._end_blink)

    def _end_blink(self) -> None:
        if self._closing:
            return
        self._blink = False
        self._root.after(2400 + int(2400 * random.random()), self._schedule_blink)

    def _on_press(self, event: Any) -> None:
        self._drag = (event.x_root - self._mascot_x, event.y_root - self._mascot_y)

    def _on_drag(self, event: Any) -> None:
        if self._drag is None:
            return
        self._mascot_x = event.x_root - self._drag[0]
        self._mascot_y = event.y_root - self._drag[1]
        self._layout()
        self._paint_mascot()

    def _on_release(self, _event: Any) -> None:
        self._drag = None

    # ----------------------------------------------------------- captures

    def _begin_capture(self) -> None:
        self._capturing = True
        self._cancel_hide()
        self._mascot.withdraw()
        self._bubble.withdraw()
        self._root.update()
        try:
            _request_json("/api/overlay-ack", {})
        except (OSError, ValueError, urllib.error.URLError):
            pass

    def _end_capture(self) -> None:
        self._capturing = False
        if self._visible:
            self._show(click_through=self._approval is None)

    # ------------------------------------------------------------- events

    def _poll(self) -> None:
        if self._closing:
            return
        try:
            events = _request_json("/api/overlay-events")
        except (OSError, ValueError, urllib.error.URLError):
            events = None
        if events is None:
            if self._server_seen:
                self._closing = True
                self._root.destroy()
                return
        else:
            self._server_seen = True
            if isinstance(events, list):
                for event in events:
                    if isinstance(event, dict):
                        self._handle_event(event)
        self._root.after(POLL_MS, self._poll)

    def _handle_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "capture_starting":
            self._begin_capture()
        elif kind == "capture_finished":
            self._end_capture()
        elif kind == "status":
            self._handle_status(event)
        elif kind == "message":
            self._state = "speaking"
            self._title = "Ti spiego"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
        elif kind == "approval":
            self._state = "approval"
            self._approval = event
            risk = str(event.get("risk") or "CAUTION")
            self._title = "Serve la tua conferma"
            self._detail = f"Rischio {risk}: decidi tu prima che proceda."
            self._refresh(click_through=False)
        elif kind == "approval_decided":
            if self._approval and self._approval.get("id") == event.get("id"):
                approved = bool(event.get("approved"))
                self._approval = None
                self._state = "acting" if approved else "error"
                self._title = "Conferma registrata" if approved else "Azione rifiutata"
                self._detail = ""
                self._refresh()
        elif kind == "command_result":
            code = event.get("code", 1)
            self._state = "success" if code == 0 else "error"
            self._title = ("Azione completata" if code == 0
                           else "Comando rifiutato" if code == 125 else "Azione non riuscita")
            self._detail = self._short(str(event.get("command") or ""), 200)
            self._refresh()
        elif kind == "notice":
            self._state = "speaking"
            self._title = "Nota"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
        elif kind == "error":
            self._state = "error"
            self._title = "Si è verificato un problema"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
        elif kind == "task_finished":
            self._approval = None
            if self._state not in {"success", "error"}:
                self._state = "success"
                self._title = "Attività terminata"
            self._refresh()
            self._hide_later()

    def _handle_status(self, event: dict[str, Any]) -> None:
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
        if status not in labels:
            return
        self._state = str(status)
        self._title = labels[str(status)]
        if status == "thinking":
            self._detail = ""
        self._refresh()
        if status in {"success", "idle"}:
            self._hide_later()

    def _decide(self, approved: bool) -> None:
        approval = self._approval
        if approval is None:
            return
        try:
            result = _request_json(
                "/api/approval",
                {"approvalId": str(approval.get("id") or ""), "approved": approved},
            )
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not result.get("ok"):
            self._detail = str(result.get("error") or "Impossibile inviare la decisione.")
            self._refresh(click_through=False)


def _set_dpi_awareness() -> None:
    """Render at physical pixels so the overlay is not bitmap-stretched."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> int:
    if sys.platform != "win32":
        return 0
    deadline = time.monotonic() + SERVER_WAIT_SECONDS
    while not _server_ready():
        if time.monotonic() > deadline:
            return 0
        time.sleep(0.25)
    _set_dpi_awareness()
    WinziOverlay().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

