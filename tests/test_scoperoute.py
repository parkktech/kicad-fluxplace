"""scoperoute: a part of a board laid by the whole-board engine; every other piece of copper is proven unchanged and KiCad judges."""
import os
import random
import sys
from collections import Counter

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from test_autoroute import cons, make, needs_cli, needs_rust, rules, supplies, violations
from test_autoroute import run as whole
from test_routefr import seg, zone
from fluxplace import autoroute as AR, region as RG, scoperoute as SR

pcbnew = pytest.importorskip("pcbnew")
RULE = "RULE 0.1 0.45 0.2 0.13 0.25 0.5 0.13 0.6"


def scope(nets=None, area=None):
    return {"nets": set(nets) if nets else None, "refs": None, "area": area, "label": ""}


def copper(board, pick=lambda i: True):
    return Counter(i["key"] for i in RG.fingerprint(board)[0] if i["kind"] in RG.COPPER_KINDS and pick(i))


def length(items):
    return sum(((i["pts"][0][0] - i["pts"][1][0]) ** 2 + (i["pts"][0][1] - i["pts"][1][1]) ** 2) ** 0.5 for i in items if i["kind"] == "seg")


def square(x0, y0, x1, y1):
    return AR._poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def pad(part, net, x, y):
    return f"PAD {part} 1 {net} 1 0.000 0 {x:.4f} {y:.4f} " + square(x - 0.25, y - 0.25, x + 0.25, y + 0.25)


def stubs(tmp_path):
    """A and B are open, A has a piece of track already; C is open and X is complete, both outside the scope."""
    body = (PG.two("R1", 3, 3, "A", "B") + PG.two("R2", 17, 3, "B", "A") + PG.two("R3", 3, 9, "C", "X") + PG.two("R4", 17, 9, "X", "C")
            + seg((3.5, 9), (16.5, 9), "X", w=0.13) + seg((2.5, 3), (2.5, 6), "A", w=0.13) + seg((2.5, 6), (10, 6), "A", w=0.13))
    return rules(make(tmp_path, body, (20, 12), layers=2))


def test_clip_cuts_a_polygon_to_the_box():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert SR._bbox([v for p in SR.clip(sq, (2, 2, 5, 20)) for v in p]) == (2, 2, 5, 10)
    assert SR.clip(sq, (11, 0, 12, 10)) == []


def test_narrow_keeps_the_free_nets_and_makes_the_rest_obstacles():
    rows = [RULE, "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER B.Cu S 1", "LOOP " + square(0, 0, 40, 30), "NET A S 0.13 0.13 0 - 0",
            "NET X S 0.13 0.13 0 - 0", "NET ONE S 0.13 0.13 0 - 0", pad("R1", "A", 3, 3), pad("R2", "A", 8, 3), pad("@lock", "A", 5, 5),
            pad("R3", "X", 5, 3), pad("R4", "ONE", 9, 9), pad("R9", "A", 35, 25), "AREA 1 1 1 " + square(30, 20, 32, 22)]
    out, why = SR.narrow(rows, {"A", "ONE"}, ["F.Cu"])
    assert why is None
    assert [r for r in out if r.startswith(("LAYER", "NET"))] == ["LAYER F.Cu S 1", "LAYER In1.Cu X 1", "LAYER B.Cu X 1", "NET A S 0.13 0.13 0 - 0"]
    assert sum(r.startswith("PAD") for r in out) == 6 and any(r.startswith("PAD ~lock 1 A") for r in out)
    box, why = SR.narrow(rows, {"A", "ONE"}, ["F.Cu"], (1, 1, 10, 10))
    nets = [r.split()[3] for r in box if r.startswith("PAD")]
    assert sorted(nets) == ["-", "-", "A", "A", "A"], "the far pad of A is left out, X and the single pad are obstacles"
    assert sum(r.startswith("AREA 1 1 7") for r in box) == 4 and not any("30.0000 20.0000" in r for r in box)
    assert SR.narrow(rows, {"A"}, ["F.Cu"], (50, 50, 60, 60)) == ([], "the area lies outside the board")


