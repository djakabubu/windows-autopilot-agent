"""Screen capture and input automation for the Windows agent.

Uses only the Python standard library: GDI for screen capture and SendInput
for mouse and keyboard. Every function raises RuntimeError/ValueError on
failure so the caller can report a readable result to the model.
"""

from __future__ import annotations

import ctypes
import os
import struct
import time
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Optional

IS_WINDOWS = os.name == "nt"

# Above this many pixels the capture is downscaled to keep the image (and the
# number of tokens sent to the model) reasonable.
MAX_CAPTURE_PIXELS = 2_500_000

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

SW_RESTORE = 9

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", INPUT_UNION),
    ]


@dataclass
class ScreenCapture:
    """A captured screen encoded as PNG plus its geometry."""

    png: bytes
    width: int
    height: int
    origin_x: int
    origin_y: int
    scale: int


_USER32: Optional[Any] = None
_GDI32: Optional[Any] = None
_DPI_READY = False


def _user32() -> Any:
    global _USER32
    if _USER32 is None:
        lib = ctypes.WinDLL("user32", use_last_error=True)
        lib.GetDC.restype = ctypes.c_void_p
        lib.GetDC.argtypes = [ctypes.c_void_p]
        lib.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.GetSystemMetrics.restype = ctypes.c_int
        lib.GetSystemMetrics.argtypes = [ctypes.c_int]
        lib.SetCursorPos.restype = wintypes.BOOL
        lib.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.SendInput.restype = wintypes.UINT
        lib.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        lib.VkKeyScanW.restype = ctypes.c_short
        lib.VkKeyScanW.argtypes = [wintypes.WCHAR]
        lib.GetForegroundWindow.restype = ctypes.c_void_p
        lib.GetCursorPos.restype = wintypes.BOOL
        lib.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        lib.SetForegroundWindow.restype = wintypes.BOOL
        lib.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        lib.ShowWindow.restype = wintypes.BOOL
        lib.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.IsIconic.restype = wintypes.BOOL
        lib.IsIconic.argtypes = [ctypes.c_void_p]
        lib.IsWindowVisible.restype = wintypes.BOOL
        lib.IsWindowVisible.argtypes = [ctypes.c_void_p]
        lib.GetWindowTextW.restype = ctypes.c_int
        lib.GetWindowTextW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
        lib.GetWindowTextLengthW.restype = ctypes.c_int
        lib.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        lib.EnumWindows.restype = wintypes.BOOL
        lib.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
        lib.EnumDisplayMonitors.restype = wintypes.BOOL
        lib.EnumDisplayMonitors.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.LPARAM,
        ]
        _USER32 = lib
    return _USER32


def _gdi32() -> Any:
    global _GDI32
    if _GDI32 is None:
        lib = ctypes.WinDLL("gdi32", use_last_error=True)
        lib.CreateCompatibleDC.restype = ctypes.c_void_p
        lib.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        lib.CreateCompatibleBitmap.restype = ctypes.c_void_p
        lib.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.SelectObject.restype = ctypes.c_void_p
        lib.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.BitBlt.restype = wintypes.BOOL
        lib.BitBlt.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        lib.GetDIBits.restype = ctypes.c_int
        lib.GetDIBits.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ]
        lib.DeleteObject.restype = wintypes.BOOL
        lib.DeleteObject.argtypes = [ctypes.c_void_p]
        lib.DeleteDC.restype = wintypes.BOOL
        lib.DeleteDC.argtypes = [ctypes.c_void_p]
        _GDI32 = lib
    return _GDI32


def ensure_dpi_awareness() -> None:
    """Make the process DPI aware so pixels and cursor coordinates match."""
    global _DPI_READY
    if _DPI_READY or not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _DPI_READY = True


def _require_windows() -> None:
    if not IS_WINDOWS:
        raise RuntimeError("Computer control is only supported on Windows.")


