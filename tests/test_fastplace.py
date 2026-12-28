"""The native annealing placer (fastplace.py, native/fastplace.rs) on synthetic boards: what may not move does not move, no rule is
broken, and intent and decoupling are honoured.  The other files of the placer: test_fastfaces.py (two faces), test_faststep.py (the
step and its judge), test_fastresult.py (what a result is), test_fastroom.py (room for spokes, vias and supplies), test_fastrepair.py
(repair and hard distances), test_fastplan.py (fan-out plan and exact check), test_fastneat.py (neatness)."""
import json
import math
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, geom as GM, intent as IT, legality as LGL, routediag as RD
from fastkit import FAST, broken, chip, circuit, cons_of, dist, needs_rust, one_engine, quad, solved   # noqa: F401  (one_engine: a fixture)


@needs_rust
def test_off_without_the_constraint(tmp_path):
    p = g.board(tmp_path, circuit(12), outline=(0, 0, 50, 40))
    before = open(p).read()
    assert F.stage_step(p, {}) is None and F.stage_step(p, {"flow": {"fastplace": {"seconds": 1}}}) is None
    assert open(p).read() == before and os.listdir(tmp_path) and not list(tmp_path.glob("*.fastplace.json"))


@needs_rust
def test_forty_parts_beat_the_grid_and_keep_every_rule(tmp_path):
    p = g.board(tmp_path, circuit(), outline=(0, 0, 50, 40))
    B0, cons = RD.load(p), cons_of()
    assert len(B0["parts"]) == 40 and not broken(B0, cons)
    rec = F.stage_step(p, cons)
    B = RD.load(p)
    assert rec["status"] == "placed", rec["line"]
    assert rec["after"]["score"] < 0.8 * rec["before"]["score"] and rec["after"]["hpwl_mm"] < 0.7 * rec["before"]["hpwl_mm"]
    assert not broken(B, cons) and not [x for x in LGL.collisions(B, cons) if x["level"] == "FAIL"]
    assert F.worse(rec["after"], rec["before"]) == []
    u, v = B0["parts"]["U1"], B["parts"]["U1"]                              # locked: neither moved nor turned
    assert v["pos"] == u["pos"] and v["angle"] == u["angle"] and v["side"] == u["side"]
    assert json.load(open(p[:-len(".kicad_pcb")] + ".fastplace.json"))["status"] == "placed"


@needs_rust
def test_locks_from_the_constraints_hold_with_their_angle(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(20, locked=False), outline=(0, 0, 50, 40)))
    p = B["parts"]["U2"]
    cons = cons_of(lock={"at": {"U2": [*p["pos"], p["angle"]]}}, placement={"fixed": ["C1"]})
    N, _s, _r = solved(B, cons, tmp_path)
    for r in ("U2", "C1"):
        assert N["parts"][r]["pos"] == B["parts"][r]["pos"] and N["parts"][r]["angle"] == B["parts"][r]["angle"]
    assert N["parts"]["U3"]["pos"] != B["parts"]["U3"]["pos"]


@needs_rust
def test_nothing_in_a_keepout_or_a_cut_out(tmp_path):
    edge = "".join(f'(gr_rect (start {a} {b}) (end {c} {d}) (layer "Edge.Cuts"))\n' for a, b, c, d in ((0, 0, 50, 40), (20, 15, 30, 25)))
    body = circuit(24, locked=False)
    p = g.board(tmp_path, body, outline=(0, 0, 50, 40), edge=edge)
    B, cons = RD.load(p), cons_of(keepout=[{"rect": [0, 0, 12, 40], "side": "both", "name": "strip"}])
    text, refs = F.export(B, cons)
    sols = F.solve(text, refs, F.config(cons), str(tmp_path))[0]
    assert len(sols) == FAST["starts"]
    for s in sols:                                                          # every start, from one run
        N = F.moved_board(B, F.poses(B, s["at"]))
        assert s["hard"] == 0 and not broken(N, cons)
        for r, q in N["parts"].items():
            assert q["court"][0] >= 12 - 1e-3, r
            assert not GM.overlap(q["court"], (20, 15, 30, 25), -0.001), r


