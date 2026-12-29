"""coplace: routing that may move parts.  Every board here is synthetic; KiCad's own check is the judge."""
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import autoroute as AR, coplace as CP

needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")
pytestmark = [needs_rust, needs_cli]
AREA = ('(zone (net 0) (net_name "") (layers {on}) (name "{name}") (hatch edge 0.5) (keepout (tracks {tracks}) (vias not_allowed) '
        '(pads allowed) (copperpour allowed) (footprints allowed)) (polygon (pts (xy 0 0) (xy {x} 0) (xy {x} {y}) (xy 0 {y}))))\n')
NO_VIAS = dict(on='"F.Cu" "B.Cu"', name="no vias", tracks="allowed")
NO_BACK = dict(on='"B.Cu"', name="no copper on the back", tracks="not_allowed")


def make(tmp_path, body, size, edge=0.5, areas=(NO_VIAS, NO_BACK), dru="", outline=None, classes=()):
    """A two layer board with its rules.  The areas forbid vias and copper on the back, so that what cannot pass on the front cannot
    pass at all."""
    pts = outline or [(0, 0), (size[0], 0), size, (0, size[1])]
    lines = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n' for a, b in zip(pts, pts[1:] + pts[:1]))
    p = PG.board(tmp_path, body + "".join(AREA.format(x=size[0], y=size[1], **a) for a in areas), edge=lines)
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    open(p, "w").write(t.replace(old, '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (29 "B.CrtYd" user))', 1))
    cls = {"name": "Default", "track_width": 0.2, "clearance": 0.2, "via_diameter": 0.6, "via_drill": 0.3, "diff_pair_gap": 0.25, "diff_pair_width": 0.2}
    least = {"min_clearance": 0.2, "min_track_width": 0.2, "min_via_diameter": 0.6, "min_through_hole_diameter": 0.3, "min_hole_clearance": 0.25,
             "min_hole_to_hole": 0.25, "min_copper_edge_clearance": edge, "min_via_annular_width": 0.125}
    with open(p[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        json.dump({"board": {"design_settings": {"rules": least}}, "net_settings": {
            "classes": [cls] + [dict(cls, name=n, **own) for n, own in classes], "netclass_patterns": [{"netclass": n, "pattern": n} for n, _ in classes]}}, f)
    if dru:                                                            # for the judge only: a rule like this one the engines refuse
        open(p + ".judge", "w").write("(version 1)\n" + dru)
    return p


def part(ref, x, y, pads, **kw):
    """A part with a courtyard round its pads (KiCad reads it 0.095 mm off the pads); pads = (number, dx, dy, net, width, height)."""
    x0, y0 = min(p[1] - p[4] / 2 for p in pads) - 0.05, min(p[2] - p[5] / 2 for p in pads) - 0.05
    x1, y1 = max(p[1] + p[4] / 2 for p in pads) + 0.05, max(p[2] + p[5] / 2 for p in pads) + 0.05
    return PG.fp(ref, x, y, [PG.pad(*p) for p in pads], court=(round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)), **kw)


def judge(path, board):
    """KiCad's verdict: {type: count} of all errors, and the open connections."""
    if os.path.exists(board + ".judge"):
        shutil.copy(board + ".judge", path[:-len("kicad_pcb")] + "kicad_dru")
    rep = path + ".json"
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-error", "--output", rep, path], check=True, capture_output=True)
    d = json.load(open(rep))
    n = {}
    for v in d["violations"]:
        if not v["type"].startswith("lib_footprint"):
            n[v["type"]] = n.get(v["type"], 0) + 1
    return n, len(d["unconnected_items"])


def sidecars(src, dst):
    for ext in ("kicad_pro", "kicad_dru"):
        if os.path.exists(src[:-len("kicad_pcb")] + ext):
            shutil.copy(src[:-len("kicad_pcb")] + ext, dst[:-len("kicad_pcb")] + ext)


def old_router(board, tmp_path, power=None):
    """The router of today, parts fixed. -> (its status, KiCad's verdict or None when it wrote no board)."""
    work = tmp_path / "old"
    work.mkdir(exist_ok=True)
    out = str(work / "out.kicad_pcb")
    cons = {"flow": {"autoroute": {"enable": True, "threads": 4, "seconds": 40, "seed": 1}}, "power": power or {}}
    r = AR.repair(board, out, cons, str(work))
    return r, judge(out, board) if os.path.exists(out) else None


def new_router(board, tmp_path, rules, name="new", **budget):
    work = tmp_path / name
    work.mkdir(exist_ok=True)
    out = str(work / "out.kicad_pcb")
    rep = CP.run(board, out, {"placement": {"edge_clearance_mm": rules.get("margin", 0.3)}}, rules=rules, check=True, **budget)
    if rep["status"] != "cured":                                       # nothing better was found: nothing is written
        assert not os.path.exists(out)
        shutil.copy(board, out)
        sidecars(board, out)
    return rep, judge(out, board), out


def left(rep, what="open"):
    return {n: v[what][1] for n, v in rep["nets"].items() if v[what][1]}


def show(name, old, fixed, new):
    """One line per board for the report (pytest -s)."""
    (r, v), (rep0, v0, _), (rep, v1, _) = old, fixed, new
    print(f"\n{name}: router of today {r.get('status')} open {r.get('open')} KiCad {v} | parts fixed KiCad {v0} short {left(rep0, 'short')} | "
          f"parts movable KiCad {v1} short {left(rep, 'short')} moved {[(m['part'], m['from'], m['to']) for m in rep['moved']]} {rep['result']}")


def fence(tmp_path, locked=False, turn=0, more="", **kw):
    """A row of parts from edge to edge and X has to get through.  A track needs 0.6 mm between two pads and 0.7 mm between a pad
    and the edge; there are 0.35 mm and 0.68 mm.  The parts may only slide in their column."""
    pad1 = {0: (-0.5, 0), 90: (0, -0.5)}[turn]                         # a turned part whose pads lie as those of the others
    row = "".join(part(f"R{i}", 6, 0.93 + 0.85 * i, [("1", *pad1, f"L{i}", 0.5, 0.5), ("2", -pad1[0], -pad1[1], f"M{i}", 0.5, 0.5)], locked=locked, angle=turn) for i in range(8))
    ends = part("J1", 1.5, 3.9, [("1", 0, 0, "X", 0.8, 0.8)], locked=True) + part("J2", 10.5, 3.9, [("1", 0, 0, "X", 0.8, 0.8)], locked=True)
    rules = {"margin": 0.2, "part_gap": 0.15, "step": 0.35, "rooms": {f"R{i}": [5.1, 0, 6.9, 7.81] for i in range(8)}}
    return make(tmp_path, row + ends + more, (12, 7.81), edge=0.3, **kw), rules


def channel(tmp_path):
    """A supply that wants 1 mm has to pass a part that stands upright in a narrow board: 1.1 mm are left over and under it.  Lying
    down the part leaves 2.4 mm."""
    body = (part("J1", 1.5, 2.9, [("1", 0, 0, "VIN", 1.0, 1.0)], locked=True) + part("J2", 14.5, 2.9, [("1", 0, 0, "VIN", 1.0, 1.0)], locked=True)
            + part("J3", 4.5, 1.0, [("1", -0.5, 0, "P", 0.5, 0.5), ("2", 0.5, 0, "Q", 0.5, 0.5)], locked=True)
            + part("C1", 8, 2.9, [("1", 0, -1.0, "P", 1.0, 1.6), ("2", 0, 1.0, "Q", 1.0, 1.6)]))
    dru = '(rule "supply" (condition "A.NetName == \'VIN\'") (constraint track_width (min 1.0mm)))\n'
    return make(tmp_path, body, (16, 5.8), dru=dru), {"margin": 0.45, "widths": {"VIN": 1.0}}


def crossed(tmp_path):
    """Two equal parts stand in each other's row: A and B cross before them and again behind them, and nothing fits round a row."""
    two = lambda ref, y, a, b: part(ref, 7, y, [("1", -0.7, 0, a, 0.6, 0.6), ("2", 0.7, 0, b, 0.6, 0.6)])                 # noqa: E731
    plug = lambda ref, x, a, b: part(ref, x, 1.7, [("1", 0, -0.6, a, 0.8, 0.6), ("2", 0, 0.6, b, 0.8, 0.6)], locked=True)    # noqa: E731
    return make(tmp_path, plug("J1", 1.5, "A", "B") + plug("J2", 12.5, "AO", "BO") + two("R1", 1.1, "B", "BO") + two("R2", 2.3, "A", "AO"), (14, 3.4)), {"margin": 0.45}


def good(tmp_path):
    """Two layers, room everywhere: nothing has to move."""
    nets = ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"]
    body = PG.ic("U1", 8, 6, nets, pitch=1.0, court=(-2.6, -2.1, 2.6, 2.1))
    for i, n in enumerate(nets):
        left = i < 4
        body += part(f"R{i}", 3 if left else 13, 2.4 + 2.4 * (i if left else 7 - i), [("1", -0.6, 0, n, 0.6, 0.6), ("2", 0.6, 0, f"T{i % 2}", 0.6, 0.6)])
    return make(tmp_path, body, (16, 12), areas=()), {"margin": 0.45}


def sides(tmp_path, can_flip=("U1",)):
    """No via may be drilled, the plugs sit on the back and the part between them on the front."""
    body = (part("J1", 2, 2.5, [("1", 0, 0, "A", 0.8, 0.8)], side="B", locked=True) + part("J2", 10, 2.5, [("1", 0, 0, "B", 0.8, 0.8)], side="B", locked=True)
            + part("U1", 6, 2.5, [("1", -0.7, 0, "A", 0.6, 0.6), ("2", 0.7, 0, "B", 0.6, 0.6)]))
    return make(tmp_path, body, (12, 5), areas=(NO_VIAS,)), {"margin": 0.45, "can_flip": list(can_flip)}


def cured(tmp_path, board, rules, name, power=None):
    old, fixed, new = old_router(board, tmp_path, power), new_router(board, tmp_path, rules, "fixed", steps=0), new_router(board, tmp_path, rules)
    show(name, old, fixed, new)
    return old, fixed, new


def slid(rep):
    """The parts that moved and the ways they went."""
    return sorted(m["part"] for m in rep["moved"]), {round(float(m["to"].split()[1]) - float(m["from"].split()[1]), 3) for m in rep["moved"]}


def test_one_part_of_a_row_steps_aside_to_let_a_net_through(tmp_path):
    board, rules = fence(tmp_path)
    (r, v), (rep0, v0, _), (rep, v1, _) = cured(tmp_path, board, rules, "fence")
    assert r["status"] != "ran" and (v is None or v[1] > 0), "the board is no proof: the router of today finishes it"
    assert v0 == ({}, 1) and left(rep0) == {"X": 1}
    assert v1 == ({}, 0) and not left(rep)
    assert len(rep["moved"]) == 1 and abs(slid(rep)[1].pop()) == 0.35, "one part a step aside is enough"
    assert all(m["from"].split()[0] == m["to"].split()[0] for m in rep["moved"])


def test_a_part_turns_to_give_a_supply_its_width(tmp_path):
    board, rules = channel(tmp_path)
    (r, v), (rep0, v0, _), (rep, v1, _) = cured(tmp_path, board, rules, "channel", power={"VIN": {"width_mm": 1.0}})
    assert v is None or v != ({}, 0), "the board is no proof: the router of today lays the full width"
    assert v0[0].get("track_width") and left(rep0, "short")["VIN"] > 0
    assert v1 == ({}, 0) and not left(rep, "short") and [m["part"] for m in rep["moved"]] == ["C1"]


def test_two_equal_parts_swap_to_uncross_their_nets(tmp_path):
    board, rules = crossed(tmp_path)
    (r, v), (rep0, v0, _), (rep, v1, _) = cured(tmp_path, board, rules, "crossed")
    assert r["status"] != "ran" and (v is None or v[1] > 0), "the board is no proof: the router of today finishes it"
    assert v0[1] > 0
    assert v1 == ({}, 0) and sorted(m["part"] for m in rep["moved"]) == ["R1", "R2"]


def test_a_good_board_stays_as_it_is(tmp_path):
    board, rules = good(tmp_path)
    (r, v), (rep0, v0, out0), (rep, v1, out1) = cured(tmp_path, board, rules, "good")
    assert r["status"] == "ran" and v == ({}, 0)
    assert v0 == ({}, 0) and v1 == ({}, 0)
    assert rep["moved"] == [] and rep["result"]["tried"] == 0
    assert open(os.path.join(os.path.dirname(out0), "coplace.sol")).read() == open(os.path.join(os.path.dirname(out1), "coplace.sol")).read()


def test_a_part_goes_to_the_other_side_only_where_that_is_allowed(tmp_path):
    board, rules = sides(tmp_path)
    (r, v), (rep0, v0, _), (rep, v1, _) = cured(tmp_path, board, rules, "sides")
    assert r["status"] != "ran" and v0 == ({}, 2)
    assert v1 == ({}, 0) and [(m["part"], m["to"].split()[3]) for m in rep["moved"]] == [("U1", "back")]
    (tmp_path / "second").mkdir()
    board, rules = sides(tmp_path / "second", can_flip=())
    rep, v, _ = new_router(board, tmp_path, rules, "stays")
    assert rep["moved"] == [] and v == ({}, 2)


def test_a_group_slides_as_one(tmp_path):
    board, rules = fence(tmp_path)
    rules["groups"], rules["fixed"] = [["R0", "R1", "R2", "R3"]], ["R4", "R5", "R6", "R7"]
    rep, v, _ = new_router(board, tmp_path, rules)
    assert v == ({}, 0) and slid(rep) == (["R0", "R1", "R2", "R3"], {-0.35})


def test_a_part_that_would_run_into_its_neighbour_takes_it_along(tmp_path):
    board, rules = fence(tmp_path)
    rules["fixed"], rules["part_gap"] = ["R0", "R1"], 0.2              # the row can open below R1 only, and no two may close up: all below give way
    rep, v, _ = new_router(board, tmp_path, rules)
    parts, ways = slid(rep)
    assert v == ({}, 0) and len(ways) == 1 and "R0" not in parts and "R1" not in parts


def test_locked_parts_stay_and_the_net_stays_open(tmp_path):
    board, rules = fence(tmp_path, locked=True)
    rep, v, _ = new_router(board, tmp_path, rules)
    assert rep["moved"] == [] and left(rep) == {"X": 1} and v == ({}, 1)


def test_a_keep_out_holds_against_the_move_that_would_cure(tmp_path):
    board, rules = fence(tmp_path)
    rules["keep"] = [[1, 0, [5.1, 0, 6.9, 0.55]], [1, 0, [5.1, 7.26, 6.9, 7.81]]]          # the two strips the row would slide into
    rep, v, _ = new_router(board, tmp_path, rules)
    assert rep["moved"] == [] and left(rep) == {"X": 1} and v == ({}, 1)


def test_same_input_and_seed_give_the_same_board(tmp_path):
    board, rules = fence(tmp_path)
    sols = []
    for k in range(2):
        new_router(board, tmp_path, rules, f"run{k}", seed=3)
        sols.append(open(tmp_path / f"run{k}" / "coplace.sol").read())
    assert sols[0] == sols[1] and "PART" in sols[0]


def test_a_budget_in_steps_ends_the_work_with_a_legal_board(tmp_path):
    board, rules = fence(tmp_path)
    rep, v, _ = new_router(board, tmp_path, rules, steps=1)
    assert rep["result"]["tried"] <= 1 and v[0] == {}


def test_without_a_compiler_the_call_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(CP, "binary", lambda cache=None: None)
    board, rules = good(tmp_path)
    assert CP.run(board, str(tmp_path / "out.kicad_pcb"), {"flow": {}}, rules=rules)["status"] == "skipped"


def by_loop(tmp_path, board, c, name="w", **rules):
    """The window as the loop asks for it: what the constraints hold comes from the constraints alone."""
    from fluxplace import looppieces as LP
    (tmp_path / name).mkdir()
    files = LP.Files(str(tmp_path / name))
    files.start(board)
    sc = files.scene(board, dict({"placement": {"edge_clearance_mm": 0.2}}, **c))
    sc.rules = dict(rules, step=0.35)
    return CP.cure(sc, files.new(), (0, 0, 12, 7.81), ["X"], files.work, check=True)


ROW = [f"R{i}" for i in range(8)]
OF_ROW = {r: [6.0, round(0.93 + 0.85 * i, 2)] for i, r in enumerate(ROW)}
HOLDS = {
    "placement fixed": {"placement": {"edge_clearance_mm": 0.2, "fixed": ROW}},
    "lock.at": {"lock": {"at": OF_ROW}},
    "a rigid group": {"intent": {"group": [{"name": "row", "refs": ROW}]}},
}


@pytest.mark.parametrize("hold", [None] + sorted(HOLDS))
def test_what_the_constraints_hold_is_not_moved(tmp_path, hold):
    board, _ = fence(tmp_path)
    rep = by_loop(tmp_path, board, HOLDS.get(hold, {}))
    if hold is None:                                                   # the proof that it is the hold that keeps the others
        assert rep["status"] == "cured" and rep["moved"]
    else:
        assert rep["status"] == "nothing" and rep["moved"] == [] and {rep["still"][r] for r in ROW} == {"held by the constraints"}


@pytest.mark.parametrize("name,near,cures", [("tight", 0.0, False), ("loose", 0.5, True)])
def test_a_hard_near_distance_holds_after_the_move(tmp_path, name, near, cures):
    """Every part of the row is as far from its plug as it may be, or has half a millimetre left: a step aside only takes it further
    off, the plugs being in the middle of the row."""
    import math
    from fluxplace import intent as IT, routediag as RD
    board, _ = fence(tmp_path)
    P = RD.load(board)["parts"]
    pads = lambda r: [(p["x"], p["y"]) for p in P[r]["pads"]]                                      # noqa: E731
    now = {r: min(math.dist(a, b) for a in pads(r) for b in pads("J1")) for r in ROW}
    c = {"intent": {"near": [{"name": r, "refs": [r], "to": "J1", "max_mm": round(now[r] + near + 0.001, 3), "hard": True} for r in ROW]}}
    assert not [r for r in IT.check(RD.load(board), c, None) if r["hard"] and r["met"] is False]
    rep = by_loop(tmp_path, board, c, rooms={r: [5.1, 0, 6.9, 3.9] if i < 4 else [5.1, 3.9, 6.9, 7.81] for i, r in enumerate(ROW)})
    assert (rep["status"] == "cured") == cures, rep["moved"]


@pytest.mark.parametrize("off,cures", [(0.0, False), (-0.05, True)])
def test_a_hard_away_distance_holds_after_the_move(tmp_path, off, cures):
    """A small mark beside each end of the row: a part that steps to the edge comes nearer to it."""
    from fluxplace import intent as IT, routediag as RD
    marks = "".join(part(ref, 7.2, y, [("1", 0, 0, ref, 0.2, 0.1)], locked=True) for ref, y in (("M1", 0.36), ("M2", 7.45)))
    board, rules = fence(tmp_path, more=marks)
    B = RD.load(board)
    rows = lambda least: [{"name": f"{r}{m}", "a": [r], "b": [m], "min_mm": least[r, m], "hard": True} for r, m in (("R0", "M1"), ("R7", "M2"))]      # noqa: E731
    first = IT.check(B, {"intent": {"away": rows({("R0", "M1"): 0.0, ("R7", "M2"): 0.0})}}, None)
    now = {(r["name"][:2], r["name"][2:4]): r["value"] for r in first if r["kind"] == "away"}
    c = {"intent": {"away": rows({k: round(v + off, 3) for k, v in now.items()})}}
    rep = by_loop(tmp_path, board, c, rooms=rules["rooms"], fixed=ROW[1:7])
    assert (rep["status"] == "cured") == cures, (now, rep["moved"], rep["refused_moves"])


def test_a_part_does_not_drift_further_than_the_limit_from_where_the_run_began(tmp_path):
    board, rules = fence(tmp_path)
    for name, off, cures in (("near", 1.9, True), ("far", 2.0, False)):   # so far to the side it has come already
        (tmp_path / name).mkdir()
        rep = CP.run(board, str(tmp_path / name / "out.kicad_pcb"), {"placement": {"edge_clearance_mm": 0.2}}, rules=rules, check=True,
                     origins={r: (x + off, y) for r, (x, y) in OF_ROW.items()})
        assert (rep["status"] == "cured") == cures and CP.DRIFT_MM == 2.0


def test_the_outline_holds_where_it_has_a_notch(tmp_path):
    """As the keep-out: the strips over and under the row are not board."""
    x, y = 12, 7.81
    cut = [(0, 0), (5.1, 0), (5.1, 0.3), (6.9, 0.3), (6.9, 0), (x, 0), (x, y), (6.9, y), (6.9, y - 0.3), (5.1, y - 0.3), (5.1, y), (0, y)]
    board, rules = fence(tmp_path, outline=cut)
    rep, v, _ = new_router(board, tmp_path, rules)
    assert rep["moved"] == [] and left(rep) == {"X": 1} and v[1] == 1


def test_a_turned_part_moves_with_its_pads_where_the_engine_has_them(tmp_path):
    board, rules = fence(tmp_path, turn=90)
    rep, v, _ = new_router(board, tmp_path, rules)
    assert v == ({}, 0) and len(rep["moved"]) == 1


@pytest.mark.parametrize("own,cures", [({"track_width": 0.25}, True), ({"clearance": 0.25, "track_width": 0.25}, False)])
def test_a_net_keeps_the_clearance_and_width_of_its_own_class(tmp_path, own, cures):
    """One part a step aside makes 0.7 mm: room for 0.25 + 2 x 0.2, not for 0.25 + 2 x 0.25."""
    import pcbnew
    board, rules = fence(tmp_path, classes=[("X", own)])
    rules["fixed"] = ["R1", "R2", "R3", "R4", "R5", "R6"]              # only the two at the ends, one step each
    rep, v, out = new_router(board, tmp_path, rules)
    wide = {pcbnew.ToMM(t.GetWidth()) for t in pcbnew.LoadBoard(out).GetTracks() if t.GetNetname() == "X"}
    assert (v, wide, len(rep["moved"])) == ((({}, 0), {0.25}, 1) if cures else (({}, 1), set(), 0))


def detour(tmp_path, a="S1", b="S2", locked=False):
    """X has to cross a narrow board in which two tracks make a bow to the lower edge, though the straight way between their pads
    leaves room under them."""
    import pcbnew
    plug = lambda ref, x, y, n: part(ref, x, y, [("1", 0, 0, n, 0.5, 0.5)], locked=True)           # noqa: E731
    body = plug("J1", 1.5, 4, "X") + plug("J2", 10.5, 4, "X") + plug("J3", 5.6, 1, a) + plug("J4", 5.6, 2, a) + plug("J5", 6.4, 1, b) + plug("J6", 6.4, 2, b)
    board = make(tmp_path, body, (12, 5))
    bd, V = pcbnew.LoadBoard(board), lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    for net, x, s in ((a, 5.6, -1), (b, 6.4, 1)):
        way = [(x, 1), (x + 0.8 * s, 1), (x + 0.8 * s, 4.3), (x, 4.3), (x, 2)]
        for p, q in zip(way, way[1:]):
            t = pcbnew.PCB_TRACK(bd)
            t.SetStart(V(*p)), t.SetEnd(V(*q)), t.SetWidth(pcbnew.FromMM(0.2)), t.SetLayer(pcbnew.F_Cu)
            t.SetNet(bd.FindNet(net)), t.SetLocked(locked)
            bd.Add(t)
    bd.Save(board)
    return board


@pytest.mark.parametrize("why,kw", [(None, {}), ("a pair", {"a": "D+", "b": "D-"}), ("locked", {"locked": True})])
def test_copper_in_the_way_is_laid_again_unless_it_is_a_pair_or_locked(tmp_path, why, kw):
    import pcbnew
    board = detour(tmp_path, **kw)
    assert judge(str(shutil.copy(board, tmp_path / "in.kicad_pcb")), board)[1] == 1
    (tmp_path / "w").mkdir()
    out = str(tmp_path / "w" / "out.kicad_pcb")
    rep = CP.run(board, out, {"placement": {"edge_clearance_mm": 0.3}}, ["X"], check=True)
    if why is None:
        assert rep["status"] == "cured" and judge(out, board) == ({}, 0)
        assert len(pcbnew.LoadBoard(out).GetTracks()) != 8
    else:
        assert rep["status"] == "nothing" and not os.path.exists(out)


def test_a_net_that_must_stay_is_refused_by_name(tmp_path):
    board = detour(tmp_path, a="D+", b="D-")
    rep = CP.run(board, str(tmp_path / "out.kicad_pcb"), {"flow": {}}, ["D+", "D-"])
    assert rep["status"] == "refused" and "D+ is one of a pair" in rep["why"] and "D- is one of a pair" in rep["why"]


def test_a_move_a_gate_refuses_is_taken_back_and_the_part_stays(tmp_path, monkeypatch):
    """The last word on a moved board have the gates of the placement, not the engine."""
    board, rules = fence(tmp_path)
    seen = []

    def refuse(sc, out, moved):
        seen.append(set(moved))
        return [("a rule the engine does not know", set(moved))]
    monkeypatch.setattr(CP, "guard", refuse)
    rep, v, out = new_router(board, tmp_path, rules)
    assert rep["status"] == "nothing" and v == ({}, 1) and set(rep["refused_moves"]) == {"a rule the engine does not know"} and 2 <= len(seen) <= CP.GUARD_TRIES
    assert all(not a & b for i, a in enumerate(seen) for b in seen[:i])


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    """partsboards.dense laid by the whole-board engine, then small parts set a little aside, their copper left where it was.  One
    thread and more time than it needs: the same board on every machine and under every load."""
    import partsboards as PB
    d = tmp_path_factory.mktemp("dense")
    with pytest.MonkeyPatch.context() as m:                 # this fixture comes before the cache of a single test: one of its own
        m.setenv("FLUXPLACE_CACHE_HOME", str(d / "cache"))
        b, r = PB.laid(d, seconds=600, threads=1)
    assert r["status"] == "ran" and judge(b, b) == ({}, 0)
    bad = str(d / "bad.kicad_pcb")
    PB.displace(b, bad, 8)
    return bad


def test_a_dense_board_with_planes_is_cured_in_one_step_and_what_stays_stays(tmp_path, planted, monkeypatch):
    """Four layers, two planes, 118 parts, a 48-pin chip at 0.5 mm: one group step cures every fault, moving a part where copper
    alone does not do; planes, their other vias, the pair and all parts not named stay as they were."""
    import partsboards as PB
    import pcbnew
    from fluxplace import loop as L, looppieces as LP
    monkeypatch.setattr(LP, "WINDOW_S", 200.0)               # the steps bound the work of a window, not the load of the machine
    files, budget, c = LP.Files(str(tmp_path)), LP.Budget(1200), PB.cons(5)
    files.start(planted)
    hard = lambda p: [f for f in LP.report_findings(LP.kicad_reports(files)(p)) if f["hard"]]      # noqa: E731
    was = hard(planted)
    assert len(was) > 20 and len({f["rule"] for f in was}) >= 3
    res = LP._windows(files, c, 1, budget, planted, was, 3.0)
    assert [L.key(f) for f in hard(res["board"])] == [] and res["changed"]["refs"]
    a, b = pcbnew.LoadBoard(planted), pcbnew.LoadBoard(res["board"])
    at = lambda bd: {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, f.GetOrientationDegrees()) for f in bd.GetFootprints()}      # noqa: E731
    pa, pb = at(a), at(b)
    assert {r for r in pa if pa[r] != pb[r]} == set(res["changed"]["refs"])
    zones = lambda bd: sorted((z.GetNetname(), z.GetLayerName(), z.Outline().Outline(0).Area()) for z in bd.Zones())                      # noqa: E731
    lies = lambda bd, nets: {(t.GetNetname(), t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y) for t in bd.GetTracks() if t.GetNetname() in nets}   # noqa: E731
    holes = lambda bd: {(t.GetPosition().x, t.GetPosition().y) for t in bd.GetTracks() if t.GetNetname() == "GND" and t.GetClass() == "PCB_VIA"}               # noqa: E731
    assert zones(a) == zones(b) and lies(a, ("D+", "D-")) == lies(b, ("D+", "D-"))
    assert len(holes(a)) > 50 and len(holes(a) - holes(b)) <= 8        # only feeds of the eight parts set aside may have got a new hole


