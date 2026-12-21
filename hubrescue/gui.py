"""LINK Hub Rescue: the single-window tkinter GUI.  All hub work runs on one worker thread; the GUI only reads a queue."""
from __future__ import annotations

import os
import platform
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Callable, Dict, Optional

from . import __version__
from . import engine as E
from . import firmware as F
from .protocol import Abort

PHRASES = {F.LEGACY.key: "REPAIR HUB", F.MODERN.key: "REPAIR 4.X HUB"}
RESTORE_PHRASE = "RESTORE FIRMWARE"
CHECKS = [
    "Prism, iCUE, SignalRGB, OpenRGB, HWiNFO, FanControl and every Corsair service are closed",
    "At least one LINK fan or pump is attached to THIS hub",
    "The PC is idle (no games, renders or heavy work) for the next few minutes",
    "The hub also has its SATA/Molex power connected",
    "I understand the risk: flashing firmware can permanently damage the hub",
]
COOLING_WARNING = ("While the hub writes firmware, the fans and pump on this hub may pause for about 20 seconds per write "
                   "(two writes). If this hub runs your CPU cooler's pump and fans, keep the PC idle.")

EXPLAIN = {
    E.REPAIRABLE: "This hub has the known start-up fault (-18, FAILED_TO_READ_EXPECTED_DEVICES). This program can try to "
                  "repair it. Read the checklist before you start.",
    E.HEALTHY: "This hub starts up normally. This program does not fix anything else; if it misbehaves, contact Corsair.",
    E.OTHER: "This hub has a different problem. This program does not fix that; contact Corsair. Nothing was written.",
    E.INCONCLUSIVE: "The hub's start-up record was overwritten. Shut down, switch the PSU off for 10 s, start the PC "
                    "WITHOUT iCUE/SignalRGB/OpenRGB, and diagnose again within 3 minutes. Nothing was written.",
    E.UNSUPPORTED: "This hub's firmware/bootloader combination is not one this program knows. It will not write "
                   "anything to it. Contact Corsair.",
    E.IN_PRIMARY: "The hub is waiting in its loader. If a repair was interrupted, do NOT power off: use 'Restore "
                  "official firmware now'.",
    E.IN_SECONDARY: "The hub is waiting in its loader. If a repair was interrupted, do NOT power off: use 'Restore "
                    "official firmware now'.",
    E.NOT_DIAGNOSED: "Not diagnosed yet. Click Diagnose (read-only: nothing is written).",
}


def confirmation_ok(checked, typed: str, phrase: str) -> bool:
    return len(checked) == len(CHECKS) and all(checked) and typed.strip() == phrase


class ConfirmDialog(tk.Toplevel):
    """Non-blocking: calls on_ok() only when every box is ticked and the phrase is typed exactly."""

    def __init__(self, master, title: str, intro: str, phrase: str, on_ok: Callable[[], None], checks=CHECKS):
        super().__init__(master)
        self.title(title)
        self.transient(master)
        self.phrase, self.on_ok = phrase, on_ok
        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=E.SAFE_TEXT, foreground="#b00020", wraplength=560, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(frm, text=intro, wraplength=560).pack(anchor="w", pady=(8, 4))
        ttk.Label(frm, text=COOLING_WARNING, wraplength=560).pack(anchor="w", pady=(0, 8))
        self.vars = []
        for c in checks:
            v = tk.BooleanVar(value=False)
            ttk.Checkbutton(frm, text=c, variable=v, command=self._update).pack(anchor="w")
            self.vars.append(v)
        ttk.Label(frm, text=f'Type  {phrase}  to continue:').pack(anchor="w", pady=(10, 2))
        self.entry = tk.StringVar()
        self.entry.trace_add("write", lambda *a: self._update())
        ttk.Entry(frm, textvariable=self.entry, width=30).pack(anchor="w")
        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(12, 0))
        self.ok_btn = ttk.Button(row, text="Start", command=self.ok, state="disabled")
        self.ok_btn.pack(side="right")
        ttk.Button(row, text="Cancel", command=self.destroy).pack(side="right", padx=6)

    def ready(self) -> bool:
        return confirmation_ok([v.get() for v in self.vars], self.entry.get(), self.phrase)

    def _update(self):
        self.ok_btn.configure(state="normal" if self.ready() else "disabled")

    def ok(self):
        if self.ready():
            self.destroy()
            self.on_ok()


