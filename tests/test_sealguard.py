"""Seal guard (ledger 2026-11-28, W16 HUB_RBIAS / HPL_PRI_N): a new via may not close the way out of a neighbour pin's stub."""
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import critroute as CR, gaps as GP, handroute as HR, routediag as RD, sealguard as SG  # noqa: E402


def _ob(kind, net, layers, bb, id_, g=("poly", ())):
    return types.SimpleNamespace(kind=kind, net=net, layers=frozenset(layers), bb=bb, id=id_, g=g)


class _M:
    def __init__(self, obs, isl):
        self.obs, self._i = obs, isl

    def islands(self, net, fills=True):
        isl = self._i.get(net, [])
        return isl, {o.id: i for i, it in enumerate(isl) for o in it["items"]}


def test_pockets_are_surface_islands_of_open_nets_next_to_a_foreign_via():
    pad = lambda net, x, y, i, lay=("F.Cu",): _ob("pad", net, lay, (x - 0.1, y - 0.4, x + 0.1, y + 0.4), i)
    a, far = pad("A", 10, 10, "a"), pad("A", 30, 30, "a2")
    stub = _ob("track", "A", ("F.Cu",), (9.9, 8.9, 10.1, 10.1), "t", g=("seg", (10.0, 10.0), (10.0, 9.0), 0.1))
    b, bvia = pad("B", 10.5, 10, "b"), _ob("via", "B", ("F.Cu", "B.Cu"), (0, 0, 0, 0), "bv")
    c = pad("C", 11, 10, "c")                               # one island: connected, nothing to seal
    tht = pad("D", 9.5, 10, "d", ("F.Cu", "B.Cu"))
    own, ownfar = pad("V", 10, 8.6, "v"), pad("V", 40, 40, "v2")   # the via's own net is never its neighbour
    e = pad("E", 20, 20, "e")                               # open, far from the via
    M = _M([a, far, stub, b, bvia, c, tht, own, ownfar, e], {
        "A": [{"items": [a, stub], "zones": []}, {"items": [far], "zones": []}],
        "B": [{"items": [b, bvia], "zones": []}, {"items": [], "zones": []}],
        "C": [{"items": [c], "zones": []}],
        "D": [{"items": [tht], "zones": []}, {"items": [], "zones": []}],
        "V": [{"items": [own], "zones": []}, {"items": [ownfar], "zones": []}],
        "E": [{"items": [e], "zones": []}, {"items": [], "zones": []}]})
    assert SG.pockets(M, [("V", 10.0, 8.6)], 1.0) == [("A", (10.0, 9.0), "F.Cu")]   # the stub's far end; B left the layer, C is connected
    assert SG.pockets(M, [("V", 10.0, 7.7)], 1.0) == []                 # 1.2 mm from the stub end, further from the pad
    assert SG.pockets(M, [], 1.0) == [] and SG.pockets(M, [("A", 10.0, 8.6)], 1.0) == [("V", (10.0, 8.6), "F.Cu")]   # never its own net


def _world(tmp_path, monkeypatch, sealed, legal=lambda v, nx, ny: True, was=True):
    """prev: no via; cand: via V one pitch above pocket A.  `sealed(vx, vy)`: the pocket has no way out with the via there."""
    prev, cand = str(tmp_path / "p.kicad_pcb"), str(tmp_path / "c.kicad_pcb")
    open(prev, "w").write("prev")
    open(cand, "w").write("10.0 8.6")
    pos = lambda b: tuple(float(t) for t in open(b).read().split())
    segs = [{"net": "V", "a": (10.0, 8.6), "b": (10.0, 6.0), "layer": "B.Cu"}]

    def load(b):
        if open(b).read() == "prev":
            return {"vias": [], "segs": []}
        x, y = pos(b)
        return {"vias": [{"net": "V", "x": x, "y": y, "d": 0.46, "drill": 0.2}], "segs": segs}   # segs: layer key present
    monkeypatch.setattr(RD, "load", load)
    monkeypatch.setattr(HR, "_model", lambda b, cons=None, **kw: b)
    monkeypatch.setattr(GP, "signal_layers", lambda b, bb=None: ["F.Cu", "B.Cu"])
    monkeypatch.setattr(SG, "pockets", lambda M, marks, r: [("A", (10.0, 9.0), "F.Cu"), ("Q", (10.6, 9.0), "F.Cu")])
    monkeypatch.setattr(GP, "_via_probe", lambda M, v, nx, ny: legal(v, nx, ny))

    def escapes(M, net, pt, layer, lays, extra=0.0, moved=()):
        if open(M).read() == "prev":
            return was
        assert extra == SG.SEAL_GUARD_ROOM > GP.UNSEAL_KRT_ROOM       # prevention asks for more room than the repair accepts
        x, y = (moved[0][1], moved[0][2]) if moved else pos(M)
        return not sealed(x, y) if net == "A" else x < 10.25          # Q: a via pushed right would seal it instead
    monkeypatch.setattr(GP, "_escapes", escapes)
    moves = []

    def move(board, out, x, y, nx, ny):
        moves.append(((x, y), (nx, ny)))
        open(out, "w").write(f"{nx} {ny}")
    monkeypatch.setattr(GP, "_move_via", move)
    return prev, cand, moves


