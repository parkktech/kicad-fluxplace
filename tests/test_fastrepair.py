"""The repair of the native placer (native/fastplace.rs) on synthetic boards: a hard distance is a rule from the first step and has a
move of its own, and the repair picks its parts from every kind of fault the price counts.  The runs here search nothing
(`seconds = 0`): the board as drawn, or a spring start, and the repair alone."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import budget as BG, fastplace as F, intent as IT, routediag as RD
from fastkit import SUPPLY, broken, chip, circuit, cons_of, corridor, dist, grid, needs_pcbnew, needs_rust, one_engine, planned, quad, solved   # noqa: F401  (one_engine: a fixture)

REPAIR = {"seconds": 0, "threads": 1, "tidy": False}


def repaired(B, cons, tmp_path, kind=0):
    """The board after the repair alone, from the board as drawn (0) or a spring start (3), and the engine's figures for it."""
    (s,) = planned(B, cons, tmp_path, [kind], tag=f"repair{kind}")
    return F.moved_board(B, F.poses(B, s["at"])), s


def coil(ref, x, y, n1, n2):
    return g.fp(ref, x, y, [g.pad("1", -1.4, 0, n1, 1.0, 2.4), g.pad("2", 1.4, 0, n2, 1.0, 2.4)], name="L_4x4", court=(-2.2, -2.2, 2.2, 2.2))


def ring(limit=2.0):
    """A chip with a resistor at each of its twelve pins that must stand within `limit` of it, drawn in a row far away, and four big
    coils that must stand within 6 mm, drawn where the resistors belong: courtyard to courtyard beside the chip."""
    body = quad("U1", 20, 15, [f"S{k}" for k in range(6)] + [f"T{k}" for k in range(6)], locked=True)
    body += "".join(coil(f"L{k + 1}", 14.6 if k < 2 else 25.4, 12.6 + 4.8 * (k % 2), f"S{1 + 3 * k}" if k < 2 else f"T{1 + 3 * (k - 2)}", f"OUT{k}") for k in range(4))
    body += "".join(chip(f"R{k + 1}", 3 + 3 * k, 27, f"S{k}" if k < 6 else f"T{k - 6}", "GND") for k in range(12))
    near = [{"name": "r", "refs": [f"R{k + 1}" for k in range(12)], "to": "U1", "max_mm": limit, "hard": True},
            {"name": "l", "refs": [f"L{k + 1}" for k in range(4)], "to": "U1", "max_mm": 6.0, "hard": True}]
    return body, cons_of(fast=REPAIR, intent={"near": near})


def unmet(N, cons):
    return [(r["name"], r["value"]) for r in IT.check(N, cons, None) if r["kind"] == "near" and r["met"] is not True]


@needs_rust
def test_a_part_that_misses_a_hard_distance_is_seated_at_its_partner(tmp_path):
    """The resistors break no rule where they are drawn, they only stand too far from the chip, and the coils hold the room they
    need.  The repair seats each at its pin, the tightest limit first, and pushes the coils aside, inside their own limit.  A
    spring start, where nothing is legal yet, ends the same way."""
    body, cons = ring()
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 40, 30)))
    assert len(unmet(B, cons)) == 12 and not broken(B, cons)
    for kind in (0, 3):
        N, s = repaired(B, cons, tmp_path, kind)
        assert s["hard"] == 0 and unmet(N, cons) == [] and not broken(N, cons), kind
        assert max(dist(N, f"R{k + 1}", "U1") for k in range(12)) <= 2.0 + 1e-6, kind
        assert max(dist(N, f"L{k + 1}", "U1") for k in range(4)) <= 6.0 + 1e-6, kind
    assert F.short_room(*F.export(B, cons)) == []


@needs_rust
def test_a_hard_distance_that_is_missed_is_a_broken_rule(tmp_path):
    """A limit no placement can meet (the pads would lie on each other) is counted like an overlap, not like long wiring: the
    result says that it breaks a rule, and the part still stands as near as the other rules let it."""
    body = quad("U1", 20, 15, [f"S{k}" for k in range(12)], locked=True) + chip("R1", 5, 25, "S0", "GND")
    near = [{"name": "r", "refs": ["R1"], "to": "U1", "max_mm": 0.2, "hard": True}]
    cons = cons_of(fast={"seconds": 1, "threads": 2, "starts": 2}, intent={"near": near})
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 40, 30)))
    N, sols, _res = solved(B, cons, tmp_path)
    assert sols[0]["hard"] > 0 and not broken(N, cons)
    assert 0.2 < dist(N, "R1", "U1") < 1.5
    soft = dict(cons, intent={"near": [dict(near[0], hard=False)]})
    assert solved(B, soft, tmp_path)[1][0]["hard"] == 0


