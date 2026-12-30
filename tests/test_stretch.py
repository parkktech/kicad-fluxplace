"""`fluxplace stretch`: the board grows a little and the room lands between the parts, not in a strip at the edge."""
import re
import uuid
import pytest
from fluxplace import legality as LGL, routediag as RD, stretch as S
import pcbgen as G
import planboards as PB
from test_autoroute import rules


def kicad(path):
    """With two copper layers: the usual three are no board KiCad itself loads."""
    text = open(path).read()
    with open(path, "w") as f:
        f.write(re.sub(r"\(layers \(0 .*", '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))', text, count=1))
    return path


def grid(tmp_path, extra="", name="b.kicad_pcb", skip=()):
    body = "".join(G.two(f"R{10 * j + i}", 6 + 9 * i, 6 + 9 * j, f"A{i}{j}", f"B{i}{j}", court=(-4, -4, 4, 4))
                   for i in range(8) for j in range(4) if (i, j) not in skip)
    return kicad(G.board(tmp_path, body + extra, name=name, outline=(0, 0, 76, 40)))


def gaps(B, row):
    c = sorted(B["parts"][f"R{10 * row + i}"]["court"] for i in range(8))
    return [round(b[0] - a[2], 3) for a, b in zip(c, c[1:])]


def test_the_room_of_a_grown_edge_is_shared_between_the_parts(tmp_path):
    b = grid(tmp_path)
    out = str(tmp_path / "o.kicad_pcb")
    r = S.run(b, {}, None, (0, 3, 0, 0), out, log=lambda *_: None)
    A, B = RD.load(b), RD.load(out)
    assert B["bbox"][2] - B["bbox"][0] == pytest.approx(79)
    old, new = gaps(A, 0), gaps(B, 0)
    assert all(n >= o for o, n in zip(old, new)) and sum(n > o + 0.1 for o, n in zip(old, new)) >= 6
    assert max(new) - min(new) < 0.6                                  # evenly, not all of it in one gap
    assert all(B["parts"][q]["pos"][1] == pytest.approx(A["parts"][q]["pos"][1]) for q in A["parts"])
    assert not LGL.Legal(B, {}).issues()["overlap"] and r["moved"] >= 24


def test_the_room_goes_where_the_pins_stand_closest(tmp_path):
    """One part of the board is crowded with pins, the rest is not: with `dense` the gaps open there."""
    pin = lambda k, x, y: G.two(f"R{k}", x, y, f"A{k}", f"B{k}", court=(-0.9, -0.5, 0.9, 0.5))          # noqa: E731
    at = [(4 + 2.2 * i, 6 + 1.4 * j) for i in range(10) for j in range(20)] + [(30 + 8 * i, 6 + 7 * j) for i in range(6) for j in range(4)]
    b = G.board(tmp_path, "".join(pin(k, *a) for k, a in enumerate(at)), outline=(0, 0, 76, 40))
    got = {}
    for dense in (0, 40):
        out = str(tmp_path / f"o{dense}.kicad_pcb")
        S.run(b, {"stretch": {"split": [0.0, 0.0], **({"dense": dense} if dense else {})}}, None, (0, 6, 0, 0), out, log=lambda *_: None)
        B = RD.load(out)
        assert B["bbox"][2] - B["bbox"][0] == pytest.approx(82) and not LGL.Legal(B, {}).issues()["overlap"]
        got[dense] = B["parts"]["R190"]["pos"][0] - 23.8                 # how far the last column of the crowd has moved
    assert got[40] > 1.8 * got[0] > 1, got


