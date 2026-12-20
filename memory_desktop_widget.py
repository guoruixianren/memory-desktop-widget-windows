#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 内存浮窗：内存占用、近期目标与小时迭代。

只使用 Python 标准库（Tkinter + Win32 API），不依赖第三方包。
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

try:
    import winreg
except ImportError:  # pragma: no cover - Windows only feature
    winreg = None

ROOT = Path(__file__).resolve().parent
CFG = ROOT / "config.json"
GOALS = ROOT / "memory_widget_goals.txt"
HOURLY = ROOT / "memory_widget_hourly.txt"
MEVENT = ROOT / "memory_widget_minute_event.txt"
HEVENT = ROOT / "memory_widget_hourly_event.txt"
OUT = ROOT / "run.out.txt"
ERR = ROOT / "run.err.txt"

MUTEX_NAME = "Local\\MemoryDesktopWidgetWindows"
ERROR_ALREADY_EXISTS = 183
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
EVENT_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ")
LOG_LOCK = threading.Lock()
_MUTEX_HANDLE = None
_LAST_ERROR_DIALOG = 0.0
FONT_FAMILY = "Microsoft YaHei UI"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "MemoryDesktopWidget"
ICON_PATH = ROOT / "memory_widget.ico"

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000
TRAY_CALLBACK_MESSAGE = WM_APP + 1
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
IMAGE_ICON = 1
LR_LOADFROMFILE, LR_DEFAULTSIZE = 0x10, 0x40

_user32 = None
_shell32 = None
_kernel32 = None
if os.name == "nt":
    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError:  # pragma: no cover - non Windows shells
        _user32 = _shell32 = _kernel32 = None

DEFAULT = {
    "memory_thresholds": {"warning": 86, "critical": 94, "cleanup": 100},
    "update_interval_ms": 1000,
    "notepad": {
        "interval_minutes": 20,
        "auto_hide_seconds": 15,
        "row_count": 9,
        "max_rows": 30,
        "reminder": False,
        "window_size": {"width": 441, "height": 258},
    },
    "hourly_notepad": {
        "interval_hours": 1,
        "auto_hide_seconds": 15,
        "pinned": False,
        "window_size": {"width": 517, "height": 328},
    },
    "cleanup": {
        "enabled": True,
        "dry_run": False,
        "confirm": True,
        "confirm_timeout_seconds": 20,
        "graceful": True,
        "processes": ["java", "chrome", "msedge", "idea", "cursor", "navicat", "icenter"],
        "cooldown_seconds": 300,
    },
    "tray": {"enabled": True},
    "window": {
        "avoid_taskbar": True,
        "initial_position": {"left_margin": 10, "vertical_ratio": 0.6667},
    },
}


def log(message: str, path: Path = OUT) -> None:
    """Append a timestamped line to a log file; never raise from a log call."""
    try:
        with LOG_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="") as handle:
                handle.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass


def log_exception(message: str = "UNCAUGHT") -> None:
    try:
        detail = traceback.format_exc()
    except Exception:
        detail = "no traceback available"
    log(f"{message}\n{detail}", ERR)


def show_error(title: str, text: str, once: bool = False) -> None:
    """Show an error dialog.  ``once`` throttles repeated failures."""
    global _LAST_ERROR_DIALOG
    now = time.monotonic()
    if once and now - _LAST_ERROR_DIALOG < 60:
        return
    _LAST_ERROR_DIALOG = now
    try:
        messagebox.showerror(title, text)
    except Exception:
        pass


