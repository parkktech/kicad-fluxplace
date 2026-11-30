"""PAIRS-S2: a fine-pitch pad's break-out leaves along the pad axis; PAIRS-S1: a pair's own copper is no obstacle to itself."""
import pytest

from fluxplace import pairlay as PL, pairgeo as G


def _pad(num, net, x, y):
    return {"ref": "J", "num": num, "net": net, "x": x, "y": y, "w": 0.2, "h": 0.7, "angle": 180.0, "layers": {"F.Cu"}, "shape": "roundrect"}


def test_pad_axis_points_along_the_long_side_towards_the_target():
    p = _pad("1", "A", 0.0, 0.0)
    ax = PL.pad_axis(p, (0.0, 1.0))
    assert abs(ax[0]) < 1e-9 and ax[1] > 0.99
    assert PL.pad_axis(p, (0.0, -1.0))[1] < -0.99
    assert PL.pad_axis(dict(p, w=0.5, h=0.5), (0, 1)) is None


def test_axis_candidates_exist_and_the_row_neighbour_is_cleared():
    """0.4 mm pitch, 0.2 mm pads: the old candidates ran along the pad row into the GND pad; an axis-first one clears it."""
    q, e, t = (0.0, 0.0), (-0.95, 0.9), (-0.7071, 0.7071)
    items = G.Items(["F.Cu"])
    items.pad(dict(_pad("2", "GND", -0.4, 0.0), net="GND"))
    plain = PL.doglegs(q, e, t)
    axis = PL.doglegs(q, e, t, axis=PL.pad_axis(_pad("1", "A", 0.0, 0.0), e))

    def best(c):
        return max(PL.check(items, [("seg", "F.Cu", a, b, 0.15) for a, b in zip(x, x[1:])], "A", 0.127, ())[0] for x in c)
    assert best(plain) < 0.127 - 1e-6
    assert best(axis) >= 0.127 - 1e-6
    assert all(x[1][0] == 0.0 or x[0] == q for x in axis)


def test_own_net_copper_is_not_an_obstacle():
    items = G.Items(["F.Cu"])
    items.seg((0.0, 0.0), (1.0, 0.0), 0.15, "F.Cu", "A")
    items.seg((0.0, 0.0), (1.0, 0.0), 0.15, "F.Cu", "B")
    assert PL.check(items, [("seg", "F.Cu", (0.5, -1.0), (0.5, 1.0), 0.15)], "A", 0.127, ())[0] < 0           # B crosses
    items2 = G.Items(["F.Cu"])
    items2.seg((0.0, 0.0), (1.0, 0.0), 0.15, "F.Cu", "A")
    assert PL.check(items2, [("seg", "F.Cu", (0.5, -1.0), (0.5, 1.0), 0.15)], "A", 0.127, ())[0] >= 1e8    # own copper


def test_stub_reaches_a_leg_end_one_pair_gap_from_the_partner_leg():
    """PAIRS-S3: the grid blocks the partner leg's clearance, which covers the end cell of a pair gap below clearance + width."""
    B = {"copper": ["F.Cu"], "pads": [], "segs": [], "vias": [], "zones": [], "edge": []}
    pad = {"ref": "J", "num": "1", "net": "A", "x": 0.0, "y": 0.0, "w": 1.5, "h": 1.5, "ex": 0.75, "ey": 0.75, "angle": 0.0,
           "layers": {"F.Cu"}, "shape": "circle"}
    B["pads"].append(pad)
    items = G.Items(["F.Cu"])
    base = items.mark()
    items.seg((3.0, 0.28), (6.0, 0.28), 0.127, "F.Cu", "B")             # the partner leg: 0.28 mm centre to centre from the end of leg A
    pts = PL.stub(B, items, base, set(), pad, (3.0, 0.0), "F.Cu", 0.127, "A", 0.13, ())
    assert pts and pts[0] == (0.0, 0.0) or pts and abs(pts[-1][0] - 3.0) < 1e-6


