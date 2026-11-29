"""Incremental / re-net run: the opens of the nets the run owns (route scope) are its work, also when the input board already had them."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import gaps as GP  # noqa: E402


def test_open_rows_of_scope_nets_are_not_baseline():
    base = [{"id": "open-gap:CAN1_RXD", "kind": "open-gap", "nets": ["CAN1_RXD"]},        # a new part's net, open on the input (the part was off the board)
            {"id": "open-gap:OLD", "kind": "open-gap", "nets": ["OLD"]},                   # an open the input shipped with, not this run's net
            {"id": "power-width:GND", "kind": "power-width", "nets": ["GND"], "mag": 1}]   # a non-open row of a scope net stays baseline
    kept = GP.baseline_outside_scope(base, ["CAN1_RXD", "GND"])
    assert [g["id"] for g in kept] == ["open-gap:OLD", "power-width:GND"]
    left = [dict(base[0]), dict(base[1])]
    new, pre = GP.split_preexisting(left, kept)
    assert [g["id"] for g in new] == ["open-gap:CAN1_RXD"] and [g["id"] for g in pre] == ["open-gap:OLD"]
