"""close stops the flow only on rows it owns: dangling / off-centre copper belongs to trace-finish, silk items to silk (D71gr, can1046 run5:
opens 0->0, errors 0->0, "stop flat" on 6 silk rows and 1 dangling track)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import gaps as GP, pipeline as PL  # noqa: E402

LEFT = [{"kind": "dangling", "id": 'dangling:["track_dangling", ["Track [+3V3] on B.Cu, length # mm"]]'},
        {"kind": "other", "id": 'other:["silk_over_copper", ["Pad 10 [CAN2_XH] of U404 on F.Cu", "Reference field of C404"]]'},
        {"kind": "other", "id": 'other:["silk_overlap", ["Reference field of C404", "Segment of U404 on F.Silkscreen"]]'},
        {"kind": "via-offcentre", "id": "via-offcentre:x"}]


def test_rows_of_later_stages_are_not_close_rows():
    assert GP.close_owned_rows(LEFT) == []
    mine = LEFT + [{"kind": "open-free", "id": "open-free:N1"}, {"kind": "other", "id": 'other:["courtyards_overlap", []]'}]
    assert [g["kind"] for g in GP.close_owned_rows(mine)] == ["open-free", "other"]


def test_close_result_flat_with_only_later_rows_is_not_unclosed():
    res = {"stop": "flat", "left": LEFT, "start": {"opens": 0, "errors": 0}, "end": {"opens": 0, "errors": 0}}
    assert PL._close_unclosed(res) is None
    assert PL._close_unclosed(dict(res, left=LEFT + [{"kind": "open-free", "id": "o"}])) == "flat"
    assert PL._close_unclosed({"stop": "stalled"}) == "stalled"                      # no rows reported: the stop stands
    assert PL._close_unclosed({"stop": "clean", "left": []}) is None