def test_stub_starts_on_the_pad_centre_not_on_a_grid_cell():
    """W36: a grid-routed stub left a via pad at a cell 0.2 mm off its centre (KiCad track_not_centered_on_via on locked copper)."""
    B = {"copper": ["F.Cu"], "pads": [], "segs": [], "vias": [], "zones": [], "edge": []}
    pad = {"ref": "V", "num": "1", "net": "A", "x": 0.0137, "y": 0.0291, "w": 0.46, "h": 0.46, "ex": 0.23, "ey": 0.23, "angle": 0.0,
           "layers": {"F.Cu"}, "shape": "circle"}
    B["pads"].append(pad)
    items = G.Items(["F.Cu"])
    pts = PL.stub(B, items, items.mark(), set(), pad, (3.0, 1.7), "F.Cu", 0.127, "A", 0.13, ())
    assert pts and pts[0] == (0.0137, 0.0291) and pts[-1] == (3.0, 1.7)


def test_bump_judges_the_partner_against_the_pair_gap():
    """W16 route-11 PCIE_CLK: gap 0.127 under clearance 0.130. A skew trapezoid starts and ends ON its leg, one pair gap from the
    partner, so without `mate` every trapezoid was refused ("no room for bumps" on a clear 58 mm run) and the pair was not laid."""
    w, gap, clr = 0.153, 0.127, 0.130
    items = G.Items(["B.Cu"])
    items.seg((0.0, w + gap), (20.0, w + gap), w, "B.Cu", "P")            # the partner, left of travel
    leg = [("seg", "B.Cu", (0.0, 0.0), (20.0, 0.0), w)]
    items.seg((0.0, 0.0), (20.0, 0.0), w, "B.Cu", "N")
    out, left = PL.bump(items, leg, "N", 0.32, -1, clr, (), 0, 1)        # as before the fix: the partner at clearance
    assert left == pytest.approx(0.32) and out == leg
    out, left = PL.bump(items, leg, "N", 0.32, -1, clr, (), 0, 1, mate="P", gap={"B.Cu": gap})
    assert left <= 0.02 and PL.piece_len(out) == pytest.approx(20.32, abs=0.02)
    assert min(p[2][1] for p in out) < -0.3 and max(max(p[2][1], p[3][1]) for p in out) <= 1e-9   # away from the partner only
    items.seg((0.0, -0.45), (20.0, -0.45), w, "B.Cu", "X")               # a foreign track on the bump side still refuses it
    assert PL.bump(items, leg, "N", 0.32, -1, clr, (), 0, 1, mate="P", gap=gap)[1] == pytest.approx(0.32)
    assert PL.bump(items, leg, "N", 0.32, -1, clr, (), 0, 1, mate="P", gap=0.2)[1] <= 0.32      # gap above the clearance: no slack needed


def _leg_pair(w, gap, L):
    items = G.Items(["F.Cu"])
    items.seg((0.0, w + gap), (L, w + gap), w, "F.Cu", "P")
    items.seg((0.0, 0.0), (L, 0.0), w, "F.Cu", "N")
    return items, [("seg", "F.Cu", (0.0, 0.0), (L, 0.0), w)]


def _uncoupled(leg, w, gap, L):
    from fluxplace import pairuncoupled as PU
    B = {"segs": [{"net": "N", "layer": p[1], "a": p[2], "b": p[3]} for p in leg] + [{"net": "P", "layer": "F.Cu", "a": (0.0, w + gap), "b": (L, w + gap)}]}
    return PU.uncoupled(B, "N", "P", PU.COUPLE * (w + gap)), PU.uncoupled(B, "P", "N", PU.COUPLE * (w + gap))


