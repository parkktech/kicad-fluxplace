"""Incremental placement on a routed board (w74-incplace): new off-board parts are seated in free space, every other byte
stays, the stages that would re-place or re-lay copper are skipped, the open nets are routed, a locked part never moves."""
import math
import os
import re
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g  # noqa: E402
from golden import harness as H  # noqa: E402

pcbnew = pytest.importorskip("pcbnew")
from fluxplace import incplace as IP, routediag as RD, constraints as C, geom as GM  # noqa: E402

CONS = '[placement]\nsides = "front"\nfixed = ["R1","R2","J1"]\n'
TRACK = '(segment (start 10.5 10) (end 19.5 10) (width 0.2) (layer "F.Cu") (net "B"))\n'


def routed(tmp, cons=CONS, extra="", outline=(0, 0, 40, 30), existing=None):
    """R1 - R2 - J1 locked and routed (net B), + 3 new parts off the board on a new net N1 (and nets A, B, C of the old ones)."""
    old = existing or (g.two("R1", 10, 10, "A", "B", locked=True) + g.two("R2", 20, 10, "B", "C", locked=True)
                       + g.fp("J1", 30, 20, [g.pad("1", 0, 0, "A", 0.8, 0.8), g.pad("2", 2, 0, "C", 0.8, 0.8), g.pad("3", 4, 0, "", 0.8, 0.8)], locked=True))
    new = g.two("R3", 60, 10, "C", "N1") + g.two("R4", 60, 15, "N1", "A") + g.two("R5", 60, 20, "N1", "B")
    p = H.write_board(tmp, old + TRACK + new + extra, outline=outline)
    cp = tmp / "cons.toml"
    cp.write_text(cons)
    return p, str(cp)


def blocks(path):
    """{ref: footprint text} and the text without any footprint (tracks, zones, outline ...)."""
    t = open(path).read()
    fps = {m.group(1): m.group(0) for m in re.finditer(r'\(footprint "X".*?\(property "Reference" "(\w+)"\).*?\)\)\n', t, re.S)}
    rest = t
    for b in fps.values():
        rest = rest.replace(b, "")
    return fps, rest


def test_detect(tmp_path):
    p, cp = routed(tmp_path)
    B, cons = RD.load(p), C.load(cp)
    d = IP.detect(B, cons)
    assert d["incremental"] and d["free"] == ["R3", "R4", "R5"] and not d["drift"]
    q, cq = routed(tmp_path / "b", extra=g.two("R6", 30, 5, "A", "C"))
    d2 = IP.detect(RD.load(q), C.load(cq))
    assert not d2["incremental"] and "R6" in d2["why"]                                       # an unlocked part on the board: not this case
    r, cr = routed(tmp_path / "c")
    txt = open(r).read().replace(TRACK, "")
    open(r, "w").write(txt)
    assert not IP.detect(RD.load(r), C.load(cr))["incremental"]                            # no copper: the normal floorplan


def test_place_seats_new_parts_and_changes_nothing_else(tmp_path):
    p, cp = routed(tmp_path)
    out = str(tmp_path / "out.kicad_pcb")
    moves, _back = IP.place(p, out, C.load(cp))
    assert set(moves) == {"R3", "R4", "R5"}
    f0, rest0 = blocks(p)
    f1, rest1 = blocks(out)
    assert rest0 == rest1                                                                   # tracks, zones, outline, header: byte-identical
    assert all(f0[r] == f1[r] for r in ("R1", "R2", "J1"))                                  # existing footprints: byte-identical
    B = RD.load(out)
    mine = ("R3", "R4", "R5")
    for r in mine:
        assert GM.in_outline(B, B["parts"][r]["court"], 0.3), r
    for i, a in enumerate(B["parts"]):
        for b in list(B["parts"])[i + 1:]:
            assert not GM.overlap(B["parts"][a]["court"], B["parts"][b]["court"]), (a, b)
    for r in mine:                                                                         # no pad on the existing track
        for q in B["parts"][r]["pads"]:
            rect = (q["x"] - q["ex"] - 0.2, q["y"] - q["ey"] - 0.2, q["x"] + q["ex"] + 0.2, q["y"] + q["ey"] + 0.2)
            assert not GM.seg_hits_rect((10.5, 10), (19.5, 10), rect), r
    near = min(abs(B["parts"]["R3"]["pos"][0] - B["parts"][x]["pos"][0]) for x in ("R2", "J1"))
    assert near < 15                                                                        # seated by its partners, not at the board corner


