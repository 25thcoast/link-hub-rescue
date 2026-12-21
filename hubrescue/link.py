"""One open handle on one hub in one known mode, with the allow-list in front and strict reply checks behind.

Every frame (out and in) is written to the session log file.  Reply layout after alignment:
[0]=00 [1]=00 [2]=busy [3]=echo [4]=status [5..]=payload.
"""
from __future__ import annotations

import datetime as _dt
import struct
import threading
from typing import Callable, List, Optional

from . import protocol as P
from .protocol import Abort


class Log:
    """Session log: every line goes to the file; lines not marked quiet also go to the GUI/console sink."""

    def __init__(self, path: Optional[str] = None, sink: Callable[[str], None] = lambda s: None):
        self.path = path
        self.fh = open(path, "a", encoding="utf-8", buffering=1) if path else None
        self.sink = sink
        self.lines: List[str] = []
        self._lock = threading.Lock()

    def __call__(self, msg: str, quiet: bool = False) -> None:
        line = f"{_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]} {msg}"
        with self._lock:
            self.lines.append(line)
            if len(self.lines) > 20000:
                del self.lines[:5000]
            if self.fh:
                self.fh.write(line + "\n")
        if not quiet:
            self.sink(msg)

    def close(self) -> None:
        if self.fh:
            self.fh.close()
            self.fh = None


class Link:
    def __init__(self, transport, in_loader: bool, policy: P.Policy, log: Log, guard: Callable[[], None]):
        self.t, self.in_loader, self.policy, self.log, self.guard = transport, in_loader, policy, log, guard
        self.out_len = P.LDR_OUT if in_loader else P.APP_OUT
        for _ in range(16):                  # drop stale input reports
            if not self.t.read(1):
                break

    def align(self, raw: bytes) -> bytes:
        """Windows hidapi strips report id 0, so a 512/128-byte read is [00 busy echo status ...]; only a full-length read
        still carries the report id.  Decided from the LENGTH, never from the echo byte (status can equal the command)."""
        raw = bytes(raw or b"")
        if not raw:
            return b""
        return raw if len(raw) == self.out_len else b"\x00" + raw

    def xfer(self, cmd: int, args: bytes = b"", ok=(0,), timeout_ms: int = 1500, quiet: bool = False,
             reply_optional: bool = False) -> bytes:
        args = bytes(args)
        name = P.CMD_NAME.get(cmd, f"0x{cmd:02X}")
        if not self.policy.allows(self.in_loader, cmd, args):
            raise Abort(f"BLOCKED by the safety allow-list [{self.policy.name}]: {name} {P.hx(args, 12)}")
        frame = P.build_frame(cmd, args, self.out_len)
        self.guard()
        tag = "LDR" if self.in_loader else "APP"
        body, n = P.trim(frame)
        self.log(f"{tag} OUT[{n}] {P.hx(body)}", quiet=True)
        self.t.write(frame)
        rep = self.align(self.t.read(timeout_ms))
        if not rep:                          # slow reply (erase): wait once more, never resend
            self.log(f"{tag} no reply to {name} within {timeout_ms} ms; waiting once more", quiet=True)
            rep = self.align(self.t.read(timeout_ms))
        body, n = P.trim(rep[1:])
        self.log(f"{tag} IN [{n}] {P.hx(body)}", quiet=True)
        if not quiet:
            self.log(f"{name} {P.hx(args, 10)} -> status {rep[4]:02X}" if len(rep) > 4 else f"{name} -> no reply",
                     quiet=True)
        if not rep:
            if reply_optional:
                return b""
            raise Abort(f"no reply to {name}")
        if len(rep) < 9:
            raise Abort(f"short reply ({len(rep)} bytes) to {name}")
        if rep[2] != 0:
            raise Abort(f"busy/transport byte {rep[2]:02X} for {name}")
        if rep[3] != cmd:
            raise Abort(f"echo mismatch: sent {cmd:02X}, got {rep[3]:02X} (is another program talking to the hub?)")
        if rep[4] not in ok:
            raise Abort(f"status {rep[4]:02X} ({P.STATUS_NAME.get(rep[4], '?')}) for {name}")
        return rep

    def get(self, prop: int, ok=(0,)) -> bytes:
        return self.xfer(P.GET, struct.pack("<H", prop), ok=ok)

    def set_mode(self, mode: int, ok=(0,), timeout_ms: int = 1500) -> bytes:
        return self.xfer(P.SET, P.set_mode_args(mode), ok=ok, timeout_ms=timeout_ms)

    def close(self) -> None:
        try:
            self.t.close()
        except Exception:
            pass


def read_log(link: Link, max_reads: int = 64) -> str:
    """UNBIND 05 [1,1] -> OPEN 0D [1,27,00] -> READ 08 [1] x<=64 -> UNBIND 05 [1,1] (always).  Read-only."""
    link.xfer(P.UNBIND, bytes([1, P.BUF]), ok=(0, 1, 3))
    text, opened = bytearray(), False
    try:
        link.xfer(P.OPEN, bytes([P.BUF, P.LOG_RESOURCE, 0x00]))
        opened = True
        for _ in range(max_reads):
            rx = link.xfer(P.READ_BUF, bytes([P.BUF]), ok=(0, 2), quiet=True)
            if rx[4] != 0:
                break
            chunk = bytes(rx[5:])
            if not any(chunk):
                break
            text += chunk.rstrip(b"\x00")
    finally:
        if opened:
            link.xfer(P.UNBIND, bytes([1, P.BUF]), ok=(0, 1, 3))
    return text.decode("ascii", "replace")


def read_app_props(link: Link) -> dict:
    """All stage-0 GETs; any status accepted (the status is part of the answer)."""
    out = {}
    for prop, name in P.READ_PROPS.items():
        rep = link.get(prop, ok=tuple(range(256)))
        out[name] = (rep[4], bytes(rep[5:9]))
    return out


def identify_loader(link: Link, kind: str) -> dict:
    """kind 'primary': VID/PID, mode 3, loader version 0.3.12.  kind 'secondary': VID/PID, mode 9 (all that is evidenced)."""
    vid, pid = link.get(P.P_VID), link.get(P.P_PID)
    if vid[5:7] != b"\x1c\x1b" or pid[5:7] != b"\x3f\x0c":
        raise Abort("loader identity mismatch (not 1B1C:0C3F)")
    mode = link.get(P.P_MODE)[5]
    want = P.MODE_PRIMARY if kind == "primary" else P.MODE_SECONDARY
    if mode != want:
        raise Abort(f"loader reports mode {mode}, expected {want} ({kind} loader)")
    res = {"mode": mode, "kind": kind}
    if kind == "primary":
        rx = link.get(P.P_BL, ok=tuple(range(256)))
        if rx[4] == 0 and bytes(rx[5:9]) != bytes([0, 3, 12, 0]):
            raise Abort(f"primary loader version {P.fmt_ver(rx[5:9])} is not 0.3.12")
        res["bl"] = P.fmt_ver(rx[5:9]) if rx[4] == 0 else "?"
    return res
