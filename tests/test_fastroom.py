"""The room a placement of the native placer must leave on synthetic boards: for the spokes and vias of its pads, for the width of a
heavy supply between its source and its load, and in the cells of the congestion check."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import autoroute as AR, fastplace as F, routediag as RD
from fastkit import (AREA, FAST, ROOM, SUPPLY, big, broken, chip, circuit, cons_of, corridor, grid, needs_pcbnew, needs_rust,   # noqa: F401
                     one_engine, solved)                                                                  # (one_engine: a fixture)


@needs_rust
def test_the_result_does_not_crowd_the_cells_of_the_congestion_check(tmp_path):
    """The engine prices channels as the check counts them; with area smeared over the net boxes it packed tighter than the check allows."""
    from fluxplace import preroute as PR
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    N, _s, _r = solved(B, cons_of(), tmp_path)
    assert not [x for x in PR.run(N, cons_of(), None)[0] if x["code"] == "CONGESTION"]


# ---------------------------------------------------------------- room a placement must leave for spokes and vias


def without_needs(B, cons, tmp_path):
    """The engine's result when the room is not asked for: what the rule is for."""
    text, refs = F.export(B, cons)
    sols, _res = F.solve("".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("NEED")), refs, F.config(cons), str(tmp_path))
    return F.moved_board(B, F.poses(B, sols[0]["at"]))


@needs_rust
def test_a_pad_in_a_copper_area_keeps_two_sides_free_for_its_spokes(tmp_path):
    """A pad joined to a copper area by spokes with pads of other nets on three sides gets one spoke, which KiCad reports as a starved
    thermal.  The sizes are the area's own; an area that joins its pads without spokes asks for nothing."""
    row = "".join(chip(f"C{k}", 10, 5 + k * 1.0, f"S{k}", "GND" if k == 2 else f"T{k}") for k in range(5))
    B = RD.load(g.board(tmp_path, AREA.format("", 0.3) + row, outline=(0, 0, 30, 20)))
    (nd,) = F.needs(B, ROOM)
    assert (nd["ref"], nd["pad"], nd["kind"], nd["need"], nd["layers"]) == ("C2", "2", "relief", 2, 1)
    assert len(nd["rects"]) == 3                                         # the fourth side is the part's own other pad: no placement changes it
    right = max(nd["rects"], key=lambda r: r[0])
    assert right[2] - right[0] == pytest.approx(0.3 + 0.2 + 0.2)         # the area's gap, its least width and its clearance
    wide = RD.load(g.board(tmp_path, AREA.format("", 0.5) + row, name="wide.kicad_pcb", outline=(0, 0, 30, 20)))
    assert max(r[2] - r[0] for r in F.needs(wide, ROOM)[0]["rects"]) == pytest.approx(0.5 + 0.2 + 0.2)
    solid = RD.load(g.board(tmp_path, AREA.format(" yes", 0.3) + row, name="solid.kicad_pcb", outline=(0, 0, 30, 20)))
    assert F.needs(solid, ROOM) == []
    name = F.ROOM["relief"]
    assert F.lacking(B, ROOM, [nd]) == {name: 1} and F.grade(B, ROOM, quick=True)["rules"] == {name: 1}
    N, sols, res = solved(B, ROOM, tmp_path)
    assert sols[0]["hard"] == 0 and res["drift"] < 1e-6
    assert F.grade(N, ROOM, quick=True)["rules"] == {} and not broken(N, ROOM)
    assert F.worse(F.grade(B, ROOM, quick=True), F.grade(N, ROOM, quick=True))        # a placement that takes the room away is refused