def test_the_engine_measures_near_on_the_same_pads_as_the_gate(tmp_path):
    """A capacitor on a rail of many pads: the engine gets the supply pads only, as the gate measures them."""
    many = "".join(chip(f"C{k + 10}", 4 + 3 * k, 36, "VDD", "GND") for k in range(14))
    B = RD.load(g.board(tmp_path, quad("U1", 20, 20, ["VDD", "A", "GND", "B"]) + chip("C1", 30, 20, "GND", "VDD") + many, outline=(0, 0, 50, 40)))
    cons = cons_of(intent={"near": [{"name": "n", "refs": ["C1"], "to": "U1", "max_mm": 2.0, "hard": True}]})
    nets = IT.common_nets(B["parts"]["C1"]["pads"], B["parts"]["U1"]["pads"], IT._signal_nets(B))
    assert nets == {"VDD"} and IT.link(B, "C1", "U1")[1]["net"] == "VDD"


@needs_rust
def test_near_away_and_region_are_honoured(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(24), outline=(0, 0, 50, 40)))
    cons = cons_of(intent={"near": [{"name": "n", "refs": ["R1"], "to": "U1", "max_mm": 4.0, "hard": True}],
                           "away": [{"name": "a", "a": ["U2"], "b": ["U3"], "min_mm": 15.0}],
                           "region": [{"name": "r", "rect": [0, 20, 20, 40], "keep": "in", "refs": ["U4"]},
                                      {"name": "free", "rect": [30, 0, 50, 12], "side": "F"}]})
    N, _s, _r = solved(B, cons, tmp_path)
    rows = [r for r in IT.check(N, cons, None) if r["kind"] in ("near", "away", "region")]
    assert len(rows) >= 4 and all(r["met"] for r in rows), [r for r in rows if not r["met"]]
    assert dist(N, "R1", "U1") <= 4.0 and not broken(N, cons)


@needs_rust
def test_height_limits_a_region(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(16, size=(30, 24), locked=False), outline=(0, 0, 30, 24)))
    cons = cons_of(placement={"heights": {"U*": 3.0, "R*": 0.5, "C*": 0.5}, "height_region": [{"rect": [0, 0, 15, 24], "side": "F", "max_height_mm": 1.0}]})
    N, _s, _r = solved(B, cons, tmp_path)
    assert all(N["parts"][f"U{k}"]["court"][0] >= 15 - 1e-3 for k in (1, 2, 3, 4))
    F_, _s, _r = solved(B, cons_of(), tmp_path)
    assert any(F_["parts"][f"U{k}"]["court"][0] < 15 for k in (1, 2, 3, 4))              # without the limit they use that half


@needs_rust
def test_a_capacitor_ends_beside_its_pin(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40)))
    N, _s, _r = solved(B, cons_of(), tmp_path)
    for k in range(1, 5):
        cap = N["parts"][f"C{k}"]["pads"][0]
        best = min(math.hypot(cap["x"] - q["x"], cap["y"] - q["y"]) for u in range(1, 5) for q in N["parts"][f"U{u}"]["pads"] if q["net"] == "VDD")
        assert best < 3.0, (k, best)


@needs_rust
def test_a_separation_from_a_named_keepout_is_kept(tmp_path):
    from fluxplace import budget as BG
    B = RD.load(g.board(tmp_path, circuit(16, size=(40, 30), locked=False), outline=(0, 0, 40, 30)))
    cons = cons_of(separation=[{"name": "ant", "a": ["keepout:ant"], "b": ["U*"], "min_mm": 12.0, "hard": True}],
                   placement={"keepout": {"ant": {"rect": [0, 0, 6, 30], "layers": "all", "source": "test"}}})
    N, _s, _r = solved(B, cons, tmp_path)
    assert [r["verdict"] for r in BG.separation_rows(N, cons)] == ["ok"], BG.separation_rows(N, cons)
    assert "separation" in F.grade(B, cons)["rules"] and "separation" not in F.grade(N, cons)["rules"]


@needs_rust
def test_the_engine_is_built_where_the_cache_says(tmp_path):
    """The tests share one build for a session (fastkit.one_engine); this one builds the engine cold, into a cache of its own."""
    exe = F.binary(str(tmp_path / "own"))
    assert os.path.dirname(exe) == str(tmp_path / "own") and os.listdir(tmp_path / "own") == [os.path.basename(exe)]
    assert exe != F.binary() and F.binary(str(tmp_path / "own")) == exe
    (tmp_path / "in.txt").write_text("RULE 0.2 0.25 0.3 2 0.1 2 0.35\nOUTLINE 0 0 10 10 1\n")
    run = subprocess.run([exe, str(tmp_path / "in.txt"), str(tmp_path / "out.sol")], capture_output=True, text=True)
    assert run.returncode == 0 and run.stdout.strip() == "result movable 0"
