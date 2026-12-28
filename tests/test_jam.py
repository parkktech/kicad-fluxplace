"""The last conflicts of a route: seen, drawn another way, laid by the engine, kept only when better."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import test_autoroute as TA
from fluxplace import autoroute as AR, jam as J

HEAD = """RULE 0.1 0.46 0.2 0.1 0.3 0.5 0.2 20 0.02 2
LAYER F.Cu S 1
LAYER B.Cu S 1
NET A S 0.2 0.15 0.02 - 0 0
NET B S 0.2 0.15 0.02 - 0 0
PAD R1 1 A 1 0 0 1 5 4 0.7 4.7 1.3 4.7 1.3 5.3 0.7 5.3
PAD R2 1 A 1 0 0 9 5 4 8.7 4.7 9.3 4.7 9.3 5.3 8.7 5.3
PAD R3 1 B 1 0 0 5 1 4 4.7 0.7 5.3 0.7 5.3 1.3 4.7 1.3
PAD R4 1 B 1 0 0 5 9 4 4.7 8.7 5.3 8.7 5.3 9.3 4.7 9.3
"""


def files(tmp_path, sol):
    t, s = tmp_path / "a.txt", tmp_path / "a.sol"
    t.write_text(HEAD)
    s.write_text(sol)
    return str(t), str(s)


def test_a_crossing_is_one_conflict_at_its_place_and_an_unjoined_net_is_open(tmp_path):
    got = J.look(*files(tmp_path, "SEG A F.Cu 1 5 9 5 0.2\nSEG B F.Cu 5 1 5 9 0.2\n"))
    assert [(c["nets"], c["layer"], c["at"]) for c in got["conflicts"]] == [(["A", "B"], "F.Cu", [5, 5])] and got["open"] == {}
    got = J.look(*files(tmp_path, "SEG A F.Cu 1 5 9 5 0.2\nSEG B B.Cu 5 1 5 9 0.2\n"))
    assert got == {"conflicts": [], "open": {"B": 2}}                  # its pads are on the other side


def test_too_near_is_a_conflict_and_just_enough_is_none(tmp_path):
    say = "SEG A F.Cu 1 5 9 5 0.2\nSEG B F.Cu 2 {y} 8 {y} 0.2\n"
    assert [c["gap"] for c in J.look(*files(tmp_path, say.format(y=5.3)))["conflicts"]] == [0.1]
    assert J.look(*files(tmp_path, say.format(y=5.35)))["conflicts"] == []


def test_a_way_is_written_as_it_is_drawn(tmp_path):
    t, s = files(tmp_path, "SEG B F.Cu 5 1 5 3 0.2\nSEG B B.Cu 5 7 5 5 0.2\nSEG B B.Cu 5 3 5 5 0.2\nVIA B 5 3 0.46 0.2\n")
    d = J.spot(t, s, (5, 4), 3.5)["B"]
    assert set(d["way"].split("; ")) & {"F.Cu: 5,1 5,3", "F.Cu: 5,3 5,1"} and "via 5,3" in d["way"]
    assert "B.Cu: 5,7 5,3" in d["way"] or "B.Cu: 5,3 5,7" in d["way"]
    m = J._read(t, s)
    plan = J._plan(m, s, (5, 4), 3.5, {"B": d["way"]})                 # what is shown can be given back unchanged
    assert sorted(p for _n, _w, pts in plan for p in pts) and sum(pts[0][0] != pts[1][0] for _n, _w, pts in plan) == 1


@TA.needs_rust
@TA.needs_cli
def test_a_drawn_way_clears_the_conflict_and_nothing_is_kept_that_is_no_better(tmp_path):
    b = TA.rules(TA.make(tmp_path, "".join(TA.PG.two(f"R{i}", 5 + 3 * i, 5, f"N{i}", f"N{(i + 1) % 4}") for i in range(4)), (24, 16)))
    assert AR.repair(b, str(tmp_path / "o.kicad_pcb"), TA.cons(), str(tmp_path))["status"] == "ran"
    txt, good, bad = str(tmp_path / "autoroute.txt"), str(tmp_path / "autoroute.sol"), str(tmp_path / "bad.sol")
    assert J.wrong(J.look(txt, good)) == 0
    net = next(ln.split()[1] for ln in open(good) if ln.startswith("SEG") and not AR.is_ground(ln.split()[1]))
    with open(good) as f, open(bad, "w") as g:
        g.writelines(ln for ln in f if ln.split()[1] != net)          # its way is lost
    assert net in J.look(txt, bad)["open"]
    way, out = J.spot(txt, good, (12, 8), 20)[net]["way"], str(tmp_path / "new.sol")
    r = J.attempt(txt, bad, (12, 8), 20, {net: way}, out, {"seconds": 20, "threads": 2})
    assert r["kept"] and r["after"] == 0 and os.path.exists(out), r
    os.remove(out)
    r = J.attempt(txt, good, (12, 8), 20, {net: way}, out, {"seconds": 20, "threads": 2})
    assert not r["kept"] and not os.path.exists(out)
    with pytest.raises(ValueError):
        J.attempt(txt, good, (12, 8), 20, {"NOPE": way}, out)
