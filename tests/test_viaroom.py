"""`fluxplace via-room`: small parts step aside for pins that cannot take a via."""
import re
import pytest
from fluxplace import legality as LGL, routediag as RD, viaroom as V
import pcbgen as G

Q = dict(log=lambda *_: None)


def grid_part(ref, x, y, n=7, pitch=0.8, d=0.4):
    """A ball grid on the front; every ball has a net of its own."""
    k = (n - 1) / 2 * pitch
    balls = [G.pad(f"{chr(65 + j)}{i + 1}", round(i * pitch - k, 3), round(j * pitch - k, 3), f"N{j}_{i}", d, d).replace(" rect ", " circle ") for j in range(n) for i in range(n)]
    return G.fp(ref, x, y, balls, court=(-k - 0.6, -k - 0.6, k + 0.6, k + 0.6))


def far_ends(n=7):
    """The other pin of every net, well away and with room."""
    return "".join(G.fp(f"TP{10 * j + i}", 40 + 3 * i, 4 + 3 * j, [G.pad("1", 0, 0, f"N{j}_{i}")], court=(-0.6, -0.6, 0.6, 0.6)) for j in range(n) for i in range(n))


def under(ref, x, y, **kw):
    """A part with one large pad, on the back."""
    return G.fp(ref, x, y, [G.pad("1", 0, 0, "X1", 2.6, 2.0)], side="B", court=(-1.5, -1.2, 1.5, 1.2), **kw)


def shut(board, cons=None):
    B = RD.load(board)
    room = V.Room(B, cons or {}, 0.45, 0.13, 0.2)
    return {f"{r}.{q['num']}" for r, p in B["parts"].items() for k, q in enumerate(p["pads"]) if room.places(r, k) == 0}


def test_a_part_behind_a_ball_grid_leaves_the_pins_their_vias(tmp_path):
    body = grid_part("U1", 15, 15) + far_ends() + G.fp("TP99", 70, 40, [G.pad("1", 0, 0, "X1")], court=(-0.6, -0.6, 0.6, 0.6))
    free = G.board(tmp_path, body, name="free.kicad_pcb")
    b = G.board(tmp_path, body + under("Q1", 15, 15), name="b.kicad_pcb")
    assert not shut(free) and len(shut(b)) >= 4
    out = str(tmp_path / "o.kicad_pcb")
    r = V.run(b, {}, None, out, via=0.45, clearance=0.13, **Q)
    A, B = RD.load(b), RD.load(out)
    assert r["before"] == len(shut(b)) and r["after"] == 0 and not shut(out)
    assert list(r["moves"]) == ["Q1"] and B["parts"]["U1"]["pos"] == A["parts"]["U1"]["pos"]
    assert not LGL.Legal(B, {}).issues()["overlap"]


def test_a_part_that_serves_the_pin_stays_within_its_limit(tmp_path):
    """The rule of the constraints wins over the via."""
    body = grid_part("U1", 15, 15) + far_ends() + under("Q1", 15, 15)
    b = G.board(tmp_path, body.replace('"X1"', '"N3_3"'))
    cons = {"intent": {"near": [{"refs": ["Q1"], "to": "U1", "max_mm": 1.5}]}}
    out = str(tmp_path / "o.kicad_pcb")
    r = V.run(b, cons, None, out, via=0.45, clearance=0.13, **Q)
    B = RD.load(out)["parts"]
    from fluxplace import intent as IT
    assert not r["back"] and r["moves"] and r["after"] < r["before"]        # asked before the move, so it takes a step the rule allows
    assert all(x["met"] is not False for x in IT.check(RD.load(out), cons, None, only_kinds=("near",)))
    assert B["Q1"]["pos"] != pytest.approx((60, 60))


def test_a_locked_part_and_one_told_to_hold_stay(tmp_path):
    body = grid_part("U1", 15, 15) + far_ends()
    out = str(tmp_path / "o.kicad_pcb")
    b = G.board(tmp_path, body + under("Q1", 15, 15, locked=True), name="l.kicad_pcb")
    assert not V.run(b, {}, None, out, via=0.45, clearance=0.13, **Q)["moves"]
    b = G.board(tmp_path, body + under("Q1", 15, 15), name="h.kicad_pcb")
    assert not V.run(b, {"via_room": {"hold": ["Q*"]}}, None, out, via=0.45, clearance=0.13, **Q)["moves"]


def test_nothing_moves_when_every_pin_has_its_place(tmp_path):
    b = G.board(tmp_path, grid_part("U1", 15, 15) + far_ends())
    r = V.run(b, {}, None, str(tmp_path / "o.kicad_pcb"), via=0.45, clearance=0.13, **Q)
    assert r["before"] == r["after"] == 0 and not r["moves"]


def test_a_board_with_copper_is_refused(tmp_path):
    b = G.board(tmp_path, grid_part("U1", 15, 15) + '(segment (start 30 30) (end 31 30) (width 0.2) (layer "F.Cu") (net "N0_0"))\n')
    with pytest.raises(SystemExit, match="tracks or vias"):
        V.run(b, {}, None, str(tmp_path / "o.kicad_pcb"), **Q)