def test_the_room_goes_where_the_last_route_got_stuck(tmp_path):
    """An even board whose last route left its connections open in one place: with `jams` the gaps open there, not by the pins and not all over."""
    b = grid(tmp_path)
    (tmp_path / "last.autoroute.txt").write_text("result conflicts 0 open 6\nsealed A33 A33 (no way on its layers) at 33.0,15.0 F.Cu\n"
                                                 + "".join(f"sealed A{k} A{k} at {31 + k}.5,14.0 B.Cu\n" for k in range(5)) + "pair A B: 1 / 1 mm\n")
    at = S.jams(str(tmp_path / "last.autoroute.txt"))
    assert len(at) == 6 and at[0] == (33.0, 15.0)
    got = {}
    for name, stuck in (("even", None), ("jams", at)):
        out = str(tmp_path / f"{name}.kicad_pcb")
        S.run(b, {"stretch": {"split": [0.0, 0.0]}}, None, (0, 6, 0, 0), out, log=lambda *_: None, stuck=stuck)
        B = RD.load(out)
        assert B["bbox"][2] - B["bbox"][0] == pytest.approx(82) and not LGL.Legal(B, {}).issues()["overlap"]
        got[name] = [n - o for o, n in zip(gaps(RD.load(b), 1), gaps(B, 1))]
    assert sum(got["jams"][2:4]) > 1.8 * sum(got["even"][2:4]) and sum(got["jams"][2:4]) > 2.4, got
    with pytest.raises(SystemExit, match="names no open connection"):
        (tmp_path / "none.txt").write_text("result conflicts 0 open 0\n")
        S.jams(str(tmp_path / "none.txt"))


def test_a_part_that_keeps_its_place_is_never_run_over(tmp_path):
    b = grid(tmp_path)
    out = str(tmp_path / "o.kicad_pcb")
    S.run(b, {"stretch": {"hold": ["R5"], "split": [0.0, 0.0]}}, None, (0, 6, 0, 0), out, log=lambda *_: None)
    A, B = RD.load(b), RD.load(out)
    assert B["parts"]["R5"]["pos"] == pytest.approx(A["parts"]["R5"]["pos"])
    assert min(gaps(B, 0)) >= S.KEEP - 1e-6 and not LGL.Legal(B, {}).issues()["overlap"]
    assert B["parts"]["R7"]["pos"][0] > A["parts"]["R7"]["pos"][0] + 3          # what stands ahead of it goes on


def test_small_parts_behind_a_large_one_go_with_it(tmp_path):
    c = G.two("C1", 41, 15, "A", "B", court=(-0.5, -0.5, 0.5, 0.5), side="B")
    u = G.two("U1", 38, 14, "A", "B", court=(-5, -5, 5, 5))
    b = G.board(tmp_path, u + c, outline=(0, 0, 76, 40))
    out = str(tmp_path / "o.kicad_pcb")
    S.run(b, {}, None, (0, 8, 0, 0), out, log=lambda *_: None)
    A, B = RD.load(b), RD.load(out)
    d = [B["parts"][r]["pos"][0] - A["parts"][r]["pos"][0] for r in ("U1", "C1")]
    assert d[0] == pytest.approx(d[1]) and d[0] > 1


def test_a_region_no_part_may_enter_holds_the_part_back_and_a_region_can_follow_a_part(tmp_path):
    b = grid(tmp_path)
    B0 = RD.load(b)
    x = B0["parts"]["R7"]["court"][2] + 0.2
    text = ('[[intent.region]]\nname = "closed"\nrect = [%s, 0.0, 79.0, 9.0]\nside = "F"\nkeep = "out"\nhard = true\n'
            '[[intent.region]]\nname = "room"\nrect = [20.0, 30.0, 22.0, 31.0]\nside = "F"\nkeep = "out"\nmax_height_mm = 99.0\nhard = true\n'
            '[lock.at]\nR36 = [60.0, 33.0, "F", 0]\n' % x)
    import tomllib
    cons = tomllib.loads(text + '[stretch.follow]\nroom = "R36"\n')
    out = str(tmp_path / "o.kicad_pcb")
    r = S.run(b, cons, None, (0, 4, 0, 0), out, log=lambda *_: None)
    B = RD.load(out)
    assert B["parts"]["R7"]["court"][2] <= x + 0.02 and B["parts"]["R37"]["court"][2] > x + 1
    d = r["moves"]["R36"][0]
    t = tomllib.loads(S.constraints_text(text, cons, r["moves"], cons["stretch"]))
    assert d > 1 and t["lock"]["at"]["R36"] == [pytest.approx(60 + d), 33, "F", 0]
    assert t["intent"]["region"][1]["rect"] == pytest.approx([20 + d, 30, 22 + d, 31]) and t["intent"]["region"][0]["rect"][0] == pytest.approx(x)


