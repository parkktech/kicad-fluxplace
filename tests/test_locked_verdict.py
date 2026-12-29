"""What an estimate may say about a board whose parts are all held: a through-hole pin needs no fan-out copper, a pin that no template
fits but that has a free way out is not proven (the router decides), a pin that is walled in still fails. Synthetic boards."""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as G
import planboards as PB
from fluxplace import breakout as BO
from fluxplace import fanout as FO
from fluxplace import routediag as RD
from test_breakout import ends, qfn, wall
from test_fanout_sealed import args

HAVE = os.path.exists("/usr/bin/python3") and subprocess.run(
    ["/usr/bin/python3", "-c", "import pcbnew"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not HAVE, reason="pcbnew not available")

NAMES = [f"S{i}" for i in range(16)]


def hole(num, x, y, net):
    return f'(pad "{num}" thru_hole circle (at {x} {y}) (size 1.6 1.6) (drill 1.0) (layers "*.Cu" "*.Mask") (net "{net}"))'


def plug(n=16):
    """a through-hole connector, two rows at 2.54 mm, whose housing reaches 8 mm beyond its pins on every side, and where its nets go."""
    pads = [hole(i + 1, (i // 2 - 3.5) * 2.54, (i % 2 - 0.5) * 2.54, NAMES[i]) for i in range(n)]
    return (PB.fp("J1", 40, 40, pads, court=(-17, -9.5, 17, 9.5))
            + PB.fp("J2", 85, 40, [PB.pad(str(i + 1), 0, (i - 8) * 2.0, NAMES[i], 1.2, 1.2) for i in range(n)]))


def fan(tmp, body, **kw):
    path = PB.write(tmp, body)
    B, res = FO.run(path, {}, None, str(tmp / "out.kicad_pcb"), args(**kw), None)
    return res, FO.summarise(B, res)


def test_a_through_hole_pin_deep_inside_its_housing_is_reached_by_its_barrel(tmp_path):
    res, per = fan(tmp_path, plug())
    assert per["J1"]["req"] == per["J1"]["ok"] == 16 and not per["J1"]["blocked"]
    assert {p["kind"] for p in res["pins"] if p["ref"] == "J1"} == {"barrel"}
    B = RD.load(str(tmp_path / "out.kicad_pcb"))                   # the barrel is there already: nothing is laid for it
    assert all(s["a"][0] > 80 and s["b"][0] > 80 for s in B["segs"]) and all(v["x"] > 80 for v in B["vias"])


def test_a_through_hole_pin_shut_in_on_every_layer_stays_blocked(tmp_path):
    res, per = fan(tmp_path, plug() + PB.keepout(28, 36, 52, 44))
    assert len(per["J1"]["blocked"]) == 16 and per["J1"]["ok"] == 0
    assert {p["class"] for p in per["J1"]["blocked"]} == {"SEALED"}


# ---- the whole command on a board that holds every part
def held_board(tmp, extra=""):
    """a fine-pitch part with a small part close in front of one side: the templates (straight lanes, rows of vias) find no way for a pin
    behind it, a track with a bend does."""
    nets = [f"{s}{i}" for s in "LMRT" for i in range(8)]
    return G.four_layers(G.board(tmp, qfn("U1", 50, 40) + wall(x=46.3) + ends(nets, x=90, y=8) + extra))


def floorplan(tmp, board, capsys):
    import cli
    c = tmp / "c.toml"
    c.write_text("[lock.at]\n" + "\n".join(f"{r} = [{p['pos'][0]}, {p['pos'][1]}, 0]" for r, p in RD.load(board)["parts"].items()) + "\n")
    code = 0
    try:
        cli.main(["floorplan", board, "--out", str(tmp / "o.kicad_pcb"), "--constraints", str(c), "--assume-defaults"])
    except SystemExit as e:
        code = e.code or 0
    return code, capsys.readouterr().out, json.load(open(str(tmp / "o.floorplan.json")))


def test_a_held_board_whose_pins_have_a_way_out_is_not_judged_by_the_templates(tmp_path, capsys):
    code, text, rep = floorplan(tmp_path, held_board(tmp_path), capsys)
    assert "BREAKOUT_PIN_BLOCKED" not in text and "breakout: NOT PROVEN" in text and "BREAKOUT_PIN_NOT_PROVEN U1.5 " in text
    print(text)
    assert code == 0
    assert "FANOUT_OK - fan-out 32/33, not proven 1" in text and "floorplan: PASS (1 fan-out pin(s) not proven, the router decides)" in text
    assert not rep["breakout"]["failed"] and [f["pin"] for f in rep["breakout"]["unproven"]] == ["5"]


def test_a_held_board_with_a_pin_that_is_shut_in_still_fails(tmp_path, capsys):
    shut = PB.keepout(46.6, 39.95, 47.1, 40.55)                  # the same board, the gap in front of that pin closed
    code, text, rep = floorplan(tmp_path, held_board(tmp_path, shut), capsys)
    print(text)
    assert code == 1
    assert "FAIL - fan-out 32/33, 0/0 modules moved" in text and "floorplan: FAIL at grow" in text
    assert "breakout: FAIL" in text and "BREAKOUT_PIN_BLOCKED U1.5 " in text and [f["pin"] for f in rep["breakout"]["failed"]] == ["5"]


def test_a_pin_without_a_template_still_fails_while_a_part_can_move(tmp_path, capsys):
    assert BO.gate_file(held_board(tmp_path), {}, None) == 1
    assert "BREAKOUT_PIN_BLOCKED U1.5 " in capsys.readouterr().out


def test_a_way_out_that_cannot_be_checked_is_none(tmp_path):
    from fluxplace import wayout as WO
    said = []
    row = {"ref": "U1", "pin": "5", "net": "L4"}
    assert WO.split(str(tmp_path / "missing.kicad_pcb"), [row], log=said.append) == ([], [row])
    assert "not checked" in said[0]
