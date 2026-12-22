"""Repeatable generated board families and order invariants for the release gate."""
import math
import random

import pytest
from fluxplace import boardfile, engineering, lcsc, placeselect, qualification, routediag
from . import harness


@pytest.mark.parametrize("seed", [3, 17, 37, 101])
def test_order_independent_families(tmp_path, seed):
    import pcbgen
    rng = random.Random(seed)
    parts = [pcbgen.two(f"R{i}", 4 + i * 4, 10 + rng.randrange(5), f"A{i}", "GND",
                        angle=rng.choice([0, 90, 180, 270]), side=rng.choice(["F", "B"]))
             for i in range(8)]
    copper = [f'(segment (start 3 {y}) (end {rng.randrange(6, 25)} {y}) (width 0.2) '
              f'(layer "F.Cu") (net "A0"))' for y in range(18, 24)]
    def screen(folder):
        path = harness.write_board(folder, "".join(parts + copper))
        facts = boardfile.facts_from_file(path)
        drop, _ = engineering.estimate(facts, dict(kind="drop", net="A0", amps=1, oz=1))
        costs = placeselect.placement_penalties(routediag.load(path)["parts"], dict(
            objective=[dict(kind="loop", refs=["R0:1", "R2:2", "R6:1"])]))
        assert drop > 0 and costs["loop"] > 0
        return drop, costs["loop"]
    result = screen(tmp_path/"a")
    rng.shuffle(parts)
    rng.shuffle(copper)
    assert screen(tmp_path/"b") == pytest.approx(result)


def test_generated_build_allowances():
    rng = random.Random(31)
    for _ in range(200):
        n, boards = rng.randint(1, 100), rng.randint(1, 500)
        percent, loss, minimum = rng.randint(0, 40), rng.randint(0, 20), rng.randint(1, 100)
        src = dict(china=True, cn_spare_percent=percent, cn_loss=loss, cn_need=minimum)
        policy = qualification.purchasing_policy(dict(quantity=boards), dict(sourcing=src))
        expected = max(minimum, math.ceil(n*boards*(100+percent)/100) + loss)
        assert qualification.demand(n, policy) == lcsc.need_for(n, boards, src) == expected