def _monitor_rects() -> list[tuple[int, int, int, int]]:
    rects: list[tuple[int, int, int, int]] = []
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    def callback(_monitor: Any, _hdc: Any, rect_ptr: Any, _data: Any) -> bool:
        rect = rect_ptr.contents
        rects.append((rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
        return True

    _user32().EnumDisplayMonitors(None, None, callback_type(callback), 0)
    return rects


def _encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode raw RGB rows as a PNG using only the standard library."""
    stride = width * 3
    raw = bytearray()
    for row in range(height):
        raw.append(0)  # filter type: none
        raw.extend(rgb[row * stride:(row + 1) * stride])
    compressed = zlib.compress(bytes(raw), 3)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )


def _downscale_rgb(rgb: bytes, width: int, height: int, factor: int) -> tuple[bytes, int, int]:
    """Nearest-neighbour downscale by an integer factor."""
    new_width = max(1, width // factor)
    new_height = max(1, height // factor)
    stride = width * 3
    output = bytearray(new_width * new_height * 3)
    for row in range(new_height):
        source = rgb[row * factor * stride:(row * factor + 1) * stride]
        target = bytearray(new_width * 3)
        target[0::3] = source[0::3 * factor]
        target[1::3] = source[1::3 * factor]
        target[2::3] = source[2::3 * factor]
        output[row * new_width * 3:(row + 1) * new_width * 3] = target
    return bytes(output), new_width, new_height


def capture_screen_png(monitor: int = 0, attempts: int = 3) -> ScreenCapture:
    """Capture the screen (monitor 0 = all monitors) and return a PNG.

    BitBlt fails while the session is locked or an RDP window is disconnected,
    so a few quick retries are attempted before reporting the failure.
    """
    last_error: Optional[Exception] = None
    for attempt in range(max(1, attempts)):
        try:
            return _capture_once(monitor)
        except RuntimeError as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(0.2)
    raise RuntimeError(
        f"{last_error} The screen may be locked, or the remote desktop window "
        "is minimized/disconnected."
    )


def _capture_once(monitor: int = 0) -> ScreenCapture:
    """Perform a single screen capture attempt."""
    _require_windows()
    ensure_dpi_awareness()
    user32 = _user32()
    gdi32 = _gdi32()

    if monitor and monitor > 0:
        rects = _monitor_rects()
        if monitor > len(rects):
            raise ValueError(
                f"Monitor {monitor} not found: {len(rects)} monitor(s) detected."
            )
        origin_x, origin_y, width, height = rects[monitor - 1]
    else:
        origin_x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        origin_y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)

    if width <= 0 or height <= 0:
        raise RuntimeError("Unable to determine the screen size.")

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        raise RuntimeError("Unable to access the screen device context.")
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    if not memory_dc or not bitmap:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory_dc:
            gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(None, screen_dc)
        raise RuntimeError("Unable to allocate the capture buffer.")

    previous = gdi32.SelectObject(memory_dc, bitmap)
    try:
        if not gdi32.BitBlt(
            memory_dc, 0, 0, width, height, screen_dc, origin_x, origin_y, SRCCOPY
        ):
            raise RuntimeError("Screen capture failed (BitBlt).")

        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0

        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(
            memory_dc, bitmap, 0, height, buffer, ctypes.byref(info), DIB_RGB_COLORS
        ):
            raise RuntimeError("Screen capture failed (GetDIBits).")
        pixels = buffer.raw
    finally:
        gdi32.SelectObject(memory_dc, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(None, screen_dc)

    # BGRA -> RGB using slice assignment (fast, no per-pixel Python loop).
    rgb = bytearray(width * height * 3)
    rgb[0::3] = pixels[2::4]
    rgb[1::3] = pixels[1::4]
    rgb[2::3] = pixels[0::4]

    scale = 1
    while (width // scale) * (height // scale) > MAX_CAPTURE_PIXELS:
        scale += 1
    if scale > 1:
        rgb_bytes, width, height = _downscale_rgb(bytes(rgb), width, height, scale)
    else:
        rgb_bytes = bytes(rgb)

    return ScreenCapture(
        png=_encode_png(width, height, rgb_bytes),
        width=width,
        height=height,
        origin_x=origin_x,
        origin_y=origin_y,
        scale=scale,
    )


def _mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
    return INPUT(
        type=INPUT_MOUSE,
        union=INPUT_UNION(mi=MOUSEINPUT(dx, dy, data, flags, 0, 0)),
    )


def _key_input(vk: int, scan: int, flags: int) -> INPUT:
    return INPUT(
        type=INPUT_KEYBOARD,
        union=INPUT_UNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)),
    )


def _send_inputs(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    array = (INPUT * len(inputs))(*inputs)
    sent = _user32().SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError(
            "Input was blocked by Windows (the desktop may be locked or the "
            "session is not interactive)."
        )


def _button_flags(button: str) -> tuple[int, int]:
    name = (button or "left").strip().lower()
    if name == "right":
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if name == "middle":
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    if name == "left":
        return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    raise ValueError(f"Unsupported mouse button: {button!r}")


def move_mouse(x: int, y: int) -> None:
    _require_windows()
    ensure_dpi_awareness()
    if not _user32().SetCursorPos(int(x), int(y)):
        raise RuntimeError(f"Unable to move the cursor to ({x}, {y}).")


def move_mouse_path(points: list[tuple[int, int]], duration: float = 0.0) -> None:
    """Move the cursor through a list of points, optionally over `duration`."""
    _require_windows()
    if not points:
        raise ValueError("No points to move through.")
    delay = max(0.0, duration) / len(points) if duration else 0.0
    for x, y in points:
        move_mouse(x, y)
        if delay:
            time.sleep(delay)


def click_mouse(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    _require_windows()
    down, up = _button_flags(button)
    move_mouse(x, y)
    time.sleep(0.03)
    for index in range(max(1, int(clicks))):
        _send_inputs([_mouse_input(0, 0, 0, down), _mouse_input(0, 0, 0, up)])
        if index + 1 < clicks:
            time.sleep(0.05)


def drag_mouse(
    start: tuple[int, int],
    end: tuple[int, int],
    button: str = "left",
    duration: float = 0.4,
    steps: int = 20,
) -> None:
    _require_windows()
    down, up = _button_flags(button)
    steps = max(2, int(steps))
    move_mouse(*start)
    time.sleep(0.05)
    _send_inputs([_mouse_input(0, 0, 0, down)])
    try:
        for index in range(1, steps + 1):
            ratio = index / steps
            x = round(start[0] + (end[0] - start[0]) * ratio)
            y = round(start[1] + (end[1] - start[1]) * ratio)
            move_mouse(x, y)
            time.sleep(max(0.0, duration) / steps)
    finally:
        _send_inputs([_mouse_input(0, 0, 0, up)])


def scroll_mouse(x: int, y: int, amount: int) -> None:
    _require_windows()
    move_mouse(x, y)
    time.sleep(0.03)
    _send_inputs([_mouse_input(0, 0, int(amount) * 120, MOUSEEVENTF_WHEEL)])


def type_text(text: str) -> None:
    _require_windows()
    if not text:
        raise ValueError("No text to type.")
    encoded = text.encode("utf-16-le")
    for index in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[index:index + 2], "little")
        _send_inputs([
            _key_input(0, unit, KEYEVENTF_UNICODE),
            _key_input(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
        ])


_VK_NAMES: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "windows": 0x5B, "meta": 0x5B,
    "esc": 0x1B, "escape": 0x1B, "enter": 0x0D, "return": 0x0D,
    "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "pause": 0x13, "apps": 0x5D,
}
for _index in range(1, 25):
    _VK_NAMES[f"f{_index}"] = 0x6F + _index


def _vk_for(key: str) -> int:
    name = str(key).strip().lower()
    if name in _VK_NAMES:
        return _VK_NAMES[name]
    if len(name) == 1:
        character = name.upper()
        if character.isalnum():
            return ord(character)
        scan = _user32().VkKeyScanW(character)
        if scan != -1:
            return scan & 0xFF
    raise ValueError(f"Unsupported key: {key!r}")


def press_hotkey(keys: list[str]) -> None:
    _require_windows()
    if not keys:
        raise ValueError("No keys to press.")
    virtual_keys = [_vk_for(key) for key in keys]
    for vk in virtual_keys:
        _send_inputs([_key_input(vk, 0, 0)])
    for vk in reversed(virtual_keys):
        _send_inputs([_key_input(vk, 0, KEYEVENTF_KEYUP)])


def focus_window(title: str) -> str:
    """Bring the first visible window whose title contains `title` to front."""
    _require_windows()
    needle = (title or "").strip().lower()
    if not needle:
        raise ValueError("No window title provided.")

    user32 = _user32()
    matches: list[tuple[int, str]] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)

    def callback(hwnd: Any, _data: Any) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        window_title = buffer.value
        if needle in window_title.lower():
            matches.append((hwnd, window_title))
        return True

    user32.EnumWindows(callback_type(callback), 0)
    if not matches:
        raise RuntimeError(f"No visible window found with title containing {title!r}.")

    # Prefer an exact (case-insensitive) title match.
    matches.sort(key=lambda item: item[1].strip().lower() != needle)
    hwnd, window_title = matches[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.15)
    if not user32.SetForegroundWindow(hwnd):
        raise RuntimeError(f"Windows refused to focus the window {window_title!r}.")
    return window_title


def get_cursor_position() -> tuple[int, int]:
    """Return the current cursor position in screen pixels."""
    _require_windows()
    ensure_dpi_awareness()
    point = wintypes.POINT()
    if not _user32().GetCursorPos(ctypes.byref(point)):
        raise RuntimeError("Unable to read the cursor position.")
    return point.x, point.y


def execute_computer_action(action: dict[str, Any]) -> dict[str, Any]:
    """Run one normalized computer action and return a result dictionary."""
    kind = action.get("kind")

    if kind == "screenshot":
        capture = capture_screen_png(int(action.get("monitor") or 0))
        return {
            "ok": True,
            "kind": "screenshot",
            "capture": capture,
            "detail": f"Captured {capture.width}x{capture.height} pixels.",
        }

    if kind == "mouse":
        mode = action.get("operation")
        if mode == "move":
            move_mouse(action["x"], action["y"])
            return {"ok": True, "detail": f"Cursor moved to ({action['x']}, {action['y']})."}
        if mode == "path":
            points = [tuple(point) for point in action["points"]]
            move_mouse_path(points, float(action.get("duration") or 0))
            return {
                "ok": True,
                "detail": f"Cursor moved through {len(points)} points.",
            }
        if mode == "click":
            click_mouse(
                action["x"], action["y"],
                action.get("button", "left"),
                int(action.get("clicks") or 1),
            )
            return {
                "ok": True,
                "detail": (
                    f"{action.get('button', 'left')} click at "
                    f"({action['x']}, {action['y']})."
                ),
            }
        if mode == "drag":
            drag_mouse(
                tuple(action["from"]), tuple(action["to"]),
                action.get("button", "left"),
            )
            return {
                "ok": True,
                "detail": f"Dragged from {action['from']} to {action['to']}.",
            }
        if mode == "scroll":
            scroll_mouse(action["x"], action["y"], int(action.get("amount") or 0))
            return {
                "ok": True,
                "detail": f"Scrolled {action.get('amount')} at ({action['x']}, {action['y']}).",
            }
        raise ValueError(f"Unsupported mouse action: {mode!r}")

    if kind == "keyboard":
        mode = action.get("operation")
        if mode == "type":
            text = str(action.get("text") or "")
            type_text(text)
            return {"ok": True, "detail": f"Typed {len(text)} character(s)."}
        if mode == "hotkey":
            keys = [str(key) for key in (action.get("keys") or [])]
            press_hotkey(keys)
            return {"ok": True, "detail": "Pressed " + "+".join(keys) + "."}
        raise ValueError(f"Unsupported keyboard action: {mode!r}")

    if kind == "window":
        mode = action.get("operation")
        if mode == "focus":
            window_title = focus_window(str(action.get("title") or ""))
            return {"ok": True, "detail": f"Focused window {window_title!r}."}
        raise ValueError(f"Unsupported window action: {mode!r}")

    raise ValueError(f"Unsupported computer action: {kind!r}")
