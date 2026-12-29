"""Escape reservations in the legaliser: a part crowding a fine-pitch / multi-row part is pushed out of the reserved escape area."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as G
from fluxplace import escreserve as ES
from fluxplace import geom as GM
from fluxplace import legalise as LG
from fluxplace import routediag as RD

CAP = dict(court=(-0.9, -0.45, 0.9, 0.45))


def conn(ref, x, y, n=12, pitch=0.5, rows=1, **kw):
    """pads on the bottom edge of the body (rows of `n`), signals S<i>."""
    pads = [G.pad(f"{r}{i + 1}", (i - (n - 1) / 2) * pitch, 1.3 - 0.9 * r, f"S{ref}{r}{i}", 0.25, 0.7) for r in range(rows) for i in range(n)]
    return G.fp(ref, x, y, pads, court=(-n * pitch / 2 - 0.5, -1.5, n * pitch / 2 + 0.5, 1.7), **kw)


def load(tmp, body):
    return RD.load(G.board(tmp, body))


def test_part_crowding_a_fine_pitch_connector_leaves_the_first_escape_row(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, locked=True) + G.two("C1", 50, 42.3, "A", "B", **CAP))
    rsv = ES.for_legalise(B, {}, None, movable={"C1"})
    hard = [r for r in rsv["rects"] if r["hard"] and r["owner"] == "J1"]
    assert len(hard) == 1 and hard[0]["rect"][1] == B["parts"]["J1"]["court"][3]            # the band starts at the pad side of the body
    assert ES.crowding(B, rsv) == [("C1", "HARD first escape row of J1")]
    tg = {"C1": (50, 42.3, 0.0)}
    plain, _ = LG.legalise(B, tg, fixed={"J1"})
    assert plain["C1"][:2] == (50, 42.3)                           # legal without the reservation: nothing moved it
    res, rep = LG.legalise(B, tg, fixed={"J1"}, reserve=rsv)
    court = GM.moved(B["parts"]["C1"], *res["C1"])[1]
    assert not GM.overlap(court, hard[0]["rect"])
    assert court[1] >= hard[0]["rect"][3] - 1e-6                   # pushed straight out, below the band
    assert not rep["in_keepout"] and rep["reserved"]["hard"] == 1


def test_soft_rows_of_a_multi_row_part_cost_a_move_but_do_not_fail(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, n=10, pitch=1.0, rows=2, locked=True) + G.two("C1", 50, 43.4, "A", "B", **CAP))
    rsv = ES.for_legalise(B, {}, None, movable={"C1"})
    soft = [r for r in rsv["rects"] if not r["hard"] and r["owner"] == "J1" and GM.overlap(B["parts"]["C1"]["court"], r["rect"])]
    assert len(soft) == 1 and not any(r["hard"] and GM.overlap(B["parts"]["C1"]["court"], r["rect"]) for r in rsv["rects"])
    res, rep = LG.legalise(B, {"C1": (50, 43.4, 0.0)}, fixed={"J1"}, reserve=rsv)
    assert rep["reserved"]["moved"] == ["C1"]
    assert not GM.overlap(GM.moved(B["parts"]["C1"], *res["C1"])[1], soft[0]["rect"])
    # no seat within the cost: the part stays, the legaliser does not fail
    far = dict(rsv, rects=[dict(r, cost=0.3) for r in rsv["rects"]])
    res2, rep2 = LG.legalise(B, {"C1": (50, 43.4, 0.0)}, fixed={"J1"}, reserve=far)
    assert rep2["reserved"]["left"] == ["C1"] and res2["C1"][:2] == (50, 43.4)


def test_movable_fine_pitch_part_carries_its_escape_row(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40) + G.two("C1", 50, 42.3, "A", "B", locked=True, **CAP))
    rsv = ES.for_legalise(B, {}, None, movable={"J1"})
    assert rsv["inflate"]["J1"][3] > 0.8 and not [r for r in rsv["rects"] if r["owner"] == "J1"]
    res, _ = LG.legalise(B, {"J1": (50, 40, 0.0)}, fixed={"C1"}, reserve=rsv)
    court = GM.moved(B["parts"]["J1"], *res["J1"])[1]
    assert B["parts"]["C1"]["court"][1] - court[3] >= rsv["inflate"]["J1"][3] - 0.05       # the connector moved away from the cap


def test_pair_corridor_becomes_a_soft_reservation(tmp_path):
    cor = [{"layer": "F.Cu", "pts": [[40, 50], [50, 50], [55, 55]], "width": 1.0}, {"layer": "In1.Cu", "pts": [[0, 0], [5, 0]], "width": 1.0}]
    B = load(tmp_path, conn("J1", 20, 20, locked=True) + G.two("C1", 45, 50.2, "A", "B", **CAP))
    rsv = ES.for_legalise(B, {}, None, movable={"C1"}, corridors=cor, pins=False)
    pc = [r for r in rsv["rects"] if r["why"] == "pair corridor"]
    assert pc and all(r["sides"] == {"F"} and not r["hard"] for r in pc) and len(pc) > 2       # the diagonal is cut into steps; inner layers reserve nothing
    res, rep = LG.legalise(B, {"C1": (45, 50.2, 0.0)}, fixed={"J1"}, reserve=rsv)
    assert rep["reserved"]["moved"] == ["C1"]
    assert not any(GM.overlap(GM.moved(B["parts"]["C1"], *res["C1"])[1], r["rect"]) for r in pc)


def test_reserve_off_in_constraints(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, locked=True) + G.two("C1", 50, 42.3, "A", "B", **CAP))
    assert ES.for_legalise(B, {"escape": {"reserve": False}}, None, movable={"C1"}) == {"rects": [], "inflate": {}}


def test_intent_region_and_escape_band_apply_in_the_same_legalise_call(tmp_path):
    """e2e-intent's regions/held parts and e2e-pairs' `reserve=` are both live in one pass: a part is kept out of both."""
    B = load(tmp_path, conn("J1", 50, 40, locked=True) + G.two("C1", 50, 42.3, "A", "B", **CAP))
    rsv = ES.for_legalise(B, {}, None, movable={"C1"})
    band = [r for r in rsv["rects"] if r["hard"] and r["owner"] == "J1"][0]["rect"]
    reg = [44, band[3], 56, band[3] + 3.0]                      # a keep-out region right below the reserved band
    cons = {"intent": {"region": [{"name": "noc", "rect": reg, "keep": "out", "refs": ["C1"]}]}}
    res, rep = LG.legalise(B, {"C1": (50, 42.3, 0.0)}, fixed={"J1"}, cons=cons, reserve=rsv)
    court = GM.moved(B["parts"]["C1"], *res["C1"])[1]
    assert not GM.overlap(court, band) and not GM.overlap(court, tuple(reg)), (res["C1"], band, reg)
    assert rep["in_keepout"] == []
    only_reserve, _ = LG.legalise(B, {"C1": (50, 42.3, 0.0)}, fixed={"J1"}, reserve=rsv)
    assert GM.overlap(GM.moved(B["parts"]["C1"], *only_reserve["C1"])[1], tuple(reg))      # the region is what moved it further


def test_reserved_vias_of_one_net_keep_hole_to_hole(tmp_path):
    """the sites reserved for same-net pins are drilled holes too: with a hole-to-hole rule they keep drill + rule centre to centre."""
    import math
    from fluxplace import escres as ER
    caps = "".join(G.two(f"C{i}", 50 + 3.0 * i, 40, "VX", "VX") for i in range(6))
    B = load(tmp_path, caps + conn("J1", 60, 60))
    gap = {}
    for h2h in (0.0, 1.0):
        r = ER.plan(B, {"power": {"VX": {}}}, None, h2h=h2h)["reserved"]
        sites = [c["site"] for c in r if c["net"] == "VX"]
        gap[h2h] = min((math.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(sites) for b in sites[i + 1:]), default=9.0)
    assert gap[0.0] < 1.2 < 9.0 and gap[0.0] < gap[1.0] and gap[1.0] >= 0.2 + 1.0 - 1e-6


def _walled(tmp_path, windows, name, caps=(("C1", 50, "VA"), ("C2", 53, "VB")), ends=(44.0, 59.0), more=""):
    """`caps` with one supply pad each, by default pads of C1 (VA) at x 50 and C2 (VB) at x 53 on the front; the back is one wall of foreign pads with `windows` (centres) that hold one via each."""
    h = 0.5
    xs = sorted({*ends, *(x + s for x, _y in windows for s in (-h, h))})
    ys = sorted({34.0, 46.0, *(y + s for _x, y in windows for s in (-h, h))})
    wall = []
    for x0, x1 in zip(xs, xs[1:]):
        for y0, y1 in zip(ys, ys[1:]):
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if not any(abs(cx - x) < h and abs(cy - y) < h for x, y in windows):
                wall.append(G.pad(str(len(wall) + 1), round(cx - 50, 4), round(cy - 40, 4), "GND", round(x1 - x0, 4), round(y1 - y0, 4)))
    one = lambda ref, x, net: G.fp(ref, x, 40, [G.pad("1", 0, 0, net), G.pad("2", 0, -9, "GND")])
    return RD.load(G.board(tmp_path, "".join(one(*c) for c in caps) + G.fp("W1", 50, 40, wall, side="B") + more, name=name))


@pytest.mark.parametrize("option, locked, pads, stuck", [(False, True, 1, ["C1"]), (True, True, 1, []), (True, False, 1, ["C1"]), (True, True, 2, ["C1"])])
def test_a_supply_via_the_router_may_move_does_not_shut_a_pin_in(tmp_path, option, locked, pads, stuck):
    """the only place for the via of C1 holds the ground via of the pad beside it. `free_supply_vias` lets the router move a locked via with one pad;
    one that serves two pads stays, and so does one that is not of the fan-out."""
    from fluxplace import escres as ER
    lk = "(locked yes)" if locked else ""
    seg = lambda x0, x1: f'(segment (start {x0} 40) (end {x1} 40) (width 0.2) {lk} (layer "F.Cu") (net "GND"))'
    more = "".join(G.fp(f"R{i}", 53.5 + 2 * i, 40, [G.pad("1", 0, 0, "GND")]) for i in range(pads)) + "".join(seg(51.5 + 2 * i, 53.5 + 2 * i) for i in range(pads))
    more += f'(via (at 51.5 40) (size 0.45) (drill 0.2) {lk} (layers "F.Cu" "B.Cu") (net "GND"))'
    B = _walled(tmp_path, [(51.5, 40)], "free.kicad_pcb", caps=(("C1", 50, "VA"),), more=more)
    text = open(B["file"]).read().replace('(4 "In1.Cu" signal)', '(4 "In1.Cu" signal) (6 "In2.Cu" signal)')              # KiCad itself reads this one
    with open(B["file"], "w") as h:
        h.write(text)
    B = RD.load(B["file"])
    cons = {"power": {"VA": {}}, "flow": {"autoroute": {"free_supply_vias": option}}}
    assert [x["refs"] for x in ER.findings(B, cons, None)] == [[r] for r in stuck]


def test_a_reservation_gives_way_when_the_next_pin_has_no_other_site(tmp_path):
    """C1 goes first and takes the nearest window, the only one C2 can reach; C1 has a second one. The order of the pins must not make C2 a fault."""
    from fluxplace import escres as ER
    cons = {"power": {"VA": {}, "VB": {}}}
    r = ER.plan(_walled(tmp_path, [(51.4, 40.8), (48.0, 40.8)], "two.kicad_pcb"), cons, None)
    site = {x["ref"]: x["site"] for x in r["reserved"]}
    assert r["unreserved"] == [] and r["needy"] == 2 and len(r["reserved"]) == 2
    assert abs(site["C2"][0] - 51.4) < 0.3 and abs(site["C1"][0] - 48.0) < 0.3
    # one window for two pins stays a fault, and the pin that has it keeps it
    r = ER.plan(_walled(tmp_path, [(51.4, 40.8)], "one.kicad_pcb"), cons, None)
    assert [x["ref"] for x in r["reserved"]] == ["C1"] and [x["ref"] for x in r["unreserved"]] == ["C2"]


def test_a_chain_of_reservations_gives_way_one_after_the_other(tmp_path):
    """C3 has one window, held by C2, whose other window is held by C1, which has a free one. C4 and C5 beside them only fit in the order
    they were placed in: neither one neighbour alone nor all of them at once makes room for C3."""
    from fluxplace import escres as ER
    caps = [("C1", 55.6, "VA"), ("C2", 52.6, "VB"), ("C3", 50, "VC"), ("C4", 43.2, "VD"), ("C5", 45.7, "VE")]
    windows = [(x, 40.8) for x in (57.3, 54.3, 51.3, 47.0, 45.2)]
    r = ER.plan(_walled(tmp_path, windows, "chain.kicad_pcb", caps, (38.0, 64.0)), {"power": {c[2]: {} for c in caps}}, None)
    assert r["unreserved"] == [] and len(r["reserved"]) == r["needy"] == 5
    at = {x["ref"]: x["site"][0] for x in r["reserved"]}
    assert all(abs(at[c] - x) < 0.35 for c, x in (("C1", 57.3), ("C2", 54.3), ("C3", 51.3), ("C4", 45.2), ("C5", 47.0)))


def test_reserved_via_uses_the_configured_gap_to_its_own_pad(tmp_path):
    """the check and the fan-out solver read the same `[escape] via_pad_gap_mm`: a multi-row part with a narrow window is not called sealed."""
    from fluxplace import escres as ER
    B = load(tmp_path, G.two("C1", 50, 40, "VX", "VX"))
    mm = {g: ER.plan(B, {"power": {"VX": {}}, "escape": {} if g is None else {"via_pad_gap_mm": g}}, None)["reserved"][0]["mm"]
          for g in (None, 0.1, 0.4)}
    assert mm[0.1] < mm[None] < mm[0.4]


def test_two_pins_of_one_net_may_leave_by_one_via(tmp_path):
    """a row whose only via windows are too few for every pin: same-net neighbours share a site, and the shared via is written once."""
    from fluxplace import escres as ER
    r = {"net": "VX", "layer": "F.Cu", "pad_xy": [0, 0], "lane": [[0.5, 0]], "site": [0.5, 0], "width": 0.15, "via": 0.46}
    txt, n = ER.claim_text("(kicad_pcb\n)\n", [r, dict(r, pad_xy=[1.0, 0], shared="1")])
    assert n == 2 and txt.count("(via") == 1 and txt.count("(segment") == 2
    pads = [G.pad("1", 0, 0, "VX", 0.25, 0.25), G.pad("2", 1.0, 0, "VX", 0.25, 0.25), G.pad("3", 0.5, 0.6, "S1", 1.6, 0.25), G.pad("4", 0.5, -0.6, "S2", 1.6, 0.25),
            G.pad("5", -0.6, 0, "S3", 0.25, 1.4), G.pad("6", 1.6, 0, "S4", 0.25, 1.4)]
    B = load(tmp_path, G.fp("U1", 50, 50, pads, court=(-1, -1, 2, 1)))
    p = ER.plan(B, {"power": {"VX": {}}, "escape": {"via_pad_gap_mm": 0.127}}, None)
    assert not p["unreserved"] and len({tuple(x["site"]) for x in p["reserved"]}) == 1


def test_a_stuck_pin_is_placed_before_the_neighbour_that_took_its_site(tmp_path):
    """pin 1 has two via windows, pin 2 one of the same two: pin 1 is reserved first, and gives way."""
    from fluxplace import escres as ER
    pads = [G.pad("1", 1.1, 0, "VY", 0.25, 0.25), G.pad("2", 0, 0, "VX", 0.25, 0.25), G.pad("3", 0.55, 0.6, "S1", 1.7, 0.25), G.pad("4", 0.55, -0.6, "S2", 1.7, 0.25),
            G.pad("5", -0.6, 0, "S3", 0.25, 1.4), G.pad("6", 2.2, 0, "S4", 0.5, 0.25)]
    B = load(tmp_path, G.fp("U1", 50, 50, pads, court=(-1, -1, 2, 1)))
    cons = {"power": {"VX": {}, "VY": {}}, "escape": {"via_pad_gap_mm": 0.127}}
    r = ER.plan(B, cons, None)
    assert not r["unreserved"] and {x["pin"] for x in r["reserved"]} == {"1", "2"}


@pytest.mark.parametrize("second", ["2", "1"])
def test_pins_that_share_a_via_give_way_together(tmp_path, second):
    """C1's two pads leave by one via in the only window C2 can reach: both move to the other window, also when they carry one pad number."""
    from fluxplace import escres as ER
    h, windows = 0.5, [(49.7, 40.8), (50.9, 40.8)]
    xs = sorted({44.0, 56.0, *(x + s for x, _y in windows for s in (-h, h))})
    wall = [G.pad(f"{a}{b}", round((x0 + x1) / 2 - 50, 4), round((y0 + y1) / 2 - 40, 4), "GND", round(x1 - x0, 4), round(y1 - y0, 4))
            for a, (x0, x1) in enumerate(zip(xs, xs[1:])) for b, (y0, y1) in enumerate(((34.0, 40.3), (40.3, 41.3), (41.3, 46.0)))
            if not (b == 1 and any(abs((x0 + x1) / 2 - x) < h for x, _y in windows))]
    body = (G.fp("C1", 50, 40, [G.pad("1", 0, 0, "VA", 0.4, 0.4), G.pad(second, 0.45, 0, "VA", 0.4, 0.4)])
            + G.fp("C2", 47.7, 40, [G.pad("1", 0, 0, "VB", 0.4, 0.4)]) + G.fp("W1", 50, 40, wall, side="B"))
    r = ER.plan(load(tmp_path, body), {"power": {"VA": {}, "VB": {}}}, None)
    assert not r["unreserved"] and len(r["reserved"]) == r["needy"] == 3
    a = {tuple(x["site"]) for x in r["reserved"] if x["ref"] == "C1"}
    assert len(a) == 1 and abs(min(a)[0] - 50.9) < 0.3
    assert [abs(x["site"][0] - 49.7) < 0.3 for x in r["reserved"] if x["ref"] == "C2"] == [True]