def _settled(w, gap, L, extra=1.0):
    from fluxplace import pairs as PR
    items, plain = _leg_pair(w, gap, L)
    tall, left = PL.bump(items, plain, "N", extra, -1, 0.13, (), 0, 1, hmax=0.6, mate="P", gap={"F.Cu": gap})
    assert left <= 0.02
    pre, post = ("seg", "F.Cu", (-1.0, 0.0), (0.0, 0.0), w), ("seg", "F.Cu", (L, 0.0), (L + 1.0, 0.0), w)
    laid = {"N": [pre] + tall + [post], "P": [("seg", "F.Cu", (-1.5, w + gap), (L + 1.5, w + gap), w)]}       # as long as N with its trapezoids
    rec = {"net": "N", "mate": "P", "plain": plain, "tall": tall, "extra": extra, "side": -1, "clr": 0.13, "gap": {"F.Cu": gap}}
    pad = lambda net, x, y: {"ref": "J" + net + str(int(x)), "num": "1", "net": net, "x": x, "y": y, "w": 0.2, "h": 0.2, "ex": 0.1, "ey": 0.1, "min": 0.2, "layers": {"F.Cu"},
                             "angle": 0.0, "shape": "rect", "delta": (0.0, 0.0), "tht": False, "np": False, "drill": 0.0, "rr": 0.0}
    B = {"copper": ["F.Cu"], "pads": [pad("N", -1.0, 0.0), pad("N", L + 1.0, 0.0), pad("P", -1.5, w + gap), pad("P", L + 1.5, w + gap)]}
    return PR, items, laid, rec, tall, pre, post, B


def test_reshape_swaps_tall_skew_trapezoids_for_coupled_ones_at_the_same_length():
    """W16 ETH_L1 / ETH_L3 / USB_J (PAIR_ROUTED_UNCOUPLED): 0.6-2 mm trapezoids put both legs out of the coupling distance at every bump.
    After the lay the settled leg gets trapezoids under (COUPLE - 1) x (width + gap): same length, no uncoupled length."""
    w, gap, L = 0.15, 0.25, 20.0
    PR, items, laid, rec, tall, pre, post, B = _settled(w, gap, L)
    assert _uncoupled(tall, w, gap, L)[0] > 1.0
    assert PR.reshape(items, laid, [rec], (), [], B, {}) == 1
    low = laid["N"][1:-1]
    assert laid["N"][0] == pre and laid["N"][-1] == post and PL.piece_len(low) == pytest.approx(PL.piece_len(tall), abs=0.03)
    assert PR._path_len(B, "N", laid["N"]) == pytest.approx(PR._path_len(B, "N", [pre] + tall + [post]), abs=0.03)
    assert min(min(p[2][1], p[3][1]) for p in low) >= -(PL.COUPLE - 1) * (w + gap) and _uncoupled(low, w, gap, L) == (0.0, 0.0)


def test_reshape_keeps_the_laid_trapezoids_when_low_ones_do_not_fit():
    w, gap = 0.15, 0.25
    PR, items, laid, rec, tall, pre, post, B = _settled(w, gap, 6.0)                 # too short for 1 mm of low trapezoids
    assert PR.reshape(items, laid, [rec], (), [], B, {}) == 0 and laid["N"] == [pre] + tall + [post]
    PR, items, laid, rec, tall, pre, post, B = _settled(w, gap, 20.0)
    stub = ("N2", ("seg", "F.Cu", (0.0, -0.4), (20.0, -0.4), w))                 # fan-out copper that stays: a low trapezoid would foul it
    assert PR.reshape(items, laid, [rec], (), [stub], B, {}) == 0 and laid["N"] == [pre] + tall + [post]
    foreign = G.Items(["F.Cu"])                                                    # final copper beside the leg
    foreign.seg((0.0, w + gap), (20.0, w + gap), w, "F.Cu", "P")
    foreign.seg((0.0, -0.4), (20.0, -0.4), w, "F.Cu", "X")
    assert PR.reshape(foreign, laid, [rec], (), [], B, {}) == 0 and laid["N"] == [pre] + tall + [post]


def test_reshape_keeps_the_laid_trapezoids_when_the_measured_skew_would_grow(monkeypatch):
    """W16 USB3_M2_RX: equal copper length, but the pad-to-pad measure differed by 0.14 mm over the low trapezoids (skew 0.131 -> 0.269)."""
    PR, items, laid, rec, tall, pre, post, B = _settled(0.15, 0.25, 20.0)
    real = PR._path_len
    monkeypatch.setattr(PR, "_path_len", lambda B, net, pcs: real(B, net, pcs) + (0.14 if net == "N" and pcs != [pre] + tall + [post] else 0.0))
    assert PR.reshape(items, laid, [rec], (), [], B, {}) == 0 and laid["N"] == [pre] + tall + [post]

