"""Simulated hubs for development (--simulate) and the tests.  Replays the replies seen in the azurionte kit's evidence:
application 512-byte reads, loader 128-byte reads, [00 busy echo status payload...] (report id stripped, like Windows).

Scenarios: fault18 (3.x, 3.2.571), fault18_347 (3.x, 3.4.587), fault18_4x (4.1.656 + secondary 1.2.27), healthy,
healthy_4x, other_fault, overwritten, fw4_other (4.x other version), refuse_loader, write_fail, write_fail_4x,
patch_ineffective, no_devices, stuck_secondary, stuck_primary, two_hubs.
"""
from __future__ import annotations

import struct
from typing import List

from . import firmware as F
from . import protocol as P

BOOT = ("00:00:00.011 - I - Start watchdog task\n00:00:00.027 - I - Hardware revision detected: {hw}\n"
        "00:00:00.536 - I - State INCEPTION to POWER_UP\n")


class SimHub:
    def __init__(self, serial="SIMHUB0001", layout="3x", app="3.2.571", fault="-18", refuse_loader=False,
                 patch_works=True, fail_write_at=None, devices=2, in_loader=None, overwritten=False,
                 refuse_status=7, hw=1, primary="0.3.12", secondary="1.2.27"):
        self.serial, self.layout, self.fault, self.refuse_loader = serial, layout, fault, refuse_loader
        self.patch_works, self.fail_write_at, self.devices, self.overwritten = patch_works, fail_write_at, devices, overwritten
        self.refuse_status, self.hw, self.primary, self.secondary = refuse_status, hw, primary, secondary
        self.app = app                                   # "3.2.571", "stock", "fix" or None (erased)
        self.loader = in_loader                          # None, "primary" or "secondary"
        self.store_bad = fault == "-18"
        self.mode, self.bound, self.pos = 1, None, 0
        self.rxbuf, self.expect_len, self.pending_loader, self.pending = bytearray(), 0, None, False
        self.last = b""
        self.sent: List[tuple] = []                       # (loader, cmd, args)
        self.flashed: List[str] = []
        self.reset_done = False

    @property
    def lay(self):
        return F.LAYOUTS[self.layout]

    def app_version(self) -> bytes:
        if self.app in ("stock", "fix"):
            return P.ver_bytes(self.lay.version)
        return P.ver_bytes(self.app)

    def faulted(self) -> bool:
        if self.fault == "other":
            return True
        if self.app == "fix":
            return not self.patch_works
        return self.store_bad

    def log_text(self) -> str:
        boot = BOOT.format(hw=self.hw)
        if self.overwritten:
            return "00:01:10.778 - W - Command HOST_CONTROLLED failed, reason -122 (ILLEGAL_STATE)\n" * 3
        if self.fault == "other":
            return boot + "00:00:04.000 - E - State FAULT entered, reason -7 (SOMETHING_ELSE)\n"
        if self.faulted():
            return boot + "00:00:04.367 - E - State FAULT entered, reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)\n"
        return boot + f"00:00:06.306 - I - Detected {self.devices} devices:\n00:00:06.351 - I - State POWER_UP to SELF_OPERATION\n"

    # ------------------------------------------------------------------ bus side
    def iface(self):
        if self.pending_loader is not None:
            self.loader, self.pending_loader = self.pending_loader or None, None
        n = P.LDR_OUT if self.loader else P.APP_OUT
        return {"path": self.serial.encode(), "serial": "" if self.loader else self.serial, "out": n, "in": n}

    # ------------------------------------------------------------------ transport side
    def close(self):
        pass

    def write(self, frame: bytes):
        want = P.LDR_OUT if self.loader else P.APP_OUT
        assert len(frame) == want, f"{len(frame)}-byte frame in {'loader' if self.loader else 'app'} mode"
        assert frame[:3] == b"\x00\x00\x01"
        self.last = bytes(frame)
        self.sent.append((bool(self.loader), frame[3], bytes(frame[4:])))
        self.pending = True

    def read(self, timeout_ms=100) -> bytes:
        if not self.pending:
            return b""
        self.pending = False
        cmd, a = self.last[3], self.last[4:]
        rx = bytearray(128 if self.loader else 512)
        rx[2] = cmd
        if cmd == P.GET:
            self._get(a[0] | a[1] << 8, rx)
        elif self.loader:
            self._loader(cmd, a, rx)
        else:
            self._app(cmd, a, rx)
        return bytes(rx)

    def _get(self, prop, rx):
        if self.loader == "secondary" and prop not in P.SECONDARY_LOADER_PROPS:
            rx[3] = 1
            return
        sec_ok = self.layout == "4x"
        vals = {P.P_VID: b"\x1c\x1b\0\0", P.P_PID: b"\x3f\x0c\0\0", P.P_APP: self.app_version() if self.app else bytes(4),
                P.P_BL: P.ver_bytes(self.primary), P.P_EXCEPTIONAL: b"\x03\0\0\0", P.P_CHILD_BITMAP: bytes(4),
                P.P_STORE_TOTAL: struct.pack("<I", 18944), P.P_STORE_FREE: struct.pack("<I", 16548),
                P.P_MODE: bytes([{None: self.mode, "primary": 3, "secondary": 9}[self.loader], 0, 0, 0])}
        if prop == P.P_SECONDARY:
            if sec_ok:
                rx[4:8] = P.ver_bytes(self.secondary)
            else:
                rx[3] = 5
        else:
            rx[4:8] = vals[prop]

    def _app(self, cmd, a, rx):
        if cmd == P.SET:
            assert a[0] == 3 and a[1] == 0 and a[3:5] == b"\0\0"
            m = a[2]
            if m in (3, 9):
                assert m == self.lay.enter_mode, f"mode {m} sent to a {self.layout} hub"
                if self.refuse_loader:
                    rx[3] = self.refuse_status
                else:
                    self.pending_loader = self.lay.loader
            elif m == 2:
                if self.faulted():
                    rx[3] = 7
                else:
                    self.mode = 2
            elif m == 1:
                self.mode = 1
            else:
                raise AssertionError(f"unexpected mode {m}")
        elif cmd == P.RESET:
            assert not any(a), "RESET must carry no argument"
            if self.faulted() or self.mode != 2:
                rx[3] = 3
            elif self.layout == "3x" and self.devices == 0:
                rx[3] = 7                                   # addendum: no device -> list not rebuilt, reset fails
            else:
                self.store_bad, self.reset_done = False, True
        elif cmd == P.UNBIND:
            rx[4] = 1 if self.bound else 0
            self.bound = None
        elif cmd == P.OPEN:
            assert a[:3] == bytes([1, 0x27, 0]), "application mode may only open the log"
            self.bound, self.pos = "log", 0
            rx[4] = 1
        elif cmd == P.READ_BUF:
            chunk = self.log_text().encode()[self.pos:self.pos + 508]
            self.pos += 508
            if chunk:
                rx[4:4 + len(chunk)] = chunk
            else:
                rx[3] = 2
        else:
            raise AssertionError(f"unexpected app command {cmd:02X}")

    def _loader(self, cmd, a, rx):
        if cmd == P.OPEN:
            assert a[:3] == bytes([1, 3, 0]), "loader may only open file 03"
            self.bound, self.app, self.rxbuf = "fw", None, bytearray()      # assume erase on open
        elif cmd == P.CHECK:
            rx[4:9] = bytes([0, 0x0D, 0, 0x7A if self.loader == "primary" else 0x34, 3 if self.loader == "primary" else 6])
        elif cmd == P.WRITE_BEGIN:
            assert self.bound == "fw" and a[0] == 1
            self.expect_len = struct.unpack_from("<I", a, 1)[0]
            self.rxbuf += a[5:5 + P.FIRST_CHUNK]
        elif cmd == P.WRITE:
            assert self.bound == "fw" and a[0] == 1
            if self.fail_write_at is not None and len(self.rxbuf) >= self.fail_write_at:
                self.fail_write_at = None
                rx[3] = 7                                    # status 07 == cmd 07: alignment trap
                return
            self.rxbuf += a[1:1 + P.CHUNK]
        elif cmd == P.UNBIND:
            self.bound = None
        elif cmd == P.APPLY:
            data = bytes(self.rxbuf[:self.expect_len])
            crc = struct.unpack_from("<I", a, 6)[0]
            if (a[:6] != bytes([0, 1, 3, 0, 1, 1]) or len(self.rxbuf) < self.expect_len or P.crc32_mpeg2(data) != crc
                    or len(data) != self.lay.size):
                rx[3] = 0x0A
                return
            self.app = "stock" if crc == self.lay.stock_tcrc else "fix"
            self.flashed.append(self.app)
            self.mode, self.pending_loader = 1, False
        else:
            raise AssertionError(f"unexpected loader command {cmd:02X}")


