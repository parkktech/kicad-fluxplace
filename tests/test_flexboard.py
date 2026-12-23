"""flex-board: checks without KiCad, and one small board drawn for real."""
import os
import shutil

import pytest

from fluxplace import constraints as C, flexboard as FX, sheet as SH

NET = '''(export (version "E") (components
 (comp (ref "R1") (value "1k") (footprint "Resistor_SMD:R_0402_1005Metric") (fields (field (name "MPN") "ABC 1") (field (name "Note")))
  (property (name "Sheetname") (value "main")) (property (name "dnp")) (sheetpath (names "/") (tstamps "/")) (tstamps "11111111-1111-1111-1111-111111111111"))
 (comp (ref "R2") (value "2k") (footprint "Resistor_SMD:R_0402_1005Metric") (sheetpath (names "/") (tstamps "/")) (tstamps "22222222-2222-2222-2222-222222222222")))
 (nets (net (code "1") (name "GND") (node (ref "R1") (pin "1")) (node (ref "R2") (pin "1"))) (net (code "2") (name "A \\"x\\"") (node (ref "R1") (pin "2")) (node (ref "R2") (pin "2")))))'''


def cons():
    return {"flexboard": {"origin": [100, 80], "outline": [[100, 80], [130, 80], [130, 86], [100, 86]], "at": {"R1": [104, 83, 0, "lock"], "R2": [124, 83, 90]},
                          "stiffener": [{"rect": [100, 80, 110, 86]}, {"rect": [118, 80, 130, 86]}], "bend": [{"name": "bend_1", "rect": [111, 80, 117, 86]}],
                          "cut": [{"line": [128, 80.5, 128, 85.5], "text": "CUT", "text_at": [127, 83]}], "pour": [{"net": "GND", "hatch": [0.2, 0.4]}]}}


def test_netlist_is_read():
    parts, nets = FX.parse_netlist(NET)
    assert parts["R1"]["fields"]["MPN"] == "ABC 1" and parts["R1"]["dnp"] and not parts["R2"]["dnp"]
    assert parts["R1"]["path"].endswith("11111111-1111-1111-1111-111111111111") and nets['A "x"'] == [("R1", "2"), ("R2", "2")]


def test_every_problem_is_named_at_once():
    c, (parts, _) = cons()["flexboard"], FX.parse_netlist(NET)
    assert FX.check(c, parts) == []
    del c["at"]["R2"]
    c["at"]["R9"], c["typo"] = [0, 0, 0], 1
    c["bend"][0]["rect"] = [109, 80, 117, 86]
    msg = " | ".join(FX.check(c, parts))
    for want in ("typo", "no position for R2", "R9, which the schematic does not have", "bend_1 lies under a stiffener"):
        assert want in msg


def test_a_stiffener_of_any_shape_and_a_part_on_the_back():
    c, (parts, _) = cons()["flexboard"], FX.parse_netlist(NET)
    c["stiffener"][0] = {"outline": [[100, 80], [110, 80], [110, 82], [114, 82], [114, 86], [100, 86]]}          # an L that reaches under bend_1
    assert any("bend_1 lies under a stiffener" in x for x in FX.check(c, parts))
    c["bend"][0]["rect"] = [111, 80, 117, 82]                                                                    # in the notch of the L: free
    c["at"]["R1"] = [104, 83, 0, "lock", "back"]
    assert FX.check(c, parts) == []
    c["at"]["R1"], c["stiffener"][1] = [104, 83, 0, "botom"], {"outline": [[0, 0], [1, 1]]}
    msg = " | ".join(FX.check(c, parts))
    assert "botom" in msg and "3 points" in msg