@pytest.mark.parametrize("gap, stuck", [(0.0, 0), (0.3, 1)])
def test_a_tab_drawn_as_several_pads_needs_one_way_out(tmp_path, gap, stuck):
    """a power tab made of a large and a small touching pad: a via beside the large one serves both. A pad that stands apart still needs its own."""
    from fluxplace import escres as ER
    q = G.fp("Q1", 50, 40, [G.pad("5", 0, 0, "VX", 4, 4), G.pad("5", -2.3 - gap, 0, "VX", 0.6, 0.6)], court=(-3.2, -2.2, 2.2, 2.2))
    wall = G.fp("W1", 46, 40, [G.pad("1", 0, 0, "GND", 11, 9)], side="B")
    r = ER.plan(load(tmp_path, q + wall), {"power": {"VX": {}}}, None)
    assert r["needy"] == 2 and len(r["unreserved"]) == stuck and len(r["reserved"]) >= 1


def test_touching_pads_are_found_on_a_turned_part():
    """45 degrees: the extents of two pads overlap although their copper stands apart; _rim and _in_pad turn the same way."""
    from fluxplace import escres as ER
    pad = lambda x, y, w, h, a=45.0: {"x": x, "y": y, "w": w, "h": h, "angle": a, "shape": "rect", "net": "VX", "layers": ["F.Cu"]}
    a = pad(0, 0, 4, 1)
    assert all(ER.CL.RC._in_pad(a, x, y, 1e-6) for x, y in ER._rim(a))
    s = 2 ** -0.5
    along = [pad(k * 2.5 * s, k * 2.5 * s, 1, 1) for k in (1, -1)]                     # beyond the short ends of the long pad
    assert all(ER._touch(a, b) for b in along) and not any(ER._touch(a, pad(k * 1.3 * s, -k * 1.3 * s, 1, 1)) for k in (1, -1))


