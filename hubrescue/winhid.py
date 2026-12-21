"""Windows-only plumbing: the HID bus (hidapi + HidP_GetCaps via ctypes), the rival-process check (Toolhelp32 via ctypes)
and Corsair's shared hub mutex.  Same calls as the author's recovery scripts that ran on real hardware."""
from __future__ import annotations

import contextlib
import fnmatch
import os
import sys
from typing import List, Tuple

from . import protocol as P
from .protocol import Abort

RIVAL_PATTERNS = ("icue*.exe", "corsair*.exe", "signalrgb*.exe", "openrgb*.exe", "hwinfo*.exe", "fancontrol*.exe",
                  "nexus*.exe", "armourycrate*.exe", "lightingservice*.exe", "asus_framework*.exe", "prism*.exe")
CORSAIR_MUTEX = "Global\\CorsairLinkReadWriteGuardMutex"


def rivals_from(names) -> List[str]:
    me = os.path.basename(sys.executable).lower()
    return sorted({n for n in names if n.lower() != me and any(fnmatch.fnmatch(n.lower(), p) for p in RIVAL_PATTERNS)})


def process_names() -> List[str]:
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)
    if snap in (None, wintypes.HANDLE(-1).value):
        raise OSError("CreateToolhelp32Snapshot failed")
    names, e = [], PE()
    e.dwSize = ctypes.sizeof(PE)
    try:
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            names.append(e.szExeFile)
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    if not names:
        raise OSError("empty process list")
    return names


def rivals() -> List[str]:
    """Fails closed: an unreadable process list counts as a rival."""
    try:
        return rivals_from(process_names())
    except Exception as e:
        return [f"unknown (process list unavailable: {type(e).__name__})"]


def report_lengths(path: bytes) -> Tuple[int, int]:
    """(output, input) report lengths from HidP_GetCaps, incl. report id.  Opens the device for query only (access 0)."""
    import ctypes
    from ctypes import wintypes

    class Caps(ctypes.Structure):
        _fields_ = [("Usage", ctypes.c_ushort), ("UsagePage", ctypes.c_ushort), ("In", ctypes.c_ushort),
                    ("Out", ctypes.c_ushort), ("Feature", ctypes.c_ushort), ("Reserved", ctypes.c_ushort * 17),
                    ("Rest", ctypes.c_ushort * 10)]
    k32, hd = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("hid")
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    hd.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hd.HidD_GetPreparsedData.restype = ctypes.c_ubyte
    hd.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hd.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(Caps)]
    hd.HidP_GetCaps.restype = ctypes.c_long
    h = k32.CreateFileW(path.decode("mbcs"), 0, 3, None, 3, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise Abort("cannot query the hub's HID report sizes")
    pp = ctypes.c_void_p()
    try:
        if not hd.HidD_GetPreparsedData(h, ctypes.byref(pp)):
            raise Abort("HidD_GetPreparsedData failed")
        caps = Caps()
        if hd.HidP_GetCaps(pp, ctypes.byref(caps)) != 0x00110000:
            raise Abort("HidP_GetCaps failed")
        return caps.Out, caps.In
    finally:
        if pp.value:
            hd.HidD_FreePreparsedData(pp)
        k32.CloseHandle(h)


class HidTransport:
    """hidapi device with an exact-length write check (a short write must never pass silently)."""

    def __init__(self, path: bytes):
        import hid
        self.dev = hid.device()
        self.dev.open_path(path)

    def write(self, frame: bytes) -> None:
        n = self.dev.write(bytes(frame))
        if n != len(frame):
            raise OSError(f"HID write returned {n}, expected {len(frame)}")

    def read(self, timeout_ms: int = 100) -> bytes:
        data = self.dev.read(1024, timeout_ms)
        return bytes(data) if data else b""

    def close(self) -> None:
        try:
            self.dev.close()
        except Exception:
            pass


class WinBus:
    def find(self) -> List[dict]:
        try:
            import hid
        except Exception:
            raise Abort("the HID library is missing from this build")
        out = []
        for d in hid.enumerate(P.VID, P.PID):
            if d.get("usage_page") == P.USAGE_PAGE and d.get("usage") == P.USAGE:
                o, i = report_lengths(d["path"])
                out.append({"path": d["path"], "serial": d.get("serial_number") or "", "out": o, "in": i})
        return out

    def open(self, path):
        return HidTransport(path)


@contextlib.contextmanager
def corsair_mutex(log, timeout_s: float = 10.0):
    """Hold Global\\CorsairLinkReadWriteGuardMutex (shared with iCUE, HWiNFO, FanControl, SignalRGB) for the whole
    operation.  Windows mutexes belong to the thread that waited, so this runs on the worker thread."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenMutexW.restype = k.CreateMutexExW.restype = wintypes.HANDLE
    k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexExW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = [wintypes.HANDLE]
    sync = 0x00100000
    h = k.OpenMutexW(sync, False, CORSAIR_MUTEX) or k.CreateMutexExW(None, CORSAIR_MUTEX, 0, sync)
    if not h:
        raise Abort(f"cannot open the Corsair hub mutex (error {ctypes.get_last_error()})")
    try:
        r = k.WaitForSingleObject(h, int(timeout_s * 1000))
        if r not in (0, 0x80):
            raise Abort("another Corsair tool holds the hub (Corsair mutex busy for 10 s). Close it and retry.")
        log("Corsair hub mutex held" + (" (was abandoned)" if r == 0x80 else ""), quiet=True)
        try:
            yield
        finally:
            k.ReleaseMutex(h)
    finally:
        k.CloseHandle(h)
