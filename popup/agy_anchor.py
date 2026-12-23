"""Non-blocking UIA anchor lookup for the Antigravity desktop app's model selector."""
import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes as w

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "agy_anchor.ps1")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _client_origin(hwnd):
    if os.name != "nt":
        return None
    u32 = ctypes.WinDLL("user32")
    u32.ClientToScreen.restype = w.BOOL
    u32.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
    p = w.POINT(0, 0)
    if not u32.ClientToScreen(w.HWND(hwnd), ctypes.byref(p)):
        return None
    return p.x, p.y


def _powershell():
    root = os.environ.get("SystemRoot", r"C:\Windows")
    full = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return full if os.path.isfile(full) else "powershell"


def _spawn_helper():
    return subprocess.Popen(
        [_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
    )


def parse_rect(line):
    """Parse 'x y w h' -> (x, y, w, h) or None."""
    parts = (line or "").strip().split()
    if len(parts) != 4:
        return None
    try:
        x, y, bw, bh = (int(p) for p in parts)
    except ValueError:
        return None
    return (x, y, bw, bh) if bw > 0 and bh > 0 else None


class AgyAnchor:
    """Background UIA tracker returning the model-selector rect relative to the client origin."""

    def __init__(self, *, client_origin=_client_origin, spawn=_spawn_helper,
                 poll_interval=0.5, restart_cooldown=15.0, clock=time.monotonic):
        self._client_origin = client_origin
        self._spawn = spawn
        self._poll_interval = poll_interval
        self._restart_cooldown = restart_cooldown
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._target = None
        self._rect = None
        self._rect_hwnd = None
        self._proc = None
        self._next_start = 0.0
        self._closed = False
        self._thread = None

    def get(self, hwnd):
        """Non-blocking. Pass an Antigravity HWND to track it, or None when not targeting Antigravity."""
        with self._lock:
            if self._closed:
                return None
            if not hwnd:
                self._target = None
                self._rect = None
                self._rect_hwnd = None
                return None
            if hwnd != self._target:
                self._target = hwnd
                if hwnd != self._rect_hwnd:
                    self._rect = None
                    self._rect_hwnd = None
                if self._thread is None:
                    self._thread = threading.Thread(target=self._loop, daemon=True)
                    self._thread.start()
                else:
                    self._wake.set()
            return self._rect if self._rect_hwnd == hwnd else None

    def close(self):
        with self._lock:
            self._closed = True
            self._target = None
            self._rect = None
            self._rect_hwnd = None
            proc = self._proc
            self._proc = None
        self._wake.set()
        self._kill(proc)

    def _kill(self, proc):
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass

    def _stop_proc(self):
        with self._lock:
            proc = self._proc
            self._proc = None
        self._kill(proc)

    def _ensure_proc(self):
        with self._lock:
            if self._closed:
                return None
            proc = self._proc
        if proc is not None and proc.poll() is None:
            return proc
        if proc is not None:
            self._stop_proc()
        now = self._clock()
        if now < self._next_start:
            return None
        self._next_start = now + self._restart_cooldown
        try:
            proc = self._spawn()
        except OSError:
            return None
        with self._lock:
            if self._closed:
                self._kill(proc)
                return None
            self._proc = proc
        return proc

    def _query(self, hwnd):
        proc = self._ensure_proc()
        if proc is None:
            return None
        try:
            proc.stdin.write(f"{int(hwnd)}\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        except (OSError, ValueError):
            self._stop_proc()
            return None
        if not line:
            self._stop_proc()
            return None
        rect = parse_rect(line)
        if rect is None:
            return None
        origin = self._client_origin(hwnd)
        if not origin:
            return None
        cx, cy = origin
        return (rect[0] - cx, rect[1] - cy, rect[2], rect[3])

    def _loop(self):
        while True:
            self._wake.clear()
            with self._lock:
                if self._closed:
                    break
                hwnd = self._target
            if not hwnd:
                self._wake.wait()
                continue
            rect = self._query(hwnd)
            with self._lock:
                if self._target == hwnd and not self._closed:
                    self._rect = rect
                    self._rect_hwnd = hwnd if rect is not None else None
            self._wake.wait(self._poll_interval if rect else self._poll_interval * 4)   # no button: ask less often
        self._stop_proc()