def test_a_board_with_tracks_is_refused(tmp_path):
    b = grid(tmp_path, extra='(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net "A00"))\n')
    with pytest.raises(SystemExit, match="before the fanout"):
        S.run(b, {}, None, (0, 1, 0, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None)


def test_what_belongs_to_a_part_at_the_growing_edge_goes_with_it_and_not_the_other_way_round(tmp_path):
    b = grid(tmp_path)
    cons = {"stretch": {"edge": ["R7"], "together": [["R7", "R6"]]}}
    out = str(tmp_path / "o.kicad_pcb")
    r = S.run(b, cons, None, (0, 3, 0, 0), out, log=lambda *_: None)
    assert r["moves"]["R7"][0] == r["moves"]["R6"][0] == pytest.approx(3) and r["moves"]["R5"][0] < 2.5


def test_a_part_in_the_way_of_a_region_that_follows_a_part_goes_with_that_part(tmp_path):
    b = grid(tmp_path)
    c = RD.load(b)["parts"]["R17"]["court"]
    cons = {"intent": {"region": [{"name": "room", "rect": [c[0] - 3.0, 8.0, c[0] - 0.1, 30.0], "side": "F", "keep": "out", "max_height_mm": 0.0, "hard": True}]},
            "stretch": {"hold": ["R17"], "follow": {"room": "R36"}}}
    out = str(tmp_path / "o.kicad_pcb")
    try:
        r = S.run(b, cons, None, (0, 4, 0, 0), out, log=lambda *_: None)
    except SystemExit as e:
        pytest.fail(str(e))
    assert r["moves"].get("R36", [0])[0] == 0                              # the region would have run into the part that stays


def test_a_recess_in_the_edge_goes_with_the_plug_in_it(tmp_path):
    pts = [(0, 0), (50, 0), (50, 6), (64, 6), (64, 0), (90, 0), (90, 40), (0, 40)]
    edge = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))\n' for a, b in zip(pts, pts[1:] + pts[:1]))
    body = (G.two("J1", 57, 10, "A", "B", court=(-6.5, -3.5, 6.5, 3.5)) + G.two("J2", 72, 8, "A", "B", court=(-7.5, -6, 7.5, 6))
            + G.two("R1", 40, 10, "A", "B", court=(-4, -4, 4, 4)))
    b = G.board(tmp_path, body, edge=edge)
    out = str(tmp_path / "o.kicad_pcb")
    r = S.run(b, {"stretch": {"edge": ["J1", "J2"], "split": [50.0, 40.0]}}, None, (0, 4, 2, 0), out, log=lambda *_: None)
    x, y = r["moves"]["J1"]
    assert y == -2 and 0 < x < 2 and r["moves"]["J2"][0] >= x
    P = S._corners(open(out).read(), RD.load(out))
    assert (round(50 + x, 3), 4.0) in P and (round(64 + x, 3), 4.0) in P and (94.0, -2.0) in P and (0.0, 40.0) in P
    assert not LGL.Legal(RD.load(out), {}).issues()["outside"]