@pytest.mark.parametrize("between, laid, stuck", [(False, False, []), (False, True, []), (True, False, ["C1"]), (True, True, ["C1"])])
def test_a_capacitor_without_a_via_site_leaves_by_the_pad_beside_it(tmp_path, between, laid, stuck):
    """the back under C1 is all foreign pads, C2 of the same net stands 2.6 mm further with room for a via, or has its via already: a short track
    joins them. With a foreign pad across that way C1 stays a fault."""
    import math
    from fluxplace import escres as ER
    one = lambda ref, y: G.fp(ref, 50, y, [G.pad("1", 0, 0, "VX", 0.8, 0.8), G.pad("2", 1.8, 0, "GND", 0.8, 0.8)])
    wall = G.fp("W1", 50, 42.1, [G.pad("1", 0, 0, "GND", 9, 9)], side="B")
    bar = G.fp("W2", 50, 38.7, [G.pad("1", 0, 0, "GND", 9, 0.4)]) if between else ""
    via = ('(segment (start 50 37.4) (end 50 36.4) (width 0.2) (layer "F.Cu") (net "VX"))(via (at 50 36.4) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "VX"))'
           if laid else "")
    r = ER.plan(load(tmp_path, one("C1", 40) + one("C2", 37.4) + wall + bar + via), {"power": {"VX": {}}}, None)
    assert [x["ref"] for x in r["unreserved"]] == stuck and r["needy"] == 2 - laid
    if not between:
        a = {x["ref"]: x for x in r["reserved"]}
        assert a["C1"]["shared"] == "C2.1" and a["C1"]["site"] == ([50, 36.4] if laid else a["C2"]["site"]) and math.dist(a["C1"]["lane"][-1], (50, 37.4)) < 0.01
        assert ER.claim_text("(kicad_pcb\n)\n", r["reserved"])[0].count("(via") == 1 - laid