def test_fit_sheet_shifts_every_flexboard_coordinate():
    text = ('[flexboard]\norigin = [0, 0]\noutline = [[0, 0], [9, 0], [9, 5]]\n[flexboard.at]\nR1 = [1, 2, 90, "lock"]\n[[flexboard.bend]]\nname = "b"\nrect = [1, 0, 2, 5]\n'
            '[[flexboard.stiffener]]\noutline = [[0, 0], [1, 0], [1, 2]]\n[[flexboard.pour]]\nnet = "GND"\noutline = [[0, 0], [1, 0], [1, 2]]\n[[flexboard.cut]]\nline = [1, 1, 2, 1]\ntext_at = [1, 1]\n[[flow.negotiate.area]]\nrect = [0, 0, 1, 1]\n')
    new, _ = SH.rewrite_constraints(text, 100, 50)
    import tomllib
    t = tomllib.loads(new)
    assert t["flexboard"]["outline"][2] == [109, 55] and t["flexboard"]["at"]["R1"] == [101, 52, 90, "lock"] and t["flexboard"]["origin"] == [100, 50]
    assert t["flexboard"]["bend"][0]["rect"] == [101, 50, 102, 55] and t["flow"]["negotiate"]["area"][0]["rect"] == [100, 50, 101, 51]
    assert t["flexboard"]["stiffener"][0]["outline"] == t["flexboard"]["pour"][0]["outline"] == [[100, 50], [101, 50], [101, 52]]
    assert t["flexboard"]["cut"][0] == {"line": [101, 51, 102, 51], "text_at": [101, 51]}


def test_a_board_is_drawn(tmp_path, monkeypatch):
    pcbnew = pytest.importorskip("pcbnew")
    if not os.path.isdir("/usr/share/kicad/footprints") or not shutil.which("kicad-cli"):
        pytest.skip("needs KiCad")
    monkeypatch.setattr(FX, "netlist", lambda sch: FX.parse_netlist(NET))
    out = str(tmp_path / "b.kicad_pcb")
    assert FX.draw(str(tmp_path / "x.kicad_sch"), cons(), out) == {"parts": 2, "nets": 2}
    b = pcbnew.LoadBoard(out)
    r1 = b.FindFootprintByReference("R1")
    assert pcbnew.ToMM(r1.GetPosition().x) == 104 and r1.IsLocked() and r1.IsDNP() and r1.FindPadByNumber("1").GetNetname() == "GND"
    assert r1.GetLayer() == pcbnew.F_Cu
    c = cons()
    c["flexboard"]["at"]["R1"], c["flexboard"]["stiffener"][0] = [104, 83, 90, "back"], {"outline": [[100, 80], [110, 80], [110, 84], [105, 86], [100, 86]], "layer": "User.1"}
    back = str(tmp_path / "back.kicad_pcb")
    FX.draw(str(tmp_path / "x.kicad_sch"), c, back)
    b2 = pcbnew.LoadBoard(back)
    f = b2.FindFootprintByReference("R1")
    assert f.IsFlipped() and f.GetOrientationDegrees() == 90 and pcbnew.ToMM(f.GetPosition().x) == 104 and f.FindPadByNumber("1").IsOnLayer(pcbnew.B_Cu)
    assert sum(1 for d in b2.GetDrawings() if d.GetLayer() == pcbnew.User_1) == 5 + 4
    c["flexboard"]["stiffener"][1].update(fill=True, layer="User.5", openings_of=["R1"])
    FX.draw(str(tmp_path / "x.kicad_sch"), c, back)
    b3 = pcbnew.LoadBoard(back)
    full = [d for d in b3.GetDrawings() if d.GetLayer() == pcbnew.User_5]
    assert len(full) == 1 and full[0].IsAnyFill() and round(full[0].GetPolyShape().Area() / 1e12) == 12 * 6
    c["flexboard"]["stiffener"][1]["openings_of"] = ["R9"]
    assert any("openings_of names R9" in x for x in FX.check(c["flexboard"], FX.parse_netlist(NET)[0]))
    z = [z for z in b.Zones() if z.GetIsRuleArea()]
    assert [x.GetZoneName() for x in z] == ["bend_1"] and z[0].GetDoNotAllowVias() and not z[0].GetDoNotAllowTracks()
    assert sum(1 for x in b.Zones() if not x.GetIsRuleArea()) == 2
    silk = [d for d in b.GetDrawings() if d.GetLayer() == pcbnew.F_SilkS]
    assert len(silk) >= 4 and any(getattr(d, "GetText", str)() == "CUT" for d in silk)
    assert pcbnew.ToMM(b.GetDesignSettings().GetAuxOrigin().x) == 100
    assert C.COORD_KEYS