def test_a_capacitor_may_not_drift_past_the_limit_of_the_pin_it_serves(tmp_path):
    """On a shared rail a capacitor serves the pin that lies within its limit, pad centre to pad centre. The allowance for a fine-pitch part
    hid that it had left that range, and the gate then counted it to another part far away."""
    ic = lambda ref, x, own: PB.fp(ref, x, 30, [PB.pad(str(i + 1), -3, (i - 3.5) * 0.5, n, 1.0, 0.25)      # noqa: E731
                                                for i, n in enumerate(["V3", "GND"] + [f"{own}{k}" for k in range(6)])])
    cap = PB.fp("C1", 22.3, 28.25, [PB.pad("1", 0, 0, "V3", 0.5, 0.5), PB.pad("2", -1, 0, "GND", 0.5, 0.5)])
    B, cons = RD.load(PB.write(tmp_path, ic("U1", 30, "A") + ic("U2", 70, "B") + cap)), {"intent": {"enabled": True}}
    own = S._owned(B, cons, None)
    assert [(o, s["ref"], s["how"]) for o, s in own] == [("U1", "C1", "near")]
    assert ("support", "C1 - U1") not in S._broken(B, cons, None, own)              # 4.7 mm of 5
    for p in B["parts"]["C1"]["pads"]:
        p["x"] -= 0.5
    assert ("support", "C1 - U1") in S._broken(B, cons, None, own)                  # 5.2 mm; 4.6 with the allowance


def test_a_wished_near_rule_does_not_lift_the_limit_of_the_pin_a_part_serves(tmp_path):
    """The check before the route lets only a hard `near` rule take the place of the limit. Here any did: a resistor with a wish went past
    its limit while the board grew, and nothing was said before the last step."""
    ic = PB.fp("U1", 30, 30, [PB.pad(str(i + 1), -3, (i - 3.5) * 0.5, n, 1.0, 0.25) for i, n in enumerate(["V3", "GND"] + [f"A{k}" for k in range(6)])])
    cap = PB.fp("C1", 22.3, 28.25, [PB.pad("1", 0, 0, "V3", 0.5, 0.5), PB.pad("2", -1, 0, "GND", 0.5, 0.5)])
    B = RD.load(PB.write(tmp_path, ic + cap))
    for hard, held in ((False, ["C1"]), (True, [])):
        cons = {"intent": {"enabled": True, "near": [{"name": "wish", "refs": ["C1"], "to": "U1", "max_mm": 12.0, "hard": hard}]}}
        assert [s["ref"] for _ic, s in S._owned(B, cons, None)] == held


def track(a, b, net, layer="F.Cu", lock=False):
    return (f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.13) {"(locked yes) " if lock else ""}(layer "{layer}") (net "{net}") (uuid "{uuid.uuid4()}"))\n')


def via(x, y, net, lock=False):
    return f'(via (at {x} {y}) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") {"(locked yes) " if lock else ""}(net "{net}") (uuid "{uuid.uuid4()}"))\n'


def test_tracks_go_along_with_the_parts_they_end_on_and_the_others_with_the_ground(tmp_path):
    """The board grows with its copper: ends stay in their pads, what is locked beside a pin goes with the pin, free tracks keep their
    distance to each other in whole steps, and a routed board of the same placement is stretched in the same way."""
    step = 0.13334
    pad = {r: q for r, p in RD.load(grid(tmp_path))["parts"].items() for q in p["pads"] if q["num"] == "1"}
    q = pad["R37"]
    lone = [track((x, 2), (x, 38), "A00", "B.Cu") for x in (60.0, 60.26668)]
    cu = "".join(lone) + track((q["x"], q["y"]), (q["x"], q["y"] + 2.2), q["net"], lock=True) + via(q["x"], q["y"] + 2.2, q["net"], lock=True)
    b, r = grid(tmp_path, extra=cu), grid(tmp_path, extra=cu + via(40, 20, "A00"), name="r.kicad_pcb")
    out, out2 = str(tmp_path / "o.kicad_pcb"), str(tmp_path / "o2.kicad_pcb")
    got = S.run(b, {}, None, (0, 8 * step, 0, 0), out, log=lambda *_: None, step=step, copper=True, routed=r, routed_out=out2)
    d = got["moves"]["R37"][0]
    assert d > 3 * step and got["moves"]["R37"][1] == 0
    for path in (out, out2):
        B = RD.load(path)
        p = next(x for x in B["parts"]["R37"]["pads"] if x["num"] == "1")
        s = next(x for x in B["segs"] if x["locked"])
        assert s["a"] == pytest.approx((p["x"], p["y"]), abs=1e-4) and s["b"] == pytest.approx((p["x"], p["y"] + 2.2), abs=1e-4)
        v = next(x for x in B["vias"] if x["locked"])
        assert (v["x"], v["y"]) == pytest.approx((p["x"], p["y"] + 2.2), abs=1e-4)
        free = sorted((x for x in B["segs"] if not x["locked"]), key=lambda x: x["a"][0])
        for a, z in zip(free[0]["a"] + free[0]["b"], free[1]["a"] + free[1]["b"]):
            assert abs(z - a) < 1e-6 or z - a > 0.26667
        move = [(x["a"][0] - x0) / step for x, x0 in zip(free, (60.0, 60.26668))]
        assert all(m > 1 and m == pytest.approx(round(m), abs=1e-3) for m in move)
        assert len(B["vias"]) == (1 if path == out else 2)


