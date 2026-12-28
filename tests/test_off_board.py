"""a part left beside the outline fails the floorplan, also when the input board already had it there."""
import os, subprocess, sys
import pytest
sys.path.insert(0, os.path.dirname(__file__))
from test_intent import cap, conn, load
from fluxplace import legalgate as LG
import pcbgen as g


def test_part_beside_the_board_is_named_and_an_overhang_is_not(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + cap("C1", 60, 40, "A") + cap("C2", 500, 40, "A"))
    assert LG.off_board(B) == ["C2"]
    x1 = B["bbox"][2]
    B["parts"]["C1"]["court"] = (x1 - 0.5, 39, x1 + 3, 41)      # an edge part that hangs over
    assert LG.off_board(B) == ["C2"]


def test_a_locked_part_beside_the_board_is_named_but_does_not_fail(tmp_path):
    B = load(tmp_path, cap("C1", 60, 40, "A") + cap("C2", 500, 40, "A"))
    assert LG.off_board(B) == ["C2"] and LG.off_board(B, {"C2"}) == [] and LG.off_board(B, {"C1"}) == ["C2"]


@pytest.mark.parametrize("held", [True, False])
def test_the_floorplan_fails_on_a_loose_part_it_left_out_and_only_names_a_locked_one(tmp_path, held):
    """the whole stage on a small board: X1 is larger than the board and stands beside it."""
    ic = g.ic("U1", 20, 15, ["VCC", "GND", "S1", "S2", "VCC", "GND", "S3", "S4"], pitch=0.8, court=(-3, -3, 3, 3))
    big = g.fp("X1", 300, 15, [g.pad(str(k), k * 5.0, 0, f"X{k}", 0.6, 0.6) for k in range(4)], court=(-40, -40, 40, 40))
    b = g.four_layers(g.board(tmp_path, ic + g.two("R1", 28, 15, "S1", "S2") + big, outline=(0, 0, 40, 30)))
    (tmp_path / "c.toml").write_text(f"[placement]\nfixed = {['X1'] if held else []}\n".replace("'", '"'))
    out = tmp_path / "out.kicad_pcb"
    root = os.path.join(os.path.dirname(__file__), "..")
    r = subprocess.run([sys.executable, os.path.join(root, "cli.py"), "floorplan", str(b), "--constraints", str(tmp_path / "c.toml"), "--out", str(out),
                        "--start", "source", "--iters", "100", "--rounds", "0", "--assume-defaults"], capture_output=True, text=True, timeout=300)
    log = r.stdout + r.stderr
    assert ("off the board X1" in log) is not held, log[-1500:]
    assert ("WARN locked part(s) beside the outline, not moved: X1" in log) is held, log[-1500:]
