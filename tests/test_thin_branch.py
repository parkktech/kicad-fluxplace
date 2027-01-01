"""`lay` takes a thin branch of a supply when what hangs on it proves it: known loads, heat over the laid length; synthetic boards."""
import json
import shutil

import pytest

pcbnew = pytest.importorskip("pcbnew")
if not shutil.which("kicad-cli"):
    pytest.skip("kicad-cli missing", allow_module_level=True)

from fluxplace import handroute as H                       # noqa: E402
from test_handroute import Brd                             # noqa: E402
from test_handroute_exact import _area                     # noqa: E402

PATH = "F.Cu: 4,0 16,0"


def _cons(load=None, width_mm=None):
    row = '[[dcdrop]]\nnet = "VS"\nfrom = "U1"\nto = %s\ncurrent_a = %g\n'
    return ('[power.VS]\nsource = "U1"\nmax_current_ma = 1000\nmax_v = 5.0\npour = true\n' + (f"width_mm = {width_mm}\n" if width_mm else "") +
            row % ('["U2", "U3"]', 1.0) + (row % ('["U9"]', load) if load is not None else ""))


def _board(tmp_path, area=True, second=False):
    """U1 (source), U2 and U3 on the supply's area at the left, the small load U9 alone at the right."""
    B = Brd()
    B.edge(-3, -6, 22, 6)
    for ref, x, y in (("U1", 0, 0), ("U2", 0, 3), ("U3", 0, -3), ("U4", 4, 0), ("U9", 16, 0)):
        B.pad(ref, "VS", x, y)
    if second:
        B.pad("U8", "VS", 16, 3)
        B.track("VS", [(16, 0), (16, 3)], w=0.2)
    if area:
        _area(B, "VS", (-2, -5, 5, 5))
    else:
        for a, b in (((0, 0), (0, 3)), ((0, 0), (0, -3)), ((0, 0), (4, 0))):
            B.track("VS", [a, b], w=2.0)
    return B.save(tmp_path)


def _lay(tmp_path, p, cons, width=0.2, path=PATH):
    (tmp_path / "c.toml").write_text(cons)
    return H.lay(p, "VS", path, out=str(tmp_path / "o.kicad_pcb"), constraints=str(tmp_path / "c.toml"), width=width)


def test_a_small_known_load_gets_its_thin_branch(tmp_path):
    r = _lay(tmp_path, _board(tmp_path), _cons(0.001))
    assert r["accepted"], r["reason"]
    assert r["branch"]["pads"] == ["U9.1"] and r["branch"]["amps"] == pytest.approx(0.001) and r["branch"]["len_mm"] == pytest.approx(12)


def test_a_load_nobody_stated_keeps_the_width_of_the_rail(tmp_path):
    r = _lay(tmp_path, _board(tmp_path), _cons())
    assert not r["accepted"] and "load of U9 is not stated" in r["reason"] and not (tmp_path / "o.kicad_pcb").exists()


def test_a_branch_that_would_get_hot_is_refused(tmp_path):
    r = _lay(tmp_path, _board(tmp_path), _cons(1.0))
    assert not r["accepted"] and "heats it by" in r["reason"]


def test_every_load_behind_the_branch_counts(tmp_path):
    r = _lay(tmp_path, _board(tmp_path, second=True), _cons(0.001))
    assert not r["accepted"] and "load of U8 is not stated" in r["reason"]


def test_a_width_the_board_asks_for_by_name_stays(tmp_path):
    r = _lay(tmp_path, _board(tmp_path), _cons(0.001, width_mm=1.0))
    assert not r["accepted"] and "keeps 1 mm" in r["reason"]


def test_a_supply_without_areas_keeps_its_floor(tmp_path):
    r = _lay(tmp_path, _board(tmp_path, area=False), _cons(0.001))
    assert not r["accepted"] and "keeps 0.6 mm" in r["reason"]


def test_a_load_that_goes_on_outside_the_piece_is_not_known(tmp_path):
    p = _board(tmp_path)
    b = pcbnew.LoadBoard(p)
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(16), 0))
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(20), 0))
    t.SetWidth(pcbnew.FromMM(0.2))
    t.SetNet(b.FindNet("VS"))
    b.Add(t)
    b.Save(p)
    json.dump({"box": [-2.5, -5.5, 18, 5.5], "margin": 2.0, "copper": [], "parts": {}}, open(p + ".cutout.json", "w"))
    r = _lay(tmp_path, p, _cons(0.001))
    assert not r["accepted"] and "outside the piece" in r["reason"], r


def test_a_short_neck_at_a_pad_needs_no_proof(tmp_path):
    B = Brd()
    B.edge(-3, -6, 22, 6)
    B.pad("U1", "VS", 0, 0)
    B.pad("U9", "VS", 1.5, 0)
    r = _lay(tmp_path, B.save(tmp_path), _cons(), path="F.Cu: 0,0 1.5,0")
    assert r["accepted"] and r["neck"] and "branch" not in r
