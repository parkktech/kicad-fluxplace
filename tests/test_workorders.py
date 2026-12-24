"""Work orders (workorders.py): the cut, the order files, claims by real processes, every refusal, the merge. Nothing here names a real board."""
import argparse, datetime, json, os, re, shutil, subprocess, sys, tomllib
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import boardwrite as BW, constraints as C, modules as MD, routediag as RD, workorders as WO
import pcbgen as g

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CT = (-1.0, -0.5, 1.0, 0.5)
AREAS = "[work.area.left]\nrect = [0, 0, 50, 80]\n[work.area.right]\nrect = [50, 0, 100, 80]\n"


def body(extra=""):
    """two circuits, U1 left and U2 right, joined by LINK; J1 is held, H1 sits across the border at x = 50."""
    b = g.ic("U1", 20, 40, ["A1", "A2", "LINK", "GND"], court=(-3, -2, 3, 2)) + g.ic("U2", 80, 40, ["B1", "B2", "LINK", "GND"], court=(-3, -2, 3, 2))
    b += g.two("R1", 20, 20, "A1", "GND", court=CT) + g.two("R2", 30, 60, "A2", "GND", court=CT)
    b += g.two("R3", 80, 20, "B1", "GND", court=CT) + g.two("R4", 70, 60, "B2", "GND", court=CT)
    b += g.two("J1", 5, 70, "EXT", "GND", court=CT) + g.two("X1", 50, 10, "EXT", "GND", court=CT)
    return b + '(segment (start 1 1) (end 9 1) (width 0.2) (layer "F.Cu") (net "GND"))\n' + extra


def work(*argv):
    ap = argparse.ArgumentParser()
    WO.add_parser(ap.add_subparsers(dest="cmd"))
    a = ap.parse_args(["work", *map(str, argv)])
    try:
        a.fn(a)
    except SystemExit as e:
        return e.code
    return 0


@pytest.fixture
def job(tmp_path):
    """(tmp, base board, constraints, make(plan) -> workdir)"""
    base = g.board(tmp_path, body(), name="base.kicad_pcb")
    cons = tmp_path / "c.toml"

    def make(text="", areas=AREAS, src=None, **kw):
        cons.write_text('[placement]\nfixed = ["J1"]\n' + text + areas)
        n = len(list(tmp_path.glob("W*")))
        W = str(tmp_path / f"W{n}")
        assert work("plan", src or base, "--constraints", cons, "--workdir", W, *[x for k, v in kw.items() for x in (f"--{k}", v)]) == 0
        return W
    return tmp_path, base, cons, make


def order(W, n):
    return json.load(open(os.path.join(W, "orders", n, "order.json")))


def result(base, tmp, moves=None, name="res.kicad_pcb", edit=None):
    p = str(tmp / name)
    BW.move_file(base, p, moves or {}, post=False)
    if edit:
        old, new = edit
        t = open(p).read()
        assert old in t
        open(p, "w").write(t.replace(old, new, 1))
    return p


def pos(path, r):
    p = RD.load(path)["parts"][r]
    return (*p["pos"], p["angle"] % 360)


def hand_in(W, n, board, who="ann"):
    work("claim", W, n, "--by", who)
    return work("submit", W, n, "--by", who, "--board", board)


# ------------------------------------------------------------------ plan
def test_plan_writes_orders_that_hold_everything_else(job, capsys):
    tmp, base, cons, make = job
    before = open(base).read()
    W = make('[floorplan]\nmovable = ["R1", "R3"]\n')
    w = json.load(open(W + "/work.json"))
    assert w["board_sha256"] == WO.sha(base) and w["constraints_sha256"] == WO.sha(cons)
    assert w["areas"]["left"]["parts"] == ["R1", "R2", "U1"] and w["areas"]["right"]["parts"] == ["R3", "R4", "U2"]
    assert w["held"] == {"J1": "fixed by the constraints or locked", "X1": "crosses the border of left, right"}
    o = order(W, "left")
    assert o["base_sha256"] == w["board_sha256"] and set(o["held_inside"]) == {"J1", "X1"} and o["role"]
    assert [c.split()[1] for c in o["commands"]] == ["intent", "clusters", "floorplan"]
    assert all(f"{W}/orders/left/constraints.toml" in c for c in o["commands"]) and o["finish"]["submit"].endswith("3-floorplan.kicad_pcb")
    folder = W + "/orders/left/"
    B, c = RD.load(folder + "board.kicad_pcb"), C.load(folder + "constraints.toml")
    assert MD.fixed_set(B, c) == set(B["parts"]) - {"R1", "R2", "U1"} and c["floorplan"]["movable"] == ["R1"]
    assert {r for r, p in B["parts"].items() if p["locked"]} == {"J1", "X1", "U2", "R3", "R4"}
    assert os.path.exists(folder + "board.kicad_pro") and open(base).read() == before
    out = capsys.readouterr().out
    assert out.startswith("work plan: OK") and len(out.splitlines()) <= 15
    assert work("plan", base, "--constraints", cons, "--workdir", W) == 1              # a plan is not written over
    assert "already holds a plan" in capsys.readouterr().out


