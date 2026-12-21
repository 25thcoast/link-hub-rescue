"""Every gate of the diagnosis and the repair, against simulated hubs (3.x and 4.x)."""
import pytest

from hubrescue import engine as E
from hubrescue import protocol as P
from hubrescue.simulator import SimBus, SimHub, scenario

READ_ONLY = (P.GET, P.UNBIND, P.OPEN, P.READ_BUF)


def only_reads(hub):
    return all(c in READ_ONLY for _, c, _ in hub.sent) and not any(
        c == P.OPEN and a[1] != 0x27 for _, c, a in hub.sent)


# ------------------------------------------------------------------------------------------------ diagnosis
@pytest.mark.parametrize("name,verdict,layout", [
    ("fault18", E.REPAIRABLE, "3x"), ("fault18_347", E.REPAIRABLE, "3x"), ("fault18_4x", E.REPAIRABLE, "4x"),
    ("healthy", E.HEALTHY, "3x"), ("healthy_4x", E.HEALTHY, "4x"), ("other_fault", E.OTHER, "3x"),
    ("overwritten", E.INCONCLUSIVE, "3x"), ("fw4_other", E.UNSUPPORTED, None)])
def test_diagnosis_verdicts_are_read_only(mkctx, name, verdict, layout):
    bus = scenario(name)
    res = E.diagnose(mkctx(bus), bus.hubs[0].serial)
    assert res["verdict"] == verdict and res["layout"] == layout
    assert only_reads(bus.hubs[0])


@pytest.mark.parametrize("kw,why", [({"primary": "0.3.11"}, "primary loader"), ({"hw": 2}, "hardware revision"),
                                    ({"layout": "4x", "app": "4.1.656", "secondary": "1.2.30"}, "secondary loader"),
                                    ({"app": "3.10.636"}, "only 3.2.571")])
def test_unknown_combinations_unsupported(mkctx, kw, why):
    bus = SimBus([SimHub(**kw)])
    res = E.diagnose(mkctx(bus), "SIMHUB0001")
    assert res["verdict"] == E.UNSUPPORTED and why in res["reason"] and only_reads(bus.hubs[0])


def test_loader_states_identified_without_open(mkctx):
    for name, v in (("stuck_primary", E.IN_PRIMARY), ("stuck_secondary", E.IN_SECONDARY)):
        bus = scenario(name)
        res = E.diagnose(mkctx(bus), None, bus.find()[0])
        assert res["verdict"] == v
        assert all(c == P.GET for _, c, _ in bus.hubs[0].sent)          # OPEN in a loader may erase: never


def test_two_hubs_listed_and_diagnosed_by_serial(mkctx):
    bus = scenario("two_hubs")
    ctx = mkctx(bus)
    assert E.diagnose(ctx, "SIMHUB0001")["verdict"] == E.REPAIRABLE
    assert E.diagnose(ctx, "SIMHUB0002")["verdict"] == E.HEALTHY
    with pytest.raises(P.Abort, match="no longer on USB"):
        E.diagnose(ctx, "GONE")


# ------------------------------------------------------------------------------------------------ full repairs
@pytest.mark.parametrize("name,key", [("fault18", "3x"), ("fault18_347", "3x"), ("fault18_4x", "4x")])
def test_full_repair(mkctx, images, name, key):
    bus = scenario(name)
    hub = bus.hubs[0]
    ctx = mkctx(bus)
    res = E.repair(ctx, hub.serial, key, images[key])
    assert res["ok"] and res["outcome"] == "RECOVERED" and res["reset"]["ok"]
    assert hub.flashed == ["fix", "stock"] and hub.app == "stock" and hub.reset_done and not hub.loader and hub.mode == 1
    n = sum(1 for _, c, _ in hub.sent if c in (P.WRITE, P.WRITE_BEGIN))
    assert n == 2 * F_packets(key)
    assert not any(ld and c in (P.SET, P.RESET) for ld, c, _ in hub.sent)
    assert not any((not ld) and c in (P.WRITE, P.WRITE_BEGIN, P.APPLY, P.CHECK) for ld, c, _ in hub.sent)
    assert all(a == b"" or not any(a) for _, c, a in hub.sent if c == P.RESET)          # 0F with no arguments
    modes = [a[2] for ld, c, a in hub.sent if c == P.SET]
    assert set(modes) <= {1, 2, 3 if key == "3x" else 9}
    assert ctx.read_journal()["step"] == "done"


