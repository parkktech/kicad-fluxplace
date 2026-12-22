"""schsync.py: parts follow the schematic netlist; places are kept; sheet-local names keep the board's bare style."""
import pytest

pcbnew = pytest.importorskip("pcbnew")

from fluxplace import kicad_io as K, schsync as SS  # noqa: E402

_KEEP = []
MOD = ('(footprint "{n}" (version 20240108) (generator "test") (layer "F.Cu")\n'
       ' (pad "1" smd rect (at -1 0) (size 0.6 0.6) (layers "F.Cu" "F.Mask"))\n (pad "2" smd rect (at 1 0) (size 0.6 0.6) (layers "F.Cu" "F.Mask"))\n)\n')


def _comp(ref, fp, dnp=False):
    return (f'<comp ref="{ref}"><value>v{ref}</value><footprint>t:{fp}</footprint><property name="MPN" value="M{ref}"/>'
            + ('<property name="dnp"/>' if dnp else "") + f'<sheetpath names="/S/" tstamps="/00000000-0000-0000-0000-0000000000aa/"/>'
            f'<tstamps>00000000-0000-0000-0000-0000000000{ord(ref[-1]):02x}</tstamps></comp>')


def _project(tmp_path):
    lib = tmp_path / "t.pretty"
    lib.mkdir()
    for n in ("OLD", "NEW"):
        (lib / f"{n}.kicad_mod").write_text(MOD.format(n=n))
    (tmp_path / "fp-lib-table").write_text('(fp_lib_table\n (lib (name "t")(type "KiCad")(uri "${KIPRJMOD}/t.pretty")(options "")(descr ""))\n)\n')
    xml = tmp_path / "n.xml"
    xml.write_text("<export><components>" + _comp("R1", "OLD") + _comp("R2", "NEW", True) + _comp("R3", "OLD") + "</components><nets>"
                   '<net code="1" name="/S/SIG"><node ref="R1" pin="1"/><node ref="R3" pin="1"/></net>'
                   '<net code="2" name="GND"><node ref="R1" pin="2"/><node ref="R2" pin="2"/></net></nets></export>')
    b = pcbnew.BOARD()
    _KEEP.append(b)
    for ref, y in (("R1", 10), ("R2", 20), ("R9", 30), ("MH1", 40)):
        f = pcbnew.FootprintLoad(str(lib), "OLD")
        f.SetFPID(pcbnew.LIB_ID("t", "OLD")); f.SetReference(ref); b.Add(f)
        f.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(5), pcbnew.FromMM(y)))
    net = pcbnew.NETINFO_ITEM(b, "SIG")
    b.Add(net)
    return b, str(xml), str(tmp_path)


def test_parts_follow_the_netlist_and_keep_their_place(tmp_path):
    b, xml, prj = _project(tmp_path)
    b.FindFootprintByReference("R2").Flip(pcbnew.VECTOR2I(pcbnew.FromMM(5), pcbnew.FromMM(20)), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    rep = SS.update_parts(b, xml, prj)
    _KEEP.append(rep)
    assert (rep["added"], rep["removed"], rep["replaced"]) == (["R3"], ["R9"], ["R2"])
    by = {f.GetReference(): f for f in b.GetFootprints()}
    assert set(by) == {"R1", "R2", "R3", "MH1"}                        # hardware the schematic does not know stays
    assert by["R2"].IsFlipped() and pcbnew.ToMM(by["R2"].GetPosition().y) == 20.0
    assert str(by["R2"].GetFPID().GetLibItemName()) == "NEW" and by["R2"].IsDNP() and not by["R1"].IsDNP()
    assert by["R1"].GetValue() == "vR1" and by["R1"].GetField("MPN").GetText() == "MR1"
    assert by["R1"].GetPath().AsString().endswith("31")
    K.sync_pad_nets(b, xml)
    assert {p.GetNetname() for p in by["R3"].Pads()} == {"SIG", ""}    # the board's bare name, not /S/SIG


def test_missing_footprint_changes_nothing(tmp_path):
    b, xml, prj = _project(tmp_path)
    (tmp_path / "t.pretty" / "NEW.kicad_mod").unlink()
    with pytest.raises(KeyError, match="R2: footprint t:NEW not found"):
        SS.update_parts(b, xml, prj)
    assert {f.GetReference() for f in b.GetFootprints()} == {"R1", "R2", "R9", "MH1"}


def test_full_names_are_kept_when_the_board_uses_them_or_short_ones_clash():
    class Nets:
        def __init__(self, names): self.n = names
        def GetNetsByName(self): return {k: None for k in self.n}
    assert SS.bare_names(Nets(["/A/X"]), ["/A/X", "GND"])["/A/X"] == "/A/X"
    assert SS.bare_names(Nets(["X"]), ["/A/X", "/B/X"])["/A/X"] == "/A/X"
    assert SS.bare_names(Nets(["X"]), ["/A/X", "GND"])["/A/X"] == "X"