def test_intent_near_pulls(tmp_path):
    cons = CONS + '[[intent.near]]\nrefs = ["R3"]\nto = "J1"\nmax_mm = 6\nhard = false\n'
    p, cp = routed(tmp_path, cons=cons)
    out = str(tmp_path / "out.kicad_pcb")
    IP.place(p, out, C.load(cp))
    B = RD.load(out)
    assert math.dist(B["parts"]["R3"]["pos"], B["parts"]["J1"]["pos"]) < 9


def test_refuses_when_a_locked_part_would_move(tmp_path):
    p, cp = routed(tmp_path, cons=CONS + '[lock.at]\nR1 = [11, 10]\n')                      # the row disagrees with the locked part
    with pytest.raises(IP.IncError, match=r"R1.*would move|would move.*R1"):
        IP.place(p, str(tmp_path / "o.kicad_pcb"), C.load(cp))
    from fluxplace import pipeline as P

    class A:
        constraints = cp
    with pytest.raises(SystemExit, match="REFUSED.*lock.at"):
        P._apply_lock_at(A, str(tmp_path / "W"), p)


def test_refuses_when_no_seat_without_moving_a_locked_part(tmp_path):
    old = (g.fp("R1", 3, 4, [g.pad("1", -0.5, 0, "A"), g.pad("2", 0.5, 0, "B")], locked=True, court=(-2, -3, 2, 3))
           + g.fp("R2", 9, 4, [g.pad("1", -0.5, 0, "B"), g.pad("2", 0.5, 0, "C")], locked=True, court=(-2, -3, 2, 3)))
    p, cp = routed(tmp_path, existing=old, outline=(0, 0, 12, 8), cons='[placement]\nsides = "front"\nfixed = ["R1","R2"]\n')
    txt = open(p).read().replace(TRACK, '(segment (start 3.5 4) (end 8.5 4) (width 0.2) (layer "F.Cu") (net "B"))\n')
    txt = re.sub(r'(\(footprint "X" \(layer "F.Cu"\) \(at 60 10 0.0\) \(property "Reference" "R3"\))', r'\1 (fp_rect (start -3 -3) (end 3 3) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))', txt)
    open(p, "w").write(txt)
    before = open(p).read()
    with pytest.raises(IP.IncError, match=r"no legal seat for R3.*R[12]"):
        IP.place(p, str(tmp_path / "o.kicad_pcb"), C.load(cp))
    assert open(p).read() == before and not os.path.exists(tmp_path / "o.kicad_pcb")


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="the stage gates measure with kicad-cli")
def test_pipeline_floorplan_to_review(tmp_path):
    """The whole path: --from floorplan --to review on the routed board. The placement-only stages are skipped, existing parts and
    tracks keep their pose and geometry, the new net is routed (no open left), review runs."""
    import json
    import cli
    from fluxplace import pipeline as P, boardwrite as BW
    p, cp = routed(tmp_path)
    work = str(tmp_path / "W")
    a = cli.build_parser().parse_args(["pipeline", p, "--flow", "constructive", "--from", "floorplan", "--to", "review",
                                       "--workdir", work, "--constraints", cp])
    P.run(a)
    st = json.load(open(os.path.join(work, "state.json")))
    v = {k: x["verdict"] for k, x in st["stages"].items()}
    assert v["floorplan"] == "pass" and st.get("incremental")
    assert all(v[k] == "na" for k in IP.SKIP_STAGES if k != "modules")      # modules runs before floorplan, outside this range
    assert v["route"] == "pass" and "review" in v, v
    final = st["stages"]["silk"].get("board") or st["board"]
    b0, b1 = pcbnew.LoadBoard(p), pcbnew.LoadBoard(final)
    b1.BuildConnectivity()
    assert b1.GetConnectivity().GetUnconnectedCount(True) == 0
    pos = lambda b: {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, round(f.GetOrientationDegrees(), 3)) for f in b.GetFootprints()}
    p0, p1 = pos(b0), pos(b1)
    assert all(p1[r] == p0[r] for r in ("R1", "R2", "J1"))
    geo = lambda b: {(t.GetLayerName(), tuple(sorted([(t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)])), t.GetWidth(), t.IsLocked())
                     for t in b.GetTracks() if t.GetNetname() == "B" and t.GetClass() != "PCB_VIA"}
    assert {g[:3] for g in geo(b0)} <= {g[:3] for g in geo(b1)}                                # the shipped track is still there, same geometry
    assert all(g[3] for g in geo(b1) if g[:3] in {x[:3] for x in geo(b0)})                     # and locked: R5 joined its net (join lock)