class SimBus:
    def __init__(self, hubs):
        self.hubs = list(hubs)

    def find(self):
        return [h.iface() for h in self.hubs]

    def open(self, path):
        for h in self.hubs:
            if h.serial.encode() == path:
                return h
        raise OSError("no such simulated hub")


def scenario(name: str) -> SimBus:
    s = {
        "fault18": [SimHub()],
        "fault18_347": [SimHub(app="3.4.587")],
        "fault18_4x": [SimHub(layout="4x", app="4.1.656")],
        "healthy": [SimHub(fault=None, app="3.4.587")],
        "healthy_4x": [SimHub(layout="4x", app="4.1.656", fault=None)],
        "other_fault": [SimHub(fault="other")],
        "overwritten": [SimHub(overwritten=True)],
        "fw4_other": [SimHub(layout="4x", app="4.0.100")],
        "refuse_loader": [SimHub(refuse_loader=True)],
        "write_fail": [SimHub(fail_write_at=100000)],
        "write_fail_4x": [SimHub(layout="4x", app="4.1.656", fail_write_at=150000)],
        "patch_ineffective": [SimHub(patch_works=False)],
        "no_devices": [SimHub(devices=0)],
        "stuck_secondary": [SimHub(layout="4x", app=None, in_loader="secondary")],
        "stuck_primary": [SimHub(app=None, in_loader="primary")],
        "two_hubs": [SimHub(serial="SIMHUB0001"), SimHub(serial="SIMHUB0002", layout="4x", app="4.1.656", fault=None)],
    }
    if name not in s:
        raise SystemExit(f"unknown scenario {name!r}; choose from: {', '.join(s)}")
    return SimBus(s[name])
