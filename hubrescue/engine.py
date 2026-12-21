"""Diagnosis (stage 0, read-only) and the guided repair (stages 1-4) for one selected hub.

Old layout (3.x, primary loader only):  SET mode 3 -> primary loader -> azurionte's patched 3.4.587 -> boot check ->
    host mode 2 + RESET_TO_DEFAULTS 0F (no args) + mode 1 -> SET mode 3 -> official 3.4.587 -> boot + host-mode check.
New layout (4.x, secondary loader):     SET mode 9 -> secondary loader -> fail-safe 4.1.656 -> boot check ->
    host mode 2 + 0F + mode 1 -> SET mode 9 -> official 4.1.656 -> boot + host-mode check.
Neither loader is ever written: loaders may only OPEN file 0x03 (the application) and APPLY a pinned CRC.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import time
from typing import Callable, Dict, List, Optional

from . import firmware as F
from . import protocol as P
from .link import Link, Log, identify_loader, read_app_props, read_log
from .protocol import Abort

SAFE_TEXT = "Flashing firmware can permanently damage a hub. Use at your own risk. Not affiliated with Corsair."

REPAIRABLE, HEALTHY, OTHER, INCONCLUSIVE, UNSUPPORTED = "REPAIRABLE", "HEALTHY", "OTHER_PROBLEM", "INCONCLUSIVE", "UNSUPPORTED"
IN_PRIMARY, IN_SECONDARY, NOT_DIAGNOSED = "IN_PRIMARY_LOADER", "IN_SECONDARY_LOADER", "NOT_DIAGNOSED"

VERDICT_TEXT = {
    REPAIRABLE: "FAULT -18: repairable",
    HEALTHY: "healthy (starts up normally)",
    OTHER: "other problem: not repairable here",
    INCONCLUSIVE: "inconclusive: cold-start and diagnose again",
    UNSUPPORTED: "unsupported hub/firmware",
    IN_PRIMARY: "in its loader (primary)",
    IN_SECONDARY: "in its loader (secondary)",
    NOT_DIAGNOSED: "not diagnosed yet",
}

LEGACY_APPS = (bytes([3, 2, 59, 2]), bytes([3, 4, 75, 2]))     # 3.2.571 (author's hub), 3.4.587 (azurionte, PFalko)
MODERN_APP = P.ver_bytes("4.1.656")
SECONDARY_OK = P.ver_bytes("1.2.27")
PRIMARY_OK = bytes([0, 3, 12, 0])

STEPS = ["Enter loader", "Write repair firmware", "Check start-up", "Factory reset",
         "Enter loader again", "Write official firmware", "Final check"]


class Refused(Abort):
    """The hub declined a request before anything was written."""


class FlashFailed(Abort):
    """A flash stopped part-way: the hub is in its loader with the application slot erased or partial."""


class Ctx:
    """Everything the engine needs; the simulator and the tests inject their own bus / sleep / rivals."""

    def __init__(self, bus, log: Log, data_dir: str, sleep: Callable[[float], None] = time.sleep,
                 rivals: Callable[[], list] = lambda: [], exclusive=contextlib.nullcontext,
                 progress: Callable[[int, str, float], None] = lambda i, s, f: None):
        self.bus, self.log, self.data_dir, self.sleep, self.rivals = bus, log, data_dir, sleep, rivals
        self.exclusive, self.progress = exclusive, progress
        self.writes_started = False

    # ---------------------------------------------------------------- guards
    def guard(self) -> None:
        """Before the first write any rival aborts.  Once writing started, stopping half-way is worse than finishing,
        so a rival is only logged (same rule as the PFalko flasher and the author's scripts)."""
        r = self.rivals()
        if r and not self.writes_started:
            raise Abort("close these programs first: " + ", ".join(r))
        if r:
            self.log("WARNING: a hub program appeared mid-repair (continuing): " + ", ".join(r))

    def find(self) -> List[dict]:
        return self.bus.find()

    def only(self, loader: bool, serial: Optional[str]) -> dict:
        c = self.find()
        if len(c) != 1:
            raise Abort(f"expected exactly one LINK System Hub on USB, found {len(c)}. Unplug the USB lead of every "
                        "other LINK hub (keep its SATA power) so the selected hub cannot be confused with another.")
        d = c[0]
        want = P.LDR_OUT if loader else P.APP_OUT
        if d["out"] != want or d["in"] != want:
            raise Abort(f"hub reports {d['out']}-byte reports, expected {want} "
                        f"({'loader' if loader else 'application'})")
        if serial is not None and not loader and d["serial"].lower() != serial.lower():
            raise Abort("the hub on USB is not the one you selected (serial differs). Nothing was sent.")
        return d

    def open(self, d: dict, loader: bool, policy: P.Policy) -> Link:
        self.guard()
        return Link(self.bus.open(d["path"]), loader, policy, self.log, self.guard)

    def wait_for(self, loader: bool, seconds: float) -> dict:
        want = P.LDR_OUT if loader else P.APP_OUT
        left, last = seconds, "none"
        while left > 0:
            self.sleep(0.5)
            left -= 0.5
            try:
                c = self.find()
            except Exception as e:                       # enumeration can fail mid re-enumeration
                last = f"enumeration error {e}"
                continue
            last = ",".join(str(d["out"]) for d in c) or "none"
            if len(c) == 1 and c[0]["out"] == want:
                self.sleep(1.0)
                left -= 1.0
                try:
                    return self.only(loader, None)
                except Abort as e:
                    last = f"unstable ({e})"
        raise Abort(f"hub did not come back with {want}-byte reports within {seconds:.0f} s (saw: {last})")

    # ---------------------------------------------------------------- journal (survives a crash / restart)
    def journal_path(self) -> str:
        return os.path.join(self.data_dir, "journal.json")

    def journal(self, **data) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        data["utc"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
        with open(self.journal_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)

    def read_journal(self) -> Optional[dict]:
        try:
            with open(self.journal_path(), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None


# -------------------------------------------------------------------------------------------- stage 0
def _loader_identify(ctx: Ctx, d: dict) -> dict:
    link = ctx.open(d, True, P.Policy("identify-loader", loader="secondary"))     # VID/PID/mode only
    try:
        mode = link.get(P.P_MODE)[5]
        if mode == P.MODE_PRIMARY:
            link.policy = P.Policy("identify-loader", loader="primary")
            info = identify_loader(link, "primary")
            return {"verdict": IN_PRIMARY, "mode": mode, "bl": info.get("bl", "?")}
        if mode == P.MODE_SECONDARY:
            identify_loader(link, "secondary")
            return {"verdict": IN_SECONDARY, "mode": mode}
        return {"verdict": OTHER, "mode": mode, "reason": f"loader reports unknown mode {mode}"}
    finally:
        link.close()


def assess(props: Dict[str, tuple]) -> dict:
    """Layout and support decision from the stage-0 properties alone (before the log)."""
    st = {k: v[0] for k, v in props.items()}
    val = {k: v[1] for k, v in props.items()}
    out = {"app": P.fmt_ver(val["AppVersion"]),
           "bl": P.fmt_ver(val["PrimaryBootloaderVersion"]) if st["PrimaryBootloaderVersion"] == 0 else "?",
           "secondary": P.fmt_ver(val["SecondaryBootloaderVersion"]) if st["SecondaryBootloaderVersion"] == 0 else "none",
           "mode": val["OperatingMode"][0], "layout": None, "reason": ""}
    if val["VID"][:2] != b"\x1c\x1b" or val["PID"][:2] != b"\x3f\x0c":
        out["reason"], out["other"] = "identity is not 1B1C:0C3F", True
    elif st["PrimaryBootloaderVersion"] != 0 or val["PrimaryBootloaderVersion"] != PRIMARY_OK:
        out["reason"] = f"primary loader {out['bl']}: the method is only known for 0.3.12"
    elif st["SecondaryBootloaderVersion"] != 0:
        if val["AppVersion"] in LEGACY_APPS:
            out["layout"] = F.LEGACY.key
        else:
            out["reason"] = f"application {out['app']} without a secondary loader: only 3.2.571 / 3.4.587 are supported"
    elif val["SecondaryBootloaderVersion"] != SECONDARY_OK:
        out["reason"] = f"secondary loader {out['secondary']}: only 1.2.27 is supported"
    elif val["AppVersion"] != MODERN_APP:
        out["reason"] = f"application {out['app']} with a secondary loader: only 4.1.656 is supported"
    else:
        out["layout"] = F.MODERN.key
    if out["layout"] and out["mode"] not in (P.MODE_SELF, P.MODE_HOST):
        out["layout"], out["reason"], out["other"] = None, f"unexpected operating mode {out['mode']}", True
    return out


def diagnose(ctx: Ctx, serial: Optional[str], d: Optional[dict] = None) -> dict:
    """Stage 0, READ-ONLY: GETs + the start-up log ring.  `d` picks the interface (several hubs may be connected)."""
    if d is None:
        matches = [x for x in ctx.find() if serial is not None and x["serial"].lower() == serial.lower()]
        if len(matches) != 1:
            raise Abort("the selected hub is no longer on USB (or its serial changed). Refresh the list.")
        d = matches[0]
    ctx.log(f"DIAGNOSE serial={d['serial'] or '?'} reports={d['out']}")
    if d["out"] == P.LDR_OUT:
        res = _loader_identify(ctx, d)
        res.update(serial=d["serial"], log="", layout=None)
        ctx.log(f"hub is in a loader: {VERDICT_TEXT[res['verdict']]}")
        return res
    link = ctx.open(d, False, P.Policy("stage0-read-only"))
    try:
        props = read_app_props(link)
        log = read_log(link)
        mode_after = link.get(P.P_MODE)[5]
    finally:
        link.close()
    res = assess(props)
    res.update(serial=d["serial"], log=log, log_verdict=P.classify(log), hw=P.hardware_revision(log),
               props={k: (s, v.hex()) for k, (s, v) in props.items()})
    if mode_after != res["mode"]:
        res["layout"], res["other"] = None, True
        res["reason"] = "operating mode changed during the read (another program?)"
    lv = res["log_verdict"]
    if not res["layout"]:
        res["verdict"] = OTHER if res.get("other") else UNSUPPORTED
    elif res["hw"] not in (1, None):
        res["verdict"], res["reason"] = UNSUPPORTED, f"hardware revision {res['hw']}: only revision 1 is known"
    elif lv == "FAULT_-18":
        res["verdict"] = REPAIRABLE
    elif lv == "SELF_OPERATION":
        res["verdict"], res["reason"] = HEALTHY, "the hub starts up normally; there is nothing for this program to fix"
    elif lv == "OTHER_FAULT":
        res["verdict"], res["reason"] = OTHER, "a different fault (not -18): this program does not fix that"
    else:
        res["verdict"], res["reason"] = INCONCLUSIVE, ("the start-up lines were overwritten. Switch the PSU off for 10 s, "
                                                       "start the PC with no Corsair/RGB software, diagnose within 3 min")
    ctx.log(f"VERDICT {res['verdict']}: app {res['app']} primary {res['bl']} secondary {res['secondary']} "
            f"mode {res['mode']} log {lv} {res['reason']}")
    return res


# -------------------------------------------------------------------------------------------- stages 1-4
def enter_loader(ctx: Ctx, lay: F.Layout, serial: str, version: Optional[bytes]) -> None:
    d = ctx.only(False, serial)
    link = ctx.open(d, False, P.Policy("enter-loader", app_set_modes=(lay.enter_mode,)))
    try:
        app = link.get(P.P_APP)[5:9]
        sec = link.get(P.P_SECONDARY, ok=tuple(range(256)))
        if version is not None and bytes(app) != version:
            raise Abort(f"application is {P.fmt_ver(app)}, expected {P.fmt_ver(version)}")
        if (sec[4] == 0) != (lay is F.MODERN):
            raise Abort("bootloader layout changed since the diagnosis; stopping")
        ctx.writes_started = True
        ctx.log(f"SET OperatingMode={lay.enter_mode} (enter {lay.loader} loader)")
        try:
            link.set_mode(lay.enter_mode)
        except Abort as e:
            if "status" in str(e) and version is None:
                raise Refused(f"the hub refused to enter its loader ({e}). Nothing was written. "
                              "The USB repair route is closed for this hub: contact Corsair.")
            if "status" in str(e):
                raise Abort(f"the hub refused to enter its loader for the final step ({e}). It is still running the "
                            "temporary repair firmware, which keeps working. Do not retry blindly: click "
                            "'Save report' and send it to the maintainer.")
            ctx.log(f"SET reply anomaly ({e}); re-enumeration decides")
        except OSError as e:
            ctx.log(f"SET I/O error ({e}); re-enumeration decides")
    finally:
        link.close()
    d = ctx.wait_for(True, 20)
    link = ctx.open(d, True, P.Policy("loader-identify", loader=lay.loader))
    try:
        identify_loader(link, lay.loader)
    finally:
        link.close()
    ctx.log(f"hub is in its {lay.loader} loader")


def flash(ctx: Ctx, lay: F.Layout, image: bytes, crc: int, step: int) -> None:
    """From the loader: OPEN 0D[1,03,00] -> CHECK 09[1] -> WRITE_BEGIN 06 -> WRITE 07 x N -> UNBIND 05[1,1] ->
    APPLY 16[00 01 03 00 01 01 crc LE].  Then waits for the application to come back."""
    packets, a_args = F.flash_packets(image, crc)
    d = ctx.only(True, None)
    link = ctx.open(d, True, P.Policy(f"flash-{crc:08X}", loader=lay.loader, flash=(crc, len(image))))
    bound = False
    try:
        identify_loader(link, lay.loader)
        ctx.writes_started = True
        ctx.log(f"writing {len(image)} bytes in {len(packets)} packets (CRC {crc:08X})")
        bound = True                     # opening the firmware file may already erase the application slot
        link.xfer(P.OPEN, bytes([P.BUF, P.FW_FILE, 0x00]))
        link.xfer(P.CHECK, bytes([P.BUF]))
        link.xfer(*packets[0], timeout_ms=5000)
        ctx.sleep(1.0)
        for n, (cmd, args) in enumerate(packets[1:], start=2):
            link.xfer(cmd, args, timeout_ms=5000, quiet=True)
            if n % 50 == 0 or n == len(packets):
                ctx.progress(step, STEPS[step], n / len(packets))
        link.xfer(P.UNBIND, bytes([1, P.BUF]))
        bound = False
        ctx.sleep(0.5)
        try:
            link.xfer(P.APPLY, a_args, timeout_ms=8000, reply_optional=True)
        except Abort as e:
            if "status" in str(e):
                raise                    # explicit rejection (e.g. 0A InvalidFirmwareFile): hub stays in the loader
            ctx.log(f"APPLY reply anomaly ({e}); re-enumeration decides")
        except OSError as e:
            ctx.log(f"APPLY I/O error ({e}); re-enumeration decides")
        ctx.log("APPLY sent; waiting for the hub to restart")
    except (Abort, OSError) as e:
        if bound:
            try:
                link.xfer(P.UNBIND, bytes([1, P.BUF]), ok=(0, 1, 3))
            except Exception as e2:
                ctx.log(f"unbind after failure: {e2}")
        raise FlashFailed(f"the firmware write stopped: {e}")
    finally:
        link.close()
    try:
        ctx.wait_for(False, 60)
    except Abort as e:
        raise FlashFailed(f"the hub did not restart into its application: {e}")


def boot_check(ctx: Ctx, lay: F.Layout, serial: str) -> dict:
    ctx.sleep(9.0)                       # start-up took ~6.3 s in the kit
    d = ctx.only(False, serial)
    link = ctx.open(d, False, P.Policy("boot-check"))
    try:
        app = bytes(link.get(P.P_APP)[5:9])
        log = read_log(link)
    finally:
        link.close()
    if app != P.ver_bytes(lay.version):
        raise Abort(f"after the write the hub reports application {P.fmt_ver(app)}, expected {lay.version}")
    res = {"verdict": P.classify(log), "devices": P.detected_devices(log)}
    ctx.log(f"start-up check: {res['verdict']}, devices detected: {res['devices']}")
    ctx.log("--- hub start-up log (last boot) ---\n" + P.last_boot(log) + "\n--- end ---", quiet=True)
    return res


def factory_reset(ctx: Ctx, serial: str) -> dict:
    policy = P.Policy("factory-reset", app_set_modes=(P.MODE_SELF, P.MODE_HOST), reset=True)
    res: dict = {"ok": False}
    link = ctx.open(ctx.only(False, serial), False, policy)
    try:
        rep = link.set_mode(P.MODE_HOST, ok=(0, 1, 3, 7))
        res["host_status"] = rep[4]
        if rep[4] != 0 or link.get(P.P_MODE)[5] != P.MODE_HOST:
            ctx.log("host mode refused: factory reset NOT sent")
            return res
        rep = link.xfer(P.RESET, b"", ok=(0, 1, 3, 4, 7), timeout_ms=8000)
        res["reset_status"] = rep[4]
        ctx.log(f"RESET_TO_DEFAULTS status {rep[4]:02X} ({P.STATUS_NAME.get(rep[4], '?')})")
    finally:
        link.close()
    ctx.sleep(2.0)
    link = ctx.open(ctx.only(False, serial), False, policy)   # fresh handle, as the kit did
    try:
        link.set_mode(P.MODE_SELF)
        res["mode_final"] = link.get(P.P_MODE)[5]
    finally:
        link.close()
    res["ok"] = res.get("reset_status") == 0 and res["mode_final"] == P.MODE_SELF
    return res


def host_test(ctx: Ctx, serial: str) -> bool:
    link = ctx.open(ctx.only(False, serial), False, P.Policy("host-test", app_set_modes=(P.MODE_SELF, P.MODE_HOST)))
    try:
        rep = link.set_mode(P.MODE_HOST, ok=(0, 1, 3, 7))
        ok = rep[4] == 0 and link.get(P.P_MODE)[5] == P.MODE_HOST
        if rep[4] == 0:
            ctx.sleep(0.5)
            link.set_mode(P.MODE_SELF)
        final = link.get(P.P_MODE)[5]
    finally:
        link.close()
    ctx.log(f"host-mode test: {'accepted' if ok else 'refused'}; final mode {final}")
    return ok and final == P.MODE_SELF


def _restore(ctx: Ctx, lay: F.Layout, images: dict, serial: Optional[str], res: dict, first: int) -> dict:
    ctx.progress(first, STEPS[first], 0.0)
    ctx.journal(serial=serial, layout=lay.key, step="writing official firmware")
    flash(ctx, lay, *images["stock"], step=first)
    if serial is None:
        serial = ctx.only(False, None)["serial"]
    ctx.progress(first + 1, STEPS[first + 1], 0.0)
    boot = boot_check(ctx, lay, serial)
    res["final_boot"] = boot["verdict"]
    res["host_ok"] = host_test(ctx, serial)
    res["ok"] = boot["verdict"] == "SELF_OPERATION" and res["host_ok"]
    res["outcome"] = "RECOVERED" if res["ok"] else "NOT_RECOVERED"
    ctx.journal(serial=serial, layout=lay.key, step="done", outcome=res["outcome"])
    ctx.progress(len(STEPS), "Done", 1.0)
    return res


def repair(ctx: Ctx, serial: str, layout_key: str, images: dict) -> dict:
    """The whole guided flow.  Raises Refused (nothing written), FlashFailed (hub in loader: use restore) or Abort."""
    lay = F.LAYOUTS[layout_key]
    with ctx.exclusive():
        d = ctx.only(False, serial)
        diag = diagnose(ctx, serial, d)
        if diag["verdict"] != REPAIRABLE or diag["layout"] != layout_key:
            raise Abort(f"fresh diagnosis does not allow a repair ({VERDICT_TEXT[diag['verdict']]}). Nothing was written.")
        res: dict = {"serial": serial, "layout": layout_key}
        ctx.progress(0, STEPS[0], 0.0)
        ctx.journal(serial=serial, layout=layout_key, step="entering loader")
        enter_loader(ctx, lay, serial, None)
        ctx.journal(serial=serial, layout=layout_key, step="writing repair firmware")
        ctx.progress(1, STEPS[1], 0.0)
        flash(ctx, lay, *images["fix"], step=1)
        ctx.journal(serial=serial, layout=layout_key, step="repair firmware written")
        ctx.progress(2, STEPS[2], 0.0)
        boot = boot_check(ctx, lay, serial)
        res["repair_boot"], res["devices"] = boot["verdict"], boot["devices"]
        ctx.progress(3, STEPS[3], 0.0)
        if boot["verdict"] != "SELF_OPERATION":
            ctx.log("the repair firmware did not start cleanly: skipping the reset, restoring official firmware")
        elif boot["devices"] == 0:
            ctx.log("NO LINK device was detected: the reset cannot rebuild the device list. Skipping the reset and "
                    "restoring official firmware. Attach at least one LINK fan or pump to this hub and try again.")
            res["no_devices"] = True
        else:
            res["reset"] = factory_reset(ctx, serial)
        ctx.journal(serial=serial, layout=layout_key, step="entering loader for official firmware")
        ctx.progress(4, STEPS[4], 0.0)
        enter_loader(ctx, lay, serial, P.ver_bytes(lay.version))
        return _restore(ctx, lay, images, serial, res, 5)


def restore_from_loader(ctx: Ctx, images_for: Callable[[str], dict]) -> dict:
    """'Restore official firmware now' for a hub stuck in its loader.  Secondary loader -> official 4.1.656.  Primary
    loader -> official 3.4.587 ONLY if this program's journal says it put an OLD-layout hub there (otherwise the hub's
    layout is unknown and writing at 0xC000 could replace a secondary loader: refused)."""
    with ctx.exclusive():
        d = ctx.only(True, None)
        info = _loader_identify(ctx, d)
        j = ctx.read_journal() or {}
        if info["verdict"] == IN_SECONDARY:
            lay = F.MODERN
        elif info["verdict"] == IN_PRIMARY and j.get("layout") == F.LEGACY.key and j.get("step") != "done":
            lay = F.LEGACY
        elif info["verdict"] == IN_PRIMARY:
            raise Abort("this hub is in its primary loader but this program did not put it there, so its layout is "
                        "unknown. Writing could replace its secondary bootloader. Refused: contact Corsair.")
        else:
            raise Abort(f"unexpected loader state ({info.get('reason', info['verdict'])}); nothing written")
        res = {"serial": j.get("serial"), "layout": lay.key, "restore_only": True}
        serial = j.get("serial") if (j.get("layout") == lay.key and j.get("step") != "done") else None
        return _restore(ctx, lay, images_for(lay.key), serial, res, 5)
