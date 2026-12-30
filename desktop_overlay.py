"""Winzi desktop overlay for Windows: an antialiased mascot and a speech bubble.

The mascot is a per-pixel alpha layered window: it is rendered in software with
smooth edges and a soft halo at the physical DPI resolution, then pushed with
UpdateLayeredWindow, so there is no colour-key fringe. The speech bubble is a
Tk window that is click-through while Winzi only reports progress and accepts
clicks only while an approval is pending. The bubble follows the mascot,
flips above or below it when near a screen edge and stays inside the monitor's
work area. Neither window activates itself, so focus stays on the window being
automated. The whole overlay is shown only while the Winzi main window is
minimized, so the desktop mascot never duplicates the one inside the app.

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
from typing import Any, NamedTuple, Optional

from computer_control import BITMAPINFO, _user32

HOST = "127.0.0.1"
PORT = 43127
BASE_URL = f"http://{HOST}:{PORT}"
POLL_MS = 150
FRAME_MS = 33  # ~30 fps: smooth motion without wasting CPU on a tiny overlay
SERVER_WAIT_SECONDS = 30
EDGE_RIGHT = 14
EDGE_BOTTOM = 12  # gap from the monitor work area, not the raw screen edge
MAIN_WINDOW_TITLE = "Winzi"

MASCOT_SIZE = 120
# Visual body bounds inside the 120 px canvas, used to point the bubble tail
# at the actual mascot rather than at transparent sprite padding.
MASCOT_CENTER_X = 47.0
MASCOT_TOP = 4.0
MASCOT_BOTTOM = 91.0
BUBBLE_WIDTH = 300
BUBBLE_PAD = 14
BUBBLE_RADIUS = 10
BUBBLE_MARGIN = 6
BUBBLE_TAIL_GAP = 2
TAIL_HEIGHT = 12
TAIL_HALF_WIDTH = 12
TAIL_INSET = 24
HIDE_DELAY_MS = 6000
TRANSITION_SECONDS = 0.18
BLINK_CLOSE_SECONDS = 0.07
BLINK_OPEN_SECONDS = 0.09
CLICK_MOVE_THRESHOLD = 4.0
DOUBLE_CLICK_MS = 450
DOUBLE_CLICK_DISTANCE = 6.0
CHAT_WIDTH = 380
CHAT_HEIGHT = 500
CHAT_MARGIN = 8
CHAT_HISTORY_LIMIT = 80
DEFAULT_MASCOT_SETTINGS = {
    "interactive": True,
    "autonomous": False,
    "show_chat": True,
    "always_on_top": True,
}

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
TRANSPARENT_KEY = "#010203"
# Pixel font sizes at 96 DPI (11 pt title and 9 pt body/code/button).
FONT_PIXELS = {
    "title": ("Segoe UI Semibold", 15),
    "body": ("Segoe UI", 12),
    "code": ("Consolas", 12),
    "button": ("Segoe UI Semibold", 12),
}

# Mascot palette (RGB) and geometry on a 120 px canvas, traced from
# ui/public/winzi.svg (the same amber blob as the React mascot).
AMBER_TOP = (244, 203, 112)
AMBER_BOTTOM = (185, 112, 47)
AMBER_EDGE = (156, 94, 40)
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
# Face geometry in 120 px design coordinates. Eyes and brows are mirrored
# around the same vertical axis, FACE_CENTER_X = 44.5.
FACE_CENTER_X = 44.5
EYE_LEFT = (38.0, 30.0)
EYE_RIGHT = (51.0, 30.0)
MOUTH_CENTER = (44.5, 40.0)
BADGE_CENTER = (104.0, 16.0)
DOTS = [(106.0, 34.0), (111.0, 28.0), (116.0, 34.0)]
BROW_PATHS = {
    "error": [
        [(33.8, 23.6), (42.0, 25.2)],
        [(47.0, 25.2), (55.2, 23.6)],
    ],
    "raised": [
        [(33.8, 24.4), (42.0, 22.8)],
        [(47.0, 22.8), (55.2, 24.4)],
    ],
}
BROWS_BY_STATE = {
    "error": BROW_PATHS["error"],
    "thinking": BROW_PATHS["raised"],
    "approval": BROW_PATHS["raised"],
}

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_FLAGS = (
    0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
)  # NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED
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
    if alpha <= 0.0:
        return
    alpha = min(1.0, alpha)
    inv = 1.0 - alpha
    r, g, b = rgb
    buf[offset] = min(255, int(round(b * alpha + buf[offset] * inv)))
    buf[offset + 1] = min(255, int(round(g * alpha + buf[offset + 1] * inv)))
    buf[offset + 2] = min(255, int(round(r * alpha + buf[offset + 2] * inv)))
    buf[offset + 3] = min(255, int(round(255 * alpha + buf[offset + 3] * inv)))


def _ellipse(buf: bytearray, size: int, cx: float, cy: float, rx: float, ry: float,
             rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    """Analytically antialiased filled ellipse at physical pixel coordinates."""
    if rx <= 0 or ry <= 0 or alpha <= 0:
        return
    x0 = max(0, int(math.floor(cx - rx - 1)))
    x1 = min(size - 1, int(math.ceil(cx + rx + 1)))
    y0 = max(0, int(math.floor(cy - ry - 1)))
    y1 = min(size - 1, int(math.ceil(cy + ry + 1)))
    edge = min(rx, ry)
    for y in range(y0, y1 + 1):
        py = y + 0.5 - cy
        for x in range(x0, x1 + 1):
            px = x + 0.5 - cx
            norm = math.hypot(px / rx, py / ry)
            # Approximate pixel distance to the ellipse boundary.
            distance = (norm - 1.0) * edge
            coverage = max(0.0, min(1.0, 0.5 - distance))
            if coverage > 0:
                _blend(buf, (y * size + x) * 4, rgb, coverage * alpha)


def _disc(buf: bytearray, size: int, cx: float, cy: float, radius: float,
          rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    _ellipse(buf, size, cx, cy, radius, radius, rgb, alpha)


def _stroke(buf: bytearray, size: int, points: list[tuple[float, float]], width: float,
            rgb: tuple[int, ...], alpha: float = 1.0) -> None:
    """Draw a round-capped polyline with one coverage pass (no overdraw buildup)."""
    if alpha <= 0 or width <= 0 or not points:
        return
    half = width / 2.0
    coverage: dict[int, float] = {}
    if len(points) == 1:
        cx, cy = points[0]
        _disc(buf, size, cx, cy, half, rgb, alpha)
        return
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        length_sq = dx * dx + dy * dy
        xmin = max(0, int(math.floor(min(x0, x1) - half - 1)))
        xmax = min(size - 1, int(math.ceil(max(x0, x1) + half + 1)))
        ymin = max(0, int(math.floor(min(y0, y1) - half - 1)))
        ymax = min(size - 1, int(math.ceil(max(y0, y1) + half + 1)))
        for y in range(ymin, ymax + 1):
            py = y + 0.5
            for x in range(xmin, xmax + 1):
                px = x + 0.5
                if length_sq == 0:
                    t = 0.0
                else:
                    t = ((px - x0) * dx + (py - y0) * dy) / length_sq
                    t = max(0.0, min(1.0, t))
                ex = px - (x0 + t * dx)
                ey = py - (y0 + t * dy)
                cov = max(0.0, min(1.0, half - math.hypot(ex, ey) + 0.5))
                if cov > 0:
                    index = y * size + x
                    if cov > coverage.get(index, 0.0):
                        coverage[index] = cov
    for index, cov in coverage.items():
        _blend(buf, index * 4, rgb, cov * alpha)


def _arc(cx: float, cy: float, rx: float, ry: float, start: float, end: float,
         steps: int = 20) -> list[tuple[float, float]]:
    points = []
    for index in range(steps + 1):
        angle = math.radians(start + (end - start) * index / steps)
        points.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
    return points


def _lerp(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, ...]:
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _smooth_closed_path(
    points: list[tuple[float, float]], subdivisions: int = 3,
) -> list[tuple[float, float]]:
    """Catmull-Rom interpolation keeps the traced silhouette organic at high DPI."""
    count = len(points)
    if count < 4 or subdivisions < 1:
        return list(points)
    smoothed: list[tuple[float, float]] = []
    for index in range(count):
        p0 = points[(index - 1) % count]
        p1 = points[index]
        p2 = points[(index + 1) % count]
        p3 = points[(index + 2) % count]
        for step in range(subdivisions):
            t = step / subdivisions
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                2 * p1[0]
                + (-p0[0] + p2[0]) * t
                + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                2 * p1[1]
                + (-p0[1] + p2[1]) * t
                + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
            )
            smoothed.append((x, y))
    return smoothed


BODY_PATH = _smooth_closed_path(BODY_POINTS)


def _polygon_coverage(
    points: list[tuple[float, float]], size: int, samples: int = 8,
) -> list[float]:
    """Exact-area coverage per pixel using horizontal sub-scanlines."""
    coverage = [0.0] * (size * size)
    count = len(points)
    edges: list[tuple[float, float, float, float]] = []
    for index in range(count):
        x1, y1 = points[index]
        x2, y2 = points[(index + 1) % count]
        if y1 == y2:
            continue
        if y1 < y2:
            edges.append((y1, y2, x1, (x2 - x1) / (y2 - y1)))
        else:
            edges.append((y2, y1, x2, (x1 - x2) / (y1 - y2)))
    step = 1.0 / samples
    for row in range(size):
        row_base = row * size
        for sample in range(samples):
            y = row + (sample + 0.5) * step
            crossings = [
                x_at_ymin + (y - ymin) * slope
                for ymin, ymax, x_at_ymin, slope in edges
                if ymin <= y < ymax
            ]
            crossings.sort()
            for left, right in zip(crossings[0::2], crossings[1::2]):
                left = max(0.0, left)
                right = min(float(size), right)
                if right <= left:
                    continue
                pixel = int(left)
                while pixel < right and pixel < size:
                    overlap = min(right, pixel + 1) - max(left, pixel)
                    if overlap > 0:
                        coverage[row_base + pixel] += overlap * step
                    pixel += 1
    return coverage


def _render_base(scale: float = 1.0, size: int | None = None) -> bytearray:
    """Static mascot at physical resolution: soft halo, amber body and rim."""
    if size is None:
        size = max(1, int(round(MASCOT_SIZE * scale)))
    unit = size / MASCOT_SIZE
    buf = bytearray(size * size * 4)

    # Halo: one smooth radial glow behind the curl (alpha-premultiplied).
    center_x, center_y = 47.0 * unit, 48.0 * unit
    radius = 58.0 * unit
    inner_r, inner_g, inner_b = HALO_INNER
    outer_r, outer_g, outer_b = HALO_OUTER
    radius_sq = radius * radius
    for y in range(size):
        py = y + 0.5 - center_y
        if abs(py) >= radius:
            continue
        half_span = math.sqrt(radius_sq - py * py)
        x0 = max(0, int(math.ceil(center_x - half_span - 0.5)))
        x1 = min(size - 1, int(math.floor(center_x + half_span - 0.5)))
        row_base = y * size * 4
        for x in range(x0, x1 + 1):
            px = x + 0.5 - center_x
            distance = math.hypot(px, py) / radius
            if distance >= 1.0:
                continue
            alpha = (1.0 - distance) ** 1.8 * 0.9
            if alpha <= 0.002:
                continue
            offset = row_base + x * 4
            buf[offset] = int(round((outer_b + (inner_b - outer_b) * (1.0 - distance)) * alpha))
            buf[offset + 1] = int(round((outer_g + (inner_g - outer_g) * (1.0 - distance)) * alpha))
            buf[offset + 2] = int(round((outer_r + (inner_r - outer_r) * (1.0 - distance)) * alpha))
            buf[offset + 3] = int(round(255 * alpha))

    # Body: vertical amber gradient, warm highlight and crisp AA silhouette.
    scaled_points = [(x * unit, y * unit) for x, y in BODY_PATH]
    top_r, top_g, top_b = AMBER_TOP
    bottom_r, bottom_g, bottom_b = AMBER_BOTTOM
    high_r, high_g, high_b = HIGHLIGHT
    highlight_x, highlight_y = 34.0 * unit, 30.0 * unit
    sigma_sq = 2.0 * (9.0 * unit) ** 2
    samples = 8 if size <= 200 else 4
    for index, cov in enumerate(_polygon_coverage(scaled_points, size, samples)):
        if cov <= 0.0:
            continue
        x, y = index % size, index // size
        height_t = _clamp(((y + 0.5) / unit - 4.0) / 88.0, 0.0, 1.0)
        base_r = top_r + (bottom_r - top_r) * height_t
        base_g = top_g + (bottom_g - top_g) * height_t
        base_b = top_b + (bottom_b - top_b) * height_t
        glow = math.exp(
            -(((x + 0.5) - highlight_x) ** 2 + ((y + 0.5) - highlight_y) ** 2) / sigma_sq
        ) * 0.6
        color_r = base_r + (high_r - base_r) * glow
        color_g = base_g + (high_g - base_g) * glow
        color_b = base_b + (high_b - base_b) * glow
        if cov < 1.0:
            inv = 1.0 - cov
            offset = index * 4
            color_b = color_b * cov + buf[offset] * inv
            color_g = color_g * cov + buf[offset + 1] * inv
            color_r = color_r * cov + buf[offset + 2] * inv
            buf[offset + 3] = int(round(255 * cov + buf[offset + 3] * inv))
        else:
            offset = index * 4
            buf[offset + 3] = 255
        buf[offset] = min(255, int(round(color_b)))
        buf[offset + 1] = min(255, int(round(color_g)))
        buf[offset + 2] = min(255, int(round(color_r)))

    # Subtle warm rim keeps the silhouette crisp against the halo.
    _stroke(
        buf,
        size,
        scaled_points + [scaled_points[0]],
        max(1.0, 1.4 * unit),
        AMBER_EDGE,
        0.22,
    )
    return buf


class MascotRenderer:
    """Renders the Topmost mascot at the current DPI scale and animation state."""

    def __init__(self, scale: float = 1.0) -> None:
        self.scale = _clamp(float(scale), 0.5, 4.0)
        self.size = max(24, int(round(MASCOT_SIZE * self.scale)))
        self.unit = self.size / MASCOT_SIZE
        self._base = bytes(_render_base(self.scale, self.size))

    def render(
        self,
        state: str,
        gaze: tuple[float, float] = (0.0, 0.0),
        blink: float = 0.0,
        phase: float = 0.0,
        previous_state: Optional[str] = None,
        transition: float = 1.0,
    ) -> bytes:
        size = self.size
        u = self.unit
        buf = bytearray(self._base)
        blink = _clamp(float(blink), 0.0, 1.0)
        gaze_x, gaze_y = gaze
        open_alpha = 1.0 - blink
        for eye_x, eye_y in (EYE_LEFT, EYE_RIGHT):
            ex = (eye_x + gaze_x) * u
            ey = (eye_y + gaze_y) * u
            if open_alpha > 0.001:
                _ellipse(buf, size, ex, ey, 2.4 * u, 3.4 * u, INK, open_alpha)
                _disc(
                    buf, size,
                    ex + 0.9 * u, ey - 1.3 * u, max(0.6, 0.9 * u),
                    WHITE, 0.9 * open_alpha,
                )
            if blink > 0.001:
                _stroke(
                    buf, size,
                    [(ex - 3.2 * u, ey), (ex + 3.2 * u, ey)],
                    max(1.0, 2.0 * u), INK, blink,
                )
        transition = _clamp(float(transition), 0.0, 1.0)
        if previous_state is not None and transition < 1.0:
            eased = 1.0 - transition
            self._draw_features(buf, previous_state, eased, phase)
        if transition > 0.0:
            self._draw_features(buf, state, transition, phase)
        return bytes(buf)

    def _draw_features(self, buf: bytearray, state: str, alpha: float, phase: float) -> None:
        if alpha <= 0.001:
            return
        size = self.size
        u = self.unit
        canvas = bytearray(buf)

        def blend_stroke(points: list[tuple[float, float]], width: float,
                         rgb: tuple[int, ...], factor: float = 1.0) -> None:
            _stroke(canvas, size, points, max(1.0, width * u), rgb, alpha * factor)

        def blend_disc(cx: float, cy: float, radius: float, rgb: tuple[int, ...],
                       factor: float = 1.0) -> None:
            _disc(canvas, size, cx * u, cy * u, radius * u, rgb, alpha * factor)

        def blend_ellipse(cx: float, cy: float, rx: float, ry: float, rgb: tuple[int, ...],
                          factor: float = 1.0) -> None:
            _ellipse(canvas, size, cx * u, cy * u, rx * u, ry * u, rgb, alpha * factor)

        # Eyebrows are mirrored around the face axis and sit above each eye.
        for brow in BROWS_BY_STATE.get(state, ()):
            blend_stroke([(x * u, y * u) for x, y in brow], 2.0, BROWN)

        mouth_x, mouth_y = MOUTH_CENTER
        if state == "error":
            points = _arc(mouth_x * u, (mouth_y + 5.0) * u, 6.0 * u, 4.0 * u, 200, 340)
            blend_stroke(points, 1.8, INK)
        elif state in {"thinking", "approval"}:
            blend_ellipse(mouth_x, mouth_y, 1.8, 2.2, INK)
        elif state == "speaking":
            opening = 1.2 + abs(math.sin(phase * 3.0)) * 1.6
            blend_ellipse(mouth_x, mouth_y, 2.4, opening, INK)
        else:
            points = _arc(mouth_x * u, (mouth_y - 2.0) * u, 6.0 * u, 3.5 * u, 20, 160)
            blend_stroke(points, 1.8, INK)

        if state in {"thinking", "approval"}:
            for index, (dot_x, dot_y) in enumerate(DOTS):
                radius = 2.0 if (int(phase) + index) % 3 == 0 else 1.4
                blend_disc(dot_x, dot_y, radius, DOT)
        if state == "success":
            blend_disc(*BADGE_CENTER, 8.0, SUCCESS_RGB)
            blend_stroke(
                [(99.0 * u, 16.0 * u), (102.0 * u, 19.0 * u), (109.0 * u, 12.0 * u)],
                2.0, WHITE,
            )
        elif state == "error":
            blend_disc(*BADGE_CENTER, 8.0, ERROR_RGB)
            blend_stroke([(104.0 * u, 11.0 * u), (104.0 * u, 17.0 * u)], 2.0, WHITE)
            blend_disc(104.0, 21.0, 1.1, WHITE)
        buf[:] = canvas


# ------------------------------------------------------------------ win32

class _LayeredWindow:
    """Pushes premultiplied BGRA frames to a per-pixel alpha window via GDI."""

    def __init__(self, size: int = MASCOT_SIZE) -> None:
        self._size = max(1, int(size))
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._user32.GetDC.restype = ctypes.c_void_p
        self._user32.GetDC.argtypes = [ctypes.c_void_p]
        self._user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._user32.UpdateLayeredWindow.restype = wintypes.BOOL
        self._user32.UpdateLayeredWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
            ctypes.c_void_p, ctypes.POINTER(_POINT), wintypes.DWORD,
            ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
        ]
        self._gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        self._gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        self._gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        self._gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        self._gdi32.CreateDIBSection.restype = ctypes.c_void_p
        self._gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.DWORD,
        ]
        self._gdi32.SelectObject.restype = ctypes.c_void_p
        self._gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        self._screen_dc = self._user32.GetDC(None)
        self._memory_dc = self._gdi32.CreateCompatibleDC(self._screen_dc)
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(info.bmiHeader)
        info.bmiHeader.biWidth = self._size
        info.bmiHeader.biHeight = -self._size  # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        self._bitmap = self._gdi32.CreateDIBSection(
            self._memory_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0,
        )
        if not self._bitmap or not bits.value:
            raise OSError("Impossibile creare il buffer del pannello Winzi.")
        self._bits = bits.value
        self._gdi32.SelectObject(self._memory_dc, self._bitmap)

    @property
    def size(self) -> int:
        return self._size

    def push(self, hwnd: int, x: int, y: int, pixels: bytes) -> bool:
        expected = self._size * self._size * 4
        if len(pixels) != expected:
            raise ValueError(f"Frame mascotte non valido: {len(pixels)} byte invece di {expected}.")
        ctypes.memmove(self._bits, pixels, expected)
        destination = _POINT(int(x), int(y))
        size = _SIZE(self._size, self._size)
        source = _POINT(0, 0)
        blend = _BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        return bool(self._user32.UpdateLayeredWindow(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(self._screen_dc),
            ctypes.byref(destination), ctypes.byref(size),
            ctypes.c_void_p(self._memory_dc), ctypes.byref(source),
            0, ctypes.byref(blend), ULW_ALPHA,
        ))

    def close(self) -> None:
        try:
            if getattr(self, "_memory_dc", None):
                self._gdi32.DeleteDC(ctypes.c_void_p(self._memory_dc))
                self._memory_dc = None
            if getattr(self, "_bitmap", None):
                self._gdi32.DeleteObject(ctypes.c_void_p(self._bitmap))
                self._bitmap = None
            if getattr(self, "_screen_dc", None):
                self._user32.ReleaseDC(None, ctypes.c_void_p(self._screen_dc))
                self._screen_dc = None
        except Exception:
            pass


def _style_window(
    hwnd: int, layered: bool, click_through: bool, no_activate: bool = True,
) -> None:
    """Make a Tk toplevel optionally non-activating and click-through."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    extended = get_long(hwnd, GWL_EXSTYLE) | WS_EX_TOOLWINDOW
    if no_activate:
        extended |= WS_EX_NOACTIVATE
    else:
        extended &= ~WS_EX_NOACTIVATE
    if layered:
        extended |= WS_EX_LAYERED
    if click_through:
        extended |= WS_EX_TRANSPARENT
    else:
        extended &= ~WS_EX_TRANSPARENT
    set_long(hwnd, GWL_EXSTYLE, extended)
    user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, SWP_FLAGS)


