"""Sealed vs surface-only blocked pins, the fan-out verdict for each, and --allow-incomplete past a sealed-pin FAIL.
Synthetic boards (tests/planboards.py); fan-out needs /usr/bin/python3 with pcbnew."""
import argparse
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import planboards as PB
from fluxplace import fanout as FO
from fluxplace import pipeline as PL
from test_pipeline import _args, _board

HAVE = os.path.exists("/usr/bin/python3") and subprocess.run(
    ["/usr/bin/python3", "-c", "import pcbnew"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not HAVE, reason="pcbnew not available")


def args(**kw):
    d = dict(track=None, clearance=None, via=None, drill=None, via_pad_gap=0.2, reach=2.2, lane=1.0, max_dom=60, nodes=200000,
             repairs=12, check_only=False, no_breakout=True)   # these tests exercise the generic solver; breakout: test_breakout.py
    d.update(kw)
    return argparse.Namespace(**d)


def sealed_body():
    """6-pin fine-pitch part under a keep-out that forbids tracks and vias over the whole part and its surroundings."""
    nets = ["S1", "S2", "S3", "S4", "S5", "S6"]
    pads = [PB.pad(str(i + 1), (i % 3 - 1) * 0.35, (1 if i >= 3 else -1), n, 0.15, 0.65) for i, n in enumerate(nets)]
    return (PB.fp("U1", 40, 40, pads, court=(-1.2, -1.6, 1.2, 1.6)) + PB.keepout(36, 35, 44, 45, "block")
            + PB.fp("J1", 60, 20, [PB.pad(str(i + 1), 0, i * 2.0, n, 1.2, 1.2) for i, n in enumerate(nets)]))


def run_case(tmp, cons):
    path = PB.write(tmp, sealed_body())
    B, res = FO.run(path, cons, None, str(tmp / "out.kicad_pcb"), args(), None)
    return res, FO.summarise(B, res)


def test_sealed_pins_are_classified_and_fail(tmp_path):
    res, per = run_case(tmp_path, {})
    assert all(p["class"] == "SEALED" and p["free_mm"] == 0.0 for p in res["pins"] if not p["ok"])
    assert len(per["U1"]["blocked"]) == 6 and not per["U1"]["surface"]
    assert FO.is_blocked_only("fanout: FANOUT_FAIL - 0/6\nFANOUT_PIN_BLOCKED U1.1 S1 keepout\n")


def test_surface_only_pins_warn_not_fail(tmp_path):
    # the same pins with an exit threshold of 0 mm: any free surface run counts as a surface exit
    res, per = run_case(tmp_path, {"escape": {"surface_exit_mm": 0.0}})
    assert all(p["class"] == "SURFACE_ONLY" for p in res["pins"] if not p["ok"])
    assert len(per["U1"]["surface"]) == 6 and not per["U1"]["blocked"]


def test_fail_text_with_drc_or_crash_is_not_blocked_only():
    assert not FO.is_blocked_only("fanout: FANOUT_DRC - x\n")
    assert not FO.is_blocked_only("Traceback (most recent call last):\nfanout: FANOUT_FAIL - x\n")


def test_stage_reports_blocked_only_and_warn_for_surface(tmp_path, monkeypatch):
    b = _board(tmp_path)
    a = _args(tmp_path, b)
    c = PL.Ctx(a, a.workdir, b, {})
    out = os.path.join(c.dir(4, "fanout"), "board.kicad_pcb")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w").write(open(b).read())
    monkeypatch.setattr(PL, "_run_cli", lambda argv, log: (1, "fanout: FANOUT_FAIL - 1/2 required pins escaped\n"
                                                              "FANOUT_PIN_BLOCKED U1.1 N x [SEALED, free run 0 mm]\n"))
    r = PL.st_fanout(c, 4, b)
    assert r["verdict"] == "fail" and r.get("blocked_only") is True
    monkeypatch.setattr(PL, "_run_cli", lambda argv, log: (0, "fanout: FANOUT_WARN - 1/1\nFANOUT_PIN_SURFACE_ONLY U1.1 N free run 1.2 mm\n"))
    r = PL.st_fanout(c, 4, b)
    assert r["verdict"] == "warn" and not r.get("blocked_only")


def test_allow_incomplete_continues_past_sealed_fail_and_records_it(tmp_path, monkeypatch):
    b = _board(tmp_path)
    a = _args(tmp_path, b, allow_incomplete=True, from_stage="fanout", to_stage="pairs", flow="constructive")
    seen = []

    def fake_fanout(c, n, board):
        out = os.path.join(c.dir(n, "fanout"), "board.kicad_pcb")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        open(out, "w").write(open(board).read())
        return {"verdict": "fail", "line": "fanout: FANOUT_FAIL - 1/2", "board": out, "blocked_only": True}

    def fake_pairs(c, n, board):
        seen.append(board)
        return {"verdict": "pass", "line": "pairs ok", "board": board}
    monkeypatch.setitem(PL.FUNCS, "fanout", fake_fanout)
    monkeypatch.setitem(PL.FUNCS, "pairs", fake_pairs)
    # the pairs gate is not under test here (its real DRC needs a kicad-cli report of the synthetic board): a clean gate
    monkeypatch.setattr(PL, "_gate_check", lambda c, n, name, board, kinds, src=None, later=(): {
        "verdict": "pass", "board": board, "line": "gate stub clean", "next": [], "gate": {"kinds": kinds, "stop": "clean", "dir": ""}})
    rc = PL.run(a)
    assert seen, "pairs must run after a sealed-pin fanout FAIL under --allow-incomplete"
    ledger = open(os.path.join(a.workdir, "LEDGER.txt")).read()
    assert "passed by --allow-incomplete: fanout" in ledger
    assert rc == 0


def test_without_allow_incomplete_a_sealed_fail_still_stops(tmp_path, monkeypatch):
    b = _board(tmp_path)
    a = _args(tmp_path, b, allow_incomplete=False, from_stage="fanout", to_stage="pairs", flow="constructive")
    seen = []

    def fake_fanout(c, n, board):
        out = os.path.join(c.dir(n, "fanout"), "board.kicad_pcb")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        open(out, "w").write(open(board).read())
        return {"verdict": "fail", "line": "fanout: FANOUT_FAIL - 1/2", "board": out, "blocked_only": True}
    monkeypatch.setitem(PL.FUNCS, "fanout", fake_fanout)
    monkeypatch.setitem(PL.FUNCS, "pairs", lambda c, n, board: seen.append(board) or {"verdict": "pass", "board": board})
    rc = PL.run(a)
    assert not seen and rc == 1


# ---- fixes-d #5: SURFACE_ONLY stays WARN by default, is strict on request, and is checked after routing
def test_surface_only_strict_config_restores_fail(tmp_path):
    cons = {"escape": {"surface_exit_mm": 0.0}, "fanout": {"surface_only": "fail"}}
    path = PB.write(tmp_path, sealed_body())
    B, res = FO.run(path, cons, None, str(tmp_path / "out.kicad_pcb"), args(), None)
    per = FO.summarise(B, res, FO.strict_surface(cons))
    assert len(per["U1"]["blocked"]) == 6 and not per["U1"]["surface"]
    assert FO.strict_surface({}) is False and FO.strict_surface({"fanout": {"surface_only": "warn"}}) is False


def _pad_board(segs=(), vias=()):
    """minimal routed-board model for preroute.surface_findings: one pad U1.1 on net N at (10,10), 1x1 mm."""
    return {"pads": [{"ref": "U1", "num": "1", "net": "N", "x": 10.0, "y": 10.0, "ex": 0.5, "ey": 0.5, "w": 1.0, "h": 1.0, "shape": "rect", "angle": 0.0}],
            "segs": list(segs), "vias": list(vias), "parts": {}}


def test_surface_pin_unrouted_after_routing_is_fail(tmp_path):
    from fluxplace import preroute as PR
    pins = [{"ref": "U1", "pin": "1", "net": "N"}]
    f = PR.surface_findings(_pad_board(), pins, routed=True)
    assert [x["code"] for x in f] == ["FANOUT_PIN_UNROUTED"] and f[0]["level"] == "FAIL"
    # the same pin with a track of its net ending on the pad is connected: INFO, not FAIL
    seg = {"net": "N", "w": 0.2, "a": (10.0, 10.0), "b": (14.0, 10.0), "layer": "F.Cu"}
    f = PR.surface_findings(_pad_board([seg]), pins, routed=True)
    assert [x["level"] for x in f] == ["INFO"]


def test_route_ready_lists_surface_pins_as_warn(tmp_path):
    from fluxplace import preroute as PR
    pins = [{"ref": "U1", "pin": "1", "net": "N"}]
    f = PR.surface_findings(_pad_board(), pins, routed=False)
    assert [x["level"] for x in f] == ["WARN"] and "route pending" in f[0]["msg"]


def test_surface_pins_read_from_fanout_sidecar(tmp_path):
    import json
    from fluxplace import preroute as PR
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("")
    json.dump({"surface": [{"ref": "U1", "pin": 1, "net": "N", "free_mm": 1.2}]}, open(tmp_path / "b.fanout.json", "w"))
    assert PR.surface_pins(board) == ([{"ref": "U1", "pin": "1", "net": "N"}], False)
    json.dump({"pins": [{"ref": "U1", "pin": "1", "net": "N"}]}, open(tmp_path / "b.surface.json", "w"))
    assert PR.surface_pins(board) == ([{"ref": "U1", "pin": "1", "net": "N"}], True)


# ---- fixes-d #9: a track that crosses a pad (no end on it) counts as on the pad
def test_track_crossing_a_pad_without_ending_in_it_is_on_pad():
    from fluxplace import preroute as PR
    pad = {"ref": "U1", "num": "1", "net": "N", "x": 10.0, "y": 10.0, "ex": 0.5, "ey": 0.5, "w": 1.0, "h": 1.0, "shape": "rect", "angle": 0.0}
    B = {"pads": [pad], "vias": [], "segs": [{"net": "N", "w": 0.2, "a": (8.0, 10.0), "b": (12.0, 10.0), "layer": "F.Cu"}]}
    assert PR._on_pad(B, pad, "N"), "a track through the pad body must count"
    B["segs"][0].update(a=(8.0, 12.0), b=(12.0, 12.0))           # clear of the pad by 1.5 mm: no
    assert not PR._on_pad(B, pad, "N")
    B["segs"][0].update(a=(8.0, 10.0), b=(12.0, 10.0), net="OTHER")  # another net's copper never counts
    assert not PR._on_pad(B, pad, "N")


def test_track_crossing_a_pad_clears_its_waived_finding(tmp_path):
    from fluxplace import preroute as PR
    pad = {"ref": "U1", "num": "1", "net": "N", "x": 10.0, "y": 10.0, "ex": 0.5, "ey": 0.5, "w": 1.0, "h": 1.0, "shape": "rect", "angle": 0.0}
    B = {"pads": [pad], "vias": [], "segs": [{"net": "N", "w": 0.2, "a": (8.0, 10.0), "b": (12.0, 10.0), "layer": "F.Cu"}]}
    cons = {"fanout": {"waive": ["U1\\.1: test"]}}
    assert PR.waived_pin_findings(B, cons) == []


def _inner_pad_runs(tmp_path, pitch):
    """longest free run of an inner pad behind a staggered outer row: straight rays only, then with the sideways step."""
    outer = [PB.pad(f"A{i}", -3.71, (i - 2.5) * pitch, f"A{i}", 0.28, 0.23) for i in range(6)]
    inner = [PB.pad(f"B{i}{s}", -3.21, (i - 2 + (s - 0.5) / 2) * pitch, f"B{i}{s}", 0.28, 0.23) for i in range(5) for s in (0, 1)]
    wall = [PB.pad("W", -2.7, 0, "W", 0.3, 8.0)]                    # the exposed pad side: no way inward
    path = PB.write(tmp_path, PB.fp("U1", 40, 40, outer + inner + wall))
    job = {"params": FO._params(args(), {"track_mm": 0.127, "clearance_mm": 0.12, "via_mm": 0.46, "drill_mm": 0.2}),
           "signal_layers": ["F.Cu", "B.Cu"], "nets": {}, "parts": {}}
    code = ("import sys,json,pcbnew,types;sys.path.insert(0,sys.argv[1]);import fluxplace.fanout_helper as H\n"
            "b=pcbnew.LoadBoard(sys.argv[2]);F=H.Fan(b,json.loads(sys.argv[3]),lambda *a:None);M=F.M\n"
            f"pin=types.SimpleNamespace(net='B20',c=(36.79,40-{pitch}*0.25),piece_c=None,pad_obs=())\n"
            "print('R',json.dumps([F.free_run(pin,'F.Cu',[])[0],F.free_run(pin,'F.Cu',[],enough=1.0)[0]]))")
    r = subprocess.run(["/usr/bin/python3", "-c", code, os.path.join(os.path.dirname(__file__), ".."), path, json.dumps(job)],
                       capture_output=True, text=True)
    line = [x for x in r.stdout.splitlines() if x.startswith("R ")]
    assert line, r.stderr[-800:]
    return json.loads(line[0][2:])


def test_a_pad_behind_a_staggered_outer_row_leaves_after_a_step_sideways(tmp_path):
    straight, stepped = _inner_pad_runs(tmp_path, 0.96)
    assert straight < 1.0 <= stepped


def test_a_gap_too_narrow_for_a_track_stays_sealed(tmp_path):
    straight, stepped = _inner_pad_runs(tmp_path, 0.55)             # 0.32 mm between outer pads, a track with its clearances needs 0.367
    assert straight < 1.0 and stepped < 1.0


def test_via_to_own_pad_gap_comes_from_the_constraints(tmp_path):
    for cons, want in (({}, 0.2), ({"escape": {"via_pad_gap_mm": 0.127}}, 0.127)):
        res, _per = run_case(tmp_path, cons)
        assert res["params"]["via_pad_gap"] == want


def test_a_via_window_narrower_than_the_search_step_is_found(tmp_path):
    """inner row with 0.5 and 1.0 mm between pads: a 0.46 mm via fits only in the wide gaps, 0.47 to 0.53 mm from its own pad."""
    xs = [0.0, 1.0, 1.5, 2.5, 3.0, 4.0]
    pads = [PB.pad(str(i + 1), x, 0, f"P{i + 1}", 0.23, 0.28) for i, x in enumerate(xs)]
    pads += [PB.pad("W1", 2.0, 0.75, "W", 8.0, 0.7), PB.pad("W2", 2.0, -0.75, "W", 8.0, 0.7)]
    path = PB.write(tmp_path, PB.fp("U1", 40, 40, pads, court=(-2.2, -1.3, 6.2, 1.3))
                    + PB.fp("J1", 60, 60, [PB.pad(str(i + 1), 0, i * 2.0, f"P{i + 1}", 1, 1) for i in range(6)]))
    _B, res = FO.run(path, {"escape": {"via_pad_gap_mm": 0.127}}, None, str(tmp_path / "out.kicad_pcb"),
                     args(clearance=0.127, via=0.46, drill=0.2), ["U1"])
    vias = [round(p["via"][0] - 40.0, 2) for p in res["pins"] if p["ref"] == "U1" and p.get("via") and p["pin"][0] != "W"]
    assert {0.5, 2.0, 3.5} <= set(vias), res["pins"]


def test_copper_chosen_in_the_same_run_blocks_the_way_out_of_a_pin(tmp_path):
    """a free pad, then the same pad with the stubs and vias of other pins chosen in this run round it; copper of its own net does not count."""
    path = PB.write(tmp_path, PB.fp("U1", 40, 40, [PB.pad("1", 0, 0, "N1", 0.3, 0.3), PB.pad("2", 8, 0, "N2", 0.3, 0.3)]))
    job = {"params": FO._params(args(), {"track_mm": 0.127, "clearance_mm": 0.12, "via_mm": 0.46, "drill_mm": 0.2}),
           "signal_layers": ["F.Cu", "B.Cu"], "nets": {}, "parts": {}}
    code = ("import sys,json,pcbnew,types;sys.path.insert(0,sys.argv[1]);import fluxplace.fanout_helper as H\n"
            "b=pcbnew.LoadBoard(sys.argv[2]);F=H.Fan(b,json.loads(sys.argv[3]),lambda *a:None)\n"
            "pin=types.SimpleNamespace(net='N1',c=(40.0,40.0),piece_c=None,pad_obs=())\n"
            "q=[(39.4,39.4),(40.6,39.4),(40.6,40.6),(39.4,40.6)]\n"
            "ring=lambda net,layer:[(net,H.Cand('surf',layer,(q[i],q[(i+1)%4]),None,0.127,0,0,0)) for i in range(4)]\n"
            "vias=[('N2',H.Cand('via','B.Cu',((x,y),(x,y)),(x,y),0.127,0,0,0)) for x in (39.4,40.0,40.6) for y in (39.4,40.0,40.6) if (x,y)!=(40.0,40.0)]\n"
            "run=lambda ch:F.free_run(pin,'F.Cu',F.chosen_caps(ch),enough=1.0)[0]\n"
            "print('R',json.dumps([run([]),run(ring('N2','F.Cu')),run(ring('N2','B.Cu')),run(ring('N1','F.Cu')),run(vias)]))")
    r = subprocess.run(["/usr/bin/python3", "-c", code, os.path.join(os.path.dirname(__file__), ".."), path, json.dumps(job)],
                       capture_output=True, text=True)
    line = [x for x in r.stdout.splitlines() if x.startswith("R ")]
    assert line, r.stderr[-800:]
    free, ring, other_layer, own_net, vias = json.loads(line[0][2:])
    assert free >= 1.0 and other_layer >= 1.0 and own_net >= 1.0
    assert ring < 1.0 and vias < 1.0