def as_int(value, default: int, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        result = max(minimum, result)
    return result


def merge_config(base: dict, override: dict) -> dict:
    """Deep-merge user config over defaults, ignoring invalid dict overrides."""
    for key, value in override.items():
        if key not in base:
            base[key] = value
            continue
        default = base[key]
        if isinstance(default, dict):
            if isinstance(value, dict):
                merge_config(default, value)
            continue
        base[key] = value
    return base


def cfg() -> tuple[dict, Exception | None, Path | None]:
    """Load config; back up a malformed file and fall back to defaults."""
    data: dict = {}
    error: Exception | None = None
    backup: Path | None = None
    if CFG.exists():
        try:
            parsed = json.loads(CFG.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("config root must be a JSON object")
            data = parsed
        except Exception as exc:
            error = exc
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = CFG.with_name(f"config.json.invalid-{stamp}")
            try:
                shutil.copy2(CFG, backup)
                log(f"config parse failed: {exc}; backup={backup.name}", ERR)
            except OSError:
                backup = None
                log_exception(f"config parse failed and backup failed: {exc}")
            data = {}
    result = merge_config(json.loads(json.dumps(DEFAULT)), data)
    return result, error, backup


def rd(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    # Normalize old CRLF files so line splitting and Text widgets are consistent.
    return text.replace("\r\n", "\n").replace("\r", "\n")


def wr(path: Path, text: str) -> bool:
    """Atomic UTF-8 write (temp file in the same directory + os.replace)."""
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        return True
    except Exception:
        log_exception(f"write failed: {path}")
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        return False


def ev(path: Path, text: str) -> None:
    try:
        with path.open("a", encoding="utf-8", newline="") as handle:
            handle.write(text + "\n")
    except OSError:
        log_exception(f"append failed: {path}")


def event_summary(text: str, limit: int = 300) -> str:
    """Turn a note into one log line; keeps a compact summary, not raw newlines."""
    parts: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("===") and line.endswith("==="):
            continue
        parts.append(line)
    return " / ".join(parts)[:limit]


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_load() -> int:
    if os.name != "nt":
        return 0
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
        kernel32.GlobalMemoryStatusEx.restype = ctypes.c_int
        if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.dwMemoryLoad)
    except Exception:
        log_exception("GlobalMemoryStatusEx failed")
    return 0


def acquire_single_instance() -> bool:
    """Create a session-local mutex; return False if another instance owns it."""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        error = ctypes.get_last_error()
        if not handle:
            log(f"CreateMutexW failed: {error}", ERR)
            return True
        if error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        log_exception("single-instance check failed")
        return True


def release_single_instance() -> None:
    global _MUTEX_HANDLE
    if not _MUTEX_HANDLE or os.name != "nt":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle(ctypes.c_void_p(_MUTEX_HANDLE))
    except Exception:
        log_exception("CloseHandle failed")
    finally:
        _MUTEX_HANDLE = None


def compute_next_boundary(step_hours: int, now: datetime | None = None) -> datetime:
    """Next wall-clock boundary for an N-hour cadence anchored at midnight."""
    now = now or datetime.now()
    step = max(1, step_hours) * 3600
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = (now - base).total_seconds()
    return base + timedelta(seconds=(int(elapsed) // step + 1) * step)


def cleanup_processes(cleanup: dict) -> list[str]:
    raw = cleanup.get("processes", [])
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
    return result


def autostart_command() -> str:
    """Return the quoted command stored in the per-user Windows Run key."""
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        return f'"{executable}"'
    executable = Path(sys.executable).resolve()
    if executable.name.lower() == "python.exe":
        pythonw = executable.with_name("pythonw.exe")
        if pythonw.exists():
            executable = pythonw
    return f'"{executable}" "{Path(__file__).resolve()}"'


def autostart_enabled(
    run_key: str = AUTOSTART_RUN_KEY,
    value_name: str = AUTOSTART_VALUE_NAME,
) -> bool:
    """Whether this widget's per-user startup entry exists."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ) as key:
            value, _value_type = winreg.QueryValueEx(key, value_name)
            return bool(str(value).strip())
    except FileNotFoundError:
        return False
    except OSError:
        log_exception(f"autostart read failed: {value_name}")
        return False


def set_autostart(
    enabled: bool,
    run_key: str = AUTOSTART_RUN_KEY,
    value_name: str = AUTOSTART_VALUE_NAME,
    command: str | None = None,
) -> tuple[bool, str]:
    """Enable or disable the per-user startup entry.

    Only HKEY_CURRENT_USER is touched, so no administrator rights are needed.
    Returns ``(ok, error_message)`` instead of raising for UI feedback.
    """
    if winreg is None:
        return False, "开机自启动仅支持 Windows。"
    if enabled:
        try:
            command = command or autostart_command()
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, command)
        except OSError as exc:
            log_exception(f"autostart write failed: {value_name}")
            return False, str(exc)
        return True, ""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, value_name)
    except FileNotFoundError:
        return True, ""
    except OSError as exc:
        log_exception(f"autostart delete failed: {value_name}")
        return False, str(exc)
    return True, ""


def _icon_rgba(size: int) -> list[list[tuple[int, int, int, int]]]:
    """Draw a simple ``memory bars`` badge used for the tray/shortcut icon."""
    bg = (30, 31, 34, 255)
    border = (110, 110, 118, 255)
    bar = (74, 222, 128, 255)
    pixels = [[(0, 0, 0, 0) for _ in range(size)] for _ in range(size)]
    radius = max(2, size // 6)

    def inside(x: int, y: int, inset: int = 0) -> bool:
        r = radius - inset
        lo, hi = inset, size - 1 - inset
        if x < lo or y < lo or x > hi or y > hi:
            return False
        if r <= 0:
            return True
        for cx, cy, dx, dy in (
            (lo + r, lo + r, -1, -1),
            (hi - r, lo + r, 1, -1),
            (lo + r, hi - r, -1, 1),
            (hi - r, hi - r, 1, 1),
        ):
            if (x - cx) * dx > 0 and (y - cy) * dy > 0:
                return (x - cx) ** 2 + (y - cy) ** 2 <= r * r
        return True

    for y in range(size):
        for x in range(size):
            if inside(x, y):
                edge = not all(
                    inside(x + dx, y + dy)
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                )
                pixels[y][x] = border if edge else bg

    width = max(2, round(size * 0.16))
    gap = max(1, round(size * 0.08))
    total = 3 * width + 2 * gap
    start_x = (size - total) // 2
    margin = max(2, size // 6)
    base = size - margin
    for index, fraction in enumerate((0.38, 0.62, 0.9)):
        bar_height = max(2, round((size - 2 * margin) * fraction))
        x0 = start_x + index * (width + gap)
        for y in range(base - bar_height, base):
            for x in range(x0, x0 + width):
                if 0 <= x < size and 0 <= y < size and pixels[y][x][3] == 255:
                    pixels[y][x] = bar
    return pixels


def build_icon_bytes(sizes: tuple[int, ...] = (16, 32, 48)) -> bytes:
    """Build a multi-size 32-bit .ico file without third-party libraries."""
    images: list[tuple[int, bytes]] = []
    for size in sizes:
        pixels = _icon_rgba(size)
        header = struct.pack(
            "<IiiHHIIiiII",
            40,
            size,
            size * 2,
            1,
            32,
            0,
            size * size * 4,
            0,
            0,
            0,
            0,
        )
        xor = bytearray()
        for y in range(size - 1, -1, -1):
            for x in range(size):
                r, g, b, a = pixels[y][x]
                xor += bytes((b, g, r, a))
        mask_row = ((size + 31) // 32) * 4
        mask = bytes(mask_row * size)
        images.append((size, header + bytes(xor) + mask))

    out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for size, data in images:
        out += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,
            size if size < 256 else 0,
            0,
            0,
            1,
            32,
            len(data),
            offset,
        )
        offset += len(data)
    for _size, data in images:
        out += data
    return bytes(out)


def ensure_icon(path: Path = ICON_PATH) -> bool:
    """Create the bundled .ico on first run; keep a committed one untouched."""
    if path.exists():
        return True
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(build_icon_bytes())
        os.replace(tmp, path)
        return True
    except Exception:
        log_exception("icon generation failed")
        return False


if os.name == "nt" and _user32 is not None:
    from ctypes import wintypes as _wt

    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, _wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM)

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", _wt.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", _wt.HINSTANCE),
            ("hIcon", _wt.HICON),
            ("hCursor", _wt.HANDLE),
            ("hbrBackground", _wt.HBRUSH),
            ("lpszMenuName", _wt.LPCWSTR),
            ("lpszClassName", _wt.LPCWSTR),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", _wt.DWORD),
            ("hWnd", _wt.HWND),
            ("uID", _wt.UINT),
            ("uFlags", _wt.UINT),
            ("uCallbackMessage", _wt.UINT),
            ("hIcon", _wt.HICON),
            ("szTip", _wt.WCHAR * 128),
            ("dwState", _wt.DWORD),
            ("dwStateMask", _wt.DWORD),
            ("szInfo", _wt.WCHAR * 256),
            ("uVersion", _wt.UINT),
            ("szInfoTitle", _wt.WCHAR * 64),
            ("dwInfoFlags", _wt.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", _wt.HICON),
        ]

    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.DefWindowProcW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
    _user32.CreateWindowExW.restype = _wt.HWND
    _user32.CreateWindowExW.argtypes = [
        _wt.DWORD,
        _wt.LPCWSTR,
        _wt.LPCWSTR,
        _wt.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        _wt.HWND,
        _wt.HMENU,
        _wt.HINSTANCE,
        _wt.LPVOID,
    ]
    _user32.LoadImageW.restype = _wt.HANDLE
    _user32.LoadImageW.argtypes = [
        _wt.HINSTANCE,
        _wt.LPCWSTR,
        _wt.UINT,
        ctypes.c_int,
        ctypes.c_int,
        _wt.UINT,
    ]
    _user32.LoadIconW.restype = _wt.HICON
    _user32.LoadIconW.argtypes = [_wt.HINSTANCE, _wt.LPCWSTR]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.GetMessageW.argtypes = [ctypes.POINTER(_wt.MSG), _wt.HWND, _wt.UINT, _wt.UINT]
    _user32.RegisterWindowMessageW.restype = _wt.UINT
    _user32.RegisterWindowMessageW.argtypes = [_wt.LPCWSTR]
    _user32.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
    _user32.DestroyIcon.argtypes = [_wt.HICON]
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(_wt.POINT)]
    _user32.SystemParametersInfoW.restype = _wt.BOOL
    _user32.SystemParametersInfoW.argtypes = [_wt.UINT, _wt.UINT, ctypes.c_void_p, _wt.UINT]
    _kernel32.GetModuleHandleW.restype = _wt.HINSTANCE
    _kernel32.GetModuleHandleW.argtypes = [_wt.LPCWSTR]
    _shell32.Shell_NotifyIconW.restype = _wt.BOOL
    _shell32.Shell_NotifyIconW.argtypes = [_wt.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]


class TrayIcon:
    """A zero-dependency Windows notification-area icon driven by a worker thread."""

    def __init__(self, icon_path: Path = ICON_PATH, tip: str = "内存浮窗"):
        self.icon_path = Path(icon_path)
        self.events: queue.Queue[str] = queue.Queue()
        self._tip = tip
        self._hwnd = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._hicon = None
        self._nid = None
        self._wndproc = None
        self._running = False
        self._class_name = f"MemoryWidgetTray{os.getpid()}"
        self._taskbar_created = 0

    def start(self, timeout: float = 6.0) -> bool:
        if os.name != "nt" or _user32 is None:
            return False
        self._thread = threading.Thread(
            target=self._run, name="memory-widget-tray", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout)
        return self._running

    def _run(self) -> None:
        try:
            instance = _kernel32.GetModuleHandleW(None)
            self._wndproc = _WNDPROC(self._proc)
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = instance
            wc.lpszClassName = self._class_name
            if not _user32.RegisterClassW(ctypes.byref(wc)):
                log(f"tray: RegisterClassW failed: {ctypes.get_last_error()}", ERR)
                return
            self._hwnd = _user32.CreateWindowExW(
                0, self._class_name, "MemoryWidgetTray", 0x80000000,
                0, 0, 0, 0, None, None, instance, None,
            )
            if not self._hwnd:
                log(f"tray: CreateWindowExW failed: {ctypes.get_last_error()}", ERR)
                return
            self._taskbar_created = _user32.RegisterWindowMessageW("TaskbarCreated")
            if not self._add_icon():
                log("tray: Shell_NotifyIconW(NIM_ADD) failed", ERR)
                return
            self._running = True
            self._ready.set()
            msg = _wt.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            log_exception("tray thread failed")
        finally:
            self._running = False
            self._ready.set()

    def _proc(self, hwnd, message, wparam, lparam):
        try:
            if message == TRAY_CALLBACK_MESSAGE:
                code = int(lparam) & 0xFFFF
                if code == WM_LBUTTONUP:
                    self.events.put("toggle")
                elif code == WM_LBUTTONDBLCLK:
                    self.events.put("reset")
                elif code == WM_RBUTTONUP:
                    self.events.put("menu")
                return 0
            if self._taskbar_created and message == self._taskbar_created:
                self._add_icon()
                return 0
            if message == WM_CLOSE:
                self._delete_icon()
                _user32.DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                _user32.PostQuitMessage(0)
                return 0
        except Exception:
            log_exception("tray window procedure failed")
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _add_icon(self) -> bool:
        hicon = None
        if self.icon_path.exists():
            hicon = _user32.LoadImageW(
                None, str(self.icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
        if not hicon:
            hicon = _user32.LoadIconW(None, _wt.LPCWSTR(32512))  # IDI_APPLICATION
        self._hicon = hicon
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = TRAY_CALLBACK_MESSAGE
        nid.hIcon = hicon
        nid.szTip = self._tip[:127]
        with self._lock:
            ok = bool(_shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
            if ok:
                self._nid = nid
        return ok

    def _delete_icon(self) -> None:
        with self._lock:
            nid = self._nid
            self._nid = None
        if nid is not None:
            _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        if self._hicon:
            _user32.DestroyIcon(self._hicon)
            self._hicon = None

    def set_tip(self, text: str) -> None:
        text = (text or "")[:127]
        with self._lock:
            if self._nid is None or self._hwnd is None:
                self._tip = text
                return
            if text == self._tip:
                return
            self._tip = text
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_TIP
            nid.szTip = text
            _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self) -> None:
        hwnd = self._hwnd
        self._running = False
        if hwnd:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def work_area() -> tuple[int, int, int, int] | None:
    """Desktop work area (screen minus taskbar) in the same units as Tk."""
    if os.name != "nt" or _user32 is None:
        return None
    try:
        rect = _wt.RECT()
        SPI_GETWORKAREA = 0x0030
        if _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        log_exception("work area query failed")
    return None


def configure_fonts(root: tk.Tk) -> None:
    """Use the best available CJK UI face and sane sizes for all Tk widgets."""
    global FONT_FAMILY
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        families = set()
    for candidate in ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", "Segoe UI"):
        if candidate in families:
            FONT_FAMILY = candidate
            break
    else:
        try:
            FONT_FAMILY = tkfont.nametofont("TkDefaultFont", root=root).actual("family")
        except tk.TclError:
            pass

    settings = {
        "TkDefaultFont": (10, "normal"),
        "TkTextFont": (10, "normal"),
        "TkMenuFont": (10, "normal"),
        "TkHeadingFont": (10, "bold"),
        "TkCaptionFont": (10, "bold"),
        "TkSmallCaptionFont": (9, "normal"),
        "TkIconFont": (10, "normal"),
        "TkTooltipFont": (9, "normal"),
    }
    for name, (size, weight) in settings.items():
        try:
            tkfont.nametofont(name, root=root).configure(
                family=FONT_FAMILY,
                size=size,
                weight=weight,
            )
        except tk.TclError:
            pass


class Win(tk.Toplevel):
    def __init__(self, master, width: int, height: int, title: str = ""):
        super().__init__(master)
        self.withdraw()
        self.geometry(f"{width}x{height}")
        self.title(title)
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self.hide)
        self._hide_job = None

    def show(self) -> None:
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)

    def hide(self) -> None:
        self.withdraw()

    def cancel_hide(self) -> None:
        if self._hide_job:
            try:
                self.after_cancel(self._hide_job)
            except tk.TclError:
                pass
            self._hide_job = None

    def schedule_hide(self, seconds: int) -> None:
        self.cancel_hide()
        if seconds > 0:
            self._hide_job = self.after(int(seconds * 1000), self._hide_now)

    def _hide_now(self) -> None:
        self._hide_job = None
        self.hide()


class Log(Win):
    def __init__(self, master, app, hourly: bool):
        super().__init__(master, 560, 360, "最近7天完成记录")
        self.app = app
        self.hourly = hourly
        body = tk.Frame(self)
        body.pack(fill="both", expand=True, padx=6, pady=6)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.lb = tk.Listbox(body, activestyle="none", font=(FONT_FAMILY, 10))
        yscroll = tk.Scrollbar(body, orient="vertical", command=self.lb.yview)
        xscroll = tk.Scrollbar(body, orient="horizontal", command=self.lb.xview)
        self.lb.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.lb.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.refresh()

    def refresh(self) -> None:
        self.lb.delete(0, "end")
        path = HEVENT if self.hourly else MEVENT
        cutoff = datetime.now() - timedelta(days=7)
        entries: list[str] = []
        for line in rd(path).splitlines():
            if not line.strip():
                continue
            if EVENT_RE.match(line):
                entries.append(line)
            elif entries:
                entries[-1] += " | " + line.strip()
            else:
                entries.append(line)
        for entry in entries:
            try:
                when = datetime.strptime(entry[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                self.lb.insert("end", entry)
                continue
            if when >= cutoff:
                self.lb.insert("end", entry)


class Goals(Win):
    def __init__(self, master, app):
        c = app.c.get("notepad")
        if not isinstance(c, dict):
            c = {}
        size = c.get("window_size", {})
        if not isinstance(size, dict):
            size = {}
        super().__init__(
            master,
            as_int(size.get("width"), 441, 200),
            as_int(size.get("height"), 258, 120),
            "近期目标列表",
        )
        self.app = app
        self.rows: list[tk.Entry] = []
        self.dead: float | None = None
        self.save_job = None
        self._goal_text = ""

        header = tk.Frame(self, bg="#efefef")
        header.pack(fill="x")
        self.lab = tk.Label(header, text="近期目标列表", font=(FONT_FAMILY, 13, "bold"), bg="#efefef")
        self.lab.pack(side="left", padx=(6, 0))
        self.rem = tk.BooleanVar(value=bool(c.get("reminder", False)))
        tk.Checkbutton(
            header,
            text="提醒",
            variable=self.rem,
            command=self.toggle_reminder,
            bg="#efefef",
        ).pack(side="right", padx=(0, 6))
        tk.Button(header, text="=", width=2, command=lambda: app.log(False)).pack(side="right", padx=(0, 2))

        body = tk.Frame(self, bg="#f7f7f7")
        body.pack(fill="both", expand=True)
        self.cv = tk.Canvas(body, highlightthickness=0, bg="#f7f7f7")
        yscroll = tk.Scrollbar(body, orient="vertical", command=self.cv.yview)
        self.cv.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        self.cv.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.cv, bg="#f7f7f7")
        self._inner_id = self.cv.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda event: self.cv.configure(scrollregion=self.cv.bbox("all")))
        self.cv.bind("<Configure>", lambda event: self.cv.itemconfigure(self._inner_id, width=event.width))
        self.cv.bind("<MouseWheel>", self._on_wheel)
        self.inner.bind("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, event):
        self.cv.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def cancel_save(self) -> None:
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None

    def load(self) -> None:
        self.cancel_save()
        for child in self.inner.winfo_children():
            child.destroy()
        values = rd(GOALS).split("\n")
        minimum = as_int(self.app.c["notepad"].get("row_count"), 9, 1)
        if len(values) < minimum:
            values += [""] * (minimum - len(values))
        self.rows = []
        for index, value in enumerate(values):
            frame = tk.Frame(self.inner, bg="#f7f7f7")
            frame.pack(fill="x", pady=1)
            entry = tk.Entry(frame, font=(FONT_FAMILY, 12), relief="solid", bd=1)
            entry.insert(0, value)
            entry.pack(side="left", fill="x", expand=True, ipady=3)
            entry.bind("<KeyRelease>", lambda event: self.changed())
            entry.bind("<FocusOut>", lambda event: self.flush())
            plus = tk.Button(
                frame,
                text="+",
                width=2,
                command=lambda i=index: self.insert(i),
                font=(FONT_FAMILY, 11),
                fg="#2e7d32",
                relief="flat",
                bg="#e8f5e9",
            )
            plus.pack(side="right", padx=(3, 0))
            minus = tk.Button(
                frame,
                text="−",
                width=2,
                command=lambda i=index: self.remove(i),
                font=(FONT_FAMILY, 11),
                fg="#2e7d32",
                relief="flat",
                bg="#e8f5e9",
            )
            minus.pack(side="right")
            for widget in (frame, entry, plus, minus):
                widget.bind("<MouseWheel>", self._on_wheel)
            self.rows.append(entry)
        self.update_title()
        self.schedule_hide_if_needed()

    def values(self) -> list[str]:
        return [row.get() for row in self.rows]

    def save(self) -> bool:
        self.cancel_save()
        ok = wr(GOALS, "\n".join(self.values()))
        if not ok:
            show_error("保存失败", "无法写入 memory_widget_goals.txt，详见 run.err.txt", once=True)
        return ok

    def flush(self) -> None:
        if self.save_job:
            self.save()

    def changed(self) -> None:
        self.cancel_hide()
        self.cancel_save()
        self.save_job = self.after(400, self.save)

    def remove(self, index: int) -> None:
        self.cancel_save()
        values = self.values()
        text = values.pop(index) if 0 <= index < len(values) else ""
        values.append("")
        ok = wr(GOALS, "\n".join(values))
        if ok and index == 0 and text.strip():
            summary = event_summary(text)
            if summary:
                ev(MEVENT, f"{datetime.now():%Y-%m-%d %H:%M:%S} {summary}")
        self.load()

    def insert(self, index: int) -> None:
        self.cancel_save()
        max_rows = as_int(self.app.c["notepad"].get("max_rows"), 30, 1)
        if len(self.rows) >= max_rows:
            self.bell()
            return
        values = self.values()
        values.insert(index, "")
        if not wr(GOALS, "\n".join(values)):
            show_error("保存失败", "无法写入 memory_widget_goals.txt，详见 run.err.txt", once=True)
            return
        self.load()

    def toggle_reminder(self) -> None:
        reminder = bool(self.rem.get())
        self.app.c["notepad"]["reminder"] = reminder
        self.app.persist()
        if not reminder:
            self.dead = None
        elif self.rows and self.rows[0].get().strip():
            self.dead = time.monotonic() + self.app.goal_interval()
        else:
            self.dead = None
        self.schedule_hide_if_needed()
        self.update_title()

    def schedule_hide_if_needed(self) -> None:
        seconds = as_int(self.app.c["notepad"].get("auto_hide_seconds"), 15, 0)
        if self.rem.get():
            self.cancel_hide()
        else:
            self.schedule_hide(seconds)

    def tick(self) -> None:
        values = self.values()
        current = values[0].strip() if values else ""
        # Only a change to the focused first row restarts the 20-minute timer;
        # editing other rows must not postpone it.
        if current != self._goal_text:
            self._goal_text = current
            self.dead = None
        has_goal = bool(current)
        if not self.rem.get() or not has_goal:
            self.dead = None
        elif self.dead is None:
            self.dead = time.monotonic() + self.app.goal_interval()
        if self.rem.get() and has_goal and self.dead is not None and time.monotonic() >= self.dead:
            self.remove(0)
            self.dead = None
        self.update_title()
        self.after(1000, self.tick)

    def update_title(self) -> None:
        if self.rem.get() and self.rows and self.rows[0].get().strip():
            deadline = self.dead
            if deadline is None:
                deadline = time.monotonic() + self.app.goal_interval()
            remaining = max(0, int(deadline - time.monotonic()))
            self.lab.config(text=f"近期目标列表 [{remaining // 60:02d}:{remaining % 60:02d}]")
        else:
            self.lab.config(text="近期目标列表")

    def show(self) -> None:
        self.load()
        super().show()

    def hide(self) -> None:
        self.flush()
        super().hide()


class Hourly(Win):
    def __init__(self, master, app):
        c = app.c.get("hourly_notepad")
        if not isinstance(c, dict):
            c = {}
        size = c.get("window_size", {})
        if not isinstance(size, dict):
            size = {}
        super().__init__(
            master,
            as_int(size.get("width"), 517, 200),
            as_int(size.get("height"), 328, 150),
            "小时迭代",
        )
        self.app = app
        self.save_job = None
        self.search_matches: list[tuple[str, str]] = []
        self.search_index = -1
        self._search_open = False

        header = tk.Frame(self, bg="#efefef")
        header.pack(fill="x")
        self.lab = tk.Label(header, font=(FONT_FAMILY, 13, "bold"), bg="#efefef")
        self.lab.pack(side="left", padx=(6, 0))
        self.autostart = tk.BooleanVar(value=autostart_enabled())
        tk.Checkbutton(
            header,
            text="开机自启",
            variable=self.autostart,
            bg="#efefef",
            command=self.toggle_autostart,
        ).pack(side="left", padx=(10, 0))
        tk.Label(
            header,
            text="登录 Windows 后自动启动",
            font=(FONT_FAMILY, 9),
            bg="#efefef",
            fg="#666666",
        ).pack(side="left", padx=(2, 0))
        self.pin = tk.BooleanVar(value=bool(c.get("pinned", False)))
        tk.Checkbutton(
            header,
            text="固定",
            variable=self.pin,
            bg="#efefef",
            command=self.toggle_pin,
        ).pack(side="right", padx=(0, 6))
        tk.Button(header, text="=", width=2, command=lambda: app.log(True)).pack(side="right", padx=(0, 2))

        self.search_frame = tk.Frame(self, bg="#f4f4f4")
        self.search_var = tk.StringVar(self)
        self.search_entry = tk.Entry(
            self.search_frame,
            textvariable=self.search_var,
            font=(FONT_FAMILY, 10),
            relief="solid",
            bd=1,
        )
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(6, 4), pady=4)
        self.search_status = tk.Label(
            self.search_frame,
            text="",
            width=6,
            font=(FONT_FAMILY, 10),
            bg="#f4f4f4",
            fg="#555555",
        )
        self.search_status.pack(side="left")
        tk.Button(
            self.search_frame,
            text="上一个",
            font=(FONT_FAMILY, 9),
            command=self.find_previous,
        ).pack(side="left", padx=1)
        tk.Button(
            self.search_frame,
            text="下一个",
            font=(FONT_FAMILY, 9),
            command=self.find_next,
        ).pack(side="left", padx=1)
        tk.Button(
            self.search_frame,
            text="×",
            width=2,
            font=(FONT_FAMILY, 10),
            command=self.close_search,
        ).pack(side="left", padx=(1, 4))
        self.search_var.trace_add("write", self._on_search_query)

        footer = tk.Frame(self)
        footer.pack(side="bottom", fill="x", padx=5, pady=4)
        self.footer = footer
        tk.Button(footer, text="✓", width=3, command=self.save).pack(side="right")
        tk.Button(footer, text="搜索", command=self.open_search).pack(side="left")

        self.t = tk.Text(self, wrap="word", font=(FONT_FAMILY, 12))
        self.t.pack(fill="both", expand=True, padx=5)
        self.t.bind("<KeyRelease>", lambda event: self.changed())
        self.t.tag_config("search_match", background="#fff1a8")
        self.t.tag_config("search_current", background="#ffc66d", foreground="#1f1f1f")
        self.t.tag_raise("search_current")

        self.bind("<Control-f>", self._open_search_event)
        self.bind("<F3>", self._find_next_event)
        self.bind("<Shift-F3>", self._find_previous_event)
        self.bind("<Escape>", self._close_search_event)
        self.search_entry.bind("<Return>", self._find_next_event)
        self.search_entry.bind("<Shift-Return>", self._find_previous_event)
        self.search_entry.bind("<Escape>", self._close_search_event)

    def cancel_save(self) -> None:
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None

    def load(self) -> None:
        self.cancel_save()
        self.t.delete("1.0", "end")
        self.t.insert("1.0", rd(HOURLY))
        if self._search_open:
            self.refresh_search()
        else:
            self.search_matches = []
            self.search_index = -1
        self.schedule_hide_if_needed()
        self.render_countdown()

    def changed(self) -> None:
        # Editing counts as activity: restart the idle auto-hide timer unless
        # pinned or searching.  This also handles the Esc key release when
        # closing the search bar returns focus to the note.
        self.schedule_hide_if_needed()
        self.cancel_save()
        self.save_job = self.after(400, self.persist_text)
        if self._search_open:
            self.refresh_search()

    def persist_text(self) -> bool:
        self.cancel_save()
        ok = wr(HOURLY, self.t.get("1.0", "end-1c"))
        if not ok:
            show_error("保存失败", "无法写入 memory_widget_hourly.txt，详见 run.err.txt", once=True)
        return ok

    def flush(self) -> None:
        if self.save_job:
            self.persist_text()

    def save(self) -> None:
        if not self.persist_text():
            return
        summary = event_summary(self.t.get("1.0", "end-1c"))
        if summary:
            ev(HEVENT, f"{datetime.now():%Y-%m-%d %H:%M:%S} {summary}")

    def toggle_pin(self) -> None:
        self.app.c["hourly_notepad"]["pinned"] = bool(self.pin.get())
        self.app.persist()
        self.schedule_hide_if_needed()

    def toggle_autostart(self) -> None:
        enabled = bool(self.autostart.get())
        ok, error = set_autostart(enabled)
        if not ok:
            self.autostart.set(not enabled)
            log(f"autostart {'enable' if enabled else 'disable'} failed: {error}", ERR)
            show_error("开机自启动设置失败", error or "无法修改开机启动项，详见 run.err.txt")
            return
        self.autostart.set(autostart_enabled())
        log(f"autostart {'enabled' if enabled else 'disabled'}")
        tray_var = getattr(self.app, "tray_autostart", None)
        if tray_var is not None:
            tray_var.set(self.autostart.get())

    def _open_search_event(self, event=None):
        self.open_search()
        return "break"

    def _find_next_event(self, event=None):
        self.find_next()
        return "break"

    def _find_previous_event(self, event=None):
        self.find_previous()
        return "break"

    def _close_search_event(self, event=None):
        if self._search_open:
            self.close_search()
            return "break"
        return None

    def open_search(self) -> None:
        if not self._search_open:
            self._search_open = True
            self.cancel_hide()
            self.search_frame.pack(fill="x", before=self.t)
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, "end")
        self.refresh_search()

    def close_search(self) -> None:
        if not self._search_open:
            return
        self._search_open = False
        self.search_frame.pack_forget()
        self.clear_search_highlights()
        self.search_matches = []
        self.search_index = -1
        self.search_status.config(text="", fg="#555555")
        self.t.focus_set()
        if self.winfo_viewable():
            self.schedule_hide_if_needed()

    def clear_search_highlights(self) -> None:
        self.t.tag_remove("search_match", "1.0", "end")
        self.t.tag_remove("search_current", "1.0", "end")

    def _on_search_query(self, *_args) -> None:
        self.search_index = 0
        self.refresh_search()

    def refresh_search(self) -> None:
        self.clear_search_highlights()
        self.search_matches = []
        query = self.search_var.get()
        if not self._search_open or not query:
            self.search_index = -1
            self.search_status.config(text="", fg="#555555")
            return
        start = "1.0"
        count = tk.IntVar(self)
        while True:
            pos = self.t.search(query, start, stopindex="end-1c", nocase=True, count=count)
            if not pos:
                break
            length = count.get()
            if length <= 0:
                break
            end = f"{pos}+{length}c"
            self.t.tag_add("search_match", pos, end)
            self.search_matches.append((pos, end))
            start = end
        total = len(self.search_matches)
        if total == 0:
            self.search_index = -1
            self.search_status.config(text="无匹配", fg="#b00020")
            return
        if not 0 <= self.search_index < total:
            self.search_index = 0
        self._show_current_match()

    def _show_current_match(self) -> None:
        self.t.tag_remove("search_current", "1.0", "end")
        if not self.search_matches or not 0 <= self.search_index < len(self.search_matches):
            return
        start, end = self.search_matches[self.search_index]
        self.t.tag_add("search_current", start, end)
        self.t.tag_raise("search_current")
        self.t.see(start)
        self.search_status.config(
            text=f"{self.search_index + 1}/{len(self.search_matches)}",
            fg="#555555",
        )

    def find_next(self) -> None:
        if not self.search_matches:
            return
        self.search_index = (self.search_index + 1) % len(self.search_matches)
        self._show_current_match()

    def find_previous(self) -> None:
        if not self.search_matches:
            return
        self.search_index = (self.search_index - 1) % len(self.search_matches)
        self._show_current_match()

    def schedule_hide_if_needed(self) -> None:
        seconds = as_int(self.app.c["hourly_notepad"].get("auto_hide_seconds"), 15, 0)
        if self.pin.get() or self._search_open:
            self.cancel_hide()
        else:
            self.schedule_hide(seconds)

    def render_countdown(self) -> None:
        remaining = self.app.seconds_to_next_hour()
        self.lab.config(
            text=f"小时迭代 [{remaining // 3600:02d}:{remaining % 3600 // 60:02d}:{remaining % 60:02d}]"
        )

    def countdown_loop(self) -> None:
        self.render_countdown()
        self.after(1000, self.countdown_loop)

    def show(self) -> None:
        self.load()
        super().show()

    def hide(self) -> None:
        self.flush()
        super().hide()


class Badge(Win):
    def __init__(self, master, app):
        super().__init__(master, 44, 31, "内存")
        self.app = app
        self.overrideredirect(True)
        self.label = tk.Label(self, text="0%", font=(FONT_FAMILY, 11, "bold"))
        self.label.pack(fill="both", expand=True)
        self._drag = None
        self._moved = False
        self._menu_on_release = False
        for widget in (self, self.label):
            widget.bind("<ButtonPress-1>", self.press, add="+")
            widget.bind("<B1-Motion>", self.drag, add="+")
            widget.bind("<ButtonRelease-1>", self.left_release, add="+")
            widget.bind("<ButtonRelease-2>", self.middle_release, add="+")
            widget.bind("<Button-3>", self.right_press, add="+")
            widget.bind("<ButtonRelease-3>", self.right_release, add="+")

    def press(self, event) -> None:
        self._drag = (event.x_root, event.y_root, self.winfo_x(), self.winfo_y())
        self._moved = False

    def drag(self, event) -> None:
        if self._drag is None:
            return
        dx = event.x_root - self._drag[0]
        dy = event.y_root - self._drag[1]
        self._moved = abs(dx) + abs(dy) > 3
        self.geometry(f"+{self._drag[2] + dx}+{self._drag[3] + dy}")
        self.app.queue_place_editors()

    def left_release(self, event):
        if not self._moved:
            self.app.goals_toggle()
        return "break"

    def right_press(self, event):
        # Keep the original gesture: a plain right-click toggles the hourly note.
        # Ctrl+right-click defers the menu until release so the release event
        # cannot be interpreted by the freshly posted menu as a selection.
        if event.state & 0x0004:
            self._menu_on_release = True
        else:
            self._menu_on_release = False
            self.app.hour_toggle()
        return "break"

    def right_release(self, event):
        if self._menu_on_release:
            self._menu_on_release = False
            x, y = event.x_root, event.y_root
            self.after(10, lambda: self.app.show_menu_at(x, y))
        return "break"

    def middle_release(self, event):
        x, y = event.x_root, event.y_root
        self.after(10, lambda: self.app.show_menu_at(x, y))
        return "break"

    def set_value(self, value: int) -> None:
        thresholds = self.app.thresholds()
        self.label.config(text=f"{round(value)}%")
        if value >= thresholds["critical"]:
            self.label.config(fg="#8b0000", bg="#f1dddd")
        elif value >= thresholds["warning"]:
            self.label.config(fg="#8b0000", bg="#dbe8f8")
        else:
            self.label.config(fg="#39ff14", bg="#4a4a4a")


class CleanupDialog(tk.Toplevel):
    def __init__(self, app, value: int):
        super().__init__(app.r)
        self.app = app
        self.value = value
        self.cleanup_cfg = app.c["cleanup"]
        self.remaining = max(3, as_int(self.cleanup_cfg.get("confirm_timeout_seconds"), 20, 3))
        self.mode = "温和关闭（不强制）" if self.cleanup_cfg.get("graceful", True) else "强制结束"
        self._closed = False
        self.title("内存清理确认")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.skip)

        body = tk.Frame(self, padx=14, pady=12)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=f"内存使用率 {value}%", font=(FONT_FAMILY, 12, "bold")).pack(anchor="w")
        tk.Label(body, text="是否结束以下进程？", font=(FONT_FAMILY, 10)).pack(anchor="w", pady=(6, 2))
        processes = cleanup_processes(self.cleanup_cfg)
        tk.Label(
            body,
            text=", ".join(processes),
            wraplength=380,
            justify="left",
            fg="#555555",
            font=(FONT_FAMILY, 10),
        ).pack(anchor="w")
        self.status = tk.Label(
            body,
            text=f"方式：{self.mode}；{self.remaining} 秒后自动跳过",
            fg="#666666",
            font=(FONT_FAMILY, 10),
        )
        self.status.pack(anchor="w", pady=(8, 0))
        buttons = tk.Frame(body)
        buttons.pack(fill="x", pady=(12, 0))
        tk.Button(
            buttons,
            text="立即清理",
            command=self.confirm,
            bg="#fbe9e7",
            fg="#8b0000",
            width=10,
        ).pack(side="right")
        tk.Button(buttons, text="跳过", command=self.skip, width=8).pack(side="right", padx=(0, 6))

        self.update_idletasks()
        width = self.winfo_width()
        height = self.winfo_height()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        self.geometry(f"+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 3)}")
        try:
            self.bell()
        except tk.TclError:
            pass
        self.after(1000, self.tick)

    def tick(self) -> None:
        if self._closed:
            return
        self.remaining -= 1
        if self.remaining <= 0:
            self.skip()
            return
        try:
            self.status.config(text=f"方式：{self.mode}；{self.remaining} 秒后自动跳过")
            self.after(1000, self.tick)
        except tk.TclError:
            return

    def close(self) -> None:
        self._closed = True
        if self.app.cleanup_dialog is self:
            self.app.cleanup_dialog = None
        try:
            self.destroy()
        except tk.TclError:
            pass

    def confirm(self) -> None:
        self.close()
        self.app.start_cleanup()

    def skip(self) -> None:
        if self._closed:
            return
        log(f"cleanup prompt skipped at {self.value}%")
        self.close()


class App:
    def __init__(self, root: tk.Tk):
        self.r = root
        self.c, self.cfg_error, self.cfg_backup = cfg()
        self.cleanup_last = 0.0
        self.cleanup_dialog: CleanupDialog | None = None
        self.cleanup_thread: threading.Thread | None = None
        self._place_job = None
        self.next_boundary = compute_next_boundary(self.hour_step())
        self.badge = Badge(root, self)
        self.goals = Goals(root, self)
        self.hourly = Hourly(root, self)
        self.logs: dict[bool, Log] = {}
        self.menu = self.build_menu()
        self.tray: TrayIcon | None = None
        self.tray_autostart: tk.BooleanVar | None = None
        self.tray_menu: tk.Menu | None = None
        self._tray_tip = ""
        self._toggle_job = None
        self._suppress_toggle_until = 0.0
        self.setup_tray()
        self.place()
        self.badge.show()
        self.goals.after(1000, self.goals.tick)
        self.hourly.after(1000, self.hourly.countdown_loop)
        self.check_hour()
        self.update_memory()
        if self.cfg_error:
            self.r.after(300, self.warn_config_error)

    def warn_config_error(self) -> None:
        backup = f"\n原文件已备份为：{self.cfg_backup.name}" if self.cfg_backup else "\n原文件备份失败。"
        messagebox.showwarning(
            "配置错误",
            f"config.json 解析失败，已使用默认配置。{backup}\n\n{self.cfg_error}",
        )

    def build_menu(self) -> tk.Menu:
        menu = tk.Menu(self.r, tearoff=0, font=(FONT_FAMILY, 10))
        menu.add_command(label="近期目标列表", command=self.goals_toggle)
        menu.add_command(label="小时迭代", command=self.hour_toggle)
        log_menu = tk.Menu(menu, tearoff=0, font=(FONT_FAMILY, 10))
        log_menu.add_command(label="近期目标完成记录", command=lambda: self.log(False))
        log_menu.add_command(label="小时迭代记录", command=lambda: self.log(True))
        menu.add_cascade(label="最近 7 天记录", menu=log_menu)
        menu.add_separator()
        menu.add_command(label="退出", command=self.quit)
        return menu

    def show_menu_at(self, x: int, y: int) -> None:
        try:
            self.menu.tk_popup(x, y)
        finally:
            try:
                self.menu.grab_release()
            except tk.TclError:
                pass

    def setup_tray(self) -> None:
        tray_cfg = self.c.get("tray", {})
        if isinstance(tray_cfg, dict) and not tray_cfg.get("enabled", True):
            return
        ensure_icon()
        try:
            tray = TrayIcon(ICON_PATH, "内存浮窗")
            if not tray.start():
                log("tray: 未能创建托盘图标", ERR)
                return
            self.tray = tray
            self.tray_menu = self.build_tray_menu()
            self.r.after(150, self.poll_tray)
            log("tray: 托盘图标已创建")
        except Exception:
            log_exception("tray setup failed")
            self.tray = None

    def build_tray_menu(self) -> tk.Menu:
        menu = tk.Menu(self.r, tearoff=0, font=(FONT_FAMILY, 10))
        menu.add_command(label="显示 / 隐藏浮窗", command=self.badge_toggle)
        menu.add_command(label="重置浮窗位置", command=self.reset_badge_position)
        menu.add_separator()
        menu.add_command(label="近期目标列表", command=self.goals_toggle)
        menu.add_command(label="小时迭代", command=self.hour_toggle)
        log_menu = tk.Menu(menu, tearoff=0, font=(FONT_FAMILY, 10))
        log_menu.add_command(label="近期目标完成记录", command=lambda: self.log(False))
        log_menu.add_command(label="小时迭代记录", command=lambda: self.log(True))
        menu.add_cascade(label="最近 7 天记录", menu=log_menu)
        menu.add_separator()
        self.tray_autostart = tk.BooleanVar(value=autostart_enabled())
        menu.add_checkbutton(
            label="开机自启",
            variable=self.tray_autostart,
            command=self.toggle_autostart_from_tray,
        )
        menu.add_separator()
        menu.add_command(label="退出", command=self.quit)
        return menu

    def poll_tray(self) -> None:
        tray = self.tray
        if tray is None:
            return
        while True:
            try:
                event = tray.events.get_nowait()
            except queue.Empty:
                break
            if event == "toggle":
                self.schedule_badge_toggle()
            elif event == "reset":
                self.reset_badge_position()
                self.open_goals()
            elif event == "menu":
                self.show_tray_menu()
        self.r.after(150, self.poll_tray)

    def schedule_badge_toggle(self) -> None:
        """Defer a single-click toggle so a following double-click can win."""
        if time.monotonic() < self._suppress_toggle_until:
            return
        if self._toggle_job is not None:
            return
        self._toggle_job = self.r.after(280, self._run_badge_toggle)

    def _run_badge_toggle(self) -> None:
        self._toggle_job = None
        if time.monotonic() < self._suppress_toggle_until:
            return
        self.badge_toggle()

    def cancel_pending_toggle(self) -> None:
        if self._toggle_job is not None:
            try:
                self.r.after_cancel(self._toggle_job)
            except tk.TclError:
                pass
            self._toggle_job = None

    def reset_badge_position(self) -> None:
        """Show the badge again at its configured default position."""
        self.cancel_pending_toggle()
        # A double-click sends UP, DBLCLK, UP: ignore the trailing UP toggle.
        self._suppress_toggle_until = time.monotonic() + 0.6
        self.badge.show()
        self.place()
        try:
            self.badge.lift()
        except tk.TclError:
            pass
        log("tray: 浮窗位置已重置")

    def open_goals(self) -> None:
        """Bring the goals list up next to the badge without reloading it."""
        if self.goals.winfo_viewable():
            try:
                self.goals.lift()
            except tk.TclError:
                pass
            return
        if self.hourly.winfo_viewable():
            self.hourly.hide()
        self.place_editors()
        self.goals.show()

    def show_tray_menu(self) -> None:
        menu = self.tray_menu
        if menu is None:
            return
        if self.tray_autostart is not None:
            self.tray_autostart.set(autostart_enabled())
        x, y = self.r.winfo_pointerx(), self.r.winfo_pointery()
        try:
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def badge_toggle(self) -> None:
        if self.badge.winfo_viewable():
            self.badge.hide()
        else:
            self.badge.show()

    def toggle_autostart_from_tray(self) -> None:
        if self.tray_autostart is None:
            return
        enabled = bool(self.tray_autostart.get())
        ok, error = set_autostart(enabled)
        actual = autostart_enabled()
        self.tray_autostart.set(actual)
        if hasattr(self, "hourly"):
            self.hourly.autostart.set(actual)
        if not ok:
            log(f"tray autostart failed: {error}", ERR)
            show_error("开机自启动设置失败", error or "无法修改开机启动项，详见 run.err.txt")
            return
        log(f"autostart {'enabled' if actual else 'disabled'} (tray)")

    def persist(self) -> None:
        text = json.dumps(self.c, ensure_ascii=False, indent=2) + "\n"
        if not wr(CFG, text):
            show_error("配置保存失败", "无法写入 config.json，详见 run.err.txt", once=True)

    def goal_interval(self) -> int:
        return as_int(self.c["notepad"].get("interval_minutes"), 20, 1) * 60

    def hour_step(self) -> int:
        return as_int(self.c["hourly_notepad"].get("interval_hours"), 1, 1)

    def thresholds(self) -> dict[str, int]:
        raw = self.c.get("memory_thresholds", {})
        if not isinstance(raw, dict):
            raw = {}
        warning = max(1, min(100, as_int(raw.get("warning"), 86)))
        critical = max(warning, min(100, as_int(raw.get("critical"), 94)))
        cleanup = max(critical, min(100, as_int(raw.get("cleanup"), 100)))
        return {"warning": warning, "critical": critical, "cleanup": cleanup}

    def _size(self, section: str, default_w: int, default_h: int) -> tuple[int, int]:
        section_cfg = self.c.get(section, {})
        if not isinstance(section_cfg, dict):
            section_cfg = {}
        size = section_cfg.get("window_size", {})
        if not isinstance(size, dict):
            size = {}
        return (
            as_int(size.get("width"), default_w, 200),
            as_int(size.get("height"), default_h, 120),
        )

    def place(self) -> None:
        height = self.r.winfo_screenheight()
        window_cfg = self.c.get("window", {})
        if not isinstance(window_cfg, dict):
            window_cfg = {}
        position = window_cfg.get("initial_position", {})
        if not isinstance(position, dict):
            position = {}
        x = as_int(position.get("left_margin"), 10, 0)
        try:
            ratio = float(position.get("vertical_ratio", 0.6667))
        except (TypeError, ValueError):
            ratio = 0.6667
        if not 0.0 < ratio < 1.0:
            ratio = 0.6667
        y = int(height * ratio) - 15
        if window_cfg.get("avoid_taskbar", True):
            area = work_area()
            if area:
                left, top, right, bottom = area
                badge_w = self.badge.winfo_reqwidth() or 44
                badge_h = self.badge.winfo_reqheight() or 31
                # Keep the badge off the taskbar: a left/right taskbar shifts x,
                # a top/bottom taskbar shifts y.
                x = max(x, left + 8)
                x = min(x, max(0, right - badge_w))
                y = max(top, min(y, bottom - badge_h))
        self.badge.geometry(f"+{x}+{y}")
        self.place_editors()

    def place_editors(self) -> None:
        self.r.update_idletasks()
        screen_w = self.r.winfo_screenwidth()
        screen_h = self.r.winfo_screenheight()
        badge_x = self.badge.winfo_x()
        badge_y = self.badge.winfo_y()
        badge_w = self.badge.winfo_width()
        gap = 8
        goal_w, goal_h = self._size("notepad", 441, 258)
        hour_w, hour_h = self._size("hourly_notepad", 517, 328)
        max_w = max(goal_w, hour_w)
        if badge_x + badge_w + gap + max_w <= screen_w:
            x = badge_x + badge_w + gap
        else:
            x = max(0, badge_x - gap - max_w)
        y = max(0, badge_y - 90)
        y = min(y, max(0, screen_h - max(goal_h, hour_h) - 40))
        self.goals.geometry(f"+{x}+{y}")
        self.hourly.geometry(f"+{x}+{y}")

    def queue_place_editors(self) -> None:
        if self._place_job is None:
            self._place_job = self.r.after_idle(self._run_place)

    def _run_place(self) -> None:
        self._place_job = None
        self.place_editors()

    def goals_toggle(self) -> None:
        if self.goals.winfo_viewable():
            self.goals.hide()
        else:
            if self.hourly.winfo_viewable():
                self.hourly.hide()
            self.place_editors()
            self.goals.show()

    def hour_toggle(self) -> None:
        if self.hourly.winfo_viewable():
            self.hourly.hide()
        else:
            if self.goals.winfo_viewable():
                self.goals.hide()
            self.place_editors()
            self.hourly.show()

    def log(self, hourly: bool) -> None:
        if hourly not in self.logs or not self.logs[hourly].winfo_exists():
            self.logs[hourly] = Log(self.r, self, hourly)
        self.logs[hourly].refresh()
        self.logs[hourly].show()

    def update_memory(self) -> None:
        value = memory_load()
        self.badge.set_value(value)
        if self.tray is not None:
            tip = f"内存浮窗 — 内存 {round(value)}%"
            if tip != self._tray_tip:
                self._tray_tip = tip
                self.tray.set_tip(tip)
        if value >= self.thresholds()["cleanup"]:
            self.maybe_cleanup(value)
        delay = as_int(self.c.get("update_interval_ms"), 1000, 200)
        self.r.after(delay, self.update_memory)

    def maybe_cleanup(self, value: int) -> None:
        cleanup = self.c.get("cleanup", {})
        if not isinstance(cleanup, dict) or not cleanup.get("enabled", True):
            return
        if self.cleanup_dialog is not None:
            return
        if self.cleanup_thread is not None and self.cleanup_thread.is_alive():
            return
        cooldown = as_int(cleanup.get("cooldown_seconds"), 300, 0)
        if time.monotonic() - self.cleanup_last < cooldown:
            return
        processes = cleanup_processes(cleanup)
        if not processes:
            return
        self.cleanup_last = time.monotonic()
        if cleanup.get("dry_run", False):
            log(f"cleanup dry-run at {value}%: would close {', '.join(processes)}")
            return
        if cleanup.get("confirm", True):
            self.cleanup_dialog = CleanupDialog(self, value)
        else:
            self.start_cleanup()

    def start_cleanup(self) -> None:
        if os.name != "nt":
            return
        if self.cleanup_thread is not None and self.cleanup_thread.is_alive():
            return
        cleanup = self.c.get("cleanup", {})
        processes = cleanup_processes(cleanup)
        if not processes:
            return
        graceful = bool(cleanup.get("graceful", True))
        self.cleanup_thread = threading.Thread(
            target=self._cleanup_worker,
            args=(processes, graceful),
            daemon=True,
            name="memory-widget-cleanup",
        )
        self.cleanup_thread.start()

    def _cleanup_worker(self, processes: list[str], graceful: bool) -> None:
        log(f"cleanup start: {', '.join(processes)} (graceful={graceful})")
        for process in processes:
            name = process[:-4] if process.lower().endswith(".exe") else process
            command = ["taskkill", "/IM", f"{name}.exe"]
            if not graceful:
                command.append("/F")
            try:
                result = subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    creationflags=CREATE_NO_WINDOW,
                )
                log(f"cleanup {name}: exit={result.returncode}")
            except Exception as exc:
                log(f"cleanup {name}: failed: {exc}", ERR)
        log("cleanup done")

    def check_hour(self) -> None:
        now = datetime.now()
        if now >= self.next_boundary:
            if self.hourly.winfo_viewable():
                self.hourly.lift()
                # A reminder must still auto-retract if the window happened to
                # be open already; only the "固定" checkbox may keep it.
                self.hourly.schedule_hide_if_needed()
            else:
                self.hourly.show()
            while self.next_boundary <= now:
                self.next_boundary += timedelta(hours=self.hour_step())
        # Poll often enough to keep the countdown honest, but sleep through
        # most of the hour instead of waking every second.
        delay = max(1, min(30, self.seconds_to_next_hour() + 1))
        self.r.after(delay * 1000, self.check_hour)

    def seconds_to_next_hour(self) -> int:
        return max(0, int((self.next_boundary - datetime.now()).total_seconds()))

    def quit(self) -> None:
        try:
            self.goals.flush()
            self.hourly.flush()
        except Exception:
            log_exception("flush on exit failed")
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                log_exception("tray stop failed")
            self.tray = None
        if self.cleanup_dialog is not None:
            try:
                self.cleanup_dialog.close()
            except Exception:
                log_exception("cleanup dialog close failed")
        log("exit")
        try:
            self.r.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        self.r.mainloop()


def report_callback_exception(exc_type, exc, tb) -> None:
    detail = "".join(traceback.format_exception(exc_type, exc, tb))
    log(f"Tk callback error\n{detail}", ERR)
    show_error("内存浮窗错误", f"{exc}\n\n详情见 run.err.txt", once=True)


def thread_excepthook(args) -> None:
    detail = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    log(f"thread error\n{detail}", ERR)


def main() -> int:
    threading.excepthook = thread_excepthook
    if not acquire_single_instance():
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("内存浮窗", "内存浮窗已经在运行。")
            root.destroy()
        except Exception:
            log_exception("second-instance message failed")
        return 0

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = report_callback_exception
        try:
            root.tk.call("tk", "scaling", 1.0)
        except tk.TclError:
            pass
        configure_fonts(root)
        App(root).run()
        return 0
    except Exception:
        log_exception("fatal startup error")
        try:
            messagebox.showerror("内存浮窗启动失败", "启动失败，详见 run.err.txt")
        except Exception:
            pass
        return 1
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        release_single_instance()


if __name__ == "__main__":
    sys.exit(main())