def _packed(tmp, cons):
    """12 x 8 board whose front is filled by two locked parts; the new R3 has a 6 x 6 courtyard that fits nowhere on the front."""
    old = (g.fp("R1", 3, 4, [g.pad("1", -0.5, 0, "A"), g.pad("2", 0.5, 0, "B")], locked=True, court=(-2, -3, 2, 3))
           + g.fp("R2", 9, 4, [g.pad("1", -0.5, 0, "B"), g.pad("2", 0.5, 0, "C")], locked=True, court=(-2, -3, 2, 3)))
    p, cp = routed(tmp, existing=old, outline=(0, 0, 12, 8), cons=cons)
    txt = open(p).read().replace(TRACK, '(segment (start 3.5 4) (end 8.5 4) (width 0.2) (layer "F.Cu") (net "B"))\n')
    txt = re.sub(r'(\(footprint "X" \(layer "F.Cu"\) \(at 60 10 0.0\) \(property "Reference" "R3"\))', r'\1 (fp_rect (start -2.5 -2.5) (end 2.5 2.5) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))', txt)
    open(p, "w").write(txt)
    return p, cp


def test_back_side_seat_when_the_policy_allows(tmp_path):
    p, cp = _packed(tmp_path, '[placement]\nsides = "both"\nfixed = ["R1","R2"]\n[placement.heights]\n"R*" = 0.6\n')
    out = str(tmp_path / "o.kicad_pcb")
    moves, back = IP.place(p, out, C.load(cp))
    assert "R3" in back
    f0, rest0 = blocks(p)
    f1, rest1 = blocks(out)
    assert rest0 == rest1 and f0["R1"] == f1["R1"] and f0["R2"] == f1["R2"]
    B = RD.load(out)
    assert B["parts"]["R3"]["side"] == "B.Cu" and GM.in_outline(B, B["parts"]["R3"]["court"], 0.3)
    assert all(q["layers"] == {"B.Cu"} for q in B["parts"]["R3"]["pads"])


