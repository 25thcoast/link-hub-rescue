"""Bragi wire format of the iCUE LINK System Hub (USB 1B1C:0C3F), frame builders and the per-step allow-list.

Everything here is pure (no I/O).  Byte layouts come from the azurionte/corsair-link-recovery kit (TECHNICAL-RECOVERY.txt
and its captured evidence) and were re-checked against the author's own Prism builders.  See docs/HOW_IT_WORKS.md.
"""
from __future__ import annotations

import struct
from typing import Optional, Tuple

VID, PID = 0x1B1C, 0x0C3F
USAGE_PAGE, USAGE = 0xFF42, 0x0001
APP_OUT = 513          # application: HidP caps 513 incl. report id 0; reads return 512 bytes
LDR_OUT = 129          # primary and secondary loader: caps 129; reads return 128 bytes
DEV = 0x01             # byte [2] of every frame

# Bragi commands
SET, GET, UNBIND, WRITE_BEGIN, WRITE, READ_BUF, CHECK, OPEN, RESET, APPLY = (
    0x01, 0x02, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0D, 0x0F, 0x16)
CMD_NAME = {SET: "SET", GET: "GET", UNBIND: "UNBIND", WRITE_BEGIN: "WRITE_BEGIN", WRITE: "WRITE", READ_BUF: "READ",
            CHECK: "CHECK", OPEN: "OPEN", RESET: "RESET_DEFAULTS", APPLY: "APPLY_FW_EXT"}

# properties
P_MODE, P_VID, P_PID, P_APP, P_BL, P_SECONDARY = 0x0003, 0x0011, 0x0012, 0x0013, 0x0014, 0x010A
P_CHILD_BITMAP, P_STORE_TOTAL, P_STORE_FREE, P_EXCEPTIONAL = 0x0036, 0x003D, 0x003E, 0x0065
READ_PROPS = {P_VID: "VID", P_PID: "PID", P_APP: "AppVersion", P_BL: "PrimaryBootloaderVersion",
              P_SECONDARY: "SecondaryBootloaderVersion", P_MODE: "OperatingMode", P_EXCEPTIONAL: "ExceptionalState",
              P_CHILD_BITMAP: "ConnectedSubdevicesBitmap", P_STORE_TOTAL: "TotalStorage", P_STORE_FREE: "FreeStorage"}
PRIMARY_LOADER_PROPS = (P_VID, P_PID, P_MODE, P_BL)     # evidenced in the kit's primary-loader runs
SECONDARY_LOADER_PROPS = (P_VID, P_PID, P_MODE)         # the only GETs evidenced on the secondary loader

BUF = 0x01             # buffer index used for both the log and the firmware file
LOG_RESOURCE = 0x27    # hex 0x27: the hub's ~4 KB start-up log ring
FW_FILE = 0x03         # application image file (never 0x04 = bootloader)

MODE_SELF, MODE_HOST, MODE_PRIMARY, MODE_SECONDARY = 1, 2, 3, 9

STATUS_NAME = {0: "Success", 1: "InvalidArgument", 2: "EndOfData", 3: "InvalidState", 4: "CommandNotSupported",
               5: "PropertyNotSupported", 6: "InvalidDeviceAddress", 7: "HardwareError", 0x0A: "InvalidFirmwareFile"}

FIRST_CHUNK = LDR_OUT - 9    # 120 image bytes in WRITE_BEGIN
CHUNK = LDR_OUT - 5          # 124 image bytes per WRITE


class Abort(RuntimeError):
    """Stop now.  The message is shown to the user."""


# ------------------------------------------------------------------------------------------------ CRC
_TABLE = []


def crc32_mpeg2(data: bytes, skip_meta: bool = False) -> int:
    """CRC-32/MPEG-2: init FFFFFFFF, poly 04C11DB7, not reflected, no final xor.  skip_meta drops bytes [0x200,0x204)."""
    if not _TABLE:
        for n in range(256):
            c = n << 24
            for _ in range(8):
                c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
            _TABLE.append(c)
    c = 0xFFFFFFFF
    t = _TABLE
    if skip_meta:
        data = bytes(data[:0x200]) + bytes(data[0x204:])
    for v in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ t[((c >> 24) ^ v) & 0xFF]
    return c


# ------------------------------------------------------------------------------------------------ frames
def build_frame(cmd: int, args: bytes, out_len: int) -> bytes:
    """[00 report id][00][01 device][cmd][args...] zero padded to the mode's exact report length."""
    if out_len not in (APP_OUT, LDR_OUT):
        raise Abort(f"unknown report length {out_len}")
    body = bytes([0x00, 0x00, DEV, cmd & 0xFF]) + bytes(args)
    if len(body) > out_len:
        raise Abort(f"report overflow: {len(body)} > {out_len}")
    return body + bytes(out_len - len(body))


def set_mode_args(mode: int) -> bytes:
    """SET OperatingMode: [03 00 mode 00 00]."""
    return bytes([P_MODE, 0x00, mode & 0xFF, 0x00, 0x00])