class App:
    def __init__(self, root: tk.Tk, make_ctx: Callable[..., E.Ctx], data_dir: str, simulated: bool = False):
        self.root, self.make_ctx, self.data_dir, self.simulated = root, make_ctx, data_dir, simulated
        self.fw_dir = os.path.join(data_dir, "firmware")
        self.q: "queue.Queue" = queue.Queue()
        self.busy = False
        self.hubs: Dict[str, dict] = {}            # tree item id -> {"iface":..., "diag":...}
        self.last_result: Optional[dict] = None
        self.refreshes = 0
        self.ctx = make_ctx(self._emit_log, self._emit_progress)
        self.log = self.ctx.log
        self.log(f"LINK Hub Rescue {__version__} on {platform.platform()}{' [SIMULATED HUBS]' if simulated else ''}")
        self.log(f"log file: {self.log.path}")
        self._build()
        self.root.after(100, self._poll)
        self.refresh()

    # ------------------------------------------------------------------ layout
    def _build(self):
        r = self.root
        r.title("LINK Hub Rescue" + (" (simulation)" if self.simulated else ""))
        r.minsize(860, 640)
        top = ttk.Frame(r, padding=(12, 10))
        top.pack(fill="x")
        ttk.Label(top, text="LINK Hub Rescue", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Label(top, text="Finds Corsair iCUE LINK System Hubs and repairs the start-up fault -18 "
                            "(FAILED_TO_READ_EXPECTED_DEVICES).").pack(anchor="w")
        ttk.Label(top, text=E.SAFE_TEXT, foreground="#b00020").pack(anchor="w", pady=(4, 0))

        mid = ttk.Frame(r, padding=(12, 0))
        mid.pack(fill="x")
        cols = ("serial", "firmware", "loader", "mode", "verdict")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=4, selectmode="browse")
        for c, w in zip(cols, (240, 90, 140, 60, 300)):
            self.tree.heading(c, text=c.capitalize())
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_buttons())

        btns = ttk.Frame(r, padding=(12, 6))
        btns.pack(fill="x")
        self.b_refresh = ttk.Button(btns, text="Refresh", command=self.refresh)
        self.b_diag = ttk.Button(btns, text="Diagnose (read-only)", command=self.diagnose_selected)
        self.b_repair = ttk.Button(btns, text="Repair…", command=self.start_repair)
        self.b_restore = ttk.Button(btns, text="Restore official firmware now", command=self.start_restore)
        self.b_report = ttk.Button(btns, text="Save report…", command=self.save_report)
        for b in (self.b_refresh, self.b_diag, self.b_repair, self.b_restore):
            b.pack(side="left", padx=(0, 6))
        self.b_report.pack(side="right")

        fw = ttk.LabelFrame(r, text="Corsair firmware (downloaded from Corsair, checked by SHA-512)", padding=8)
        fw.pack(fill="x", padx=12, pady=4)
        self.fw_label = ttk.Label(fw, text="")
        self.fw_label.pack(side="left")
        ttk.Button(fw, text="I already downloaded the file…", command=self.pick_firmware).pack(side="right")
        self.b_download = ttk.Button(fw, text="Download from Corsair", command=self.download_firmware)
        self.b_download.pack(side="right", padx=6)

        self.explain = ttk.Label(r, text="", wraplength=820, padding=(12, 4))
        self.explain.pack(fill="x")
        pr = ttk.Frame(r, padding=(12, 2))
        pr.pack(fill="x")
        self.step_label = ttk.Label(pr, text="Idle")
        self.step_label.pack(anchor="w")
        self.bar = ttk.Progressbar(pr, maximum=len(E.STEPS), mode="determinate")
        self.bar.pack(fill="x")
        self.logbox = ScrolledText(r, height=14, state="disabled", font=("Consolas", 9))
        self.logbox.pack(fill="both", expand=True, padx=12, pady=(6, 12))
        self._fw_status()
        self._update_buttons()

    # ------------------------------------------------------------------ thread plumbing
    def _emit_log(self, msg: str):
        self.q.put(("log", msg))

    def _emit_progress(self, i: int, label: str, frac: float):
        self.q.put(("progress", (i, label, frac)))

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.logbox.configure(state="normal")
                    self.logbox.insert("end", val + "\n")
                    self.logbox.see("end")
                    self.logbox.configure(state="disabled")
                elif kind == "progress":
                    i, label, frac = val
                    self.bar["value"] = min(len(E.STEPS), i + frac)
                    self.step_label.configure(text=f"Step {min(i + 1, len(E.STEPS))}/{len(E.STEPS)}: {label}"
                                              if i < len(E.STEPS) else "Finished")
                elif kind == "done":
                    fn, result, err = val
                    self.busy = False
                    fn(result, err)
                    self._update_buttons()
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def run_task(self, name: str, work: Callable[[], object], done: Callable[[object, Optional[BaseException]], None]):
        if self.busy:
            return
        self.busy = True
        self._update_buttons()
        self.log(f"--- {name} ---")

        def body():
            try:
                res, err = work(), None
            except BaseException as e:          # reported to the user, never swallowed
                res, err = None, e
            self.q.put(("done", (done, res, err)))
        threading.Thread(target=body, name=name, daemon=True).start()

    # ------------------------------------------------------------------ state
    def selected(self) -> Optional[dict]:
        sel = self.tree.selection()
        return self.hubs.get(sel[0]) if sel else None

    def _update_buttons(self):
        h = self.selected()
        v = h["diag"]["verdict"] if h and h.get("diag") else E.NOT_DIAGNOSED
        idle = not self.busy
        self.b_refresh.configure(state="normal" if idle else "disabled")
        self.b_diag.configure(state="normal" if idle and h else "disabled")
        self.b_repair.configure(state="normal" if idle and v == E.REPAIRABLE else "disabled")
        self.b_restore.configure(state="normal" if idle and v in (E.IN_PRIMARY, E.IN_SECONDARY) else "disabled")
        self.b_download.configure(state="normal" if idle else "disabled")
        reason = h["diag"].get("reason") if h and h.get("diag") else ""
        text = EXPLAIN.get(v, "") + (f"\nDetails: {reason}" if reason and v != E.REPAIRABLE else "")
        if not h:
            text = "Select a hub in the list." if self.hubs else "No LINK System Hub found. Check its USB lead and click Refresh."
        self.explain.configure(text=text)

    def _fw_status(self):
        parts = []
        for lay in (F.LEGACY, F.MODERN):
            ok = F.load_cached(self.fw_dir, lay) is not None
            parts.append(f"{lay.version}: {'ready' if ok else 'not downloaded'}")
        self.fw_label.configure(text="Official images  " + "   ".join(parts) + f"   (folder: {self.fw_dir})")

    def images_for(self, key: str) -> dict:
        lay = F.LAYOUTS[key]
        stock = F.load_cached(self.fw_dir, lay)
        if stock is None:
            raise Abort(f"the official {lay.entry} is not in the firmware folder yet. Click 'Download from Corsair'.")
        return F.build_images(lay, stock)

    def _row(self, d: dict, diag: Optional[dict]) -> tuple:
        if not diag:
            return (d["serial"] or "(in loader)", "?", "?", "?", E.VERDICT_TEXT[E.NOT_DIAGNOSED])
        loader = diag.get("bl", "?") + (f" + {diag['secondary']}" if diag.get("secondary") not in (None, "none") else "")
        return (d["serial"] or "(in loader)", diag.get("app", "-"), loader, diag.get("mode", "?"),
                E.VERDICT_TEXT[diag["verdict"]])

    # ------------------------------------------------------------------ actions
    def refresh(self):
        def work():
            out = []
            with self.ctx.exclusive():
                for d in self.ctx.find():
                    try:
                        diag = E.diagnose(self.ctx, d["serial"] or None, d)
                    except Abort as e:
                        self.log(f"diagnosis of {d['serial'] or 'loader'} stopped: {e}")
                        diag = None
                    out.append((d, diag))
            return out

        def done(res, err):
            self.tree.delete(*self.tree.get_children())
            self.hubs.clear()
            self.refreshes += 1
            if err:
                self.log(f"STOPPED: {err}")
                return
            for d, diag in res:
                iid = self.tree.insert("", "end", values=self._row(d, diag))
                self.hubs[iid] = {"iface": d, "diag": diag}
            self.log(f"found {len(res)} LINK System Hub interface(s)")
            if len(res) == 1:
                self.tree.selection_set(self.tree.get_children()[0])
        self.run_task("Refresh", work, done)

    def diagnose_selected(self):
        h = self.selected()
        if not h:
            return
        serial = h["iface"]["serial"]
        iid = self.tree.selection()[0]

        def work():
            with self.ctx.exclusive():
                if serial:
                    return E.diagnose(self.ctx, serial)
                return E.diagnose(self.ctx, None, self.ctx.only(True, None))

        def done(res, err):
            if err:
                self.log(f"STOPPED: {err}")
                return
            h["diag"] = res
            self.tree.item(iid, values=self._row(h["iface"], res))
        self.run_task("Diagnose", work, done)

    def start_repair(self):
        h = self.selected()
        if not h or not h.get("diag") or h["diag"]["verdict"] != E.REPAIRABLE:
            return
        serial, layout = h["iface"]["serial"], h["diag"]["layout"]
        try:
            self.images_for(layout)
        except Abort as e:
            self.info("Firmware needed", str(e))
            return
        lay = F.LAYOUTS[layout]
        intro = (f"Hub {serial}: firmware {h['diag']['app']} ({lay.name}). The repair writes a temporary repair image "
                 f"built from Corsair's official {lay.version}, resets the hub's stored settings to factory defaults, "
                 f"then writes the official {lay.version} back. It takes about 2 minutes. Do not unplug or switch off "
                 "anything until it says it is finished.")
        ConfirmDialog(self.root, "Repair this hub?", intro, PHRASES[layout],
                      lambda: self.launch_repair(serial, layout))

    def launch_repair(self, serial: str, layout: str):
        h = self.selected()
        if not h or h["iface"]["serial"] != serial or not h.get("diag") or h["diag"].get("layout") != layout:
            self.info("Selection changed", "The selected hub changed. Nothing was written.")
            return
        self.run_task("Repair", lambda: E.repair(self.ctx, serial, layout, self.images_for(layout)), self._finished)

    def start_restore(self):
        h = self.selected()
        if not h or not h.get("diag") or h["diag"]["verdict"] not in (E.IN_PRIMARY, E.IN_SECONDARY):
            return
        intro = ("The hub is in its loader. This writes Corsair's official firmware to it (the version this program "
                 "can verify) and checks that it starts. Do not unplug or switch off anything until it is finished.")
        ConfirmDialog(self.root, "Restore official firmware?", intro, RESTORE_PHRASE, self.launch_restore,
                      checks=[CHECKS[0], CHECKS[2], CHECKS[3], CHECKS[4]])

    def launch_restore(self):
        self.run_task("Restore", lambda: E.restore_from_loader(self.ctx, self.images_for), self._finished)

    def _finished(self, res, err):
        self.last_result = res if res is not None else {"error": f"{type(err).__name__}: {err}"}
        if isinstance(err, E.FlashFailed):
            self.log(f"STOPPED: {err}")
            self.show_problem("The firmware write stopped",
                              f"{err}\n\nDo NOT switch off or unplug the PC or the hub. Click Refresh, select the hub "
                              "(it shows 'in its loader') and click 'Restore official firmware now'.")
        elif isinstance(err, E.Refused):
            self.log(f"STOPPED: {err}")
            self.show_problem("The hub refused", str(err))
        elif err is not None:
            self.log(f"STOPPED: {type(err).__name__}: {err}")
            self.show_problem("Stopped", f"{err}\n\nClick Refresh to see where the hub is. If it is in its loader, use "
                                         "'Restore official firmware now'. Click 'Save report' and send the file to the "
                                         "maintainer if you need help.")
        elif res.get("ok"):
            self.log("RESULT: RECOVERED. The official firmware starts normally and accepts software control.")
            self.info("Recovered", "The hub starts normally on Corsair's official firmware and accepts software "
                                   "control. Shut down, power on, and check fans, pump and lighting before trusting it.")
        else:
            msg = "the hub runs the official firmware again but is NOT recovered"
            if res.get("no_devices"):
                msg += ": no LINK device was attached. Attach at least one LINK fan or pump to this hub and repair again"
            self.log(f"RESULT: {msg}.")
            self.show_problem("Not recovered", msg[0].upper() + msg[1:] + ". Click 'Save report' for details.")
        self.refresh_later()

    def refresh_later(self):
        self.root.after(200, self.refresh)

    def download_firmware(self):
        def work():
            got = []
            for lay in (F.LEGACY, F.MODERN):
                if F.load_cached(self.fw_dir, lay) is None:
                    self.log(f"downloading {lay.url}")
                    F.store(self.fw_dir, lay, F.download(lay))
                got.append(f"{lay.entry}: verified")
            return got

        def done(res, err):
            if err:
                self.log(f"STOPPED: {err}")
                self.show_problem("Download failed", str(err))
            else:
                self.log("; ".join(res))
            self._fw_status()
        self.run_task("Download", work, done)

    def pick_firmware(self):
        path = filedialog.askopenfilename(title="Corsair LINKSYSTEMHUB package (.zip) or KellyCC_App .bin",
                                          filetypes=[("Corsair firmware", "*.zip *.bin"), ("All files", "*.*")])
        if path:
            self.import_firmware(path)

    def import_firmware(self, path: str) -> bool:
        for lay in (F.LEGACY, F.MODERN):
            try:
                F.store(self.fw_dir, lay, F.from_file(lay, path))
                self.log(f"accepted {os.path.basename(path)} as official {lay.version} (SHA-512 matches)")
                self._fw_status()
                return True
            except (Abort, OSError):
                continue
        self.log(f"REFUSED {os.path.basename(path)}: not an official 3.4.587 or 4.1.656 hub image")
        self.show_problem("File refused", "That file is not Corsair's official LINK System Hub firmware 3.4.587 or "
                                          "4.1.656 (checked by SHA-512). Nothing was saved.")
        return False

    def save_report(self):
        path = filedialog.asksaveasfilename(title="Save report", defaultextension=".txt",
                                            initialfile=time.strftime("hub-rescue-report-%Y%m%d-%H%M%S.txt"))
        if path:
            self.write_report(path)

    def write_report(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"LINK Hub Rescue {__version__} report, {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            fh.write(f"platform: {platform.platform()}  simulated: {self.simulated}\n\n")
            for h in self.hubs.values():
                diag = dict(h.get("diag") or {})
                log = diag.pop("log", "")
                fh.write(f"hub {h['iface']['serial'] or '(loader)'}: {diag}\n--- hub start-up log ---\n{log}\n\n")
            fh.write(f"last result: {self.last_result}\njournal: {self.ctx.read_journal()}\n\n--- session log ---\n")
            fh.write("\n".join(self.log.lines) + "\n")
        self.log(f"report saved: {path}")

    # overridable for tests
    def info(self, title, msg):
        messagebox.showinfo(title, msg, parent=self.root)

    def show_problem(self, title, msg):
        messagebox.showwarning(title, msg, parent=self.root)
