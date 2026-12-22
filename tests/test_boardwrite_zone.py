"""boardwrite.apply_moves: a rule area drawn inside a footprint goes with the part (pcbnew is the judge)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import boardwrite as BW  # noqa: E402

FP = '''(kicad_pcb (version 20240108) (generator "t")
  (footprint "L:A" (layer "F.Cu") (at 10 20 30)
    (property "Reference" "J1" (at 0 0 30) (layer "F.SilkS"))
    (pad "1" smd rect (at 1 0 30) (size 1 1) (layers "F.Cu"))
    (zone (net 0) (net_name "") (layer "F.Cu") (hatch edge 0.5)
      (keepout (tracks not_allowed) (vias not_allowed) (pads not_allowed) (copperpour not_allowed) (footprints allowed))
      (polygon (pts (xy 11 20) (xy 12 20) (xy 12 21)))))
)
'''


def test_the_rule_area_of_a_footprint_is_carried():
    text, done = BW.apply_moves(FP, {"J1": (50.0, 60.0, 120.0)})
    assert done == ["J1"]
    assert "(xy 50 59) (xy 50 58) (xy 51 58)" in text            # 90 deg more, counter-clockwise on screen
    back, _ = BW.apply_moves(text, {"J1": (10.0, 20.0, 30.0)})
    assert back == FP
