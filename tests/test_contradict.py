"""Rules that no placement can meet together are refused before a placer starts (contradict.py). Synthetic boards only."""
import os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
import cli
from fluxplace import contradict as CD, intent as IT, routediag as RD


def two(ref, x, y, a="A", b="GND", name="C_0402_1005Metric", side="F"):
    return g.fp(ref, x, y, [g.pad("1", -0.5, 0, a, 0.5, 0.5), g.pad("2", 0.5, 0, b, 0.5, 0.5)], name=name,
                court=(-1.0, -0.5, 1.0, 0.5), side=side)


def kinds(B, cons):
    return [(f["kind"], f["refs"], f["rules"]) for f in CD.find(B, cons)]


def model(tmp_path, body, name="b.kicad_pcb"):
    return RD.load(g.board(tmp_path, body, name=name))


HOLE = {"name": "screw", "rect": [38, 28, 42, 32]}


def test_a_written_seat_in_a_room_that_excludes_it(tmp_path):
    B = model(tmp_path, two("C1", 10, 10) + two("C2", 70, 60, "B"))
    seat = {"lock": {"at": {"C1": [39, 30, "F", 0]}}}
    cons = dict(seat, intent={"region": [HOLE]})
    assert kinds(B, cons) == [("seat", ["C1"], ["screw"])]          # judged at the written seat, not where the part is now
    assert B["parts"]["C1"]["pos"][0] == pytest.approx(10)          # the model that came in is not changed
    assert kinds(B, dict(cons, lock={"at": {"C1": [44, 30, "F", 0]}})) == []
    # what lets the part be there lifts it: allow, a soft room, the other side, a height below the limit; a freed part may move
    for z in (dict(HOLE, allow=["C1"]), dict(HOLE, hard=False), dict(HOLE, side="B"), dict(HOLE, max_height_mm=2.0)):
        assert kinds(B, dict(seat, intent={"region": [z]})) == []
    assert kinds(B, dict(cons, floorplan={"movable": ["C1"]})) == []
    assert kinds(B, dict(seat, intent={"region": [dict(HOLE, max_height_mm=0.1)]})) == [("seat", ["C1"], ["screw"])]
    # a part that is only somewhere now is the placer's to move
    assert kinds(B, {"intent": {"region": [{"name": "r", "rect": [5, 5, 15, 15]}]}}) == []


def test_an_unknown_height_is_not_a_contradiction(tmp_path):
    B = model(tmp_path, two("C1", 40, 30, name="Odd"))
    cons = {"lock": {"at": {"C1": [40, 30]}}, "intent": {"region": [dict(HOLE, max_height_mm=1.0)]}}
    assert IT.height(B, cons, "C1") is None and kinds(B, cons) == []
    assert kinds(B, dict(cons, placement={"heights": {"Odd": 1.5}})) == [("seat", ["C1"], ["screw"])]


def test_a_written_seat_outside_its_own_room(tmp_path):
    B = model(tmp_path, two("C1", 10, 10))
    room = {"name": "bay", "rect": [50, 50, 60, 60], "keep": "in", "refs": ["C1"]}
    assert kinds(B, {"lock": {"at": {"C1": [20, 20]}}, "intent": {"region": [room]}}) == [("seat", ["C1"], ["bay"])]
    assert kinds(B, {"lock": {"at": {"C1": [55, 55]}}, "intent": {"region": [room]}}) == []


def test_a_room_with_no_free_place(tmp_path):
    B = model(tmp_path, two("C1", 10, 10))                          # 2 x 1 mm
    bay = {"name": "bay", "rect": [50, 50, 54, 53], "keep": "in", "refs": ["C1"]}
    mid = lambda x0, x1, **kw: dict({"name": "bar", "rect": [x0, 40, x1, 70]}, **kw)
    assert kinds(B, {"intent": {"region": [bay, mid(50.9, 53.1)]}}) == [("room", ["C1"], ["bay", "bar"])]     # 0.9 mm left on each side
    assert kinds(B, {"intent": {"region": [bay, mid(50.9, 52.9)]}}) == []      # 1.1 mm on the right: it fits turned
    assert kinds(B, {"intent": {"region": [bay, mid(50.9, 53.1, side="F")]}}) == []                           # free on the other side
    assert kinds(B, {"intent": {"region": [bay, mid(50.9, 53.1, allow=["C1"])]}}) == []
    assert kinds(B, {"intent": {"region": [dict(bay, rect=[50, 50, 51.5, 51.5])]}}) == [("room", ["C1"], ["bay"])]
    assert "smaller than the part" in CD.find(B, {"intent": {"region": [dict(bay, rect=[50, 50, 51.5, 51.5])]}})[0]["text"]