def test_no_part_comes_to_stand_in_front_of_a_fine_pitch_pin(tmp_path):
    """The nearest free seat ends 0.1 mm from the fine-pitch part, in the way out of its pins: another one is taken."""
    from fluxplace import preroute as PR
    pads = [G.pad(str(i + 1), 2.0, round((i - 5) * 0.4, 3), f"F{i}", 0.6, 0.2) for i in range(11)]
    ends = "".join(G.fp(f"TP{200 + i}", 70, 4 + 3 * i, [G.pad("1", 0, 0, f"F{i}")], court=(-0.6, -0.6, 0.6, 0.6)) for i in range(11))
    fine = G.fp("U5", 7, 11, pads, side="B", locked=True, court=(-2.4, -2.6, 2.4, 2.6))
    b = G.board(tmp_path, grid_part("U1", 15, 15) + far_ends() + fine + ends + under("Q1", 15, 15))
    out = str(tmp_path / "o.kicad_pcb")
    blocked = lambda f: {p for x in PR.pin_escape_blocked(RD.load(f)) for p in x["pins"]}
    r = V.run(b, {}, None, out, via=0.45, clearance=0.13, **Q)
    assert r["moves"] and not blocked(b) and not blocked(out)


def test_what_the_check_before_the_route_newly_refuses_goes_back(tmp_path, monkeypatch):
    """A rule the step does not ask before a move is asked at the end; the part beside the refused pin returns."""
    from fluxplace import preroute as PR
    real = PR.run

    def picky(B, *a, **k):
        f, card = real(B, *a, **k)
        if B["parts"]["Q1"]["pos"] != (15, 15):
            f = f + [{"level": "FAIL", "code": "PLACE_ESCAPE_UNRESERVED", "refs": ["U1"], "msg": "U1 has no lane", "value": None, "limit": None}]
        return f, card
    monkeypatch.setattr(PR, "run", picky)
    b = G.board(tmp_path, grid_part("U1", 15, 15) + far_ends() + under("Q1", 15, 15))
    r = V.run(b, {}, None, str(tmp_path / "o.kicad_pcb"), via=0.45, clearance=0.13, **Q)
    assert r["back"] == ["Q1"] and not r["moves"]


def test_the_check_before_the_route_names_pins_without_a_via_place(tmp_path):
    """Found only after ten routes: small parts behind a grid had taken the via places. Asked by the gates, on a placement without copper."""
    from fluxplace import preroute as PR
    cons = {"fab": {"min_via_dia_mm": 0.45}, "route": {"min_clearance_mm": 0.13}}
    body = grid_part("U1", 15, 15) + far_ends() + G.fp("TP99", 70, 40, [G.pad("1", 0, 0, "X1")], court=(-0.6, -0.6, 0.6, 0.6))
    code = lambda B, **k: [f for f in PR.run(B, cons, **k)[0] if f["code"] == "VIA_PLACE_MISSING"]       # noqa: E731
    assert not code(RD.load(G.board(tmp_path, body, name="free.kicad_pcb")), collide=True)
    path = G.board(tmp_path, body + under("Q1", 15, 15), name="b.kicad_pcb")
    B = RD.load(path)
    got = code(B, collide=True)
    assert [(f["level"], f["value"]) for f in got] == [("WARN", len(shut(path)))] and "most at U1 " in got[0]["msg"] and "via-room" in got[0]["msg"]
    assert not code(B)                                           # the score of an optimiser does not pay for it
    B["segs"] = [{"net": "X1", "a": (1, 1), "b": (2, 1), "w": 0.2, "layer": "F.Cu"}]
    assert not code(B, collide=True)                             # with copper laid the pads alone no longer tell


def test_the_flow_makes_room_before_the_fanout_and_the_gap_table_counts_the_pins(tmp_path, monkeypatch):
    """The step existed and nobody ran it: the flow takes it between placement and fanout, and the placer's own table names the parts."""
    from types import SimpleNamespace
    from fluxplace import pipeline as PL, placegaps as PG
    cons = {"fab": {"min_via_dia_mm": 0.45}, "route": {"min_clearance_mm": 0.13}}
    path = G.board(tmp_path, grid_part("U1", 15, 15) + far_ends() + under("Q1", 15, 15), name="b.kicad_pcb")
    n = len(shut(path))
    res = PG.detect(PG.Ctx(board=path, cons=cons, spec={}), ["via-shut"])
    rows = [g for g in res["gaps"] if g["id"] == "via-shut:U1"]
    assert n and rows and PG.score_terms(res["gaps"])["via_shut"] == n and "via-shut" in PG.SCOPE["floorplan"]
    seen = []

    def fake(argv, log):
        seen.append(argv[1])
        return 0, "fanout: OK"
    monkeypatch.setattr(PL, "_run_cli", fake)
    monkeypatch.setattr(PL, "_residual_fail", lambda res, c, d: res)
    c = lambda **k: SimpleNamespace(dir=lambda n, name: str(tmp_path), cons=dict(cons, **k), spec={}, a=SimpleNamespace(track=None, clearance=None, router_name=None), cs=lambda: [], qs=lambda: [], cons_path=None)       # noqa: E731
    r = PL.st_fanout(c(), 1, path)
    assert seen[-1] != path and len(shut(seen[-1])) < n and "pins without a place for one" in r["line"]
    PL.st_fanout(c(via_room={"auto": False}), 1, path)
    assert seen[-1] == path
    monkeypatch.setattr(V, "run", lambda *a, **k: 1 / 0)
    r = PL.st_fanout(c(), 1, path)
    assert seen[-1] == path and "not made (ZeroDivisionError" in r["line"]          # a fault here never costs the placement
