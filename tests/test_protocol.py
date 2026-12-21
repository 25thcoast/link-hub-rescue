"""Frame bytes, CRC, allow-list and log classification (no firmware needed)."""
import struct

import pytest

from hubrescue import firmware as F
from hubrescue import protocol as P


def cap(s):
    return bytes(int(x, 16) for x in s.split("-"))


def test_app_frames_match_kit_captures():
    # azurionte kit evidence/Arranque-oficial-tras-restablecimiento.txt (application, 513-byte writes)
    for out, (cmd, args) in {"02-13-00": (P.GET, b"\x13\x00"), "02-03-00": (P.GET, b"\x03\x00"),
                             "05-01-01": (P.UNBIND, b"\x01\x01"), "0D-01-27": (P.OPEN, b"\x01\x27"),
                             "08-01": (P.READ_BUF, b"\x01")}.items():
        f = P.build_frame(cmd, args, P.APP_OUT)
        assert len(f) == 513 and f[:3] == b"\x00\x00\x01"
        assert f[3:3 + len(cap(out))] == cap(out) and not any(f[3 + len(cap(out)):])
    for m in (1, 2, 3, 9):                       # kit CorsairHubModeSwitch.cs: Xfer(h,caps,1,3,target)
        assert P.build_frame(P.SET, P.set_mode_args(m), 513)[:9] == bytes([0, 0, 1, 1, 3, 0, m, 0, 0])
    assert P.build_frame(P.RESET, b"", 513) == bytes([0, 0, 1, 0x0F]) + bytes(509)   # kit CorsairHubReset.cs


def test_loader_frames_and_overflow():
    f = P.build_frame(P.GET, b"\x03\x00", P.LDR_OUT)
    assert len(f) == 129 and f[:6] == bytes([0, 0, 1, 2, 3, 0])
    with pytest.raises(P.Abort):
        P.build_frame(P.WRITE, b"\x01" + bytes(125), P.LDR_OUT)
    with pytest.raises(P.Abort):
        P.build_frame(P.GET, b"", 64)


def test_apply_args_and_crc():
    assert P.crc32_mpeg2(b"123456789") == 0x0376E6E7
    assert P.apply_args(0x3A1A3CA5) == bytes.fromhex("000103000101A53C1A3A")
    assert P.apply_args(0x83B8A99F) == bytes.fromhex("0001030001019FA9B883")
    assert P.apply_args(0x57C004CA) == bytes.fromhex("000103000101CA04C057")


STATE_CHANGES = [(P.SET, P.set_mode_args(3)), (P.SET, P.set_mode_args(9)), (P.SET, P.set_mode_args(2)),
                 (P.SET, P.set_mode_args(8)), (P.RESET, b""), (P.RESET, b"\x02\x00\x00"), (P.OPEN, b"\x01\x03\x00"),
                 (P.OPEN, b"\x01\x04\x00"), (P.OPEN, b"\x01\x36\x00"), (P.WRITE_BEGIN, b"\x01"), (P.WRITE, b"\x01\x00"),
                 (P.APPLY, bytes(10)), (0x0B, b""), (0x0C, b""), (0x10, b"\x01"), (0x1A, b"\x01"),
                 (P.GET, b"\x99\x00"), (P.UNBIND, b"\x01\x00")]


def test_read_only_policy_blocks_every_state_change():
    p = P.Policy("stage0")
    for cmd, a in [(P.GET, b"\x13\x00"), (P.GET, b"\x0a\x01"), (P.UNBIND, b"\x01\x01"), (P.OPEN, b"\x01\x27\x00"),
                   (P.READ_BUF, b"\x01")]:
        assert p.allows(False, cmd, a)
    for cmd, a in STATE_CHANGES:
        assert not p.allows(False, cmd, a), (cmd, a)
        assert not p.allows(True, cmd, a), (cmd, a)


def test_loader_policy_pins_crc_length_and_file():
    for lay in (F.LEGACY, F.MODERN):
        p = P.Policy("x", loader=lay.loader, flash=(lay.stock_tcrc, lay.size))
        assert p.allows(True, P.APPLY, P.apply_args(lay.stock_tcrc))
        assert not p.allows(True, P.APPLY, P.apply_args(lay.fix_tcrc))
        assert p.allows(True, P.WRITE_BEGIN, b"\x01" + struct.pack("<I", lay.size) + bytes(120))
        assert not p.allows(True, P.WRITE_BEGIN, b"\x01" + struct.pack("<I", lay.size + 4) + bytes(120))
        assert not p.allows(True, P.OPEN, b"\x01\x04\x00")          # bootloader file: never
        assert not p.allows(True, P.OPEN, b"\x01\x27\x00")
        assert not p.allows(True, P.SET, P.set_mode_args(1)) and not p.allows(True, P.RESET, b"")
        assert not p.allows(False, P.WRITE, b"\x01\x00")              # loader writes never in app mode
    sec = P.Policy("s", loader="secondary")
    assert sec.allows(True, P.GET, b"\x03\x00") and not sec.allows(True, P.GET, b"\x14\x00")
    assert not sec.allows(True, P.OPEN, b"\x01\x03\x00")              # identify-only: no OPEN in a loader
    with pytest.raises(P.Abort):
        P.Policy("bad", flash=(1, 2))


FAULT = ("00:00:00.011 - I - Start watchdog task\n00:00:00.027 - I - Hardware revision detected: 1\n"
         "00:00:04.370 - E - State FAULT entered, reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)\n")
OK = ("00:00:00.011 - I - Start watchdog task\n00:00:06.306 - I - Detected 4 devices:\n00:00:06.306 - I - 1 13 14 15 \n"
      "00:00:06.351 - I - State POWER_UP to SELF_OPERATION\n")
AUTHOR = ("00:00:00.011 - I - Start watchdog task\n00:00:00.536 - I - State INCEPTION to POWER_UP\n"
          "00:00:15.132 - E - State FAULT entered, reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)\n"
          "00:00:59.414 - W - Command HOST_CONTROLLED failed, reason -122 (ILLEGAL_STATE)\n")


def test_classify_real_logs():
    assert P.classify(FAULT) == "FAULT_-18" and P.hardware_revision(FAULT) == 1
    assert P.classify(AUTHOR) == "FAULT_-18" and P.hardware_revision(AUTHOR) is None   # author's hub, 2026-12-20
    assert P.classify(OK) == "SELF_OPERATION" and P.detected_devices(OK) == 4
    assert P.classify(FAULT + OK) == "SELF_OPERATION"                # only the most recent boot counts
    assert P.classify(OK + FAULT) == "FAULT_-18"
    assert P.classify("Command HOST_CONTROLLED failed, reason -122 (ILLEGAL_STATE)") == "RING_OVERWRITTEN_-122"
    assert P.classify("garbage") == "INCONCLUSIVE"
    assert P.classify(FAULT.replace("reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)", "reason -7")) == "OTHER_FAULT"
    assert P.detected_devices(FAULT) is None
    assert P.detected_devices(OK.replace("4 devices", "0 devices")) == 0


def test_rival_patterns():
    from hubrescue.winhid import rivals_from
    names = ["explorer.exe", "iCUE.exe", "CorsairService.exe", "SignalRgb.exe", "OpenRGB.exe", "HWiNFO64.exe",
             "FanControl.exe", "Prism.exe", "NexusAgent.exe", "ArmouryCrate.Service.exe", "LightingService.exe",
             "LINK-Hub-Rescue.exe"]
    r = rivals_from(names)
    assert "explorer.exe" not in r and "LINK-Hub-Rescue.exe" not in r and len(r) == 10
