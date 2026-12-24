"""floorplan: written positions first, main parts first, many tries side by side (lockat.stage, mainfirst.py, placesearch.py)."""
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import intent as IT, lockat as LA, mainfirst as MF, placesearch as SR, routediag as RD

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _board(tmp_path, off=0.0):
    """two chips with a capacitor each, a connector, four loose resistors; `off` moves everything but the connector off the outline."""
    b = g.ic("U1", 20 + off, 20, ["VA", "S1", "S2", "S3", "S4", "GND"], court=(-3, -2, 3, 2))
    b += g.ic("U2", 40 + off, 20, ["VB", "S1", "S2", "S5", "S6", "GND"], court=(-3, -2, 3, 2))
    b += g.fp("J1", 4, 30, [g.pad(str(i), 0, i - 3, f"S{i}") for i in range(3, 7)], court=(-2, -4, 2, 4))
    b += g.two("C1", 24 + off, 40, "VA", "GND", court=(-1, -0.5, 1, 0.5)) + g.two("C2", 44 + off, 40, "VB", "GND", court=(-1, -0.5, 1, 0.5))
    for i in range(4):
        b += g.two(f"R{i + 1}", 20 + off + 5 * i, 50, f"S{i + 3}", "GND", court=(-1, -0.5, 1, 0.5))
    path = g.board(tmp_path, b, outline=(0, 0, 60, 50))
    t = open(path).read().replace('(4 "In1.Cu" signal) ', "")          # pcbnew loads two copper layers, not three
    open(path, "w").write(t)
    return path


def _run(tmp_path, board, toml, *args, env=None):
    c = tmp_path / "c.toml"
    c.write_text(toml)
    out = str(tmp_path / f"o{len(list(tmp_path.glob('o*.kicad_pcb')))}.kicad_pcb")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "cli.py"), "floorplan", board, "--constraints", str(c), "--out", out, "--iters", "300", "--rounds", "0", *args],
                       capture_output=True, text=True, env=dict(os.environ, **(env or {})))
    return r.stdout + r.stderr, out


def _at(path):
    return {r: (round(p["pos"][0], 3), round(p["pos"][1], 3), p["angle"] % 360) for r, p in RD.load(path)["parts"].items()}


HELD = '[placement]\npartial = true\nsides = "front"\nfixed = ["J1"]\n'


def test_floorplan_places_lock_at_rows_first(tmp_path):
    log, out = _run(tmp_path, _board(tmp_path, off=100), HELD + '[lock.at]\nU1 = [30.0, 25.0, "F", 90]\n')
    assert "floorplan: [lock.at] moved" in log and os.path.exists(out), log[-2000:]
    p = _at(out)
    assert p["U1"] == (30.0, 25.0, 90.0)
    assert all(0 <= x <= 60 and 0 <= y <= 50 for x, y, _ in p.values()), p          # parts parked off the board are brought in


def test_lock_at_rows_are_positions_on_the_grown_board(tmp_path):
    log, out = _run(tmp_path, _board(tmp_path), HELD + '[lock.at]\nU1 = [70.0, 25.0, "F", 0]\n', "--grow", "0,20,0,0")
    assert os.path.exists(out), log[-2000:]
    assert _at(out)["U1"][:2] == (70.0, 25.0) and RD.load(out)["bbox"][2] == pytest.approx(80.0)
    assert "grow L0 R20 T0 B0" in log


def test_intent_reaches_a_chip_from_off_the_board_and_never_freezes_a_broken_distance(tmp_path):
    B = RD.load(_board(tmp_path, off=200))
    assert min(c[3] for c in IT._seats_near(B, 220, 20, 1.0, (0, 90))) == 0
    assert {c[3] for c in IT._seats_near(B, 220, 20, 1.0, (0, 90))} == {0, 90, 180, 270}
    assert all(0 <= x <= 60 and 0 <= y <= 50 for _, x, y, _ in IT._seats_near(B, 220, 20, 1.0, (0,)))


def test_a_near_rule_that_cannot_be_met_leaves_the_part_free(tmp_path, monkeypatch):
    B = RD.load(_board(tmp_path))
    cons = {"placement": {"fixed": ["J1"]}, "intent": {"near": [{"name": "cap", "refs": ["C1"], "to": "U1", "max_mm": 2.0, "hard": True}]}}
    monkeypatch.setattr(IT.Seater, "pull", lambda self, r, to, m: 9.0)
    S = IT.Seater(B, cons, None, log=None).run()
    assert not [b for b in S.bodies if "C1" in b[1]] and any("not made one body" in n for n in S.notes)
    monkeypatch.setattr(IT.Seater, "pull", lambda self, r, to, m: 1.0)
    S = IT.Seater(B, cons, None, log=None).run()
    assert [b for b in S.bodies if "C1" in b[1] and "U1" in b[1]]