def test_a_ground_the_router_lays_asks_for_spokes_only_on_a_board_that_router_lays(tmp_path, monkeypatch):
    """A ground without an area on the board gets one from the whole-board router, with spokes at its pads.  A placement is asked to
    keep sides free for them only where the constraints of this board switch that router on (`[flow.autoroute] enable`, or the judged
    step, which routes with it), with the router's sizes.  What the router's module holds asks nothing of a board routed another
    way: the same board gives the same answer whatever ran before."""
    row = "".join(chip(f"C{k}", 10, 5 + k * 1.0, f"S{k}", "GND" if k == 2 else f"T{k}") for k in range(5))
    B = RD.load(g.board(tmp_path, row, outline=(0, 0, 30, 20)))
    relief = lambda cons: [n for n in F.needs(B, cons) if n["kind"] == "relief"]                  # noqa: E731
    who = lambda cons: [(n["ref"], n["pad"], n["need"]) for n in relief(cons)]                    # noqa: E731
    deep = lambda cons: (lambda r: r[2] - r[0])(max(relief(cons)[0]["rects"], key=lambda r: r[0]))   # noqa: E731  (the side with no pad on it)
    routed = dict(ROOM, flow=dict(ROOM["flow"], autoroute={"enable": True}))
    judged, plain_of_judged = cons_of(fast={"tournament": True}), cons_of(fast={"judged": True})
    off = dict(ROOM, flow=dict(ROOM["flow"], autoroute={"enable": False, "seconds": 5}))
    assert AR.POUR["connect"] == "thermal" and who(ROOM) == who(off) == []
    assert who(routed) == who(judged) == who(plain_of_judged) == [("C2", "2", 2)]
    name = F.ROOM["relief"]
    assert deep(routed) == pytest.approx(AR.POUR["gap"] + AR.POUR["min"] + B["clearance"])        # the router's gap and least width, the board's clearance
    assert F.grade(B, routed, quick=True)["rules"] == {name: 1} and name not in F.grade(B, ROOM, quick=True)["rules"]
    monkeypatch.setattr(AR, "POUR", dict(AR.POUR, gap=AR.POUR["gap"] + 0.4))                      # the router's sizes, read when asked
    assert deep(routed) == pytest.approx(AR.POUR["gap"] + AR.POUR["min"] + B["clearance"]) and who(ROOM) == who(off) == []
    monkeypatch.setattr(AR, "POUR", None, raising=False)                                          # a router that does not say how: no rule
    assert who(routed) == who(judged) == []