def F_packets(key):
    from hubrescue import firmware as F
    return F.LAYOUTS[key].packets


# ------------------------------------------------------------------------------------------------ refusals before any write
def no_writes(hub):
    return not any(c in (P.SET, P.RESET, P.WRITE, P.WRITE_BEGIN, P.APPLY, P.CHECK) for _, c, _ in hub.sent)


def test_rival_running_aborts_before_any_frame(mkctx, images):
    bus = scenario("fault18")
    ctx = mkctx(bus, rivals=lambda: ["iCUE.exe"])
    for fn in (lambda: E.diagnose(ctx, "SIMHUB0001"), lambda: E.repair(ctx, "SIMHUB0001", "3x", images["3x"])):
        with pytest.raises(P.Abort, match="iCUE.exe"):
            fn()
    assert bus.hubs[0].sent == []


def test_wrong_serial_refused(mkctx, images):
    bus = scenario("fault18")
    with pytest.raises(P.Abort, match="not the one you selected"):
        E.repair(mkctx(bus), "SOMEONE-ELSE", "3x", images["3x"])
    assert bus.hubs[0].sent == []


def test_second_hub_on_usb_refuses_repair(mkctx, images):
    bus = scenario("two_hubs")
    with pytest.raises(P.Abort, match="exactly one"):
        E.repair(mkctx(bus), "SIMHUB0001", "3x", images["3x"])
    assert all(h.sent == [] for h in bus.hubs)


@pytest.mark.parametrize("name,key", [("other_fault", "3x"), ("healthy", "3x"), ("healthy_4x", "4x"),
                                      ("overwritten", "3x"), ("fw4_other", "4x"), ("fault18", "4x"),
                                      ("fault18_4x", "3x")])
def test_repair_refused_unless_fresh_diagnosis_matches(mkctx, images, name, key):
    bus = scenario(name)
    with pytest.raises(P.Abort, match="does not allow a repair"):
        E.repair(mkctx(bus), bus.hubs[0].serial, key, images[key])
    assert no_writes(bus.hubs[0]) and only_reads(bus.hubs[0])


@pytest.mark.parametrize("status", [7, 3, 1])       # 01 == SET's own command byte: the alignment trap
def test_loader_request_refused_stops_cleanly(mkctx, images, status):
    bus = SimBus([SimHub(refuse_loader=True, refuse_status=status)])
    with pytest.raises(E.Refused, match=f"status {status:02X}"):
        E.repair(mkctx(bus), "SIMHUB0001", "3x", images["3x"])
    hub = bus.hubs[0]
    assert not hub.loader and hub.app == "3.2.571" and hub.flashed == []
    assert [c for _, c, _ in hub.sent if c not in READ_ONLY] == [P.SET]


def test_blocked_frame_never_reaches_usb(mkctx):
    from hubrescue.link import Link
    bus = scenario("fault18")
    ctx = mkctx(bus)
    link = Link(bus.open(b"SIMHUB0001"), False, P.Policy("ro"), ctx.log, ctx.guard)
    with pytest.raises(P.Abort, match="BLOCKED"):
        link.set_mode(3)
    assert bus.hubs[0].sent == []