def test_locked_vias_that_came_too_close_slide_or_are_left_to_the_router(tmp_path):
    """A stretched board has parts of the other side where a via went to.  A single supply via goes, the vias in a pad slide inside it, and a
    signal via slides with its stub; what stands well stays."""
    parts = G.two("R1", 6, 6, "A", "GND") + G.two("R2", 6, 14, "A", "GND") + G.two("R3", 16, 6, "B", "C")
    b = G.board(tmp_path, parts, outline=(0, 0, 24, 20))
    B = RD.load(b)["parts"]
    at = lambda r, n: next((q["x"], q["y"]) for q in B[r]["pads"] if q["net"] == n)              # noqa: E731
    (gx, gy), (hx, hy), (cx, cy) = at("R1", "GND"), at("R2", "GND"), at("R3", "C")
    cu = "".join(track(p, (p[0], p[1] + 1.6), n, lock=True) + via(p[0], p[1] + 1.6, n, lock=True) for p, n in (((gx, gy), "GND"), ((hx, hy), "GND"), ((cx, cy), "C")))
    near = track((gx - 2, gy + 1.9), (gx + 2, gy + 1.9), "B", "B.Cu") + track((cx - 2, cy + 1.9), (cx + 2, cy + 1.9), "A", "B.Cu")
    board = kicad(G.board(tmp_path, parts + cu + near, outline=(0, 0, 24, 20), name="s.kicad_pcb"))
    rules(board)
    got = S.settle(board, {"power": {"VCC": {}}}, 0.1, log=lambda *_: None)
    assert len(got["gone"]) == 1 and got["slid"] == 1 and got["fewer"] == [] and got["left"] == []
    now = RD.load(board)
    assert {v["net"] for v in now["vias"]} == {"GND", "C"} and len(now["vias"]) == 2
    c = next(v for v in now["vias"] if v["net"] == "C")
    s = next(x for x in now["segs"] if x["net"] == "C")
    assert c["y"] < cy + 1.6 - 0.05 and (c["x"], c["y"]) == pytest.approx(s["b"], abs=1e-4) and s["a"] == pytest.approx((cx, cy), abs=1e-4)
    assert next(v for v in now["vias"] if v["net"] == "GND")["y"] == pytest.approx(hy + 1.6, abs=1e-4)
    assert S.settle(board, {"power": {"VCC": {}}}, 0.1, log=lambda *_: None) == {"gone": [], "slid": 0, "fewer": [], "pairs": [], "left": []}


