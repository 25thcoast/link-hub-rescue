"""Headless-ish GUI smoke test: builds the real window on simulated hubs and drives a repair through it."""
import time

import pytest

tk = pytest.importorskip("tkinter")

from hubrescue import engine as E          # noqa: E402
from hubrescue import firmware as F        # noqa: E402
from hubrescue.main import make_ctx_factory  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no display: {e}")
    r.withdraw()
    yield r
    r.destroy()


def make_app(root, tmp_path, scenario, stock3, stock4):
    from hubrescue.gui import App
    d = str(tmp_path / "data")
    F.store(d + "/firmware", F.LEGACY, stock3)
    F.store(d + "/firmware", F.MODERN, stock4)
    app = App(root, make_ctx_factory(d, scenario, speed=0.0), d, simulated=True)
    app.messages = []
    app.info = lambda t, m: app.messages.append(("info", t, m))
    app.show_problem = lambda t, m: app.messages.append(("problem", t, m))
    return app


def pump(app, cond, timeout=60):
    t = time.time()
    while time.time() - t < timeout:
        app.root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("GUI did not reach the expected state")


def idle_and_listed(app, after=0):
    return lambda: (not app.busy and app.refreshes > after and app.hubs
                    and all(h.get("diag") for h in app.hubs.values()))


@pytest.mark.parametrize("scenario,key", [("fault18", "3x"), ("fault18_4x", "4x")])
def test_gui_repair_flow(root, tmp_path, stock3, stock4, scenario, key):
    from hubrescue.gui import PHRASES, ConfirmDialog
    app = make_app(root, tmp_path, scenario, stock3, stock4)
    pump(app, idle_and_listed(app))
    h = app.selected()
    assert h["diag"]["verdict"] == E.REPAIRABLE and str(app.b_repair["state"]) == "normal"
    assert str(app.b_restore["state"]) == "disabled"
    started = []
    dlg = ConfirmDialog(root, "t", "x", PHRASES[key], lambda: started.append(1))
    dlg.ok()
    assert not started                                         # nothing ticked: refused
    for v in dlg.vars:
        v.set(True)
    dlg.entry.set(PHRASES[key].lower())
    dlg.ok()
    assert not started                                         # wrong phrase: refused
    dlg.entry.set(PHRASES[key])
    dlg.ok()
    assert started == [1]
    n = app.refreshes
    app.launch_repair(h["iface"]["serial"], key)
    assert app.busy and str(app.b_repair["state"]) == "disabled"
    pump(app, lambda: not app.busy and app.last_result is not None)
    assert app.last_result["ok"], app.last_result
    assert app.messages[-1][1] == "Recovered"
    pump(app, idle_and_listed(app, n))
    assert app.selected()["diag"]["verdict"] == E.HEALTHY
    assert str(app.b_repair["state"]) == "disabled"
    rp = tmp_path / "report.txt"
    app.write_report(str(rp))
    assert "RECOVERED" in rp.read_text() and "OUT[" in open(app.log.path).read()


def test_gui_interrupted_flash_then_restore(root, tmp_path, stock3, stock4):
    app = make_app(root, tmp_path, "write_fail_4x", stock3, stock4)
    pump(app, idle_and_listed(app))
    n = app.refreshes
    app.launch_repair(app.selected()["iface"]["serial"], "4x")
    pump(app, lambda: not app.busy and app.last_result is not None)
    assert app.messages[-1][1] == "The firmware write stopped" and "Do NOT switch off" in app.messages[-1][2]
    pump(app, idle_and_listed(app, n))
    assert app.selected()["diag"]["verdict"] == E.IN_SECONDARY and str(app.b_restore["state"]) == "normal"
    app.last_result = None
    app.launch_restore()
    pump(app, lambda: not app.busy and app.last_result is not None)
    assert app.last_result["layout"] == "4x" and app.messages[-1][1] == "Not recovered"


def test_gui_refuses_other_problem_and_bad_file(root, tmp_path, stock3, stock4):
    app = make_app(root, tmp_path, "other_fault", stock3, stock4)
    pump(app, idle_and_listed(app))
    assert app.selected()["diag"]["verdict"] == E.OTHER and str(app.b_repair["state"]) == "disabled"
    assert "does not fix that" in app.explain["text"]
    bad = tmp_path / "bad.bin"
    bad.write_bytes(bytes(225800))
    assert not app.import_firmware(str(bad)) and app.messages[-1][1] == "File refused"


def test_gui_selection_change_refused(root, tmp_path, stock3, stock4):
    app = make_app(root, tmp_path, "fault18", stock3, stock4)
    pump(app, idle_and_listed(app))
    app.launch_repair("ANOTHER-SERIAL", "3x")
    assert not app.busy and app.messages[-1][1] == "Selection changed"
