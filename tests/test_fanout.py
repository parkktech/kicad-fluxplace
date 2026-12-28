"""fluxplace fanout on synthetic boards. Needs /usr/bin/python3 with pcbnew (the helper runs there)."""
import argparse
import json
import math
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import planboards as PB
from fluxplace import fanout as FO

HAVE = os.path.exists("/usr/bin/python3") and subprocess.run(
    ["/usr/bin/python3", "-c", "import pcbnew"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not HAVE, reason="pcbnew not available")


def args(**kw):
    d = dict(track=None, clearance=None, via=None, drill=None, via_pad_gap=0.2, reach=2.2, lane=1.0, max_dom=60, nodes=200000,
             repairs=12, check_only=False, no_breakout=True)   # these tests exercise the generic solver; breakout: test_breakout.py
    d.update(kw)
    return argparse.Namespace(**d)


def go(tmp, body, refs=None, **kw):
    path = PB.write(tmp, body)
    out = str(tmp / "out.kicad_pcb")
    B, res = FO.run(path, {}, None, out, args(**kw), refs)
    return path, out, B, res, FO.summarise(B, res)


def test_params_use_route_and_fab_via_resolver():
    pr = {"track_mm": 0.127, "clearance_mm": 0.127, "via_mm": 0.45, "drill_mm": 0.2}
    cons = {"route": {"min_via_mm": 0.51, "min_drill_mm": 0.27}, "fab": {"min_via_dia_mm": 0.52, "min_drill_mm": 0.28}}
    p = FO.params(args(), pr, cons=cons)
    assert (p["via"], p["drill"]) == (0.52, 0.28)


def sink(ref, x, y, nets):
    """a far-away connector that gives every net its second pad."""
    return PB.fp(ref, x, y, [PB.pad(str(i + 1), 0, i * 2.0, n, 1.2, 1.2) for i, n in enumerate(nets)])


def in_pad(res, pads):
    bad = []
    for p in res["pins"]:
        if p.get("via"):
            vx, vy = p["via"]
            for (x0, y0, x1, y1) in pads:
                if x0 - 0.225 < vx < x1 + 0.225 and y0 - 0.225 < vy < y1 + 0.225:
                    bad.append((p["ref"], p["pin"]))
    return bad


def test_qfn_all_escape_locked_tagged(tmp_path):
    sig = [f"S{i}" for i in range(8)]
    body = PB.column_ic("U1", 40, 40, sig) + sink("J1", 80, 20, sig) + sink("J2", 20, 20, [f"EU1{i}" for i in range(8)])
    _, out, B, res, per = go(tmp_path, body)
    assert per["U1"]["ok"] == per["U1"]["req"] >= 16
    txt = open(out).read()
    assert '(name "fanout:U1")' in txt or '"fanout:U1"' in txt
    assert txt.count("(locked yes)") + txt.count("locked") >= per["U1"]["req"]
    assert all(p["ok"] for p in res["pins"])
    assert all(p.get("lane") for p in res["pins"] if p["need"] == "signal")


def test_two_row_04mm_connector(tmp_path):
    n = 10
    top = [f"T{i}" for i in range(n)]
    bot = [f"B{i}" for i in range(n)]
    pads = [PB.pad(str(i + 1), (i - n / 2) * 0.4, -1.5, top[i], 0.2, 0.7) for i in range(n)]
    pads += [PB.pad(str(n + i + 1), (i - n / 2) * 0.4, 1.5, bot[i], 0.2, 0.7) for i in range(n)]
    body = PB.fp("J5", 40, 40, pads, court=(-3, -2.5, 3, 2.5)) + sink("J1", 80, 10, top) + sink("J2", 80, 50, bot)
    _, out, B, res, per = go(tmp_path, body)
    assert per["J5"]["ok"] == per["J5"]["req"] == 2 * n
    assert not in_pad(res, [(0, 0, 0, 0)])


def test_bga_grid(tmp_path):
    nets = [f"G{i}" for i in range(16)]
    pads = [PB.pad(str(i + 1), (i % 4 - 1.5) * 0.8, (i // 4 - 1.5) * 0.8, nets[i], 0.4, 0.4) for i in range(16)]
    body = PB.fp("U2", 40, 40, pads, court=(-2.4, -2.4, 2.4, 2.4)) + sink("J1", 80, 10, nets)
    _, out, B, res, per = go(tmp_path, body, reach=3.0)
    assert per["U2"]["req"] == 16
    assert per["U2"]["ok"] >= 12            # the 4 inner balls need a via; the ring must leave a lane
    vias = [p["via"] for p in res["pins"] if p.get("via")]
    assert len(vias) == len(set(map(tuple, vias)))


def test_power_pins_to_plane_get_stub_and_via(tmp_path):
    caps = "".join(PB.fp(f"C{i}", 20 + 4 * i, 30, [PB.pad("1", -0.5, 0, "VX", 0.5, 0.5), PB.pad("2", 0.5, 0, "GND", 0.5, 0.5)]) for i in range(5))
    caps += PB.fp("J1", 60, 60, [PB.pad("1", 0, 0, "VX", 1, 1), PB.pad("2", 3, 0, "GND", 1, 1)])
    _, out, B, res, per = go(tmp_path, caps)
    gnd = [p for p in res["pins"] if p["net"] == "GND" and p["ref"].startswith("C")]
    assert len(gnd) == 5 and all(p["ok"] and p["via"] for p in gnd)
    for p in gnd:                                    # via beside the pad, never in it
        cx = {"C0": 20.5, "C1": 24.5, "C2": 28.5, "C3": 32.5, "C4": 36.5}[p["ref"]]
        assert not (abs(p["via"][0] - cx) < 0.25 + 0.225 and abs(p["via"][1] - 30) < 0.25 + 0.225)
    assert not [p for p in res["pins"] if p["net"] == "VX"]       # a local rail needs no escape


def test_pair_legs_symmetric(tmp_path):
    nets = ["D_P", "D_N", "S0", "S1", "S2", "S3", "S4", "S5"]
    body = PB.column_ic("U1", 40, 40, nets) + sink("J1", 80, 20, nets) + sink("J2", 20, 20, [f"EU1{i}" for i in range(8)])
    _, out, B, res, per = go(tmp_path, body)
    p = {q["net"]: q for q in res["pins"] if q["ref"] == "U1"}
    assert p["D_P"]["ok"] and p["D_N"]["ok"]
    assert p["D_P"]["kind"] == p["D_N"]["kind"] and p["D_P"]["layer"] == p["D_N"]["layer"]
    assert bool(p["D_P"]["via"]) == bool(p["D_N"]["via"])


def test_blocked_pin_reported_with_blocker(tmp_path):
    sig = [f"S{i}" for i in range(6)]
    wall = PB.wall("R1", 36.0, 40.0, 40, "W", 0.4, 0.3, 4.0)
    body = PB.column_ic("U1", 40, 40, sig) + sink("J1", 80, 20, sig) + wall + sink("J3", 20, 60, [f"W{i}" for i in range(40)])
    _, out, B, res, per = go(tmp_path, body)
    bl = [p for p in res["pins"] if not p["ok"]]
    assert bl and all(p.get("blocker") for p in bl)


def test_deterministic_and_check_only_writes_nothing(tmp_path):
    sig = [f"S{i}" for i in range(8)]
    body = PB.column_ic("U1", 40, 40, sig) + sink("J1", 80, 20, sig)
    path = PB.write(tmp_path, body)
    r1 = FO.run(path, {}, None, str(tmp_path / "o1.kicad_pcb"), args(), None)[1]
    r2 = FO.run(path, {}, None, str(tmp_path / "o2.kicad_pcb"), args(), None)[1]
    assert json.dumps(r1["pins"], sort_keys=True) == json.dumps(r2["pins"], sort_keys=True)
    c = str(tmp_path / "o3.kicad_pcb")
    FO.run(path, {}, None, c, args(check_only=True), None)
    assert not os.path.exists(c)


def _copper_in(txt, rect, margin=0.0):
    """vias / segment endpoints of the written fan-out inside `rect` (x0, y0, x1, y1) grown by margin."""
    import re
    x0, y0, x1, y1 = rect
    bad = []
    for m in re.finditer(r"\(via\s+\(at ([-\d.]+) ([-\d.]+)\)", txt):
        x, y = float(m.group(1)), float(m.group(2))
        if x0 - margin < x < x1 + margin and y0 - margin < y < y1 + margin:
            bad.append(("via", x, y))
    for m in re.finditer(r"\(segment\s+\(start ([-\d.]+) ([-\d.]+)\)\s+\(end ([-\d.]+) ([-\d.]+)\)", txt):
        for x, y in ((m.group(1), m.group(2)), (m.group(3), m.group(4))):
            x, y = float(x), float(y)
            if x0 - margin < x < x1 + margin and y0 - margin < y < y1 + margin:
                bad.append(("seg", x, y))
    return bad


def _caps(n=5, y=30, x0=20):
    return "".join(PB.fp(f"C{i}", x0 + 4 * i, y, [PB.pad("1", -0.5, 0, "VX", 0.5, 0.5), PB.pad("2", 0.5, 0, "GND", 0.5, 0.5)])
                   for i in range(n)) + PB.fp("J1", 60, 60, [PB.pad("1", 0, 0, "VX", 1, 1), PB.pad("2", 3, 0, "GND", 1, 1)])


def test_fanout_honours_board_and_footprint_keepouts(tmp_path):
    # a keep-out on the natural via site of every cap: even caps board-level, odd caps owned by a footprint (a connector's)
    kos, body = [], _caps()
    for i in range(5):
        r = (21.0 + 4 * i, 29.0, 22.6 + 4 * i, 31.0)
        kos.append(r)
        body += PB.keepout(*r) if i % 2 == 0 else PB.fp(f"K{i}", 90, 10 + 5 * i, [PB.pad("1", 0, 0, f"Z{i}", 1, 1), PB.keepout(*r)])
    _, out, B, res, per = go(tmp_path, body)
    txt = open(out).read()
    for r in kos:
        assert not _copper_in(txt, r, 0.0), r
    gnd = [p for p in res["pins"] if p["net"] == "GND" and p["ref"].startswith("C")]
    assert gnd and all(p["ok"] or p.get("blocker") for p in gnd)
    assert sum(1 for p in gnd if p["ok"]) >= 3                  # they escape elsewhere, not just fail


def test_fanout_keeps_board_edge_clearance(tmp_path):
    body = _caps(y=1.2)                                        # caps almost on the 0..100 x 0..80 outline
    _, out, B, res, per = go(tmp_path, body)
    import re
    for m in re.finditer(r"\(via\s+\(at ([-\d.]+) ([-\d.]+)\)", open(out).read()):
        x, y = float(m.group(1)), float(m.group(2))
        assert y - 0.225 >= 0.25 - 1e-6 and x - 0.225 >= 0.25 - 1e-6        # copper to edge >= the helper's edge floor


def test_the_second_try_for_a_shut_pin_keeps_the_edge_clearance_of_the_project(tmp_path):
    """fanalt looks for a via further away on a clearance field; the field kept 0.3 mm from the edge whatever the project asks for."""
    import json
    from fluxplace import fanalt, pocket, routediag
    path = PB.write(tmp_path, PB.fp("U1", 50, 1.4, [PB.pad(str(i), (i - 2) * 0.6, 0, f"N{i}", 0.3, 0.8) for i in range(5)])
                    + PB.fp("R1", 50, 3.0, [PB.pad("1", 0, 0, "W", 8, 1.6)]))
    P = dict(FO.params(args(), __import__("fluxplace.escapeplan", fromlist=["x"]).plan_params({}), path))
    for rule in (0.0, 0.5):
        json.dump({"board": {"design_settings": {"rules": {"min_copper_edge_clearance": rule}}}}, open(path[:-10] + ".kicad_pro", "w"))
        b = str(tmp_path / f"b{rule}.kicad_pcb")
        open(b, "w").write(open(path).read()); open(b[:-10] + ".kicad_pro", "w").write(open(path[:-10] + ".kicad_pro").read())
        F = pocket.Field(routediag.load(b), (50, 1.4), 1.6, own={"N2"}, clearance=0.13)
        j, i = F.cell(45.0 + 5.0, 0.8)
        assert F.dist["B.Cu"][j, i] <= F.xy(j, i)[1] - (max(rule, 0.3) - 0.13) + 1e-3
        res = {"params": P, "pins": [{"ref": "U1", "pin": str(k), "net": f"N{k}", "need": "signal", "ok": False} for k in range(5)]}
        fanalt.rescue(b, res)
        got = [p for p in res["pins"] if p["ok"] and p.get("via")]
        assert got or rule
        for p in got:
            assert p["via"][1] - P["via"] / 2 >= max(rule, 0.3) - 1e-3, p
            assert all(y - P["track"] / 2 >= max(rule, 0.3) - 1e-3 for _, y in p["stub"]), p


def test_reserved_escapes_in_keepout_or_edge_band_are_dropped(tmp_path):
    """escres plans on a raster that knows no keep-outs or edge: fanout.py must drop what it cannot legally claim."""
    body = _caps(n=1) + PB.keepout(40, 40, 44, 44) + PB.fp("K1", 90, 10, [PB.pad("1", 0, 0, "Z", 1, 1), PB.keepout(50, 20, 54, 24)])

    def claim(pin, x, y, lane_end=None):
        return {"ref": "C0", "pin": pin, "net": "GND", "layer": "F.Cu", "pad_xy": [x - 1.0, y], "site": [x, y],
                "lane": [[lane_end[0], lane_end[1]] if lane_end else [x, y]], "width": 0.15, "via": 0.45}
    claims = [claim("1", 42, 42), claim("2", 52, 22), claim("3", 0.3, 40), claim("4", 70, 60, (70.1, 60.0)), claim("5", 20, 50)]
    path = PB.write(tmp_path, body)
    logs = []
    job = {"params": FO.params(args(), __import__("fluxplace.escapeplan", fromlist=["x"]).plan_params({}), path), "signal_layers": ["F.Cu", "B.Cu"]}
    kept = FO._drop_illegal_claims(path, job, claims, str(tmp_path), logs.append)
    assert [c["pin"] for c in kept] == ["4", "5"]
    assert len(logs) == 3 and any("keepout" in l for l in logs) and any("edge" in l for l in logs)
    assert kept[0]["lane"][-1] == [70, 60]                      # the stub ends at the via centre


def test_supply_vias_stand_in_their_pads_where_holes_are_filled(tmp_path):
    """`[route] via_in_pad`: the via of a supply pin takes the pad itself and no ground beside the part. A pad too small for the hole
    and a place taken on the other side of the board keep the via beside the pad, and a second run finds the pins escaped."""
    small = PB.fp("C9", 60, 30, [PB.pad("1", -0.5, 0, "VX", 0.25, 0.25), PB.pad("2", 0.5, 0, "GND", 0.25, 0.25)])
    under = '(segment (start 24.5 27) (end 24.5 33) (width 0.4) (layer "B.Cu") (net "VX") (uuid "00000000-0000-0000-0000-000000000003"))\n'
    path = PB.write(tmp_path, _caps() + small + under)
    cons = {"route": {"via_in_pad": True}}
    out = str(tmp_path / "out.kicad_pcb")
    _, res = FO.run(path, cons, None, out, args(), None)
    gnd = {p["ref"]: p for p in res["pins"] if p["net"] == "GND" and p["ref"].startswith("C")}
    assert len(gnd) == 6 and all(p["ok"] and p["via"] for p in gnd.values())
    for i in (0, 2, 3, 4):
        assert math.hypot(gnd[f"C{i}"]["via"][0] - (20.5 + 4 * i), gnd[f"C{i}"]["via"][1] - 30) < 0.12, gnd[f"C{i}"]
    for r, x in (("C1", 24.5), ("C9", 60.5)):
        assert math.hypot(gnd[r]["via"][0] - x, gnd[r]["via"][1] - 30) > 0.3, gnd[r]
    ends = re.findall(r'\(segment\s+\(start ([-\d.]+) ([-\d.]+)\)\s+\(end ([-\d.]+) ([-\d.]+)\)', open(out).read())
    assert ends and all(math.dist(tuple(map(float, e[:2])), tuple(map(float, e[2:]))) > 0.05 for e in ends), "no stub without a length"
    _, again = FO.run(out, cons, None, str(tmp_path / "o2.kicad_pcb"), args(), None)
    assert not [p for p in again["pins"] if p["net"] == "GND" and p["ref"].startswith("C") and p.get("via")]
    over = {"route": {"via_in_pad": True, "via_over_pad_edge_mm": 0.05}}               # the hole may reach over the edge: the small pad takes it too
    _, res = FO.run(path, over, None, str(tmp_path / "o4.kicad_pcb"), args(), None)
    assert [math.hypot(p["via"][0] - 60.5, p["via"][1] - 30) < 0.12 for p in res["pins"] if p["net"] == "GND" and p["ref"] == "C9"] == [True]
    _, res = FO.run(path, {}, None, str(tmp_path / "o3.kicad_pcb"), args(), None)      # not allowed: beside the pad, as ever
    assert all(math.hypot(p["via"][0] - x, p["via"][1] - 30) > 0.3 for p in res["pins"] if p["net"] == "GND"
               for x in [{"C0": 20.5, "C1": 24.5, "C2": 28.5, "C3": 32.5, "C4": 36.5, "C9": 60.5}.get(p["ref"])] if x)


def _hit_row(tmp_path, snv, extra=""):
    via = '(via (at 50 40) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "GND") (uuid "00000000-0000-0000-0000-000000000001"))\n'
    path = PB.write(tmp_path, PB.fp("J1", 20, 20, [PB.pad("1", 0, 0, "GND", 1, 1)]) + PB.fp("J2", 80, 60, [PB.pad("1", 0, 0, "GND", 1, 1)]) + via)
    json.dump({"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.3}}}}, open(os.path.splitext(path)[0] + ".kicad_pro", "w"))
    P = FO._params(args(), {"track_mm": 0.15, "clearance_mm": 0.15, "via_mm": 0.45, "drill_mm": 0.2})
    P["same_net_via"] = snv
    job = {"params": P, "signal_layers": ["F.Cu", "B.Cu"], "nets": {}, "parts": {}}
    code = ("import sys,json,pcbnew;sys.path.insert(0,sys.argv[1]);import fluxplace.fanout_helper as H\n"
            "b=pcbnew.LoadBoard(sys.argv[2]);M=H.Model(b,json.loads(sys.argv[3]))\n"
            "print('R',json.dumps([bool(M.hit_via('GND',(50+d,40),0.45)) for d in (0.25,0.45,0.55,0.65)]))")
    r = subprocess.run(["/usr/bin/python3", "-c", code, os.path.join(os.path.dirname(__file__), ".."), path, json.dumps(job)], capture_output=True, text=True)
    line = [l for l in r.stdout.splitlines() if l.startswith("R ")]
    assert line, r.stderr[-800:]
    return json.loads(line[0][2:])


def test_same_net_vias_keep_hole_to_hole(tmp_path):
    """hole-to-hole holds between vias of ONE net in both settings (0.2 drill + 0.3 rule = 0.5 centre to centre)."""
    assert _hit_row(tmp_path, "hole") == [True, True, False, False]


def test_same_net_via_spacing_freerouting_adds_via_clearance(tmp_path):
    """the "freerouting" setting also keeps via + clearance (0.45 + 0.15 = 0.6): KiCad does not need it, Freerouting counts less as a violation."""
    assert _hit_row(tmp_path, "freerouting") == [True, True, True, False]


def test_setting_resolution():
    from fluxplace import routerules as RR
    assert RR.same_net_via_spacing({}, None) == "hole"
    assert RR.same_net_via_spacing({}, "freerouting") == "freerouting"
    assert RR.same_net_via_spacing({"route": {"router": "freerouting"}}) == "freerouting"
    assert RR.same_net_via_spacing({"route": {"router": "krt"}}, "freerouting") == "freerouting"
    assert RR.same_net_via_spacing({"route": {"same_net_via_spacing": "hole"}}, "freerouting") == "hole"
    assert RR.same_net_via_spacing({"route": {"same_net_via_spacing": "bogus", "router": "krt"}}) == "hole"


def test_plane_pin_shares_a_via_of_its_net_instead_of_a_new_one(tmp_path):
    """a power/ground pin with a via of its net within share_reach_mm gets a stub to it, not a via of its own."""
    via = '(via (at 33 30) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "GND") (uuid "00000000-0000-0000-0000-000000000002"))\n'
    caps = PB.fp("C0", 30, 30, [PB.pad("1", -0.5, 0, "VX", 0.5, 0.5), PB.pad("2", 0.5, 0, "GND", 0.5, 0.5)])
    caps += PB.fp("J1", 60, 60, [PB.pad("1", 0, 0, "VX", 1, 1), PB.pad("2", 3, 0, "GND", 1, 1)]) + via
    path = PB.write(tmp_path, caps)
    out = str(tmp_path / "out.kicad_pcb")
    B, res = FO.run(path, {"escape": {"share_reach_mm": 3.0}}, None, out, args(), None)
    gnd = [p for p in res["pins"] if p["net"] == "GND" and p["ref"] == "C0"][0]
    assert gnd["ok"] and gnd["kind"] == "share" and gnd["via"] is None and gnd["stub"][-1] == [33.0, 30.0]
    B, res = FO.run(path, {"escape": {"share_reach_mm": 0}}, None, str(tmp_path / "o2.kicad_pcb"), args(), None)
    assert [p for p in res["pins"] if p["net"] == "GND" and p["ref"] == "C0"][0]["via"]       # off: it gets its own via


def test_fanalt_reuses_a_via_of_the_net_before_adding_one(tmp_path):
    from fluxplace import fanalt as FALT
    via = '(via (at 33 30) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "GND") (uuid "00000000-0000-0000-0000-000000000003"))\n'
    caps = PB.fp("C0", 30, 30, [PB.pad("1", -0.5, 0, "VX", 0.5, 0.5), PB.pad("2", 0.5, 0, "GND", 0.5, 0.5)])
    caps += PB.fp("J1", 60, 60, [PB.pad("1", 0, 0, "VX", 1, 1), PB.pad("2", 3, 0, "GND", 1, 1)]) + via
    path = PB.write(tmp_path, caps)
    P = FO._params(args(), {"track_mm": 0.15, "clearance_mm": 0.15, "via_mm": 0.45, "drill_mm": 0.2})
    pin = {"ref": "C0", "pin": "2", "net": "GND", "ok": False}
    st = FALT.rescue(path, {"pins": [pin], "params": P}, {}, None)
    assert st["share"] == 1 and st["via"] == 0 and pin["kind"] == "alt-share" and pin["via"] is None
    assert open(path).read().count("(via") == 1                      # no new drill


def _clearance_probe(tmp_path):
    """Synthetic board with one BIG pad at x=50.  Two checks, each with a 0.25 mm gap that is legal for one net's clearance
    but not the other's: (1) a SIG track (0.15) against the BIG pad (0.4); (2) a SIG track (0.4) against a chosen BIG track
    (0.15).  -> (static clash?, clash with the chosen track?)"""
    path = PB.write(tmp_path, PB.fp("U1", 50, 40, [PB.pad("1", 0, 0, "BIG", 1.0, 1.0)]))
    P = FO._params(args(), {"track_mm": 0.15, "clearance_mm": 0.15, "via_mm": 0.45, "drill_mm": 0.2})
    job = {"params": P, "signal_layers": ["F.Cu", "B.Cu"], "nets": {}, "parts": {}}
    code = ("import sys,json,pcbnew;sys.path.insert(0,sys.argv[1]);import fluxplace.fanout_helper as H\n"
            "b=pcbnew.LoadBoard(sys.argv[2]);F=H.Fan(b,json.loads(sys.argv[3]),lambda *a:None);M=F.M\n"
            "M.netcls={'BIG':(0.15,0.4),'SIG':(0.15,0.15)}\n"
            "static=bool(M.hit_seg('SIG','F.Cu',(50.825,40.0),(56.0,40.0),0.15))\n"
            "M.netcls={'BIG':(0.15,0.15),'SIG':(0.15,0.4)}\n"
            "chosen=[('BIG',H.Cand('link','F.Cu',((50.825,40.0),(56.0,40.0)),None,0.15,0.0,0,5.1))]\n"
            "print('R',json.dumps([static,not F.clear_of_chosen('SIG','F.Cu',(52.0,39.6),(53.0,39.6),0.15,chosen)]))")
    r = subprocess.run(["/usr/bin/python3", "-c", code, os.path.join(os.path.dirname(__file__), ".."), path, json.dumps(job)],
                       capture_output=True, text=True)
    line = [l for l in r.stdout.splitlines() if l.startswith("R ")]
    assert line, r.stderr[-800:]
    return json.loads(line[0][2:])


def test_track_clearance_is_max_of_link_and_obstacle_net(tmp_path):
    """fixes-d #4: a 0.25 mm gap is legal for one net's clearance but not the other's; both checks must report the clash."""
    static_clash, chosen_clash = _clearance_probe(tmp_path)
    assert static_clash, "SIG track against a 0.4 mm BIG pad must clash (obstacle clearance applies)"
    assert chosen_clash, "SIG (0.4) track against a chosen BIG track must clash (link clearance applies)"
