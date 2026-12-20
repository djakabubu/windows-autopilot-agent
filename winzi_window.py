"""Windows helpers to find, minimize, restore or open the Winzi main window."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import traceback
from typing import Any, Optional

MAIN_WINDOW_TITLE = "Winzi"
APP_URL = "http://127.0.0.1:43127/"
SW_MINIMIZE = 6
SW_RESTORE = 9


def is_main_window_title(title: str) -> bool:
    """Match the Edge app title (``Winzi``) and browser-tab title fallbacks."""
    text = title.strip()
    if text == MAIN_WINDOW_TITLE:
        return True
    return (
        text.startswith(f"{MAIN_WINDOW_TITLE} - ")
        or text.startswith(f"{MAIN_WINDOW_TITLE} (")
    )


def main_window_minimized(windows: list[tuple[str, bool]]) -> bool:
    """Return True only when at least one Winzi window exists and all are iconic."""
    return bool(windows) and all(iconic for _title, iconic in windows)


def main_window_state(windows: list[tuple[str, bool]]) -> str:
    """Return ``visible``, ``minimized`` or ``closed`` for Winzi windows."""
    if not windows:
        return "closed"
    return "minimized" if all(iconic for _title, iconic in windows) else "visible"


def _enum_main_windows() -> list[tuple[int, str, bool]]:
    if sys.platform != "win32":
        return []
    try:
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND, wintypes.LPWSTR, ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        found: list[tuple[int, str, bool]] = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM,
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
                if is_main_window_title(title):
                    found.append((int(hwnd), title, bool(user32.IsIconic(hwnd))))
            except Exception:
                pass
            return True

        user32.EnumWindows(callback_type(callback), 0)
        return found
    except Exception:
        return []


def main_window_states() -> list[tuple[str, bool]]:
    return [(title, iconic) for _hwnd, title, iconic in _enum_main_windows()]


def main_window_minimized_now() -> bool:
    return main_window_minimized(main_window_states())


def main_window_present() -> bool:
    return bool(_enum_main_windows())


def minimize_main_window() -> bool:
    """Minimize the Winzi main window if it is open (no-op off Windows)."""
    windows = _enum_main_windows()
    if not windows:
        return False
    hwnd = windows[0][0]
    try:
        return bool(ctypes.windll.user32.ShowWindow(wintypes.HWND(hwnd), SW_MINIMIZE))
    except Exception:
        return False


def restore_main_window() -> bool:
    """Restore, focus and raise an existing Winzi main window."""
    windows = _enum_main_windows()
    if not windows:
        return False
    hwnd = windows[0][0]
    try:
        user32 = ctypes.windll.user32
        user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
        user32.BringWindowToTop(wintypes.HWND(hwnd))
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        return True
    except Exception:
        return False


def find_edge() -> Optional[Path]:
    roots = [
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramFiles"),
        os.environ.get("LOCALAPPDATA"),
    ]
    for root in roots:
        if root:
            candidate = Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    return None


def open_main_window() -> bool:
    """Open a new Winzi Edge app window (caller checks for existing windows)."""
    edge = find_edge()
    if edge:
        profile_dir = (
            Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "WindowsAutopilotAgent"
            / "EdgeProfile"
        )
        try:
            profile_dir.mkdir(parents=True, exist_ok=True)
            flags = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            subprocess.Popen(
                [
                    str(edge),
                    f"--app={APP_URL}",
                    f"--user-data-dir={profile_dir}",
                    "--window-size=1100,760",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=flags,
            )
            return True
        except OSError:
            pass
    try:
        os.startfile(APP_URL)  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


def show_main_window() -> bool:
    """Restore an existing Winzi window or open exactly one if none exists."""
    if _enum_main_windows():
        return restore_main_window()
    return open_main_window()