def test_ports_name_the_crossing(job):
    W = job[3]()
    p = {x["net"]: x for x in order(W, "left")["ports"]}
    assert set(p) == {"GND", "LINK"} and p["LINK"]["pads"] == ["U1.3"] and p["LINK"]["to"] == "U2.3"
    assert p["LINK"]["border"] == "right" and p["LINK"]["at"][0] == 50.0
    q = {x["net"]: x for x in order(W, "right")["ports"]}
    assert q["LINK"]["border"] == "left" and q["LINK"]["at"] == p["LINK"]["at"]


@pytest.mark.parametrize("text, says", [
    ("[work.area.a]\nrect=[0,0,60,80]\n[work.area.b]\nrect=[50,0,100,80]\n", "areas a and b overlap on side B/F"),
    ("[work.area.a]\nrect=[0,0,60]\n", "rect = [x0, y0, x1, y1]"),
    ('[work.area.a]\nrect=[0,0,60,80]\nside="top"\n', 'use "F", "B" or "both"'),
    ('[work.area.a]\nrect=[0,0,60,80]\nrefs=["Q9*"]\n', "'Q9*' matches no part"),
    ('[work.area.a]\nrect=[0,0,40,80]\nrefs=["R1"]\n[work.area.b]\nrect=[40,0,100,80]\nrefs=["R*"]\n', "part R1 is named by areas a and b"),
    ('[work.area.a]\nrect=[40,30,45,35]\n', "area a has no part that may move"),
    ('[work.area."../x"]\nrect=[0,0,60,80]\n', "the name becomes a folder"),
    ("", "no areas: declare"),
    ('[lock.at]\nR1 = [21, 20, "F"]\n' + AREAS, "does not have [lock.at] applied"),
])
def test_plan_refuses(job, capsys, text, says):
    tmp, base, cons, _ = job
    cons.write_text(text)
    assert work("plan", base, "--constraints", cons, "--workdir", tmp / "W") == 1
    out = capsys.readouterr().out
    assert says in out and not (tmp / "W" / "work.json").exists()


def test_areas_may_share_a_rect_on_two_sides(job):
    tmp, _b, _c, make = job
    src = g.board(tmp, g.two("R1", 20, 20, "A", "B", court=CT) + g.two("R2", 30, 20, "A", "B", court=CT, side="B"), name="two.kicad_pcb")
    W = make(areas='[work.area.t]\nrect=[0,0,50,80]\nside="F"\n[work.area.u]\nrect=[0,0,50,80]\nside="B"\n', src=src)
    assert order(W, "t")["parts"] == ["R1"] and order(W, "u")["parts"] == ["R2"]
    assert {p["border"] for p in order(W, "t")["ports"]} == {"through"}


def test_named_refs_and_rigid_groups(job):
    # R4 stands right of the border but `left` names it: it is owned and has to be brought in; a rigid group over two areas is nobody's
    W = job[3]('[[intent.group]]\nname="pair"\nrefs=["R1","R3"]\nrigid=true\n',
               '[work.area.left]\nrect=[0,0,50,80]\nrefs=["U1","R1","R2","R4"]\n[work.area.right]\nrect=[50,0,100,80]\n')
    w = json.load(open(W + "/work.json"))
    assert w["areas"]["left"]["parts"] == ["R2", "R4", "U1"] and w["areas"]["right"]["parts"] == ["U2"]
    assert "rigid group pair" in w["held"]["R1"] and "rigid group pair" in w["held"]["R3"]