def test_a_feed_that_runs_into_the_other_pad_of_its_own_part_is_laid_anew(tmp_path):
    """The part was set aside earlier: its way to the ground area now crosses its other pad.  Part and feed go together, so no move
    parts them."""
    import pcbnew
    import test_looppieces as TL
    body = part("J1", 1.5, 4, [("1", 0, 0, "V", 0.8, 0.8)], locked=True) + part("C1", 6, 4, [("1", -0.6, 0, "V", 0.6, 0.6), ("2", 0.6, 0, "GND", 0.6, 0.6)])
    board = make(tmp_path, body, (12, 8), areas=())

    def lay(bd):
        TL.track(bd, "V", (1.5, 4), (5.4, 4))
        TL.track(bd, "GND", (6.6, 4), (5.6, 4.2))
        TL.track(bd, "GND", (5.6, 4.2), (5.6, 5.2))
        TL.via(bd, "GND", (5.6, 5.2))
        TL.pour(bd, "GND", (1, 1, 11, 7), 0.2, "B.Cu")
    TL.edit(board, lay)
    (tmp_path / "w").mkdir()
    out = str(tmp_path / "w" / "out.kicad_pcb")
    assert judge(str(shutil.copy(board, tmp_path / "in.kicad_pcb")), board)[0]
    rep = CP.run(board, out, {"placement": {"edge_clearance_mm": 0.3}}, ["GND"], check=True)
    assert rep["status"] == "cured" and rep["moved"] == [] and judge(out, board) == ({}, 0)
    assert len([t for t in pcbnew.LoadBoard(out).GetTracks() if t.GetClass() == "PCB_VIA"]) == 1