def _win32_place_window(
    hwnd: int, x: int, y: int, width: int, height: int, topmost: bool = True,
) -> bool:
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        # HWND_TOPMOST (-1) or HWND_NOTOPMOST (-2), SWP_NOACTIVATE (0x10)
        insert_after = -1 if topmost else -2
        return bool(user32.SetWindowPos(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(insert_after),
            int(x), int(y), int(width), int(height), 0x0010,
        ))
    except Exception:
        return False


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _monitor_work_area(
    x: int, y: int, fallback_width: int = 1920, fallback_height: int = 1080,
) -> tuple[int, int, int, int]:
    """Return the work area (taskbar excluded) of the monitor containing a point."""
    fallback = (0, 0, int(fallback_width), int(fallback_height))
    if sys.platform != "win32":
        return fallback
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromPoint.argtypes = [_POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        monitor = user32.MonitorFromPoint(_POINT(int(x), int(y)), 2)  # NEAREST
        if not monitor:
            return fallback
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
            return fallback
        work = info.rcWork
        if work.right <= work.left or work.bottom <= work.top:
            return fallback
        return (int(work.left), int(work.top), int(work.right), int(work.bottom))
    except Exception:
        return fallback


def _get_dpi_for_point(x: int, y: int, hwnd: int | None = None) -> int:
    """Return the effective DPI of the monitor under a point (96 fallback)."""
    if sys.platform != "win32":
        return 96
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromPoint.argtypes = [_POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = user32.MonitorFromPoint(_POINT(int(x), int(y)), 2)
        if monitor:
            try:
                shcore = ctypes.WinDLL("shcore", use_last_error=True)
                shcore.GetDpiForMonitor.argtypes = [
                    ctypes.c_void_p, ctypes.c_int,
                    ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
                ]
                shcore.GetDpiForMonitor.restype = ctypes.c_long
                dpi_x = wintypes.UINT()
                dpi_y = wintypes.UINT()
                if shcore.GetDpiForMonitor(
                    ctypes.c_void_p(monitor), 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y),
                ) == 0 and dpi_x.value > 0:
                    return int(dpi_x.value)
            except Exception:
                pass
        if hwnd and hasattr(user32, "GetDpiForWindow"):
            user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
            user32.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
            if dpi > 0:
                return dpi
        if hasattr(user32, "GetDpiForSystem"):
            user32.GetDpiForSystem.restype = wintypes.UINT
            dpi = int(user32.GetDpiForSystem())
            if dpi > 0:
                return dpi
    except Exception:
        pass
    return 96


def _dpi_to_scale(dpi: int) -> float:
    return _clamp(float(dpi) / 96.0, 0.5, 4.0)


def _place_window(
    window: Any, x: int, y: int, width: int, height: int, topmost: bool = True,
) -> None:
    """Place a Tk toplevel in physical pixels, supporting negative monitor coords."""
    if hasattr(window, "wm_frame"):
        try:
            hwnd = int(window.wm_frame(), 16)
            if _win32_place_window(hwnd, x, y, width, height, topmost=topmost):
                return
        except Exception:
            pass
    try:
        window.geometry(f"{int(width)}x{int(height)}+{int(x)}+{int(y)}")
    except Exception:
        pass


# ---------------------------------------------------------------- placement

class BubblePlacement(NamedTuple):
    x: int
    y: int
    tail_x: int
    tail_side: str  # "above": bubble above mascot, tail on the bottom


def compute_bubble_placement(
    *,
    mascot_center_x: float,
    mascot_top: float,
    mascot_bottom: float,
    bubble_width: int,
    bubble_height: int,
    work_area: tuple[int, int, int, int],
    margin: int,
    tail_inset: int,
    overlap: int,
) -> BubblePlacement:
    """Choose a bubble position fully inside the work area, near the mascot."""
    left, top, right, bottom = work_area
    min_x = left + margin
    max_x = max(min_x, right - margin - bubble_width)
    desired_x = round(mascot_center_x - bubble_width / 2)
    bubble_x = int(_clamp(desired_x, min_x, max_x))
    max_tail_x = max(tail_inset, bubble_width - tail_inset)
    tail_x = int(_clamp(round(mascot_center_x - bubble_x), tail_inset, max_tail_x))

    top_limit = top + margin
    bottom_limit = bottom - margin
    above_bottom = mascot_top + overlap
    below_top = mascot_bottom - overlap
    above_room = above_bottom - top_limit
    below_room = bottom_limit - below_top

    if bubble_height <= above_room:
        side, y = "above", above_bottom - bubble_height
    elif bubble_height <= below_room:
        side, y = "below", below_top
    elif above_room >= below_room:
        side, y = "above", above_bottom - bubble_height
    else:
        side, y = "below", below_top
    max_y = max(top_limit, bottom_limit - bubble_height)
    bubble_y = int(_clamp(y, top_limit, max_y))
    return BubblePlacement(bubble_x, bubble_y, tail_x, side)


def clamp_mascot_position(
    x: int, y: int, size: int, work_area: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Keep the mascot fully reachable inside the monitor work area."""
    left, top, right, bottom = work_area
    max_x = max(left, right - size)
    max_y = max(top, bottom - size)
    return (int(_clamp(x, left, max_x)), int(_clamp(y, top, max_y)))


def _arc_points(cx: float, cy: float, radius: float, start: float, end: float,
                steps: int = 6) -> list[tuple[float, float]]:
    return [
        (cx + radius * math.cos(math.radians(start + (end - start) * i / steps)),
         cy + radius * math.sin(math.radians(start + (end - start) * i / steps)))
        for i in range(steps + 1)
    ]


def bubble_outline_points(
    width: float,
    height: float,
    inset: float,
    body_top: float,
    body_bottom: float,
    radius: float,
    tail_side: str,
    tail_x: float,
    tail_half: float,
    tail_height: float,
) -> list[tuple[float, float]]:
    """Closed outline of a rounded bubble with a real tail on top or bottom."""
    x0 = inset
    x1 = width - inset
    y0 = body_top
    y1 = body_bottom
    r = max(1.0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    points: list[tuple[float, float]] = []
    # Top-left corner, clockwise from the left edge.
    points.extend(_arc_points(x0 + r, y0 + r, r, 180, 270))
    if tail_side == "below":
        points.append((tail_x - tail_half, y0))
        points.append((tail_x, y0 - tail_height))
        points.append((tail_x + tail_half, y0))
    points.append((x1 - r, y0))
    points.extend(_arc_points(x1 - r, y0 + r, r, 270, 360))
    points.append((x1, y1 - r))
    points.extend(_arc_points(x1 - r, y1 - r, r, 0, 90))
    if tail_side == "above":
        points.append((tail_x + tail_half, y1))
        points.append((tail_x, y1 + tail_height))
        points.append((tail_x - tail_half, y1))
    points.append((x0 + r, y1))
    points.extend(_arc_points(x0 + r, y1 - r, r, 90, 180))
    points.append((x0, y0 + r))
    return points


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


# ----------------------------------------------------------- main window state

def _is_winzi_main_window_title(title: str) -> bool:
    """Match the Edge app title (``Winzi``) and browser-tab title fallbacks."""
    text = title.strip()
    if text == MAIN_WINDOW_TITLE:
        return True
    return (
        text.startswith(f"{MAIN_WINDOW_TITLE} - ")
        or text.startswith(f"{MAIN_WINDOW_TITLE} (")
    )


def _main_window_minimized(windows: list[tuple[str, bool]]) -> bool:
    """Return True only when at least one Winzi main window exists and all are iconic.

    ``windows`` contains ``(title, iconic)`` for every visible Winzi top-level
    window found on the desktop.
    """
    return bool(windows) and all(iconic for _title, iconic in windows)


def _winzi_main_window_minimized() -> bool:
    """Detect whether the Winzi main window is minimized (iconic) on Windows.

    The main window is the Microsoft Edge app window opened by ``winzi.pyw``
    (title ``Winzi``); a browser tab opened as fallback is recognized too.
    Hidden helper windows are ignored, and no matching window counts as not
    minimized so the overlay stays hidden when the main window is closed.
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = _user32()
        windows: list[tuple[str, bool]] = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM,
        )

        def callback(hwnd: Any, _data: Any) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                title = buffer.value
                if _is_winzi_main_window_title(title):
                    windows.append((title, bool(user32.IsIconic(hwnd))))
            except Exception:
                pass
            return True

        user32.EnumWindows(callback_type(callback), 0)
        return _main_window_minimized(windows)
    except Exception:
        return False


def _winzi_main_window_present() -> bool:
    """Return True when a Winzi main window exists, even if minimized."""
    try:
        import winzi_window

        return winzi_window.main_window_present()
    except Exception:
        return False


class InteractionTracker:
    """Classify presses, drags, single clicks and double clicks on the mascot."""

    def __init__(
        self,
        move_threshold: float = CLICK_MOVE_THRESHOLD,
        double_click_ms: int = DOUBLE_CLICK_MS,
        double_click_distance: float = DOUBLE_CLICK_DISTANCE,
    ) -> None:
        self.move_threshold = move_threshold
        self.double_click_ms = double_click_ms
        self.double_click_distance = double_click_distance
        self._press_pos: Optional[tuple[float, float]] = None
        self._moved = False
        self._last_click_pos: Optional[tuple[float, float]] = None
        self._last_click_time: Optional[float] = None

    @property
    def moved(self) -> bool:
        return self._moved

    def press(self, x: float, y: float, _time: float) -> None:
        self._press_pos = (float(x), float(y))
        self._moved = False

    def move(self, x: float, y: float) -> bool:
        if self._press_pos is None:
            return False
        if not self._moved:
            dx = float(x) - self._press_pos[0]
            dy = float(y) - self._press_pos[1]
            if math.hypot(dx, dy) > self.move_threshold:
                self._moved = True
        return self._moved

    def release(self, x: float, y: float, time: float) -> str:
        """Return ``drag``, ``single``, ``double`` or ``none``."""
        if self._press_pos is None:
            return "none"
        moved = self._moved
        self._press_pos = None
        self._moved = False
        if moved:
            self._last_click_pos = None
            self._last_click_time = None
            return "drag"
        pos = (float(x), float(y))
        if (
            self._last_click_pos is not None
            and self._last_click_time is not None
            and (time - self._last_click_time) * 1000.0 <= self.double_click_ms
            and math.hypot(
                pos[0] - self._last_click_pos[0],
                pos[1] - self._last_click_pos[1],
            ) <= self.double_click_distance
        ):
            self._last_click_pos = None
            self._last_click_time = None
            return "double"
        self._last_click_pos = pos
        self._last_click_time = float(time)
        return "single"


def normalize_mascot_settings(
    value: Any, base: Optional[dict[str, Any]] = None,
) -> dict[str, bool]:
    result = dict(DEFAULT_MASCOT_SETTINGS)
    if isinstance(base, dict):
        for key in DEFAULT_MASCOT_SETTINGS:
            if isinstance(base.get(key), bool):
                result[key] = bool(base[key])
    if isinstance(value, dict):
        for key in DEFAULT_MASCOT_SETTINGS:
            if isinstance(value.get(key), bool):
                result[key] = bool(value[key])
    if result["autonomous"]:
        result["interactive"] = True
    return result


def chat_window_size(
    scale: float, work_area: tuple[int, int, int, int],
) -> tuple[int, int]:
    u = _clamp(float(scale), 0.5, 4.0)
    left, top, right, bottom = work_area
    margin = max(2, int(round(CHAT_MARGIN * u)))
    available_w = max(120, right - left - 2 * margin)
    available_h = max(120, bottom - top - 2 * margin)
    width = min(max(220, int(round(CHAT_WIDTH * u))), available_w)
    height = min(max(220, int(round(CHAT_HEIGHT * u))), available_h)
    return width, height


def compute_chat_placement(
    *,
    mascot_center_x: float,
    mascot_top: float,
    mascot_bottom: float,
    chat_width: int,
    chat_height: int,
    work_area: tuple[int, int, int, int],
    margin: int,
) -> tuple[int, int]:
    placement = compute_bubble_placement(
        mascot_center_x=mascot_center_x,
        mascot_top=mascot_top,
        mascot_bottom=mascot_bottom,
        bubble_width=chat_width,
        bubble_height=chat_height,
        work_area=work_area,
        margin=margin,
        tail_inset=max(1, int(round(16))),
        overlap=8,
    )
    return placement.x, placement.y


def overlay_should_show(
    minimized: bool, present: bool, autonomous: bool,
) -> bool:
    if minimized:
        return True
    return bool(autonomous and not present)


def chat_transcript_entries(
    messages: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for message in messages[-CHAT_HISTORY_LIMIT:]:
        if not isinstance(message, dict):
            continue
        kind = str(message.get("kind") or "")
        if kind == "user":
            entries.append(("user", "Tu\n" + str(message.get("text") or "")))
        elif kind == "assistant":
            entries.append(("assistant", "Winzi\n" + str(message.get("text") or "")))
        elif kind == "notice":
            entries.append(("notice", str(message.get("text") or "")))
        elif kind == "error":
            entries.append(("error", "Errore\n" + str(message.get("text") or "")))
        elif kind == "result":
            code = message.get("code", 1)
            heading = (
                "Comando completato" if code == 0
                else "Comando rifiutato" if code == 125
                else "Comando non riuscito"
            )
            duration = float(message.get("duration") or 0.0)
            parts = [f"{heading} · codice {code} · {duration:.1f} s"]
            command = str(message.get("command") or "")
            if command:
                parts.append("$ " + command)
            stdout = str(message.get("stdout") or "").strip()
            stderr = str(message.get("stderr") or "").strip()
            if stdout:
                parts.append(stdout[:1200])
            if stderr:
                parts.append(stderr[:800])
            entries.append(("result", "\n".join(parts)))
    return entries


# ------------------------------------------------------------------ overlay

class WinziOverlay:
    """Mascot plus speech bubble, driven by server events."""

    def __init__(self) -> None:
        self._renderer: Optional[MascotRenderer] = None
        self._layer: Optional[_LayeredWindow] = None
        self._scale = 1.0
        self._size = MASCOT_SIZE
        self._state = "idle"
        self._previous_state: Optional[str] = None
        self._transition = 1.0
        self._title = "Winzi"
        self._detail = ""
        self._approval: Optional[dict[str, Any]] = None
        self._continue: Optional[dict[str, Any]] = None
        self._voice: Optional[dict[str, Any]] = None
        self._voice_skipping = False
        self._blink_target = 0.0
        self._blink_amount = 0.0
        self._phase = 0.0
        self._gaze_x = 0.0
        self._gaze_y = 0.0
        self._visible = False
        self._bubble_visible = False
        self._minimized = False
        self._capturing = False
        self._closing = False
        self._server_seen = False
        self._hide_job: Optional[str] = None
        self._frame_job: Optional[str] = None
        self._frame_last = 0.0
        self._drag: Optional[tuple[float, float]] = None
        self._mascot_x = 0
        self._mascot_y = 0
        self._screen_w = 1920
        self._screen_h = 1080
        self._work_area = (0, 0, 1920, 1080)
        self._initialized = False
        self._bubble_total = 0
        self._content_key: Any = None
        self._content_bbox: Optional[tuple[int, int, int, int]] = None
        self._content_body_h = 0
        self._content_body_top: Optional[int] = None
        self._fonts: dict[str, Any] = {}
        self._last_frame_key: Any = None
        self._last_frame_pixels: Optional[bytes] = None
        self._last_push: Optional[tuple[int, int, int]] = None
        self._mascot_settings: dict[str, bool] = dict(DEFAULT_MASCOT_SETTINGS)
        self._conversation: list[dict[str, Any]] = []
        self._busy = False
        self._deciding = False
        self._continuing = False
        self._cancelling = False
        self._chat_open = False
        self._chat_window: Any = None
        self._chat_text: Any = None
        self._chat_entry: Any = None
        self._chat_status: Any = None
        self._chat_dot: Any = None
        self._chat_approval_frame: Any = None
        self._chat_approval_label: Any = None
        self._chat_continue_frame: Any = None
        self._chat_continue_label: Any = None
        self._chat_voice_frame: Any = None
        self._chat_voice_label: Any = None
        self._chat_footer: Any = None
        self._chat_buttons: dict[str, Any] = {}
        self._chat_dirty = True
        self._chat_notice = ""
        self._interaction = InteractionTracker()
        self._pending_click_job: Optional[str] = None
        self._press_origin: Optional[tuple[float, float, int, int]] = None
        self._drag_origin: Optional[tuple[int, int, float, float]] = None
        self._menu: Any = None

    def run(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        self._root = root
        root.withdraw()
        self._screen_w = root.winfo_screenwidth()
        self._screen_h = root.winfo_screenheight()
        self._work_area = _monitor_work_area(
            max(0, self._screen_w - 1), max(0, self._screen_h - 1),
            self._screen_w, self._screen_h,
        )
        self._mascot_x = self._work_area[2] - MASCOT_SIZE - EDGE_RIGHT
        self._mascot_y = self._work_area[3] - MASCOT_SIZE - EDGE_BOTTOM

        self._mascot = tk.Toplevel(root)
        self._mascot.overrideredirect(True)
        self._mascot.attributes("-topmost", True)
        self._mascot.geometry(
            f"{MASCOT_SIZE}x{MASCOT_SIZE}+{self._mascot_x}+{self._mascot_y}"
        )
        self._mascot.bind("<ButtonPress-1>", self._on_press)
        self._mascot.bind("<B1-Motion>", self._on_drag)
        self._mascot.bind("<ButtonRelease-1>", self._on_release)
        self._mascot.bind("<Button-3>", self._on_context_menu)
        self._mascot.withdraw()

        self._bubble = tk.Toplevel(root)
        self._bubble.overrideredirect(True)
        self._bubble.attributes("-topmost", True)
        canvas_bg = CREAM
        try:
            # On Windows this makes the area around the rounded bubble and its
            # tail truly transparent, so no square container clips the shape.
            self._bubble.attributes("-transparentcolor", TRANSPARENT_KEY)
            self._bubble.configure(bg=TRANSPARENT_KEY)
            canvas_bg = TRANSPARENT_KEY
        except Exception:
            try:
                self._bubble.configure(bg=CREAM)
            except Exception:
                pass
        self._canvas = tk.Canvas(
            self._bubble, width=BUBBLE_WIDTH, height=120,
            bg=canvas_bg, highlightthickness=0, bd=0,
        )
        self._canvas.pack()
        self._canvas.tag_bind("approve", "<ButtonPress-1>", lambda _event: self._decide(True))
        self._canvas.tag_bind("reject", "<ButtonPress-1>", lambda _event: self._decide(False))
        self._canvas.tag_bind("continue", "<ButtonPress-1>", lambda _event: self._continue_next())
        self._canvas.tag_bind("voice_skip", "<ButtonPress-1>", lambda _event: self._skip_voice())
        self._bubble.withdraw()

        self._sync_environment(force=True)
        self._build_chat_window(root)
        self._load_initial_state()
        root.after(POLL_MS, self._poll)
        root.after(400, self._schedule_blink)
        root.mainloop()

    # --------------------------------------------------------- environment

    def _apply_scale(self) -> None:
        import tkinter.font as tkfont

        self._renderer = MascotRenderer(self._scale)
        self._size = self._renderer.size
        self._fonts = {
            key: tkfont.Font(
                root=self._root,
                family=family,
                size=-max(6, int(round(pixels * self._scale))),
            )
            for key, (family, pixels) in FONT_PIXELS.items()
        }
        if self._layer is not None:
            self._layer.close()
            self._layer = None
        self._last_frame_key = None
        self._last_push = None

    def _sync_environment(
        self,
        force: bool = False,
        probe_x: Optional[int] = None,
        probe_y: Optional[int] = None,
        reposition: bool = True,
    ) -> bool:
        if not hasattr(self, "_root") or self._renderer is None and not force:
            return False
        if probe_x is None:
            probe_x = int(self._mascot_x + self._size / 2)
        if probe_y is None:
            probe_y = int(self._mascot_y + self._size / 2)
        try:
            self._screen_w = self._root.winfo_screenwidth()
            self._screen_h = self._root.winfo_screenheight()
        except Exception:
            pass
        work = _monitor_work_area(
            int(probe_x), int(probe_y), self._screen_w, self._screen_h,
        )
        dpi = _get_dpi_for_point(int(probe_x), int(probe_y))
        scale = _dpi_to_scale(dpi)
        old_work = self._work_area
        old_scale = self._scale
        old_size = self._size
        changed = False
        if not self._initialized:
            self._work_area = work
            self._scale = scale
            self._apply_scale()
            self._mascot_x = work[2] - self._size - int(round(EDGE_RIGHT * scale))
            self._mascot_y = work[3] - self._size - int(round(EDGE_BOTTOM * scale))
            self._mascot_x, self._mascot_y = clamp_mascot_position(
                self._mascot_x, self._mascot_y, self._size, work,
            )
            self._initialized = True
            changed = True
        elif work != old_work or abs(scale - old_scale) > 0.001:
            if reposition:
                center_x_dip = (
                    (self._mascot_x + old_size / 2.0) - old_work[0]
                ) / old_scale
                center_y_dip = (
                    (self._mascot_y + old_size / 2.0) - old_work[1]
                ) / old_scale
                self._work_area = work
                if abs(scale - old_scale) > 0.001:
                    self._scale = scale
                    self._apply_scale()
                self._mascot_x = int(round(
                    work[0] + center_x_dip * self._scale - self._size / 2.0
                ))
                self._mascot_y = int(round(
                    work[1] + center_y_dip * self._scale - self._size / 2.0
                ))
            else:
                self._work_area = work
                if abs(scale - old_scale) > 0.001:
                    self._scale = scale
                    self._apply_scale()
            self._mascot_x, self._mascot_y = clamp_mascot_position(
                self._mascot_x, self._mascot_y, self._size, work,
            )
            changed = True
        return changed

    # ------------------------------------------------------------ windows

    def _show(self, click_through: bool = True, bubble: bool = True) -> None:
        if self._capturing or self._closing or not self._minimized:
            return
        self._cancel_hide()
        self._visible = True
        topmost = bool(self._mascot_settings.get("always_on_top", True))
        bubble = bool(bubble and not self._chat_open)
        self._bubble_visible = bubble
        if self._layer is None or self._layer.size != self._size:
            if self._layer is not None:
                self._layer.close()
            self._layer = _LayeredWindow(self._size)
        self._mascot.deiconify()
        if bubble:
            self._bubble.deiconify()
        else:
            self._bubble.withdraw()
        self._root.update_idletasks()
        self._apply_topmost()
        _style_window(
            self._hwnd(self._mascot), layered=True, click_through=False,
            no_activate=True,
        )
        if bubble:
            _style_window(
                self._hwnd(self._bubble), layered=False,
                click_through=click_through, no_activate=True,
            )
            self._layout()
        if self._chat_open:
            self._show_chat_window()
        elif self._chat_window is not None:
            try:
                self._chat_window.withdraw()
            except Exception:
                pass
        self._paint_mascot(force=True)
        self._start_animation()

    def _hide(self) -> None:
        self._hide_job = None
        if self._has_pending_attention():
            return
        if self._chat_open:
            self._bubble_visible = False
            try:
                self._bubble.withdraw()
            except Exception:
                pass
            return
        if self._minimized:
            # While Winzi is minimized the floating mascot stays on the
            # desktop; only the speech bubble disappears when idle.
            self._bubble_visible = False
            try:
                self._bubble.withdraw()
            except Exception:
                pass
            return
        self._hide_overlay()

    def _hide_overlay(self) -> None:
        self._cancel_hide()
        self._visible = False
        self._bubble_visible = False
        self._drag = None
        self._stop_animation()
        for name in ("_mascot", "_bubble", "_chat_window"):
            window = getattr(self, name, None)
            if window is None:
                continue
            try:
                window.withdraw()
            except Exception:
                pass

    def _apply_main_window_state(self, minimized: bool) -> None:
        """Show the overlay only while the Winzi main window is minimized."""
        if minimized == self._minimized:
            return
        self._minimized = minimized
        if not minimized:
            self._hide_overlay()
            return
        if self._capturing or self._closing:
            return
        if self._has_pending_attention():
            self._show(click_through=False, bubble=True)
        else:
            self._show(click_through=True, bubble=False)

    def _has_active_voice(self) -> bool:
        voice = self._voice
        if not isinstance(voice, dict):
            return False
        return bool(
            voice.get("current")
            or voice.get("queue")
            or voice.get("state") in {"queued", "speaking"}
        )

    def _has_pending_attention(self) -> bool:
        return (
            self._approval is not None
            or self._continue is not None
            or self._has_active_voice()
        )

    def _clear_continue(self) -> None:
        self._continue = None
        self._continuing = False

    def _hide_later(self) -> None:
        self._cancel_hide()
        if self._chat_open:
            return
        self._hide_job = self._root.after(HIDE_DELAY_MS, self._hide)

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            try:
                self._root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None

    def _hwnd(self, window: Any) -> int:
        return int(window.wm_frame(), 16)

    def _refresh(self, click_through: bool = True) -> None:
        self._sync_environment()
        self._last_frame_key = None
        self._show(click_through and not self._has_pending_attention())
        if self._chat_open:
            self._layout_chat()
            self._render_chat()
            self._refresh_chat_controls()

    # ------------------------------------------------------- remote state

    def _apply_topmost(self) -> None:
        enabled = bool(self._mascot_settings.get("always_on_top", True))
        for name in ("_mascot", "_bubble", "_chat_window"):
            window = getattr(self, name, None)
            if window is None:
                continue
            try:
                window.attributes("-topmost", enabled)
            except Exception:
                pass

    def _apply_mascot_settings(
        self, value: Any, refresh: bool = True,
    ) -> None:
        self._mascot_settings = normalize_mascot_settings(
            value, base=self._mascot_settings,
        )
        self._apply_topmost()
        if (
            not self._mascot_settings["interactive"]
            or not self._mascot_settings["show_chat"]
        ) and self._chat_open:
            self._close_chat()
        self._refresh_chat_controls()
        if refresh and self._visible:
            self._layout_chat()
            self._layout()
            self._paint_mascot(force=True)

    def _load_initial_state(self) -> None:
        try:
            payload = _request_json("/api/conversation")
            if isinstance(payload, dict):
                self._apply_snapshot(payload)
                return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        try:
            status = _request_json("/api/status")
            if isinstance(status, dict) and isinstance(status.get("mascot_settings"), dict):
                self._apply_mascot_settings(status["mascot_settings"], refresh=False)
        except (OSError, ValueError, urllib.error.URLError):
            pass

    def _sync_conversation_snapshot(self) -> None:
        try:
            payload = _request_json("/api/conversation")
        except (OSError, ValueError, urllib.error.URLError):
            return
        if isinstance(payload, dict):
            self._apply_snapshot(payload)

    def _apply_snapshot(self, payload: dict[str, Any]) -> None:
        if payload.get("ok") is False:
            return
        messages = payload.get("messages")
        if isinstance(messages, list):
            self._conversation = [
                dict(message) for message in messages if isinstance(message, dict)
            ]
        if "busy" in payload:
            self._busy = bool(payload.get("busy"))
        approval = payload.get("approval")
        self._approval = approval if isinstance(approval, dict) else None
        pending_continue = payload.get("continue")
        self._continue = (
            pending_continue if isinstance(pending_continue, dict) else None
        )
        self._continuing = False
        voice_payload = payload.get("voice")
        if isinstance(voice_payload, dict):
            self._voice = voice_payload
            self._voice_skipping = False
        state = payload.get("state")
        if isinstance(state, str) and state:
            self._set_state(state)
        if isinstance(payload.get("mascot_settings"), dict):
            self._apply_mascot_settings(payload["mascot_settings"], refresh=False)
        self._chat_dirty = True
        if self._chat_open:
            self._render_chat()
            self._refresh_chat_controls()
        if self._visible:
            if self._has_pending_attention():
                self._refresh(click_through=False)
            else:
                self._layout()
                self._paint_mascot(force=True)

    def _apply_conversation_message(self, message: Any) -> None:
        if not isinstance(message, dict):
            return
        message_id = str(message.get("id") or "")
        if not message_id:
            return
        replaced = False
        for index, existing in enumerate(self._conversation):
            if str(existing.get("id") or "") == message_id:
                self._conversation[index] = dict(message)
                replaced = True
                break
        if not replaced:
            self._conversation.append(dict(message))
            if len(self._conversation) > 500:
                del self._conversation[:-500]
        self._chat_dirty = True
        if self._chat_open:
            self._render_chat()

    def _apply_conversation_reset(self) -> None:
        self._conversation = []
        self._busy = False
        self._approval = None
        self._deciding = False
        self._clear_continue()
        self._cancelling = False
        self._chat_notice = ""
        self._chat_dirty = True
        if self._chat_open:
            self._render_chat()
            self._refresh_chat_controls()

    def _append_local_notice(self, text: str, kind: str = "notice") -> None:
        self._conversation.append({
            "id": "local-" + format(random.getrandbits(48), "x"),
            "kind": kind,
            "text": text,
        })
        if len(self._conversation) > 500:
            del self._conversation[:-500]
        self._chat_dirty = True
        if self._chat_open:
            self._render_chat()

    # ------------------------------------------------------------- chat UI

    def _make_chat_button(
        self, parent: Any, text: str, command: Any,
        primary: bool = False, danger: bool = False,
    ) -> Any:
        import tkinter as tk

        background = ACCENT if primary else (
            "#f7e9e4" if danger else NEUTRAL_BUTTON
        )
        foreground = "#ffffff" if primary else (
            "#9a4f3b" if danger else NEUTRAL_TEXT
        )
        return tk.Button(
            parent,
            text=text,
            command=command,
            font=self._fonts.get("button"),
            bg=background,
            fg=foreground,
            activebackground=background,
            activeforeground=foreground,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=9,
            pady=4,
            cursor="hand2",
        )

    def _build_chat_window(self, root: Any) -> None:
        import tkinter as tk

        chat = tk.Toplevel(root)
        chat.overrideredirect(True)
        chat.attributes("-topmost", bool(self._mascot_settings.get("always_on_top", True)))
        chat.configure(bg=CREAM_EDGE)
        chat.withdraw()

        outer = tk.Frame(chat, bg=CREAM_EDGE)
        outer.pack(fill="both", expand=True)
        inner = tk.Frame(outer, bg=CREAM, padx=10, pady=8)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        header = tk.Frame(inner, bg=CREAM)
        header.pack(fill="x", pady=(0, 6))
        dot = tk.Label(
            header, text="●", bg=CREAM, fg=ACCENT,
            font=self._fonts.get("title"),
        )
        dot.pack(side="left")
        tk.Label(
            header, text="Winzi", bg=CREAM, fg=TEXT,
            font=self._fonts.get("title"),
        ).pack(side="left", padx=(4, 6))
        status = tk.Label(
            header, text="Pronta", bg=CREAM, fg=TEXT_SOFT,
            font=self._fonts.get("body"), anchor="w",
        )
        status.pack(side="left", fill="x", expand=True)
        actions = tk.Frame(header, bg=CREAM)
        actions.pack(side="right")
        exit_button = self._make_chat_button(
            actions, "Esci", self._exit_app, danger=True,
        )
        close_button = self._make_chat_button(
            actions, "×", self._close_chat,
        )
        close_button.pack(side="right")

        message_frame = tk.Frame(inner, bg=CREAM)
        message_frame.pack(fill="both", expand=True)
        scrollbar = tk.Scrollbar(message_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(
            message_frame,
            wrap="word",
            state="disabled",
            bg="#fffdf7",
            fg=TEXT,
            font=self._fonts.get("body"),
            relief="flat",
            highlightthickness=0,
            padx=8,
            pady=6,
            height=14,
            width=36,
            cursor="xterm",
            yscrollcommand=scrollbar.set,
        )
        text.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=text.yview)
        text.tag_configure("user", foreground="#7a4a18")
        text.tag_configure("assistant", foreground=TEXT)
        text.tag_configure("notice", foreground=TEXT_SOFT)
        text.tag_configure("error", foreground="#9b3f31")
        text.tag_configure("result", foreground="#4a3a28", font=self._fonts.get("code"))

        approval_frame = tk.Frame(inner, bg=CODE_BG, padx=6, pady=5)
        approval_label = tk.Label(
            approval_frame, text="", bg=CODE_BG, fg=TEXT,
            font=self._fonts.get("body"), anchor="w", justify="left",
            wraplength=max(160, int(240 * self._scale)),
        )
        approval_label.pack(side="left", fill="x", expand=True)
        approve_button = self._make_chat_button(
            approval_frame, "Approva", lambda: self._decide(True), primary=True,
        )
        approve_button.pack(side="right", padx=(4, 0))
        reject_button = self._make_chat_button(
            approval_frame, "Rifiuta", lambda: self._decide(False),
        )
        reject_button.pack(side="right", padx=(4, 0))

        continue_frame = tk.Frame(inner, bg=CODE_BG, padx=6, pady=5)
        continue_label = tk.Label(
            continue_frame, text="", bg=CODE_BG, fg=TEXT,
            font=self._fonts.get("body"), anchor="w", justify="left",
            wraplength=max(160, int(240 * self._scale)),
        )
        continue_label.pack(side="left", fill="x", expand=True)
        continue_button = self._make_chat_button(
            continue_frame, "Avanti", self._continue_next, primary=True,
        )
        continue_button.pack(side="right", padx=(4, 0))

        voice_frame = tk.Frame(inner, bg=CODE_BG, padx=6, pady=5)
        voice_label = tk.Label(
            voice_frame, text="Lettura ad alta voce in corso", bg=CODE_BG,
            fg=TEXT, font=self._fonts.get("body"), anchor="w", justify="left",
            wraplength=max(140, int(200 * self._scale)),
        )
        voice_label.pack(side="left", fill="x", expand=True)
        voice_skip_button = self._make_chat_button(
            voice_frame, "Salta lettura", self._skip_voice,
        )
        voice_skip_button.pack(side="right", padx=(4, 0))

        footer = tk.Frame(inner, bg=CREAM)
        footer.pack(fill="x", pady=(6, 0))
        composer = tk.Frame(footer, bg=CREAM)
        composer.pack(fill="x")
        entry = tk.Entry(
            composer,
            font=self._fonts.get("body"),
            bg="#ffffff",
            fg=TEXT,
            relief="solid",
            bd=1,
            insertbackground=TEXT,
        )
        entry.pack(side="left", fill="x", expand=True, ipady=4)
        entry.bind("<Return>", self._chat_send)
        send_button = self._make_chat_button(
            composer, "Invia", self._chat_send, primary=True,
        )
        send_button.pack(side="right", padx=(5, 0))
        controls = tk.Frame(footer, bg=CREAM)
        controls.pack(fill="x", pady=(5, 0))
        stop_button = self._make_chat_button(
            controls, "Stop", self._chat_stop, danger=True,
        )
        stop_button.pack(side="left")
        new_button = self._make_chat_button(
            controls, "Nuova chat", self._chat_new,
        )
        new_button.pack(side="left", padx=(5, 0))
        tip = tk.Label(
            controls, text="Invio per spedire", bg=CREAM, fg=TEXT_SOFT,
            font=self._fonts.get("body"),
        )
        tip.pack(side="right")

        self._chat_window = chat
        self._chat_text = text
        self._chat_entry = entry
        self._chat_status = status
        self._chat_dot = dot
        self._chat_approval_frame = approval_frame
        self._chat_approval_label = approval_label
        self._chat_continue_frame = continue_frame
        self._chat_continue_label = continue_label
        self._chat_voice_frame = voice_frame
        self._chat_voice_label = voice_label
        self._chat_footer = footer
        self._chat_exit_button = exit_button
        self._chat_close_button = close_button
        self._chat_buttons = {
            "send": send_button,
            "stop": stop_button,
            "new": new_button,
            "approve": approve_button,
            "reject": reject_button,
            "continue": continue_button,
            "skip_voice": voice_skip_button,
            "exit": exit_button,
        }

    def _show_chat_window(self) -> None:
        chat = self._chat_window
        if chat is None:
            return
        try:
            chat.deiconify()
            self._layout_chat()
            _style_window(
                self._hwnd(chat), layered=False, click_through=False,
                no_activate=False,
            )
            self._apply_topmost()
            self._render_chat()
            self._refresh_chat_controls()
        except Exception:
            pass

    def _layout_chat(self) -> None:
        chat = self._chat_window
        if chat is None:
            return
        work = self._work_area
        width, height = chat_window_size(self._scale, work)
        margin = max(2, int(round(CHAT_MARGIN * self._scale)))
        u = self._scale or 1.0
        x, y = compute_chat_placement(
            mascot_center_x=self._mascot_x + MASCOT_CENTER_X * u,
            mascot_top=self._mascot_y + MASCOT_TOP * u,
            mascot_bottom=self._mascot_y + MASCOT_BOTTOM * u,
            chat_width=width,
            chat_height=height,
            work_area=work,
            margin=margin,
        )
        _place_window(
            chat, x, y, width, height,
            topmost=bool(self._mascot_settings.get("always_on_top", True)),
        )

    def _render_chat(self) -> None:
        text = self._chat_text
        if text is None:
            return
        try:
            was_at_bottom = True
            try:
                first, last = text.yview()
                was_at_bottom = last >= 0.999 or (first == 0.0 and last == 1.0)
            except Exception:
                pass
            entries = chat_transcript_entries(self._conversation)
            if not entries:
                entries = [("notice", "Ciao, sono Winzi! Cosa vuoi fare?")]
            if self._chat_notice:
                entries.append(("error", self._chat_notice))
            text.configure(state="normal")
            text.delete("1.0", "end")
            for tag, content in entries:
                text.insert("end", content + "\n\n", (tag,))
            text.configure(state="disabled")
            if was_at_bottom:
                text.see("end")
            self._chat_dirty = False
        except Exception:
            pass

    def _refresh_chat_controls(self) -> None:
        if self._chat_window is None:
            return
        try:
            if self._approval:
                status_text = "Serve una conferma"
            elif self._continue:
                status_text = "In attesa di Avanti"
            elif self._has_active_voice():
                status_text = "Sto leggendo ad alta voce"
            elif self._busy:
                status_text = "Sto lavorando…"
            elif self._state == "success":
                status_text = "Fatto"
            elif self._state == "error":
                status_text = "Qualcosa non è andato"
            elif self._title == "Attività fermata":
                status_text = "Attività fermata"
            else:
                status_text = "Pronta"
            if self._chat_status is not None:
                self._chat_status.configure(text=status_text)
            if self._chat_dot is not None:
                self._chat_dot.configure(fg=self._status_color())
            buttons = self._chat_buttons
            if "send" in buttons:
                buttons["send"].configure(
                    state="disabled" if self._busy else "normal",
                )
            if "stop" in buttons:
                buttons["stop"].configure(
                    text="Interruzione…" if self._cancelling else "Stop",
                    state="normal" if self._busy and not self._cancelling else "disabled",
                )
            if "new" in buttons:
                buttons["new"].configure(
                    state="disabled" if self._busy else "normal",
                )
            deciding = self._deciding
            for name in ("approve", "reject"):
                if name in buttons:
                    buttons[name].configure(
                        state="normal" if self._approval and not deciding else "disabled",
                    )
            if "continue" in buttons:
                buttons["continue"].configure(
                    text="Invio…" if self._continuing else "Avanti",
                    state=(
                        "normal"
                        if self._continue and not self._continuing
                        else "disabled"
                    ),
                )
            if "skip_voice" in buttons:
                buttons["skip_voice"].configure(
                    text="Salto…" if self._voice_skipping else "Salta lettura",
                    state=(
                        "normal"
                        if self._has_active_voice() and not self._voice_skipping
                        else "disabled"
                    ),
                )
            exit_button = buttons.get("exit")
            if exit_button is not None:
                if self._mascot_settings.get("autonomous"):
                    if not exit_button.winfo_ismapped():
                        exit_button.pack(side="right", padx=(0, 4))
                else:
                    exit_button.pack_forget()
            frame = self._chat_approval_frame
            if frame is not None:
                if self._approval:
                    risk = str(self._approval.get("risk") or "CAUTION")
                    reason = str(self._approval.get("reason") or "").strip()
                    command = str(self._approval.get("command") or "")
                    label = f"Conferma · rischio {risk}"
                    if reason:
                        label += f"\n{reason}"
                    if command:
                        label += f"\n{self._short(command, 120)}"
                    if self._chat_approval_label is not None:
                        self._chat_approval_label.configure(text=label)
                    if not frame.winfo_ismapped():
                        frame.pack(fill="x", pady=(6, 0))
                else:
                    frame.pack_forget()
            continue_frame = self._chat_continue_frame
            if continue_frame is not None:
                if self._continue:
                    text_value = str(self._continue.get("text") or "").strip()
                    label = "Passo pronto"
                    if text_value:
                        label += f"\n{self._short(text_value, 160)}"
                    if self._chat_continue_label is not None:
                        self._chat_continue_label.configure(text=label)
                    if not continue_frame.winfo_ismapped():
                        continue_frame.pack(fill="x", pady=(6, 0))
                else:
                    continue_frame.pack_forget()
            voice_frame = getattr(self, "_chat_voice_frame", None)
            if voice_frame is not None:
                if self._has_active_voice():
                    voice = self._voice or {}
                    queued = len(voice.get("queue") or [])
                    label = "Lettura ad alta voce in corso"
                    if queued:
                        label += f" · {queued} in coda"
                    if getattr(self, "_chat_voice_label", None) is not None:
                        self._chat_voice_label.configure(text=label)
                    if not voice_frame.winfo_ismapped():
                        footer = getattr(self, "_chat_footer", None)
                        if footer is not None:
                            voice_frame.pack(fill="x", pady=(6, 0), before=footer)
                        else:
                            voice_frame.pack(fill="x", pady=(6, 0))
                else:
                    voice_frame.pack_forget()
        except Exception:
            pass

    def _open_chat(self) -> None:
        if (
            not self._mascot_settings.get("interactive")
            or not self._mascot_settings.get("show_chat")
        ):
            return
        self._chat_open = True
        self._bubble_visible = False
        try:
            self._bubble.withdraw()
        except Exception:
            pass
        self._sync_conversation_snapshot()
        self._show_chat_window()
        try:
            self._chat_window.focus_force()
        except Exception:
            pass
        try:
            self._chat_entry.focus_set()
        except Exception:
            pass

    def _close_chat(self) -> None:
        self._chat_open = False
        if self._chat_window is not None:
            try:
                self._chat_window.withdraw()
            except Exception:
                pass
        if self._visible:
            self._refresh(click_through=not self._has_pending_attention())
            if self._state in {"success", "error", "idle"} and not self._has_pending_attention():
                self._hide_later()

    def _toggle_chat(self) -> None:
        if self._chat_open:
            self._close_chat()
        else:
            self._open_chat()

    def _chat_send(self, _event: Any = None) -> str:
        if (
            not self._mascot_settings.get("interactive")
            or not self._mascot_settings.get("show_chat")
            or self._chat_entry is None
        ):
            return "break"
        prompt = str(self._chat_entry.get() or "").strip()
        if not prompt:
            self._chat_notice = "Scrivi una richiesta prima di inviarla."
            self._render_chat()
            return "break"
        if self._busy:
            self._chat_notice = "È già in corso una richiesta."
            self._render_chat()
            return "break"
        self._chat_notice = ""
        try:
            result = _request_json("/api/task", {"prompt": prompt})
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._chat_notice = str(
                (result or {}).get("error") or "Impossibile avviare la richiesta."
            )
            self._render_chat()
            return "break"
        try:
            self._chat_entry.delete(0, "end")
        except Exception:
            pass
        message = result.get("message")
        if isinstance(message, dict):
            self._apply_conversation_message(message)
        self._busy = True
        self._set_state("thinking")
        self._title = "Sto ragionando"
        self._detail = ""
        self._chat_notice = ""
        self._render_chat()
        self._refresh_chat_controls()
        if self._visible:
            self._layout_chat()
            self._paint_mascot(force=True)
        try:
            self._chat_entry.focus_set()
        except Exception:
            pass
        return "break"

    def _chat_stop(self) -> None:
        if not self._busy or self._cancelling:
            return
        self._cancelling = True
        self._chat_notice = ""
        self._refresh_chat_controls()
        try:
            result = _request_json("/api/task/cancel", {})
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._cancelling = False
            self._chat_notice = str(
                (result or {}).get("error") or "Impossibile fermare l'attività."
            )
            self._render_chat()
            self._refresh_chat_controls()

    def _chat_new(self) -> None:
        if self._busy:
            self._chat_notice = "Attendi la fine dell'attività in corso."
            self._render_chat()
            return
        self._chat_notice = ""
        try:
            result = _request_json("/api/conversation", {})
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._chat_notice = str(
                (result or {}).get("error") or "Impossibile iniziare una nuova chat."
            )
            self._render_chat()
            return
        self._apply_conversation_reset()
        self._refresh_chat_controls()
        try:
            self._chat_entry.focus_set()
        except Exception:
            pass

    def _show_main_window(self) -> None:
        try:
            result = _request_json("/api/main-window/show", {})
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._detail = self._short(
                str((result or {}).get("error") or "Impossibile aprire la finestra principale."),
                200,
            )
            self._refresh()

    def _exit_app(self) -> None:
        try:
            from tkinter import messagebox

            confirmed = messagebox.askyesno(
                "Chiudi Winzi",
                "Chiudere Winzi, il server locale e la mascotte?",
                parent=self._chat_window or self._root,
            )
            if not confirmed:
                return
        except Exception:
            pass
        try:
            _request_json("/api/app/exit", {})
        except (OSError, ValueError, urllib.error.URLError):
            pass
        self._closing = True
        self._cancel_hide()
        self._stop_animation()
        if self._layer is not None:
            self._layer.close()
            self._layer = None
        try:
            self._root.destroy()
        except Exception:
            pass

    def _on_context_menu(self, event: Any) -> None:
        if not hasattr(self, "_root"):
            return
        interactive = bool(self._mascot_settings.get("interactive"))
        if not interactive and not self._mascot_settings.get("autonomous"):
            return
        try:
            import tkinter as tk

            menu = tk.Menu(self._root, tearoff=0)
            menu.add_command(
                label="Apri finestra principale",
                command=self._show_main_window,
                state="normal" if interactive else "disabled",
            )
            if interactive:
                menu.add_command(
                    label="Chiudi chat" if self._chat_open else "Apri chat",
                    command=self._toggle_chat,
                    state=(
                        "normal"
                        if self._mascot_settings.get("show_chat")
                        else "disabled"
                    ),
                )
                menu.add_command(
                    label="Nuova conversazione",
                    command=self._chat_new,
                    state="disabled" if self._busy else "normal",
                )
            if self._mascot_settings.get("autonomous"):
                menu.add_separator()
                menu.add_command(label="Esci da Winzi", command=self._exit_app)
            self._menu = menu
            menu.tk_popup(int(event.x_root), int(event.y_root))
        except Exception:
            pass

    # ---------------------------------------------------------- bubble UI

    def _layout(self) -> None:
        """Redraw the bubble and place it inside the current monitor work area."""
        if not hasattr(self, "_canvas"):
            return
        u = self._scale
        work = self._work_area
        canvas = self._canvas
        margin = max(2, int(round(BUBBLE_MARGIN * u)))
        available_w = max(40, work[2] - work[0] - 2 * margin)
        width = max(40, min(int(round(BUBBLE_WIDTH * u)), available_w))
        max_total_h = max(80, work[3] - work[1] - 2 * margin)
        border = max(1, int(round(2 * u)))
        edge = int(math.ceil(border / 2.0)) + 1
        tail_h = max(1, int(round(TAIL_HEIGHT * u)))
        tail_inset = max(edge + 1, min(int(round(TAIL_INSET * u)), max(edge + 1, width // 3)))
        tail_half = max(1.0, min(TAIL_HALF_WIDTH * u, float(tail_inset - edge)))
        radius = min(BUBBLE_RADIUS * u, max(1.0, width / 2.0))
        pad = max(edge + 2, int(round(BUBBLE_PAD * u)))
        body_pad = max(edge + 1, int(round((BUBBLE_PAD - 3) * u)))
        inner_w = max(20, width - 2 * pad)

        detail, approval_text, command = self._effective_texts()
        content_key = (
            width, round(u, 4), self._title, detail, approval_text, command,
            self._status_color(), self._approval is not None,
            self._continue is not None, self._continuing,
            (self._continue or {}).get("id"),
            self._has_active_voice(), self._voice_skipping,
        )
        if (
            content_key == self._content_key
            and self._content_bbox is not None
            and self._canvas.find_withtag("fg")
        ):
            bbox = self._content_bbox
            body_h = self._content_body_h
        else:
            texts = [detail, approval_text, command]
            for _ in range(20):
                bbox = self._compose_content(
                    width, inner_w, pad, u, texts[0], texts[1], texts[2],
                )
                body_h = max(1, (bbox[3] - bbox[1])) + 2 * body_pad
                total_h = body_h + tail_h + 2 * edge
                if total_h <= max_total_h:
                    break
                target = max(range(3), key=lambda index: len(texts[index]))
                if not texts[target]:
                    break
                new_len = max(
                    0, len(texts[target]) - max(8, int(len(texts[target]) * 0.25)),
                )
                texts[target] = self._truncate(texts[target], new_len)
            else:
                bbox = self._compose_content(
                    width, inner_w, pad, u, texts[0], texts[1], texts[2],
                )
                body_h = max(1, (bbox[3] - bbox[1])) + 2 * body_pad
            self._content_key = content_key
            self._content_bbox = bbox
            self._content_body_h = body_h
            self._content_body_top = None
        total_h = body_h + tail_h + 2 * edge

        placement = compute_bubble_placement(
            mascot_center_x=self._mascot_x + MASCOT_CENTER_X * u,
            mascot_top=self._mascot_y + MASCOT_TOP * u,
            mascot_bottom=self._mascot_y + MASCOT_BOTTOM * u,
            bubble_width=width,
            bubble_height=total_h,
            work_area=work,
            margin=margin,
            tail_inset=tail_inset,
            overlap=int(round(BUBBLE_TAIL_GAP * u)),
        )
        tail_side = placement.tail_side
        body_top = edge + (tail_h if tail_side == "below" else 0)
        body_bottom = body_top + body_h
        if self._content_body_top != body_top:
            if self._content_body_top is None:
                dy = body_top + body_pad - bbox[1]
            else:
                dy = body_top - self._content_body_top
            canvas.move("fg", 0, dy)
            self._content_body_top = body_top

        canvas.delete("bg")
        points = bubble_outline_points(
            width=width,
            height=total_h,
            inset=edge,
            body_top=body_top,
            body_bottom=body_bottom,
            radius=radius,
            tail_side=tail_side,
            tail_x=placement.tail_x,
            tail_half=tail_half,
            tail_height=tail_h,
        )
        canvas.create_polygon(
            points, fill=CREAM, outline=CREAM_EDGE, width=border, tags=("bg",),
        )
        canvas.tag_lower("bg")
        canvas.configure(width=width, height=total_h)
        self._bubble_total = total_h
        _place_window(
            self._bubble, placement.x, placement.y, width, total_h,
            topmost=bool(self._mascot_settings.get("always_on_top", True)),
        )

    def _effective_texts(self) -> tuple[str, str, str]:
        approval = self._approval or {}
        reason = str(approval.get("reason") or "")
        reasons = [f"• {item}" for item in approval.get("reasons") or []]
        approval_text = "\n".join(part for part in [reason] + reasons if part)
        command = self._short(str(approval.get("command") or ""), 420)
        return self._detail, approval_text, command

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        if limit <= 0:
            return ""
        return text[: limit - 1].rstrip() + "…"

    def _compose_content(
        self, width: int, inner_w: int, pad: int, u: float,
        detail: str, approval_text: str, command: str,
    ) -> tuple[int, int, int, int]:
        canvas = self._canvas
        canvas.delete("all")
        inner_left = pad
        y = 0
        dot_top = y + int(round(5 * u))
        dot_size = max(4, int(round(10 * u)))
        canvas.create_oval(
            inner_left, dot_top, inner_left + dot_size, dot_top + dot_size,
            fill=self._status_color(), outline="", tags=("fg",),
        )
        title_x = inner_left + int(round(18 * u))
        title = canvas.create_text(
            title_x, y, text=self._title, anchor="nw",
            font=self._fonts["title"], fill=TEXT,
            width=max(20, inner_w - int(round(18 * u))), tags=("fg",),
        )
        y = self._bottom(title) + int(round(6 * u))
        if detail:
            item = canvas.create_text(
                inner_left, y, text=detail, anchor="nw",
                font=self._fonts["body"], fill=TEXT_SOFT,
                width=inner_w, tags=("fg",),
            )
            y = self._bottom(item) + int(round(8 * u))
        drew_action = False
        if self._approval is not None:
            y = self._draw_approval(inner_left, y, inner_w, u, approval_text, command)
            drew_action = True
        elif self._continue is not None:
            y = self._draw_continue(inner_left, y, inner_w, u)
            drew_action = True
        if self._has_active_voice():
            if drew_action:
                y += int(round(10 * u))
            y = self._draw_voice_skip(inner_left, y, inner_w, u)
        bbox = canvas.bbox("fg")
        if not bbox:
            bbox = (0, 0, width, max(1, y))
        return bbox

    def _draw_approval(
        self, left: int, y: float, width: int, u: float,
        approval_text: str, command: str,
    ) -> float:
        canvas = self._canvas
        if approval_text:
            item = canvas.create_text(
                left, y, text=approval_text, anchor="nw", font=self._fonts["body"],
                fill=TEXT_SOFT, width=width, tags=("fg",),
            )
            y = self._bottom(item) + int(round(10 * u))
        code_pad = int(round(10 * u))
        code = canvas.create_text(
            left + code_pad, y + int(round(8 * u)), text=command, anchor="nw",
            font=self._fonts["code"], fill=TEXT,
            width=max(20, width - 2 * code_pad), tags=("fg",),
        )
        box_bottom = self._bottom(code) + int(round(8 * u))
        box = self._rounded(
            left, y, left + width, box_bottom, max(1.0, 10 * u),
            fill=CODE_BG, outline="", tags=("fg",),
        )
        canvas.tag_lower(box, code)
        y = box_bottom + int(round(12 * u))
        button_w = max(36, int(round(96 * u)))
        button_h = max(18, int(round(30 * u)))
        gap = int(round(8 * u))
        right = left + width
        self._button(
            right - button_w, y, button_w, button_h, "Approva",
            ACCENT, "#ffffff", "approve",
        )
        self._button(
            right - 2 * button_w - gap, y, button_w, button_h, "Rifiuta",
            NEUTRAL_BUTTON, NEUTRAL_TEXT, "reject",
        )
        return y + button_h

    def _draw_continue(
        self, left: int, y: float, width: int, u: float,
    ) -> float:
        """Draw the Avanti button shown while a step-by-step pause is pending."""
        canvas = self._canvas
        hint = "Premi Avanti per continuare."
        item = canvas.create_text(
            left, y, text=hint, anchor="nw", font=self._fonts["body"],
            fill=TEXT_SOFT, width=width, tags=("fg",),
        )
        y = self._bottom(item) + int(round(10 * u))
        button_w = max(48, int(round(112 * u)))
        button_h = max(18, int(round(30 * u)))
        fill = NEUTRAL_BUTTON if self._continuing else ACCENT
        text_color = NEUTRAL_TEXT if self._continuing else "#ffffff"
        label = "Invio…" if self._continuing else "Avanti"
        self._button(
            left + width - button_w, y, button_w, button_h, label,
            fill, text_color, "continue",
        )
        return y + button_h

    def _draw_voice_skip(
        self, left: int, y: float, width: int, u: float,
    ) -> float:
        """Draw the Salta lettura control while a bubble is being read."""
        canvas = self._canvas
        hint = "Lettura ad alta voce in corso."
        item = canvas.create_text(
            left, y, text=hint, anchor="nw", font=self._fonts["body"],
            fill=TEXT_SOFT, width=width, tags=("fg",),
        )
        y = self._bottom(item) + int(round(8 * u))
        button_w = max(72, int(round(124 * u)))
        button_h = max(18, int(round(30 * u)))
        fill = NEUTRAL_BUTTON if self._voice_skipping else ACCENT
        text_color = NEUTRAL_TEXT if self._voice_skipping else "#ffffff"
        label = "Salto…" if self._voice_skipping else "Salta lettura"
        self._button(
            left + width - button_w, y, button_w, button_h, label,
            fill, text_color, "voice_skip",
        )
        return y + button_h

    def _button(
        self, x: float, y: float, width: int, height: int, label: str,
        fill: str, text_color: str, tag: str,
    ) -> None:
        self._rounded(
            x, y, x + width, y + height, height / 2.0, fill=fill, outline="",
            tags=("fg", "btn", tag),
        )
        self._canvas.create_text(
            x + width / 2.0, y + height / 2.0, text=label,
            font=self._fonts["button"], fill=text_color, tags=("fg", "btn", tag),
        )

    def _rounded(
        self, x0: float, y0: float, x1: float, y1: float, radius: float,
        **options: Any,
    ) -> int:
        radius = max(0.5, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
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
        if self._continue:
            return ACCENT
        return {
            "success": SUCCESS, "error": ERROR, "thinking": ACCENT,
            "acting": ACCENT, "speaking": ACCENT,
        }.get(self._state, TEXT_SOFT)

    @staticmethod
    def _short(text: str, limit: int) -> str:
        clean = " ".join(text.split())
        return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"

    # ------------------------------------------------------------- mascot

    def _gaze_target(self) -> tuple[float, float]:
        try:
            pointer_x = self._root.winfo_pointerx()
            pointer_y = self._root.winfo_pointery()
        except Exception:
            return 0.0, 0.0
        scale = self._scale or 1.0
        dx = pointer_x - (self._mascot_x + MASCOT_CENTER_X * scale)
        dy = pointer_y - (self._mascot_y + 40.0 * scale)
        return (
            _clamp(dx / (MASCOT_SIZE * scale), -1.6, 1.6),
            _clamp(dy / (160.0 * scale), -1.0, 1.0),
        )

    def _gaze(self) -> tuple[float, float]:
        """Current pointer-relative gaze target (kept for compatibility)."""
        return self._gaze_target()

    def _compose_frame(self) -> bytes:
        """Render the current mascot frame (kept as a reusable helper)."""
        if self._renderer is None:
            self._renderer = MascotRenderer(self._scale)
            self._size = self._renderer.size
        eased = self._transition * self._transition * (3.0 - 2.0 * self._transition)
        return self._renderer.render(
            self._state,
            (self._gaze_x, self._gaze_y),
            self._blink_amount,
            self._phase,
            self._previous_state,
            eased,
        )

    def _frame_key(self) -> Any:
        states = {self._state, self._previous_state}
        if "speaking" in states:
            phase_token = round(self._phase, 2)
        elif states & {"thinking", "approval"}:
            phase_token = int(self._phase)
        else:
            phase_token = 0
        return (
            self._state,
            self._previous_state,
            round(self._transition, 2),
            round(self._gaze_x, 2),
            round(self._gaze_y, 2),
            round(self._blink_amount, 2),
            phase_token,
        )

    def _paint_mascot(self, force: bool = False) -> None:
        if not self._visible or self._capturing or self._closing:
            return
        if self._renderer is None:
            self._renderer = MascotRenderer(self._scale)
            self._size = self._renderer.size
        if self._layer is None or self._layer.size != self._size:
            if self._layer is not None:
                self._layer.close()
            self._layer = _LayeredWindow(self._size)
        bob_amplitude = 0.0 if self._state == "error" else 1.5 * self._scale
        bob = int(round(bob_amplitude * math.sin(self._phase))) if bob_amplitude else 0
        key = self._frame_key()
        if (
            force
            or key != self._last_frame_key
            or self._last_frame_pixels is None
            or len(self._last_frame_pixels) != self._size * self._size * 4
        ):
            pixels = self._compose_frame()
            self._last_frame_key = key
            self._last_frame_pixels = pixels
        else:
            pixels = self._last_frame_pixels
        x = int(self._mascot_x)
        y = int(self._mascot_y + bob)
        push_key = (x, y, self._size)
        if force or push_key != self._last_push:
            try:
                self._layer.push(self._hwnd(self._mascot), x, y, pixels)
                self._last_push = push_key
            except Exception:
                pass

    def _start_animation(self) -> None:
        if self._closing or not self._visible or self._frame_job is not None:
            return
        self._frame_last = time.monotonic()
        try:
            self._frame_job = self._root.after(FRAME_MS, self._frame)
        except Exception:
            self._frame_job = None

    def _stop_animation(self) -> None:
        if self._frame_job is not None:
            try:
                self._root.after_cancel(self._frame_job)
            except Exception:
                pass
            self._frame_job = None

    def _frame(self) -> None:
        self._frame_job = None
        if self._closing or not self._visible or self._capturing:
            return
        now = time.monotonic()
        dt = _clamp(now - self._frame_last, 0.001, 0.1)
        self._frame_last = now
        rate = 7.9 if self._state == "thinking" else 5.0
        self._phase += dt * rate
        if self._previous_state is not None:
            self._transition = min(1.0, self._transition + dt / TRANSITION_SECONDS)
            if self._transition >= 1.0:
                self._previous_state = None
                self._transition = 1.0
        if self._blink_target > self._blink_amount:
            self._blink_amount = min(
                self._blink_target, self._blink_amount + dt / BLINK_CLOSE_SECONDS,
            )
        elif self._blink_target < self._blink_amount:
            self._blink_amount = max(
                self._blink_target, self._blink_amount - dt / BLINK_OPEN_SECONDS,
            )
        target_x, target_y = self._gaze_target()
        factor = min(1.0, dt * 12.0)
        self._gaze_x += (target_x - self._gaze_x) * factor
        self._gaze_y += (target_y - self._gaze_y) * factor
        self._paint_mascot()
        try:
            self._frame_job = self._root.after(FRAME_MS, self._frame)
        except Exception:
            self._frame_job = None

    def _schedule_blink(self) -> None:
        if self._closing:
            return
        self._blink_target = 1.0
        try:
            self._root.after(140, self._end_blink)
        except Exception:
            pass

    def _end_blink(self) -> None:
        if self._closing:
            return
        self._blink_target = 0.0
        try:
            self._root.after(2400 + int(2400 * random.random()), self._schedule_blink)
        except Exception:
            pass

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._previous_state = self._state
            self._transition = 0.0
            self._state = state

    # -------------------------------------------------------------- drag

    def _cancel_pending_click(self) -> None:
        if self._pending_click_job is not None:
            try:
                self._root.after_cancel(self._pending_click_job)
            except Exception:
                pass
            self._pending_click_job = None

    def _run_pending_single_click(self) -> None:
        self._pending_click_job = None
        self._handle_single_click()

    def _handle_single_click(self) -> None:
        if (
            not self._mascot_settings.get("interactive")
            or not self._mascot_settings.get("show_chat")
        ):
            return
        self._toggle_chat()

    def _handle_double_click(self) -> None:
        self._cancel_pending_click()
        if not self._mascot_settings.get("interactive"):
            return
        self._show_main_window()

    def _on_press(self, event: Any) -> None:
        self._interaction.press(event.x_root, event.y_root, time.monotonic())
        self._drag_origin = (
            int(self._mascot_x), int(self._mascot_y),
            float(event.x_root), float(event.y_root),
        )
        scale = self._scale or 1.0
        self._drag = (
            (event.x_root - self._mascot_x) / scale,
            (event.y_root - self._mascot_y) / scale,
        )

    def _on_drag(self, event: Any) -> None:
        if self._drag is None or self._drag_origin is None:
            return
        if not self._interaction.move(event.x_root, event.y_root):
            return
        self._sync_environment(
            probe_x=event.x_root, probe_y=event.y_root, reposition=False,
        )
        origin_x, origin_y, press_x, press_y = self._drag_origin
        x = int(round(origin_x + (event.x_root - press_x)))
        y = int(round(origin_y + (event.y_root - press_y)))
        self._mascot_x, self._mascot_y = clamp_mascot_position(
            x, y, self._size, self._work_area,
        )
        self._last_frame_key = None
        self._layout()
        if self._chat_open:
            self._layout_chat()
        self._paint_mascot(force=True)

    def _on_release(self, event: Any) -> None:
        result = self._interaction.release(
            event.x_root, event.y_root, time.monotonic(),
        )
        self._drag = None
        self._drag_origin = None
        if result == "drag":
            if self._visible:
                self._sync_environment()
                self._layout()
                if self._chat_open:
                    self._layout_chat()
                self._paint_mascot(force=True)
            return
        if result == "single":
            self._cancel_pending_click()
            try:
                self._pending_click_job = self._root.after(
                    DOUBLE_CLICK_MS, self._run_pending_single_click,
                )
            except Exception:
                self._pending_click_job = None
        elif result == "double":
            self._handle_double_click()
        if self._visible:
            self._sync_environment()
            self._layout()
            self._paint_mascot(force=True)

    # ----------------------------------------------------------- captures

    def _begin_capture(self) -> None:
        self._capturing = True
        self._cancel_hide()
        self._stop_animation()
        self._mascot.withdraw()
        self._bubble.withdraw()
        try:
            self._root.update()
        except Exception:
            pass
        try:
            _request_json("/api/overlay-ack", {})
        except (OSError, ValueError, urllib.error.URLError):
            pass

    def _end_capture(self) -> None:
        self._capturing = False
        if not self._minimized or self._closing:
            return
        if self._visible:
            self._sync_environment()
            self._last_frame_key = None
            self._show(
                click_through=not self._has_pending_attention(),
                bubble=self._bubble_visible,
            )
        else:
            # Winzi may have been minimized while the capture was running.
            self._show(
                click_through=not self._has_pending_attention(),
                bubble=self._has_pending_attention(),
            )

    # ------------------------------------------------------------- events

    def _poll(self) -> None:
        if self._closing:
            return
        try:
            minimized = _winzi_main_window_minimized()
            if self._mascot_settings.get("autonomous") and not minimized:
                try:
                    present = _winzi_main_window_present()
                except Exception:
                    present = True
                minimized = overlay_should_show(False, present, True)
            self._apply_main_window_state(minimized)
        except Exception:
            pass
        try:
            events = _request_json("/api/overlay-events")
        except (OSError, ValueError, urllib.error.URLError):
            events = None
        if events is None:
            if self._server_seen:
                self._closing = True
                self._cancel_hide()
                self._stop_animation()
                if self._layer is not None:
                    self._layer.close()
                    self._layer = None
                try:
                    self._root.destroy()
                except Exception:
                    pass
                return
        else:
            self._server_seen = True
            if isinstance(events, list):
                for event in events:
                    if isinstance(event, dict):
                        self._handle_event(event)
        if self._visible and not self._closing and self._sync_environment():
            self._layout()
            if self._chat_open:
                self._layout_chat()
            self._paint_mascot(force=True)
        try:
            self._root.after(POLL_MS, self._poll)
        except Exception:
            pass

    def _handle_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "mascot_settings":
            self._apply_mascot_settings(event.get("settings"))
        elif kind == "conversation_message":
            self._apply_conversation_message(event.get("message"))
        elif kind == "conversation_reset":
            self._apply_conversation_reset()
        elif kind == "capture_starting":
            self._begin_capture()
        elif kind == "capture_finished":
            self._end_capture()
        elif kind in {"voice_state", "voice_settings"}:
            self._apply_voice_state(event.get("voice"))
        elif kind == "status":
            self._handle_status(event)
        elif kind == "message":
            self._set_state("speaking")
            self._title = "Ti spiego"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
        elif kind == "continue_required":
            self._set_state("speaking")
            self._continue = {
                "id": str(event.get("id") or ""),
                "text": str(event.get("text") or ""),
                "step": event.get("step"),
            }
            self._continuing = False
            self._title = "Serve un tuo Avanti"
            self._detail = self._short(self._continue["text"], 320)
            self._refresh(click_through=False)
            self._refresh_chat_controls()
        elif kind == "continue_decided":
            if self._continue and self._continue.get("id") == event.get("id"):
                accepted = bool(event.get("accepted"))
                self._clear_continue()
                if accepted:
                    self._set_state("acting")
                    self._title = "Continuo"
                    self._detail = ""
                self._refresh(click_through=not self._has_pending_attention())
                self._refresh_chat_controls()
        elif kind == "approval":
            self._set_state("approval")
            self._clear_continue()
            self._approval = event
            self._deciding = False
            risk = str(event.get("risk") or "CAUTION")
            self._title = "Serve la tua conferma"
            self._detail = f"Rischio {risk}: decidi tu prima che proceda."
            self._refresh(click_through=False)
            self._refresh_chat_controls()
        elif kind == "approval_decided":
            if self._approval and self._approval.get("id") == event.get("id"):
                approved = bool(event.get("approved"))
                self._approval = None
                self._deciding = False
                self._set_state("acting" if approved else "error")
                self._title = "Conferma registrata" if approved else "Azione rifiutata"
                self._detail = ""
                self._append_local_notice(
                    "Hai approvato il comando." if approved
                    else "Comando rifiutato. Non è stato eseguito.",
                )
                self._refresh()
        elif kind == "command_result":
            code = event.get("code", 1)
            self._clear_continue()
            self._set_state("success" if code == 0 else "error")
            self._title = (
                "Azione completata" if code == 0
                else "Comando rifiutato" if code == 125
                else "Azione non riuscita"
            )
            self._detail = self._short(str(event.get("command") or ""), 200)
            self._refresh()
        elif kind == "notice":
            self._set_state("speaking")
            self._title = "Nota"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
        elif kind == "error":
            self._clear_continue()
            self._set_state("error")
            self._title = "Si è verificato un problema"
            self._detail = self._short(str(event.get("text") or ""), 320)
            self._refresh()
            self._refresh_chat_controls()
        elif kind == "task_finished":
            self._approval = None
            self._clear_continue()
            self._busy = False
            self._cancelling = False
            self._deciding = False
            if self._state not in {"success", "error"}:
                self._set_state("success")
                self._title = "Attività terminata"
            self._refresh()
            self._refresh_chat_controls()
            self._hide_later()

    def _apply_voice_state(self, voice: Any) -> None:
        if not isinstance(voice, dict):
            return
        self._voice = voice
        self._voice_skipping = False
        if self._chat_open:
            self._refresh_chat_controls()
        if self._visible:
            if self._has_pending_attention():
                self._refresh(click_through=False)
            else:
                self._refresh(click_through=True)
                if (
                    not self._busy
                    and not self._has_pending_attention()
                    and self._state in {"success", "error", "idle"}
                ):
                    self._hide_later()

    def _skip_voice(self) -> None:
        """Ask the server to stop only the current utterance."""
        if not self._has_active_voice() or self._voice_skipping:
            return
        self._voice_skipping = True
        self._refresh_chat_controls()
        if self._visible:
            self._layout()
        try:
            result = _request_json("/api/voice/skip", {})
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if isinstance(result, dict) and result.get("ok"):
            voice = result.get("voice")
            if isinstance(voice, dict):
                self._voice = voice
            self._voice_skipping = False
            self._refresh_chat_controls()
            if self._visible:
                self._refresh(click_through=not self._has_pending_attention())
            return
        self._voice_skipping = False
        error = str((result or {}).get("error") or "Impossibile saltare la lettura.")
        self._chat_notice = error
        self._refresh_chat_controls()
        if self._visible:
            self._detail = self._short(error, 320)
            self._refresh(click_through=False)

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
        if status in {"thinking", "acting"}:
            self._busy = True
        elif status in {"success", "idle"}:
            self._clear_continue()
            self._busy = False
            self._cancelling = False
            self._deciding = False
        self._set_state(str(status))
        self._title = labels[str(status)]
        if status == "thinking":
            self._detail = ""
        if status == "idle":
            self._detail = "Puoi avviare una nuova richiesta."
        self._refresh()
        self._refresh_chat_controls()
        if status in {"success", "idle"}:
            self._hide_later()

    def _continue_next(self) -> None:
        """Send Avanti for the pending step-by-step pause (duplicate-safe)."""
        pending = self._continue
        if pending is None or self._continuing:
            return
        self._continuing = True
        self._refresh_chat_controls()
        if self._visible:
            self._layout()
        try:
            result = _request_json(
                "/api/continue",
                {"continueId": str(pending.get("id") or "")},
            )
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._continuing = False
            error = str(
                (result or {}).get("error") or "Impossibile inviare Avanti."
            )
            self._title = "Impossibile inviare Avanti"
            self._detail = self._short(error, 320)
            self._chat_notice = error
            self._refresh(click_through=False)
            self._render_chat()
            self._refresh_chat_controls()

    def _decide(self, approved: bool) -> None:
        approval = self._approval
        if approval is None or self._deciding:
            return
        self._deciding = True
        self._refresh_chat_controls()
        try:
            result = _request_json(
                "/api/approval",
                {"approvalId": str(approval.get("id") or ""), "approved": approved},
            )
        except (OSError, ValueError, urllib.error.URLError) as exc:
            result = {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            self._deciding = False
            self._detail = str(
                (result or {}).get("error") or "Impossibile inviare la decisione."
            )
            self._chat_notice = self._detail
            self._refresh(click_through=False)
            self._render_chat()
            self._refresh_chat_controls()


def _set_dpi_awareness() -> None:
    """Render at physical pixels so the overlay is never bitmap-stretched."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            fn = user32.SetProcessDpiAwarenessContext
            fn.restype = wintypes.BOOL
            fn.argtypes = [ctypes.c_void_p]
            # PER_MONITOR_AWARE_V2 = -4
            if fn(ctypes.c_void_p(-4)):
                return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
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