# ------------------------------------------------------------------------------------------------ failures after writing
@pytest.mark.parametrize("name,key", [("write_fail", "3x"), ("write_fail_4x", "4x")])
def test_interrupted_flash_then_restore_from_loader(mkctx, images, name, key):
    bus = scenario(name)
    hub = bus.hubs[0]
    ctx = mkctx(bus)
    with pytest.raises(E.FlashFailed, match="status 07"):        # WRITE status 07 must be caught, not misaligned
        E.repair(ctx, hub.serial, key, images[key])
    assert hub.loader and hub.app is None
    assert E.diagnose(ctx, None, bus.find()[0])["verdict"] in (E.IN_PRIMARY, E.IN_SECONDARY)
    res = E.restore_from_loader(ctx, lambda k: images[k])
    assert hub.app == "stock" and not hub.loader and hub.flashed == ["stock"]
    assert res["final_boot"] == "FAULT_-18" and not res["ok"]             # official image back; fault not yet fixed
    assert E.diagnose(ctx, hub.serial)["verdict"] == E.REPAIRABLE           # ...so the repair can simply be run again
    assert E.repair(ctx, hub.serial, key, images[key])["ok"]


def test_patch_ineffective_skips_reset_and_restores(mkctx, images):
    bus = scenario("patch_ineffective")
    hub = bus.hubs[0]
    res = E.repair(mkctx(bus), hub.serial, "3x", images["3x"])
    assert res["repair_boot"] == "FAULT_-18" and "reset" not in res and not res["ok"]
    assert hub.flashed == ["fix", "stock"] and not any(c == P.RESET for _, c, _ in hub.sent)


@pytest.mark.parametrize("key,name", [("3x", "no_devices"), ("4x", None)])
def test_no_device_attached_skips_reset_and_restores(mkctx, images, key, name):
    bus = scenario(name) if name else SimBus([SimHub(layout="4x", app="4.1.656", devices=0)])
    hub = bus.hubs[0]
    res = E.repair(mkctx(bus), hub.serial, key, images[key])
    assert res["no_devices"] and not res["ok"] and hub.flashed == ["fix", "stock"]
    assert not any(c == P.RESET for _, c, _ in hub.sent)


def test_primary_loader_restore_refused_without_journal(mkctx, images):
    bus = scenario("stuck_primary")
    with pytest.raises(P.Abort, match="layout is"):
        E.restore_from_loader(mkctx(bus), lambda k: images[k])
    assert all(c == P.GET for _, c, _ in bus.hubs[0].sent)


def test_primary_loader_restore_with_journal(mkctx, images):
    bus = scenario("stuck_primary")
    ctx = mkctx(bus)
    ctx.journal(serial="SIMHUB0001", layout="3x", step="writing repair firmware")
    res = E.restore_from_loader(ctx, lambda k: images[k])
    assert bus.hubs[0].flashed == ["stock"] and res["layout"] == "3x"


def test_secondary_loader_restore_writes_official_4x(mkctx, images):
    bus = scenario("stuck_secondary")
    res = E.restore_from_loader(mkctx(bus), lambda k: images[k])
    hub = bus.hubs[0]
    assert hub.flashed == ["stock"] and res["layout"] == "4x" and res["final_boot"] == "FAULT_-18"
    assert not any(c == P.OPEN and a[1] != 3 for ld, c, a in hub.sent if ld)


def test_rival_appearing_mid_repair_is_logged_not_fatal(mkctx, images):
    bus = scenario("fault18")
    calls = {"n": 0}

    def rivals():
        calls["n"] += 1
        return ["iCUE.exe"] if calls["n"] > 200 else []
    ctx = mkctx(bus, rivals=rivals)
    assert E.repair(ctx, "SIMHUB0001", "3x", images["3x"])["ok"]
    assert any("appeared mid-repair" in ln for ln in ctx.log.lines)


def test_every_frame_logged(mkctx, images, tmp_path):
    bus = scenario("fault18_4x")
    ctx = mkctx(bus)
    E.repair(ctx, "SIMHUB0001", "4x", images["4x"])
    text = open(ctx.log.path, encoding="utf-8").read()
    assert text.count(" OUT[") == len(bus.hubs[0].sent) and text.count(" IN [") >= len(bus.hubs[0].sent)