def test_back_side_refused_by_the_front_policy(tmp_path):
    p, cp = _packed(tmp_path, '[placement]\nsides = "front"\nfixed = ["R1","R2"]\n')
    with pytest.raises(IP.IncError, match=r"no legal seat for R3.*back side not allowed"):
        IP.place(p, str(tmp_path / "o.kicad_pcb"), C.load(cp))


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="the stage gates measure with kicad-cli")
def test_swapped_connector_pad_on_foreign_copper_is_stripped_and_routed(tmp_path):
    """J1 was swapped in place (its third pin is new, net N9) and a shipped track of net B ends on that pin: the pipeline hands that copper
    to the re-net strip; the rest of the shipped copper stays and the board ends fully connected."""
    import json
    import cli
    from fluxplace import pipeline as P
    p, cp = routed(tmp_path)
    txt = open(p).read().replace('(pad "3" smd rect (at 4 0 0.0) (size 0.8 0.8) (layers "F.Cu"))', '(pad "3" smd rect (at 4 0 0.0) (size 0.8 0.8) (layers "F.Cu") (net "N9"))')
    txt = txt.replace(TRACK, TRACK + '(segment (start 34 17) (end 34 20) (width 0.2) (layer "F.Cu") (net "B"))\n')
    txt = txt.replace('(pad "1" smd rect (at -0.5 0 0.0) (size 0.5 0.5) (layers "F.Cu") (net "N1")))\n(footprint "X" (layer "F.Cu") (at 60 15',
                      '(pad "1" smd rect (at -0.5 0 0.0) (size 0.5 0.5) (layers "F.Cu") (net "N9")))\n(footprint "X" (layer "F.Cu") (at 60 15')
    open(p, "w").write(txt)
    assert 'net "N9"' in txt.split('"J1"')[1].split("(footprint")[0]
    work = str(tmp_path / "W")
    a = cli.build_parser().parse_args(["pipeline", p, "--flow", "constructive", "--from", "floorplan", "--to", "route",
                                       "--workdir", work, "--constraints", cp])
    P.run(a)
    st = json.load(open(os.path.join(work, "state.json")))
    assert st.get("renet") and "B" in st["renet"]["nets"] and any("J1" in x for x in st["renet"]["pads"])
    b = pcbnew.LoadBoard(st["board"])
    b.BuildConnectivity()
    assert b.GetConnectivity().GetUnconnectedCount(True) == 0


def test_route_layers_come_from_the_board_not_a_fixed_stack(tmp_path):
    """Ledger 2026-11-27: the pipeline's --layers default was a 6-layer signal set; on this 4-copper-layer board the router was handed
    In3.Cu and laid a segment there whenever a net needed a layer change (about 1 run in 3): KRT graded it routed, the net was open."""
    import cli
    from fluxplace import pipeline as P
    p, cp = routed(tmp_path)
    a = cli.build_parser().parse_args(["pipeline", p, "--workdir", str(tmp_path / "W"), "--constraints", cp])
    assert a.layers is None                                              # no project's stack is baked into the parser
    cu = RD.load(p)["copper"]
    lay = P.route_layers(p, None, C.load(cp))
    assert lay and set(lay) <= set(cu) and {cu[0], cu[-1]} <= set(lay)
    assert P.route_layers(p, [cu[-1], cu[0]], None) == [cu[0], cu[-1]]    # an explicit list is kept, in stack order
    with pytest.raises(SystemExit, match="not a copper layer"):
        P.route_layers(p, ["F.Cu", "In7.Cu"], None)


def test_class_clearance_does_not_depend_on_pcbnew_having_saved_the_project(tmp_path):
    """Ledger 2026-11-27: a minimal .kicad_pro (rules, no net classes) read as class clearance 0, so the router got the 0.1 floor; after
    pcbnew had saved the project once (it writes its built-in Default class, 0.2) the same board routed at 0.2.  Both states read 0.2."""
    import json
    from fluxplace import routerules as RR
    p, cp = routed(tmp_path)
    pro = os.path.splitext(p)[0] + ".kicad_pro"
    assert not json.load(open(pro)).get("net_settings")                  # the fixture's project is the minimal one
    r0 = RR.request_clearance(RR.rules(C.load(cp), p, None, None, default=0.2))
    j = json.load(open(pro))
    j["net_settings"] = {"classes": [{"name": "Default", "clearance": 0.2, "track_width": 0.2}]}
    json.dump(j, open(pro, "w"))
    r1 = RR.request_clearance(RR.rules(C.load(cp), p, None, None, default=0.2))
    assert r0 == r1 == 0.2
    j["net_settings"]["classes"][0]["clearance"] = 0.15                  # a class the project does declare is read as written
    json.dump(j, open(pro, "w"))
    assert RR._pro_class_clearance(p) == 0.15
    assert RR._pro_class_clearance(str(tmp_path / "none.kicad_pcb")) == 0.0


