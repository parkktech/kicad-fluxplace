"""The maker cannot build it, or it will not work: said apart, and vias in solder pads only with the filling ordered."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import dealbreaker as DB, fabcaps as FC, review as R

FAB = {"fab": {"profile": ["pcbway-standard", "jlcpcb-standard"], "filled_vias": True}}


def test_the_two_deal_breakers_are_told_apart():
    fs = [R._f("FAIL", "FAB_MIN_TRACK", "0.08 mm"), R._f("FAIL", "UNROUTED", "GND"), R._f("FAIL", "MODEL_MISSING", "U1"), R._f("WARN", "PAIR_SKEW", "x")]
    v = DB.verdict(fs)
    assert [[f["code"] for f in v[k]] for k in ("build", "work", "settle")] == [["FAB_MIN_TRACK"], ["UNROUTED"], ["MODEL_MISSING"]]
    text = "\n".join(DB.lines(fs, FAB))
    assert "CANNOT BUILD IT: 1" in text and "WILL NOT WORK AS DRAWN: 1" in text and "FAB_MIN_TRACK: 0.08 mm" in text


def test_without_a_maker_it_says_that_nothing_was_measured():
    assert "no maker is named" in "\n".join(DB.lines([], {}))
    clean = "\n".join(DB.lines([], FAB))
    assert "pcbway-standard and jlcpcb-standard" in clean and "filled with resin" in clean


def test_a_hole_in_a_solder_pad_is_found_marked_and_ordered(tmp_path):
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    b = pcbnew.NewBoard(str(tmp_path / "b.kicad_pcb"))
    f = pcbnew.FOOTPRINT(b)
    f.SetReference("U1")
    for i in range(6):                                                 # five small pads and a heat pad
        p, s = pcbnew.PAD(f), 3 if i == 5 else 0.25
        p.SetAttribute(pcbnew.PAD_ATTRIB_SMD); p.SetShape(pcbnew.PAD_SHAPE_RECT); p.SetNumber(str(i + 1))      # noqa: E702
        p.SetSize(pcbnew.VECTOR2I(mm(s), mm(s))); p.SetLayerSet(p.SMDMask())                                 # noqa: E702
        p.SetPosition(pcbnew.VECTOR2I(mm(i), mm(5 if i == 5 else 0)))
        f.Add(p)
    b.Add(f)
    for x, y in ((0, 0), (1.5, 0), (5, 5)):                            # in a pad, between two, in the heat pad
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y))); v.SetWidth(mm(0.46)); v.SetDrill(mm(0.2))              # noqa: E702
        b.Add(v)
    facts = {"via_in_pad": DB.vias_in_pads(b)}
    assert [v["pad"] for v in facts["via_in_pad"]] == ["U1.1"]
    assert [f["code"] for f in DB.check_via_in_pad(facts, {})] == ["VIA_IN_PAD"]
    assert [f["code"] for f in DB.check_via_in_pad(facts, FAB)] == ["VIA_IN_PAD_ORDER", "VIA_IN_PAD_UNMARKED"]
    assert DB.mark_filled(b) == 1
    assert [f["code"] for f in DB.check_via_in_pad({"via_in_pad": DB.vias_in_pads(b)}, FAB)] == ["VIA_IN_PAD_ORDER"]


def test_every_maker_rule_has_a_source_and_the_table_names_the_stricter():
    for v in FC.data()["vendors"].values():
        assert v["rules"] and all(r["source"].startswith("https://") and r["retrieved"] for r in v["rules"])
    text = DB.maker_rules(["pcbway-standard", "jlcpcb-standard"], 6)
    row = next(ln for ln in text.splitlines() if ln.strip().startswith("track "))
    assert row.split()[1:] == ["0.1", "0.09", "0.1"] and "not published" in text


def test_a_track_end_on_a_ring_or_beside_a_via_is_led_on_and_a_scrap_of_area_goes():
    pcbnew = pytest.importorskip("pcbnew")
    from fluxplace import autoroute as AR
    mm, V = pcbnew.FromMM, lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    b = pcbnew.CreateEmptyBoard()
    net = pcbnew.NETINFO_ITEM(b, "GND")
    b.Add(net)
    f = pcbnew.FOOTPRINT(b)
    f.SetReference("C1")
    p = pcbnew.PAD(f)
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD); p.SetShape(pcbnew.PAD_SHAPE_RECT); p.SetNumber("1")               # noqa: E702
    p.SetSize(V(1, 1)); p.SetLayerSet(p.SMDMask()); p.SetPosition(V(10, 10)); p.SetNet(net)                 # noqa: E702
    f.Add(p)
    b.Add(f)
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(V(5, 10)); v.SetWidth(mm(0.46)); v.SetDrill(mm(0.2)); v.SetNet(net)                        # noqa: E702
    b.Add(v)

    def track(a, c):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(a); t.SetEnd(c); t.SetWidth(mm(0.2)); t.SetLayer(pcbnew.F_Cu); t.SetNet(net)              # noqa: E702
        b.Add(t)
        return t
    t = track(V(5.1, 10), V(9.45, 10))                                 # beside the centre of the via, and 0.05 mm short of the pad
    assert AR._seat(b, [t]) == 2
    ends = {(round(pcbnew.ToMM(q.x), 2), round(pcbnew.ToMM(q.y), 2)) for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" for q in (t.GetStart(), t.GetEnd())}
    assert (5.0, 10.0) in ends and any(9.5 <= x <= 9.8 for x, _y in ends)
    assert AR._seat(b, [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK"]) == 0                                       # what is joined stays as it is


def test_a_way_out_of_a_pin_is_no_longer_asked_for_once_everything_is_connected():
    from fluxplace import review as RV
    f = {"level": "FAIL", "code": "PIN_ESCAPE_BLOCKED", "msg": "U1", "refs": ["U1"]}
    assert RV._escaped([f], {"net_tracks": {"A": 1}})[0]["level"] == "INFO"
    assert RV._escaped([f], {"net_tracks": {}}) == [f]
    both = [f, dict(f, code="UNROUTED")]
    assert RV._escaped(both, {"net_tracks": {"A": 1}}) == both
    # nothing counted the open connections: no word on whether the pin got its way
    blind = [f, dict(f, code="UNROUTED_UNAVAILABLE", level="WARN")]
    assert RV._escaped(blind, {"net_tracks": {"A": 1}}) == blind
