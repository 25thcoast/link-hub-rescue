"""--self-test: offline checks of the builders, the allow-list, the firmware pins and the full flow on simulated hubs.
Never touches USB."""
from __future__ import annotations

import os
import tempfile
from typing import Callable, List, Tuple

from . import engine as E
from . import firmware as F
from . import protocol as P
from .link import Log
from .simulator import scenario


def _sim_ctx(bus, d):
    return E.Ctx(bus, Log(None), d, sleep=lambda s: None)


def run(fw_dir: str, out: Callable[[str], None] = print) -> bool:
    results: List[Tuple[str, str]] = []

    def check(name, fn):
        try:
            r = fn()
            results.append((name, "SKIP" if r == "skip" else "PASS"))
        except Exception as e:
            results.append((name, f"FAIL {type(e).__name__}: {e}"))

    def crc():
        assert P.crc32_mpeg2(b"123456789") == 0x0376E6E7

    def frames():
        assert P.build_frame(P.GET, b"\x13\x00", P.APP_OUT)[:6] == bytes([0, 0, 1, 2, 0x13, 0])
        assert P.build_frame(P.RESET, b"", P.APP_OUT) == bytes([0, 0, 1, 0x0F]) + bytes(509)
        assert P.apply_args(0x3A1A3CA5) == bytes.fromhex("000103000101A53C1A3A")
        assert len(P.build_frame(P.GET, b"\x03\x00", P.LDR_OUT)) == 129

    def allowlist():
        p0 = P.Policy("stage0")
        for cmd, a in [(P.SET, P.set_mode_args(3)), (P.SET, P.set_mode_args(9)), (P.RESET, b""),
                       (P.OPEN, b"\x01\x03\x00"), (P.OPEN, b"\x01\x04\x00"), (P.WRITE, b"\x01\x00"), (P.APPLY, bytes(10))]:
            assert not p0.allows(False, cmd, a) and not p0.allows(True, cmd, a)
        pl = P.Policy("x", loader="secondary", flash=(F.MODERN.stock_tcrc, F.MODERN.size))
        assert pl.allows(True, P.APPLY, P.apply_args(F.MODERN.stock_tcrc))
        assert not pl.allows(True, P.APPLY, P.apply_args(F.MODERN.fix_tcrc))
        assert not pl.allows(True, P.OPEN, b"\x01\x04\x00")

    images = {}

    def pins(lay):
        def f():
            stock = F.load_cached(fw_dir, lay)
            if stock is None:
                return "skip"
            images[lay.key] = F.build_images(lay, stock)
        return f

    def flow(name, key):
        def f():
            if key not in images:
                return "skip"
            with tempfile.TemporaryDirectory() as d:
                bus = scenario(name)
                ctx = _sim_ctx(bus, d)
                res = E.repair(ctx, bus.hubs[0].serial, key, images[key])
                assert res["ok"] and bus.hubs[0].flashed == ["fix", "stock"]
        return f

    def refusal():
        with tempfile.TemporaryDirectory() as d:
            for name in ("other_fault", "healthy", "fw4_other"):
                bus = scenario(name)
                res = E.diagnose(_sim_ctx(bus, d), bus.hubs[0].serial)
                assert res["verdict"] != E.REPAIRABLE
                assert all(c in (P.GET, P.UNBIND, P.OPEN, P.READ_BUF) for _, c, _ in bus.hubs[0].sent)

    check("CRC-32/MPEG-2 check vector", crc)
    check("frame builders", frames)
    check("safety allow-list", allowlist)
    check("official 3.4.587 + repair image pins", pins(F.LEGACY))
    check("official 4.1.656 + repair image pins", pins(F.MODERN))
    check("simulated 3.x repair", flow("fault18", "3x"))
    check("simulated 4.x repair", flow("fault18_4x", "4x"))
    check("read-only diagnosis refuses other states", refusal)
    for n, r in results:
        out(f"{r:<6} {n}" if r in ("PASS", "SKIP") else f"{r}  <- {n}")
    ok = all(r in ("PASS", "SKIP") for _, r in results)
    out("SELF-TEST " + ("PASSED" if ok else "FAILED") +
        ("" if all(r == "PASS" for _, r in results) else " (SKIP = official firmware not downloaded yet)"))
    return ok


if __name__ == "__main__":
    run(os.path.join(os.getcwd(), "fw_cache_dev"))