def test_the_free_place_search_is_exact():
    """against a fine grid of positions, on random rooms"""
    import random
    rng = random.Random(4)
    seen = set()
    for _ in range(300):
        blocks = []
        for _ in range(rng.randint(0, 6)):
            x, y = rng.randint(-2, 9), rng.randint(-2, 9)
            blocks.append((x, y, x + rng.randint(1, 6), y + rng.randint(1, 6)))
        w, h = rng.randint(1, 6), rng.randint(1, 6)
        slow = any(not any(x < b[2] and b[0] < x + w and y < b[3] and b[1] < y + h for b in blocks)
                   for x in range(0, 11 - w) for y in range(0, 11 - h))
        assert CD._fits(w, h, (0, 0, 10, 10), blocks) is slow
        seen.add(slow)
    assert seen == {True, False}


def test_distances_that_cannot_reach_between_two_seats(tmp_path):
    B = model(tmp_path, two("C1", 20, 30, "A") + two("C2", 30, 30, "B") + two("C3", 60, 60, "A", "B"))
    lock = {"at": {"C1": [20, 30], "C2": [30, 30]}}                 # 9 mm pad to pad; C3 spans 1 mm
    near = lambda a, b, **kw: {"near": [dict({"name": "n1", "refs": ["C3"], "to": "C1", "max_mm": a, "hard": True}, **kw),
                                        {"name": "n2", "refs": ["C3"], "to": "C2", "max_mm": b, "hard": True}]}
    got = CD.find(B, {"lock": lock, "intent": near(3.9, 4.0)})
    assert [(f["kind"], f["refs"], f["rules"]) for f in got] == [("distance", ["C1", "C3", "C2"], ["n1", "n2"])]
    assert "9.00 mm apart" in got[0]["text"] and "8.90 mm at most" in got[0]["text"]
    assert kinds(B, {"lock": lock, "intent": near(4.0, 4.0)}) == []             # just reaches
    assert kinds(B, {"lock": lock, "intent": near(3.9, 4.0, hard=False)}) == []
    assert kinds(B, {"lock": {"at": {"C1": [20, 30]}}, "intent": near(1, 1)}) == []            # C2 may come closer
    # one chain over the same parts: the limit is the sum of its links
    chain = lambda m: {"near": [{"name": "c", "chain": ["C1", "C3", "C2"], "max_mm": m, "hard": True}]}
    assert kinds(B, {"lock": lock, "intent": chain(7.9)}) == [("distance", ["C1", "C2"], ["c"])]
    assert kinds(B, {"lock": lock, "intent": chain(8.0)}) == []
    # two seats bound directly
    direct = {"near": [{"name": "d", "refs": ["C1"], "to": "C2", "max_mm": 8.9, "hard": True}]}
    assert kinds(B, {"lock": lock, "intent": direct}) == [("distance", ["C1", "C2"], ["d"])]


def test_near_and_away_of_one_pair(tmp_path):
    B = model(tmp_path, two("C1", 20, 30, "A") + two("C2", 30, 30, "A"))
    c = lambda n, a, **kw: {"intent": {"near": [{"name": "n", "refs": ["C1"], "to": "C2", "max_mm": n, "hard": True}],
                                       "away": [dict({"name": "w", "a": ["C1"], "b": ["C2"], "min_mm": a}, **kw)]}}
    assert kinds(B, c(3, 5)) == [("distance", ["C1", "C2"], ["n", "w"])]
    assert kinds(B, c(5, 3)) == [] and kinds(B, c(3, 5, hard=False)) == []


def test_the_placer_is_refused_before_it_starts(tmp_path, capsys):
    b = g.board(tmp_path, two("C1", 39, 30) + two("C2", 70, 60, "A"), name="p.kicad_pcb")
    cons = {"lock": {"at": {"C1": [39, 30]}}, "intent": {"region": [HOLE]}}
    with pytest.raises(SystemExit) as e:
        IT.prepare(b, cons, None, str(tmp_path / "w"))
    assert "REFUSED" in str(e.value) and "C1" in str(e.value) and "screw" in str(e.value)
    assert not os.path.exists(tmp_path / "w")
    said = []
    out, _c, S = IT.prepare(b, dict(cons, intent=dict(cons["intent"], contradictions="warn")), None, str(tmp_path / "w"), log=said.append)
    assert S is not None and any("CONTRADICTION seat: C1" in s for s in said)
    assert IT.prepare(b, {"intent": {}}, None, str(tmp_path / "w2"))[2] is None
    with pytest.raises(SystemExit, match="contradictions"):
        IT.prepare(b, dict(cons, intent=dict(cons["intent"], contradictions="maybe")), None, str(tmp_path / "w"))


def test_the_intent_command_names_the_rules(tmp_path, capsys):
    b = g.board(tmp_path, two("C1", 10, 10), name="i.kicad_pcb")
    toml = tmp_path / "c.toml"
    toml.write_text('[[intent.region]]\nname = "bay"\nrect = [9, 9, 10.5, 10.5]\nkeep = "in"\nrefs = ["C1"]\n')
    with pytest.raises(SystemExit) as e:
        cli.main(["intent", b, "--constraints", str(toml)])
    text = capsys.readouterr().out
    assert e.value.code == 1 and "CONTRADICTION room: C1" in text and "bay" in text