def test_support_part_is_seated_after_and_beside_its_new_ic(tmp_path):
    """A new IC and its decoupling cap both off the board: the cap has only rail nets (no pull), so it was ranked first and seated before
    the IC, anywhere.  `[power.<net>] support = { C9 = "U9.1" }` names its pin: the cap is seated after the IC, at that pad."""
    rails = "".join(g.two(f"R{10 + i}", 4, 4 + 3 * i, "VCC", "GND", locked=True) for i in range(9))
    old = rails + g.fp("J1", 44, 20, [g.pad("1", 0, 0, "A", 0.8, 0.8), g.pad("2", 2, 0, "C", 0.8, 0.8)], locked=True)
    new = (g.fp("U9", 70, 10, [g.pad("1", -1, -1, "VCC", 0.6, 0.6), g.pad("2", 1, -1, "A", 0.6, 0.6), g.pad("3", 1, 1, "C", 0.6, 0.6), g.pad("4", -1, 1, "GND", 0.6, 0.6)])
           + g.two("C9", 70, 20, "VCC", "GND"))
    p = H.write_board(tmp_path, old + '(segment (start 4 4) (end 4 7) (width 0.2) (layer "F.Cu") (net "VCC"))\n' + new, outline=(0, 0, 50, 30))
    cp = tmp_path / "cons.toml"
    cp.write_text('[placement]\nsides = "front"\nfixed = ["J1","R10","R11","R12","R13","R14","R15","R16","R17","R18"]\n[power."VCC"]\nsupport = { C9 = "U9.1" }\n')
    out = str(tmp_path / "out.kicad_pcb")
    IP.place(str(p), out, C.load(str(cp)))
    B = RD.load(out)
    u1 = next(q for q in B["parts"]["U9"]["pads"] if q["num"] == "1")
    assert math.dist(B["parts"]["U9"]["pos"], B["parts"]["J1"]["pos"]) < 12
    assert min(math.dist((q["x"], q["y"]), (u1["x"], u1["y"])) for q in B["parts"]["C9"]["pads"]) < 3.0


def test_ic_is_not_seated_where_its_signal_pads_cannot_escape(tmp_path):
    """A new IC whose nearest legal seat has shipped tracks 0.5 mm outside both pad rows: every pad is clear, so the seat was legal, and the
    router then had no way out of the pads (can1046: 3 of 5 pins of a VSON row sealed by a locked track).  A multi-pin part needs
    ESCAPE_MM of free copper outside each signal pad."""
    wall = "".join(f'(segment (start 24 {y}) (end 36 {y}) (width 0.2) (layer "F.Cu") (net "W"))\n' for y in (13.1, 16.9))
    old = (g.fp("J1", 30, 4, [g.pad("1", -1.5, 0, "A", 0.6, 0.6), g.pad("2", -0.5, 0, "B", 0.6, 0.6), g.pad("3", 0.5, 0, "C", 0.6, 0.6), g.pad("4", 1.5, 0, "D", 0.6, 0.6)], locked=True)
           + g.fp("J2", 30, 26, [g.pad("1", -1.5, 0, "E", 0.6, 0.6), g.pad("2", -0.5, 0, "F", 0.6, 0.6), g.pad("3", 0.5, 0, "G", 0.6, 0.6), g.pad("4", 1.5, 0, "H", 0.6, 0.6)], locked=True)
           + g.two("R1", 5, 5, "W", "W2", locked=True))
    pads = [g.pad(str(i + 1), -1.5 + i, -1, n, 0.4, 0.6) for i, n in enumerate("ABCD")] + [g.pad(str(i + 5), -1.5 + i, 1, n, 0.4, 0.6) for i, n in enumerate("EFGH")]
    p = H.write_board(tmp_path, old + wall + g.fp("U9", 80, 10, pads), outline=(0, 0, 60, 30))
    cp = tmp_path / "cons.toml"
    cp.write_text('[placement]\nsides = "front"\nfixed = ["J1","J2","R1"]\n')
    out = str(tmp_path / "out.kicad_pcb")
    IP.place(str(p), out, C.load(str(cp)))
    x, y = RD.load(out)["parts"]["U9"]["pos"]
    assert not (23 < x < 37 and 13.5 < y < 16.5), (x, y)       # not in the slot between the two walls