def test_main_parts_and_their_rooms(tmp_path):
    b = _board(tmp_path)
    B, cons = RD.load(b), {"placement": {"main_first": True, "fixed": ["J1"]}}
    main = MF.main_parts(B, cons)
    assert set(main) == {"U1", "U2"}                      # J1 is held, the small parts follow
    room = MF.rooms(B, cons, None, main)
    assert set(room) == {"U1", "U2"} and all(0 < v < 5 for v in room.values())
    text = MF.drop_parts(open(b).read(), {"U1", "J1"})
    (tmp_path / "few.kicad_pcb").write_text(text)
    assert set(RD.load(str(tmp_path / "few.kicad_pcb"))["parts"]) == {"U1", "J1"}
    with pytest.raises(SystemExit, match="NOPE"):
        MF.main_parts(B, {"placement": {"main_first": ["NOPE"]}})


def test_main_first_places_the_chips_then_the_rest_round_them(tmp_path):
    log, out = _run(tmp_path, _board(tmp_path, off=100), HELD + "main_first = true\n")
    assert "main parts first: 2 part(s) placed before the other 6" in log and "floorplan: arrangement main1 moved" in log, log[-3000:]
    p = _at(out)
    main = _at(str(next((tmp_path / "o0.work" / "arr-main1").glob("locked.kicad_pcb"))))
    assert p["U1"] == main["U1"] and p["U2"] == main["U2"]          # held where the first stage put them


def test_two_arrangements_need_jobs_and_the_winner_is_kept(tmp_path):
    b = _board(tmp_path)
    toml = HELD + '[placement.arrangement.a]\nU1 = [20, 15, "F", 0]\nU2 = [40, 15, "F", 0]\n[placement.arrangement.b]\nU1 = [20, 35, "F", 0]\nU2 = [40, 35, "F", 0]\n[floorplan]\ntries = 4\n'
    log, out = _run(tmp_path, b, toml)
    assert "--jobs N compares them" in log and not os.path.exists(out)
    log, out = _run(tmp_path, b, toml, "--jobs", "2")
    m = re.search(r"arrangement (\w) of a, b kept", log)
    assert m, log[-3000:]
    assert _at(out)["U1"][1] == {"a": 15.0, "b": 35.0}[m.group(1)]


def test_the_number_of_jobs_never_changes_the_result(tmp_path):
    b, toml = _board(tmp_path), HELD + "[floorplan]\ntries = 6\n"
    one, a = _run(tmp_path, b, toml, "--jobs", "1")
    four, c = _run(tmp_path, b, toml, "--jobs", "4")
    assert _at(a) == _at(c)
    cut = lambda t: [ln for ln in t.splitlines() if re.match(r"\s+\d+ as is", ln)]
    assert len(cut(one)) == 6 and cut(one) == cut(four)


def test_tries_cover_every_start_and_arrangement_before_the_next_seed():
    T = SR.tries({"floorplan": {"tries": 7}}, [{}, {}], ["construct", "source"], 5)
    assert len(T) == 7 and len(set(T)) == 7 and {t[2] for t in T[:4]} == {5} and T[4][2] == 6


def test_finalists_keep_a_legal_try_of_every_arrangement():
    rows = [{"rank": r, "arrangement": n} for r, n in (((0, 0, 0, 0, 5), "a"), ((0, 0, 0, 0, 6), "a"), ((0, 0, 0, 0, 9), "b"), ((1, 0, 0, 0, 1), "c"), (None, "d"))]
    assert SR.finalists(rows, 2) == [0, 1, 2]


def test_lock_at_never_moves_parts_of_a_routed_board(tmp_path):
    b = _board(tmp_path)
    t = open(b).read().rstrip().removesuffix(")")
    t += g.two("R9", 200, 20, "S1", "GND") + '(segment (start 20 20) (end 25 20) (width 0.2) (layer "F.Cu") (net "S1")))\n'
    open(b, "w").write(t)                                  # one new part off a routed board: everything on it is held
    cons = {"placement": {"fixed": [r for r in RD.load(b)["parts"] if r not in ("R9", "U1")]}, "lock": {"at": {"U1": [30, 30, "F", 0]}}}
    with pytest.raises(SystemExit, match="REFUSED"):
        LA.stage(b, cons, str(tmp_path / "w"), "floorplan")


def test_parts_of_a_held_chip_are_written_where_they_were_seated(tmp_path):
    log, out = _run(tmp_path, _board(tmp_path, off=100), HELD + '[lock.at]\nU1 = [30.0, 25.0, "F", 0]\n')
    from fluxplace import clusters as CL
    B = RD.load(out)
    far = [s["ref"] for c in CL.build(B, {}, None)[0] if c["ic"] == "U1" for s in c["supports"] if s["dist"] > s["limit"]]
    assert not far, log[-2000:]