@needs_rust
def test_a_pad_whose_net_lies_on_another_layer_keeps_room_for_its_via(tmp_path):
    """A small pad of a supply that is laid as an area on another layer needs a via of the board's own size beside it."""
    cons = dict(ROOM, power={"VCC": {"pour": True}})
    body = grid(("X", "VCC")) + chip("C9", 25, 15, "VCC", "Y")
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 30, 20)))
    nd = F.needs(B, cons)
    assert [(n["ref"], n["pad"], n["kind"], n["need"], n["layers"]) for n in nd] == [("C11", "2", "via", 1, 3), ("C9", "1", "via", 1, 3)]
    side = nd[0]["rects"][0][2] - nd[0]["rects"][0][0]
    assert side == pytest.approx(0.45 + 2 * B["clearance"])              # the least via of the plan and the board's clearance
    pad = next(q for q in B["parts"]["C11"]["pads"] if q["num"] == "2")    # no via touches a pad, its own neither: the escape plan sets none there
    assert all(max(abs((r[0] + r[2]) / 2 - pad["x"]) - pad["ex"], abs((r[1] + r[3]) / 2 - pad["y"]) - pad["ey"]) >= side / 2 - 1e-9 for r in nd[0]["rects"])
    name = F.ROOM["via"]
    assert F.lacking(B, cons, nd) == {name: 1}
    N, sols, res = solved(B, cons, tmp_path)
    assert sols[0]["hard"] == 0 and res["drift"] < 1e-6 and F.lacking(N, cons, F.needs(N, cons)) == {} and not broken(N, cons)
    W = without_needs(B, cons, tmp_path)
    assert F.lacking(W, cons, F.needs(W, cons)) == {name: 1}
    # what parts that cannot move take from each other is counted by the judge but is nothing the search can be blamed for
    L = RD.load(g.board(tmp_path, grid(("X", "VCC"), locked=True) + chip("C9", 25, 15, "VCC", "Y"), name="locked.kicad_pcb", outline=(0, 0, 30, 20)))
    M, sols, _res = solved(L, cons, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(M, cons, F.needs(M, cons)) == {name: 1}
    assert not F.worse(F.grade(M, cons, quick=True), F.grade(L, cons, quick=True))


@needs_rust
def test_a_net_tie_keeps_room_for_a_via_of_each_of_its_nets(tmp_path):
    """Both pads of a net tie get a via whose hole keeps the hole clearance to the bar between them."""
    body = grid(("GND", "AGND")).replace('(property "Reference" "C11"', '(net_tie_pad_groups "1, 2") (property "Reference" "C11"')
    B = RD.load(g.board(tmp_path, body + chip("C9", 25, 15, "GND", "AGND"), outline=(0, 0, 30, 20)))
    nd = [n for n in F.needs(B, ROOM) if n["kind"] == "tie"]
    assert [(n["ref"], n["pad"], n["need"], n["layers"]) for n in nd] == [("C11", "1", 1, 3), ("C11", "2", 1, 3)]
    keep = B["hole_clearance"] + 0.2 / 2                                 # the project's hole clearance and half its via drill
    bar = (11.9 - 0.75, 6.0 - 0.25, 11.9 + 0.75, 6.0 + 0.25)            # between the two pads, their copper included
    for n in nd:
        for r in n["rects"]:
            cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            assert not (bar[0] - keep < cx < bar[2] + keep and bar[1] - keep < cy < bar[3] + keep), r
    name = F.ROOM["tie"]
    assert F.lacking(B, ROOM, F.needs(B, ROOM)) == {name: 2}
    N, sols, _res = solved(B, ROOM, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(N, ROOM, F.needs(N, ROOM)) == {} and not broken(N, ROOM)
    W = without_needs(B, ROOM, tmp_path)
    assert F.lacking(W, ROOM, F.needs(W, ROOM)) == {name: 2}


# ---------------------------------------------------------------- the width of a heavy supply between its source and its load


@needs_rust
@needs_pcbnew
def test_parts_leave_the_way_of_a_heavy_supply(tmp_path):
    """The copper of a supply needs its width from the source to the load.  Parts that stand in it are moved out; the wiring cost alone
    leaves them there.  The width comes from the supply's declared current."""
    from fluxplace import power as PW
    B = RD.load(g.four_layers(g.board(tmp_path, corridor(), outline=(0, 0, 40, 30))))
    (w,) = F.ways(B, SUPPLY)
    r = PW.rail(SUPPLY, "VBUS", layers=2)
    assert (w["a"], w["b"], w["pa"], w["pb"], w["la"] & w["lb"]) == ("J1", "U2", (5.0, 15.0), (35.0, 15.0), 1)
    assert w["width"] == pytest.approx(PW._ceil05(PW.ipc2221_width_mm(6, r["rise_c"], r["oz_outer"], False))) and w["width"] > 2
    ((_w, free),) = F.narrowed(B, SUPPLY)
    assert free < w["width"] and F.grade(B, SUPPLY, quick=True)["rules"][F.WAY] == 1
    for seed in range(1, 6):
        cons = dict(SUPPLY, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
        N, sols, res = solved(B, cons, tmp_path)
        assert sols[0]["hard"] == 0 and res["drift"] < 1e-6, seed
        assert F.narrowed(N, cons) == [] and F.WAY not in F.grade(N, cons, quick=True)["rules"] and not broken(N, cons), seed
    text, refs = F.export(B, SUPPLY)
    sols, _res = F.solve("".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("WAY")), refs, F.config(SUPPLY), str(tmp_path))
    assert F.narrowed(F.moved_board(B, F.poses(B, sols[0]["at"])), SUPPLY)                 # without the rule they stay in the way
    assert F.worse(F.grade(B, SUPPLY, quick=True), F.grade(N, SUPPLY, quick=True))         # and a placement that narrows a supply is refused
    # parts that cannot move: counted by the judge, not held against the search
    L = RD.load(g.four_layers(g.board(tmp_path, corridor(locked=True) + chip("R9", 30, 5, "X1", "X2"), name="locked.kicad_pcb", outline=(0, 0, 40, 30))))
    M, sols, _res = solved(L, SUPPLY, tmp_path)
    assert sols[0]["hard"] == 0 and len(F.narrowed(M, SUPPLY)) == 1
    assert not F.worse(F.grade(M, SUPPLY, quick=True), F.grade(L, SUPPLY, quick=True))


@needs_pcbnew
def test_the_ends_of_a_supply_come_from_what_is_declared(tmp_path, monkeypatch):
    """No current, no way: a load without a declared current is left out, not guessed.  The supply planner's list is what is used
    (its rows: SRC net part, LOAD net part amps); the planner reads the board with KiCad, so the board is one KiCad loads."""
    import types
    B = RD.load(g.four_layers(g.board(tmp_path, corridor(), outline=(0, 0, 40, 30))))
    assert F.ways(B, dict(SUPPLY, dcdrop=[])) == [] and F.ways(B, dict(SUPPLY, power={"VBUS": {"source": "J1", "pour": True}})) == []
    seen = []
    stub = types.SimpleNamespace(terminals=lambda board, cons, layers=None: seen.append(board) or ["SRC VBUS J1", "LOAD VBUS U2 6.0000", "LOAD VBUS R0 ?"])
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", stub)
    monkeypatch.setattr(sys.modules["fluxplace"], "supplyplan", stub, raising=False)   # (an import that was made before stays on the package)
    assert [(w["a"], w["b"], w["amps"]) for w in F.ways(B, dict(SUPPLY, dcdrop=[]))] == [("J1", "U2", 6.0)] and seen == [B["file"]]


def switch(ref, x, y, **kw):
    """A power switch: two heavy supplies leave on one edge with the small boost pin between them, an exposed pad lies under the body."""
    nets = ["VIN", "VIN", "BOOT", "SW", "SW", "GND", "EN", "FB", "PG", "GND"]
    pads = [g.pad(str(i + 1), -2.0 if i < 5 else 2.0, ((i if i < 5 else 9 - i) - 2) * 0.5, n, 0.8, 0.3) for i, n in enumerate(nets)]
    return g.fp(ref, x, y, pads + [g.pad("11", 0, 0, "GND", 2.4, 2.0)], court=(-2.7, -1.6, 2.7, 1.6), **kw)


def boost(side="B", **cap):
    """The switch between its source J1 and its load U5, and the boost capacitor straight behind the boost pin."""
    return big("J1", 5, 6, "VIN") + big("U5", 5, 14, "SW") + switch("U1", 20, 10, locked=True) + chip("C1", 18.5, 10.25, "BOOT", "SW", side=side, **cap)


HEAVY = dict(ROOM, power={"VIN": {"current_a": 9, "source": "J1", "pour": True}, "SW": {"current_a": 9, "source": "U1", "pour": True}},
             dcdrop=[{"net": "VIN", "from": "J1", "to": "U1", "current_a": 9}, {"net": "SW", "from": "U1", "to": "U5", "current_a": 9}])


@needs_rust
@needs_pcbnew
def test_a_small_net_on_both_faces_keeps_a_via_place_outside_the_heavy_supplies(tmp_path):
    """A pin between two heavy supplies, its capacitor behind it on the other face: every place for the one via the net needs lies in the
    width one of the supplies needs.  That is a fault of the placement, seen before any routing, and the capacitor is moved."""
    B = RD.load(g.four_layers(g.board(tmp_path, boost(), outline=(0, 0, 30, 20))))
    assert sorted((w["net"], w["a"], w["b"]) for w in F.ways(B, HEAVY)) == [("SW", "U1", "U5"), ("VIN", "J1", "U1")]
    nd = F.needs(B, HEAVY)
    assert [(n["ref"], n["pad"], n["side"], n["group"], n["need"]) for n in nd if n["kind"] == "hop"] == [("C1", "1", 2, "BOOT", 1), ("U1", "3", 1, "BOOT", 1)]
    assert all(n["rects"] for n in nd if n["kind"] == "hop")             # the part's own copper leaves places: it is the supplies that take them
    name = F.ROOM["hop"]
    assert F.lacking(B, HEAVY, nd) == {name: 1} and F.grade(B, HEAVY, quick=True)["rules"][name] == 1
    assert F.lacking(B, dict(HEAVY, dcdrop=[]), F.needs(B, dict(HEAVY, dcdrop=[]))) == {}          # no declared current, no width, no fault
    for seed in range(1, 6):
        cons = dict(HEAVY, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
        N, sols, res = solved(B, cons, tmp_path)
        assert sols[0]["hard"] == 0 and res["drift"] < 1e-6, seed
        assert F.lacking(N, cons, F.needs(N, cons)) == {} and F.narrowed(N, cons) == [] and not broken(N, cons), seed
    W = without_needs(B, HEAVY, tmp_path)
    assert name in F.lacking(W, HEAVY, F.needs(W, HEAVY))                # without the record the capacitor stays where no via can stand
    assert F.worse(F.grade(B, HEAVY, quick=True), F.grade(N, HEAVY, quick=True))
    # a capacitor that cannot move: counted by the judge, not held against the search
    L = RD.load(g.four_layers(g.board(tmp_path, boost(locked=True) + chip("R9", 25, 4, "EN", "PG"), name="locked.kicad_pcb", outline=(0, 0, 30, 20))))
    M, sols, _res = solved(L, HEAVY, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(M, HEAVY, F.needs(M, HEAVY)) == {name: 1}
    assert not F.worse(F.grade(M, HEAVY, quick=True), F.grade(L, HEAVY, quick=True))


@needs_rust
@needs_pcbnew
def test_a_part_that_may_turn_over_is_asked_for_the_via_only_on_the_other_face(tmp_path):
    """On the face of its pin the capacitor needs no via: the judge asks for none.  The search knows the need for the case that it turns
    the part over, and whether it moves or turns it, the result has a place for every via it needs."""
    turn = dict(HEAVY, placement={"side": {"flip_cost": 0.0}})
    for side in "FB":
        B = RD.load(g.four_layers(g.board(tmp_path, boost(side=side), name=side + ".kicad_pcb", outline=(0, 0, 30, 20))))
        hop = [n for n in F.needs(B, turn) if n["kind"] == "hop"]
        assert bool(hop) == (side == "B")                                 # what the judge counts: the faces as they are
        text, _refs = F.export(B, turn)
        groups = {ln.split()[5] for ln in text.splitlines() if ln.startswith("NEED")}
        assert groups == {"-1", "0"}                                     # what the search is told: the net's via, whichever face the part ends on
        assert {ln.split()[5] for ln in F.export(B, HEAVY)[0].splitlines() if ln.startswith("NEED")} == ({"-1", "0"} if side == "B" else {"-1"})
        for seed in (1, 2, 3):
            cons = dict(turn, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
            N, sols, res = solved(B, cons, tmp_path)
            assert sols[0]["hard"] == 0 and res["drift"] < 1e-6 and F.lacking(N, cons, F.needs(N, cons)) == {} and not broken(N, cons), (side, seed)