@pytest.mark.parametrize("way, blocked, stuck", [(None, False, ["C1"]), ("via", False, []), ("via", True, ["C1"]), ("open", False, ["C1"])])
def test_a_pin_whose_way_out_on_the_earlier_board_is_still_free_needs_no_second_one(tmp_path, way, blocked, stuck):
    """`[flow.autoroute] start`: the run takes the earlier tracks over. C1 has no via site of its own in reach; the earlier board leads it by a track to a
    via further off. That counts as long as no new copper lies across it, and only when the track ends on something."""
    from fluxplace import escres as ER
    c1 = G.fp("C1", 50, 40, [G.pad("1", 0, 0, "VX", 0.8, 0.8), G.pad("2", 1.8, 0, "GND", 0.8, 0.8)])
    body = c1 + G.fp("W1", 50, 42.1, [G.pad("1", 0, 0, "GND", 9, 9)], side="B")
    old = '(segment (start 50 40) (end 50 36.4) (width 0.2) (layer "F.Cu") (net "VX"))'
    if way == "via":
        old += '(via (at 50 36.4) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "VX"))'
    new = '(segment (start 48 37.4) (end 52 37.4) (width 0.2) (layer "F.Cu") (net "GND"))' if blocked else ""
    cons = {"power": {"VX": {}}, "escape": {"radius_mm": 1.0}}
    if way:
        cons["flow"] = {"autoroute": {"start": G.board(tmp_path, body + old, name="old.kicad_pcb")}}
    B = RD.load(G.board(tmp_path, body + new, name="new.kicad_pcb"))
    assert [x["refs"] for x in ER.findings(B, cons, None)] == [[r] for r in stuck]