def test_guard_shifts_the_new_via_that_seals_a_neighbour_stub(tmp_path, monkeypatch):
    prev, cand, moves = _world(tmp_path, monkeypatch, sealed=lambda x, y: y > 8.35)
    r = SG.guard(prev, cand)
    assert r["new_vias"] == 1 and r["checked"] == 2 and [x["net"] for x in r["sealed"]] == ["A"]
    assert moves == [((10.0, 8.6), (10.0, 8.3))] and r["left"] == []          # the slide along its own track, first try
    assert r["moved"] == [{"net": "V", "from": [10.0, 8.6], "to": [10.0, 8.3], "for": "A"}]
    assert open(cand).read() == "10.0 8.3" and not os.path.exists(cand + ".sealguard.kicad_pcb")
    assert "1 neighbour stub(s) sealed by new copper, 1 via(s) shifted" in SG.line(r)


def test_guard_never_seals_another_pocket_and_reports_what_no_move_opens(tmp_path, monkeypatch):
    # only a move to the right opens A, and that seals Q: no move is taken
    prev, cand, moves = _world(tmp_path, monkeypatch, sealed=lambda x, y: x < 10.25)
    r = SG.guard(prev, cand)
    assert moves == [] and [x["net"] for x in r["left"]] == ["A"] and open(cand).read() == "10.0 8.6"
    assert "1 left sealed: A (10,9)" in SG.line(r)
    # an illegal place (probe) is never taken; fix=False only judges
    prev, cand, moves = _world(tmp_path, monkeypatch, sealed=lambda x, y: y > 8.35, legal=lambda v, nx, ny: False)
    assert SG.guard(prev, cand)["left"] and moves == []
    prev, cand, moves = _world(tmp_path, monkeypatch, sealed=lambda x, y: y > 8.35)
    assert SG.guard(prev, cand, fix=False)["left"] and moves == []


def test_guard_leaves_a_pocket_that_was_sealed_before_and_a_board_without_new_vias(tmp_path, monkeypatch):
    prev, cand, moves = _world(tmp_path, monkeypatch, sealed=lambda x, y: True, was=False)
    r = SG.guard(prev, cand)
    assert r["sealed"] == [] and r["left"] == [] and moves == [] and SG.line(r) == ""
    assert SG.guard(cand, cand) == {"new_vias": 0, "checked": 0, "sealed": [], "moved": [], "left": []}


def test_critroute_refuses_a_lay_whose_via_seals_a_neighbour_and_takes_the_next_path(tmp_path, monkeypatch):
    b = str(tmp_path / "b.kicad_pcb")
    open(b, "w").write("base")
    rec = {"net": "N", "a": {"x": 1.0, "y": 1.0}, "b": {"x": 5.0, "y": 5.0}}
    state = {"open": True}
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: board)
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec] if state["open"] else []})
    monkeypatch.setattr(HR, "_tmp_beside", lambda board, tag: str(tmp_path / f"{tag}-{len(os.listdir(tmp_path))}.kicad_pcb"))
    paths = ["F.Cu: 1,1 3,3; via 3,3; B.Cu: 3,3 5,5", "F.Cu: 1,1 2,4; via 2,4; B.Cu: 2,4 5,5"]
    monkeypatch.setattr(CR, "search", lambda *a, **k: iter({"found": True, "path": p, "length_mm": 6.0} for p in paths))
    monkeypatch.setattr(HR, "lay", lambda board, net, path, out=None, **kw: open(out, "w").write(path) and {"accepted": True})
    seen = []

    def guard(prev, cand, cons_path=None, fix=True, M_prev=None, **kw):
        seen.append((open(cand).read(), M_prev))
        return {"left": [{"net": "HUB_RBIAS", "at": [3.0, 2.6], "layer": "F.Cu"}] if "via 3,3" in open(cand).read() else []}
    monkeypatch.setattr(SG, "guard", guard)

    def measure(board):
        state["open"] = False
        return {"opens": 0, "shorts": 0}
    monkeypatch.setattr(GP, "measure", measure)
    T = {"cur": b, "base": {"opens": 1, "shorts": 0}, "tried": set(), "kept": [], "lines": [], "n_try": 0, "open_now": set()}
    CR._route(T, ["N"], b, {"nets": {}}, [{"net": "N", "class": "crystal"}], None, ["F.Cu", "B.Cu"], [], {}, None)
    assert [s[0] for s in seen] == paths and seen[0][1] == b              # judged against the model before the lay
    assert open(T["cur"]).read() == paths[1] and len(T["kept"]) == 1
    assert T["lines"][0].startswith("N conn 0: kept")


def test_fanout_stage_records_the_guard_and_never_fails_on_its_error(monkeypatch):
    from fluxplace import pipeline as PL
    monkeypatch.setattr(SG, "guard", lambda prev, out, cp: {"sealed": [{"net": "A", "at": [1, 2], "layer": "F.Cu"}], "moved": [{}], "left": []})
    res = {"line": "fanout: ok"}
    PL._seal_guard(res, "p", "o", None)
    assert res["line"] == "fanout: ok; seal guard: 1 neighbour stub(s) sealed by new copper, 1 via(s) shifted" and res["seal_guard"]["moved"]
    monkeypatch.setattr(SG, "guard", lambda prev, out, cp: 1 / 0)
    res = {"line": "fanout: ok"}
    PL._seal_guard(res, "p", "o", None)
    assert "seal guard error: ZeroDivisionError" in res["line"]