@pytest.mark.parametrize("spoke", ["", " -2", " -1", " 0.00", " 45.00", " 90.00"])
def test_the_spoke_angle_behind_a_pad_row_is_no_coordinate(spoke):
    """A PAD row ends with the angle of its spokes. Read as one more x, it stretched the pad's box to x = 0 or to x = 90: a pad
    beside the area counted as inside, its net was asked for and could not be laid."""
    rows = [RULE, "LAYER F.Cu S 1", "LOOP " + square(0, 0, 200, 40)] + [f"NET {n} S 0.13 0.13 0 - 0" for n in "ABCD"]
    rows += [pad("R1", "A", 110, 10) + spoke, pad("R2", "A", 120, 10) + spoke, pad("R3", "B", 115, 20) + spoke, pad("R4", "B", 135, 20) + spoke,
             pad("R5", "C", 115, 30) + spoke, pad("R6", "C", 85, 30) + spoke, pad("R7", "D", 60, 5) + spoke, pad("R8", "D", 160, 5) + spoke]
    box = (100, 2, 130, 38)
    assert SR._asking(rows, set("ABCD"), box) == {"A"}, "B and C have one pad in the area, D has none"
    out, why = SR.narrow(rows, set("ABCD"), ["F.Cu"], box)
    pads = {r.split()[1]: r.split()[3] for r in out if r.startswith("PAD")}
    assert why is None and pads == {"R1": "A", "R2": "A", "R3": "-", "R5": "-"}, "the pads far to the left and the right are left out"
    assert [r for r in out if r.startswith("NET")] == ["NET A S 0.13 0.13 0 - 0"]


def test_pad_rows_get_an_order_of_their_own():
    rows = [RULE, pad("R2", "A", 8, 3), pad("@lock", "A", 5, 5), pad("R1", "A", 3, 3)]
    assert SR._ordered(rows) == SR._ordered(rows[:1] + rows[:0:-1]) == [RULE, pad("R1", "A", 3, 3), pad("R2", "A", 8, 3), pad("@lock", "A", 5, 5)]


def test_off_without_the_constraint(tmp_path):
    out = str(tmp_path / "out.kicad_pcb")
    assert SR.run(stubs(tmp_path), out, {}, nets={"A"}) == {"status": "off"} and not os.path.exists(out)


def test_without_a_compiler_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(AR, "binary", lambda: None)
    out = str(tmp_path / "out.kicad_pcb")
    assert SR.run(stubs(tmp_path), out, cons(), nets={"A"}) == {"status": "no Rust compiler"} and not os.path.exists(out)


@needs_rust
@needs_cli
def test_only_the_chosen_nets_get_copper_and_a_stub_is_continued(tmp_path):
    b, out = stubs(tmp_path), str(tmp_path / "out.kicad_pcb")
    r = SR.run(b, out, cons(), nets={"A", "B"})
    assert r["status"] == "ran" and r["free"] == ["A", "B"] and not r["ripped"], r
    assert violations(b) == ({"track_dangling": 1}, 3), "the stub of A ends free before the run"
    assert violations(out) == ({}, 1), "C is not in the scope and stays open; the stub is continued"
    c = RG.check(b, out, scope({"A", "B"}))
    assert c["ok"] and sum(c["added"].values()) == len(r["items"]), c["violations"]
    assert length(i for i in r["items"] if i["net"] == "A") < 13, "from the end of the stub, not from the pad again"


@needs_rust
@needs_cli
def test_an_area_keeps_the_new_copper_inside(tmp_path):
    body = PG.two("R1", 3, 3, "A", "N1") + PG.two("R2", 9, 3, "N2", "A") + PG.two("R3", 3, 9, "B", "N3") + PG.two("R4", 17, 9, "N4", "B")
    b, out, area = rules(make(tmp_path, body, (20, 12), layers=2)), str(tmp_path / "out.kicad_pcb"), (1.0, 1.0, 11.0, 6.0)
    r = SR.run(b, out, cons(), area=area)
    assert r["status"] == "ran" and {i["net"] for i in r["items"]} == {"A"}, r
    assert all(SR.within(area, i["pts"]) for i in r["items"])
    assert RG.check(b, out, scope(area=area))["ok"] and violations(out) == ({}, 1)


@needs_rust
@needs_cli
def test_a_net_with_a_pad_beside_the_area_is_not_asked_for(tmp_path):
    """One pad in the area and one to its right, or to its left: the net asks for nothing there and the run is complete. The
    board's rows carry the spoke angle of every pad; it was read as an x and the net at the right came out open and blind."""
    body = (PG.two("R1", 12, 3, "A", "N1") + PG.two("R2", 17, 3, "N2", "A") + PG.two("R3", 14, 6, "B", "N3") + PG.two("R4", 26, 6, "N4", "B")
            + PG.two("R5", 15, 9, "C", "N5") + PG.two("R6", 3, 9, "N6", "C"))
    b, out, area = rules(make(tmp_path, body, (30, 12), layers=2)), str(tmp_path / "out.kicad_pcb"), (9.0, 1.0, 20.0, 11.0)
    r = SR.run(b, out, cons(), area=area)
    assert r["status"] == "ran" and r["open"] == r["blind"] == 0 and {i["net"] for i in r["items"]} == {"A"}, r
    assert all(SR.within(area, i["pts"]) for i in r["items"])
    assert RG.check(b, out, scope(area=area))["ok"] and violations(out) == ({}, 2)