@needs_rust
def test_room_that_is_too_small_for_its_hard_distances_is_said_before_the_run(tmp_path):
    """Twelve coils that must all stand within 1 mm of one chip: their courtyards are larger than all the board there is that
    near.  The count names the chip, the limit and both areas, and `place` logs it before it searches."""
    body = quad("U1", 20, 15, [f"S{k}" for k in range(12)], locked=True)
    body += "".join(coil(f"L{k + 1}", 4 + 5 * (k % 6), 4 + 22 * (k // 6), f"S{k}", f"OUT{k}") for k in range(12))
    near = [{"name": "l", "refs": [f"L{k + 1}" for k in range(12)], "to": "U1", "max_mm": 1.0, "hard": True}]
    cons = cons_of(fast={"seconds": 1, "threads": 2, "starts": 2}, intent={"near": near})
    p = g.board(tmp_path, body, outline=(0, 0, 40, 30))
    (row,) = F.short_room(*F.export(RD.load(p), cons))
    assert (row["to"], row["limit_mm"], row["parts"]) == ("U1", 1.0, 12)
    assert row["need_mm2"] == round(12 * 4.4 * 4.4, 2) and 0 < row["room_mm2"] < row["need_mm2"]
    said = []
    rec = F.place(p, cons, log=said.append)
    assert rec["short_room"] == [row]
    assert any("12 part(s) must stand within 1 mm of U1" in m and f"{row['need_mm2']:g} mm2" in m and f"{row['room_mm2']:g} mm2" in m for m in said)
    wide = dict(cons, intent={"near": [dict(near[0], max_mm=8.0)]})       # the same parts with room for them: no row
    assert F.short_room(*F.export(RD.load(p), wide)) == []


@needs_rust
def test_the_repair_clears_a_keep_out_laid_over_seats(tmp_path):
    """A legal layout, then a keep-out over a third of it: the repair alone moves every part out and breaks nothing else."""
    B = RD.load(g.board(tmp_path, circuit(24, locked=False), outline=(0, 0, 50, 40)))
    N, sols, _res = solved(B, cons_of(fast={"seconds": 1}), tmp_path)
    assert sols[0]["hard"] == 0
    xs = sorted(q["court"][0] for q in N["parts"].values())
    edge = round(xs[len(xs) // 3] + 1.0, 1)                              # a third of the parts stand in it
    cons = cons_of(fast=REPAIR, keepout=[{"rect": [0, 0, edge, 40], "side": "both", "name": "strip"}])
    assert sum(q["court"][0] < edge for q in N["parts"].values()) >= 8
    M, s = repaired(N, cons, tmp_path)
    assert s["hard"] == 0 and not broken(M, cons)
    assert all(q["court"][0] >= edge - 1e-3 for q in M["parts"].values())


@needs_rust
@needs_pcbnew
def test_the_repair_moves_the_parts_that_stand_in_the_way_of_a_supply(tmp_path):
    """Seven small parts stand across the way of a heavy supply.  None of them breaks a rule of its own: the way is narrowed, and
    the repair takes the parts that narrow it."""
    cons = dict(SUPPLY, flow={"fastplace": dict(SUPPLY["flow"]["fastplace"], **REPAIR)})
    B = RD.load(g.four_layers(g.board(tmp_path, corridor(), outline=(0, 0, 40, 30))))
    assert F.narrowed(B, cons) and not broken(B, cons)
    N, s = repaired(B, cons, tmp_path)
    assert s["hard"] == 0 and F.narrowed(N, cons) == [] and not broken(N, cons)


@needs_rust
def test_the_repair_moves_the_parts_that_take_the_room_of_a_pad(tmp_path):
    """A pad that needs a via beside it stands closed in by its neighbours and may not move itself.  The fault is its own, the
    parts to move are the neighbours: the repair takes them."""
    cons = dict(cons_of(fast=REPAIR), power={"VCC": {"pour": True}}, placement={"fixed": ["C11"]})
    B = RD.load(g.board(tmp_path, grid(("X", "VCC")) + chip("C9", 25, 15, "VCC", "Y"), outline=(0, 0, 30, 20)))
    assert F.lacking(B, cons, F.needs(B, cons)) == {F.ROOM["via"]: 1}
    N, s = repaired(B, cons, tmp_path)
    assert s["hard"] == 0 and F.lacking(N, cons, F.needs(N, cons)) == {} and not broken(N, cons)
    assert N["parts"]["C11"]["pos"] == B["parts"]["C11"]["pos"]


@needs_rust
def test_the_repair_parts_what_stands_nearer_than_a_hard_separation(tmp_path):
    """Parts that break no rule of their own where they are drawn and only stand nearer to parts of another group than a hard
    `[[separation]]` asks: the repair alone takes them up like any part that breaks a rule and sets the groups apart, from the board
    as drawn and from a spring start."""
    body = "".join(chip(f"A{k}", 12 + 2.4 * k, 10, f"P{k}", f"P{k + 1}") + chip(f"B{k}", 12 + 2.4 * k, 11.6, f"Q{k}", f"Q{k + 1}") for k in range(5))
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 40, 30)))
    cons = cons_of(fast=REPAIR, separation=[{"name": "apart", "a": ["A*"], "b": ["B*"], "min_mm": 4.0, "hard": True}])
    verdicts = lambda N: [r["verdict"] for r in BG.separation_rows(N, cons)]                      # noqa: E731
    assert verdicts(B) == ["fail"] and not broken(B, cons)
    for kind in (0, 3):
        N, s = repaired(B, cons, tmp_path, kind)
        assert s["hard"] == 0 and verdicts(N) == ["ok"] and not broken(N, cons), kind
        assert min(dist(N, f"A{i}", f"B{j}") for i in range(5) for j in range(5)) >= 4.0, kind
