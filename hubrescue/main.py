"""Command line: `LINK-Hub-Rescue.exe [--simulate [SCENARIO]] [--self-test] [--data-dir DIR] [--version]`."""
from __future__ import annotations

import argparse
import os
import sys
import time

from . import __version__
from . import engine as E
from .link import Log


def default_data_dir() -> str:
    """'LINK-Hub-Rescue-data' next to the program (user-visible); %LOCALAPPDATA% if that folder is not writable."""
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "LINK-Hub-Rescue-data")
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".write-test")
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
        return d
    except OSError:
        alt = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "LINK Hub Rescue")
        os.makedirs(alt, exist_ok=True)
        return alt


def make_ctx_factory(data_dir: str, simulate: str = None, speed: float = 0.02):
    def make(sink, progress):
        os.makedirs(os.path.join(data_dir, "logs"), exist_ok=True)
        log = Log(os.path.join(data_dir, "logs", time.strftime("session-%Y%m%d-%H%M%S.log")), sink)
        if simulate:
            from .simulator import scenario
            return E.Ctx(scenario(simulate), log, data_dir, sleep=lambda s: time.sleep(s * speed), progress=progress)
        if os.name != "nt":
            raise SystemExit("Real hubs are supported on Windows only. Use --simulate to try the program.")
        from . import winhid
        return E.Ctx(winhid.WinBus(), log, data_dir, rivals=winhid.rivals,
                     exclusive=lambda: winhid.corsair_mutex(log), progress=progress)
    return make


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="LINK-Hub-Rescue", description="Repairs the iCUE LINK System Hub start-up fault -18.")
    ap.add_argument("--simulate", nargs="?", const="fault18", metavar="SCENARIO",
                    help="use simulated hubs (no USB). Scenarios: see hubrescue/simulator.py")
    ap.add_argument("--self-test", action="store_true", help="run the offline self-test and exit")
    ap.add_argument("--fetch-firmware", action="store_true",
                    help="download Corsair's official firmware for both layouts, verify it and exit (checks the download works)")
    ap.add_argument("--data-dir", help="folder for logs, firmware cache and the journal")
    ap.add_argument("--version", action="version", version=f"LINK Hub Rescue {__version__}")
    a = ap.parse_args(argv)
    data_dir = a.data_dir or default_data_dir()
    if a.fetch_firmware:
        from . import firmware as F
        lines, ok = [], True
        os.makedirs(os.path.join(data_dir, "firmware"), exist_ok=True)
        for lay in F.LAYOUTS.values():
            try:
                stock = F.download(lay)
                F.build_images(lay, stock)
                lines.append(f"PASS   {lay.entry}: downloaded from Corsair, official SHA-512 verified, repair image rebuilt ({len(stock)} bytes)")
            except Exception as e:
                ok = False
                lines.append(f"FAIL   {lay.entry}: {type(e).__name__}: {e}")
        text = "\n".join(lines)
        with open(os.path.join(data_dir, "fetch-firmware.txt"), "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        if sys.stdout:
            print(text)
        return 0 if ok else 1
    if a.self_test:
        from . import selftest
        lines = []
        ok = selftest.run(os.path.join(data_dir, "firmware"), out=lines.append)
        text = "\n".join(lines)
        with open(os.path.join(data_dir, "self-test.txt"), "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        if sys.stdout:
            print(text)
        return 0 if ok else 1
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    import tkinter as tk
    from .gui import App
    root = tk.Tk()
    App(root, make_ctx_factory(data_dir, a.simulate), data_dir, simulated=bool(a.simulate))
    root.mainloop()
    return 0