def test_support_part_stays_out_of_its_ic_escape_room(tmp_path):
    """The cap of a new IC is seated at its supply pin but not in front of the neighbouring signal pads: their escape room is what the
    router needs (can1046 run4: C404 beside the VIO pin sealed the next pad, the one net the run could not close)."""
    rails = "".join(g.two(f"R{10 + i}", 4, 4 + 3 * i, "VCC", "GND", locked=True) for i in range(9))
    old = rails + g.fp("J1", 44, 20, [g.pad("1", 0, 0, "S2", 0.8, 0.8), g.pad("2", 2, 0, "S3", 0.8, 0.8)], locked=True)
    nets = ["S1", "VCC", "S2", "S3", "S4", "GND", "S5", "S6"]
    pads = [g.pad(str(i + 1), -0.975 + 0.65 * i, -1.4 if i < 4 else 1.4, n, 0.3, 0.6) for i, n in enumerate(nets[:4])]
    pads += [g.pad(str(i + 5), -0.975 + 0.65 * i, 1.4, n, 0.3, 0.6) for i, n in enumerate(nets[4:])]
    seg = '(segment (start 4 4) (end 4 7) (width 0.2) (layer "F.Cu") (net "VCC"))\n'
    p = H.write_board(tmp_path, old + seg + g.fp("U9", 70, 10, pads) + g.two("C9", 70, 20, "VCC", "GND"), outline=(0, 0, 50, 30))
    cp = tmp_path / "cons.toml"
    cp.write_text('[placement]\nsides = "front"\nfixed = ["J1","R10","R11","R12","R13","R14","R15","R16","R17","R18"]\n[power."VCC"]\nsupport = { C9 = "U9.2" }\n')
    out = str(tmp_path / "out.kicad_pcb")
    IP.place(str(p), out, C.load(str(cp)))
    B = RD.load(out)
    cx, cy = B["parts"]["U9"]["pos"]
    for q in B["parts"]["U9"]["pads"]:
        if not q["net"].startswith("S"):
            continue
        along_x = q["ex"] > q["ey"]
        s = 1 if ((q["x"] - cx) if along_x else (q["y"] - cy)) >= 0 else -1
        x0, x1 = sorted((q["x"] + s * q["ex"], q["x"] + s * (q["ex"] + IP.ESCAPE_MM))) if along_x else (q["x"] - q["ex"], q["x"] + q["ex"])
        y0, y1 = (q["y"] - q["ey"], q["y"] + q["ey"]) if along_x else sorted((q["y"] + s * q["ey"], q["y"] + s * (q["ey"] + IP.ESCAPE_MM)))
        for c in B["parts"]["C9"]["pads"]:
            assert not (c["x"] - c["ex"] < x1 and x0 < c["x"] + c["ex"] and c["y"] - c["ey"] < y1 and y0 < c["y"] + c["ey"]), (q["num"], c["num"])


def test_shipped_copper_of_the_nets_new_parts_join_is_locked(tmp_path):
    """The new parts' nets enter the route scope whole; a rail among them (hundreds of shipped items) was then re-laid by the rail steps far
    from the change (can1046 run5: a +3V3 branch 35 mm away moved In2.Cu -> B.Cu).  The shipped copper of a joined net is locked at the
    incremental entry: the rail and repair steps only rip unlocked copper, and the manifest keeps locked items (they may grow)."""
    from fluxplace import pipeline as PL
    p, _cp = routed(tmp_path)
    st = {}
    out = PL._lock_joined(str(tmp_path / "W"), str(p), st, {"R5"})          # R5 joins net B (routed) and the new net N1
    assert out != str(p) and st["joined"] == {"nets": ["B"], "locked": 1}
    seg = re.search(r'\(segment.*?\(net "B"\)\s*\)', open(out).read(), re.S).group(0)
    assert "(locked yes)" in seg
    st2 = {}
    assert PL._lock_joined(str(tmp_path / "W2"), str(p), st2, {"R3"}) == str(p) or st2.get("joined", {}).get("nets") == ["C"]
    assert PL._lock_joined(str(tmp_path / "W3"), out, {}, {"R5"}) == out                                   # already locked: nothing to do