def test_a_laid_pair_with_copper_too_close_comes_off_whole_and_the_other_pair_stays(tmp_path):
    lay = "".join(track((3, y + d), (20, y + d), n + s, "B.Cu", lock=True) for n, y in (("X_", 5), ("Y_", 12)) for s, d in (("P_A", 0), ("N_A", 0.4)))
    body = G.two("R1", 6, 9, "A", "B") + "".join(G.two(f"R{i}", 6 + 5 * i, 16, f"{n}P_A", f"{n}N_A") for i, n in ((2, "X_"), (3, "Y_")))
    board = rules(kicad(G.board(tmp_path, body + lay + via(10, 5.1, "A", lock=True), outline=(0, 0, 30, 20), name="s.kicad_pcb")))
    got = S.settle(board, {"power": {"VCC": {}}, "pairs": {"X_": {}, "Y_": {}}}, 0.1, reach=0.1, log=lambda *_: None)
    assert got["pairs"] == [["X_P_A", "X_N_A"]] and got["left"] == []
    assert sorted(s["net"] for s in RD.load(board)["segs"]) == ["Y_N_A", "Y_P_A"]


def test_a_via_that_ended_up_on_a_pin_of_another_net_keeps_its_own_net(tmp_path):
    """KiCad names it after the pin when it loads the board: the ground via would turn into copper of the signal."""
    body = G.two("R1", 6, 9, "A", "GND") + G.two("R2", 20, 9, "B", "GND")
    x = next(q["x"] for q in RD.load(G.board(tmp_path, body, outline=(0, 0, 30, 20)))["parts"]["R2"]["pads"] if q["net"] == "B")
    board = rules(kicad(G.board(tmp_path, body + via(x, 9.2, "GND", lock=True), outline=(0, 0, 30, 20), name="s.kicad_pcb")))
    got = S.settle(board, {"power": {"VCC": {}}}, 0.1, log=lambda *_: None)
    v = RD.load(board)["vias"]
    assert got["slid"] == 1 and v[0]["net"] == "GND" and abs(v[0]["y"] - 9.2) > 0.2


