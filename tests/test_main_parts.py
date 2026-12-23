"""Main parts first: a floorplan with nothing to build around asks; a partial board declares itself and reserves room."""
import argparse, json, os, sys
import pytest
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as G
from fluxplace import anchors as AN, constraints as C, floorplan as FP, legalise as LG, placementcheck as PCH, questions as QS, routediag as RD

BASE = {"placement": {"sides": "front", "fixed": ["R0"]}, "fab": {"min_track_mm": 0.127, "min_clearance_mm": 0.127}}


def cons(**pl):
    c = json.loads(json.dumps(BASE))
    c["placement"].update(pl)
    return c


def chips(n=24):
    return "".join(G.two(f"R{i}", 10 + 6 * (i % 12), 40 + 6 * (i // 12), f"A{i}", f"B{i}", court=(-1, -0.5, 1, 0.5)) for i in range(n))


def conn(ref="J1", x=10, y=5, n=8, **kw):
    return G.fp(ref, x, y, [G.pad(str(i + 1), i * 1.0, 0, f"A{i}") for i in range(n)], court=(-1, -1, n, 1), **kw)


def ids(tmp_path, body, c, name="b.kicad_pcb", cmd="floorplan"):
    b = G.board(tmp_path, body, name=name)
    a = argparse.Namespace(answer=[], assume_defaults=False, qjson=False)
    try:
        QS.guard(a, cmd, b, c, None)
    except SystemExit as e:
        assert e.code == QS.EXIT
        return {q["id"]: q for q in json.load(open(QS.questions_path(b)))["questions"]}
    return {}


@pytest.mark.parametrize("cmd", ["floorplan", "modules"])
def test_no_connector_on_the_board_is_asked(tmp_path, cmd):
    q = ids(tmp_path, chips(), cons(), cmd=cmd)
    assert "no connector is on this board" in q["main-parts"]["found"]
    big = G.ic("U1", 50, 20, [f"N{i}" for i in range(48)])                 # a held main chip does not make up for the missing connectors
    assert "main-parts" in ids(tmp_path, chips() + big, cons(fixed=["U1"]), "c.kicad_pcb", cmd)


def test_loose_connector_behind_a_fixed_list_is_asked_and_a_held_one_is_not(tmp_path):
    q = ids(tmp_path, chips() + conn(), cons())                            # `fixed` names a resistor: fixed-parts stays silent
    assert "J1" in q["main-parts"]["found"] and "fixed-parts" not in q
    assert "main-parts" not in ids(tmp_path, chips() + conn(), cons(fixed=["J1"]), "c.kicad_pcb")
    assert "main-parts" not in ids(tmp_path, chips() + conn(locked=True), cons(fixed=[]), "d.kicad_pcb")
    assert "main-parts" in ids(tmp_path, chips() + conn(), dict(cons(fixed=["J1"]), floorplan={"movable": ["J1"]}), "e.kicad_pcb")


def test_asked_once_when_fixed_parts_already_asks(tmp_path):
    q = ids(tmp_path, chips() + conn(), cons(fixed=[]))
    assert "fixed-parts" in q and "main-parts" not in q


def test_small_partial_and_answered_boards_are_not_asked(tmp_path):
    assert "main-parts" not in ids(tmp_path, chips(12), cons(), "a.kicad_pcb")
    assert "main-parts" not in ids(tmp_path, chips(), cons(partial="radio"), "b.kicad_pcb")
    for ch in ("free", "partial"):
        assert "main-parts" not in ids(tmp_path, chips(), dict(cons(), answers={"main-parts": ch}), f"{ch}.kicad_pcb")
    assert AN.partial({"answers": {"main-parts": "partial"}}) and not AN.partial({"answers": {"main-parts": "free"}})


def test_reserved_region_is_a_keepout_and_leaves_the_area_budget(tmp_path):
    B = RD.load(G.board(tmp_path, chips() + conn()))
    side = lambda c: next(r for r in FP.check(B, c)[1] if r["name"] == "(side F)")["free"]
    c = cons(partial="radio", region={"radio": {"rect": [50, 0, 100, 30], "side": "F", "reserved": "radio", "allow": ["J1"]}})
    assert side(cons()) - side(c) == pytest.approx(1500, abs=30)
    ko = [k for k in LG.keepout_rects(B, c) if k[4] == "reserved.radio"]
    assert len(ko) == 1 and ko[0][1] == {"F"} and ko[0][2] == ["J1"]
    c["placement"]["region"]["radio"]["rect"] = [0, 35, 100, 50]          # parts stand in it
    c["placement"].pop("keepout")
    assert "reserved for radio" in json.dumps(PCH.compute(B, c), default=str)


def test_reserved_without_a_rect_fails(tmp_path):
    B = RD.load(G.board(tmp_path, chips()))
    f, _ = FP.check(B, cons(region={"radio": {"reserved": "radio"}}))
    assert [x["code"] for x in f] == ["RESERVED_NO_RECT"]


def test_report_names_what_was_placed_first_and_why(tmp_path):
    import cli
    b = G.board(tmp_path, chips() + conn() + conn("J2", 60, 5))
    t = tmp_path / "c.toml"
    t.write_text('[placement]\nfixed = ["J1"]\npartial = "radio circuit"\n[placement.fixed_reason."J1"]\nreason = "enclosure"\nnote = "mating face"\n'
                 '[placement.region.radio]\nrect = [50, 10, 100, 30]\nreserved = "radio"\n')
    a = argparse.Namespace(board=b, constraints=str(t), spec=None, json=str(tmp_path / "o.json"))
    import contextlib, io
    s = io.StringIO()
    with contextlib.redirect_stdout(s):
        cli.cmd_floorplan_check(a)
    out = s.getvalue()
    assert "placed first: 1 of 2 main part(s) held" in out and "[placement] fixed, enclosure, mating face" in out and "not held: J2" in out
    assert "still missing: radio circuit" in out and "1000 mm2" in out and "RESULT: fits (the parts on the board; more is missing)" in out
    d = json.load(open(a.json))
    assert [r["ref"] for r in d["placed_first"] if r["held"]] == ["J1"] and d["reserved"][0]["for"] == "radio"
    assert C.load(str(t))["placement"]["keepout"]["reserved.radio"]["reason"] == "reserved for radio"