@needs_rust
@needs_cli
def test_a_name_with_a_blank_is_not_taken_for_the_net_that_reads_like_it(tmp_path):
    """The rows spell "A B" by a word of its own where a net "A_B" is on the board. The scoped run looked its nets up by blank ->
    "_": asked for "A B" it laid the copper between the pads of "A_B", called it "A B" and said "ran"."""
    body = PG.two("R1", 3, 3, "A B", "A_B") + PG.two("R2", 17, 3, "A_B", "A B") + PG.two("R3", 3, 9, "C", "A_B") + PG.two("R4", 17, 9, "A B", "C")
    b, out = rules(make(tmp_path, body, (20, 12), layers=2)), str(tmp_path / "out.kicad_pcb")
    r = SR.run(b, out, cons(), nets={"A B"})
    assert r["status"] == "ran" and r["free"] == ["A B"] and {i["net"] for i in r["items"]} == {"A B"}, r
    assert RG.check(b, out, scope({"A B"}))["ok"] and violations(out) == ({}, 3), "A_B (2) and C stay open"
    both = SR.lay(b, cons(), nets={"A B", "A_B"})
    assert both["status"] == "ran" and {i["net"] for i in both["items"]} == {"A B", "A_B"}, both
    SR.write(b, out, both["items"])
    assert RG.check(b, out, scope({"A B", "A_B"}))["ok"] and violations(out) == ({}, 1)


@needs_rust
@needs_cli
def test_rip_lays_unlocked_copper_again_and_never_the_locked(tmp_path):
    way = [(2.5, 3), (2.5, 10), (17.5, 10), (17.5, 3)]
    body = (PG.two("R1", 3, 3, "A", "B") + PG.two("R2", 17, 3, "B", "A") + seg((3.5, 3), (16.5, 3), "B", w=0.13, locked=True)
            + "".join(seg(p, q, "A", w=0.13) for p, q in zip(way, way[1:])))
    b, out = rules(make(tmp_path, body, (20, 12), layers=2)), str(tmp_path / "out.kicad_pcb")
    r = SR.run(b, out, cons(), nets={"A", "B"}, rip=True)
    assert r["status"] == "ran" and len(r["ripped"]) == 3, r
    c = RG.check(b, out, scope({"A", "B"}), copper(b, lambda i: i["net"] == "A"))
    assert c["ok"] and not copper(b, lambda i: i["net"] == "B") - copper(out), c["violations"]
    assert length(r["items"]) < 29 and violations(out) == ({}, 0)


@needs_rust
def test_nets_that_cannot_be_laid_are_named(tmp_path):
    body = (PG.two("R1", 3, 3, "A", "GND") + PG.two("R2", 17, 3, "GND", "A") + zone("GND", "B.Cu", 1, 1, 19, 11))
    b, out = rules(make(tmp_path, body, (20, 12), layers=2)), str(tmp_path / "out.kicad_pcb")
    r = SR.run(b, out, cons(), nets={"A", "GND", "NOPE"})
    assert r["free"] == ["A"] and r["skipped"] == {"GND": "has a copper area", "NOPE": "not on the board"}, r
    assert r["status"] == "ran" and RG.check(b, out, scope({"A"}))["ok"]


@needs_rust
def test_same_copper_for_every_thread_count(tmp_path):
    b = stubs(tmp_path)
    got = [SR.lay(b, cons(threads=n), nets={"A", "B"})["items"] for n in (1, 2, 3, 4, 1)]
    assert got[0] and all(g == got[0] for g in got)


@needs_rust
@needs_cli
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_nets_taken_out_of_a_finished_board_are_laid_again(tmp_path, seed):
    """The engine against itself: what it laid with the whole board free, it lays again with the rest of the board fixed."""
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    _, full, _ = whole(supplies(tmp_path, seed=seed, nx=3, ny=3), tmp_path, c)
    names = sorted({i["net"] for i in RG.fingerprint(full)[0] if i["net"].startswith("S")})
    nets, out = set(random.Random(seed).sample(names, 10)), str(tmp_path / "again.kicad_pcb")
    r = SR.run(full, out, c, nets=nets, rip=True)
    before, after = violations(full), violations(out)
    assert r["ripped"] and (r["status"] == "ran" or before[1]), r
    assert RG.check(full, out, scope(nets), copper(full, lambda i: i["net"] in nets))["ok"]
    assert after[1] <= before[1] and sum(after[0].values()) <= sum(before[0].values()), (before, after)