def test_automatic_cut_is_even_cheap_and_the_same_every_time(tmp_path, capsys):
    b = ""
    for k, x in enumerate((15, 40, 65, 90)):                # four clusters of three parts, chained by one net each
        for i in range(3):
            b += g.two(f"R{k}{i}", x - 4, 20 + 8 * i, f"N{k}", f"M{k}", court=CT)
        b += g.fp(f"C{k}", x + 3, 28, [g.pad("1", -0.6, 0, f"N{k}", 0.4, 0.4), g.pad("2", 0, 0, f"M{k}", 0.4, 0.4), g.pad("3", 0.6, 0, f"N{k + 1}", 0.4, 0.4)], court=CT)
    base = g.board(tmp_path, b)
    got = []
    for d in ("a", "b"):
        assert work("plan", base, "--workdir", tmp_path / d, "--areas", 4) == 0
        got.append({k: v for k, v in json.load(open(tmp_path / d / "work.json")).items() if k != "at"})
        txt = open(tmp_path / d / "orders/area1/order.json").read().replace(str(tmp_path / d), "W")
        got[-1]["order"] = txt
    assert got[0] == got[1]
    parts = [set(a["parts"]) for a in got[0]["areas"].values()]
    assert parts == [{f"R{k}{i}" for i in range(3)} | {f"C{k}"} for k in range(4)] and got[0]["held"] == {}
    capsys.readouterr()
    assert work("plan", base, "--workdir", tmp_path / "c", "--areas", 40) == 0      # more areas than parts: says how many it made
    assert re.search(r"40 areas asked, \d+ made", capsys.readouterr().out)