@pytest.mark.parametrize("laid", [False, True])
def test_a_pair_that_is_laid_already_crowds_what_is_beside_its_tracks(tmp_path, laid):
    """the straight line between the pads of a net crosses a small part; the laid track goes round it by 10 mm."""
    from fluxplace import escres as ER
    ends = G.fp("J1", 40, 40, [G.pad("1", 0, 0, "CK", 0.4, 0.4)]) + G.fp("J2", 60, 40, [G.pad("1", 0, 0, "CK", 0.4, 0.4)])
    pts = [(40, 40), (40, 50), (60, 50), (60, 40)]
    tr = "".join(f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.13) (layer "F.Cu") (net "CK"))' for a, b in zip(pts, pts[1:])) if laid else ""
    B = RD.load(G.board(tmp_path, ends + G.two("R1", 50, 40, "S1", "S2") + G.two("R2", 50, 48.8, "S3", "S4") + tr))
    near = {x["ref"] for x in ER.needy(B, {}, None, {"CK": {"class": "clock"}})}
    assert near == ({"R2"} if laid else {"R1"})


@pytest.mark.parametrize("filled, stuck", [(False, ["C1"]), (True, [])])
def test_on_a_board_with_filled_vias_the_own_pad_is_a_site(tmp_path, filled, stuck):
    """foreign pads all round C1 on both sides, a window on the back only under its supply pad: with `[route] via_in_pad` the via stands in the pad."""
    from fluxplace import escres as ER
    ring = [G.pad(str(k), x, y, "S1", w, h) for k, (x, y, w, h) in enumerate([(0, -2.6, 9, 4), (0, 2.6, 9, 4), (-2.6, 0, 4, 1.1), (2.6, 0, 4, 1.1)])]
    body = G.fp("C1", 50, 40, [G.pad("1", 0, 0, "VX", 0.8, 0.8), G.pad("2", 0, -9, "GND")]) + G.fp("W1", 50, 40, ring) + G.fp("W2", 50, 40, ring, side="B")
    r = ER.plan(load(tmp_path, body), {"power": {"VX": {}}, "route": {"via_in_pad": filled}, "escape": {"lane_mm": 0.0}}, None)
    assert [x["ref"] for x in r["unreserved"]] == stuck
    if filled:
        assert max(abs(r["reserved"][0]["site"][0] - 50), abs(r["reserved"][0]["site"][1] - 40)) <= 0.4