def test_pieces_whose_copper_only_meets_are_joined(tmp_path):
    """KiCad joins a track to a pad or a track as soon as their copper overlaps; so does the engine, and leaves them alone."""
    import test_looppieces as TL
    ends = part("J1", 2, 2, [("1", 0, 0, "V", 0.8, 0.8)], locked=True) + part("J2", 8, 2, [("1", 0, 0, "V", 0.8, 0.8)], locked=True)
    board = make(tmp_path, ends, (10, 4), areas=())
    TL.edit(board, lambda bd: (TL.track(bd, "V", (2.45, 2), (5, 2)), TL.track(bd, "V", (4.5, 2.15), (7.55, 2.15))))
    assert judge(str(shutil.copy(board, tmp_path / "in.kicad_pcb")), board)[1] == 0
    rep = CP.run(board, str(tmp_path / "out.kicad_pcb"), {"placement": {"edge_clearance_mm": 0.3}}, ["V"], check=True)
    assert rep["status"] == "nothing" and rep["start"]["open"] == 0


def test_the_hard_limit_of_a_supply_capacitor_goes_to_the_engine_as_a_distance(tmp_path):
    """The engine keeps it as it keeps a hard near distance; switched off in [intent.support] it is gone."""
    import partsboards as PB
    board = PB.dense(tmp_path)
    of = lambda c: {steps[0][0][0][0]: limit for limit, steps in CP.Scene(board, c, str(tmp_path)).limits[0]}      # noqa: E731
    got = of(PB.cons())
    assert {f"C{i}" for i in range(1, 9)} <= set(got) and all(v > 0 for v in got.values())
    assert of(PB.cons(intent={"support": {"decap_hard": False}})) == {}


def test_a_net_with_a_filled_area_is_asked_for_at_its_full_width(tmp_path):
    """Such a net is not laid anew, but it may be asked for: the index of the copper was made for the nets laid anew only, and the
    engine ended with "a class wider than the index reaches"."""
    import test_looppieces as TL
    body = part("J1", 1.5, 4, [("1", 0, 0, "V", 0.8, 0.8)], locked=True) + part("C1", 6, 4, [("1", -0.6, 0, "V", 0.6, 0.6), ("2", 0.6, 0, "GND", 0.6, 0.6)])
    board = make(tmp_path, body, (12, 8), areas=())
    TL.edit(board, lambda bd: (TL.track(bd, "V", (1.5, 4), (5.4, 4)), TL.pour(bd, "GND", (1, 1, 11, 7), 0.2, "B.Cu")))
    rep = CP.run(board, str(tmp_path / "out.kicad_pcb"), {"placement": {"edge_clearance_mm": 0.3}}, ["GND"], want={"GND": 3.0}, check=True)
    assert rep["status"] in ("cured", "nothing") and "GND" in rep["nets"], rep