def test_the_shared_copper_of_a_family_is_taken_over_locked(tmp_path, monkeypatch):
    pcbnew = pytest.importorskip("pcbnew")
    if not os.path.isdir("/usr/share/kicad/footprints") or not shutil.which("kicad-cli"):
        pytest.skip("needs KiCad")
    monkeypatch.setattr(FX, "netlist", lambda sch: FX.parse_netlist(NET))
    sch, one, two = str(tmp_path / "x.kicad_sch"), str(tmp_path / "one.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    FX.draw(sch, cons(), one)
    b, P = pcbnew.LoadBoard(one), lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    for net, y in (("GND", 83), ('A "x"', 85)):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(P(104, y)), t.SetEnd(P(110, y)), t.SetWidth(pcbnew.FromMM(0.15)), t.SetLayer(pcbnew.B_Cu), t.SetNet(b.FindNet(net))
        b.Add(t)
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(P(110, 83)), v.SetWidth(pcbnew.FromMM(0.55)), v.SetDrill(pcbnew.FromMM(0.3)), v.SetNet(b.FindNet("GND"))
    b.Add(v)
    assert len(b.GetTracks()) == 3 and b.Save(str(tmp_path / "done.kicad_pcb"))
    c = cons()                                                          # the same board, 20 mm further right and 5 mm down
    fb = c["flexboard"]
    fb["origin"], fb["outline"] = [120, 85], [[x + 20, y + 5] for x, y in fb["outline"]]
    fb["at"], fb["stiffener"], fb["bend"], fb["cut"] = {"R1": [124, 88, 0, "lock"], "R2": [144, 88, 90]}, [], [], []
    fb["copper"] = {"from": "done.kicad_pcb", "skip": ["A*"]}
    assert FX.draw(sch, c, two, str(tmp_path))["copper"] == 2
    got = {t.Type(): t for t in pcbnew.LoadBoard(two).GetTracks()}
    tr, via = got[pcbnew.PCB_TRACE_T], got[pcbnew.PCB_VIA_T]
    assert len(got) == 2 and all(t.GetNetname() == "GND" and t.IsLocked() for t in got.values())
    assert [pcbnew.ToMM(x) for x in (tr.GetStart().x, tr.GetStart().y, tr.GetEnd().x, tr.GetWidth())] == [124, 88, 130, 0.15] and tr.GetLayer() == pcbnew.B_Cu
    assert pcbnew.ToMM(via.GetPosition().x) == 130 and pcbnew.ToMM(via.GetDrillValue()) == 0.3
    more = NET.replace("(nets ", ' (comp (ref "R3") (value "1") (footprint "Resistor_SMD:R_0402_1005Metric") (sheetpath (names "/") (tstamps "/")) (tstamps "33333333-3333-3333-3333-333333333333")))\n (nets ', 1)
    more = more.replace('222222222222")))\n', '222222222222"))\n', 1).replace('(node (ref "R2") (pin "1"))', '(node (ref "R2") (pin "1")) (node (ref "R3") (pin "1"))', 1)
    monkeypatch.setattr(FX, "netlist", lambda sch: FX.parse_netlist(more))
    fb["at"]["R3"] = [135, 88, 0]                                       # a part the finished board does not have joins the copied net: copper comes over, R3 is left to the router
    assert FX.draw(sch, c, two, str(tmp_path)) == {"parts": 3, "nets": 2, "copper": 2}
    monkeypatch.setattr(FX, "netlist", lambda sch: FX.parse_netlist(NET))
    del fb["at"]["R3"]
    fb["at"]["R2"] = [145, 88, 90]                                      # a part of a copied net stands elsewhere: refuse
    with pytest.raises(ValueError, match="GND: R2 not at the same place"):
        FX.draw(sch, c, two, str(tmp_path))
    fb["copper"] = {"from": "gone.kicad_pcb"}
    with pytest.raises(ValueError, match="no board"):
        FX.draw(sch, c, two, str(tmp_path))
    fb["copper"] = {"skip": ["A*"]}
    assert any("copper needs `from`" in x for x in FX.check(fb, FX.parse_netlist(NET)[0]))