def test_toml_round_trip(tmp_path):
    d = {"top": 1, "s": 'a "q" \\ \n\t\x7f\u00b5', "f": 1e-7, "neg": -2.5, "big": 1e22, "t": True, "e": [], "em": {}, "mix": [[1, 2], ["a"]],
         "when": datetime.date(2030, 1, 2), "at": datetime.datetime(2030, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
         "a": {"b c": {"x.y": 1, "in": {"k": "v"}}, "list": [{"n": 1, "sub": {"z": [1.5]}}, {"n": 2}], "\u00e9": 0}, "inf": float("inf")}
    assert tomllib.loads(WO.toml_text(d)) == d


def test_relative_paths_survive_the_move_to_the_order_folder(job):
    tmp, _b, _c, make = job
    (tmp / "ds").mkdir()
    W = make('[docs]\ndatasheets = "ds"\n[enclosure.part.J1.body]\nfile = "m/j.step"\n')
    c = C.load(W + "/orders/left/constraints.toml")
    assert os.path.realpath(c["docs"]["datasheets"]) == os.path.realpath(tmp / "ds") and c["enclosure"]["part"]["J1"]["body"]["file"] == str(tmp / "m/j.step")


# ------------------------------------------------------------------ claim
def test_two_processes_claim_one_order(job):
    tmp, _b, _c, make = job
    W = make()
    code = ("import sys, os, time; sys.path.insert(0, sys.argv[1])\nfrom fluxplace import workorders as WO\n"
            "open(sys.argv[3] + '.up', 'w').close()\nwhile not os.path.exists(sys.argv[4]): time.sleep(0.001)\n"
            "try:\n    WO.claim(sys.argv[2], 'left', os.path.basename(sys.argv[3])); print('got')\nexcept WO.WorkError as e:\n    print(e); sys.exit(1)\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, ROOT, W, str(tmp / w), str(tmp / "go")], stdout=subprocess.PIPE, text=True) for w in ("ann", "bob")]
    import time
    end = time.time() + 20
    while not all((tmp / f"{w}.up").exists() for w in ("ann", "bob")) and time.time() < end:
        time.sleep(0.01)
    (tmp / "go").touch()
    out = [p.communicate(timeout=20)[0].strip() for p in ps]
    assert sorted(p.returncode for p in ps) == [0, 1]
    won = ("ann", "bob")[[p.returncode for p in ps].index(0)]
    assert json.load(open(W + "/orders/left/claim.json"))["by"] == won and any(f"held by {won}" in o for o in out)


def test_claim_next_and_release(job, capsys):
    W = job[3]()
    assert work("claim", W, "--next", "--by", "ann") == 0 and work("claim", W, "--next", "--by", "bob") == 0
    assert WO.state_of(W, "left")["by"] == "ann" and WO.state_of(W, "right")["by"] == "bob"
    assert work("claim", W, "--next", "--by", "cy") == 1 and work("claim", W, "nope", "--by", "cy") == 1 and work("claim", W, "--by", "cy") == 1
    capsys.readouterr()
    assert work("release", W, "left", "--by", "bob") == 1
    assert "held by ann, not by bob" in capsys.readouterr().out
    assert work("release", W, "left", "--by", "bob", "--force") == 0 and work("claim", W, "left", "--by", "bob") == 0
    assert work("claim", job[0], "left", "--by", "bob") == 1 and "no work.json" in capsys.readouterr().out


# ------------------------------------------------------------------ submit
NC_R1 = '(property "Reference" "R1")'


@pytest.mark.parametrize("moves, edit, says", [
    ({"R3": (81, 20, 0)}, None, "part not owned moved: R3 by +1.000, +0.000 mm"),
    ({"J1": (5, 70, 90)}, None, "part not owned moved: J1 by +0.000, +0.000 mm, angle 0 -> 90"),
    ({"R1": (60, 30, 0)}, None, "outside the area: the courtyard of R1"),
    ({"R1": (30, 60.4, 0)}, None, "finish test: new legality issue: R1"),
    ({}, ('"A1"', '"A2"'), "net changed: U1.1 A1 -> A2"),
    ({}, ('(footprint "X" (layer "F.Cu") (at 80 20', '(footprint "Y" (layer "F.Cu") (at 80 20'), "footprint missing or changed: R3 (X)"),
    ({}, ("(size 0.5 0.5)", "(size 0.6 0.5)"), "pad changed: R1.1"),
    ({}, ("(end 100 80)", "(end 101 80)"), "outline changed: "),
    ({}, ("(end 9 1)", "(end 8 1)"), "tracks and vias changed: 1 item(s) added, 1 removed"),
    ({}, ("(segment", '(gr_line (start 2 2) (end 3 3) (layer "F.Cu"))\n(segment'), "copper graphics changed: 1 item(s) added"),
    ({}, ("(segment", '(zone (net "GND") (layer "F.Cu") (polygon (pts (xy 1 1) (xy 5 1) (xy 5 5))))\n(segment'), "zones changed: 1 item(s) added"),
    ({}, ("(segment", g.two("R9", 40, 40, "A1", "GND") + "(segment"), "footprint added or changed: R9 (X)"),
    ({}, (NC_R1, '(property "Reference" "R8")'), "footprint missing: R1"),
])
def test_submit_refuses_with_the_reason(job, capsys, moves, edit, says):
    tmp, base, _c, make = job
    W = make()
    assert work("claim", W, "left", "--by", "ann") == 0
    capsys.readouterr()
    assert work("submit", W, "left", "--by", "ann", "--board", result(base, tmp, moves, edit=edit)) == 1
    out = capsys.readouterr().out
    assert out.startswith("work submit: FAIL - left refused") and says in out
    st = WO.state_of(W, "left")
    assert st["state"] == "refused" and any(says in r for r in st["refused"]["reasons"]) and not os.path.exists(W + "/orders/left/result.kicad_pcb")
    assert work("merge", W, "--partial", "--out", tmp / "m.kicad_pcb") == 1 and not (tmp / "m.kicad_pcb").exists()


def test_submit_refuses_a_side_the_area_does_not_cover(job, capsys):
    tmp, _b, _c, make = job
    parts = lambda side: g.two("R1", 20, 20, "A", "B", court=CT, side=side) + g.two("R2", 30, 20, "A", "B", court=CT)
    src, flipped = g.board(tmp, parts("F"), name="f.kicad_pcb"), g.board(tmp, parts("B"), name="r.kicad_pcb")
    W = make(areas='[work.area.t]\nrect=[0,0,50,80]\nside="F"\n', src=src)
    hits = []
    def fake_flip(path, dst, refs):                          # the synthetic board has no layers pcbnew could flip
        hits.extend(refs)
        shutil.copyfile(flipped, dst)
    from fluxplace import flip as FL
    mp = pytest.MonkeyPatch()
    mp.setattr(FL, "flip_file", fake_flip)
    try:
        assert hand_in(W, "t", flipped) == 1
    finally:
        mp.undo()
    assert hits == ["R1"] and "outside the area: R1 is on side B, the area covers F" in capsys.readouterr().out


def test_submit_holder_and_base_sha(job, capsys):
    tmp, base, cons, make = job
    W, res = make(), result(base, tmp, {"R1": (21, 25, 0)})
    assert work("submit", W, "left", "--by", "ann", "--board", res) == 1 and "is not claimed" in capsys.readouterr().out
    work("claim", W, "left", "--by", "ann")
    assert work("submit", W, "left", "--by", "bob", "--board", res) == 1 and "held by ann, not by bob" in capsys.readouterr().out
    text = open(base).read()
    open(base, "a").write("\n")
    assert work("submit", W, "left", "--by", "ann", "--board", res) == 1 and f"base sha changed: {base}" in capsys.readouterr().out
    open(base, "w").write(text)
    cons.write_text(cons.read_text() + "\n# later\n")
    assert work("submit", W, "left", "--by", "ann", "--board", res) == 1 and f"base sha changed: {cons}" in capsys.readouterr().out


def test_submit_refuses_a_hard_rule_made_worse_and_leaves_shared_ones_to_merge(job, capsys):
    tmp, base, _c, make = job
    near = '[[intent.near]]\nname="{0}"\nrefs=["{1}"]\nto="{2}"\nmax_mm={3}\nhard=true\n'
    W = make(near.format("own", "R1", "U1", 21) + near.format("shared", "R2", "U2", 1))
    rows = {r["name"]: r for r in order(W, "left")["rules"]}
    own, shared = "own: R1 - U1", "shared: R2 - U2"
    assert "shared_with" not in rows[own] and rows[shared]["shared_with"] == ["right"] and own not in {r["name"] for r in order(W, "right")["rules"]}
    assert hand_in(W, "left", result(base, tmp, {"R1": (20, 5, 0)})) == 1
    assert "finish test: hard intent near own" in capsys.readouterr().out
    assert hand_in(W, "left", result(base, tmp, {"R2": (10, 60, 0)})) == 0
    assert "1 rule(s) left to merge" in capsys.readouterr().out


def test_custody_a_script_made_result_stops(job, capsys, monkeypatch):
    tmp, base, _c, make = job
    monkeypatch.setenv("FLUXPLACE_CUSTODY", "1")
    W = make('[flow]\ncustody = "stop"\n')
    assert hand_in(W, "left", result(base, tmp, {"R1": (21, 25, 0)}, name="W0/orders/left/mine.kicad_pcb")) == 3
    assert "changed outside" in capsys.readouterr().out and WO.state_of(W, "left")["state"] == "refused"


# ------------------------------------------------------------------ merge
def test_merge_two_orders(job, capsys):
    tmp, base, _c, make = job
    before, W, out = open(base).read(), make(), str(tmp / "out" / "m.kicad_pcb")
    a = result(base, tmp, {"R1": (17, 35, 90), "U1": (22, 41, 0)}, "a.kicad_pcb")
    assert hand_in(W, "left", a) == 0
    capsys.readouterr()
    assert work("merge", W, "--out", out) == 1 and "right: open" in capsys.readouterr().out and not os.path.exists(out)
    assert hand_in(W, "right", result(base, tmp, {"R3": (76, 35, 0)}, "b.kicad_pcb"), "bob") == 0
    os.remove(a)                                              # the accepted copy counts, not the file handed in
    assert work("merge", W, "--out", out) == 0
    assert (pos(out, "R1"), pos(out, "U1"), pos(out, "R3"), pos(out, "R4")) == ((17, 35, 90), (22, 41, 0), (76, 35, 0), (70, 60, 0))
    assert open(base).read() == before and os.path.exists(tmp / "out" / "m.kicad_pro") and not RD.load(out)["parts"]["R4"]["locked"]
    capsys.readouterr()
    assert work("status", W) == 0 and capsys.readouterr().out.startswith("work status: 2 merged; 0 open question(s)")
    assert work("claim", W, "left", "--by", "cy") == 1 and "is merged" in capsys.readouterr().out
    assert work("merge", W, "--out", base) == 1 and "never written" in capsys.readouterr().out
    assert work("merge", W, "--out", W + "/orders/left/board.kicad_pcb") == 1 and "inside an order folder" in capsys.readouterr().out


def test_partial_merge_then_the_rest(job, capsys):
    tmp, base, _c, make = job
    W, out = make(), str(tmp / "m.kicad_pcb")
    assert hand_in(W, "left", result(base, tmp, {"R1": (17, 35, 0)})) == 0
    assert work("merge", W, "--partial", "--out", out) == 0
    assert "left at the base: right" in capsys.readouterr().out and pos(out, "R1")[:2] == (17, 35) and pos(out, "R3")[:2] == (80, 20)
    assert hand_in(W, "right", result(base, tmp, {"R3": (76, 35, 0)})) == 0 and work("merge", W, "--out", out) == 0
    assert pos(out, "R1")[:2] == (17, 35) and pos(out, "R3")[:2] == (76, 35)


def test_merge_names_the_orders_that_collide(job, capsys):
    """two areas over one another on two sides: a through-hole part of one lands on the parts of the other, each alone is clean"""
    tmp, _b, _c, make = job
    tht = lambda x: g.fp("J2", x, 20, [g.pad("1", 0, 0, "P", 1.6, 1.6, typ="thru_hole").replace('(layers "F.Cu")', '(drill 0.9) (layers "F.Cu" "B.Cu")')], court=(-1, -1, 1, 1))
    small = lambda x: g.two("R2", x, 20, "A", "B", court=CT, side="B")
    src = g.board(tmp, tht(10) + small(30), name="s.kicad_pcb")
    W = make(areas='[work.area.t]\nrect=[0,0,50,80]\nside="F"\n[work.area.u]\nrect=[0,0,50,80]\nside="B"\n', src=src)
    assert hand_in(W, "t", g.board(tmp, tht(20) + small(30), name="a.kicad_pcb")) == 0
    assert hand_in(W, "u", g.board(tmp, tht(10) + small(20.4), name="b.kicad_pcb")) == 0
    capsys.readouterr()
    assert work("merge", W, "--out", tmp / "m.kicad_pcb") == 1
    out = capsys.readouterr().out
    assert "orders t and u collide" in out and "J2 (t)" in out and "R2 (u)" in out and not (tmp / "m.kicad_pcb").exists()


def test_merge_refuses_a_shared_hard_rule_broken_by_both(job, capsys):
    tmp, base, _c, make = job
    W = make('[[intent.near]]\nname="across"\nrefs=["R2"]\nto="R4"\nmax_mm=41\nhard=true\n')
    assert hand_in(W, "left", result(base, tmp, {"R2": (10, 60, 0)}, "a.kicad_pcb")) == 0
    assert hand_in(W, "right", result(base, tmp, {"R4": (90, 60, 0)}, "b.kicad_pcb")) == 0
    capsys.readouterr()
    assert work("merge", W, "--out", tmp / "m.kicad_pcb") == 1
    out = capsys.readouterr().out
    assert "hard intent not met: 0 on the base, 1 now" in out and "near across" in out and "left, right" in out


def test_a_refused_retry_keeps_the_accepted_result(job, capsys):
    tmp, base, _c, make = job
    W = make()
    assert hand_in(W, "left", result(base, tmp, {"R1": (17, 35, 0)})) == 0
    assert work("submit", W, "left", "--by", "ann", "--board", result(base, tmp, {"R1": (60, 30, 0)})) == 1
    capsys.readouterr()
    work("status", W)
    assert "left: submitted, ann, 3 part(s)" in (o := capsys.readouterr().out) and "last try refused: outside the area" in o
    open(W + "/orders/left/result.kicad_pcb", "a").write("\n")
    assert work("merge", W, "--partial", "--out", tmp / "m.kicad_pcb") == 1 and "not the board that was accepted" in capsys.readouterr().out


# ------------------------------------------------------------------ status
def test_status_combines_the_questions(job, capsys):
    W = job[3]()
    q = lambda i: {"id": i, "topic": "t", "found": f"found {i}", "options": [{"choice": "a"}, {"choice": "b"}]}
    for n, ids in (("left", ["one", "two"]), ("right", ["one", "done"])):
        json.dump({"board": "x", "command": "floorplan", "questions": [q(i) for i in ids]}, open(f"{W}/orders/{n}/2-clusters.questions.json", "w"))
    json.dump({"answers": {"done": "a"}}, open(f"{W}/orders/right/2-clusters.fluxmap.json", "w"))
    files = sorted(os.listdir(W + "/orders/left"))
    assert work("status", W) == 0
    out = capsys.readouterr().out
    assert "2 open; 2 open question(s)" in out and out.count("? one [left, right] found one (a | b)") == 1 and "? two [left]" in out and "done" not in out
    assert sorted(os.listdir(W + "/orders/left")) == files
