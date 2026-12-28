"""more-layers: the layer table grows, nothing else changes."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fluxplace import morelayers as ML      # noqa: E402

BOARD = '''(kicad_pcb
	(layers
		(0 "F.Cu" signal)
		(4 "In1.Cu" signal)
		(6 "In2.Cu" power "GND (core)")
		(2 "B.Cu" signal)
		(1 "F.Mask" user)
	)
	(setup
		(stackup
			(layer "F.Cu" (type "copper (1 oz"))
		)
		(pad_to_mask_clearance 0)
	)
	(footprint "X" (layer "F.Cu") (pad "1" smd rect (layers "F.Cu" "F.Mask")))
)
'''


def test_the_table_grows_and_the_old_stackup_goes():
    new, names = ML.grow(BOARD, 8)
    assert names == ["In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu"]
    assert '(6 "In2.Cu" power "GND (core)")\n\t\t(8 "In3.Cu" signal)\n\t\t(10 "In4.Cu" signal)' in new and '(14 "In6.Cu" signal)\n\t\t(2 "B.Cu" signal)' in new
    assert "stackup" not in new and "(setup\n\t\t(pad_to_mask_clearance 0)" in new and new[new.index("(footprint"):] == BOARD[BOARD.index("(footprint"):]


def test_a_two_layer_board_gets_inner_layers():
    two = BOARD.replace('\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" power "GND (core)")\n', "")
    assert '(0 "F.Cu" signal)\n\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" signal)\n\t\t(2 "B.Cu"' in ML.grow(two, 4)[0]


@pytest.mark.parametrize("n", [4, 2, 5, 34])
def test_only_more_and_even(n):
    with pytest.raises(SystemExit):
        ML.grow(BOARD, n)