def test_a_plug_a_second_board_fits_on_keeps_its_place_along_one_edge(tmp_path):
    b = grid(tmp_path)
    r = S.run(b, {"stretch": {"hold_x": ["R3"]}}, None, (0, 2, 2, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None)
    assert r["moves"]["R3"][0] == 0 and r["moves"]["R3"][1] < -1 and r["moves"]["R13"][0] > 0.2


def test_with_tracks_only_whole_steps_and_only_a_route_of_this_placement(tmp_path):
    b = grid(tmp_path, extra=track((1, 1), (2, 1), "A00"))
    with pytest.raises(SystemExit, match="whole steps"):
        S.run(b, {}, None, (0, 1, 0, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None, step=0.13334, copper=True)
    other = grid(tmp_path, name="r.kicad_pcb", skip=((7, 3),))
    with pytest.raises(SystemExit, match="not a route of this placement: 1 part"):
        S.run(b, {}, None, (0, 1, 0, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None, copper=True, routed=other, routed_out=str(tmp_path / "o2.kicad_pcb"))


def test_a_routed_board_opened_along_lines_keeps_its_tracks_whole(tmp_path):
    """Moved each for itself, the parts shear the tracks between them.  Along a cut line all beyond it goes as one: every net stays in one piece,
    no two tracks come closer than they were, and the room opens where the last route got stuck."""
    step = 0.13334
    at = lambda i, j: (i * 5 * step, j * 5 * step)                                                # noqa: E731
    free = [track(at(3 + 2 * k, 3), at(3 + 2 * k, 50), f"A{k}0", "B.Cu") + track(at(60 + 2 * k, 10), at(80 + 2 * k, 30), f"B{k}0", "B.Cu") for k in range(8)]
    wide = [track(at(4, 12 + 2 * k), at(100, 12 + 2 * k), f"A{k}1", "In1.Cu") for k in range(8)]
    cu = "".join(free + wide)
    b, r = grid(tmp_path), grid(tmp_path, extra=cu, name="r.kicad_pcb")
    stuck = [(28.5, 15.0), (28.5, 24.0)]
    out, out2 = str(tmp_path / "o.kicad_pcb"), str(tmp_path / "o2.kicad_pcb")
    got = S.run(b, {}, None, (0, 4 * step, 4 * step, 0), out, log=lambda *_: None, step=step, routed=r, routed_out=out2, stuck=stuck, cuts=1)
    assert {v for m in got["moves"].values() for v in m} <= {0, round(4 * step, 6), round(-4 * step, 6)}          # all or nothing
    A, B = RD.load(r), RD.load(out2)
    assert B["bbox"][2] - B["bbox"][0] == pytest.approx(76 + 4 * step, abs=1e-3)

    def ends(s):
        return [tuple(round(v, 3) for v in s[k]) for k in ("a", "b")]
    for net in {s["net"] for s in A["segs"]}:
        n = [p for s in B["segs"] if s["net"] == net for p in ends(s)]
        assert sum(n.count(p) == 1 for p in set(n)) == 2 and all(n.count(p) < 3 for p in n), net       # one line without a gap or a branch
    from fluxplace import pairgeo as G2

    def closest(X):
        return min(G2.seg_seg(s["a"], s["b"], t["a"], t["b"]) for i, s in enumerate(X["segs"]) for t in X["segs"][:i] if s["net"] != t["net"] and s["layer"] == t["layer"])
    assert closest(B) >= min(closest(A), 2 * step) - 0.05
    old, new = gaps(RD.load(b), 1), gaps(RD.load(out), 1)
    assert max(n - o for o, n in zip(old, new)) == pytest.approx(4 * step, abs=1e-3) and new[2] - old[2] == pytest.approx(4 * step, abs=1e-3)


def test_a_line_never_parts_what_must_stay_together_nor_moves_what_is_held(tmp_path):
    b = grid(tmp_path, extra=track((1, 1), (2, 1), "A00", "B.Cu"))
    cons = {"stretch": {"hold": ["R13"], "together": [["R14", "R15"]]}}
    got = S.run(b, cons, None, (0, 0.8, 0, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None, step=0.1, copper=True, stuck=[(46.5, 15.0)], cuts=2)
    m = got["moves"]
    assert "R13" not in m and m.get("R14", 0) == m.get("R15", 0)
    with pytest.raises(SystemExit, match="with tracks"):
        S.run(grid(tmp_path), {}, None, (0, 0.8, 0, 0), str(tmp_path / "o.kicad_pcb"), log=lambda *_: None, step=0.1, cuts=1)


def test_no_part_goes_before_a_fine_pin_that_was_free(tmp_path):
    """The check before a route refuses a board with a part right before a fine pin: a move that puts one there breaks a rule like any other."""
    from fluxplace import preroute as PR
    u = G.ic("U1", 30, 20, [f"N{i}" for i in range(8)], court=(-3.3, -1.2, 3.3, 1.2))
    x = max(p["x"] + p["ex"] for p in RD.load(kicad(G.board(tmp_path, u, name="u.kicad_pcb", outline=(0, 0, 60, 40))))["parts"]["U1"]["pads"])
    b = kicad(G.board(tmp_path, G.ic("U1", 30, 20, [f"N{i}" for i in range(8)], court=(30 - x, -1.2, x - 30, 1.2))
                      + G.fp("X1", x + 1.3, 21.9, [G.pad("1", 0, 0, "Q", 0.5, 0.5)], court=(-1.02, -0.6, 1.02, 0.6)), outline=(0, 0, 60, 40)))
    assert not PR.pin_escape_blocked(RD.load(b))
    out = str(tmp_path / "o.kicad_pcb")
    said = []
    S.run(b, {"stretch": {"hold": ["U1"], "split": [0.0, 39.0]}}, None, (0, 0, 2.0, 0), out, log=said.append)
    assert not PR.pin_escape_blocked(RD.load(out)), said
    assert any("escape X1 before U1." in t for t in said), said
