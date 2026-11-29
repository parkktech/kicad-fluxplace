"""projfile.save_board: the project rules survive a save to a new path (SaveBoard alone writes a DEFAULT .kicad_pro)."""
import json, os, subprocess, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import projfile, silk as SK

pcbnew = pytest.importorskip("pcbnew") if subprocess.run([SK.PY, "-c", "import pcbnew"], capture_output=True).returncode == 0 else None
pytestmark = pytest.mark.skipif(pcbnew is None, reason="pcbnew not importable here")
RULES = {"board": {"design_settings": {"rules": {"min_track_width": 0.123}}}}


def _board(d, name="a", pro=True):
    b = pcbnew.BOARD()
    p = str(d / f"{name}.kicad_pcb")
    pcbnew.SaveBoard(p, b)
    if pro:
        (d / f"{name}.kicad_pro").write_text(json.dumps(RULES))
    return pcbnew.LoadBoard(p), p


def _w(path):
    return json.load(open(os.path.splitext(path)[0] + ".kicad_pro"))["board"]["design_settings"]["rules"]["min_track_width"]


def test_new_destination_gets_the_source_rules(tmp_path):
    b, _ = _board(tmp_path)
    dst = str(tmp_path / "o.kicad_pcb")
    projfile.save_board(pcbnew, b, dst)
    assert _w(dst) == 0.123


def test_existing_destination_rules_are_kept_when_the_source_has_no_project(tmp_path):
    b, p = _board(tmp_path, pro=False)
    dst = str(tmp_path / "o.kicad_pcb")
    (tmp_path / "o.kicad_pro").write_text(json.dumps({"board": {"design_settings": {"rules": {"min_track_width": 0.17}}}}))
    projfile.save_board(pcbnew, b, dst)
    assert _w(dst) == 0.17
    pcbnew.SaveBoard(dst, b)                                   # the bare call is the bug this guards against
    assert _w(dst) != 0.17
