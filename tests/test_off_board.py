"""a part left beside the outline fails the floorplan, also when the input board already had it there."""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from test_intent import cap, conn, load
from fluxplace import legalgate as LG


def test_part_beside_the_board_is_named_and_an_overhang_is_not(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + cap("C1", 60, 40, "A") + cap("C2", 500, 40, "A"))
    assert LG.off_board(B) == ["C2"]
    x1 = B["bbox"][2]
    B["parts"]["C1"]["court"] = (x1 - 0.5, 39, x1 + 3, 41)      # an edge part that hangs over
    assert LG.off_board(B) == ["C2"]