def apply_args(transport_crc: int) -> bytes:
    """APPLY_FIRMWARE_EXTENDED 16 [00 01 03 00 01 01 crc32 LE] (never varied by the kit, primary or secondary)."""
    return bytes([0x00, 0x01, FW_FILE, 0x00, 0x01, 0x01]) + struct.pack("<I", transport_crc)


def fmt_ver(b: bytes) -> str:
    b = bytes(b)
    return f"{b[0]}.{b[1]}.{b[2] | (b[3] << 8)}" if len(b) >= 4 else "?"


def ver_bytes(s: str) -> bytes:
    a, b, c = (int(x) for x in s.split("."))
    return bytes([a, b, c & 0xFF, c >> 8])


def hx(b: bytes, n: Optional[int] = None) -> str:
    b = bytes(b) if n is None else bytes(b)[:n]
    return "-".join(f"{x:02X}" for x in b)


def trim(b: bytes) -> Tuple[bytes, int]:
    """(frame without trailing zeros, original length) for compact frame logs."""
    b = bytes(b)
    return b.rstrip(b"\x00"), len(b)


# ------------------------------------------------------------------------------------------------ allow-list
class Policy:
    """What one step may send.  Every outgoing frame is checked here before it reaches USB.

    app_set_modes: SET OperatingMode values allowed in the application (e.g. (3,) to enter the primary loader).
    reset:         RESET_DEFAULTS 0F with NO arguments allowed (application only).
    loader:        None = no loader access; 'primary' / 'secondary' = which loader this step may talk to.
    flash:         (transport_crc, image_len) the loader may write and APPLY; None = loader GETs only.
    Never allowed anywhere: OPEN of any file other than 0x27 (app, read) or 0x03 (loader, write); any SET other than
    OperatingMode; loader SET/RESET; APPLY with another CRC; anything not listed."""

    def __init__(self, name: str, app_set_modes=(), reset: bool = False, loader: Optional[str] = None,
                 flash: Optional[Tuple[int, int]] = None):
        if flash is not None and loader not in ("primary", "secondary"):
            raise Abort("a flash policy needs a loader")
        self.name, self.app_set_modes, self.reset = name, tuple(app_set_modes), reset
        self.loader, self.flash = loader, flash

    def allows(self, in_loader: bool, cmd: int, args: bytes) -> bool:
        args = bytes(args)
        if not in_loader:
            if cmd == GET:
                return len(args) == 2 and struct.unpack("<H", args)[0] in READ_PROPS
            if cmd == UNBIND:
                return args == bytes([1, BUF])
            if cmd == OPEN:
                return args == bytes([BUF, LOG_RESOURCE, 0x00])       # ONLY the log ring
            if cmd == READ_BUF:
                return args == bytes([BUF])
            if cmd == SET:
                return (len(args) == 5 and args[:2] == bytes([P_MODE, 0]) and args[2] in self.app_set_modes
                        and args[3:] == b"\0\0")
            if cmd == RESET:
                return self.reset and args == b""
            return False
        if self.loader is None:
            return False
        if cmd == GET:
            props = PRIMARY_LOADER_PROPS if self.loader == "primary" else SECONDARY_LOADER_PROPS
            return len(args) == 2 and struct.unpack("<H", args)[0] in props
        if self.flash is None:
            return False
        crc, length = self.flash
        if cmd == OPEN:
            return args == bytes([BUF, FW_FILE, 0x00])
        if cmd == CHECK:
            return args == bytes([BUF])
        if cmd == WRITE_BEGIN:
            return len(args) == 5 + FIRST_CHUNK and args[0] == BUF and struct.unpack_from("<I", args, 1)[0] == length
        if cmd == WRITE:
            return 2 <= len(args) <= 1 + CHUNK and args[0] == BUF
        if cmd == UNBIND:
            return args == bytes([1, BUF])
        if cmd == APPLY:
            return args == apply_args(crc)
        return False


# ------------------------------------------------------------------------------------------------ hub log
def last_boot(log: str) -> str:
    i = log.rfind("Start watchdog task")
    return log[i:] if i >= 0 else log


def classify(log: str) -> str:
    """Verdict on the MOST RECENT boot in the ring."""
    b = last_boot(log)
    if "FAULT" in b:
        return "FAULT_-18" if ("reason -18" in b or "FAILED_TO_READ_EXPECTED_DEVICES" in b) else "OTHER_FAULT"
    if "POWER_UP to SELF_OPERATION" in b:
        return "SELF_OPERATION"
    if "ILLEGAL_STATE" in b:
        return "RING_OVERWRITTEN_-122"
    return "INCONCLUSIVE"


def detected_devices(log: str) -> Optional[int]:
    """N from 'Detected N devices' in the most recent boot, or None when the line is absent."""
    b = last_boot(log)
    i = b.rfind("Detected ")
    if i < 0:
        return None
    parts = b[i + 9:].split()
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].startswith("device"):
        return int(parts[0])
    return None


def hardware_revision(log: str) -> Optional[int]:
    key = "Hardware revision detected:"
    i = log.rfind(key)
    if i < 0:
        return None
    tail = log[i + len(key):].split()
    return int(tail[0]) if tail and tail[0].isdigit() else None
