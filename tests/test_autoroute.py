"""autoroute: off by default, first on the ladder when enabled, clean boards by KiCad's own rule check, one test per rule learned."""
import collections
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import autoroute as AR, closeexec as CX, gaps as GP, power as PW

pcbnew = pytest.importorskip("pcbnew")
needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")
EIGHT = ["F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu", "B.Cu"]
SUPPLIES = ("VA", "VB", "VC")


def cons(planes=(), **kw):
    # the limit is a guard only: the engine ends by its rounds, so a busy machine changes how long a test takes, never what it finds.
    # One thread: with more the same input and seed give another board every time, and one green run would prove little
    c = {"flow": {"autoroute": dict({"enable": True, "threads": 1, "seconds": 900, "seed": 1}, **kw)}}
    if planes:
        c["preroute"] = {"plane_layers": list(planes), "signal_layers": [n for n in EIGHT if n not in planes]}
        c["power"] = {n: {"pour": True, "max_current_ma": 500} for n in SUPPLIES}
    return c


def edge(x1, y1):
    pts = [(0, 0), (x1, 0), (x1, y1), (0, y1)]
    return "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
                   for a, b in zip(pts, pts[1:] + pts[:1]))


def make(tmp_path, body, size, layers=8):
    p = PG.board(tmp_path, body, edge=edge(*size))
    names = EIGHT if layers == 8 else ["F.Cu", "B.Cu"]
    ids = {"F.Cu": 0, "B.Cu": 2, **{f"In{i}.Cu": 2 + 2 * i for i in range(1, 7)}}
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    open(p, "w").write(t.replace(old, "(layers " + " ".join(f'({ids[n]} "{n}" signal)' for n in names) + ' (25 "Edge.Cuts" user))', 1))
    return p


FINE = {"track_width": 0.13, "clearance": 0.13, "via_diameter": 0.45, "via_drill": 0.2}


def rules(board, others=(), **kw):
    """Write the net class of a dense board into the project file beside it; `others`: further classes, each with the `pattern`
    of the nets that belong to it."""
    cls = dict(FINE, name="Default", diff_pair_gap=0.25, diff_pair_width=0.2, **kw)
    more = [dict(cls, **{k: v for k, v in o.items() if k != "pattern"}) for o in others]
    belong = [{"netclass": o["name"], "pattern": o["pattern"]} for o in others]
    least = {"min_clearance": 0.13, "min_track_width": 0.13, "min_via_diameter": 0.45, "min_through_hole_diameter": 0.2,
             "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.5, "min_via_annular_width": 0.125}
    with open(board[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        json.dump({"board": {"design_settings": {"rules": least}}, "net_settings": {"classes": [cls] + more, "netclass_patterns": belong}}, f)
    return board


def crossing(tmp_path):
    """A and B lie crosswise on two layers: one has to go round or through the back."""
    return make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + PG.two("R3", 10, 5, "A", "B"), (14, 10), layers=2)


def supplies(tmp_path, seed=1, nx=5, ny=4, more=""):
    """Parts in a grid, every one on ground and one or two of three supplies that are mixed over the whole board, with signals to the
    neighbours: the supplies have to pass each other on two inner planes while the signal vias cut holes into them."""
    rnd = random.Random(seed)
    nets = [[] for _ in range(nx * ny)]
    for i in range(nx * ny):
        a, b = rnd.sample(SUPPLIES, 2)
        nets[i] += ["GND", a, "GND", b]
        for j in [i + 1] * (i % nx < nx - 1) + [i + nx] * (i < nx * (ny - 1)) + [(i + 7) % (nx * ny)]:
            for k in range(2):
                nets[i].append(f"S{i}_{j}_{k}")
                nets[j].append(f"S{i}_{j}_{k}")
    body = ""
    for i, v in enumerate(nets):
        rnd.shuffle(v)
        body += PG.ic(f"U{i}", 5 + 8 * (i % nx), 5 + 8 * (i // nx), v, pitch=0.5)
    return rules(make(tmp_path, body + more, (8 * nx + 2, 8 * ny + 2)))


def run(board, tmp_path, c):
    out = str(tmp_path / "out.kicad_pcb")
    log = []
    return AR.repair(board, out, c, str(tmp_path), log=log.append), out, log


# {type: reason}: what KiCad reports that the copper laid here cannot cause. Every other type counts, errors and warnings alike.
# Empty: no fixture of this file needs an exception, and a new entry needs its reason.
NOT_ROUTING = {}


def violations(path):
    """KiCad's verdict on the laid board: {type: count} of everything it reports, errors and warnings, and the open connections."""
    rep = path + ".json"
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-error", "--severity-warning", "--output", rep, path],
                   check=True, capture_output=True)
    d = json.load(open(rep))
    n = {}
    for v in d["violations"]:
        if v["type"] not in NOT_ROUTING:
            n[v["type"]] = n.get(v["type"], 0) + 1
    return n, len(d["unconnected_items"])


def test_a_first_build_works_in_a_folder_of_its_own(tmp_path, monkeypatch):
    """The compiler wrote to NAME.PROCESS beside the cached binary, and it names its object files after its output: two first builds
    at once with one process number (two containers, one cache) wrote into each other's files. A compiler that only notes where it
    is told to write shows the folder; the name also carries the processor the binary is made for."""
    tools, cache = tmp_path / "tools", tmp_path / "cache"
    tools.mkdir()
    fake = tools / "rustc"
    fake.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\nd=$(dirname "$2")\necho "$d" >> "%s"\nls "$d" >> "%s"\necho built > "$2"\n'
                    % (tmp_path / "where", tmp_path / "where"))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    exe = AR.binary(str(cache))
    where = (tmp_path / "where").read_text().split("\n")
    assert os.path.dirname(where[0]) == str(cache) and where[1:] == [""], where                 # a new, empty folder inside the cache
    assert os.listdir(cache) == [os.path.basename(exe)] and open(exe).read() == "built\n"       # and nothing of it is left
    assert re.fullmatch(r"autoroute-[0-9a-f]{12}-" + AR._cpu(), os.path.basename(exe))
    assert AR.binary(str(cache)) == exe and (tmp_path / "where").read_text().split("\n") == where  # found again, not built again


def test_off_without_the_constraint(tmp_path):
    r, out, _ = run(crossing(tmp_path), tmp_path, {})
    assert r == {"status": "off"} and not os.path.exists(out)


def test_first_on_the_ladder_only_when_enabled():
    assert "autoroute" in GP.RUNGS and GP.LEVEL["autoroute"] == "L1" and "autoroute" in GP.WHOLE_BOARD
    assert "autoroute" not in GP.dispatch("open-free", {})
    both = dict(cons()["flow"], negotiate={"enable": True})
    assert GP.dispatch("open-free", {"flow": both})[:2] == ["autoroute", "negotiate"]
    assert "autoroute" not in GP.dispatch("clearance", cons())


def test_one_try_per_round_before_any_net_by_net_rung():
    units = [{"key": "a", "kind": "open-free", "prio": (0, 0), "rungs": ["autoroute", "krt"]}, {"key": "b", "kind": "open-gap", "prio": (0, 1), "rungs": ["autoroute", "patch"]}]
    u, rung = CX.next_task(units, set(), {})
    assert rung == "autoroute"
    u, rung = CX.next_task(units, {(u["key"], rung)}, {})
    assert rung != "autoroute"


@needs_rust
@needs_cli
def test_crossing_nets_on_two_layers(tmp_path):
    r, out, _ = run(crossing(tmp_path), tmp_path, cons())
    assert r["status"] == "ran"
    assert violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_mixed_supplies_on_planes_pass_the_kicad_check(tmp_path):
    r, out, _ = run(supplies(tmp_path), tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
    assert r["status"] == "ran" and r["open"] == 0 and r["sealed"] == 0
    assert violations(out) == ({}, 0)


@needs_rust
def test_every_start_ends_clean(tmp_path):
    """Rules behind it: an area never grows into the room beside a foreign corridor (the corridor would step back and cut itself), and
    the search for cut-off pins and the final check use one definition of `joined`."""
    b = supplies(tmp_path, seed=2, nx=6, ny=5)
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    txt = str(tmp_path / "in.txt")
    AR.export(b, txt, c)
    for seed in (1, 2, 3, 4):
        s = AR.solve(txt, str(tmp_path / "s.sol"), dict(c["flow"]["autoroute"], seed=seed))
        assert (s["conflicts"], s["rule_errors"], s["sealed"], s["open"]) == (0, 0, 0, 0), (seed, s)


@needs_rust
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_a_third_net_does_not_hide_an_overlap(tmp_path, seed):
    """Three nets on one spot: the sum of ids of two equals twice the third; every unit is counted each pass."""
    b = supplies(tmp_path, 1, 5, 4)
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"), seed=seed)
    r, _, _ = run(b, tmp_path, c)
    assert r["status"] == "ran" and r["rule_errors"] == 0, r


@needs_rust
@needs_cli
def test_pins_between_the_grid_points_get_a_finer_grid(tmp_path):
    """0.3 mm pads in 0.5 mm steps with 0.25 mm track and 0.2 mm gap: only a track through the pad's middle fits, and the middles
    lie between the points of a 0.1 mm grid. (With a 0.2 mm track the next point beside the middle fits exactly, and is taken.)"""
    nets = [f"N{i}" for i in range(8)]
    b = rules(make(tmp_path, PG.ic("U1", 5, 5, nets) + PG.ic("U2", 15, 5, nets), (20, 10), layers=2), track_width=0.25, clearance=0.2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["blind"] == 0 and r["grid_mm"] == 0.05
    assert violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_what_cannot_be_joined_is_reported_and_adds_no_rule_error(tmp_path):
    """Both layers closed by a wall of locked copper."""
    wall = "".join(f'(segment (start 6 0.8) (end 6 9.2) (width 0.3) (locked yes) (layer "{n}") (net "W"))\n' for n in ("F.Cu", "B.Cu"))
    b = make(tmp_path, PG.two("R1", 3, 5, "A", "B") + PG.two("R2", 10, 5, "A", "B") + wall, (14, 10), layers=2)
    before = violations(b)[0]                 # the wall of the fixture: two tracks that end nowhere, and nothing else
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "partial" and r["sealed"] == 2
    bad, opens = violations(out)
    assert bad == before == {"track_dangling": 2} and opens >= 2


def lines(board, tmp_path, c, word):
    txt = str(tmp_path / "x.txt")
    r = AR.export(board, txt, c)
    assert "refuse" not in r, r
    return r, [ln.split() for ln in open(txt) if ln.startswith(word + " ")]


@needs_rust
@needs_cli
def test_two_nets_whose_names_differ_by_a_blank_only_stay_two_nets(tmp_path):
    """The engine reads a net by one word: "A B" and "A_B" became the same word and were laid as one net."""
    assert AR.words(["A B", "A_B", "A_B~", "-", "X"]) == {"A_B": "A_B", "A_B~": "A_B~", "X": "X", "-": "-~", "A B": "A_B~~"}
    b = make(tmp_path, PG.two("R1", 3, 2, "A B", "A_B") + PG.two("R2", 3, 8, "A_B", "A B") + PG.two("R3", 10, 5, "A B", "A_B"), (14, 10), layers=2)
    _, rows = lines(b, tmp_path, cons(), "NET")
    assert [w[1] for w in rows] == ["A_B~", "A_B"]
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    laid = {t.GetNetname() for t in pcbnew.LoadBoard(out).GetTracks()}
    assert laid == {"A B", "A_B"}


TEAR = ('(zone (net "A") (layer "F.Cu") (name "$teardrop_padvia$") (hatch full 0.1) (priority 30000) (attr (teardrop (type padvia)))'
        ' (connect_pads yes (clearance 0)) (min_thickness 0.0254) (filled_areas_thickness no) (fill yes (thermal_gap 0.5)'
        ' (thermal_bridge_width 0.5) (island_removal_mode 1) (island_area_min 10))'
        ' (polygon (pts (xy 2.25 3.1) (xy 2.75 3.1) (xy 2.6 3.8) (xy 2.4 3.8))))\n')


@needs_rust
@needs_cli
def test_a_teardrop_is_copper_of_its_locked_track_and_no_area_to_lay_again(tmp_path):
    """It was counted as a copper area: a board with one was refused (no plane layer) or lost it. It stays with its track, the
    others keep their clearance to it, and a teardrop whose track is laid again goes with that track."""
    seg = '(segment (start 2.5 3) (end 2.5 6) (width 0.2) (locked yes) (layer "F.Cu") (net "A"))\n'
    gone = re.sub(r"xy 2\.", "xy 3.", TEAR.replace('"A"', '"B"'))                # the same one mm to the right, at the pad of B
    parts = PG.two("R1", 3, 3, "A", "B") + PG.two("R2", 10, 3, "B", "A") + PG.two("R3", 3, 6, "A", "B")
    b = make(tmp_path, parts + seg + TEAR + gone, (14, 10), layers=2)
    assert sum(z.IsTeardropArea() for z in pcbnew.LoadBoard(b).Zones()) == 2
    _, rows = lines(b, tmp_path, cons(), "PAD")
    assert sum(w[1] == "@lock" and w[3] == "A" for w in rows) == 2 and not any(w[1] == "@lock" and w[3] == "B" for w in rows)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    assert [z.GetNetname() for z in pcbnew.LoadBoard(out).Zones() if z.IsTeardropArea()] == ["A"]


@needs_rust
@needs_cli
def test_a_track_fits_where_fixed_copper_leaves_exactly_its_width_and_its_two_clearances(tmp_path):
    """Fixed copper kept the others half a grid diagonal further off than two tracks of the engine keep each other: a net taken out
    of a clean board found its own way shut. Here the only way lies between two locked tracks and is exactly that wide."""
    one = lambda ref, x, y, net: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.2, 0.2)])                               # noqa: E731
    wall = lambda y, net: f'(segment (start 3 {y}) (end 13 {y}) (width 0.2) (locked yes) (layer "F.Cu") (net "{net}"))\n'  # noqa: E731
    ends = one("R1", 3, 5.0, "A") + one("R2", 13, 5.0, "A") + one("R3", 3, 5.8, "B") + one("R4", 13, 5.8, "B")
    b = make(tmp_path, ends + one("R5", 5, 5.4, "M") + one("R6", 11, 5.4, "M") + wall(5.0, "A") + wall(5.8, "B"), (16, 10), layers=2)
    _, rows = lines(b, tmp_path, cons(), "NET")
    assert [(float(w[3]), float(w[4])) for w in rows if w[1] == "M"] == [(0.2, 0.2)]
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    way = [t for t in pcbnew.LoadBoard(out).GetTracks() if t.GetNetname() == "M"]
    assert way and all(t.GetStart().y == t.GetEnd().y == pcbnew.FromMM(5.4) for t in way)


def test_every_net_gets_the_via_of_its_own_class(tmp_path):
    """The board had one via: the Default class's, for every net. A net whose class asks for a larger via and drill got the small
    one. Here three nets must pass under a locked track side by side, one of them of a class with a larger via. The track reaches from
    edge to edge: around the end of a shorter one there is a way without vias, and the router takes it."""
    one = lambda ref, x, y, net: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.2, 0.2)])                               # noqa: E731
    bare = lambda ref, x, net: one(ref, x, 5, net).replace(f'"Reference" "{ref}"', f'"Reference" "{ref}" (at 0 0) (layer "F.Fab")')   # noqa: E731
    wall = '(segment (start 0.9 5) (end 15.1 5) (width 0.2) (locked yes) (layer "F.Cu") (net "L"))\n'
    parts = bare("R1", 0.9, "L") + bare("R2", 15.1, "L")
    for i, (net, x) in enumerate((("P", 7.0), ("S", 8.0), ("T", 9.0))):
        parts += one(f"R{2 * i + 3}", x, 3.5, net) + one(f"R{2 * i + 4}", x, 6.5, net)
    b = rules(make(tmp_path, parts + wall, (16, 10), layers=2), track_width=0.2, clearance=0.2, via_diameter=0.6, via_drill=0.3,
              others=[{"name": "Power", "pattern": "P", "via_diameter": 1.0, "via_drill": 0.5}])
    _, rows = lines(b, tmp_path, cons(), "NET")
    assert {w[1]: w[9:] for w in rows} == {"L": [], "P": ["1.0000", "0.5000"], "S": [], "T": []}
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    vias = {}
    for t in pcbnew.LoadBoard(out).GetTracks():
        if t.Type() == pcbnew.PCB_VIA_T:
            vias.setdefault(t.GetNetname(), set()).add((pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)), pcbnew.ToMM(t.GetDrill())))
    assert vias == {"P": {(1.0, 0.5)}, "S": {(0.6, 0.3)}, "T": {(0.6, 0.3)}}


def window(ref, x, y, net, margin=0.6):
    """A part with one pad on the front whose window in the solder mask reaches far beyond its copper; its name is not printed."""
    pad = f'(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (solder_mask_margin {margin})' + (f' (net "{net}"))' if net else ")")
    return PG.fp(ref, x, y, [pad]).replace(f'"Reference" "{ref}"', f'"Reference" "{ref}" (at 0 0) (layer "F.Fab")')


@needs_rust
@needs_cli
def test_a_window_in_the_mask_is_shut_for_the_tracks_and_vias_of_other_nets(tmp_path):
    """The engine knew copper only. A track that kept its clearance to a pad but ran through the pad's wide window in the solder
    mask lay bare beside it: KiCad calls that a bridge, and so it does two nets under one drawn window. Here the straight way of
    four nets runs through a window: of a pad of another net, of a pad without a net, and two through a drawn one."""
    one = lambda ref, x, y, net: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.2, 0.2)])                               # noqa: E731
    body = window("X1", 8, 5, "A") + one("R1", 8, 2, "A") + window("X2", 8, 10, "")
    body += '(gr_rect (start 7 14) (end 9 17) (stroke (width 0.1) (type solid)) (fill yes) (layer "F.Mask"))\n'
    for i, (net, y) in enumerate((("C", 5.9), ("D", 10.9), ("E", 15.0), ("F", 16.0))):
        body += one(f"R{2 * i + 2}", 4, y, net) + one(f"R{2 * i + 3}", 12, y, net)
    # a footprint that allows bridges in its mask is left alone
    body += window("X3", 20, 5, "A").replace('(layer "F.Cu")', '(layer "F.Cu") (attr smd allow_soldermask_bridges)', 1)
    b = rules(make(tmp_path, body, (24, 20), layers=2), track_width=0.2, clearance=0.2)
    _, rows = lines(b, tmp_path, cons(), "OPEN")
    assert sorted(w[1:3] for w in rows) == [["*", "1"], ["-", "1"], ["A", "1"]]
    # a window that is cut again round the finished copper stands in nobody's way before
    _, rows = lines(b, tmp_path, dict(cons(), thermal={"T": {"rect": [7, 14, 9, 17], "side": "F", "mask_open": True}}), "OPEN")
    assert sorted(w[1:3] for w in rows) == [["-", "1"], ["A", "1"]]
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)


@needs_rust
@needs_cli
@pytest.mark.parametrize("margin", [0.6, 0.202])                # by far, and by a hair more than the clearance
def test_no_area_is_filled_in_the_mask_window_of_a_pad_of_another_net(tmp_path, margin):
    """Ground on the front was filled up to the clearance of every pad, also where the pad's window in the mask reaches further:
    bare ground beside a bare pad, a bridge for KiCad. One pad without a net and one of a net that is laid as tracks."""
    body = window("X1", 8, 8, "", margin) + window("X2", 8, 4, "A", margin)
    body += PG.fp("J2", 12, 8, [PIN.format(i + 1, 2.54 * i, 0, "GND") for i in range(4)])
    b = rules(make(tmp_path, body + PG.two("R1", 5, 13, "A", "B") + PG.two("R2", 19, 13, "B", "A"), (24, 16)))
    r, out, _ = run(b, tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    bd = pcbnew.LoadBoard(out)
    assert any(not z.GetIsRuleArea() and z.GetLayerName() == "F.Cu" and z.GetFilledPolysList(pcbnew.F_Cu).OutlineCount() for z in bd.Zones())
    rings = [z for z in bd.Zones() if z.GetIsRuleArea()]
    assert len(rings) == 2 and all(z.GetZoneName() == AR.NOFILL and z.GetLayerName() == "F.Cu" for z in rings)


def test_the_same_board_gives_the_same_input_whatever_the_order_in_its_file(tmp_path):
    """The rows followed the order in which KiCad hands out parts and tracks, which a mere save can change; the engine's result
    follows the order of its rows. Two files of one board, the items of the second written backwards."""
    items = [PG.two(f"R{i}", 4 + 3 * (i % 4), 5 + 4 * (i // 4), f"N{i % 3}", f"N{(i + 1) % 3}") for i in range(8)]
    items += [f'(segment (start 2 {y}) (end 14 {y}) (width 0.2) (locked yes) (layer "F.Cu") (net "N{k}"))\n' for k, y in enumerate((2, 14))]
    texts = []
    for k, order in enumerate((items, items[::-1])):
        (tmp_path / str(k)).mkdir()
        _, rows = lines(rules(make(tmp_path / str(k), "".join(order), (16, 16), layers=2)), tmp_path / str(k), cons(), "PAD")
        texts.append(open(tmp_path / str(k) / "x.txt").read())
    assert len(rows) == 18 and texts[0] == texts[1]


def test_a_slanted_track_keeps_its_distance_from_a_via_in_its_middle_too(tmp_path):
    """Via 0.5, track 0.2, clearance 0.15: the centres must be 0.5 mm apart. Two nodes one slanted step apart can both be 0.5 mm
    from the via while the middle of the piece between them is at 0.495: KiCad measured 0.145 mm at nearly every via. Twelve nets
    that cross each other on two layers, so each one changes layer."""
    n = 12
    top = PG.fp("U1", 15, 7, [PG.pad(str(i), 0.65 * i - 11, -3, f"N{i}", 0.3, 1.2) for i in range(n)])
    side = PG.fp("U2", 22, 12, [PG.pad(str(i), 4, 0.65 * ((7 * i + 3) % n) - 4, f"N{i}", 1.2, 0.3) for i in range(n)])
    b = rules(make(tmp_path, top + side, (30, 30), layers=2), track_width=0.2, clearance=0.15, via_diameter=0.5, via_drill=0.25)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and r["vias"] >= n, r
    assert violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_an_area_on_a_signal_layer_stays_and_is_filled_round_the_new_tracks(tmp_path):
    zone = '(zone (net "A") (layer "B.Cu") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 13 1) (xy 13 9) (xy 1 9))))\n'
    b = make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + PG.two("R3", 10, 5, "A", "B") + zone, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["areas_kept"] == ["A"] and open(out).read().count("(zone") == 1 and violations(out)[1] == 0


def test_a_supply_with_several_lines_counts_once():
    """One line for each part it feeds: accepting VA took two off a count of nets, and VB, just as short, was gone from the result."""
    line = "width {} 5.0 A: needs 2.40 mm, reaches 0.80 mm as a track: SHORT"
    r = {"width_short": 2, "notes": [line.format("VA"), line.format("VA"), line.format("VB_X")], "renamed": {"VB_X": "VB X"}}
    ok = lambda *n: {"flow": {"autoroute": {"supplies_short_ok": list(n)}}}                                         # noqa: E731
    assert [AR.supplies_short(r, c) for c in ({}, ok("VA"), ok("VB X"), ok("VA", "VB X"), ok("V"))] == [2, 1, 1, 0, 2]
    assert AR.supplies_short({"width_short": 3, "notes": []}, ok("VA")) == 3


@needs_rust
@needs_cli
def test_a_net_given_up_after_the_search_counts_as_open(tmp_path, monkeypatch, capsys):
    """The engine counts what it could not lay. A net taken off the board afterwards, for a conflict, was in no count: the result read
    "open 0" on a board with open connections."""
    monkeypatch.setattr(AR, "give_up", lambda notes: ["A"])
    b, out = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb")
    assert AR.command(b, out, cons()) == 1
    rec, last = json.load(open(tmp_path / "one.route.json"))["engine"], capsys.readouterr().out.strip().splitlines()[-1]
    n = violations(out)[1]
    assert n > 0 and rec["given_up"] == ["A"] and rec["open"] == n and rec["status"] == "partial" and f"{n} connections are open" in last, (n, rec, last)


@needs_rust
def test_a_net_given_up_counts_as_open_when_no_board_is_written_either(tmp_path, monkeypatch, capsys):
    """KiCad finds a new error on the board without the net: the board is taken back, and the record is all there is to read."""
    from fluxplace import drcguard as DG
    monkeypatch.setattr(AR, "give_up", lambda notes: ["A"])
    monkeypatch.setattr(DG, "new_keys", lambda had, got: {("clearance", "a new error"): 1})
    b, out = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb")
    assert AR.command(b, out, cons()) == 1 and not os.path.exists(out)
    rec, last = json.load(open(tmp_path / "one.route.json"))["engine"], capsys.readouterr().out.strip().splitlines()[-1]
    n = int(rec["open"])
    assert rec["status"] == "not clean" and rec["given_up"] == ["A"] and n > 0 and f"{n} connections are open" in last and "no board written" in last, (rec, last)


@needs_rust
def test_a_missing_file_to_go_on_from_is_said_before_the_older_result_goes(tmp_path, capsys):
    b, out = rules(crossing(tmp_path)), tmp_path / "one.kicad_pcb"
    out.write_text("the older result")
    for key in ("resume", "start"):
        assert AR.command(b, str(out), cons(**{key: str(tmp_path / "gone.sol")})) == 1
        assert "there is no such file" in capsys.readouterr().out and out.read_text() == "the older result"
    r = AR.repair(b, str(out), cons(resume=str(tmp_path / "gone.sol")), str(tmp_path))
    assert r["status"] == "not applicable" and "there is no file" in r["why"]


@needs_rust
def test_the_vias_that_stitch_drawn_areas_stay_but_for_those_in_the_way(tmp_path):
    """Ground is drawn on both sides of a two-layer board and stitched. The areas stay, so the stitching stays too; one via stands
    between the two pads of B and gives way, and a via at the end of a ground track goes with its track."""
    zone = "".join(f'(zone (net "GND") (layer "{s}") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 19 1) (xy 19 11) (xy 1 11))))\n' for s in ("F.Cu", "B.Cu"))
    body = PG.two("R1", 5, 6, "GND", "B") + PG.two("R2", 15, 6, "B", "GND") + zone
    at = [(3, 3), (10, 3), (17, 3), (3, 9), (10, 9), (17, 9), (10, 6)]
    body += "".join(f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))\n' for x, y in at + [(7, 10)])
    body += '(segment (start 7 10) (end 8 10) (width 0.2) (layer "F.Cu") (net "GND"))\n'
    r, out, _ = run(make(tmp_path, body, (20, 12), layers=2), tmp_path, cons())
    import pcbnew
    have = {(round(pcbnew.ToMM(v.GetPosition().x), 3), round(pcbnew.ToMM(v.GetPosition().y), 3)) for v in pcbnew.LoadBoard(out).GetTracks() if v.GetClass() == "PCB_VIA"}
    assert r["status"] == "ran" and r["stitches"] == 6 and set(at[:6]) <= have and not {(10, 6), (7, 10)} & have, (r, have)
    assert violations(out) == ({}, 0)


def test_areas_on_a_plane_layer_that_would_be_lost_are_refused(tmp_path):
    zone = '(zone (net "A") (layer "In1.Cu") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 13 1) (xy 13 9) (xy 1 9))))\n'
    b = make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + zone, (14, 10))
    r, out, _ = run(b, tmp_path, dict(cons(), preroute={"plane_layers": ["In1.Cu"]}))
    assert r["status"] == "not applicable" and "plane layer" in r["why"] and not os.path.exists(out)


@needs_rust
@needs_cli
def test_a_board_with_a_supply_too_thin_for_its_current_is_not_clean(tmp_path, capsys, monkeypatch):
    """Every connection made and no error in KiCad's check: "clean", with dozens of supplies far below their width further up in the
    log. Only what `supplies_short_ok` names may stay so."""
    b, out, lay = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb"), AR.repair

    def short(*a, **k):
        r = lay(*a, **k)
        r["notes"] = list(r.get("notes") or []) + ["width VA 5.0 A: needs 2.40 mm, reaches 0.80 mm as a track: SHORT",
                                                   "width VB 2.0 A: not measured, fewer than two parts carry it: counts as SHORT"]
        return dict(r, width_short=2, width_unmeasured=1)
    monkeypatch.setattr(AR, "repair", short)
    for may, left in ((None, 2), (["VA"], 1), (["V"], 2), (["VA", "VB"], 0)):
        code = AR.command(b, out, cons(**({"supplies_short_ok": may} if may else {})))
        last = capsys.readouterr().out.strip().splitlines()[-1]
        assert code == (1 if left else 0) and json.load(open(tmp_path / "one.route.json"))["supplies_short"] == left, last
        assert (f"NOT clean, {left} supplies are too narrow" in last) if left else "clean by KiCad's check" in last, last


@needs_rust
@needs_cli
def test_a_routed_board_is_changed_only_for_the_better(tmp_path, capsys):
    b, one, two = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    assert AR.command(b, one, cons()) == 0 and "the board was routed" not in capsys.readouterr().out
    assert AR.command(one, two, cons()) == 0                           # as good as it gets already
    rec = json.load(open(tmp_path / "two.route.json"))
    assert rec["taken"] == "old" and "the old routing stays" in capsys.readouterr().out and open(two).read() == open(one).read()
    assert rec["routed"] == str(tmp_path / "two.routed.kicad_pcb") and "(segment" in open(rec["routed"]).read()      # and the new one is kept beside it
    # a detour in the way of net A: the engine does better
    t = open(one).read()
    x, y = re.search(r'\(segment\s*\(start ([\d.]+) ([\d.]+)\)', t).groups()
    net = re.search(r'\(segment.*?\(net "([^"]+)"\)', t, re.S).group(1)
    loop = "".join(f'(segment (start {a} {p}) (end {c} {q}) (width 0.2) (layer "F.Cu") (net "{net}"))\n'
                   for a, p, c, q in ((x, y, float(x) + 0.3, y), (float(x) + 0.3, y, x, float(y) + 0.3), (x, float(y) + 0.3, x, y))) * 6
    open(one, "w").write(t.rstrip()[:-1] + loop + ")\n")
    os.remove(two)
    AR.command(one, two, cons())
    rec = json.load(open(tmp_path / "two.route.json"))
    assert rec["taken"] == "new" and AR.effort(rec["now"]) < AR.effort(rec["was"])


def test_a_start_with_its_fan_out_only_does_not_win_against_a_routing():
    """One new kind of error took all made connections back: the start had copper (the vias of a fan-out) and counted as a routed board."""
    opens = lambda n: [{"type": "unconnected_items"}] * n                                               # noqa: E731
    bridge = {"type": "solder_mask_bridge", "severity": "error", "items": [{"uuid": "a", "description": "Pad 1 [A] of R1 on F.Cu"}, {"uuid": "b", "description": "Via [B]"}]}
    was = {"mm": 1, "vias": 0, "corners": 0, "short": 0}
    assert AR.no_better("old", "new", was, {"unconnected_items": opens(400)}, {"unconnected_items": opens(40), "violations": [bridge]}) == ""
    assert "solder_mask_bridge" in AR.no_better("old", "new", was, {"unconnected_items": opens(50)}, {"unconnected_items": opens(40), "violations": [bridge]})


def test_hard_locked_nets_keep_their_copper(tmp_path):
    """An RF net is laid by its own step; the engine works around the copper, locked or not."""
    seg = '(segment (start 2.5 5) (end 9.5 5) (width 0.35) (layer "F.Cu") (net "ANT"))\n'
    b = make(tmp_path, PG.two("R1", 3, 5, "ANT", "B") + PG.two("R2", 10, 5, "ANT", "B") + PG.two("R3", 6, 8, "B", "C") + seg, (14, 10), layers=2)
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"]}), "NET")
    assert r["kept"] == ["ANT"] and "ANT" not in [w[1] for w in rows]
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"]}), "PAD")
    assert sum(w[1] == "@lock" for w in rows) == 1 and all(w[3] != "ANT" for w in rows)


def test_an_rf_net_without_copper_carries_its_layers_and_its_via_limit(tmp_path):
    """Laid by the engine it was a plain net at class width: any layer, any number of vias."""
    b = make(tmp_path, PG.two("R1", 3, 5, "ANT", "B") + PG.two("R2", 10, 5, "ANT", "B") + PG.two("R3", 6, 8, "B", "C"), (14, 10))
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"], "max_vias": 0}), "NET")
    row = {w[1]: w for w in rows}
    assert r["hard_laid"] == ["ANT"] and row["ANT"][9:] == ["0", "0", "0", "129"] and len(row["B"]) == 9
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"]}, nets={"ANT": {"max_vias": 2}}), "NET")
    assert {w[1]: w for w in rows}["ANT"][9:] == ["0", "0", "2", "129"]


def wall(rule, back=False, shut=False):
    """Net A from left to right on the front of a two-layer board with a long pad of another net between: the short way is under
    it on the back, the way on the front goes around its end (`shut`: it has none). `rule`: the via limit and the layers of A, the last words of its row."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += [f"NET A S 0.2 0.2 0 - 0 0 0 0 {rule}", "NET W S 0.2 0.2 0 - 0", f"PAD R1 1 A 1 0 0 4 10 {rect(4, 10, 0.6, 0.6)}"]
    t += [f"PAD R2 1 A {2 if back else 1} 0 0 26 10 {rect(26, 10, 0.6, 0.6)}", f"PAD F1 1 W 1 0 0 15 11.5 {rect(15, 11.5, 1, 15) if not shut else rect(15, 10, 1, 19.6)}"]
    return "\n".join(t) + "\n"


def laid(tmp_path, text, net="A"):
    """-> the result numbers, the layers of the net's tracks, its length, its vias."""
    r, _, vias = engine(tmp_path, text)
    segs = [ln.split() for ln in open(str(tmp_path / "h.sol")) if ln.startswith(f"SEG {net} ")]
    return r, {s[2] for s in segs}, sum(math.dist((float(s[3]), float(s[4])), (float(s[5]), float(s[6]))) for s in segs), vias[net]


@needs_rust
def test_a_net_stays_on_its_layers(tmp_path):
    r, layers, _, vias = laid(tmp_path, wall("-1 0", shut=True))
    assert layers == {"F.Cu", "B.Cu"} and vias == 2                  # free: under the wall
    r, layers, length, vias = laid(tmp_path, wall("-1 1"))
    assert r["open"] == r["conflicts"] == 0 and layers == {"F.Cu"} and vias == 0 and length > 24


@needs_rust
def test_a_net_keeps_its_limit_of_vias_or_stays_open(tmp_path):
    r, layers, _, vias = laid(tmp_path, wall("0 0"))
    assert r["open"] == r["conflicts"] == 0 and layers == {"F.Cu"} and vias == 0
    r, _, _, vias = laid(tmp_path, wall("1 0", back=True))             # one pad on the back: one via is needed and allowed
    assert r["open"] == 0 and vias == 1
    r, layers, _, vias = laid(tmp_path, wall("0 0", back=True))        # and not allowed: said, not laid over the limit
    assert r["open"] == 1 and r["sealed"] == 1 and not layers and vias == 0
    assert any(n.startswith("sealed A") and "at most 0 vias" in n for n in r["notes"]), r["notes"]


@needs_rust
def test_a_net_with_a_limit_goes_first_and_the_others_go_around_it(tmp_path):
    """Seven plain nets cross the straight line of a net without vias: laid with the others it went around all of them."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += ["NET A S 0.2 0.2 0 - 0 0 0 0 0 0", f"PAD R1 1 A 1 0 0 3 10 {rect(3, 10, 0.6, 0.6)}", f"PAD R2 1 A 1 0 0 27 10 {rect(27, 10, 0.6, 0.6)}"]
    for i in range(7):
        x = 6 + 3 * i
        t += [f"NET B{i} S 0.2 0.2 0 - 0", f"PAD T{i} 1 B{i} 1 0 0 {x} 4 {rect(x, 4, 0.6, 0.6)}", f"PAD U{i} 1 B{i} 1 0 0 {x} 16 {rect(x, 16, 0.6, 0.6)}"]
    r, layers, length, vias = laid(tmp_path, "\n".join(t) + "\n")
    assert r["open"] == r["conflicts"] == r["rule_errors"] == 0 and layers == {"F.Cu"} and vias == 0 and length < 24.5


@needs_rust
@needs_cli
def test_copper_drawings_are_walls(tmp_path):
    line = '(gr_line (start 6.5 0.8) (end 6.5 8) (stroke (width 0.4) (type solid)) (layer "F.Cu"))\n'
    b = make(tmp_path, PG.two("R1", 3, 5, "A", "B") + PG.two("R2", 10, 5, "A", "B") + line, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and violations(out) == ({}, 0)


def test_current_pour_pairs_and_grounds_are_read_as_elsewhere(tmp_path):
    nets = ["/psu/GND", "0V9", "USB_DP", "USB_DM", "SEL_P", "SEL_N"]
    b = make(tmp_path, "".join(PG.ic(f"U{i}", 4 + 8 * i, 5, nets) for i in range(4)), (34, 10))
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    c["power"] = {"0V9": {"load_a": 5.0}}
    c["not_pairs"] = ["SEL_P", "SEL_N"]
    _, rows = lines(b, tmp_path, c, "NET")
    d = {w[1]: w for w in rows}
    assert d["/psu/GND"][2] == "G" and d["0V9"][2] == "P" and float(d["0V9"][5]) == 5.0     # 5 A needs more than the pour limit
    assert d["USB_DP"][6] == "USB_DM" and d["USB_DM"][6] == "USB_DP" and d["SEL_P"][6] == "-"


def test_plus_and_minus_names_are_pairs(tmp_path):
    nets = ["LAN_TX+", "LAN_TX-", "ONE+", "PWR+", "PWR-"]
    c = cons()
    c["not_pairs"] = ["PWR+", "PWR-"]
    _, rows = lines(make(tmp_path, "".join(PG.ic(f"U{i}", 4 + 8 * i, 5, nets) for i in range(2)), (18, 10), layers=2), tmp_path, c, "NET")
    d = {w[1]: w[6] for w in rows}
    assert d["LAN_TX+"] == "LAN_TX-" and d["LAN_TX-"] == "LAN_TX+" and {d["ONE+"], d["PWR+"], d["PWR-"]} == {"-"}


def tie(tmp_path, under=False, half=0.5):
    """Two grounds joined by a copper bar across a net tie; each side has a part to reach. under: the parts sit on the back below the
    bar, so each side changes layer right beside it. half: half the height of the bar (its pads are 1 mm high)."""
    bar = f'(fp_rect (start -3 -{half}) (end 3 {half}) (stroke (width 0) (type solid)) (fill yes) (layer "F.Cu"))'
    pads = [PG.pad("1", -2.5, 0, "GA", 1, 1), PG.pad("2", 2.5, 0, "GB", 1, 1)]
    nt = PG.fp("NT1", 10, 5, ['(net_tie_pad_groups "1,2")', bar] + pads)
    parts = PG.two("R1", 8.6, 5, "GA", "S", side="B") + PG.two("R2", 11.6, 5, "S", "GB", side="B") if under else \
        PG.two("R1", 4, 2, "GA", "S") + PG.two("R2", 16, 8, "S", "GB")
    return make(tmp_path, nt + parts, (20, 10), layers=2)


@needs_rust
@needs_cli
def test_a_via_keeps_the_hole_clearance_to_the_bar_of_its_own_net_tie(tmp_path):
    """For holes KiCad sees the bar as copper without a net: a via of a tied net stood 0.23 mm beside it, hole_clearance.
    Small vias, and the bar is higher than its pads and ends between two grid points: the via that clears the pads stands 0.24 mm beside it."""
    b = rules(tie(tmp_path, under=True, half=0.66))
    _, rows = lines(b, tmp_path, cons(), "NOHOLE")
    assert len(rows) == 1
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["vias"] >= 2 and violations(out) == ({}, 0)
    bar = [float(v) for v in rows[0][2:]]
    (x0, x1), (y0, y1) = [(min(v), max(v)) for v in (bar[0::2], bar[1::2])]
    holes = [[float(v) for v in ln.split()[2:]] for ln in open(tmp_path / "autoroute.sol") if ln.startswith("VIA ")]
    gap = [math.hypot(max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)) - drill / 2 for x, y, _, drill in holes]
    assert gap and min(gap) >= 0.25 - 1e-4, gap


def test_the_bar_of_a_net_tie_belongs_to_its_two_nets(tmp_path):
    b = tie(tmp_path)
    _, rows = lines(b, tmp_path, cons(), "PAD")
    assert sorted(w[3] for w in rows if w[1] == "@copper") == ["GA", "GB"]
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_the_route_command_lays_the_board_and_lets_kicad_judge(tmp_path, capsys):
    b, out = crossing(tmp_path), str(tmp_path / "laid.kicad_pcb")
    if os.path.exists(b[:-len("kicad_pcb")] + "kicad_pro"):
        os.remove(b[:-len("kicad_pcb")] + "kicad_pro")
    assert AR.command(b, out, cons()) == 1 and not os.path.exists(out)             # no project file: its rules are not known
    assert "no project file" in capsys.readouterr().out
    rules(b)
    assert AR.command(b, out, cons()) == 0
    rec = json.load(open(tmp_path / "laid.route.json"))
    assert rec["engine"]["status"] == "ran" and rec["kicad"]["unconnected"] == 0 and not rec["kicad"]["error"]
    assert "## Open connections: 0" in (tmp_path / "laid.ai-finish.md").read_text()
    assert (tmp_path / "laid.review-request.md").exists() and violations(out) == ({}, 0)
    assert AR.command(b, b, cons()) == 1 and os.path.exists(b)


def test_the_count_form_of_signal_layers(tmp_path):
    c = cons()
    c["preroute"] = {"signal_layers": 2}
    r, _ = lines(crossing(tmp_path), tmp_path, c, "LAYER")
    assert r["signal"] == ["F.Cu", "B.Cu"]


@needs_rust
@needs_cli
def test_tracks_drawn_wider_than_the_class_stay_wide(tmp_path):
    b, one, two = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    assert AR.command(b, one, cons()) == 0
    t = open(one).read()
    w = re.search(r"\(width (0\.[12]\d*)\)", t[t.index("(segment"):]).group(1)
    open(one, "w").write(t[:t.index("(segment")] + t[t.index("(segment"):].replace(f"(width {w})", "(width 0.45)"))
    r, out, _ = run(one, tmp_path, cons())
    import pcbnew
    got = AR.widths(pcbnew.LoadBoard(out))
    assert r["status"] == "ran" and all(v["usual"] == pytest.approx(0.45) for v in got.values()), got
    thin = str(tmp_path / "thin.kicad_pcb")
    open(rules(thin), "w").write(t)
    assert "thinner" in AR.no_better(one, thin, {"mm": 1e6, "vias": 0, "corners": 0, "short": 0})
    assert "thinner" not in AR.no_better(one, thin, {"mm": 1e6, "vias": 0, "corners": 0, "short": 0}, branched=["*"])   # thin branches were asked for


@needs_rust
@needs_cli
def test_a_routed_board_is_checked_once_and_not_filled_again(tmp_path, monkeypatch):
    """Filling the areas of a large board takes KiCad an hour. The comparison with the routing that was there and the record of the
    run share one check, and a board with many open connections, whose areas were just filled, is not filled for it again."""
    from fluxplace import drcguard as DG
    b, one, two = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    assert AR.command(b, one, cons()) == 0
    real, seen = DG.drc_json, []
    monkeypatch.setattr(DG, "drc_json", lambda x, *a, refill=True, **k: seen.append((os.path.basename(x), refill)) or real(x, *a, refill=refill, **k))
    monkeypatch.setattr(AR, "many_open", lambda r: True)
    AR.command(one, two, cons())
    assert sorted(seen) == [("one.kicad_pcb", True), ("two.kicad_pcb", False)]


@needs_rust
@needs_cli
def test_a_large_board_far_from_done_is_handed_over_at_once(tmp_path, monkeypatch, capsys):
    """KiCad fills and checks a large board for hours; one with hundreds of connections open is routed on anyway, and the next run
    waited for that. It is handed over unfilled, never as a pass; where an old routing competes the check still decides."""
    from fluxplace import drcguard as DG
    b, one, two, three = supplies(tmp_path, nx=3, ny=2), *(str(tmp_path / f"{n}.kicad_pcb") for n in ("one", "two", "three"))
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    real, seen = DG.drc_json, []
    monkeypatch.setattr(DG, "drc_json", lambda x, *a, **k: seen.append(os.path.basename(x)) or real(x, *a, **k))
    monkeypatch.setattr(AR, "many_open", lambda r: True)
    monkeypatch.setattr(AR, "far_from_done", lambda r: True)
    assert AR.command(b, one, c) == 1
    said, rec = capsys.readouterr().out, json.load(open(tmp_path / "one.route.json"))
    assert "one.kicad_pcb" not in seen and "filled_polygon" not in open(one).read() and "(zone" in open(one).read()
    assert "KiCad's check NOT run" in said and "NOT finished" in said and "clean by KiCad" not in said
    assert rec["kicad"] is None and rec["unchecked"] and rec["engine"]["tracks"]
    AR.command(one, two, c)                                             # its input is routed already
    rec = json.load(open(tmp_path / "two.route.json"))
    assert "two.kicad_pcb" in seen and rec["kicad"] and "filled_polygon" in open(rec.get("routed", two)).read()
    AR.command(b, three, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"), check_unfinished=True))
    assert "three.kicad_pcb" in seen and "filled_polygon" in open(three).read()


@needs_rust
@needs_cli
def test_a_kicad_that_never_comes_back_does_not_take_the_result_with_it(tmp_path, monkeypatch, capsys):
    """Its threads waited for each other for good while it wrote the board after an hour of search, and the route never ended. Two tries
    in a process of their own, then no board: half a one must not pass for the result, and what the engine reached is kept."""
    from fluxplace import freshproc as FP
    b, one = supplies(tmp_path, nx=3, ny=2), str(tmp_path / "one.kicad_pcb")
    monkeypatch.setattr(AR, "many_open", lambda r: True)
    monkeypatch.setattr(AR, "far_from_done", lambda r: True)
    tries = []

    def never(module, func, base, sol, out, *a, timeout, **k):
        tries.append(timeout)
        open(out, "w").write("(kicad_pcb half")
        raise subprocess.TimeoutExpired(func, timeout)
    monkeypatch.setattr(FP, "in_fresh_process", never)
    assert AR.command(b, one, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))) == 1
    said = capsys.readouterr().out
    assert len(tries) == 2 and min(tries) >= 300 and "done once more" in said and not os.path.exists(one)
    assert "SEG " in open(tmp_path / "one.best.sol").read() and "one.best.sol" in said


def test_what_a_result_costs():
    text = """SEG A F.Cu 0 0 3 0 .15\nSEG A F.Cu 3 0 3.2 0.2 .15\nSEG A F.Cu 3.2 .2 5 .2 .15\nVIA A 5 .2 .4 .2\nSEG B F.Cu 0 5 2 5 .15\nSEG B F.Cu 2 5 4 5 .15"""
    m = AR.measure([ln.split() for ln in text.splitlines()])
    assert m == {"mm": pytest.approx(9.083), "vias": 1, "corners": 2, "short": 1} and AR.effort(m) == pytest.approx(9.083 + 3 + 2 + 1)


def test_the_best_of_several_tries_stays(tmp_path, monkeypatch):
    """Without a seed: no fault before the least effort. With one: that try alone."""
    made = {1: (0, 9), 2: (0, 5), 3: (1, 2)}                            # seed: faults, mm
    ran = []

    def fake(exe, txt, sol, cfg, budget_s, log):
        s = cfg.get("seed")
        ran.append(s)
        with open(sol, "w") as f:
            f.write(f"SEG A F.Cu 0 0 {made[s][1]} 0 .15\n")
        return {"conflicts": float(made[s][0]), "sealed": 0.0, "rule_errors": 0.0, "blind": 0.0, "open": 0.0, "time": 1.0, "notes": []}
    monkeypatch.setattr(AR, "_run", fake)
    monkeypatch.setattr(AR, "binary", lambda: "x")
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: set(range(8)), raising=False)
    txt, sol = tmp_path / "a.txt", str(tmp_path / "a.sol")
    txt.write_text("RULE 0.1 0\n")
    r = AR.solve(str(txt), sol, {})
    assert r["seed"] == 2 and r["tries"] == [9, 5, 2] and " 5 0 " in open(sol).read() and sorted(ran) == [1, 2, 3]
    ran.clear()
    assert "tries" not in AR.solve(str(txt), sol, {"seed": 1}) and ran == [1]
    ran.clear()
    made[None] = made[1]
    txt.write_text("RULE 0.1 0\n" + "PAD U1 1 A 1 0 0 0 0\n" * AR.LARGE)    # a large board gets one try with every processor
    got = []
    monkeypatch.setattr(AR, "_run", lambda exe, txt, sol, cfg, budget_s, log: got.append(cfg["threads"]) or fake(exe, txt, sol, cfg, budget_s, log))
    assert "tries" not in AR.solve(str(txt), sol, {}) and ran == [None] and got == [7]


@needs_rust
@needs_cli
@pytest.mark.parametrize("pre", [None, {"plane_layers": []}, {"signal_layers": ["Top", "B.Cu"]}])
def test_layers_with_names_of_their_own_carry_tracks(tmp_path, pre):
    b = crossing(tmp_path)
    t = open(b).read()
    assert '"F.Cu" signal)' in t and '"B.Cu" signal)' in t
    open(b, "w").write(t.replace('"F.Cu" signal)', '"F.Cu" signal "Top")', 1).replace('"B.Cu" signal)', '"B.Cu" signal "Solder side")', 1))
    c = cons()
    if pre is not None:
        c["preroute"] = pre
    r, out, _ = run(b, tmp_path, c)
    assert r["status"] == "ran" and violations(out) == ({}, 0)


def test_layers_are_named_with_their_role_and_what_was_assumed():
    six = ["F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu"]
    rows, notes = AR.layer_table(six, ["F.Cu", "In2.Cu", "In3.Cu", "B.Cu"], ["In1.Cu"], {"In1.Cu": 0.5}, {}, "constraints")
    assert rows[0] == "F.Cu: signal (constraints), 1 oz, refers to In1.Cu" and rows[1] == "In1.Cu: plane (constraints), 0.5 oz"
    assert [n.split()[0] for n in notes] == ["In3.Cu", "B.Cu", "the"] and "1 oz" in notes[-1]
    assert any("none is a plane" in n for n in AR.layer_table(six, six, [], {}, {}, "")[1])
    assert AR.layer_table(["F.Cu", "B.Cu"], ["F.Cu", "B.Cu"], [], {"F.Cu": 1, "B.Cu": 1}, {"F.Cu": (0, 0.035), "B.Cu": (1.5, 1.535)}, "")[1] == []


def test_the_copper_weight_comes_from_the_board_unless_the_constraints_say(tmp_path):
    b = crossing(tmp_path)
    t = open(b).read()
    stack = "".join(f'(layer "{n}" (type "{ty}") (thickness {th}))\n' for n, ty, th in (("F.Cu", "copper", 0.07), ("dielectric 1", "core", 1.5), ("B.Cu", "copper", 0.0175)))
    i = t.index("(setup") + 6 if "(setup" in t else None
    t = t[:i] + "\n(stackup\n" + stack + ")\n" + t[i:] if i else t.replace("(net 0", "(setup\n(stackup\n" + stack + "))\n(net 0", 1) if "(net 0" in t else \
        t.replace("(footprint", "(setup\n(stackup\n" + stack + "))\n(footprint", 1)
    open(b, "w").write(t)
    oz = lambda c: [ln.split()[3] for ln in lines(b, tmp_path, c, "LAYER")[1] and [" ".join(w) for w in lines(b, tmp_path, c, "LAYER")[1]]]   # noqa: E731
    assert oz(cons()) == ["2.0", "0.5"]
    c = cons()
    c["stackup"] = {"layers": [{"name": "F.Cu", "type": "copper", "weight_oz": 3}, {"name": "B.Cu", "type": "copper"}]}
    assert [float(v) for v in oz(c)] == [3, 0.5]


def test_a_copper_weight_needs_no_type_and_one_that_is_not_used_is_named(tmp_path):
    """A stackup row with a weight and no type is copper.  A weight on a row of another type, or of a layer the board does not have, is named."""
    b = crossing(tmp_path)
    c = cons()
    c["stackup"] = {"layers": [{"name": "F.Cu", "weight_oz": 3}, {"name": "B.Cu", "type": "core", "weight_oz": 2}, {"name": "In9.Cu", "type": "copper", "weight_oz": 4}]}
    r, rows = lines(b, tmp_path, c, "LAYER")
    assert [float(w[3]) for w in rows] == [3, 1]
    said = [n for n in r["layer_notes"] if "is not used" in n]
    assert len(said) == 2 and "of B.Cu" in said[0] and "core" in said[0] and "of In9.Cu" in said[1] and "no copper layer of this name" in said[1]


def test_the_fewest_nets_are_given_up_for_the_conflicts():
    assert AR.give_up(["conflict A B at 1,1 F.Cu", "conflict B C at 2,1 F.Cu", "conflict D D at 3,1 F.Cu", "pair A B: 1 / 1 mm"]) == ["B", "D"]
    assert AR.give_up(["open A"]) == []
    assert AR.give_up(["check hole-copper C / - gap 0.112 at 1,1", "check clearance - / - gap 0 at 1,1", "check {}"]) == ["C"]


@needs_rust
@needs_cli
@pytest.mark.parametrize("told", [True, False])
def test_a_conflict_costs_its_net_and_not_the_board(tmp_path, monkeypatch, told):
    solve = AR.solve

    def crossed(txt, sol, *a, **k):
        """The engine's result with a track of A laid over B's pads, as a conflict that is left at the end."""
        r = solve(txt, sol, *a, **k)
        rows = open(sol).read()
        a = next(ln.split() for ln in rows.splitlines() if ln.startswith("SEG A "))
        open(sol, "w").write(rows + " ".join(a[:3] + ["1", "2", "13", "2"] + a[7:]) + "\n" + " ".join(a[:3] + ["1", "8", "13", "8"] + a[7:]) + "\n")
        return dict(r, conflicts=1.0, notes=r["notes"] + (["conflict A B at 3,2 F.Cu"] if told else []))
    monkeypatch.setattr(AR, "solve", crossed)
    r, out, _ = run(crossing(tmp_path), tmp_path, cons())
    if not told:                                                       # nothing says which net it is: no board
        assert r["status"] == "not clean" and not os.path.exists(out)
        return
    assert r["status"] == "partial" and r["given_up"] == ["A"] and any(n.startswith("open A: ") for n in r["notes"])
    kinds, opens = violations(out)
    assert opens == 2 and not {"clearance", "shorting_items", "tracks_crossing"} & set(kinds)


def test_locked_areas_are_refused(tmp_path):
    zone = '(zone (net "A") (locked yes) (layer "F.Cu") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 5 1) (xy 5 5) (xy 1 5))))\n'
    b = make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + zone, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "not applicable" and "locked" in r["why"] and not os.path.exists(out)


# ---------------------------------------------------------------- heavy supplies: the engine's input is written directly
STACK = [(n, "P" if n in ("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu") else "S") for n in EIGHT]


def rect(x, y, w, h):
    return f"4 {x - w / 2} {y - h / 2} {x + w / 2} {y - h / 2} {x + w / 2} {y + h / 2} {x - w / 2} {y + h / 2}"


def heavy(size, supplies, parts, plating=None):
    """Input of a board with 1 oz signal layers and 2 oz planes. supplies {net: amps}; parts [(ref, x, y, w, h, net)]: one pad of
    the net on the front and a small ground pad below it."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10" + (f" {plating}" if plating else "")]
    t += [f"LAYER {n} {k} {2 if k == 'P' else 1}" for n, k in STACK]
    t += [f"LOOP {rect(size[0] / 2, size[1] / 2, *size)}", "NET GND G 0.2 0.2 0 - 0"] + [f"NET {n} P 0.2 0.2 {a} - 0" for n, a in supplies.items()]
    for ref, x, y, w, h, net in parts:
        t += [f"PAD {ref} 1 {net} 1 0 0 {x} {y} {rect(x, y, w, h)}", f"PAD {ref} 2 GND 1 0 0 {x} {y + h / 2 + 1.2} {rect(x, y + h / 2 + 1.2, 0.8, 0.8)}"]
    return "\n".join(t) + "\n"


def field(skip=lambda x, y: False):
    """Small parts on three light supplies all over a 64 x 33 mm board: their vias go through every plane."""
    return [(f"C{i}_{j}", 11 + 4.2 * i, 3 + 4.2 * j, 1.0, 0.8, ("VA", "VB", "VC")[(i + 2 * j) % 3])
            for i in range(11) for j in range(7) if not skip(11 + 4.2 * i, 3 + 4.2 * j)]


LIGHT = {"VA": 0.5, "VB": 0.5, "VC": 0.5}


def engine(tmp_path, text, seconds=900, log=None, threads=1):
    """-> the result numbers, {net: (needed, reached, what the pads allow, the whole line)}, {net: vias}. With one thread the
    engine gives the same result every time: for a test that compares two runs."""
    txt, sol = str(tmp_path / "h.txt"), str(tmp_path / "h.sol")
    with open(txt, "w") as f:
        f.write(text)
    r = AR._run(AR.binary(), txt, sol, {"threads": threads, "seconds": seconds, "seed": 1}, None, log)
    w = {}
    for ln in r["notes"]:
        m = re.match(r"width (\S+) .*needs ([0-9.]+) mm, reaches ([0-9.]+) mm.*pads allow ([0-9.]+) mm", ln)
        if m:
            w[m.group(1)] = (float(m.group(2)), float(m.group(3)), float(m.group(4)), ln)
    return r, w, collections.Counter(ln.split()[1] for ln in open(sol) if ln.startswith("VIA "))


def _wide(tmp_path, **more):
    """A 1 mm net from a plug pin to a switch, with three small capacitors of it 0.8 mm beside pads of other nets: only a thin
    track gets in between those."""
    one = lambda ref, x, y, net, s=0.5: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, s, s)])                             # noqa: E731
    body = one("J1", 4, 5, "OUT", 1.5) + one("Q1", 26, 5, "OUT", 1.5)
    for i, x in enumerate((9, 15, 21)):
        body += one(f"C{i + 1}", x, 12, "OUT") + one(f"U{i}", x - 0.85, 12, f"X{i}") + one(f"V{i}", x + 0.85, 12, f"Y{i}")
        body += one(f"W{i}", x - 0.85, 11.2, f"X{i}") + one(f"Z{i}", x + 0.85, 11.2, f"Y{i}")
    b = rules(make(tmp_path, body, (30, 16), layers=2), others=[{"name": "Load", "pattern": "OUT", "track_width": 1.0, "clearance": 0.15}])
    return b, cons(**more)


def _joined(path, net, width):
    """The pads of `net` that hang together through its tracks of at least `width` (and its vias) alone, as sorted groups."""
    b = pcbnew.LoadBoard(path)
    for t in [t for t in b.GetTracks() if t.GetNetname() == net and t.Type() != pcbnew.PCB_VIA_T and t.GetWidth() < pcbnew.FromMM(width) - 10]:
        b.Delete(t)
    b.BuildConnectivity()
    c, left, groups = b.GetConnectivity(), {}, []
    for f in b.GetFootprints():
        for p in f.Pads():
            if p.GetNetname() == net:
                left[f.GetReference()] = p
    while left:
        ref, p = sorted(left.items())[0]
        near = {ref} | {q.GetParentFootprint().GetReference() for q in _reach(c, p) if q.Type() == pcbnew.PCB_PAD_T}
        groups.append(sorted(near))
        left = {k: v for k, v in left.items() if k not in near}
    return sorted(groups)


def _reach(c, start):
    seen, todo = {start.m_Uuid.AsString(): start}, [start]
    while todo:
        for q in c.GetConnectedItems(todo.pop()):
            if q.m_Uuid.AsString() not in seen:
                seen[q.m_Uuid.AsString()] = q
                todo.append(q)
    return seen.values()


@needs_rust
def test_small_parts_of_a_wide_net_get_thin_branches_and_the_load_keeps_its_width(tmp_path):
    """The router knew one width per net: the wide track of a load went on to every small filter capacitor on it, through rows of
    parts where it has no room. With [flow.autoroute.thin_branches] the plug and the switch are joined at full width, by copper
    that stays whole when every thin track is taken away, and only a thin branch leads to the small parts."""
    b, c = _wide(tmp_path)
    c["flow"]["autoroute"]["thin_branches"] = {"nets": ["OUT"], "width_mm": 0.25}
    r, out, log = run(b, tmp_path, c)
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0), log
    assert ["J1", "Q1"] in _joined(out, "OUT", 1.0) and _joined(out, "OUT", 0) == [["C1", "C2", "C3", "J1", "Q1"]]
    wide = [t for t in pcbnew.LoadBoard(out).GetTracks() if t.GetNetname() == "OUT" and t.Type() != pcbnew.PCB_VIA_T]
    assert min(t.GetWidth() for t in wide) < pcbnew.FromMM(0.5) and max(t.GetWidth() for t in wide) >= pcbnew.FromMM(1.0)
    assert sum(t.GetLength() for t in wide if t.GetWidth() > pcbnew.FromMM(0.5)) < pcbnew.FromMM(30)      # the wide way is the short one
    assert any("light pads: 3 on thin branches" in x for x in log)


@needs_rust
def test_thin_branches_stay_when_the_router_goes_on_from_its_own_board(tmp_path):
    b, c = _wide(tmp_path)
    c["flow"]["autoroute"]["thin_branches"] = {"nets": ["OUT"]}
    _, out, _ = run(b, tmp_path, c)
    first = str(tmp_path / "first.kicad_pcb")
    shutil.copy(out, first)
    shutil.copy(out[:-3] + "pro", first[:-3] + "pro")
    c["flow"]["autoroute"]["start"] = first
    r, out, log = run(b, tmp_path, c)
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0), log
    assert ["J1", "Q1"] in _joined(out, "OUT", 1.0) and len(_joined(out, "OUT", 0)) == 1


def test_thin_branches_are_asked_for_by_net_and_only_reach_small_pads(tmp_path):
    b, c = _wide(tmp_path)
    text = lambda: (lines(b, tmp_path, c, "NET"), open(tmp_path / "x.txt").read())[1]                              # noqa: E731
    before = text()
    c["flow"]["autoroute"]["thin_branches"] = {"nets": ["OUT", "X*"], "parts": ["C*", "J*", "Q*"]}
    rows = lines(b, tmp_path, c, "LIGHT")[1]
    assert rows == [["LIGHT", "OUT", "0.2500", "C1.1", "C2.1", "C3.1"]]                     # J1 and Q1 have pads of 1.5 mm
    assert [x for x in text().splitlines() if not x.startswith("LIGHT ")] == before.splitlines()      # nothing else changes
    for bad, why in (({"parts": ["C*"]}, "needs nets"), ({"nets": ["OUT"], "wide": 1}, "does not know wide")):
        c["flow"]["autoroute"]["thin_branches"] = bad
        with pytest.raises(ValueError, match=why):
            lines(b, tmp_path, c, "LIGHT")


@needs_rust
def test_filled_holes_let_a_shut_in_pad_leave_through_the_board(tmp_path):
    """Two pads walled in on the front, everything of net W: the only way out is a via in the pad itself.  With open holes the
    net stays open; the row INPAD (`[route] via_in_pad = true`, holes filled and capped) allows it, the hole wholly inside the pad.
    A pad too small to hold the hole gets none, unless the hole may reach over its edge (`via_over_pad_edge_mm = 0.05`: INPAD -0.05)."""
    def box(ref, x, y, size):
        w, g = 0.5, size / 2 + 0.2
        return [f"PAD {ref} {i} W 1 0 0 {a} {b} {rect(a, b, c, d)}" for i, (a, b, c, d) in enumerate(
            [(x, y - g - w / 2, 2 * g + 2 * w, w), (x, y + g + w / 2, 2 * g + 2 * w, w), (x - g - w / 2, y, w, 2 * g), (x + g + w / 2, y, w, 2 * g)], 1)]

    def run(size, *more, wall=0.):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", *more, "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
        t += ["NET A S 0.2 0.13 0 - 0", "NET W S 0.2 0.13 0 - 0"]
        t += [f"PAD {r} 1 A 1 0 0 {x} 10 {rect(x, 10, size, size)}" for r, x in (("R1", 8), ("R2", 22))]
        r, _, _ = engine(tmp_path, "\n".join(t + box("F1", 8, 10, size + wall) + box("F2", 22, 10, size + wall)) + "\n")
        return r, [tuple(map(float, ln.split()[2:4])) for ln in open(tmp_path / "h.sol") if ln.startswith("VIA A ")]

    assert not run(1.0)[1]
    r, vias = run(1.0, "INPAD")
    assert len(vias) == 2 and r["conflicts"] == r["rule_errors"] == 0
    assert all(min(max(abs(x - p), abs(y - 10)) for p in (8, 22)) <= 0.5 - 0.1 for x, y in vias)
    assert not run(0.25, "INPAD")[1] and not run(0.25, "INPAD", wall=0.3)[1]
    r, vias = run(0.25, "INPAD -0.05", wall=0.3)
    assert len(vias) == 2 and r["conflicts"] == r["rule_errors"] == 0
    assert all(min(max(abs(x - p), abs(y - 10)) for p in (8, 22)) <= 0.125 - 0.1 + 0.05 + 1e-3 for x, y in vias)


TWO = [("Q1", 6, 8, 4, 3, "VP"), ("Q2", 34, 8, 4, 3, "VP")]


@needs_rust
def test_a_supply_gets_the_vias_its_current_needs_and_its_width_is_measured(tmp_path):
    r, w, vias = engine(tmp_path, heavy((40, 20), {"VP": 4}, TWO))
    need, got, _, _ = w["VP"]
    one = PW.via_current_a(0.2, 20, 10)                                # 0.2 mm drill, 20 um of plating, 10 K
    assert r["width_short"] == 0 and got >= need - 0.05 and abs(need - PW.ipc2221_width_mm(4, 10, 2, True)) < 0.1
    assert vias["VP"] >= 2 * math.ceil(4 / one)                       # each of the two pads takes the whole current down


@needs_rust
def test_a_further_plane_layer_widens_a_supply_and_an_unfit_layer_is_refused(tmp_path):
    """A board necked to 8 mm between source and load: the areas on the two supply planes are too narrow for 15 A, the fourth
    plane carries only ground.  `MORE VP In6.Cu` ([power.VP] area_layers) lays a further area there; the vias at the pads join it."""
    neck = "12 0 0 18 0 18 6 40 6 40 0 58 0 58 22 40 22 40 14 18 14 18 22 0 22"
    board = re.sub(r"LOOP .*", "LOOP " + neck, heavy((58, 22), {"VP": 15}, [("Q1", 9, 9, 8, 8, "VP"), ("Q2", 49, 9, 8, 8, "VP")]))
    r, w, _ = engine(tmp_path, board)
    need, got, _, _ = w["VP"]
    assert r["width_short"] == 1 and got < need
    r, w, _ = engine(tmp_path, board + "MORE VP In6.Cu\n")
    assert r["width_short"] == 0 and w["VP"][1] >= need - 0.05 and r["conflicts"] == r["rule_errors"] == 0
    assert any(ln.startswith("ZONE VP In6.Cu ") for ln in open(tmp_path / "h.sol"))
    for row, why in (("MORE VP In3.Cu", "not a free plane layer"),           # the supplies' own
                     ("MORE VP In2.Cu", "not a free plane layer"),           # a signal layer
                     ("MORE VP In9.Cu", "no copper layer"),
                     ("MORE VP In1.Cu", "not a free plane layer")):           # the ground's
        with pytest.raises(RuntimeError, match=why):
            engine(tmp_path, board + row + "\n")


def test_the_further_layers_of_a_supply_reach_the_engine(tmp_path):
    c = cons(("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    c["power"]["VA"]["area_layers"] = ["In6.Cu"]
    board = supplies(tmp_path, nx=2, ny=1)
    one = lines(board, tmp_path, dict(c, power=dict(c["power"], VA=dict(c["power"]["VA"], area_layers="In6.Cu"))), "MORE")[1]
    assert [r[2] for r in one] == ["In6.Cu"]                           # a name alone is one layer, not six letters
    _, rows = lines(board, tmp_path, c, "MORE")
    assert [r[2] for r in rows] == ["In6.Cu"] and len(rows[0]) == 3
    assert not lines(board, tmp_path, cons(("In1.Cu", "In3.Cu")), "MORE")[1]


@needs_rust
def test_thinner_plating_asks_for_more_vias(tmp_path):
    thin = engine(tmp_path, heavy((40, 20), {"VP": 4}, TWO, plating=0.01))[2]["VP"]
    assert thin >= 2 * math.ceil(4 / PW.via_current_a(0.2, 10, 10)) > 2 * math.ceil(4 / PW.via_current_a(0.2, 20, 10))


@needs_rust
def test_outer_copper_counts_by_its_own_weight_and_impossible_widths_are_said(tmp_path):
    r, w, _ = engine(tmp_path, heavy((40, 20), {"VP": 40}, TWO))
    need, got, pads, line = w["VP"]
    rim = 2 * (4 + 3) * PW.ipc2221_width_mm(1, 10, 2, True) / PW.ipc2221_width_mm(1, 10, 1, False)       # 1 oz outside for 2 oz inside
    assert abs(pads - rim) < 0.15 and pads < need and got <= pads + 0.05
    assert r["width_short"] == 1 and "SHORT, not possible at these pads" in line


@needs_rust
def test_a_heavy_corridor_keeps_its_width_through_a_field_of_parts(tmp_path):
    parts = [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")] + field()
    r, w, _ = engine(tmp_path, heavy((64, 33), dict(LIGHT, VP=9), parts))
    assert w["VP"][1] >= w["VP"][0] - 0.05 and r["width_short"] == 0, w["VP"][3]
    assert r["conflicts"] + r["sealed"] + r["rule_errors"] + r["blind"] + r["open"] == 0


@needs_rust
def test_large_pads_side_by_side_keep_their_copper_under_a_heavier_supply(tmp_path):
    parts = [("Q1", 5, 16, 5, 4, "VH"), ("Q2", 59, 16, 5, 4, "VH"), ("M1", 30, 14, 3, 3, "VP"), ("M2", 33.8, 14, 3, 3, "VP"), ("M3", 31.9, 17.8, 3, 3, "VP")]
    r, w, _ = engine(tmp_path, heavy((64, 33), dict(LIGHT, VH=14, VP=6), parts + field(lambda x, y: 26 < x < 39 and 9 < y < 24)))
    assert w["VP"][1] >= w["VP"][0] - 0.05, w["VP"][3]
    assert r["conflicts"] + r["sealed"] + r["rule_errors"] + r["blind"] + r["open"] == 0


@needs_rust
@pytest.mark.parametrize("grid, drill", ((0.13333, 0.4), (0.1, 0.4), (0.13333, 0.5), (0.15, 0.5)))
def test_the_vias_in_a_large_pad_keep_the_hole_spacing_on_every_grid(tmp_path, grid, drill):
    """The steps between two vias of a group were rounded to the nearest: 0.7 mm became 5 steps of 0.13333 = 0.667 mm, too close for
    two drills of 0.4 mm that must stand 0.28 mm apart. A drill of 0.5 mm needs more than the fixed 0.7 mm on any grid."""
    text = heavy((40, 20), {"VP": 9}, [("Q1", 6, 10, 6, 6, "VP"), ("Q2", 34, 10, 6, 6, "VP")])
    rule = text.splitlines()[0].split()
    rule[1], rule[5] = f"{grid}", "0.28"
    rows = [ln + f" 0 {2 * drill:g} {drill:g}" if ln.startswith("NET VP ") else ln for ln in text.splitlines()[1:]]
    said = told(tmp_path, "\n".join([" ".join(rule)] + rows) + "\n")
    at = [tuple(map(float, w[2:4])) for w in map(str.split, open(tmp_path / "g.sol")) if w[:2] == ["VIA", "VP"]]
    assert len(at) >= 8 and " rule_errors 0 " in said[-1], said[-1]
    assert min(math.dist(a, b) for i, a in enumerate(at) for b in at[:i]) >= drill + 0.28 - 0.0005


def test_the_plating_goes_to_the_engine(tmp_path):
    """The plating is the tenth word of RULE; the board's least number of spokes follows it as the eleventh and last."""
    board = crossing(tmp_path)
    _, rows = lines(board, tmp_path, cons(), "RULE")
    spokes = pcbnew.LoadBoard(board).GetDesignSettings().m_MinResolvedSpokes
    assert len(rows[0]) == 11 and float(rows[0][9]) == PW._plating_um() / 1000 and rows[0][10] == str(spokes) == "2"


# ---------------------------------------------------------------- tracks on a board of two layers, input written directly
def two(size, nets, pads, outline=None):
    """nets {name: (width, clearance, amps)}; pads [(ref, net, x, y, w, h[, drill or "B"])]: on the front, with a drill on both
    layers, with "B" on the back."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {outline or rect(size[0] / 2, size[1] / 2, *size)}"]
    t += [f"NET {n} S {w} {cl} {a} - 0" for n, (w, cl, a) in nets.items()]
    for p in pads:
        mask, drill = (1, 0) if len(p) < 7 else (2, 0) if p[6] == "B" else (3, p[6])
        t.append(f"PAD {p[0]} 1 {p[1]} {mask} {drill} 0 {p[2]} {p[3]} {rect(*p[2:6])}")
    return "\n".join(t) + "\n"


@needs_rust
def test_an_input_without_a_net_ends_at_once(tmp_path):
    """Pads without a NET row are walls. With no NET row at all there is nothing to lay: the engine says so and ends (it ran until
    it was killed: the narrowest track of no net is endlessly wide)."""
    text = two((20, 10), {"A": (0.2, 0.2, 0)}, [("R1", "A", 3, 3, 1, 1), ("R2", "A", 9, 3, 1, 1)])
    txt, sol = str(tmp_path / "h.txt"), str(tmp_path / "h.sol")
    with open(txt, "w") as f:
        f.write("".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("NET ")))
    # the limit only turns the endless run of the fault into a failure; the answer takes milliseconds
    out = subprocess.run([AR.binary(), txt, sol, "threads=2"], capture_output=True, text=True, timeout=120).stdout
    assert "result conflicts 0 sealed 0 blind 0 rule_errors 0 open 0 width_short 0 tracks 0 vias 0" in out and open(sol).read() == ""


def test_an_input_without_an_outline_is_refused_with_a_sentence(tmp_path, capfd):
    """The engine ended with an abort and no word on an input without outline or track layer, or with a word that is no number:
    it says what is wrong and ends with code 2."""
    head = "RULE 0.1 0.6 0.3 0.2 0.25 0.3 0.2 10\n"
    for text, word in ((head + "LAYER F.Cu S 1\nNET A S 0.2 0.2 0 - 0 0\n", "no outline"),
                       (head + "LOOP 4 0 0 9 0 9 9 0 9\nNET A S 0.2 0.2 0 - 0 0\n", "no layer for tracks"),
                       (head + "LAYER F.Cu S 1\nLOOP 4 0 0 9 0 9 nine 0 9\nNET A S 0.2 0.2 0 - 0 0\n", '"nine" in the input is not a number')):
        with pytest.raises(RuntimeError, match="exit 2"):
            engine(tmp_path, text)
        assert word in capfd.readouterr().err


def test_a_row_that_is_cut_short_is_refused_with_a_sentence(tmp_path, capfd):
    """The engine ended with an abort and no word on a row with fewer words or points than its kind has, or with a word where a
    whole number belongs: it names the row and ends with code 2. The same input with whole rows is laid."""
    rows = ["RULE 0.1 0.6 0.3 0.2 0.25 0.3 0.2 10", "LAYER F.Cu S 1", "LOOP 4 0 0 9 0 9 9 0 9", "NET A S 0.2 0.2 0 - 0 0",
            "PAD R1 1 A 1 0 0 2 2 4 1.5 1.5 2.5 1.5 2.5 2.5 1.5 2.5", "PAD R2 1 A 1 0 0 7 7 4 6.5 6.5 7.5 6.5 7.5 7.5 6.5 7.5"]
    assert clean(engine(tmp_path, "\n".join(rows) + "\n")[0])
    for at, row, word in ((0, "RULE 0.1 0.6 0.3", "cut short: RULE 0.1 0.6 0.3"), (1, "LAYER F.Cu", "cut short: LAYER F.Cu"),
                          (3, "NET A S 0.2", "cut short: NET A S 0.2"), (3, "NET A  0.2 0.2 0 - 0 0", "empty word"),
                          (4, "PAD R1 1 A 1 0 0 2 2 4 1.5 1.5 2.5 1.5", "says 4 points and has fewer"),
                          (4, rows[4].replace(" A 1 0 0 ", " A x 0 0 "), '"x" in the input is not a whole number'),
                          (2, "LOOP 2 0 0 9 0", "fewer than three corners"), (6, "AREA 1 1", "cut short: AREA 1 1"),
                          (6, "OPEN - 1", "cut short: OPEN - 1")):
        text = "\n".join(rows[:at] + [row] + rows[at + 1:]) + "\n"
        with pytest.raises(RuntimeError, match="exit 2"):
            engine(tmp_path, text)
        assert word in capfd.readouterr().err, row


@needs_rust
def test_the_whole_mask_window_of_a_cooled_pad_goes_to_the_area_of_its_own_net(tmp_path):
    """A pad of one supply with a drawn mask window larger than the pad, and beside it a pad of another supply. The areas of the two
    met in the middle between the pads, inside the window: two nets lay bare in it. All of the window has to be area of its own net."""
    parts = [("Q1", 20, 16, 4, 6, "VP"), ("Q2", 28, 16, 4, 6, "VQ")] + field(lambda x, y: x < 36 and 8 < y < 26)
    text = heavy((64, 33), dict(LIGHT, VP=9, VQ=9), parts)
    text += f"OPEN * 1 {rect(20, 16, 10, 7)}\n"
    engine(tmp_path, text)
    zones = []
    for ln in open(tmp_path / "h.sol"):
        w = ln.split()
        if w[0] == "ZONE" and w[2] == "F.Cu":
            v = [float(x) for x in w[-2 * int(w[6]):]]
            zones.append((int(w[3]), w[1], list(zip(v[0::2], v[1::2]))))
    points = [(15.2 + 0.4 * i, 12.7 + 0.4 * j) for i in range(25) for j in range(17)]
    held = collections.Counter(max((z for z in zones if inside_of(z[2], p)), default=(0, None))[1] for p in points)
    assert held["VP"] == len(points), held
    assert any(z[1] == "VQ" for z in zones), "the other supply has its own area beside the window"


@needs_rust
def test_a_supply_pin_that_came_with_a_via_gets_no_second_one(tmp_path):
    """The fan-out gave every ground pin a locked via over a locked track, and a large ground pad five of them. All of them stand on the
    ground plane, so nothing is left to join: a second via beside each only takes a place from the signals."""
    parts = field(lambda x, y: x > 50 and y < 9) + [("Q9", 58, 4, 3, 2, "GND")]
    text = heavy((64, 33), LIGHT, parts)
    lone = engine(tmp_path, text)[2]["GND"]

    def via(x, y, x0, y0):
        return (f"PAD @lock _ GND 255 0.2 0 {x} {y} {rect(x, y, 0.45, 0.45)}\n"
                f"PAD @lock _ GND 1 0 0 {(x + x0) / 2} {(y + y0) / 2} {rect((x + x0) / 2, (y + y0) / 2, abs(x - x0) + 0.2, abs(y - y0) + 0.2)}\n")
    given = "".join(via(x + 0.9, y + h / 2 + 1.2, x, y + h / 2 + 1.2) for _, x, y, _, h, _ in parts)
    given += "".join(via(58 + dx, 4 + dy, 58, 4 + dy) for dx, dy in ((-2, -0.6), (-2, 0.6), (2, -0.6), (2, 0.6), (2.8, 0)))
    r, _, vias = engine(tmp_path, text + given)
    assert lone > 40 and vias["GND"] == 0, (lone, vias)
    assert r["open"] == r["conflicts"] == r["rule_errors"] == 0, r
    assert vias["VA"] > 0                                             # the pins without one get theirs


def inside_of(poly, p):
    hit = False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
        if (y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0:
            hit = not hit
    return hit


def segs(tmp_path, net):
    return [[float(v) for v in ln.split()[3:]] for ln in open(tmp_path / "h.sol") if ln.startswith(f"SEG {net} ")]


def clean(r):
    return r["conflicts"] + r["sealed"] + r["rule_errors"] + r["blind"] + r["open"] == 0


WIDE = {"W": (0.2, 0.2, 3), "A": (0.2, 0.2, 0), "B": (0.2, 0.2, 0)}
ENDS = [("J1", "W", 5, 10, 2, 2), ("J2", "W", 35, 10, 2, 2)]


@needs_rust
def test_a_track_is_as_wide_as_its_current_needs(tmp_path):
    r, _, _ = engine(tmp_path, two((40, 20), WIDE, ENDS + [("R1", "A", 10, 4, 1, 1), ("R2", "A", 30, 4, 1, 1)]))
    need = PW.ipc2221_width_mm(3, 10, 1, False)
    assert need > 0.8 and max(s[4] for s in segs(tmp_path, "W")) >= need and r["width_short"] == 0 and clean(r)


@needs_rust
@pytest.mark.parametrize("amps", [5, 8])
def test_a_wide_track_leaves_its_pad_between_two_foreign_pads(tmp_path, amps):
    """Where only a thin track fits beside the pad the wide one starts thin, and there it takes the room of a thin one: the tracks
    of the two neighbours pass it."""
    pads = [("J1", "W", 10, 10, 1.2, 1.2), ("J2", "W", 30, 10, 1.2, 1.2), ("J3", "A", 10, 8.5, 0.6, 0.6), ("J4", "B", 10, 11.5, 0.6, 0.6),
            ("R1", "A", 20, 4, 0.6, 0.6), ("R2", "B", 20, 16, 0.6, 0.6)]
    r, _, _ = engine(tmp_path, two((40, 20), {"W": (0.2, 0.2, amps), "A": (0.2, 0.2, 0), "B": (0.2, 0.2, 0)}, pads))
    wide = [s[4] for s in segs(tmp_path, "W")]
    assert clean(r) and r["width_short"] == 0 and max(wide) >= PW.ipc2221_width_mm(amps, 10, 1, False) and min(wide) <= 0.3, (r, wide)


def band(tmp_path, amps):
    """A supply from one side of a two-layer board to the other whose track takes a fifth of the board, and two thin nets that lie
    crosswise over it: both pass under the wide track on the back, and one of them has to give way to the other."""
    parts = (("J1", "W", 10, 40, 4), ("J2", "W", 90, 40, 4), ("R1", "A", 20, 10, 1), ("R2", "A", 80, 70, 1), ("R3", "B", 20, 70, 1),
             ("R4", "B", 80, 12, 1))
    c = cons()
    c["power"] = {"W": {"load_a": amps}}
    body = "".join(PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, w=size, h=size)]) for ref, net, x, y, size in parts)
    return rules(make(tmp_path, body, (100, 80), layers=2)), c


@needs_rust
@needs_cli
@pytest.mark.parametrize("amps", [15, 20])
def test_two_thin_nets_that_cross_under_a_wide_track_end_apart(tmp_path, amps):
    """The two thin nets lay across each other on the back to the last round and the result went out with a short: the price of an
    overlap was let down every third round for ever, so giving way never got cheaper than staying. The wide track keeps the width
    its current needs."""
    b, c = band(tmp_path, amps)
    r, out, _ = run(b, tmp_path, c)
    wide = [float(ln.split()[-1]) for ln in open(tmp_path / "autoroute.sol") if ln.startswith("SEG W ")]
    assert r["status"] == "ran" and clean(r) and r["width_short"] == 0, [ln for ln in r["notes"] if not ln.startswith("route ")]
    assert min(wide) >= PW.ipc2221_width_mm(amps, 10, 1, False) - 0.05 and violations(out) == ({}, 0)


def gate(gap):
    """One layer, a wall with one opening of `gap` mm; a 3 A track and a thin one must both pass it."""
    ys = [10 + s * (gap / 2 + 0.4 + i) for i in range(10) for s in (-1, 1)]
    wall = [(f"F{i}", "-", 20, y, 0.8, 0.8) for i, y in enumerate(ys) if 0.4 < y < 19.6]
    pads = ENDS + [("R1", "C", 5, 4, 1, 1), ("R2", "C", 35, 4, 1, 1)] + wall
    return two((40, 20), dict(WIDE, C=(0.2, 0.2, 0)), pads) + f"AREA 1 1 2 {rect(20, 10, 40, 20)}\n"


@needs_rust
def test_a_wide_track_that_stays_in_conflict_gets_narrower_and_is_counted_short(tmp_path):
    """The opening holds the wide track alone, not the wide and the thin one: no round ever ends without an overlap. The wide track
    then takes the narrower class, as it does where no way exists, and is reported short. Where both fit it keeps its width."""
    r, _, _ = engine(tmp_path, gate(2.2))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    assert clean(r) and r["width_short"] == 1 and len(said) == 1 and said[0].endswith("SHORT"), r
    r, _, _ = engine(tmp_path, gate(2.4))
    assert clean(r) and r["width_short"] == 0 and max(s[4] for s in segs(tmp_path, "W")) >= PW.ipc2221_width_mm(3, 10, 1, False), r


@needs_rust
@pytest.mark.parametrize("gap, least", [(1.4, 0.5), (1.8, 0.8), (2.2, 1.2)])
def test_a_wide_track_gives_up_its_width_one_step_at_a_time(tmp_path, gap, least):
    """The narrower class was the next one that some net had asked for: 0.3 mm or the thin track, whatever the opening would have
    held. The opening holds the thin track, three clearances and `least`."""
    r, _, _ = engine(tmp_path, gate(gap))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    # where a second track finds its way too, the two carry the current together
    assert clean(r) and len(said) == 1 and (said[0].endswith("SHORT") if r["width_short"] else "tracks beside each other carry it" in said[0]), r
    assert max(s[4] for s in segs(tmp_path, "W")) >= least, said


@needs_rust
def test_a_result_cut_by_the_time_limit_says_so(tmp_path):
    r, _, _ = engine(tmp_path, gate(2.2), seconds=0)
    said = [ln for ln in r["notes"] if ln.startswith("stopped ")]
    assert r["stopped"] == 1 and r["conflicts"] == 0 and r["open"] > 0 and len(said) == 1 and "time limit of 0 s" in said[0], r
    r, _, _ = engine(tmp_path, gate(2.2))
    assert r["stopped"] == 0 and clean(r) and not any(ln.startswith("stopped") for ln in r["notes"]), r


@needs_rust
def test_a_track_that_must_stay_narrow_is_laid_and_counted_as_short(tmp_path):
    """The opening is too small for the width of the current and for a second track: the line names the width that was laid."""
    r, _, _ = engine(tmp_path, gate(1.4))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    assert clean(r) and len(said) == 1 and r["width_short"] == 1 and said[0].endswith("SHORT"), r
    assert float(re.search(r"reaches ([0-9.]+) mm", said[0]).group(1)) == max(s[4] for s in segs(tmp_path, "W"))


@needs_rust
def test_the_wider_clearance_of_two_nets_holds_at_a_pad(tmp_path):
    pads = [("J1", "A", 5, 6, 1, 1), ("J2", "A", 35, 6, 1, 1)] + [(f"K{i}", "H", 20, 3 + 3 * i, 0.8, 0.8) for i in range(3)]
    r, _, _ = engine(tmp_path, two((40, 12), {"A": (0.15, 0.15, 0), "H": (0.3, 0.5, 0)}, pads))
    assert clean(r), [ln for ln in r["notes"]]


CROSSED = {"another start": [25, 2, 11, 23, 0, 3, 14, 9, 6, 13, 1, 12, 22, 4, 26, 24, 29, 10, 21, 19, 28, 16, 17, 27, 15, 8, 7, 20, 5, 18],
           "a dearer overlap": [18, 24, 6, 13, 10, 19, 20, 27, 11, 16, 21, 26, 5, 14, 8, 29, 1, 28, 17, 25, 0, 22, 2, 4, 15, 12, 23, 3, 9, 7]}


@needs_rust
@pytest.mark.parametrize("how", sorted(CROSSED))
def test_a_search_that_goes_round_in_a_circle_starts_again(tmp_path, how):
    """Thirty nets from a row of pads at 0.5 mm on the front to a column on the back, in a mixed order, on two layers. The search
    ended with the last few nets across each other: the price of an overlap was let down every third round for ever, and after
    sixty rounds without progress the run gave up. Both orders have a clean result: one is found when the price may rise, the
    other by a new start in another order."""
    def box(x, y, w, h):
        return " ".join(f"{v:.3f}" for v in (x - w / 2, y - h / 2, x + w / 2, y - h / 2, x + w / 2, y + h / 2, x - w / 2, y + h / 2))
    n = len(CROSSED[how])
    t = ["RULE 0.1 0.5 0.25 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", "LOOP 4 " + box(15, 15, 30, 30)]
    t += [f"NET N{i} S 0.2 0.15 0 - 0" for i in range(n)]
    for i, j in enumerate(CROSSED[how]):
        t.append(f"PAD U1 {i} N{i} 1 0 0 {4 + i * 0.5:.3f} 4.0 4 {box(4 + i * 0.5, 4, 0.3, 1.2)}")
        t.append(f"PAD U2 {i} N{i} 2 0 0 26.0 {8 + j * 0.5:.3f} 4 {box(26, 8 + j * 0.5, 1.2, 0.3)}")
    r, _, _ = engine(tmp_path, "\n".join(t) + "\n")
    assert clean(r), r


@needs_rust
def test_a_slanted_fixed_track_costs_what_an_upright_one_of_its_length_costs(tmp_path):
    """Fixed copper is put on the maps node by node. Every node of the box round an outline was measured against the whole outline:
    a long slanted track cost its length squared, a board with much fixed copper spent its time before the first net was laid.
    Only the nodes the outline reaches are visited: twenty slanted tracks cost about what twenty upright ones cost. The count the
    engine prints is compared, not the time."""
    def measured(dx):
        text = two((120, 120), {"A": (0.2, 0.2, 0), "K": (0.2, 0.2, 0)}, [("J1", "A", 3, 3, 1, 1), ("J2", "A", 9, 3, 1, 1)])
        for i in range(20):
            x, n = 10 + 2.5 * i, math.hypot(dx, 100) / 0.1
            pts = [(x - 100 / n, 10 + dx / n), (x + dx - 100 / n, 110 + dx / n), (x + dx + 100 / n, 110 - dx / n), (x + 100 / n, 10 - dx / n)]
            text += f"PAD @lock _ K 2 0 0 {x + dx / 2:.3f} 60 4 " + " ".join(f"{a:.3f} {b:.3f}" for a, b in pts) + "\n"
        said = []
        r, _, _ = engine(tmp_path, text.replace("NET K S ", "NET K F "), log=said.append)
        return clean(r), int(re.search(r"(\d+) nodes measured at pads", " ".join(said)).group(1))
    (ok2, slanted), (ok, upright) = measured(50), measured(0)
    assert ok and ok2 and slanted < 2 * upright, (upright, slanted)


@needs_rust
def test_a_net_of_kind_f_is_not_laid_and_stands_in_the_way_with_its_own_clearance(tmp_path):
    """Copper of a net that this run leaves alone had no way to say its clearance: without a NET row it was a wall that a track
    passed at the track's own clearance. A fence of such pads with openings of 1 mm: the track fits them at its own 0.15 mm, not
    at the 0.5 mm of the fence, and goes round through the wide opening below it."""
    fence = [(f"K{i}", "H", 20, 1.0 + 1.8 * i, 0.8, 0.8) for i in range(5)]
    text = two((40, 14), {"A": (0.15, 0.15, 0), "H": (0.3, 0.5, 0)}, [("J1", "A", 5, 5.5, 1, 1), ("J2", "A", 35, 5.5, 1, 1)] + fence)
    r, _, _ = engine(tmp_path, text.replace("NET H S ", "NET H F "))
    cross = [(a[1] + b) / 2 for a in segs(tmp_path, "A") for b in [a[3]] if min(a[0], a[2]) <= 20 <= max(a[0], a[2])]
    assert clean(r) and not segs(tmp_path, "H") and cross and min(cross) > 8.6 + 0.5, (r, cross)
    r, _, _ = engine(tmp_path, "".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("NET A")).replace("NET H S ", "NET H F "))
    assert clean(r) and r["tracks"] == 0       # nothing but such nets: nothing to lay


@needs_rust
def test_one_net_with_a_wide_clearance_leaves_the_small_pads_of_the_area_nets_their_grid_points(tmp_path):
    """Pads 0.28 mm wide at 0.5 mm, two of them on the ground and two on a supply that are laid as areas. One net elsewhere on the
    board asks for 0.5 mm: the thin track of every area net took that clearance, found no grid point on such a pad and the pad
    stayed open ("no grid point")."""
    def board(gap):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10"] + [f"LAYER {n} {k} 1" for n, k in STACK] + [f"LOOP {rect(15, 8, 30, 16)}"]
        t += ["NET GND G 0.15 0.15 0 - 0", "NET VP P 0.15 0.15 0.5 - 0", "NET A S 0.15 0.15 0 - 0", "NET B S 0.15 0.15 0 - 0", f"NET Z S 0.15 {gap} 0 - 0"]
        t += [f"PAD U1 {i + 1} {net} 1 0 0 {10 + 0.5 * i} 10 {rect(10 + 0.5 * i, 10, 0.28, 1.0)}" for i, net in enumerate(("A", "GND", "VP", "B", "GND", "VP"))]
        t += [f"PAD {ref} 1 {net} 1 0 0 {x} {y} {rect(x, y, 0.8, 0.8)}"
              for ref, net, x, y in (("R1", "A", 5, 4), ("R2", "B", 16, 4), ("R3", "Z", 22, 4), ("R4", "Z", 27, 4), ("C1", "GND", 5, 12), ("C2", "VP", 25, 12))]
        return "\n".join(t) + "\n"
    for gap in (0.15, 0.5):
        said = []
        r, _, _ = engine(tmp_path, board(gap), log=said.append)
        assert clean(r) and r["tracks"] >= 9 and not [ln for ln in said if "no grid point" in ln], (gap, r, said)


@needs_rust
def test_a_via_keeps_the_clearance_of_a_net_of_kind_f(tmp_path):
    """The via of another net beside copper of a net of kind F: the clearance that net asks for holds for the via as for the
    track. A front wall and a back wall of kind F with a slot between them, where the layer must change: 1.2 mm wide on the short
    way, where a via only fits at its own 0.15 mm, and 2 mm wide further up, where it has the 0.6 mm of the walls on both
    sides."""
    walls = [("K1", "H", 10.8, 2.5, 0.4, 5), ("K2", "H", 11.2, 7.5, 0.4, 5), ("K3", "H", 9.2, 2.5, 0.4, 5, "B"), ("K4", "H", 8.8, 7.5, 0.4, 5, "B")]
    text = two((20, 10), {"A": (0.15, 0.15, 0), "H": (0.3, 0.6, 0)}, [("J1", "A", 4, 2, 1, 1), ("J2", "A", 16, 2, 1, 1, "B")] + walls)
    r, _, vias = engine(tmp_path, text.replace("NET H S ", "NET H F "))
    at = [[float(v) for v in ln.split()[2:5]] for ln in open(tmp_path / "h.sol") if ln.startswith("VIA A ")]
    gap = [min(x - (9.4 if y < 5 else 9.0), (10.6 if y < 5 else 11.0) - x) - d / 2 for x, y, d in at]
    assert clean(r) and vias["A"] == len(at) >= 1 and min(gap) > 0.6 - 1e-4 and all(y > 5 for _, y, _ in at), (r, at, gap)


@needs_rust
def test_a_via_keeps_its_own_clearance_not_the_widest_of_the_board(tmp_path):
    """A front wall and a back wall with a slot of 1.2 mm between them, where the layer must change; the net and the walls ask
    for 0.15 mm. A third net far away asks for 0.6 mm: every via took that, none fitted into the slot and the net stayed open."""
    walls = [("K1", "H", 10.8, 5, 0.4, 10), ("K3", "H", 9.2, 5, 0.4, 10, "B")]
    pads = [("J1", "A", 4, 2, 1, 1), ("J2", "A", 16, 2, 1, 1, "B"), ("J3", "Z", 3, 8, 1, 1), ("J4", "Z", 6, 8, 1, 1)]
    r, _, vias = engine(tmp_path, two((20, 10), {"A": (0.15, 0.15, 0), "H": (0.3, 0.15, 0), "Z": (0.15, 0.6, 0)}, pads + walls).replace("NET H S ", "NET H F "))
    at = [[float(v) for v in ln.split()[2:5]] for ln in open(tmp_path / "h.sol") if ln.startswith("VIA A ")]
    assert clean(r) and vias["A"] == len(at) == 1 and min(at[0][0] - 9.4, 10.6 - at[0][0]) - at[0][2] / 2 > 0.15 - 1e-4, (r, at)


@needs_rust
def test_a_track_keeps_the_clearance_of_the_net_whose_via_it_passes(tmp_path):
    """Net Z asks for 0.6 mm and changes layer in a slot between a front and a back wall; net A, with 0.15 mm, runs along the slot
    and has to pass that via. The track kept from the via what it keeps from the thin track of Z in its middle, 0.15 mm less than
    Z asks for: the engine counted rule errors of its own making. Above its middle the slot is wide enough for both."""
    walls = [("K1", "H", 11.2, 2.5, 0.4, 5), ("K2", "H", 11.8, 7.5, 0.4, 5), ("K3", "H", 8.8, 2.5, 0.4, 5, "B"), ("K4", "H", 8.2, 7.5, 0.4, 5, "B")]
    pads = [("J1", "Z", 4, 3, 1, 1), ("J2", "Z", 16, 3, 1, 1, "B"), ("J3", "A", 10, 1, 0.6, 0.6), ("J4", "A", 10, 9, 0.6, 0.6)]
    r, _, vias = engine(tmp_path, two((20, 10), {"A": (0.15, 0.15, 0), "H": (0.3, 0.15, 0), "Z": (0.15, 0.6, 0)}, pads + walls).replace("NET H S ", "NET H F "))

    def away(x, y, s):
        t = max(0, min(1, ((x - s[0]) * (s[2] - s[0]) + (y - s[1]) * (s[3] - s[1])) / max((s[2] - s[0]) ** 2 + (s[3] - s[1]) ** 2, 1e-9)))
        return math.hypot(x - s[0] - t * (s[2] - s[0]), y - s[1] - t * (s[3] - s[1]))
    at = [[float(v) for v in ln.split()[2:5]] for ln in open(tmp_path / "h.sol") if ln.startswith("VIA Z ")]
    gap = [away(x, y, s) - d / 2 - s[4] / 2 for x, y, d in at for s in segs(tmp_path, "A")]
    assert clean(r) and vias["Z"] == len(at) >= 1 and min(gap) > 0.6 - 1e-4, (r, at, min(gap))


@needs_rust
def test_an_outline_of_four_slanted_sides_keeps_the_copper_inside(tmp_path):
    pads = [("J1", "A", 6, 6, 1, 1), ("J2", "A", 34, 6, 1, 1), ("J3", "B", 8, 9, 1, 1), ("J4", "B", 32, 9, 1, 1)]
    r, _, _ = engine(tmp_path, two((40, 30), {"A": (0.2, 0.2, 0), "B": (0.2, 0.2, 0)}, pads, outline="4 0 0 20 10 40 0 20 30"))
    inside = lambda x, y: y > 0.5 * min(x, 40 - x) + 0.5 and y < 1.5 * min(x, 40 - x)       # noqa: E731
    assert clean(r) and all(inside(s[0], s[1]) and inside(s[2], s[3]) for n in "AB" for s in segs(tmp_path, n))


@needs_rust
def test_a_heavy_supply_whose_width_is_not_measured_says_so(tmp_path):
    """5 A on small pads only: the measure runs between two parts with a large pad and there is none. No line at all read like
    a supply that is wide enough."""
    r, w, _ = engine(tmp_path, heavy((64, 33), dict(LIGHT, VA=5), field()))
    said = [ln for ln in r["notes"] if ln.startswith("width VA ")]
    assert clean(r) and "VA" not in w and len(said) == 1 and "not measured" in said[0], (r, said)
    assert r["width_short"] == r["width_unmeasured"] == 1, r             # and the count of the result says it too


@needs_rust
def test_the_areas_do_not_work_past_the_time_given(tmp_path):
    said = []
    parts = [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")] + field()
    r, _, _ = engine(tmp_path, heavy((64, 33), dict(LIGHT, VP=9), parts), seconds=0, log=said.append)
    assert any(ln.startswith("autoroute: corridors 0:") for ln in said) and not any(re.match(r"autoroute: corridors [1-9]", ln) for ln in said)
    assert "conflicts" in r and "open" in r                            # out of time it still says what is left


@needs_rust
def test_locked_copper_of_a_net_joins_its_pads(tmp_path):
    pads = [("J1", "A", 5, 5, 1, 1), ("J2", "A", 15, 5, 1, 1), ("@lock", "A", 10, 5, 10, 0.3), ("J3", "A", 25, 5, 1, 1)]
    r, _, _ = engine(tmp_path, two((30, 10), {"A": (0.2, 0.2, 0)}, pads))
    assert clean(r) and all(min(s[0], s[2]) >= 14.5 for s in segs(tmp_path, "A"))       # one link, from the joined piece to the third pad


@needs_rust
def test_a_pin_goes_on_from_the_locked_via_it_came_with(tmp_path):
    """The pad is walled in on its side, with a locked stub and via inside the wall and no room for a second via.  The search began at
    the pad alone and took no notice of the via: the net stayed open."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += ["NET A S 0.2 0.13 0 - 0", "NET W S 0.2 0.13 0 - 0", f"PAD R1 1 A 1 0 0 8 10 {rect(8, 10, 0.4, 0.4)}", f"PAD R2 1 A 1 0 0 22 10 {rect(22, 10, 1, 1)}"]
    t += [f"PAD F1 {i} W 1 0 0 {x} {y} {rect(x, y, w, h)}" for i, (x, y, w, h) in enumerate(
        [(8.4, 9.3, 2.8, 0.5), (8.4, 10.7, 2.8, 0.5), (7.25, 10, 0.5, 1.9), (9.55, 10, 0.5, 1.9)], 1)]
    own = [f"PAD @lock _ A 1 0 0 8.35 10 {rect(8.35, 10, 0.9, 0.2)}", f"PAD @lock _ A 3 0.2 0 8.8 10 {rect(8.8, 10, 0.45, 0.45)}"]
    r, _, vias = engine(tmp_path, "\n".join(t + own) + "\n")
    assert clean(r) and vias["A"] == 1, (r, vias)                       # the one via is at the far pad, or on the way to it


@needs_rust
def test_a_track_changes_layer_through_the_vias_its_current_needs(tmp_path):
    r, _, vias = engine(tmp_path, two((40, 20), WIDE, [ENDS[0], ENDS[1] + ("B",), ("R1", "A", 10, 4, 1, 1), ("R2", "A", 30, 4, 1, 1)]))
    assert vias["W"] >= math.ceil(3 / PW.via_current_a(0.2, 20, 10)) > 1 and r["width_short"] == 0 and clean(r)


@needs_rust
def test_the_further_vias_of_a_layer_change_are_found_beside_pins_that_stand_in_their_row(tmp_path):
    """Pins 2.4 mm apart leave room for five vias, but not for five in one line. Only the eight straight directions were looked at,
    so the supply kept four of the five its current needs and was reported as short, with free ground beside it."""
    r, _, vias = engine(tmp_path, pin_field("W", 2.5))
    assert vias["W"] >= math.ceil(2.5 / PW.via_current_a(0.2, 20, 10)) == 5 and clean(r) and r["width_short"] == 0, (r, vias)
    # a run that goes on takes the side ways to these vias as they lay: they are thinner than the supply
    (tmp_path / "h.txt.state").write_text((tmp_path / "h.sol.state").read_text())
    p = subprocess.run([AR.binary(), str(tmp_path / "h.txt"), str(tmp_path / "h.sol"), "threads=2", "secs=20", "seed=1", "resume=1"], capture_output=True, text=True).stdout
    assert "state: 1 of 1 units as they lay" in p and " vias 5 " in p, p[-2000:]


@needs_rust
def test_going_on_without_an_earlier_state_is_said_and_searches_at_the_usual_price(tmp_path):
    """Nothing was taken over, and still every overlap cost what it costs at the end of a search: the run got stuck at once."""
    pads, nets = [("J1", "W", 4, 10, 2, 2, 1.0), ("J2", "W", 26, 10, 2, 2, 1.0)], {"W": (0.2, 0.2, 2.0)}
    for i in range(9):
        nets[f"N{i}"] = (0.2, 0.2, 0)
        pads.append((f"K{i}", f"N{i}", 15, round(0.88 + 2.28 * i, 3), 1.45, 1.45, 0.8))
    engine(tmp_path, two((30, 20), nets, pads))
    lay = lambda: subprocess.run([AR.binary(), str(tmp_path / "h.txt"), str(tmp_path / "h.sol"), "threads=1", "secs=60", "seed=1", "resume=1"],      # noqa: E731
                                 capture_output=True, text=True)
    p = lay()
    assert p.returncode == 0 and "state: there is none for this grid, not used" in p.stdout and "starts at its usual price" in p.stdout, p
    # a net that had a current then and has none now: its supply rows are passed over
    state = (tmp_path / "h.sol.state").read_text()
    (tmp_path / "h.txt.state").write_text(state)
    text = (tmp_path / "h.txt").read_text()
    assert "\nT W " in state and "NET W S 0.2 0.2 2.0 " in text
    (tmp_path / "h.txt").write_text(text.replace("NET W S 0.2 0.2 2.0 ", "NET W S 0.2 0.2 0 "))
    p = lay()
    assert p.returncode == 0 and "\nresult conflicts 0 " in p.stdout, (p.stdout[-1500:], p.stderr[-800:])


def laid_again(tmp_path, text):
    """The input again with everything the last engine() laid as its planned ways, the way a run goes on from an earlier result."""
    rows, at = [], collections.defaultdict(set)
    for ln in open(tmp_path / "h.sol"):
        w = ln.split()
        if w and w[0] == "SEG":
            rows.append(f"TRACE {w[1]} {w[7]} {w[2]} {w[3]} {w[4]} {w[2]} {w[5]} {w[6]}")
        elif w and w[0] == "VIA":
            rows.append(f"TRACE {w[1]} 0 F.Cu {w[2]} {w[3]} B.Cu {w[2]} {w[3]}")
    return text + "\n".join(rows) + "\n"


def pin_field(net, amps):
    """Two parts on opposite sides, five vias or a wide track between them, and a field of single pins 2.4 mm apart in the way."""
    pads, nets, y = [("J1", net, 4, 10, 2, 2), ("J2", net, 36, 10, 2, 2, "B")], {net: (0.2, 0.2, amps)}, 2.7
    while y < 18.6:
        for x in (1.5 + 2.4 * i for i in range(16)):
            if abs(y - 10) >= 2.2 or min(abs(x - 4), abs(x - 36)) >= 2.2:
                nets[f"N{len(pads)}"] = (0.2, 0.2, 0)
                pads.append((f"K{len(pads)}", f"N{len(pads)}", round(x, 3), round(y, 3), 0.8, 0.8, 0.3))
        y += 2.4
    return two((40, 20), nets, pads)


@needs_rust
def test_going_on_from_a_result_keeps_the_further_vias_of_a_supply(tmp_path):
    """The row of vias at a layer change closes rings, and copper with a ring was taken for a way that is none: each run that went on
    from the last one threw the supplies with enough vias away and had to find them again."""
    text = pin_field("W", 2.5)
    r, _, first = engine(tmp_path, text, 60)
    assert clean(r) and r["width_short"] == 0 and first["W"] >= 5, (r, first)
    r, _, then = engine(tmp_path, laid_again(tmp_path, text), 60)
    assert "planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used" in r["notes"], r["notes"]
    assert clean(r) and r["width_short"] == 0 and then["W"] >= 5, (r, then)


@needs_rust
def test_further_tracks_beside_it_carry_what_a_supply_lacks_between_pins(tmp_path):
    """The gaps in a row of pins let a track of 0.4 mm through where the current needs 0.7. No search finds a wider one; a second
    track through the next gap carries the rest, and the line says which tracks do it."""
    pads, nets = [("J1", "W", 4, 10, 2, 2, 1.0), ("J2", "W", 26, 10, 2, 2, 1.0)], {"W": (0.2, 0.2, 2.0)}
    for i in range(9):
        nets[f"N{i}"] = (0.2, 0.2, 0)
        pads.append((f"K{i}", f"N{i}", 15, round(0.88 + 2.28 * i, 3), 1.45, 1.45, 0.8))
    r, _, _ = engine(tmp_path, two((30, 20), nets, pads), 60)
    said = [n for n in r["notes"] if n.startswith("width W")]
    assert clean(r) and r["width_short"] == 0 and any("tracks beside each other carry it" in n for n in said), (r, said)


@needs_rust
def test_going_on_from_a_result_keeps_the_further_tracks_of_a_supply(tmp_path):
    """The way to each pad was taken over once, so every further track beside it was thrown away and had to be found again: with other
    nets on the board its ground was gone by then and the supply ended too thin."""
    pads, nets = [("J1", "W", 4, 10, 2, 2, 1.0), ("J2", "W", 26, 10, 2, 2, 1.0)], {"W": (0.2, 0.2, 2.0)}
    for i in range(9):
        nets[f"N{i}"] = (0.2, 0.2, 0)
        pads.append((f"K{i}", f"N{i}", 15, round(0.88 + 2.28 * i, 3), 1.45, 1.45, 0.8))
    text = two((30, 20), nets, pads)
    r, _, _ = engine(tmp_path, text, 60)
    assert clean(r) and r["width_short"] == 0, r
    said = []
    r, _, _ = engine(tmp_path, laid_again(tmp_path, text), 60, said.append)
    said = "\n".join(map(str, said))
    assert "planned: 1 supplies keep the further tracks beside their first one" in said, said
    assert "supplies: 1 of 1 kept the further tracks of the earlier board" in said, said
    assert clean(r) and r["width_short"] == 0, r
    # and so does a run that goes on from its own state, with the search and without it
    (tmp_path / "h.txt").write_text(text)
    (tmp_path / "h.txt.state").write_text((tmp_path / "h.sol.state").read_text())
    for on in ("on=0", "on=1"):
        p = subprocess.run([AR.binary(), str(tmp_path / "h.txt"), str(tmp_path / "h.sol"), "threads=2", "secs=20", "seed=1", "resume=1", on], capture_output=True, text=True).stdout
        assert "1 further tracks beside them" in p and "supplies: 1 of 1 kept the further tracks" in p and " width_short 0 " in p, p[-3000:]


@needs_rust
def test_a_supply_that_is_narrow_between_the_pads_of_a_part_is_taken_over_so(tmp_path):
    """A wide track may be narrow between the pads of a part, where no wider one fits. Going on from such a result the same place
    was measured with the full width and the whole supply was refused as not free."""
    pads, nets = [("J1", "W", 4, 10, 2, 2), ("U1", "W", 26, 10, 0.3, 1.5)], {"W": (0.2, 0.2, 2.0)}
    for k in (-3, -2, -1, 1, 2, 3):
        nets[f"N{k}"] = (0.2, 0.2, 0)
        pads.append(("U1", f"N{k}", round(26 + 0.65 * k, 3), 10, 0.3, 1.5))
    text = two((30, 20), nets, pads)
    r, _, _ = engine(tmp_path, text, 60)
    wide = {s[4] for s in segs(tmp_path, "W")}
    assert clean(r) and len(wide) > 1, (r, wide)
    r, _, _ = engine(tmp_path, laid_again(tmp_path, text), 60)
    assert "planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used" in r["notes"], r["notes"]
    assert clean(r) and len({s[4] for s in segs(tmp_path, "W")}) > 1


@needs_rust
def test_a_layer_change_that_needs_more_vias_than_a_row_holds_is_counted_as_short(tmp_path):
    """A row holds twelve vias at most. The need was cut to twelve as well, so a current that asks for more was reported as met."""
    need = math.ceil(10 / PW.via_current_a(0.2, 20, 10))
    r, _, vias = engine(tmp_path, two((60, 40), {"W": (0.2, 0.2, 10)}, [("J1", "W", 10, 20, 10, 10), ("J2", "W", 50, 20, 10, 10, "B")]))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    assert need > 12 >= vias["W"] > 1 and clean(r) and r["width_short"] == 1 and f"of {need} vias at a layer change" in said[0], (r, vias)


@needs_rust
def test_a_layer_change_without_room_for_its_vias_is_counted_as_short(tmp_path):
    ring = [(f"K{i}_{x}", "A", x, 8.0 + 1.3 * i, 0.8, 0.8, 0.3) for i in range(5) for x in (19, 21)]
    ring += [("K8", "A", 20, 8.0, 0.8, 0.8, 0.3), ("K9", "A", 20, 13.2, 0.8, 0.8, 0.3)]
    r, _, vias = engine(tmp_path, two((40, 20), WIDE, [("J1", "W", 20, 10, 0.6, 0.6), ("J2", "W", 20, 11.2, 0.6, 0.6, "B")] + ring))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    assert clean(r) and r["width_short"] == 1 and f"{vias['W']} of 5 vias at a layer change" in said[0]


@needs_rust
def test_a_heavy_supply_joins_its_pads_solid_and_a_light_one_with_spokes_at_drilled_pads(tmp_path):
    parts = [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")] + field()
    engine(tmp_path, heavy((64, 33), dict(LIGHT, VP=9), parts))
    how = {ln.split()[1]: ln.split()[5] for ln in open(tmp_path / "h.sol") if ln.startswith("ZONE ")}
    assert how["GND"] == "0" and how["VP"] == "1" and how["VA"] == "2"


@needs_rust
@needs_cli
@pytest.mark.parametrize("threads, seed", [(1, 1), (4, 1), (4, 2)])       # the rule holds for the many boards several threads give
def test_a_drilled_pin_of_a_light_supply_gets_spokes_and_stays_joined(tmp_path, threads, seed):
    pin = '(pad "{}" thru_hole circle (at {} 0) (size 1.6 1.6) (drill 0.9) (layers "*.Cu") (net "{}"))'
    more = PG.fp("J1", 9, 9, [pin.format(1, -1.27, "VA"), pin.format(2, 1.27, "GND")])
    r, out, _ = run(supplies(tmp_path, more=more), tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"), threads=threads, seed=seed))
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    how = {z.GetNetname(): z.GetPadConnection() for z in pcbnew.LoadBoard(out).Zones()}
    assert how["VA"] == pcbnew.ZONE_CONNECTION_THT_THERMAL and how["GND"] == pcbnew.ZONE_CONNECTION_THERMAL


PIN = '(pad "{}" thru_hole circle (at {} {}) (size 1.6 1.6) (drill 0.9) (layers "*.Cu") (net "{}"))'


def shut_pin(tmp_path, shut=3, at=((1.15, 1.15), (-1.15, 1.15), (-1.15, -1.15))):
    """A drilled ground pin whose spokes on the front are shut but one: a pad of another net sits in three of the four ways, on the
    front only (`shut`: in fewer of them; `at`: where those pads sit).  Three more ground pins stand free, and two nets have to be
    laid."""
    near = [f'(pad "{i + 2}" smd rect (at {x} {y}) (size 0.6 0.6) (layers "F.Cu") (net "N{i}"))' for i, (x, y) in enumerate(at[:shut])]
    body = PG.fp("J1", 8, 8, [PIN.format(1, 0, 0, "GND")] + near) + PG.fp("J2", 14, 8, [PIN.format(i + 1, 2.54 * i, 0, "GND") for i in range(3)])
    return rules(make(tmp_path, body + PG.two("R1", 5, 13, "A", "B") + PG.two("R2", 19, 13, "B", "A"), (24, 16)))


@needs_rust
@needs_cli
def test_a_pad_with_room_for_one_spoke_only_is_left_out_of_the_area_there(tmp_path):
    r, out, log = run(shut_pin(tmp_path), tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    assert any("spokes: 1 pads kept out" in ln for ln in log)
    b = pcbnew.LoadBoard(out)
    ring = [z for z in b.Zones() if z.GetIsRuleArea()]
    assert len(ring) == 1 and ring[0].GetZoneName() == AR.NOFILL and ring[0].GetLayerName() == "F.Cu" and ring[0].GetDoNotAllowZoneFills()
    assert not ring[0].GetDoNotAllowTracks() and not ring[0].GetDoNotAllowVias()
    # the pin keeps its spokes on the planes, the free pins on the front too, and a second writing does not add a second ring
    front = next(z for z in b.Zones() if not z.GetIsRuleArea() and z.GetLayerName() == "F.Cu")
    assert front.GetPadConnection() == pcbnew.ZONE_CONNECTION_THERMAL and front.GetFilledPolysList(pcbnew.F_Cu).OutlineCount() > 0
    AR.apply(out, str(tmp_path / "autoroute.sol"), str(tmp_path / "again.kicad_pcb"))
    assert sum(z.GetIsRuleArea() for z in pcbnew.LoadBoard(str(tmp_path / "again.kicad_pcb")).Zones()) == 1
    assert violations(str(tmp_path / "again.kicad_pcb")) == ({}, 0)


def asks(board, spokes):
    """Set the least number of spokes of a pad in the project of `board`."""
    pro = board[:-len("kicad_pcb")] + "kicad_pro"
    with open(pro) as f:
        d = json.load(f)
    d["board"]["design_settings"]["rules"]["min_resolved_spokes"] = spokes
    with open(pro, "w") as f:
        json.dump(d, f)
    return board


@needs_rust
@needs_cli
def test_an_area_keeps_as_many_spokes_on_a_pad_as_the_board_asks_for(tmp_path):
    """The least number of spokes is a setting of the board; the engine counted against two whatever it was. A drilled pin with two
    of its four ways shut on the front has two spokes there: on a board that asks for three it stayed in the area and KiCad called
    it starved. It is kept out of the area on that layer now. A board that asks for one keeps a pin with one spoke in the area."""
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    for shut, spokes, out_of in ((2, 2, False), (2, 3, True), (3, 1, False)):
        board = asks(shut_pin(tmp_path, shut), spokes)
        assert lines(board, tmp_path, c, "RULE")[1][0][10] == str(spokes)
        r, out, log = run(board, tmp_path, c)
        kept = [ln for ln in log if "spokes:" in ln]
        assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0), (shut, spokes, r)
        assert kept == [f"autoroute: spokes: 1 pads kept out of the area of their net on one layer, fewer than {spokes} spokes fit there"][:out_of], kept


@needs_rust
@needs_cli
def test_an_area_on_an_outer_layer_keeps_the_clearance_of_its_net_not_the_gap_of_the_planes(tmp_path):
    """The gap of the planes (0.2 mm) is for the layers inside. On a board with a smaller clearance the areas of the outer layers
    were written with that gap too and the engine counted their spokes with it: the ground lost copper round every pad, and a pin
    with a pad of another net 0.27 mm beside the end of three of its spokes was kept out of its area, though KiCad fills those
    spokes at the clearance of the board."""
    assert FINE["clearance"] < 0.2
    beside = [(1.35, 0.78), (-0.78, 1.35), (-1.35, -0.78)]
    r, out, log = run(shut_pin(tmp_path, at=beside), tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    assert not [ln for ln in log if "spokes:" in ln], log
    with open(tmp_path / "autoroute.sol") as f:
        gaps = {(w[2] in ("F.Cu", "B.Cu"), float(w[4])) for w in map(str.split, f) if w[0] == "ZONE"}
    assert gaps == {(True, FINE["clearance"]), (False, 0.2)}


@needs_rust
def test_the_settings_of_the_laid_areas_are_one_named_value(tmp_path, monkeypatch):
    """The gap of a relief, the width of a spoke and the least width of an area stood as bare numbers where the areas are drawn: a
    placer that keeps sides of a pad free for its spokes had to copy them. They are AR.POUR: what the engine counts spokes with,
    and what apply() draws."""
    with open(AR.SRC) as f:
        src = f.read()
    engine_has = {k: float(re.search(rf"const {n}: f32 = ([0-9.]+);", src).group(1)) for k, n in (("gap", "RELIEF"), ("spoke", "SPOKE"), ("min", "THIN"))}
    assert AR.POUR == dict(engine_has, connect="thermal")
    def drawn(path):
        return {tuple(round(pcbnew.ToMM(v), 3) for v in (z.GetThermalReliefGap(), z.GetThermalReliefSpokeWidth(), z.GetMinThickness()))
                for z in pcbnew.LoadBoard(path).Zones() if not z.GetIsRuleArea()}
    board = shut_pin(tmp_path)
    r, out, _ = run(board, tmp_path, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
    assert r["status"] == "ran" and drawn(out) == {(AR.POUR["gap"], AR.POUR["spoke"], AR.POUR["min"])}
    monkeypatch.setattr(AR, "POUR", {"gap": 0.25, "spoke": 0.35, "min": 0.22, "connect": "thermal"})
    AR.apply(board, str(tmp_path / "autoroute.sol"), str(tmp_path / "other.kicad_pcb"))
    assert drawn(str(tmp_path / "other.kicad_pcb")) == {(0.25, 0.35, 0.22)}


@needs_rust
@needs_cli
def test_an_area_outline_without_a_pad_or_via_of_its_net_goes_to_ground(tmp_path):
    """A heavy supply crosses a field of small parts on three light ones: laying the areas again through the vias leaves scraps of
    area that hold no via and no pad of their net. KiCad keeps such an outline filled and reports it as isolated copper."""
    def part(ref, x, y, w, h, net):
        return PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, w, h), PG.pad("2", 0, h / 2 + 1.2, "GND", 0.8, 0.8)])
    body = "".join(part(*p) for p in [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")] + field())
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"))
    c["power"]["VP"] = {"load_a": 9.0}
    r, out, log = run(rules(make(tmp_path, body, (64, 33))), tmp_path, c)
    assert r["status"] == "ran" and r["open"] == 0, r
    assert any("without a via or pad of their net" in ln for ln in log), "the fixture no longer makes such an outline"
    assert violations(out) == ({}, 0)


def test_the_way_a_pad_joins_areas_goes_to_the_engine(tmp_path):
    pads = ['(pad "1" smd rect (at 0 0 30) (size 1 0.6) (layers "F.Cu") (net "GND"))',
            '(pad "2" smd rect (at 2 0) (size 1 0.6) (layers "F.Cu") (net "GND") (zone_connect 2))',
            '(pad "3" smd rect (at 4 0) (size 1 0.6) (layers "F.Cu") (net "GND") (zone_connect 0))',
            '(pad "4" smd circle (at 6 0 30) (size 1 1) (layers "F.Cu") (net "GND"))',
            '(pad "5" smd circle (at 8 0) (size 1 1) (layers "F.Cu") (net "A") (zone_connect 3))']
    board = rules(make(tmp_path, PG.fp("U1", 3, 5, pads) + PG.two("R1", 5, 9, "A", "GND"), (16, 12)))
    AR.export(board, str(tmp_path / "a.txt"), cons())
    last = {ln.split()[2]: ln.split()[-1] for ln in open(tmp_path / "a.txt") if ln.startswith("PAD U1 ")}
    # along the sides of a turned pad, 45 degrees to them for a round one; solid (also spokes for drilled pads only, on a pad without
    # a hole) and not joined say so
    assert last == {"1": "60.00", "2": "-1", "3": "-2", "4": "15.00", "5": "-1"}


def lanes_text(pocket):
    """A drilled ground pin with two of its four spokes shut by bare holes, and a net that needs one via.  Vias fit in two places
    only: `pocket`, beside the pin in the way of one of its last two spokes, and one farther away."""
    turn = [(math.cos(a * math.pi / 8), math.sin(a * math.pi / 8)) for a in range(16)]
    circle = lambda x, y, r: "16 " + " ".join(f"{x + r * c:.4f} {y + r * s:.4f}" for c, s in turn)        # noqa: E731
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10"] + [f"LAYER {n} {k} 1" for n, k in STACK]
    t += [f"LOOP {rect(10, 10, 20, 20)}", "NET GND G 0.2 0.2 0 - 0", "NET S S 0.2 0.2 0 - 0"]
    t += [f"PAD J{i} 1 GND 255 0.9 0 {x} {x} {circle(x, x, 0.8)} 45" for i, x in ((1, 10), (2, 4))]
    t += [f"PAD H{i} 1 - 0 0.6 0 {x} {y} {circle(x, y, 0.3)}" for i, (x, y) in enumerate([(8.85, 8.85), (8.85, 11.15)])]
    t += [f"PAD R1 1 S 1 0 0 12.4 11 {rect(12.4, 11, 0.6, 0.6)}", f"PAD R2 1 S 128 0 0 12.4 11 {rect(12.4, 11, 0.6, 0.6)}"]
    (x0, x1), (u0, u1), (y0, y1) = pocket, (14.675, 15.325), (10.675, 11.325)
    bars = [(0, 0, 20, y0), (0, y1, 20, 20), (0, y0, x0, y1), (x1, y0, u0, y1), (u1, y0, 20, y1)]
    t += [f"AREA 1 0 255 {rect((a + c) / 2, (b + d) / 2, c - a, d - b)}" for a, b, c, d in bars]
    return "\n".join(t) + "\n"


@needs_rust
def test_two_spokes_of_a_drilled_pin_stay_free_of_the_vias_of_other_nets(tmp_path):
    log = []
    r, _, vias = engine(tmp_path, lanes_text((10.675, 11.325)), log=log.append)
    assert clean(r) and vias["S"] == 1 and not any("spokes:" in ln for ln in log)
    x, y = next([float(v) for v in ln.split()[2:4]] for ln in open(tmp_path / "h.sol") if ln.startswith("VIA S "))
    # the far end of the spoke towards the near place: a via closer than its own radius, the gap and half the narrowest copper shuts it
    assert math.hypot(x - 10.781, y - 10.781) >= 0.225 + 0.2 + 0.1 and x > 14


def fenced(cl, own=0.2):
    """A 30 A supply from left to right through a row of drilled pins of another net with clearance `cl`; its own is `own`."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10"] + [f"LAYER {n} {k} {2 if k == 'P' else 1}" for n, k in STACK]
    t += [f"LOOP {rect(20, 10, 40, 20)}", "NET GND G 0.2 0.2 0 - 0", f"NET VP P 0.2 {own} 30 - 0", f"NET HV S 0.2 {cl} 0 - 0"]
    for ref, x in (("Q1", 5), ("Q2", 35)):
        t += [f"PAD {ref} 1 VP 1 0 0 {x} 10 {rect(x, 10, 5, 4)}", f"PAD {ref} 2 GND 1 0 0 {x} 13.2 {rect(x, 13.2, 0.8, 0.8)}"]
    t += [f"PAD J{i} 1 HV 255 0.6 0 20 {1.0 + 3.0 * i} {rect(20, 1.0 + 3.0 * i, 1.0, 1.0)}" for i in range(7)]
    return "\n".join(t) + "\n"


@needs_rust
def test_an_area_keeps_the_clearance_of_the_net_it_passes(tmp_path):
    near = engine(tmp_path, fenced(0.2))[1]["VP"][1]
    r, w, _ = engine(tmp_path, fenced(0.7))
    assert clean(r) and 0 < w["VP"][1] < 0.5 * near
    engine(tmp_path, fenced(0.2, own=0.5))
    gaps = [float(ln.split()[4]) for ln in open(tmp_path / "h.sol") if ln.startswith("ZONE VP In")]
    assert gaps and min(gaps) >= 0.5


@needs_rust
@pytest.mark.parametrize("amps", [9, 12])
def test_a_small_net_with_a_wide_clearance_does_not_narrow_the_areas_of_the_others(tmp_path, amps):
    """Two small parts of one supply in a corner ask for a wider clearance. The gap counts between that net and its neighbours
    only: the heavy supply across the board keeps its width, less at most the extra gap on both sides of one border. The borders
    lie on grid points and every clearance gives another plan of the corridors: four grid steps are allowed for that, and the
    runs take one thread, so that the same input gives the same widths."""
    got = {}
    for cl in (0.2, 0.5, 0.8):
        parts = [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP"), ("S1", 3, 3, 1.0, 0.8, "VS"), ("S2", 3, 7.2, 1.0, 0.8, "VS")]
        text = heavy((64, 33), dict(LIGHT, VP=amps, VS=0.5), parts + field()).replace("NET VS P 0.2 0.2 ", f"NET VS P 0.2 {cl} ")
        assert f"NET VS P 0.2 {cl} " in text
        r, w, _ = engine(tmp_path, text, threads=1)
        assert clean(r), (cl, r)
        got[cl] = w["VP"][1]
        gaps = {(w[1], w[2][:2], float(w[4])) for w in (ln.split() for ln in open(tmp_path / "h.sol")) if w[0] == "ZONE"}
        outer = {g[0] for g in gaps if g[1] != "In"}
        # each area carries its own net's clearance, on the outer layers too
        assert "VP" in {g[0] for g in gaps} and outer and all(g[2] == (cl if g[0] == "VS" else 0.2) for g in gaps), (cl, gaps)
    assert all(got[cl] >= got[0.2] - 2 * (cl - 0.2) - 0.4 - 1e-6 for cl in got), got


@needs_rust
@needs_cli
def test_one_net_class_with_a_wide_clearance_costs_the_other_nets_nothing(tmp_path):
    """Two single pads of a net of its own class between the parts of a dense board. With 0.5 mm for that class alone the board
    is laid as completely, KiCad finds nothing, and the ground on the outer layers keeps its copper but for the wider ring round
    that one net: every outer area was written with the widest clearance of the board and lost that much round every pad, track
    and via."""
    lone = lambda ref, x, y: PG.fp(ref, x, y, [PG.pad("1", 0, 0, "W", 0.8, 0.8)])       # noqa: E731
    copper = {}
    for cl in (FINE["clearance"], 0.5):
        d = tmp_path / str(cl)
        d.mkdir()
        b = rules(supplies(d, more=lone("T1", 9, 9) + lone("T2", 25, 17)), others=[{"name": "Wide", "pattern": "W", "clearance": cl}])
        r, out, _ = run(b, d, cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")))
        assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0), (cl, r)
        outer = [z for z in pcbnew.LoadBoard(out).Zones() if z.GetNetname() == "GND" and z.GetLayerName() in ("F.Cu", "B.Cu")]
        copper[cl] = sum(z.CalculateFilledArea() for z in outer)
    assert copper[0.5] > 0.9 * copper[FINE["clearance"]] > 0, copper


def ruled(tmp_path, text):
    b = rules(crossing(tmp_path))
    with open(b[:-len("kicad_pcb")] + "kicad_dru", "w") as f:
        f.write("(version 1)\n# (rule \"off\" (constraint clearance (min 9mm)))\n" + text)
    return run(b, tmp_path, cons())


def test_a_custom_rule_the_engine_would_break_is_refused(tmp_path):
    r, out, _ = ruled(tmp_path, '(rule "wide (a)" (condition "A.NetName == \'A\'") (constraint clearance (min 0.5mm)))\n')
    assert r["status"] == "not applicable" and "wide (a)" in r["why"] and not os.path.exists(out)
    for text in ('(rule few (constraint via_count (max 2)))', '(rule "torn" (constraint clearance (min 0.05mm))'):
        r, out, _ = ruled(tmp_path, text)
        assert r["status"] == "not applicable" and "kicad_dru" in r["why"] and not os.path.exists(out)


@needs_rust
def test_custom_rules_that_ask_no_more_than_the_board_are_kept(tmp_path):
    r, out, _ = ruled(tmp_path, '(rule "loose" (condition "A.insideArea(\'x\')") (constraint clearance (min 2mil)) (constraint track_width (min 0.1mm)))\n'
                                '(rule "ink" (constraint silk_clearance (min 0.2mm)))\n(rule "long" (constraint length (max 40mm)))\n')
    assert r["status"] == "ran" and r["open"] == 0 and os.path.exists(out)


@needs_rust
@needs_cli
@pytest.mark.parametrize("who, nets", [("A.NetClass == 'W'", "A"), ("A.hasNetclass('W')", "A"), ("A.NetName == 'B'", "B"), (None, "AB")])
def test_a_least_width_asked_of_a_class_or_a_net_is_kept_by_every_track(tmp_path, who, nets):
    b = rules(crossing(tmp_path), others=[{"name": "W", "pattern": "A"}])
    with open(b[:-len("kicad_pcb")] + "kicad_dru", "w") as f:
        f.write('(version 1)\n(rule "wide" ' + (f'(condition "{who}") ' if who else "") + "(constraint track_width (min 0.35mm)))\n")
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0
    shutil.copyfile(b[:-len("kicad_pcb")] + "kicad_dru", out[:-len("kicad_pcb")] + "kicad_dru")
    wide = {n: [float(w) for w, m in re.findall(r'\(segment.*?\(width ([\d.]+)\).*?\(net "([^"]+)"\)', open(out).read(), re.S) if m == n] for n in "AB"}
    assert all(wide.values()) and all(min(wide[n]) >= 0.35 - 1e-6 for n in nets), wide
    assert not {"track_width", "clearance"} & set(violations(out)[0])


def test_which_width_rules_are_read(tmp_path):
    """Only a plain least width of a class, a net or every track is taken over: all else is named, so that the board is refused."""
    b, floors = str(tmp_path / "x.kicad_pcb"), []
    rule = lambda cond, what: f'(rule "r" (condition "{cond}") (constraint {what}))\n'                           # noqa: E731
    dru = lambda text: open(b[:-len("kicad_pcb")] + "kicad_dru", "w").write("(version 1)\n" + text)               # noqa: E731
    least = {"track_width": 0.13}
    dru(rule("A.NetClass == 'P'", "track_width (min 10mil)")
        + rule("A.fromTo('J1','U1')", "diff_pair_uncoupled (max 4mm)"))
    assert AR.unread_rules(b, least, floors) == [] and floors == [(False, "P", 0.254)]
    for bad in (rule("A.NetClass == 'P' && A.Layer == 'F.Cu'", "track_width (min 0.2mm)"), rule("A.NetName == 'P*'", "track_width (min 0.2mm)"),
                rule("A.NetClass != 'P'", "track_width (min 0.2mm)"), rule("A.NetClass == 'P'", "track_width (max 0.2mm)"),
                rule("A.NetClass == 'P'", "track_width (min 0.2mm) (max 0.3mm)"), rule("A.NetClass == 'P'", "clearance (min 0.2mm)"),
                '(rule "r" (layer outer) (constraint track_width (min 0.2mm)))\n'):
        dru(bad)
        assert AR.unread_rules(b, least, []) == ["r"], bad


def through(back):
    """One net from a front pad to a back pad on eight layers, a ground pad far away; `back` is the last word of its NET row."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10"] + [f"LAYER {n} {k} 1" for n, k in STACK]
    t += [f"LOOP {rect(15, 10, 30, 20)}", "NET GND G 0.2 0.2 0 - 0", f"NET S S 0.2 0.2 0 - 0 {back}"]
    t += [f"PAD R1 1 S 1 0 0 8 10 {rect(8, 10, 0.6, 0.6)}", f"PAD R2 1 S 128 0 0 22 10 {rect(22, 10, 0.6, 0.6)}", f"PAD C1 1 GND 1 0 0 3 3 {rect(3, 3, 0.6, 0.6)}"]
    return "\n".join(t) + "\n"


@needs_rust
def test_a_layer_change_between_reference_planes_gets_a_ground_via_beside_it(tmp_path):
    def vias():
        v = [ln.split() for ln in open(tmp_path / "h.sol") if ln.startswith("VIA ")]
        return [(float(w[2]), float(w[3])) for w in v if w[1] == "S"], [(float(w[2]), float(w[3])) for w in v if w[1] == "GND"]
    r = engine(tmp_path, through(2))[0]
    own, ground = vias()
    assert clean(r) and own and all(any(math.hypot(a[0] - b[0], a[1] - b[1]) <= 2 for b in ground) for a in own)
    assert not [ln for ln in r["notes"] if ln.startswith("return ")]
    r = engine(tmp_path, through(0.3))[0]                 # nearer than two vias can stand: said, not hidden
    assert clean(r) and [ln for ln in r["notes"] if ln.startswith("return S ")]


def test_pairs_carry_their_return_distance_into_the_engine(tmp_path):
    b = rules(make(tmp_path, PG.two("R1", 3, 2, "D+", "D-") + PG.two("R2", 10, 8, "D+", "D-") + PG.two("R3", 3, 8, "A", "A"), (14, 10), layers=2))
    rows = {w[1]: w for w in lines(b, tmp_path, dict(cons(), review={"return_via_mm": 1.5}), "NET")[1]}
    assert float(rows["D+"][8]) == float(rows["D-"][8]) == 1.5 and float(rows["A"][8]) == 0


class Planned:
    """Stands for the planner of heavy supplies (fluxplace.supplyplan): the supply VP as one area on both inner planes from part to
    part, with one place left open in it beside a small part of another supply, as the planner leaves it for that part's via."""
    BOX, GAP = (4.0, 8.0, 36.0, 22.0), (20.7, 14.4, 21.9, 15.6)

    def __init__(self, fail=(), short=False):
        self.fail, self.short = [{"text": t} for t in fail], short

    def fit(self, txt, base, cons, work, out, log):
        (x0, y0, x1, y1), ring = self.BOX, lambda x0, y0, x1, y1: [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        return {"areas": [("VP", n, ring(*self.BOX)) for n in ("In3.Cu", "In4.Cu")], "vias": [("VP", 6.0, 15.0), ("VP", 34.0, 15.0)],
                "fail": self.fail, "measured": {"VP": {"met": True}}, "nets": {"VP": {}}}

    def rects(self, plan):
        (x0, y0, x1, y1), (a, b, c, d) = self.BOX, self.GAP
        return [("VP", n, *r) for n in ("In3.Cu", "In4.Cu") for r in [(x0, y0, x1, b), (x0, d, x1, y1), (x0, b, a, d), (c, b, x1, d)]]

    def ranks(self, areas):
        return list(range(len(areas)))

    def final(self, out, cons, work, plan):
        plan["measured"]["VP"]["met"] = not self.short

    def verdicts(self, plan):
        return {"VP": "met" if plan["measured"]["VP"]["met"] else "SHORT: 9.0 A needs 8.3 mm, 6.0 mm measured"}


def planned(tmp_path, monkeypatch, plan, **kw):
    """The route of a small board with `plan` as the planner: VA has one part beside the place the plan left open and two outside."""
    import fluxplace
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", plan)
    monkeypatch.setattr(fluxplace, "supplyplan", plan, raising=False)
    def part(ref, x, y, w, h, net):
        return PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, w, h), PG.pad("2", 0, h / 2 + 1.2, "GND", 0.8, 0.8)])
    parts = [("Q1", 6, 15, 4, 3, "VP"), ("Q2", 34, 15, 4, 3, "VP"), ("C2", 20, 3, 1, 0.8, "VA"), ("C3", 12, 26, 1, 0.8, "VA"),
             ("C4", 28, 3, 1, 0.8, "VB"), ("C5", 28, 26, 1, 0.8, "VB")]
    body = "".join(part(*p) for p in parts) + PG.fp("C1", 20, 15, [PG.pad("1", 0, 0, "VA", 1, 0.8)])
    c = cons(planes=("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"), supplies=True, carry=False, **kw)          # the stand-in solves no voltages
    c["power"]["VP"] = {"load_a": 9.0}
    return run(rules(make(tmp_path, body, (40, 30))), tmp_path, c)


@needs_rust
@needs_cli
def test_planned_supply_copper_is_fixed_copper_on_the_planes_too(tmp_path, monkeypatch):
    """`[flow.autoroute] supplies`: the planned areas and vias are on the board, and the area of another supply ends at them. A via
    in the place the plan left open would stand on no copper of its net: the part beside it is joined outside the planned area, or by a track on a layer inside."""
    r, out, _ = planned(tmp_path, monkeypatch, Planned())
    assert r["status"] == "ran" and r["supplies"] == {"VP": "met"} and r["supply_fail"] == [], r
    assert violations(out) == ({}, 0)
    b = pcbnew.LoadBoard(out)
    laid = [z for z in b.Zones() if z.GetNetname() == "VP"]
    assert sorted(b.GetLayerName(z.GetFirstLayer()) for z in laid) == ["In3.Cu", "In4.Cu"]
    rest = [o for o in b.Zones() if o.GetNetname() != "VP" and not o.GetIsRuleArea()]
    assert rest and all(z.GetAssignedPriority() > o.GetAssignedPriority() for z in laid for o in rest)
    at = {n: [(pcbnew.ToMM(t.GetPosition().x), pcbnew.ToMM(t.GetPosition().y)) for t in b.GetTracks()
              if t.GetClass() == "PCB_VIA" and t.GetNetname() == n] for n in ("VP", "VA")}
    assert sorted(round(x, 1) for x, _ in at["VP"]) == [6.0, 34.0]
    x0, y0, x1, y1 = Planned.BOX
    ends = {(round(pcbnew.ToMM(q.x), 2), round(pcbnew.ToMM(q.y), 2)) for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetname() == "VA"
            and t.GetLayer() not in (pcbnew.F_Cu, pcbnew.B_Cu) for q in (t.GetStart(), t.GetEnd())}
    assert at["VA"] and not [p for p in at["VA"] if x0 < p[0] < x1 and y0 < p[1] < y1 and (round(p[0], 2), round(p[1], 2)) not in ends], "a via of VA that no copper reaches"


@needs_rust
def test_a_plan_that_fails_or_measures_short_is_no_passed_route(tmp_path, monkeypatch):
    """Only the measurement on the laid board says that a supply is met; a plan that fails lays no board at all."""
    r, out, _ = planned(tmp_path, monkeypatch, Planned(fail=["ground is cut in 2 pieces at 12.0,9.0"]))
    assert r["status"] == "supplies failed" and r["supply_fail"] == ["ground is cut in 2 pieces at 12.0,9.0"] and not os.path.exists(out)
    r, out, _ = planned(tmp_path, monkeypatch, Planned(short=True))
    assert r["status"] == "supplies short" and r["supplies"]["VP"].startswith("SHORT: 9.0 A needs 8.3 mm"), r


def test_a_ground_the_plan_gave_barrels_stays_the_ground_of_the_planes(tmp_path, monkeypatch):
    """A plan may hold an area and barrels of the ground (what returns through a pad).  Only a supply the plan laid becomes a net
    of tracks; the ground stays the net the engine lays on its planes, with the plan's copper as fixed copper of it."""
    import fluxplace
    plan, txt = Planned(), str(tmp_path / "in.txt")
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", plan)
    monkeypatch.setattr(fluxplace, "supplyplan", plan, raising=False)            # the real planner may have been imported before
    with open(txt, "w") as f:
        f.write("RULE 0.2 0.6 0.3\nLAYER F.Cu S 1\nLAYER In3.Cu P 2\nLAYER In4.Cu P 2\nNET GND G 0.15 0.15 0.000 - 0 0\nNET VP P 0.15 0.15 9.000 - 0 0\n")
    p = plan.fit(txt, None, None, None, None, None)
    p["areas"].append(("GND", "F.Cu", [(1, 1), (3, 1), (3, 3), (1, 3)]))
    p["vias"].append(("GND", 2.0, 2.0))
    AR._supply_input(txt, p)
    with open(txt) as f:
        rows = [ln.split() for ln in f]
    assert {w[1]: w[2] for w in rows if w[0] == "NET"} == {"GND": "G", "VP": "S"}
    assert [w[3] for w in rows if w[:2] == ["PAD", "@supply"] and w[4] == "7"] == ["VP", "VP", "GND"]     # every barrel is fixed copper


@needs_rust
@needs_cli
def test_a_ground_in_the_plan_keeps_its_planes_on_the_routed_board(tmp_path, monkeypatch):
    """The same through the whole route: the plan holds a small area of the ground on the front and one barrel in it. Taken for a
    net the plan laid, the ground lost every plane: the barrel hung on one layer and each ground pad was left to a track."""
    class Grounded(Planned):
        AT = (2.5, 26.0, 4.5, 28.0)

        def fit(self, *a):
            p, (x0, y0, x1, y1) = super().fit(*a), self.AT
            p["areas"].append(("GND", "F.Cu", [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))
            p["vias"].append(("GND", 3.5, 27.0))
            return p

        def rects(self, plan):
            return super().rects(plan) + [("GND", "F.Cu", *self.AT)]
    r, out, _ = planned(tmp_path, monkeypatch, Grounded())
    assert r["status"] == "ran" and r["open"] == 0 and r["supply_fail"] == [], r
    b = pcbnew.LoadBoard(out)
    on = {b.GetLayerName(z.GetFirstLayer()) for z in b.Zones() if z.GetNetname() == "GND" and not z.GetIsRuleArea()}
    assert on & {"In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"}, on
    assert violations(out) == ({}, 0)


def test_the_supply_plan_is_off_unless_asked_for(tmp_path, monkeypatch):
    def never(*a):
        raise AssertionError("planned without being asked")
    import fluxplace
    stub = type("M", (), {"fit": never})()
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", stub)
    monkeypatch.setattr(fluxplace, "supplyplan", stub, raising=False)
    assert AR._supplies("b", "t", cons(), str(tmp_path), None) is None
    assert AR._supplies("b", "t", cons(supplies=False), str(tmp_path), None) is None


def test_supplies_asked_for_without_the_planner_in_the_tree_are_refused(tmp_path, monkeypatch):
    """The option was dropped without a word and the board laid as if it were off."""
    import fluxplace
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", None)                     # the import fails, as in a tree without the file
    monkeypatch.delattr(fluxplace, "supplyplan", raising=False)
    b = rules(make(tmp_path, PG.two("R1", 3, 5, "A", "B") + PG.two("R2", 10, 5, "A", "B"), (14, 10)))
    r, out, _ = run(b, tmp_path, cons(supplies=True))
    assert r["status"] == "not applicable" and "supplies = true" in r["why"] and "supplyplan.py" in r["why"] and not os.path.exists(out), r
    assert AR._supplies(b, "t", cons(), str(tmp_path), None) is None                   # not asked for: nothing to refuse


def dense(n, size, seed, apart=()):
    """n nets of two pads each on the front of a square two-layer board, on seats 2 mm apart that `seed` picks; the nets `apart`
    have their second pad on a net of its own, so nothing is laid for them. -> the input, the seats (two per net, in order)."""
    rng = random.Random(seed)
    seats = sorted(((2 + 2 * i, 2 + 2 * j) for i in range(size // 2 - 1) for j in range(size // 2 - 1)), key=lambda s: rng.random())
    net = lambda k: f"N{k // 2}" + "b" * (k % 2 and k // 2 in apart)                              # noqa: E731
    nets = {net(k): (0.2, 0.2, 0) for k in range(2 * n)}
    return two((size, size), nets, [(f"R{k}", net(k), *seats[k], 0.8, 0.8) for k in range(2 * n)]), seats


@needs_rust
def test_the_time_limit_holds_inside_a_round_too(tmp_path):
    """On a large board one round takes minutes.  The limit was looked at between two rounds only, the caller took the engine for
    one that hangs and ended it, and nothing was left of the run."""
    text, log = dense(150, 44, 1)[0], []
    first = engine(tmp_path, text, seconds=0)[0]
    said = []
    for more in (1.5, 1.4, 1.6, 1.3, 1.8, 2.2):                             # a limit can also fall between two rounds
        r = engine(tmp_path, text, seconds=more * first["time"], log=log.append)[0]
        assert first["rounds"] == 1 and r["stopped"] == 1 and r["tracks"] > 0
        said = said or [m for ln in log for m in [re.search(r"route \d+: the time limit fell inside this round, (\d+) of (\d+)", ln)] if m]
        if said:
            break
    assert said and int(said[0][1]) < int(said[0][2]), log


def as_planned(sol):
    """The tracks and vias of a result as planned rows."""
    rows = [ln.split() for ln in open(sol)]
    t = [f"TRACE {w[1]} {w[7]} {w[2]} {w[3]} {w[4]} {w[2]} {w[5]} {w[6]}" for w in rows if w[0] == "SEG"]
    return "\n".join(t + [f"TRACE {w[1]} 0.2 F.Cu {w[2]} {w[3]} B.Cu {w[2]} {w[3]}" for w in rows if w[0] == "VIA"]) + "\n"


@needs_rust
def test_a_planned_set_with_two_crossings_ends_clean_in_fewer_rounds(tmp_path):
    """Planned traces are the first laying. The set here is the board as it was laid while two of its nets were not there, and
    these two straight across on the back, over what lies there: all of it is laid as planned, the nets that cross are searched
    anew like any track, and the board is clean in fewer rounds than from nothing."""
    two_more = (3, 17)
    text, seats = dense(40, 30, 1)
    cold = engine(tmp_path, text)[0]
    assert clean(engine(tmp_path, dense(40, 30, 1, apart=two_more)[0])[0])
    plan = as_planned(tmp_path / "h.sol")
    for i in two_more:
        (ax, ay), (bx, by) = seats[2 * i], seats[2 * i + 1]
        plan += f"TRACE N{i} 0.2 F.Cu {ax} {ay} F.Cu {ax + 1} {ay + 1} B.Cu {bx + 1} {by + 1} F.Cu {bx + 1} {by + 1} F.Cu {bx} {by}\n"
    log = []
    warm = engine(tmp_path, text + plan, log=log.append)[0]
    first = next(ln for ln in log if "route 0:" in ln)
    assert "planned 40 nets: 40 laid as planned, 0 lead the first search" in warm["notes"][0], warm["notes"]
    assert "laid 0 in conflict" in first and int(first.split("in conflict ")[1].split()[0]) >= 4, first      # the two and what they cross
    assert clean(cold) and clean(warm) and warm["rounds"] < cold["rounds"], (cold["rounds"], warm["rounds"])


@needs_rust
def test_a_board_given_as_its_own_plan_stays_as_it_is(tmp_path):
    text = dense(30, 24, 4)[0]
    cold = engine(tmp_path, text)[0]
    rows = sorted(open(tmp_path / "h.sol"))
    warm = engine(tmp_path, text + as_planned(tmp_path / "h.sol"))[0]
    assert clean(cold) and clean(warm) and sorted(open(tmp_path / "h.sol")) == rows and warm["rounds"] < 3 < cold["rounds"]
    # rows of a net that is not on the board change nothing
    engine(tmp_path, text + "TRACE X 0.2 F.Cu 2 2 F.Cu 5 5\n")
    assert sorted(open(tmp_path / "h.sol")) == rows


@needs_rust
def test_a_plan_is_kept_where_it_is_legal_and_leads_the_search_where_not(tmp_path):
    """Without a plan the net goes under a wall it cannot go round, with two vias. A plan round the end of the wall on the front is laid as it is. The
    same plan with a foreign pad in its way is not laid: it leads the search, which follows it on the front and goes round the pad.
    A plan that ends short of its pad leads too."""
    way = "TRACE A 0.2 F.Cu 4 10 F.Cu 4 2 F.Cu 26 2 F.Cu 26 10\n"
    r, layers, length, vias = laid(tmp_path, wall("-1 0", shut=True))
    assert layers == {"F.Cu", "B.Cu"} and vias == 2 and r["notes"] == []
    r, layers, length, vias = laid(tmp_path, wall("-1 0") + way)
    assert clean(r) and layers == {"F.Cu"} and vias == 0 and length == pytest.approx(38, abs=0.01), (layers, vias, length)
    assert r["notes"] == ["planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used"]
    r, layers, length, vias = laid(tmp_path, wall("-1 0") + f"PAD F2 1 W 1 0 0 12 2 {rect(12, 2, 0.6, 0.6)}\n" + way)
    assert clean(r) and layers == {"F.Cu"} and vias == 0 and 37.9 < length < 40, (layers, vias, length)
    assert r["notes"] == ["planned 1 nets: 0 laid as planned, 1 lead the first search, 0 not used"]
    r, layers, length, vias = laid(tmp_path, wall("-1 0") + "TRACE A 0.2 F.Cu 4 10 F.Cu 4 2 F.Cu 26 2 F.Cu 26 6\n")
    assert clean(r) and layers == {"F.Cu"} and vias == 0 and r["notes"][0].startswith("planned 1 nets: 0 laid as planned, 1 lead")
    # a net that is laid first keeps no plan; with no net left to take one the price of an overlap is still a number
    log = []
    r = engine(tmp_path, wall("-1 1") + way, log=log.append)[0]
    assert clean(r) and r["notes"] == ["planned 1 nets: 0 laid as planned, 0 lead the first search, 1 not used"] and "NaN" not in "".join(log)


@needs_rust
def test_a_plan_is_laid_without_its_loose_ends_and_a_plan_with_a_loop_only_leads(tmp_path):
    """The plan round the wall, with more: a row that runs on past the pad (the part moved onto its old way), a change of layer
    beyond the pad, a second way beside the first. Laid as they came they left a track that ends nowhere, a via for nothing, a net
    laid twice. The first two are laid as planned without the end that reaches no pad; the loop is not laid, it leads."""
    way = "TRACE A 0.2 F.Cu 4 10 F.Cu 4 2 F.Cu 26 2 F.Cu 26 10"
    for more in (" F.Cu 26 14\n", " F.Cu 27.5 10 B.Cu 27.5 10 B.Cu 27.5 12\n"):
        r, layers, length, vias = laid(tmp_path, wall("-1 0") + way + more)
        assert clean(r) and layers == {"F.Cu"} and vias == 0 and length == pytest.approx(38, abs=0.35), (more, layers, vias, length)
        assert r["notes"] == ["planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used"]
    r, layers, length, vias = laid(tmp_path, wall("-1 0") + way + "\nTRACE A 0.2 F.Cu 4 2 F.Cu 4 1 F.Cu 26 1 F.Cu 26 2\n")
    assert clean(r) and layers == {"F.Cu"} and vias == 0 and length < 40, (layers, vias, length)
    assert r["notes"] == ["planned 1 nets: 0 laid as planned, 1 lead the first search, 0 not used"]


@needs_rust
def test_a_plan_narrower_than_the_class_of_its_net_only_leads(tmp_path):
    """The class of the net went to 0.5 mm after its way was planned at 0.2: laid as planned the track stayed 0.2, and a plan of
    0.25 became 0.2 without a word. Such a plan leads and the search lays 0.5; a plan as wide as the class, or wider, is laid as
    planned at the width of the class."""
    board = wall("-1 0").replace("NET A S 0.2 ", "NET A S 0.5 ")
    for w, kept in ((0.2, 0), (0.25, 0), (0.5, 1), (0.6, 1)):
        r = engine(tmp_path, board + f"TRACE A {w} F.Cu 4 10 F.Cu 4 2 F.Cu 26 2 F.Cu 26 10\n")[0]
        assert clean(r) and r["width_short"] == 0 and {s[4] for s in segs(tmp_path, "A")} == {0.5}, (w, r)
        assert r["notes"] == [f"planned 1 nets: {kept} laid as planned, {1 - kept} lead the first search, 0 not used"], (w, r["notes"])


@needs_rust
def test_a_planned_row_that_is_cut_short_or_on_no_layer_is_refused(tmp_path, capfd):
    for row, word in (("TRACE A 0.2 F.Cu 4 10 F.Cu 4", "cut short: TRACE A 0.2 F.Cu 4 10 F.Cu 4"), ("TRACE A 0.2 F.Cu 4 10", "cut short"),
                      ("TRACE A 0.2 F.Cu 4 10 In9.Cu 4 2", "In9.Cu, which is no layer of the input")):
        with pytest.raises(RuntimeError, match="exit 2"):
            engine(tmp_path, wall("-1 0") + row + "\n")
        assert word in capfd.readouterr().err


@needs_rust
@needs_cli
def test_planned_traces_of_a_board_are_the_start_of_its_laying(tmp_path):
    """Through the method: the planned way of a net by its name on the board, in the board's coordinates. Laid as planned, it is
    the long way that no search would take, and KiCad finds nothing on the board."""
    body = "".join(PG.fp(ref, x, 10, [PG.pad("1", 0, 0, net, w=0.8, h=0.8)]) for ref, net, x in (("R1", "A B", 5), ("R2", "A B", 25), ("R3", "C", 15)))
    b, c = rules(make(tmp_path, body, (30, 20), layers=2)), cons()
    out, way = str(tmp_path / "out.kicad_pcb"), [("F.Cu", 5, 10), ("F.Cu", 5, 4), ("F.Cu", 25, 4), ("F.Cu", 25, 10)]
    r = AR.repair(b, out, c, str(tmp_path), traces=[("A B", 0.2, way), ("not there", 0.2, way)])
    ys = [float(ln.split()[4]) for ln in open(tmp_path / "autoroute.sol") if ln.startswith("SEG ")]
    assert r["status"] == "ran" and clean(r) and r["notes"] == ["planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used"]
    assert min(ys) == pytest.approx(4, abs=0.06) and violations(out) == ({}, 0)


@needs_cli
def test_a_via_in_a_pad_of_an_earlier_result_leads_to_its_pad(tmp_path):
    """The pad's own layer has no track at such a via: the via was left out, and with it the net was no longer joined."""
    import pcbnew
    body = "".join(PG.fp(ref, x, 10, [PG.pad("1", 0, 0, "A", w=0.8, h=0.8)]) for ref, x in (("R1", 5), ("R2", 25)))
    b = pcbnew.LoadBoard(rules(make(tmp_path, body, (30, 20), layers=2)))
    net, at = b.FindNet("A"), [pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(10)) for x in (5, 25)]
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(at[0]), t.SetEnd(at[1]), t.SetWidth(pcbnew.FromMM(0.2)), t.SetLayer(pcbnew.B_Cu), t.SetNet(net), b.Add(t)
    for p in at:
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(p), v.SetDrill(pcbnew.FromMM(0.2)), v.SetWidth(pcbnew.FromMM(0.45)), v.SetNet(net), b.Add(v)
    out = str(tmp_path / "first.kicad_pcb")
    b.Save(out)
    assert sorted(len({la for la, _, _ in w}) for _, _, w in AR.ways(out)) == [1, 2, 2], AR.ways(out)


@needs_rust
@needs_cli
def test_an_earlier_result_with_fewer_layers_starts_the_board_with_more(tmp_path, capsys):
    """More layers were added, and the inner signal layer has another name: its tracks lay on what is a plane now, so all of them
    were searched again. start_layers says the name it has here; a name the earlier board does not know, or two layers in one, is refused."""
    import pcbnew
    body = "".join(PG.fp(ref, x, 10, [PG.pad("1", 0, 0, "A", w=0.8, h=0.8)]) for ref, x in (("R1", 5), ("R2", 25)))
    b = pcbnew.LoadBoard(rules(make(tmp_path, body, (30, 20))))
    first, net = str(tmp_path / "first.kicad_pcb"), b.FindNet("A")
    at = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))                          # noqa: E731
    for la, *pts in (("F.Cu", (5, 10), (5, 4)), ("In2.Cu", (5, 4), (25, 4)), ("F.Cu", (25, 4), (25, 10))):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(at(*pts[0])), t.SetEnd(at(*pts[1])), t.SetWidth(pcbnew.FromMM(0.2)), t.SetLayer(b.GetLayerID(la)), t.SetNet(net), b.Add(t)
    for x in (5, 25):
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(at(x, 4)), v.SetDrill(pcbnew.FromMM(0.2)), v.SetWidth(pcbnew.FromMM(0.45)), v.SetNet(net), b.Add(v)
    b.Save(first)
    (tmp_path / "more").mkdir()
    new, out = rules(make(tmp_path / "more", body, (30, 20))), str(tmp_path / "out.kicad_pcb")
    r = AR.repair(new, out, cons(start=first, start_layers={"In2.Cu": "In4.Cu"}), str(tmp_path))
    assert r["status"] == "ran" and clean(r) and "planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used" in r["notes"], r["notes"]
    assert {t.GetLayerName() for t in pcbnew.LoadBoard(out).GetTracks() if t.Type() != pcbnew.PCB_VIA_T} == {"F.Cu", "In4.Cu"}
    for names in ({"In9.Cu": "In4.Cu"}, {"In2.Cu": "F.Cu"}):
        r = AR.repair(new, out, cons(start=first, start_layers=names), str(tmp_path))
        assert r["status"] == "not applicable" and "start_layers" in r["why"], r
    assert AR.command(first, out, cons(start=first, start_layers={"In2.Cu": "F.Cu"})) == 1 and not os.path.exists(out)     # at once, no hand-over
    assert "route: not applicable: [flow.autoroute] start_layers" in capsys.readouterr().out and not list(tmp_path.glob("*finish*"))


@needs_rust
@needs_cli
def test_the_rules_file_starts_from_an_earlier_result_and_limits_the_rounds(tmp_path):
    """[flow.autoroute] start and iters: the tracks and vias of an earlier board are planned ways, a layer change among them."""
    body = "".join(PG.fp(ref, x, 10, [PG.pad("1", 0, 0, net, w=0.8, h=0.8).replace('"F.Cu"', la)]) for ref, net, x, la in
                   (("R1", "A B", 5, '"F.Cu"'), ("R2", "A B", 25, '"B.Cu"'), ("R3", "C", 15, '"F.Cu"')))
    b, c, heard = rules(make(tmp_path, body, (30, 20), layers=2)), cons(), []
    first, again = str(tmp_path / "first.kicad_pcb"), str(tmp_path / "again.kicad_pcb")
    assert AR.repair(b, first, c, str(tmp_path))["status"] == "ran"
    c["flow"]["autoroute"].update(start=first, iters=3)
    r = AR.repair(b, again, c, str(tmp_path), log=heard.append)
    assert r["status"] == "ran" and r["notes"][0].startswith("planned 1 nets: 1 laid as planned"), r
    assert violations(again) == ({}, 0) and AR.ways(again) == AR.ways(first) and any(len({x[0] for x in w}) == 2 for _, _, w in AR.ways(first))
    assert any("its areas are not filled yet" in ln for ln in heard) and any("areas filled" in ln for ln in heard)
    c["flow"]["autoroute"]["start"] = str(tmp_path / "none.kicad_pcb")
    assert AR.repair(b, again, c, str(tmp_path))["status"] == "not applicable"


def test_a_via_in_the_middle_of_a_track_is_read_back(tmp_path):
    """A straight track that ran on past a via has no end there, so the via had one layer only and was dropped: its branch hung in
    the air on the board that started from it."""
    import pcbnew
    body = "".join(PG.fp(ref, x, 10, [PG.pad("1", 0, 0, "A", w=0.8, h=0.8)]) for ref, x in (("R1", 5), ("R2", 25)))
    b = pcbnew.LoadBoard(make(tmp_path, body, (30, 20), layers=2))
    net, at = b.FindNet("A"), lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    for la, p, q in (("F.Cu", (5, 10), (25, 10)), ("B.Cu", (15.05, 10), (15.05, 4))):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(at(*p)), t.SetEnd(at(*q)), t.SetWidth(pcbnew.FromMM(0.2)), t.SetLayer(b.GetLayerID(la)), t.SetNet(net), b.Add(t)
    for x, y in ((15.05, 10), (20, 10.3)):  # on the track, and beside it
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(at(x, y)), v.SetDrill(pcbnew.FromMM(0.2)), v.SetWidth(pcbnew.FromMM(0.45)), v.SetNet(net), b.Add(v)
    out = str(tmp_path / "laid.kicad_pcb")
    b.Save(out)
    # the one beside it joins no tracks: it stood between the areas of its net, and is handed over as a place, not as a way
    points = [w for _, wide, w in AR.ways(out) if not wide]
    assert sorted(points, key=len, reverse=True) == [[("F.Cu", 15.05, 10.0), ("B.Cu", 15.05, 10.0)], [("F.Cu", 20.0, 10.3)]]
    AR.export(out, str(tmp_path / "in.txt"), cons(), traces=AR.ways(out))
    rows = [ln.split() for ln in open(tmp_path / "in.txt")]
    assert [r for r in rows if r[0] == "STOOD"] == [["STOOD", "A", "20.0000", "10.3000"]] and sum(r[0] == "TRACE" for r in rows) == 3


def told(tmp_path, text, *opts):
    """All the lines the engine prints. With "on=1" the board goes on from the ways in its input, as a large board does."""
    (tmp_path / "g.txt").write_text(text)
    return subprocess.run([AR.binary(), str(tmp_path / "g.txt"), str(tmp_path / "g.sol"), *opts, "threads=1", "secs=60", "seed=1"],
                          capture_output=True, text=True, check=True).stdout.splitlines()


@needs_rust
def test_going_on_keeps_a_net_that_is_one_via_only(tmp_path):
    """Two pads face to face, joined by a via: a way without a track has no width, and that counted as narrower than asked for."""
    pads = "".join(f"PAD {r}1 1 A {m} 0 0 6 6 {rect(6, 6, 0.8, 0.8)}\n" for r, m in (("R", 1), ("S", 128)))
    text = heavy((12, 12), {"VA": 0.3}, [("C1", 3, 3, 1, 0.8, "VA")]).replace("PAD C1 1", "INPAD 0\nNET A S 0.2 0.2 0 - 0\nPAD C1 1", 1)
    said = told(tmp_path, text + pads + "TRACE A 0 F.Cu 6 6 B.Cu 6 6\n", "on=1")
    assert any(ln.startswith("planned 1 nets: 1 laid as planned, 0 lead") for ln in said), said


@needs_rust
def test_going_on_keeps_the_vias_on_the_line_of_a_narrow_corridor(tmp_path):
    """The corridor of a light supply along a row of parts is planned again later, through the vias that stand then. It stood as a
    wall at once: the vias of the earlier board on its line were refused, and their finished nets were open again."""
    xs = [5 + 4.4 * i for i in range(13)]
    text = heavy((63, 32), {"VA": 1.0}, [(f"C{i}", x, 16, 1.0, 0.8, "VA") for i, x in enumerate(xs)])
    text = text.replace("PAD C0 1", "\n".join(f"NET S{i} S 0.2 0.2 0 - 0" for i in range(12)) + "\nPAD C0 1", 1)
    for i, x in enumerate(round(x + 2.2, 2) for x in xs[:-1]):
        for ref, m, y, la in (("A", 1, 13, "F.Cu"), ("B", 128, 19, "B.Cu")):
            text += f"PAD {ref}{i} 1 S{i} {m} 0 0 {x} {y} {rect(x, y, 0.6, 0.6)}\nTRACE S{i} 0.2 {la} {x} {y} {la} {x} 16.4\n"
        text += f"TRACE S{i} 0 F.Cu {x} 16.4 B.Cu {x} 16.4\n"
    said = told(tmp_path, text, "on=1")
    assert any(ln.startswith("planned 12 nets: 12 laid as planned, 0 lead") for ln in said), said
    assert any(ln.startswith("result ") and " conflicts 0 " in ln and " open 0 " in ln for ln in said), said[-1]


@needs_rust
@pytest.mark.parametrize("line", (15.4, 16.4, 17))
def test_a_supply_with_a_wide_clearance_does_not_shut_out_the_vias_beside_its_corridor(tmp_path, line):
    """The corridors planned again through the vias that stand went round them, but by the clearance of the signals. Then the strip
    beside each corridor was closed to vias by the wider clearance of the supply, the finished ones in it too: on a large board the
    next step took 238 sound connections out and found no way back for 89 of them."""
    xs = [5 + 4.4 * i for i in range(13)]
    text = heavy((63, 32), {"VA": 1.0}, [(f"C{i}", x, 16, 1.0, 0.8, "VA") for i, x in enumerate(xs)])
    text = text.replace("NET VA P 0.2 0.2", "NET VA P 0.2 0.9", 1)
    text = text.replace("PAD C0 1", "\n".join(f"NET S{i} S 0.2 0.2 0 - 0" for i in range(12)) + "\nPAD C0 1", 1)
    for i, x in enumerate(round(x + 2.2, 2) for x in xs[:-1]):
        for ref, m, y, la in (("A", 1, 13, "F.Cu"), ("B", 128, 19, "B.Cu")):
            text += f"PAD {ref}{i} 1 S{i} {m} 0 0 {x} {y} {rect(x, y, 0.6, 0.6)}\nTRACE S{i} 0.2 {la} {x} {y} {la} {x} {line}\n"
        text += f"TRACE S{i} 0 F.Cu {x} {line} B.Cu {x} {line}\n"
    said = told(tmp_path, text, "on=1", "guard=0.25")
    assert any(ln.startswith("planned 12 nets: 12 laid as planned, 0 lead") for ln in said), said
    assert any("planned through the vias" in ln for ln in said) and not [ln for ln in said if "leave no room" in ln], said
    assert " conflicts 0 " in said[-1] and " open 0 " in said[-1], said[-1]


def goes_on(nets, ways):
    """Input of a board that goes on with 9 A from one large pad to another, and light nets with their earlier ways."""
    text = heavy((64, 32), {"VP": 9}, [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")])
    return text.replace("PAD Q1 1", "\n".join(f"NET S{i} S 0.2 0.2 0 - 0" for i in range(nets)) + "\nPAD Q1 1", 1) + ways


@needs_rust
@pytest.mark.parametrize("line", (17, 18, 19))
def test_a_wide_corridor_of_a_board_that_goes_on_leaves_the_earlier_vias(tmp_path, line):
    """The wide corridors were planned anew without a look at the vias that stood: straight across a row of them, with free ground
    on both sides. All nine nets were refused as "not free", or taken out again right after, and searched from nothing."""
    ways = ""
    for i, x in enumerate(range(20, 47, 3)):
        for ref, m, la in (("A", 1, "F.Cu"), ("B", 128, "B.Cu")):
            ways += f"PAD {ref}{i} 1 S{i} {m} 0 0 {x} 3 {rect(x, 3, 0.5, 0.5)}\nTRACE S{i} 0.2 {la} {x} 3 {la} {x} {line}\n"
        ways += f"TRACE S{i} 0 F.Cu {x} {line} B.Cu {x} {line}\n"
    said = told(tmp_path, goes_on(9, ways), "on=1", "guard=0.25")
    assert any(ln.startswith("planned 9 nets: 9 laid as planned, 0 lead") for ln in said), said
    assert not [ln for ln in said if ln.startswith("lifted: ")], said
    assert " conflicts 0 " in said[-1] and " open 0 width_short 0 " in said[-1], said[-1]


@needs_rust
def test_the_vias_at_a_large_pad_leave_the_earlier_tracks_and_come_back_where_they_stood(tmp_path):
    """The vias that join the areas of a supply at its large pad took the nearest places, also on the vias of finished nets. Free
    ground comes first; and before that the places where such vias stood on the earlier board (STOOD)."""
    ways = ""
    for i in range(6):
        y = round(13 + 1.2 * i, 2)
        ways += f"PAD A{i} 1 S{i} 1 0 0 8.5 {y} {rect(8.5, y, 0.5, 0.5)}\nPAD B{i} 1 S{i} 128 0 0 10.5 {y} {rect(10.5, y, 0.5, 0.5)}\n"
        ways += f"TRACE S{i} 0.2 F.Cu 8.5 {y} F.Cu 9.5 {y} B.Cu 9.5 {y} B.Cu 10.5 {y}\n"

    def vias(stood):
        said = told(tmp_path, goes_on(6, ways + "".join(f"STOOD VP {x} {y}\n" for x, y in stood)), "on=1", "guard=0.25")
        assert any(ln.startswith("planned 6 nets: 6 laid as planned, 0 lead") for ln in said) and " conflicts 0 " in said[-1], said
        return [(float(w[2]), float(w[3])) for w in map(str.split, open(tmp_path / "g.sol")) if w[:2] == ["VIA", "VP"]]
    def kept(stood, got):
        return sum(any(math.dist(p, v) < 0.08 for v in got) for p in stood)
    stood = [(2.3, 12.9), (4.1, 12.9), (5.9, 12.9)]
    assert kept(stood, vias(())) < 3 == kept(stood, vias(stood))


def again(tmp_path, text, *more):
    """One more run of told() on `text`, from the exact state the run before left. -> what it said"""
    state = (tmp_path / "g.sol.state").read_text()
    (tmp_path / "g.txt.state").write_text(state)
    return state, told(tmp_path, text, "on=1", "guard=0.25", "resume=1", *more)


@needs_rust
def test_going_on_from_the_exact_state_loses_no_way_to_a_corridor_or_to_the_vias_of_a_supply(tmp_path):
    """The state is kept before the board is made neat, and only the neat ways were looked at when the areas were planned: a corridor
    came to lie on the vias of the state and shut them out, and the vias between the areas of a supply took new places on its tracks.
    On a large board 442 of 6,856 finished connections were refused and 274 more were taken out again."""
    def ways(y):
        t = ""
        for i, x in enumerate(range(20, 47, 3)):
            for ref, m, la in (("A", 1, "F.Cu"), ("B", 128, "B.Cu")):
                t += f"PAD {ref}{i} 1 S{i} {m} 0 0 {x} 3 {rect(x, 3, 0.5, 0.5)}\nTRACE S{i} 0.2 {la} {x} 3 {la} {x} {y}\n"
            t += f"TRACE S{i} 0 F.Cu {x} {y} B.Cu {x} {y}\n"
        return t
    stood = "".join(f"STOOD VP {x} {y}\n" for x, y in [(2.3, 12.9), (4.1, 12.9), (5.9, 12.9)])
    told(tmp_path, goes_on(9, ways(18) + stood), "on=1", "guard=0.25")
    joins = lambda: sorted(w[2:4] for w in map(str.split, open(tmp_path / "g.sol")) if w[:2] == ["VIA", "VP"])             # noqa: E731
    was = joins()
    state, said = again(tmp_path, goes_on(9, ways(18.4)))                 # the drawn ways lie a little elsewhere, and name no via of the supply
    assert "\nF VP - 0 0 v" in state and any(ln.startswith("state: 13 of 13 units as they lay") for ln in said), said
    assert not [ln for ln in said if ln.startswith("lifted: ")] and " conflicts 0 " in said[-1] and " open 0 " in said[-1], said
    assert joins() == was


@needs_rust
def test_a_net_laid_after_its_drawn_way_gives_way_to_one_that_lies_as_it_did(tmp_path):
    """Its way was drawn when the others had moved. Where the two crossed, either was taken out."""
    text = heavy((30, 20), {}, [])
    text += "".join(f"NET S{i} S 0.2 0.2 0 - 0\n" for i in range(3))
    for n, a, b in (("S0", (5, 10), (25, 10)), ("S1", (15, 5), (15, 15)), ("S2", (5, 18), (25, 18))):
        text += "".join(f"PAD {n}{r} 1 {n} 1 0 0 {x} {y} {rect(x, y, 0.5, 0.5)}\n" for r, (x, y) in (("A", a), ("B", b)))
    first = "".join(f"TRACE {n} 0.2 F.Cu 5 {y} F.Cu 25 {y}\n" for n, y in (("S0", 10), ("S2", 18)))
    told(tmp_path, text + first, "on=1")
    state = "".join(ln + "\n" for ln in (tmp_path / "g.sol.state").read_text().splitlines() if not ln.startswith("U S1 "))
    assert "\nU S0 " in state
    (tmp_path / "g.sol.state").write_text(state)
    _, said = again(tmp_path, text + first + "TRACE S1 0.2 F.Cu 15 5 F.Cu 15 15\n", "polish=0")
    vias = [w[1] for w in map(str.split, open(tmp_path / "g.sol")) if w[:1] == ["VIA"]]
    assert any(ln.startswith("lifted: 1 ") for ln in said) and set(vias) == {"S1"} and " open 0 " in said[-1], (vias, said)


def test_a_via_of_an_earlier_solution_without_tracks_is_a_place_and_no_way(tmp_path):
    (tmp_path / "a.sol").write_text("SEG A F.Cu 1 1 2 1 0.2\nSEG A B.Cu 2 1 3 1 0.2\nVIA A 2 1\nVIA VP 5 5\nVIA GND 7 7\nSEG GND F.Cu 7 7 8 7 0.2\n")
    got = AR._resumed(str(tmp_path / "a.sol"), {})
    assert [t for t in got if not t[1]] == [("VP", 0.0, [("F.Cu", 5.0, 5.0)]), ("GND", 0.0, [("F.Cu", 7.0, 7.0)])], got
    assert sorted(t[0] for t in got if t[1]) == ["A", "A", "A"], got


@needs_rust
def test_a_tight_part_does_not_narrow_the_corridor_between_two_large_pads(tmp_path):
    """9 A from one large pad to another, and a part with small pads on the same supply behind a ring of drilled pads. The part was an
    end of the corridor, and the gap in the ring set the width of all of it: 0.6 mm of 8.1. It joins with a branch of its own."""
    ring = [(24.6 + 2 * i, y) for i in range(7) for y in (22.8, 30.8)] + [(x, 22.8 + 2 * j) for j in (1, 2, 3) for x in (24.6, 36.6)]
    text = heavy((64, 33), {"VP": 9}, [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")])
    text = text.replace("PAD Q1 1", "\n".join(f"NET H{i} S 0.2 0.2 0 - 0" for i in range(len(ring))) + "\nPAD Q1 1", 1)
    small = [(29 + 1.6 * i, 26 + 1.6 * j) for i in range(3) for j in range(2)]
    text += "".join(f"PAD U1 {k + 1} VP 1 0 0 {x:.2f} {y:.2f} {rect(x, y, 1, 1)}\n" for k, (x, y) in enumerate(small))
    text += f"PAD U1 9 GND 1 0 0 33.8 26.8 {rect(33.8, 26.8, 1, 1)}\n"
    text += "".join(f"PAD K{i} 1 H{i} 255 1.0 0 {x:.2f} {y:.2f} {rect(x, y, 1.4, 1.4)}\n" for i, (x, y) in enumerate(ring))
    said = told(tmp_path, text)
    wide = [float(m.group(1)) for n in said for m in [re.match(r"corridor VP 9.0 A: ([0-9.]+) mm wide", n)] if m]
    assert wide and max(wide) >= 7 and " conflicts 0 " in said[-1] and " open 0 " in said[-1], (wide, said[-1])


def crossed():
    """Two nets without vias whose pads stand crosswise at the board edges, where nothing passes behind a pad, and a plain net."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(10, 10, 20, 20)}"]
    for net, ends in (("A", ((1, 10), (19, 10))), ("B", ((10, 1), (10, 19)))):
        t += [f"NET {net} S 0.2 0.2 0 - 0 0 0 0 0 0"] + [f"PAD {net}{i} 1 {net} 1 0 0 {x} {y} {rect(x, y, 0.8, 0.8)}" for i, (x, y) in enumerate(ends)]
    t += ["NET C S 0.2 0.2 0 - 0", f"PAD C0 1 C 1 0 0 4 4 {rect(4, 4, 0.6, 0.6)}", f"PAD C1 1 C 1 0 0 16 16 {rect(16, 16, 0.6, 0.6)}"]
    return "\n".join(t) + "\n"


@needs_rust
def test_two_nets_laid_first_that_must_cross_leave_one_open_and_a_board(tmp_path):
    """Neither passes the other without a via and neither may have one. Both stayed laid across each other to the end: a rule
    error, "not clean", no board. One is taken up, left open, counted and named; the other and the plain net are laid. The same
    through the method, for two RF nets of a board: a board with one connection left, not none at all."""
    r, _, vias = engine(tmp_path, crossed())
    kept = {n for n in "AB" if segs(tmp_path, n)}
    assert r["conflicts"] == r["rule_errors"] == 0 and r["sealed"] == r["open"] == 1 and len(kept) == 1 and segs(tmp_path, "C"), r
    lost = ({"A", "B"} - kept).pop()
    assert [n for n in r["notes"] if n.startswith(f"sealed {lost} ") and "at most 0 vias" in n] and not vias["A"] + vias["B"], r["notes"]
    body = "".join(PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, w=0.8, h=0.8)]) for ref, net, x, y in
                   (("R1", "ANT", 1, 10), ("R2", "ANT", 19, 10), ("R3", "LO", 10, 1), ("R4", "LO", 10, 19)))
    r, out, _ = run(rules(make(tmp_path, body, (20, 20), layers=2)), tmp_path, dict(cons(), rf={"nets": ["ANT", "LO"], "max_vias": 0}))
    assert r["status"] == "partial" and r["sealed"] == r["open"] == 1 and r["conflicts"] == 0 and os.path.exists(out), r


@needs_rust
def test_a_plan_whose_via_may_not_stand_where_it_is_only_leads(tmp_path):
    """The plan goes under the wall with two vias and is laid as it is. With a pad of another net 0.35 mm beside the first via
    (room for the track, not for the via) and with two vias of its own 0.3 mm apart it is not laid: the search sets the vias."""
    def at():
        return sorted((float(w[2]), float(w[3])) for w in (ln.split() for ln in open(tmp_path / "h.sol")) if w[:2] == ["VIA", "A"])
    under = "F.Cu 10 10 B.Cu 10 10 B.Cu 20 10 F.Cu 20 10 F.Cu 26 10\n"
    r = engine(tmp_path, wall("-1 0") + "TRACE A 0.2 F.Cu 4 10 " + under)[0]
    assert clean(r) and at() == [(10, 10), (20, 10)] and r["notes"] == ["planned 1 nets: 1 laid as planned, 0 lead the first search, 0 not used"]
    r = engine(tmp_path, wall("-1 0") + f"PAD F2 1 W 1 0 0 10 10.65 {rect(10, 10.65, 0.6, 0.6)}\nTRACE A 0.2 F.Cu 4 10 " + under)[0]
    assert clean(r) and r["notes"] == ["planned 1 nets: 0 laid as planned, 1 lead the first search, 0 not used"], r
    assert all(math.hypot(max(abs(x - 10) - 0.3, 0), max(abs(y - 10.65) - 0.3, 0)) >= 0.425 - 1e-6 for x, y in at()), at()
    r = engine(tmp_path, wall("-1 0") + "TRACE A 0.2 F.Cu 4 10 F.Cu 8 10 B.Cu 8 10 B.Cu 8.3 10 F.Cu 8.3 10 " + under)[0]
    assert clean(r) and r["notes"] == ["planned 1 nets: 0 laid as planned, 1 lead the first search, 0 not used"], r
    assert all(math.dist(a, b) >= 0.45 - 1e-6 for a in at() for b in at() if a != b), at()


@needs_rust
def test_copper_without_a_hole_on_a_plane_is_a_wall_for_the_areas_of_that_layer_only(tmp_path):
    """A strip of a signal net on one inner plane from edge to edge, parts of two supplies on both sides of it. No area of a
    supply is planned across the strip on its layer, and on the other supply plane the areas pass under it."""
    def inside(poly, x, y):
        return sum((a[1] > y) != (b[1] > y) and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) for a, b in zip(poly, poly[-1:] + poly)) % 2
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10"] + [f"LAYER {n} {k} 1" for n, k in STACK]
    t += [f"LOOP {rect(20, 15, 40, 30)}", "NET GND G 0.2 0.2 0 - 0", "NET VA P 0.2 0.2 0.5 - 0", "NET VB P 0.2 0.2 0.5 - 0", "NET W S 0.2 0.2 0 - 0"]
    for ref, x, y, net in (("C1", 6, 15, "VA"), ("C2", 34, 15, "VA"), ("C3", 6, 6, "VB"), ("C4", 34, 24, "VB"), ("C5", 12, 24, "VA"), ("C6", 28, 6, "VB")):
        t += [f"PAD {ref} 1 {net} 1 0 0 {x} {y} {rect(x, y, 1, 0.8)}", f"PAD {ref} 2 GND 1 0 0 {x} {y + 1.6} {rect(x, y + 1.6, 0.8, 0.8)}"]
    for strip, other in (("In3.Cu", "In4.Cu"), ("In4.Cu", "In3.Cu")):
        r = engine(tmp_path, "\n".join(t + [f"PAD X1 1 W {1 << EIGHT.index(strip)} 0 0 20 15 {rect(20, 15, 1, 28.8)}"]) + "\n")[0]
        over = collections.Counter()
        for w in (ln.split() for ln in open(tmp_path / "h.sol")):
            if w[0] == "ZONE" and w[1] != "GND":
                v = [float(a) for a in w[7:7 + 2 * int(w[6])]]
                over[w[2]] += sum(inside(list(zip(v[::2], v[1::2])), 20, y) for y in range(2, 29))
        assert clean(r) and over[strip] == 0 and over[other] > 0, (strip, over)


@needs_rust
def test_a_fault_the_measurement_finds_on_the_laid_board_fails_the_route(tmp_path, monkeypatch):
    """A plan without a fault whose copper, once the signals are laid, harms the ground: that is no passed route either."""
    class Late(Planned):
        def final(self, out, cons, work, plan):
            plan["fail"] = [{"text": "ground is cut in 2 pieces at 20.0,15.0"}]
    r, out, _ = planned(tmp_path, monkeypatch, Late())
    assert r["status"] == "supplies failed" and r["supply_fail"] == ["ground is cut in 2 pieces at 20.0,15.0"] and r["supplies"] == {"VP": "met"}, r


@needs_rust
def test_a_failed_plan_leaves_its_board_beside_the_result_on_request(tmp_path, monkeypatch):
    """`supplies_partial`: the supplies as far as they were laid, under a name of their own; the route stays failed and its own
    file is not written. Without the setting nothing is written. An older partial board does not pass for this run's."""
    import shutil

    class Laid(Planned):
        def fit(self, txt, base, cons, work, out, log):
            shutil.copyfile(base, out)
            return dict(super().fit(txt, base, cons, work, out, log), why=[{"net": "VP", "text": "Q1 -> Q2: no room"}])

        def final(self, out, cons, work, plan):
            self.short = False
    said = ["ground is cut in 2 pieces at 12.0,9.0"]
    r, out, _ = planned(tmp_path, monkeypatch, Laid(fail=said))
    part = os.path.splitext(out)[0] + ".supplies.kicad_pcb"
    assert r["status"] == "supplies failed" and r["supply_why"] == ["VP: Q1 -> Q2: no room"]
    assert "supplies_board" not in r and not os.path.exists(part) and not os.path.exists(out)
    r, out, log = planned(tmp_path, monkeypatch, Laid(fail=said), supplies_partial=True)
    assert r["status"] == "supplies failed" and r["supply_fail"] == said and not os.path.exists(out)
    assert r["supplies_board"] == part and os.path.exists(part) and os.path.exists(part[:-len("kicad_pcb")] + "kicad_pro")
    assert any("partial board" in ln and "no signal is routed" in ln for ln in log)
    r, out, _ = planned(tmp_path, monkeypatch, Laid(), supplies_partial=True)
    assert r["status"] == "ran" and os.path.exists(out) and not os.path.exists(part)


def test_an_rf_net_leaves_out_the_outer_layer_whose_width_is_another(tmp_path, monkeypatch):
    """The engine lays a net at one width. With 0.3 mm on the front, where its pads are, and 0.5 mm on the back for the same
    impedance, the back is no layer of the net; with nearly the same width on both it is."""
    from fluxplace import rfroute
    b = make(tmp_path, PG.two("R1", 3, 5, "ANT", "B") + PG.two("R2", 10, 5, "ANT", "B") + PG.two("R3", 6, 8, "B", "C"), (14, 10))
    for back, layers in ((0.5, "1"), (0.31, "129")):
        monkeypatch.setattr(rfroute, "widths", lambda board, c, nets, outer, back=back: {
            n: {"w": None, "layers": {"F.Cu": {"w": 0.3}, "B.Cu": {"w": back}}} for n in nets})
        row = {w[1]: w for w in lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"], "max_vias": 0}), "NET")[1]}["ANT"]
        assert float(row[3]) == 0.3 and row[11:] == ["0", layers], (back, row)


@needs_rust
def test_a_wide_track_leaves_a_tight_pad_thin_at_its_own_clearance_not_the_widest_of_the_board(tmp_path):
    """A net of 0.5 mm and 0.2 mm clearance ends on a small pad between two pads of other nets, 0.6 mm apart: only a thin track at
    that clearance reaches it. Another net of the board asks for 0.5 mm clearance. The thin piece at the pad was once laid at the
    widest clearance of the board, and the pad stayed open."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += ["NET A S 0.5 0.2 0 - 0", "NET H S 0.2 0.5 0 - 0", "NET X S 0.2 0.2 0 - 0", "NET Y S 0.2 0.2 0 - 0"]
    t += [f"PAD R1 1 A 1 0 0 10 10 {rect(10, 10, 0.2, 0.2)}", f"PAD R2 1 A 1 0 0 22 10 {rect(22, 10, 0.6, 0.6)}"]
    t += [f"PAD R3 1 H 1 0 0 4 3 {rect(4, 3, 0.6, 0.6)}", f"PAD R4 1 H 1 0 0 8 3 {rect(8, 3, 0.6, 0.6)}"]
    t += [f"PAD F1 1 X 3 0 0 10 10.8 {rect(10, 10.8, 1.2, 1.0)}", f"PAD F2 1 Y 3 0 0 10 9.2 {rect(10, 9.2, 1.2, 1.0)}"]
    r = engine(tmp_path, "\n".join(t) + "\n")[0]
    assert clean(r) and r["width_short"] == 0, r
    laid = segs(tmp_path, "A")
    thin = sum(math.hypot(s[2] - s[0], s[3] - s[1]) for s in laid if s[4] < 0.5)
    assert {s[4] for s in laid} == {0.2, 0.5} and thin <= 1.2 + 1e-6, laid


@needs_rust
def test_a_net_laid_first_is_not_laid_narrower_than_its_width(tmp_path):
    """A net of 0.5 mm through a slot of 0.8 mm in a wall on both layers. A plain net takes the next narrower width there. A net
    with a limit of vias has the width of its impedance: it stays open and is named, it is not laid at another width."""
    def slot(rule):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
        t += [f"NET A S 0.5 0.2 0 - 0{rule}", "NET W S 0.2 0.2 0 - 0", f"PAD R1 1 A 1 0 0 4 10 {rect(4, 10, 0.6, 0.6)}", f"PAD R2 1 A 1 0 0 26 10 {rect(26, 10, 0.6, 0.6)}"]
        return "\n".join(t + [f"PAD F1 1 W 3 0 0 15 5.1 {rect(15, 5.1, 1, 9)}", f"PAD F2 1 W 3 0 0 15 14.9 {rect(15, 14.9, 1, 9)}"]) + "\n"
    r = engine(tmp_path, slot(""))[0]
    assert r["open"] == r["sealed"] == 0 and min(s[4] for s in segs(tmp_path, "A")) == 0.4, r      # the widest that fits
    r = engine(tmp_path, slot(" 0 0 0 0 0"))[0]
    assert r["open"] == r["sealed"] == 1 and r["conflicts"] == r["rule_errors"] == 0 and not segs(tmp_path, "A"), r
    assert [n for n in r["notes"] if n.startswith("sealed A ")], r["notes"]


def box(x0, y0, x1, y1):
    return rect((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0)


def no_fill(tmp_path, layer):
    """-> the middle of every outline that keeps a pad out of the area of its net on this layer."""
    rows = [[float(v) for v in ln.split()[3:]] for ln in open(tmp_path / "h.sol") if ln.startswith(f"NOFILL {layer} ")]
    return [(round(sum(r[0::2]) / len(r[0::2]), 3), round(sum(r[1::2]) / len(r[1::2]), 3)) for r in rows]


@needs_rust
def test_two_vias_of_different_nets_keep_the_larger_of_their_two_clearances(tmp_path):
    """Two nets that both change the layer, one with 0.2 mm clearance and one with 0.5 mm. Vias may stand in one short slot between
    their pads and in the far part of the board. Two vias fit into the slot at 0.2 mm, not at 0.5 mm: one net goes the long way."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(10.5, 10, 21, 20)}"]
    t += ["NET A S 0.2 0.2 0 - 0", "NET B S 0.2 0.5 0 - 0"]
    t += [f"PAD R1 1 A 1 0 0 5 10 {rect(5, 10, 0.6, 0.6)}", f"PAD R1 2 A 2 0 0 5 8 {rect(5, 8, 0.6, 0.6)}"]
    t += [f"PAD R2 1 B 1 0 0 16 10 {rect(16, 10, 0.6, 0.6)}", f"PAD R2 2 B 2 0 0 16 8 {rect(16, 8, 0.6, 0.6)}"]
    # no via below y = 15, but for the middles from x = 10.0 to 10.9 on the row y = 10
    t += [f"AREA 1 0 3 {box(*b)}" for b in [(0, 0, 9.77, 15), (11.13, 0, 21, 15), (9.77, 0, 11.13, 9.77), (9.77, 10.23, 11.13, 15)]]
    r = engine(tmp_path, "\n".join(t) + "\n")[0]
    at = {n: [[float(v) for v in ln.split()[2:4]] for ln in open(tmp_path / "h.sol") if ln.startswith(f"VIA {n} ")] for n in "AB"}
    assert clean(r) and at["A"] and at["B"], (r, at)
    assert min(math.dist(a, b) for a in at["A"] for b in at["B"]) >= 0.45 + 0.5 - 1e-6, at


@needs_rust
def test_a_hole_in_an_area_takes_the_larger_clearance_of_the_two_nets(tmp_path):
    """Three drilled pads of other nets in a row across a narrow board, 0.9 mm apart, and ground pads on both sides of the row.
    At 0.13 mm clearance the ground of the planes passes between the pads. When the pads' nets or the ground ask for 0.5 mm, the
    holes round the pads close the row on every layer, and the ground on one side is cut off: that is said, not hidden."""
    def fence(pads, ground):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1"]
        t += [f"LOOP {rect(6, 2.8, 12, 5.6)}", f"NET GND G 0.13 {ground} 0 - 0"] + [f"NET W{i} S 0.13 {pads} 0 - 0" for i in range(3)]
        t += [f"PAD R{i} 1 GND 1 0 0 {x} 2.8 {rect(x, 2.8, 0.6, 0.6)}" for i, x in enumerate((2, 9, 10.5))]
        t += [f"PAD J{i} 1 W{i} 15 0.5 0 6 {y} {rect(6, y, 1.0, 1.0)}" for i, y in enumerate((0.9, 2.8, 4.7))]
        return "\n".join(t) + "\n"
    assert clean(engine(tmp_path, fence(0.13, 0.13))[0])
    for pads, ground in [(0.5, 0.13), (0.13, 0.5)]:
        r = engine(tmp_path, fence(pads, ground))[0]
        assert r["open"] > 0 and r["conflicts"] == r["rule_errors"] == 0, (pads, ground, r)
        assert [n for n in r["notes"] if n.startswith("open GND ")], r["notes"]


@needs_rust
def test_two_areas_that_meet_on_an_outer_layer_keep_the_gap_of_their_two_nets(tmp_path):
    """A drilled ground pin that needs all four spokes, and 1.4 mm beside it the pad of a supply with its own area on the front.
    Half way the two areas meet. At 0.13 mm clearance ground copper is left at the end of the spoke on that side. When one of the
    two nets asks for 0.5 mm, the ground stops before it and the pin is kept out of the area there. The 0.5 mm of a third net
    that is far away changes nothing."""
    def beside(supply, ground):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02 4", "LAYER F.Cu S 1"] + [f"LAYER In{i}.Cu P 1" for i in (1, 2, 3)]
        t += ["LAYER B.Cu S 1", f"LOOP {rect(12, 8, 24, 16)}", f"NET GND G 0.13 {ground} 0 - 0", f"NET VS P 0.13 {supply} 2 - 0"]
        t += ["NET VT P 0.13 0.5 2 - 0", f"PAD J1 1 GND 31 0.9 0 8 8 {rect(8, 8, 1.6, 1.6)}", f"PAD R1 1 VS 1 0 0 10.5 8 {rect(10.5, 8, 0.6, 0.6)}"]
        t += [f"PAD R2 1 VT 1 0 0 20 13 {rect(20, 13, 0.6, 0.6)}"]
        t += [f"PAD R3 1 GND 1 0 0 3 3 {rect(3, 3, 0.6, 0.6)}", f"PAD R4 1 GND 1 0 0 16 3 {rect(16, 3, 0.6, 0.6)}"]
        return "\n".join(t) + "\n"
    assert clean(engine(tmp_path, beside(0.13, 0.13))[0]) and no_fill(tmp_path, "F.Cu") == []
    for supply, ground in [(0.5, 0.13), (0.13, 0.5)]:
        assert clean(engine(tmp_path, beside(supply, ground))[0]) and no_fill(tmp_path, "F.Cu") == [(8.0, 8.0)], (supply, ground)


@needs_rust
def test_two_areas_that_meet_on_a_plane_keep_the_gap_of_their_two_nets(tmp_path):
    """Two drilled supply pins 3.6 mm apart that need all four spokes, each in the area of its net on the supply plane. The larger
    area steps back from where they meet. At 0.13 mm clearance its copper still reaches the end of the spoke on that side. When
    its net asks for 0.5 mm it does not, and the pin is kept out of the area there. The 0.5 mm of a third supply that is far
    away changes nothing."""
    def pins(large, third):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02 4", "LAYER F.Cu S 1"] + [f"LAYER In{i}.Cu P 1" for i in (1, 2, 3)]
        t += ["LAYER B.Cu S 1", f"LOOP {rect(12, 8, 24, 16)}", "NET GND G 0.13 0.13 0 - 0", f"NET VS P 0.13 {large} 0.5 - 0"]
        t += ["NET VT P 0.13 0.13 0.5 - 0", f"NET VU P 0.13 {third} 0.5 - 0"]
        t += [f"PAD J1 1 VS 31 0.9 0 14 8 {rect(14, 8, 1.6, 1.6)}", f"PAD J2 1 VT 31 0.9 0 17.6 8 {rect(17.6, 8, 1.6, 1.6)}"]
        t += [f"PAD R1 1 VS 1 0 0 4 4 {rect(4, 4, 0.6, 0.6)}", f"PAD R2 1 VT 1 0 0 21 12 {rect(21, 12, 0.6, 0.6)}"]
        t += [f"PAD R5 1 VU 1 0 0 6 11 {rect(6, 11, 0.6, 0.6)}"]
        t += [f"PAD R3 1 GND 1 0 0 3 13 {rect(3, 13, 0.6, 0.6)}", f"PAD R4 1 GND 1 0 0 16 3 {rect(16, 3, 0.6, 0.6)}"]
        return "\n".join(t) + "\n"
    assert clean(engine(tmp_path, pins(0.13, 0.5))[0]) and len(no_fill(tmp_path, "In2.Cu")) <= 1      # the via beside a drilled pin may cost a spoke
    assert clean(engine(tmp_path, pins(0.5, 0.13))[0]) and no_fill(tmp_path, "In2.Cu") == [(14.0, 8.0)]


def lone_pin(other):
    """A drilled ground pin that needs all four spokes, on a board with 0.13 mm clearance and ground planes inside, and one pad of
    another net on the front: `other` is the rest of its row, from the middle on."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02 4", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1"]
    t += [f"LOOP {rect(12, 8, 24, 16)}", "NET GND G 0.13 0.13 0 - 0", "NET X S 0.13 0.13 0 - 0", f"PAD J1 1 GND 15 0.9 0 8 8 {rect(8, 8, 1.6, 1.6)}"]
    t += [f"PAD R3 1 GND 1 0 0 3 3 {rect(3, 3, 0.6, 0.6)}", f"PAD R4 1 GND 1 0 0 16 3 {rect(16, 3, 0.6, 0.6)}", f"PAD F1 1 X 1 0 0 {other}"]
    return "\n".join(t) + "\n"


@needs_rust
def test_ground_on_an_outer_layer_passes_a_slot_that_is_wide_enough_at_the_clearance_of_its_nets(tmp_path):
    """The pad of the other net lies round the pin like a C. Through a slot of 0.55 mm the board's 0.13 mm clearance leaves
    0.29 mm of ground: the ground inside is joined to the rest and the pin keeps its spokes. The 0.2 mm gap of the planes would
    shut that slot. A slot of 0.4 mm is shut at 0.13 mm too: the ground inside holds nothing, and the pin is kept out of it."""
    def ring(slot):
        a, b = 8 - slot / 2, 8 + slot / 2
        c = [(5.6, 5.6), (10.4, 5.6), (10.4, a), (9.8, a), (9.8, 6.2), (6.2, 6.2), (6.2, 9.8), (9.8, 9.8), (9.8, b), (10.4, b), (10.4, 10.4), (5.6, 10.4)]
        return lone_pin(f"8 8 {len(c)} " + " ".join(f"{x} {y}" for x, y in c))
    assert clean(engine(tmp_path, ring(0.55))[0]) and no_fill(tmp_path, "F.Cu") == []
    assert clean(engine(tmp_path, ring(0.4))[0]) and no_fill(tmp_path, "F.Cu") == [(8.0, 8.0)]


@needs_rust
def test_a_pad_on_an_outer_layer_only_shuts_a_spoke_at_the_clearance_of_that_layer(tmp_path):
    """The pad of the other net is on the front only, 0.265 mm from the end of one spoke: more than the board's 0.13 mm clearance
    and half the narrowest copper, less than that with the 0.2 mm gap of the planes. The spoke counts and is kept free: the pin
    stays in the area. At 0.15 mm the spoke is shut: the pin is kept out there, and its own hole joins it to the other areas without a via."""
    def beside(far):
        x = 8 + 0.8 + 0.305 + far + 0.3
        return lone_pin(f"{x} 8 {rect(x, 8, 0.6, 0.6)}")
    r, _, vias = engine(tmp_path, beside(0.265))
    assert clean(r) and no_fill(tmp_path, "F.Cu") == [] and vias["GND"] == 2, (r, vias)
    r, _, vias = engine(tmp_path, beside(0.15))
    assert clean(r) and no_fill(tmp_path, "F.Cu") == [(8.0, 8.0)] and vias["GND"] == 2, (r, vias)


def test_loads_that_add_up_to_more_than_their_supply_are_named():
    c = {"power": {"VA": {"max_current_ma": 3000, "source": "U1"}, "VB": {"max_current_ma": 3000}},
         "dcdrop": [{"net": "VA", "from": "U1.1", "to": ["L1.1"], "current_a": 3.0},         # the source's own coil: the whole current, no load
                    {"net": "VA", "from": "U1.1", "to": ["U2.1"], "current_a": 2.0}, {"net": "VA", "from": "U1.1", "to": ["U3.1", "U4.1"], "current_a": 1.2},
                    {"net": "VB", "from": "U1.2", "to": ["U5.1"], "current_a": 3.0}]}
    assert PW.overcommitted(c) == [("VA", 3.0, pytest.approx(3.2))]
    assert [f["value"] for f in PW.check({}, c) if f["code"] == "POWER_OVERCOMMIT"] == [0.2]


@needs_rust
def test_a_run_that_is_stuck_says_where(tmp_path):
    """Two nets that have to cross on one layer: from round 10 on the place, the layer and both nets are named."""
    txt = tmp_path / "in.txt"
    pad = lambda ref, net, x, y: f"PAD {ref} 1 {net} 1 0 0 {x} {y} 4 {x - .2} {y - .2} {x + .2} {y - .2} {x + .2} {y + .2} {x - .2} {y + .2}\n"   # noqa: E731
    txt.write_text("RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02\nLAYER F.Cu S 1\nLOOP 4 0 0 10 0 10 10 0 10\n"
                   + "".join(f"NET {n} S 0.15 0.15 0 - 0 0\n" for n in ("NA", "NB"))
                   + pad("U1", "NA", .8, .8) + pad("U2", "NA", 9.2, 9.2) + pad("U3", "NB", .8, 9.2) + pad("U4", "NB", 9.2, .8))
    said = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "secs=5", "threads=1"], capture_output=True, text=True).stdout
    jam = next(ln for ln in said.splitlines() if "most overlap" in ln)
    assert "F.Cu" in jam and "NA NB" in jam


@needs_rust
def test_a_supply_too_wide_for_a_track_is_named_and_never_a_crash(tmp_path):
    """One plane only: a 20 A supply is laid as a track of 19 mm across 300 thin nets. More than 255 nets in one place end with a sentence;
    a large board lays 3 mm and says what is missing."""
    rng, n = random.Random(1), 300
    rows = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02"] + [f"LAYER {a} {k} 1" for a, k in (("F.Cu", "S"), ("In1.Cu", "P"), ("In2.Cu", "X"), ("B.Cu", "S"))]
    rows += ["LOOP 4 0 0 60 0 60 40 0 40", "NET GND G 0.13 0.13 0 - 0 0", "NET VBUS P 0.13 0.13 20 - 0 0"] + [f"NET N{i} S 0.13 0.13 0 - 0 0" for i in range(n)]

    def pad(ref, net, x, y, h=.15):
        rows.append(f"PAD {ref} 1 {net} 1 0 0 {x:.3f} {y:.3f} 4 " + " ".join(f"{x + a * h:.3f} {y + b * h:.3f}" for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))))
    for ref, net, x, y in (("Q1", "VBUS", 3, 20), ("Q2", "VBUS", 57, 20), ("Q3", "GND", 3, 30), ("Q4", "GND", 57, 30)):
        pad(ref, net, x, y, 1)
    for s in (0, 1):
        for j, i in enumerate(rng.sample(range(n), n)):
            pad(f"U{s}_{j}", f"N{i}", (12, 38)[s] + j % 20 * .5, 10 + j // 20 * .9)
    txt, heard = tmp_path / "in.txt", []
    txt.write_text("\n".join(rows) + "\n")
    with pytest.raises(RuntimeError, match="refused: more than 255 nets want the same place"):
        AR._run(AR.binary(), str(txt), str(tmp_path / "out"), {"threads": 1, "seconds": 5}, None, heard.append)
    assert any("CHECK: 1 planes" in ln and "VBUS 18.7 mm of 18.7" in ln for ln in heard)


@needs_rust
def test_with_two_planes_the_first_is_ground_and_the_second_carries_the_supplies(tmp_path):
    """Supplies were laid as tracks unless the board had three planes."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += ["NET GND G 0.13 0.13 0 - 0", "NET VS P 0.13 0.13 1 - 0", "NET VT P 0.13 0.13 1 - 0"]
    for i, (n, x, y) in enumerate((("VS", 4, 4), ("VS", 12, 6), ("VS", 5, 15), ("VT", 25, 4), ("VT", 20, 14), ("GND", 8, 10), ("GND", 26, 16))):
        t.append(f"PAD R{i} 1 {n} 1 0 0 {x} {y} {rect(x, y, 0.8, 0.8)}")
    r = engine(tmp_path, "\n".join(t) + "\n")[0]
    on = {(ln.split()[1], ln.split()[2]) for ln in open(tmp_path / "h.sol") if ln.startswith("ZONE ") and ln.split()[2].startswith("In")}
    assert clean(r) and {("VS", "In2.Cu"), ("VT", "In2.Cu"), ("GND", "In1.Cu")} <= on and not {("VS", "In1.Cu"), ("VT", "In1.Cu")} & on, (r, on)


@needs_rust
def test_a_large_board_gets_no_worse_from_the_room_it_gives_a_jam(tmp_path):
    """Two thousand pads: the count of conflicts may rise in the rounds that give a jam room, and what the run ends with is its best
    round and not its last one."""
    rng, rows = random.Random(3), ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(50, 30, 100, 60)}"]
    rows += [f"NET N{i} S 0.13 0.13 0 - 0" for i in range(1000)]
    for b in range(20):
        x, y = 5 + b % 10 * 9.5, 8 + b // 10 * 28
        for s in (0, 1):
            for j, i in enumerate(rng.sample(range(50), 50)):
                px, py = x + s * 5, y + j * 0.35
                rows.append(f"PAD U{b}_{s} {j} N{b * 50 + i} 1 0 0 {px:.3f} {py:.3f} {rect(px, py, 0.6, 0.18)}")
    txt, out, heard = tmp_path / "in.txt", tmp_path / "out", []
    txt.write_text("\n".join(rows) + "\n")
    r = AR._run(AR.binary(), str(txt), str(out), {"threads": 1, "seconds": 50}, None, heard.append)
    left = [tuple(map(int, m.groups())) for ln in heard for m in [re.search(r"route (\d+): laid \d+ in conflict (\d+) .*shut in (\d+)", ln)] if m]
    out = [int(m.group(1)) for ln in heard for m in [re.search(r"lifted: (\d+) connections", ln)] if m]
    assert left and out and r["conflicts"] == r["rule_errors"] == 0, (r, left)
    assert out[0] <= min([c + s for i, c, s in left if i >= 10] or [1000]), (out, left)
    # what was taken out is searched anew, with leave to push the others aside
    was, now = next(tuple(map(int, m.groups())) for ln in heard for m in [re.search(r"repair: \d+ nets with (\d+) open connections, \d+ with (\d+) after", ln)] if m)
    assert now < was and r["open"] <= now + 5, (was, now, r)


@needs_rust
def test_a_large_board_that_gains_no_more_goes_on_to_the_repair(tmp_path):
    """A search that has settled in a jam went on to its last second. It ends when a quarter of its time brought less than a
    tenth, and what is left of the time goes to the connections taken out: each is judged for itself, so the gain of one is not lost with
    the losses of the others, and the closing line names the stage that the limit ended."""
    rng, rows = random.Random(5), ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(170, 8, 340, 16)}"]
    rows += [f"NET N{i} S 0.2 0.2 0 - 0" for i in range(1020)]
    for b in range(17):
        for s, x in enumerate((2, 14)):
            for j, i in enumerate(rng.sample(range(60), 60)):
                px, py = 20 * b + x + (j % 2) * 0.9 * (1 - 2 * s), 1.2 + j // 2 * 0.46
                rows.append(f"PAD U{b}_{s} {j} N{b * 60 + i} 1 0 0 {px:.3f} {py:.3f} {rect(px, py, 0.6, 0.22)}")
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(rows) + "\n")
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=4", "secs=90", "seed=1"], capture_output=True, text=True).stdout
    assert "settled: the last quarter" in p and " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
    # as long as the price of an overlap still climbs, a slow stretch is no jam: the nets have not yet been asked the full price
    # (the log says it every few rounds only)
    assert float(re.findall(r"^route .* pres ([\d.]+)", p.split("settled:")[0], re.M)[-1]) > 20, p[-3000:]
    was, now = map(int, re.search(r"repair: \d+ nets with (\d+) open connections, \d+ with (\d+) after", p).groups())
    kept, tried = map(int, re.search(r"\((\d+) of (\d+) tries kept\)", p).groups())
    assert now < was and was - now >= kept > 0 and tried >= kept, p[-3000:]
    said = re.search(r"stopped on the time limit of 90 s, which ended (.*)", p)
    assert not said or "the search and" not in said[1] and "the search before it had settled" in said[1], said and said[0]


@needs_rust
def test_the_repair_joins_one_pin_of_a_net_at_a_time(tmp_path):
    """A net with several pins open was tried with all of them at once: that moved so many others that nothing of it was kept, and a
    net that was moved pushed for pins it had not had before. Five crowded boards, nets of 2 to 9 pins: about 360 left open, now 331."""
    left = 0
    for s in (2, 6, 10, 13, 18):
        rng, net, n = random.Random(s), [], 0
        pads = [(x + a, y + b) for x in (1.6, 4.8, 8, 11.2, 14.4) for y in (1.8, 4.6, 7.4, 10.2) for a in (-0.9, 0.9) for b in (-0.75, -0.25, 0.25, 0.75)]
        while len(net) < len(pads):
            net += [n] * min(rng.choice((2, 2, 2, 3, 4, 6, 9)), len(pads) - len(net))
            n += 1
        rng.shuffle(net)
        t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(8, 6, 16, 12)}"]
        t += [f"NET N{i} S 0.2 0.2 0 - 0" for i in range(n)]
        t += [f"PAD U{j // 8} {j % 8} N{i} 1 0 0 {x:.3f} {y:.3f} {rect(x, y, 0.6, 0.28)}" for j, ((x, y), i) in enumerate(zip(pads, net))]
        txt = tmp_path / f"in{s}.txt"
        txt.write_text("\n".join(t) + "\n")
        p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=1", "secs=10", "seed=1"], capture_output=True, text=True).stdout
        assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
        left += int(re.search(r"result .* open (\d+)", p)[1])
    assert left <= 346, left


def jam(s):
    """Rows of pins with more nets than fit; a third of them is left out: most of the others can be laid, some cannot."""
    rng, net, n = random.Random(s), [], 0
    pads = [(x + a, y + b) for x in (1.6, 4.8, 8, 11.2, 14.4) for y in (1.8, 4.6, 7.4, 10.2) for a in (-0.9, 0.9) for b in (-0.75, -0.25, 0.25, 0.75)]
    while len(net) < len(pads):
        net += [n] * min(rng.choice((2, 2, 2, 3, 4, 6)), len(pads) - len(net))
        n += 1
    net = [i if i % 3 else -1 for i in net]
    rng.shuffle(net)
    t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(8, 6, 16, 12)}"]
    t += [f"NET N{i} S 0.2 0.2 0 - 0" for i in range(n) if i % 3]
    t += [f"PAD U{j // 8} {j % 8} N{i} 1 0 0 {x:.3f} {y:.3f} {rect(x, y, 0.6, 0.28)}" for j, ((x, y), i) in enumerate(zip(pads, net)) if i > 0]
    return "\n".join(t) + "\n"


@needs_rust
def test_the_repair_trades_an_open_net_for_one_that_was_tried_less_often(tmp_path):
    """The repair kept a try only when fewer nets were open after it: the same nets were tried in vain again and again, each in a place without
    room. With `trade` the open one moves on to where there may be room. Six crowded boards: 159 left open without, 139 with it. A run ends by
    the clock, so one board alone says nothing (three gave a tie once), and all run at the same time: the load is the same with and without."""
    boards, left, traded = (4, 9, 21, 2, 7, 13), {0: 0, 1: 0}, {0: 0, 1: 0}
    for s in boards:
        (tmp_path / f"{s}.txt").write_text(jam(s))

    def run(a):
        s, k = a
        return k, subprocess.run([AR.binary(), str(tmp_path / f"{s}.txt"), str(tmp_path / f"out{s}-{k}"), "threads=1", "secs=20", "seed=1", f"trade={k}"],
                                 capture_output=True, text=True).stdout
    AR.binary()
    for k, p in ThreadPoolExecutor(12).map(run, [(s, k) for s in boards for k in left]):
        assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
        traded[k] += sum(int(x) for x in re.findall(r"(\d+) open nets traded", p))
        left[k] += int(re.search(r"result .* open (\d+)", p)[1])
    assert traded[0] == 0 < traded[1] and left[1] < left[0], (traded, left)


def away(x, y, ax, ay, bx, by):
    """The distance of a point from a straight piece of track."""
    dx, dy = bx - ax, by - ay
    t = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy or 1)))
    return ((x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2) ** 0.5


def placed(s, n=8, share=0.35, reach=2):
    """n by n blocks of eight fine pins on eight layers; most nets join neighbours, as on a placed board: nearly all of it can be laid."""
    rng, net, k = random.Random(s), {}, 0
    cx, cy = [1.6 + 2.1 * i for i in range(n)], [1.6 + 3.0 * i for i in range(n)]
    w, h = cx[-1] + 1.6, cy[-1] + 1.6
    pads = [(i, j, x + a, y + b) for i, x in enumerate(cx) for j, y in enumerate(cy) for a in (-0.6, 0.6) for b in (-0.75, -0.25, 0.25, 0.75)]
    order = list(range(len(pads)))
    rng.shuffle(order)
    left = set(order)
    for q in order:
        if q not in left:
            continue
        left.discard(q)
        if rng.random() > share:
            continue
        r, p = reach if rng.random() < 0.85 else n, pads[q]
        near = [o for o in left if abs(pads[o][0] - p[0]) <= r and abs(pads[o][1] - p[1]) <= r and pads[o][:2] != p[:2]]
        for o in rng.sample(sorted(near), min(rng.choice((1, 1, 1, 1, 2, 3)), len(near))):
            net[q] = net[o] = k
            left.discard(o)
        k += q in net
    t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02"] + [f"LAYER {x} S 1" for x in ["F.Cu"] + [f"In{i}.Cu" for i in range(1, 7)] + ["B.Cu"]]
    t += [f"LOOP {rect(w / 2, h / 2, w, h)}"] + [f"NET N{i} S 0.13 0.13 0 - 0" for i in range(k)]
    t += [f"PAD U{j // 8} {j % 8} N{net[j]} 1 0 0 {pads[j][2]:.3f} {pads[j][3]:.3f} {rect(pads[j][2], pads[j][3], 0.6, 0.28)}" for j in sorted(net)]
    return "\n".join(t) + "\n"


@needs_rust
def test_the_repair_opens_a_shut_in_pin_as_a_step_of_its_own(tmp_path):
    """A try of the repair counted only when a whole connection was joined. A pin shut in by tracks needs others to move at its own end, on the way
    and at the far end: too many for one try, so nothing was kept and the same nets stayed open for good. With `outs` its way to a via is kept by
    itself. Twelve boards, for a run ends by the clock: about a third fewer are left open with it. No track or via that joins nothing may stay in the result, with or without."""
    boards, left, opened, loose = range(1, 13), {0: 0, 1: 0}, {0: 0, 1: 0}, {0: 0, 1: 0}
    for s in boards:
        (tmp_path / f"{s}.txt").write_text(placed(s))

    def run(a):
        s, k = a
        out = tmp_path / f"out{s}-{k}"
        p = subprocess.run([AR.binary(), str(tmp_path / f"{s}.txt"), str(out), "threads=1", "secs=20", "seed=1", "trade=1", f"outs={k}"],
                           capture_output=True, text=True).stdout
        return s, k, p, out.read_text()
    AR.binary()
    for s, k, p, o in ThreadPoolExecutor(12).map(run, [(s, k) for s in boards for k in left]):
        assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
        opened[k] += sum(int(x) for x in re.findall(r"(\d+) pins opened", p))
        left[k] += int(re.search(r"result .* open (\d+)", p)[1])
        rows = [x.split() for x in o.splitlines()]
        segs = [(r[1], r[2], *map(float, r[3:7])) for r in rows if r and r[0] == "SEG"]
        vias = [(r[1], float(r[2]), float(r[3])) for r in rows if r and r[0] == "VIA"]
        pads = [(r[3], float(r[7]), float(r[8])) for r in map(str.split, placed(s).splitlines()) if r[0] == "PAD"]
        assert len(vias) == len(set(vias))
        for n, x, y in vias:        # a via belongs to copper of its net on two layers at least
            on = {q[1] for q in segs if q[0] == n and away(x, y, *q[2:]) < 0.02}
            loose[k] += len(on | {"F.Cu" for q in pads if q[0] == n and abs(q[1] - x) < 0.35 and abs(q[2] - y) < 0.19}) < 2
    assert opened[0] == 0 < opened[1] and left[1] < left[0] and loose == {0: 0, 1: 0}, (opened, left, loose)


@needs_rust
def test_a_slanting_track_keeps_its_distance_from_a_corner_of_the_board(tmp_path):
    """The distance to the edge was asked at the nodes only: a track that goes slantwise past an inner corner is nearer to it between two
    nodes, and one stood 0.004 mm too near.  The corner is moved in steps of a tenth of the grid, so that some of them meet the case."""
    for k in range(10):
        c = 6 + 0.02 * k
        t = ["RULE 0.2 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", f"LOOP 6 0 {c} {c} {c} {c} 0 14 0 14 14 0 14", "NET A S 0.2 0.2 0 - 0",
             f"PAD U1 1 A 1 0 0 0.8 7 {rect(0.8, 7, 0.4, 0.4)}", f"PAD U2 1 A 1 0 0 7 0.8 {rect(7, 0.8, 0.4, 0.4)}"]
        (tmp_path / "in.txt").write_text("\n".join(t) + "\n")
        p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=1", "secs=3", "seed=1"], capture_output=True, text=True).stdout
        assert " rule_errors 0 " in p and re.search(r"result .* open 0 ", p), (k, p[-1500:])


@needs_rust
def test_a_pair_is_not_given_up_for_single_nets(tmp_path):
    """The long lines of a pair cross the most others.  Where a board has no room for all nets they were the first to be taken out, and
    the short single nets kept the lanes: 22 of the 40 pair lines of these boards stayed open.  Now 3, with as many open in all."""
    left = {0: [0, 0], 1: [0, 0]}
    for s in (1, 2, 5):
        rng, blocks = random.Random(s), [(f"P{k}+", f"P{k}-") for k in range(4)] + [(f"N{i}",) for i in range(42)]
        t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(10, 7, 20, 14)}"]
        t += [f"NET {n} S 0.2 0.2 0 {b[1 - i] if len(b) > 1 else '-'} {0.2 if len(b) > 1 else 0}" for b in blocks for i, n in enumerate(b)]
        for side, x in enumerate((2, 18)):
            rng.shuffle(blocks)
            for j, n in enumerate(n for b in blocks for n in b):
                px, py = x + (j % 2) * 0.9 * (1 - 2 * side), 1.2 + j // 2 * 0.46
                t.append(f"PAD U{side} {j} {n} 1 0 0 {px:.3f} {py:.3f} {rect(px, py, 0.6, 0.22)}")
        (tmp_path / "in.txt").write_text("\n".join(t) + "\n")
        for k in left:
            p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=1", "secs=12", "seed=1", f"pairs={k}"], capture_output=True, text=True).stdout
            assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
            left[k][0] += int(re.search(r"result .* open (\d+)", p)[1])
            left[k][1] += len(set(re.findall(r"^sealed (P\S+)", (tmp_path / "out.report.txt").read_text(), re.M)))
    assert left[1][1] * 2 < left[0][1] and left[1][0] <= left[0][0] + 8, left        # the time limit cuts the repair: 5 more were seen on a full computer


@needs_rust
def test_a_board_with_open_nets_is_gone_on_with_from_what_it_has(tmp_path):
    """An earlier result with open connections was no start: its unfinished nets were searched anew all at once, and what the repair
    had won was lost.  Now each is laid as far as it was, and the repair goes on from the same number of open connections."""
    for s in (2, 13):
        text, left = jam(s), []
        for more in ("", None):
            (tmp_path / "in.txt").write_text(text + (as_planned(tmp_path / "out") if more is None else more))
            p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=1", "secs=6", "seed=1", "on=1"], capture_output=True, text=True).stdout
            assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
            left.append(int(re.search(r"result .* open (\d+)", p)[1]))
        begun = re.search(r"the earlier board goes on: (\d+) connections open", p)
        assert begun and int(begun[1]) == left[0] > 0 and left[1] <= left[0] and "route 0" not in p, (left, p[:1500])


@needs_rust
def test_going_on_from_an_earlier_board_joins_the_supply_pins_again_first(tmp_path):
    """The plan holds no way for the pins of the areas, and going on left them bare until after the repair: the moved nets took the
    ground of their vias, and on a large board no time was left to look for new ones.  The signals gained, the board as a whole lost."""
    t = jam(2).split("\n")
    at = next(i for i, r in enumerate(t) if r.startswith("LAYER B.Cu"))
    t[at:at] = ["LAYER In1.Cu P 1", "LAYER In2.Cu P 1"]
    t.insert(next(i for i, r in enumerate(t) if r.startswith("NET ")), "NET GND G 0.2 0.2 0 - 0")
    has = {tuple(r.split()[1:3]) for r in t if r.startswith("PAD ")}
    seats = [(x + a, y + b) for x in (1.6, 4.8, 8, 11.2, 14.4) for y in (1.8, 4.6, 7.4, 10.2) for a in (-0.9, 0.9) for b in (-0.75, -0.25, 0.25, 0.75)]
    ground = [f"PAD U{j // 8} {j % 8} GND 1 0 0 {x:.3f} {y:.3f} {rect(x, y, 0.6, 0.28)}" for j, (x, y) in enumerate(seats) if (f"U{j // 8}", str(j % 8)) not in has]
    text, out = "\n".join(r for r in t if r) + "\n" + "\n".join(ground) + "\n", []
    for more in ("", None):
        (tmp_path / "in.txt").write_text(text + ("" if more == "" else "\n".join(r for r in as_planned(tmp_path / "out").split("\n") if " GND " not in f"{r} " and not r.startswith("TRACE GND")) + "\n"))
        p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=1", "secs=8", "seed=1", "on=1"], capture_output=True, text=True).stdout
        assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
        out.append((int(re.search(r"result .* open (\d+)", p)[1]), [int(x) for x in re.findall(r"^areas 0: .* (\d+) pins cut off", p, re.M)][0]))
    said = re.search(r"goes on: (\d+) of (\d+) supply pins joined to their areas again", p)
    assert said and int(said[2]) == len(ground) and int(said[1]) >= 0.9 * len(ground), p[:2000]
    assert out[1][0] <= out[0][0] and out[1][1] <= out[0][1] + 0.1 * len(ground), out


@needs_rust
def test_a_large_board_that_goes_on_keeps_more_time_for_its_supplies(tmp_path):
    """The repair of a board that goes on took 85 % of the time and gained next to nothing in the last third of it, while the supplies
    the areas had left in pieces were still being joined when the time ran out: the open pieces were a seventh of all that was open."""
    rows = [(x, y) for x in range(34) for y in range(32)]                   # 1,088 short nets: more than 2,000 pads, laid in seconds
    pads = [p for i, (x, y) in enumerate(rows) for p in ((f"R{i}", f"N{i}", 1 + 2 * x, 1 + y, 0.3, 0.3), (f"C{i}", f"N{i}", 2 + 2 * x, 1 + y, 0.3, 0.3))]
    text, said = two((70, 34), {f"N{i}": (0.2, 0.2, 0) for i in range(len(rows))}, pads), []
    for more in ("", None):
        (tmp_path / "in.txt").write_text(text + (as_planned(tmp_path / "out") if more is None else more))
        p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=2", "secs=60", "seed=1"], capture_output=True, text=True).stdout
        assert " conflicts 0 " in p and " open 0 " in p, p[-2000:]
        said.append(int(re.search(r"time: the last (\d+) % are kept", p)[1]))
    assert said[0] < said[1], said


@needs_rust
def test_a_repair_that_gains_no_more_lays_a_small_square_anew(tmp_path):
    """Moving one net after the other out of the way came to an end with time left.  Then all copper round an open pin is laid anew
    together, and that finds ways the other could not; the number it prints is the one of the result, and nothing overlaps."""
    won = 0
    for s in (2, 13, 7):
        (tmp_path / "in.txt").write_text(jam(s))
        p = subprocess.run([AR.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out"), "threads=1", "secs=40", "seed=1"], capture_output=True, text=True).stdout
        assert " conflicts 0 " in p and " rule_errors 0 " in p, p[-3000:]
        won += sum(int(x) for x in re.findall(r"laid anew for each, (\d+) better", p))
        assert int(re.search(r"repair: .* with (\d+) after", p)[1]) >= int(re.search(r"result .* open (\d+)", p)[1])
    assert won > 0


@needs_rust
def test_a_board_without_room_for_all_nets_comes_out_clean_with_some_left_open(tmp_path):
    """Overlaps that were left at the end of the time stood in the result, and no board was written."""
    rng = random.Random(5)
    t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(8, 8, 16, 16)}"]
    t += [f"NET N{i} S 0.2 0.2 0 - 0" for i in range(60)]
    for s, x in enumerate((2, 14)):
        for j, i in enumerate(rng.sample(range(60), 60)):
            px, py = x + (j % 2) * 0.9 * (1 - 2 * s), 1.2 + j // 2 * 0.46
            t.append(f"PAD U{s} {j} N{i} 1 0 0 {px:.3f} {py:.3f} {rect(px, py, 0.6, 0.22)}")
    txt, out = tmp_path / "in.txt", tmp_path / "out"
    txt.write_text("\n".join(t) + "\n")
    r = AR._run(AR.binary(), str(txt), str(out), {"threads": 2, "seconds": 8}, None, None)
    assert r["conflicts"] == 0 and r["rule_errors"] == 0 and 0 < r["open"] < 50, r
    full = open(str(out) + ".report.txt").read().splitlines()
    assert sum(ln.startswith("sealed N") and " at " in ln for ln in full) == r["sealed"] and full[0].startswith("#")


@needs_rust
def test_a_track_keeps_off_the_hole_of_a_pad_with_a_thin_ring_and_an_oval_hole_is_oval(tmp_path):
    base = ["RULE 0.1 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", f"LOOP {rect(10, 5, 20, 10)}", "NET A S 0.13 0.1 0 - 0", "NET G S 0.13 0.1 0 - 0",
            f"PAD R1 1 A 1 0 0 2 5 {rect(2, 5, 0.6, 0.6)}", f"PAD R2 1 A 1 0 0 18 5 {rect(18, 5, 0.6, 0.6)}"]
    near = lambda: min(math.hypot(10 - x, 4.285 - y) for ln in open(tmp_path / "h.sol") if ln.startswith("SEG A ") for w in [list(map(float, ln.split()[3:7]))]     # noqa: E731
                       for k in range(201) for x, y in [(w[0] + (w[2] - w[0]) * k / 200, w[1] + (w[3] - w[1]) * k / 200)])
    r = engine(tmp_path, "\n".join(base + [f"PAD J1 1 G 1 1.000 0 10 4.285 {rect(10, 4.285, 1.1, 1.1)}"]) + "\n")[0]
    assert clean(r) and near() >= 0.5 + 0.25 + 0.065 - 0.002, (r, near())
    # 1.65 mm long and 0.65 mm wide: beside its long side there is room
    r = engine(tmp_path, "\n".join(base + [f"PAD J1 1 G 1 1.650:0.650:1.0000:0.0000 0 10 4.285 {rect(10, 4.285, 2.05, 1.05)}"]) + "\n")[0]
    assert clean(r) and near() < 1.1, (r, near())


@needs_rust
def test_a_supply_in_two_pieces_says_where_the_gap_is(tmp_path):
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    t += ["NET GND G 0.13 0.13 0 - 0", "NET VS P 0.13 0.13 4 - 0", f"AREA 1 1 15 {rect(24, 10, 8, 8)}"]
    for p, n, x, y in (("U1", "VS", 5, 8), ("U1", "VS", 5, 12), ("U2", "VS", 24, 8.6), ("U2", "VS", 24, 11.4), ("R1", "GND", 5, 4), ("R2", "GND", 12, 4)):
        t.append(f"PAD {p} {y} {n} 1 0 0 {x} {y} {rect(x, y, 2, 2)}")
    said = [ln for ln in engine(tmp_path, "\n".join(t) + "\n")[0]["notes"] if ln.startswith("width VS")]
    assert said and "TORN" in said[0] and "U2" in said[0] and "around 0.0,0.0" not in said[0], said


@needs_rust
def test_a_slanted_track_keeps_off_the_corner_of_a_forbidden_area(tmp_path):
    """The two points of a slanted step both kept their distance and the step between them passed over the corner."""
    for e in (10.06, 10.07):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", "LAYER F.Cu S 1", f"LOOP {rect(10, 10, 20, 20)}", "NET A S 0.1 0.1 0 - 0", f"AREA 0 1 1 4 {e} {e} {e} 19 19 19 19 {e}"]
        t += [f"PAD A{k} 1 A 1 0 0 {x} {y} {rect(x, y, 0.4, 0.4)}" for k, (x, y) in enumerate(((16.1, 4), (4, 16.1)))]
        r = engine(tmp_path, "\n".join(t) + "\n")[0]
        assert clean(r) and segs(tmp_path, "A"), r
        for ln in open(tmp_path / "h.sol"):
            if ln.startswith("SEG "):
                x1, y1, x2, y2 = map(float, ln.split()[3:7])
                near = min(math.hypot(max(e - x1 - (x2 - x1) * k / 200, 0), max(e - y1 - (y2 - y1) * k / 200, 0)) for k in range(201))
                assert near >= 0.05 - 1e-3, (e, ln)


@needs_rust
def test_a_grid_that_wastes_room_is_named(tmp_path):
    """Tracks of 0.13 mm with gaps of 0.13 mm on a grid of 0.05 mm take 0.30 mm each: slow, and a seventh of the board is lost."""
    for grid, said in ((0.05, 1), (0.1, 1), (0.13, 0), (0.065, 0)):
        log = []
        engine(tmp_path, wall("-1 0").replace("RULE 0.1 ", f"RULE {grid} ", 1).replace(" S 0.2 0.2 ", " S 0.13 0.13 "), seconds=5, log=log.append)
        named = [ln for ln in log if "CHECK: grid_mm" in ln]
        assert len(named) == said and all("grid_mm 0.13 wastes nothing" in ln for ln in named), (grid, log[:4])


def test_a_board_with_much_left_open_is_not_fitted_and_its_check_does_not_fill_again():
    """Every full check of a large board fills all its areas again, a quarter of an hour each on one of 5,000 parts."""
    assert AR.many_open({"open": 101}) and not AR.many_open({"open": 100}) and not AR.many_open({})
    large = {"open": 101, "tracks": 15000, "vias": 6000}
    assert AR.far_from_done(large) and not AR.far_from_done(dict(large, open=100)) and not AR.far_from_done(dict(large, vias=600))


@needs_rust
def test_a_pin_the_fixed_copper_shuts_in_is_said_and_a_movable_one_is_not(tmp_path):
    """walled() asks what no router can make: a pin inside a ring of locked copper, not one inside a ring that is laid again."""
    one = lambda ref, x, y, net: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.3, 0.3)])                               # noqa: E731
    ring = [(4.2, 4.2), (5.8, 4.2), (5.8, 5.8), (4.2, 5.8), (4.2, 4.2)]
    body = one("R1", 5, 5, "SIG") + one("R2", 12, 5, "SIG") + one("R3", 5, 4.2, "W") + one("R4", 12, 8, "W")
    for lock in ("(locked yes) ", ""):
        wall = "".join(f'(segment (start {a} {b}) (end {c} {d}) (width 0.2) {lock}(layer "{la}") (net "W"))\n'
                       for (a, b), (c, d) in zip(ring, ring[1:]) for la in ("F.Cu", "B.Cu"))
        b = make(tmp_path, body + wall, (16, 10), layers=2)
        assert AR.walled(b, cons()) == ({"SIG"} if lock else set())
        assert AR.walled(b, cons(), out=["SIG"]) == set()


@needs_rust
def test_an_rf_net_is_laid_at_its_very_width(tmp_path):
    """0.178 mm for 50 ohm was laid as 0.2 mm, the next step of the width ladder, and no longer fitted between its neighbours."""
    c = cons()
    b = crossing(tmp_path)
    txt, sol = str(tmp_path / "in.txt"), str(tmp_path / "out.sol")
    AR.export(b, txt, c)
    with open(txt) as f:
        rows = [ln.split() for ln in f]
    for w in rows:
        if w[:2] == ["NET", "A"]:
            w[3:] = ["0.2780", *w[4:9], "0", "0", "2", "3"]                              # at most 2 vias, on both layers
    with open(txt, "w") as f:
        f.write("\n".join(" ".join(w) for w in rows) + "\n")
    AR.solve(txt, sol, AR.config(c))
    with open(sol) as f:
        assert {w[7] for w in map(str.split, f) if w[:2] == ["SEG", "A"]} == {"0.2780"}


@needs_rust
def test_twins_with_the_same_ends_do_not_take_the_same_way_for_ever(tmp_path):
    """Twins at one corner come apart long before the time is up. A guard only: the fault (two nets on one way for 70 mm, laid at the
    same moment round after round) was seen and measured on a crowded real board, see the ledger. This engine takes 31 to 37 rounds on a
    free computer; which nets meet hangs on the load, and 82 were seen on a full one."""
    one = lambda ref, x, y, net: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.3, 0.3)])                               # noqa: E731
    body, wall = "", ""
    for i in range(24):                                  # 24 lanes, in each two nets that both want the inner corner of one gap
        y = 2 + 3.0 * i
        body += "".join(one(f"{s}{i}{k}", x, y + 0.6 * k, f"N{i}{k}") for s, x in (("L", 3), ("R", 57)) for k in (0, 1))
        wall += "".join(f'(segment (start 30 {y - 0.9:.2f}) (end 30 {y + 0.75:.2f}) (width 0.2) (locked yes) (layer "{la}") (net "W"))\n'
                        f'(segment (start 3 {y - 0.9:.2f}) (end 57 {y - 0.9:.2f}) (width 0.2) (locked yes) (layer "{la}") (net "W"))\n' for la in ("F.Cu", "B.Cu"))
    b = make(tmp_path, body + one("W1", 30, 1.1, "W") + one("W2", 40, 1.1, "W") + wall, (60, 76), layers=2)
    r, _, _ = run(b, tmp_path, dict(cons(), flow={"autoroute": {"enable": True, "threads": 8, "seconds": 40}}))
    assert r["status"] == "ran" and r["conflicts"] == 0 and r["open"] == 0 and r["rounds"] < 150


def test_a_declared_pair_without_an_underscore_is_laid_as_a_pair(tmp_path):
    """LINK_RXP / LINK_RXN under [pairs.LINK_] went to the engine as two nets of their own and came back with uneven legs."""
    b = make(tmp_path, PG.two("R1", 3, 3, "LINK_RXP", "LINK_RXN") + PG.two("R2", 12, 3, "LINK_RXP", "LINK_RXN"), (16, 8), layers=2)
    for c, mate in ((cons(), "-"), (dict(cons(), pairs={"LINK_": {"gap_mm": 0.25}}), "LINK_RXN")):
        _, rows = lines(b, tmp_path, c, "NET")
        assert next(w[6] for w in rows if w[1] == "LINK_RXP") == mate


@needs_rust
@needs_cli
def test_tracks_keep_off_the_copper_ring_of_a_hole_that_is_not_plated(tmp_path):
    """A mounting hole of 1 mm in a copper ring of 5 mm: only the hole was known, and the straight way ran over the ring."""
    ring = PG.fp("H1", 12, 8, ['(pad "" np_thru_hole circle (at 0 0) (size 5 5) (drill 1) (layers "*.Cu" "*.Mask"))']).replace('"Reference" "H1"', '"Reference" "H1" (at 0 0) (layer "F.Fab")')
    one = lambda ref, x: PG.fp(ref, x, 9.5, [PG.pad("1", 0, 0, "A", 0.6, 0.6)])                            # noqa: E731
    b = rules(make(tmp_path, ring + one("R1", 4) + one("R2", 20), (24, 16), layers=2))
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and violations(out) == ({}, 0)


def inner(board, tmp_path, c, *opts):
    """The engine alone with its inner settings, those a large board gets by its size: (the lines it says, the tracks and vias it lays)."""
    txt, sol = str(tmp_path / "x.txt"), str(tmp_path / "x.sol")
    r = AR.export(board, txt, c)
    assert "refuse" not in r, r
    said = subprocess.run([AR.binary(), txt, sol, "threads=1", "secs=300", "seed=1", *opts], capture_output=True, text=True, check=True).stdout
    return said, open(sol).read()


@needs_rust
def test_nets_searched_in_the_corridors_of_a_plan_are_all_joined(tmp_path):
    """A large board is planned on coarse squares first and every net searches in its corridor: nothing may be lost by it."""
    b = supplies(tmp_path)
    said, _ = inner(b, tmp_path, cons(("In2.Cu", "In5.Cu")), "coarse=1")
    assert re.search(r"search corridors: [1-9]\d* nets", said), said
    assert re.search(r"conflicts 0 sealed 0 ", said), said


@needs_rust
def test_a_pin_walled_in_by_fixed_copper_is_left_out_of_the_search_and_stays_an_open_connection(tmp_path):
    """Its net has two other pins: they are joined, and the third is counted as open."""
    ring = "".join(f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.3) (locked yes) (layer "{n}") (net "W"))\n' for n in ("F.Cu", "B.Cu")
                   for x0, y0, x1, y1 in ((1, 3, 5, 3), (5, 3, 5, 7), (5, 7, 1, 7), (1, 7, 1, 3)))
    b = make(tmp_path, PG.two("R1", 3, 5, "A", "B") + PG.two("R2", 10, 3, "A", "C") + PG.two("R3", 10, 8, "A", "D") + ring, (14, 10), layers=2)
    said, _ = inner(b, tmp_path, cons(), "walled=1")
    assert "left out of the search: 1 pins" in said, said
    assert re.search(r"conflicts 0 sealed 1 .*open 1 ", said), said


@needs_rust
def test_every_pin_that_has_to_change_layer_keeps_a_via_place(tmp_path):
    """The places are held while the others are laid and given back in the end: the same board is joined as completely with them."""
    b = supplies(tmp_path)
    said, _ = inner(b, tmp_path, cons(("In2.Cu", "In5.Cu")), "coarse=1", "places=1")
    m = re.search(r"via places kept for (\d+) pins, (\d+) have none", said)
    assert m and int(m[1]) > 10 * int(m[2]), said
    assert re.search(r"conflicts 0 sealed 0 ", said), said


@needs_rust
def test_a_shut_in_pin_keeps_the_place_in_its_own_pad_where_holes_are_filled(tmp_path):
    """The pad itself was never taken for a place, as it is not free ground: the pins that need it most kept none."""
    def box(ref, x):
        return [f"PAD {ref} {i} W 1 0 0 {a} {b} {rect(a, b, c, d)}" for i, (a, b, c, d) in enumerate(((x, 9.05, 2.4, 0.5), (x, 10.95, 2.4, 0.5), (x - 0.95, 10, 0.5, 2.4), (x + 0.95, 10, 0.5, 2.4)), 1)]
    kept = {}
    for more in ((), ("INPAD",)):
        t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10", *more, "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}", "NET A S 0.2 0.13 0 - 0", "NET W P 0.2 0.13 0 - 0"]
        t += [f"PAD {r} 1 A 1 0 0 {x} 10 {rect(x, 10, 1, 1)}" for r, x in (("R1", 8), ("R2", 22))]
        (tmp_path / "p.txt").write_text("\n".join(t + box("F1", 8) + box("F2", 22)) + "\n")
        said = subprocess.run([AR.binary(), str(tmp_path / "p.txt"), str(tmp_path / "p.sol"), "threads=1", "secs=20", "places=1"], capture_output=True, text=True, check=True).stdout
        kept[more] = tuple(map(int, re.search(r"via places kept for (\d+) pins, (\d+) have none", said).groups()))
    assert kept[()][1] - kept[("INPAD",)][1] == 2 == kept[("INPAD",)][0] - kept[()][0], kept


@needs_rust
def test_pins_that_trade_via_places_find_the_others_again_after_a_try_that_failed(tmp_path):
    """Two fields of pins with too few places round them: a trade that fails puts the others back under a new number, and the next try, which
    knew the old one, ended the run."""
    rng, rows = random.Random(1), ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(15, 10, 30, 20)}"]
    rows += [f"NET N{i} S 0.13 0.13 0 - 0" for i in range(64)]
    for s, x in enumerate((4, 20)):
        for j, i in enumerate(rng.sample(range(64), 64)):
            px, py = x + j % 8 * 0.45, 5 + j // 8 * 0.45
            rows.append(f"PAD U{s} {j} N{i} 1 0 0 {px:.3f} {py:.3f} {rect(px, py, 0.25, 0.25)}")
    (tmp_path / "t.txt").write_text("\n".join(rows) + "\n")
    p = subprocess.run([AR.binary(), str(tmp_path / "t.txt"), str(tmp_path / "t.sol"), "threads=1", "secs=2", "places=1"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert int(re.search(r"via places: (\d+) pins got one after others had moved on", p.stdout)[1]) >= 5, p.stdout


@needs_rust
def test_the_last_searches_of_a_round_are_called_off_and_no_net_is_lost_by_it(tmp_path):
    """One long search let all other threads wait for minutes. The slow ones go first, and the last are called off: their nets keep the way
    they had and are searched again in the next round. The wall over both layers leaves net L half a board to look through from either pin,
    round after round, whatever else the computer is doing; the other nets all find their way."""
    rng, rows = random.Random(3), ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(60, 60, 120, 120)}", "NET W P 0.2 0.13 0 - 0", "NET L S 0.13 0.13 0 - 0"]
    rows += [f"NET N{i} S 0.13 0.13 0 - 0" for i in range(32)]
    for s, x in enumerate((4, 9)):
        for j, i in enumerate(rng.sample(range(32), 32)):
            rows.append(f"PAD U{s} {j} N{i} 1 0 0 {x + j % 2} {5 + j * 0.5:.3f} {rect(x + j % 2, 5 + j * 0.5, 0.6, 0.25)}")
    rows += [f"PAD {r} 1 L 1 0 0 {x} 100 {rect(x, 100, 0.3, 0.3)}" for r, x in (("R1", 20), ("R2", 100))]
    rows += [f"PAD F1 {i} W {m} 0 0 60 60 {rect(60, 60, 1, 120)}" for i, m in enumerate((1, 2))]
    (tmp_path / "s.txt").write_text("\n".join(rows) + "\n")
    end = {}
    for slug in (0, 5):
        said = subprocess.run([AR.binary(), str(tmp_path / "s.txt"), str(tmp_path / "s.sol"), "threads=4", "secs=15", f"slug={slug}", "walled=0"], capture_output=True, text=True, check=True).stdout
        off = [int(n) for n in re.findall(r"slow searches, (\d+) called off so far", said)]
        assert bool(off and off[-1]) == (slug > 0), said
        end[slug] = tuple(map(int, re.search(r"result conflicts (\d+) .*rule_errors (\d+) open (\d+) ", said).groups()))
    assert end[0] == end[5] == (0, 0, 1), end


@needs_rust
def test_a_kept_via_place_can_be_worth_a_way_round(tmp_path):
    """The short way of net X on the back is a lane between two blocks of copper, and every via place of a pin on the front lies in that lane. At
    the plain toll X takes the lane; with `guard` the place costs a share of the price of an overlap and X goes round the blocks."""
    wall = "".join(f'(segment (start 7 {y}) (end 13 {y}) (width 3) (locked yes) (layer "B.Cu") (net "W"))\n' for y in (7.3, 11.7))
    one = lambda ref, x, y, net, **k: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.4, 0.4)], **k)                            # noqa: E731
    b = make(tmp_path, one("R1", 10, 9.5, "A") + one("R2", 18, 2, "A", side="B") + one("R3", 3, 9.5, "X", side="B") + one("R4", 17, 9.5, "X", side="B") + wall, (22, 19), layers=2)

    def off(*opts):
        """How far the first way of net X strays from the straight line."""
        said, sol = inner(b, tmp_path, cons(), "places=1", "iters=1", "polish=0", "tune=0", *opts)
        assert re.search(r"via places kept for \d+ pins, 0 have none", said), said
        return max(abs(float(t.split()[k]) - 9.5) for t in sol.splitlines() if t.startswith("SEG X ") for k in (4, 6))
    assert off() < 1 and off("guard=100") > 3


@needs_rust
@needs_cli
def test_fourteen_shuffled_lanes_between_two_fine_rows_end_clean(tmp_path):
    n, o = 14, list(range(14))
    random.Random(1).shuffle(o)
    rows = "".join(PG.fp(ref, x, 1.5, [PG.pad(str(i + 1), 0, i * 0.5, f"N{k}", 0.6, 0.25) for i, k in enumerate(nets)])
                   for ref, x, nets in (("U1", 2, range(n)), ("U2", 10, o)))
    r, out, _ = run(rules(make(tmp_path, rows, (12, 9.5), layers=2)), tmp_path, cons())
    assert r["status"] == "ran" and violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_the_number_of_starts_and_their_first_seed_can_be_set(tmp_path):
    """One seed of the search ends clean, another goes round in circles: several run side by side and the best stays."""
    b = rules(make(tmp_path, "".join(PG.two(f"R{i}", 5 + 3 * i, 5, f"N{i}", f"N{(i + 1) % 4}") for i in range(4)), (24, 16)))
    said = []
    c = cons()
    c["flow"]["autoroute"].update(starts=3, seed=5)
    r = AR.repair(b, str(tmp_path / "o.kicad_pcb"), c, str(tmp_path), log=said.append)
    assert r["status"] == "ran" and r["seed"] in (5, 6, 7) and any(f"try {r['seed'] - 4} of 3 stays" in s for s in said), (r, said[-4:])
    assert violations(str(tmp_path / "o.kicad_pcb"))[1] == 0


@needs_rust
@needs_cli
def test_a_supply_fills_what_the_tracks_leave_free_of_a_layer(tmp_path):
    """A 1.2 A supply was laid as a thin track and the inner signal layers stayed bare beside it."""
    b = rules(make(tmp_path, "".join(PG.two(f"R{i}", 5 + 6 * i, 5 + 3 * i, "VCC", f"N{i}") + PG.two(f"C{i}", 5 + 6 * i, 14, f"N{i}", "VCC") for i in range(3)), (24, 18)))
    c = cons(fill=[{"net": "VCC", "layers": ["B.Cu"], "rect": [1, 1, 23, 17]}])
    r = AR.repair(b, str(tmp_path / "o.kicad_pcb"), c, str(tmp_path))
    assert r["status"] == "ran"
    z = [z for z in pcbnew.LoadBoard(str(tmp_path / "o.kicad_pcb")).Zones() if z.GetNetname() == "VCC"]
    assert len(z) == 1 and z[0].GetFilledArea() / 1e12 > 100
    with pytest.raises(ValueError, match="no such net"):
        AR.repair(b, str(tmp_path / "p.kicad_pcb"), cons(fill=[{"net": "V9", "layers": ["B.Cu"]}]), str(tmp_path))


@needs_rust
@needs_cli
def test_a_run_goes_on_from_what_an_earlier_one_reached(tmp_path):
    """A run that ended with ten conflicts left threw its whole board away; the next one began with nothing."""
    b = rules(make(tmp_path, "".join(PG.two(f"R{i}", 5 + 3 * i, 5, f"N{i}", f"N{(i + 1) % 4}") for i in range(4)), (24, 16)))
    (tmp_path / "one").mkdir(); (tmp_path / "two").mkdir()                                                            # noqa: E702
    assert AR.repair(b, str(tmp_path / "o.kicad_pcb"), cons(), str(tmp_path / "one"))["status"] == "ran"
    r = AR.repair(b, str(tmp_path / "p.kicad_pcb"), cons(resume=str(tmp_path / "one" / "autoroute.sol")), str(tmp_path / "two"))
    assert r["status"] == "ran" and any(re.match(r"state: (\d+) of \1 units as they lay", s) for s in r["notes"]), r["notes"]


def cross(amps, arm, size=40., more=()):
    """A board like a plus sign, 1 oz: SUP1 goes from left to right and SUP2 from top to bottom, `amps` each. Both have to pass the
    middle and one plane carries supplies, so SUP2 gets no area from end to end."""
    a, b, m, w = (size - arm) / 2, (size + arm) / 2, size / 2, arm - 1.6
    edge = [(a, 0), (b, 0), (b, a), (size, a), (size, b), (b, b), (b, size), (a, size), (a, b), (0, b), (0, a), (a, a)]
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1"]
    t += ["LOOP 12 " + " ".join(f"{x} {y}" for x, y in edge), "NET GND G 0.2 0.2 0 - 0"] + [f"NET {n} P 0.2 0.2 {amps} - 0" for n in ("SUP1", "SUP2")]
    for ref, x, y, net in (("Q1", 3.5, m, "SUP1"), ("Q2", size - 3.5, m, "SUP1"), ("Q3", m, 3.5, "SUP2"), ("Q4", m, size - 3.5, "SUP2")):
        gx, gy = (x + (3 if x < m else -3), y) if net == "SUP1" else (x, y + (3 if y < m else -3))
        t += [f"PAD {ref} 1 {net} 1 0 0 {x} {y} {rect(x, y, *((3, w) if net == 'SUP1' else (w, 3)))}", f"PAD {ref} 2 GND 1 0 0 {gx} {gy} {rect(gx, gy, 0.8, 0.8)}"]
    return "\n".join([*t, *more]) + "\n"


@needs_rust
def test_a_supply_without_an_area_is_joined_as_wide_as_its_current_needs(tmp_path):
    """3 A over one plane that another supply crosses: a track joins the two ends, and it was 0.3 mm wide with one via, whatever the
    current.  It takes the width the current needs on an outer layer and the vias of the current where it goes down."""
    r, w, vias = engine(tmp_path, cross(3, 14))
    assert clean(r), r
    long = [s for s in segs(tmp_path, "SUP2") if abs(s[3] - s[1]) > 6]
    assert long and min(s[4] for s in long) >= 1.4, segs(tmp_path, "SUP2")
    assert vias["SUP2"] >= 9 and "SHORT" not in w["SUP2"][3], (vias, w["SUP2"])


@needs_rust
def test_a_supply_joined_by_a_thin_track_is_named_with_the_width_it_has(tmp_path):
    """No room for a wide track beside the other supply: the thin one stays, and the measure goes through it instead of calling the
    supply torn. The supply is counted as short, and the line names the track."""
    r, w, _ = engine(tmp_path, cross(4, 14, more=[f"PAD H{i} 1 - 9 0 0 {x} 20 {rect(x, 20, 0.9, 12)}" for i, x in enumerate((13.9, 15.6, 17.3, 19, 21, 22.7, 24.4, 26.1))]))
    need, got, _, line = w["SUP2"]
    assert r["open"] == 0 and 0 < got < need and "SHORT" in line and "a track of" in line and "TORN" not in line, line
    assert r["width_short"] >= 1


def waist(net, kind, amps, neck, source, loads, more=()):
    """A board like a dumbbell, 1 oz: `source` pads on the left, `loads` on the right, a waist of `neck` mm of board between them."""
    a, b = 6 - neck / 2, 6 + neck / 2
    edge = [(0, 0), (14, 0), (14, a), (20, a), (20, 0), (34, 0), (34, 12), (20, 12), (20, b), (14, b), (14, 12), (0, 12)]
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu P 1", "LAYER B.Cu S 1"]
    t += ["LOOP 12 " + " ".join(f"{x} {y}" for x, y in edge)] + (["NET GND G 0.2 0.2 0 - 0"] if net != "GND" else []) + [f"NET {net} {kind} 0.2 0.2 {amps} - 0"]
    return "\n".join([*t, *source, *loads, *more]) + "\n"


SMALL = [f"PAD LOAD {i + 1} SUP1 1 0 0 {25 + i % 4} {4 + i // 4 * 2} {rect(25 + i % 4, 4 + i // 4 * 2, 0.5, 0.6)}" for i in range(12)]
CONNECTOR = [f"PAD J1 1 SUP1 9 1 0 4 6 {rect(4, 6, 1.7, 1.7)}", f"PAD J1 2 GND 9 1 0 4 10 {rect(4, 10, 1.7, 1.7)}", f"PAD LOAD 13 GND 1 0 0 31 6 {rect(31, 6, 1, 1)}"]


@needs_rust
def test_a_supply_whose_load_has_many_small_pads_is_measured(tmp_path):
    """5 A from one drilled pin to twelve pads of 0.3 mm2 on one part: no pad of the load is large, all of them together are.  It was
    'not measured' and counted as clean, whatever the copper between them was."""
    r, w, _ = engine(tmp_path, waist("SUP1", "P", 5, 3, CONNECTOR, SMALL))
    assert "SUP1" in w, r["notes"]
    need, got, _, line = w["SUP1"]
    assert 0 < got < 3 < need and "J1" in line and "LOAD" in line and "SHORT" in line and r["width_short"] == 1 and r["width_unmeasured"] == 0, line
    r, w, _ = engine(tmp_path, waist("SUP1", "P", 5, 11, CONNECTOR, SMALL))
    assert w["SUP1"][1] >= w["SUP1"][0] - 0.05 and r["width_short"] == 0 and clean(r), w


@needs_rust
def test_the_stated_ends_of_a_supply_are_the_ones_measured(tmp_path):
    """A capacitor beside the pin has more copper than the load: the measure ran between those two.  With `ENDS` it runs where the
    current flows, with the current of that path."""
    cap = [f"PAD C1 1 SUP1 1 0 0 8 4 {rect(8, 4, 3, 3)}", f"PAD C1 2 GND 1 0 0 8 9 {rect(8, 9, 3, 3)}"]
    few = SMALL[:3]                                     # 0.9 mm2: too little to be taken for an end by itself
    r, w, _ = engine(tmp_path, waist("SUP1", "P", 5, 3, CONNECTOR, few, cap))
    assert "LOAD" not in w["SUP1"][3] and "SHORT" not in w["SUP1"][3], w
    r, w, _ = engine(tmp_path, waist("SUP1", "P", 5, 3, CONNECTOR, few, cap + ["ENDS SUP1 4 J1.1 LOAD"]))
    assert "width SUP1 4.0 A" in w["SUP1"][3] and "from J1.1 to LOAD" in w["SUP1"][3] and "SHORT" in w["SUP1"][3], w


@needs_rust
@needs_cli
def test_the_ends_of_a_supply_come_from_its_drop_budget(tmp_path):
    """[[dcdrop]] says from where to where a supply runs and how much each load takes: one ENDS row per load."""
    b = make(tmp_path, PG.two("J1", 3, 2, "SUP1", "GND") + PG.two("R2", 3, 8, "SUP1", "GND") + PG.two("R3", 10, 5, "SUP1", "GND"), (14, 10))
    c = dict(cons(), dcdrop=[{"net": "SUP1", "current_a": 5, "from": "J1.1", "to": ["R2", "R3"], "to_a": {"R3": 1.5}},
                             {"net": "SUP1", "current_a": 5, "from": "J1"}, {"net": "OTHER", "current_a": 5, "from": "J1", "to": "R2"}])
    _, rows = lines(b, tmp_path, c, "ENDS")
    assert rows == [["ENDS", "SUP1", "5.000", "J1.1", "R2"], ["ENDS", "SUP1", "1.500", "J1.1", "R3"]]


def test_a_sense_tap_of_no_current_is_no_end_of_its_supply(tmp_path):
    """A load stated with 0 A got the whole current of the rail, so a sense tap of half a millimetre was named as a supply that is far
    too narrow. What says nothing about its current still gets that of the rail."""
    b = make(tmp_path, PG.two("J1", 3, 2, "SUP1", "GND") + PG.two("R2", 3, 8, "SUP1", "GND") + PG.two("NT1", 10, 5, "SUP1", "GND"), (14, 10))
    load, tap = {"net": "SUP1", "current_a": 5, "from": "J1", "to": "R2"}, {"net": "SUP1", "from": "J1", "to": "NT1"}
    for row, n in ((dict(tap, current_a=0), 1), (dict(tap, current_a=5, to_a={"NT1": 0}), 1), (dict(tap, current_a=2), 2), (tap, 2)):
        _, rows = lines(b, tmp_path, dict(cons(), power={"SUP1": {"current_a": 5}}, dcdrop=[load, row]), "ENDS")
        assert len(rows) == n and rows[0] == ["ENDS", "SUP1", "5.000", "J1", "R2"], (row, rows)


GROUND = [f"PAD J1 {i + 1} GND 9 1 0 {x} {y} {rect(x, y, 1.7, 1.7)} -1" for i, (x, y) in enumerate([(4, 4), (4, 8), (8, 4), (8, 8)])]
BACK = [f"PAD LOAD {i + 1} GND 9 1 0 {x} {y} {rect(x, y, 1.7, 1.7)} -1" for i, (x, y) in enumerate([(26, 4), (26, 8), (30, 4), (30, 8)])]


@needs_rust
def test_the_return_current_of_a_ground_is_measured_like_a_supply(tmp_path):
    """A ground with a declared current ran through a neck of the board; every supply was measured, the ground never."""
    r, w, _ = engine(tmp_path, waist("GND", "G", 8, 2, GROUND, BACK))
    assert "GND" in w, r["notes"]
    need, got, _, line = w["GND"]
    assert 0 < got < need and "SHORT" in line and r["width_short"] == 1, line
    r, w, _ = engine(tmp_path, waist("GND", "G", 8, 11.8, GROUND, BACK))
    assert w["GND"][1] >= w["GND"][0] - 0.05 and r["width_short"] == 0 and clean(r), w
    r, w, _ = engine(tmp_path, waist("GND", "G", 0, 2, GROUND, BACK))
    assert not w and r["width_short"] == 0                               # no current declared: nothing to hold it against


@needs_rust
def test_the_spokes_of_ground_pads_count_as_what_they_are(tmp_path):
    """The rim of a pad is no way for the current when four spokes of 0.3 mm join it to the plane."""
    r, w, _ = engine(tmp_path, waist("GND", "G", 8, 11.8, [ln[:-3] + " 0" for ln in GROUND[:1]], BACK))
    assert w["GND"][1] < w["GND"][0] and "SHORT" in w["GND"][3] and r["width_short"] == 1, w


def strip(amps, blocks):
    """Net A from one drilled pad to another over a strip of board, 1 oz, tracks on two outer layers and one inner one. `blocks`: (layer
    mask, y, height) of pads without a net halfway."""
    t = ["RULE 0.1 0.45 0.2 0.25 0.25 0.5 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu P 1", "LAYER In2.Cu S 1", "LAYER In3.Cu P 1", "LAYER B.Cu S 1"]
    t += ["LOOP 4 0 0 24 0 24 8 0 8", "NET GND G 0.2 0.2 0 - 0", f"NET A S 0.2 0.2 {amps} - 0"]
    t += [f"PAD {ref} 1 A 31 1 1 {x} 4 {rect(x, 4, 2, 2)}" for ref, x in (("J1", 3), ("J2", 21))] + [f"PAD R1 1 GND 1 0 0 7 1 {rect(7, 1, 0.6, 0.6)}"]
    t += [f"PAD H{i} 1 - {m} 0 0 12 {y} {rect(12, y, 6, h)}" for i, (m, y, h) in enumerate(blocks)]
    return "\n".join(t) + "\n"


@needs_rust
def test_a_track_is_as_wide_as_its_current_needs_on_the_layer_it_runs_on(tmp_path):
    """2 A needs 0.78 mm of 1 oz outside and 2.03 mm inside.  The inner layer set the width everywhere: a gap of 1.4 mm on the outer
    layers was too narrow for the track, and the one that went through was called short.  Where only the inner layer is free the track
    is as wide as that layer asks for."""
    gap = [(17, 2.1, 2.4), (17, 5.9, 2.4), (4, 4, 6.9)]
    r, w, _ = engine(tmp_path, strip(2, gap))
    long = [s for s in segs(tmp_path, "A") if abs(s[2] - s[0]) > 6 or abs(s[3] - s[1]) > 6]
    assert clean(r) and r["width_short"] == 0 and long and {s[4] for s in long} == {0.8}, (r, segs(tmp_path, "A"))
    r, w, _ = engine(tmp_path, strip(2, [(17, 4, 6.9)]))
    long = [s for s in segs(tmp_path, "A") if abs(s[2] - s[0]) > 6]
    assert clean(r) and r["width_short"] == 0 and long and {s[4] for s in long} == {2.5}, (r, segs(tmp_path, "A"))


@needs_rust
def test_a_net_without_a_ball_there_goes_round_a_ball_package(tmp_path):
    """Net X joins two parts on either side of a ball package on the back of the board, where all is free: it runs straight on under the balls.
    With `yard` that way costs more than the one round the package. The nets of the balls themselves are laid either way, and of an earlier board
    that led X under the package only X is laid anew."""
    one = lambda ref, x, y, net, **k: PG.fp(ref, x, y, [PG.pad("1", 0, 0, net, 0.4, 0.4)], **k)                            # noqa: E731
    balls = PG.fp("U1", 11, 11, [PG.pad(f"{i}_{j}", (i - 3.5) * 0.8, (j - 3.5) * 0.8, "A" if (i, j) == (3, 0) else "", 0.4, 0.4) for i in range(8) for j in range(8)])
    b = make(tmp_path, balls + one("R1", 11, 2, "A") + one("R3", 3, 11, "X", side="B") + one("R4", 19, 11, "X", side="B"), (22, 22), layers=2)

    def way(*opts):
        said, sol = inner(b, tmp_path, cons(), "tune=0", *opts)
        assert re.search(r"result conflicts 0 .*open 0 ", said), said
        return max(abs(float(t.split()[k]) - 11) for t in sol.splitlines() if t.startswith("SEG X ") for k in (4, 6)), said
    plain, said = way()
    assert plain < 3 and "ball packages" not in said
    round_it, said = way("yard=4")
    assert round_it > 3.4 and "ball packages: 1\n" in said
    # an earlier board led X straight on and A by a detour: X is laid anew, A stays where it was
    c = cons()
    c.setdefault("flow", {}).setdefault("autoroute", {})["clear_under_balls"] = 4
    old = [("X", 0.2, [("B.Cu", 3, 11), ("B.Cu", 19, 11)]), ("A", 0.2, [("F.Cu", 11, 2), ("F.Cu", 10.6, 2.4), ("F.Cu", 10.6, 8.2)])]
    r = AR.repair(b, str(tmp_path / "out.kicad_pcb"), c, str(tmp_path), traces=old)
    ys = [abs(float(t.split()[k]) - 11) for t in open(tmp_path / "autoroute.sol") if t.startswith("SEG X ") for k in (4, 6)]
    assert r["status"] == "ran" and max(ys) > 3.4 and r["notes"][0].startswith("planned 1 nets: 1 laid as planned")


@needs_rust
def test_the_corridors_of_a_board_that_goes_on_lie_as_it_had_them(tmp_path):
    """Each run planned the corridors of the supplies anew. They came out on another way than the ones the finished tracks had been laid
    round, and the vias where they change layer fell on those tracks. The state names the corridors, and what still fits is taken over."""
    far = f"PAD Z1 1 S0 1 0 0 58 3 {rect(58, 3, 0.5, 0.5)}\nPAD Z2 1 S0 1 0 0 62 3 {rect(62, 3, 0.5, 0.5)}\nTRACE S0 0.2 F.Cu 58 3 F.Cu 62 3\n"
    wall = "".join(f"PAD K{i} 1 S1 255 1.0 0 32 {y} {rect(32, y, 1.4, 1.4)}\n" for i, y in enumerate(range(9, 32, 2)))
    lines = lambda: [ln for ln in (tmp_path / "g.sol.state").read_text().splitlines() if ln.startswith("C VP ")]              # noqa: E731
    told(tmp_path, goes_on(2, far + wall), "on=1", "guard=0.25")
    round_it = lines()
    _, said = again(tmp_path, goes_on(2, far))                             # the wall is gone: planned anew the corridor runs straight
    assert round_it and lines() == round_it, (round_it, lines())
    assert any(f"{len(round_it)} of {len(round_it)} corridors as the earlier board had them" in ln for ln in said) and " conflicts 0 " in said[-1], said
    told(tmp_path, goes_on(2, far), "on=1", "guard=0.25")
    assert lines() and lines() != round_it
    _, said = again(tmp_path, goes_on(2, far + wall))                      # a wall across the earlier corridor: that one is planned anew
    assert lines() == round_it and " conflicts 0 " in said[-1], said


@needs_rust
def test_two_layer_changes_of_a_corridor_side_by_side_take_no_finished_track_out(tmp_path):
    """Each layer change of a corridor gets one via at least, on a finished track where nothing is free. Of two changes a few steps apart the
    first took all the free places, and the second took a track out for a via that the first had put beside it already."""
    ways = ""
    for i, y in enumerate(round(14.4 + 0.6 * i, 2) for i in range(13)):
        for x0, x1 in ((24, 40),) if y != 18 else ((24, 30.4), (33.6, 40)):
            n = f"S{i + 13 * (x0 > 30)}"
            ways += "".join(f"PAD {n}{r} 1 {n} 1 0 0 {x} {y} {rect(x, y, 0.3, 0.3)}\n" for r, x in (("A", x0), ("B", x1))) + f"TRACE {n} 0.2 F.Cu {x0} {y} F.Cu {x1} {y}\n"
    text = goes_on(26, ways)
    told(tmp_path, text, "on=1", "guard=0.25")
    state, rows = [], 0
    for w in map(str.split, (tmp_path / "g.sol.state").read_text().splitlines()):
        if w[:2] == ["C", "VP"]:                                          # the corridor goes to the other plane for a millimetre
            path = [int(m) for m in w[6].split(",")]
            n = 257 * 129
            assert max(path) < 2 * n, max(path)
            a, b = [min(range(len(path)), key=lambda j: abs(path[j] % n % 257 * 0.25 - x)) for x in (31.5, 32.5)]
            a, b = min(a, b), max(a, b)
            hop = [(m + n) % (2 * n) for m in path[a:b + 1]]
            path = path[:a + 1] + hop + path[b:]
            w[5:7], rows = [f"v{path[a] % n},{hop[-1] % n}", ",".join(map(str, path))], rows + 1
        state.append(" ".join(w))
    assert rows
    (tmp_path / "g.sol.state").write_text("\n".join(state) + "\n")
    _, said = again(tmp_path, text)
    assert any(f"{rows} of {rows} corridors as the earlier board had them" in ln for ln in said), said
    assert not [ln for ln in said if ln.startswith("lifted: ")] and " conflicts 0 " in said[-1] and " open 0 " in said[-1], said


@needs_rust
def test_a_via_beside_the_narrow_end_of_a_wide_track_is_not_taken_for_an_overlap(tmp_path):
    """A supply is wide on its way and narrow between the pads of a part. Tracks saw the narrow end, vias saw the full width there: a
    finished via beside it was called an overlap and taken out as soon as the supply was made wider."""
    pads, nets = [("J1", "W", 4, 10, 3, 3), ("U1", "W", 26, 10.5, 0.3, 0.5)], {"W": (0.2, 0.2, 4.0)}
    for k in (-3, -2, -1, 1, 2, 3):
        nets[f"N{k}"] = (0.2, 0.2, 0)
        pads.append(("U1", f"N{k}", round(26 + 0.65 * k, 3), 10, 0.3, 1.5))
    pads.append(("R1", "N1", 26.65, 16, 1, 1, "B"))
    text = two((32, 20), nets, pads)
    ways = ["F.Cu 26 10.6 F.Cu 26 10.9", "F.Cu 26 10.9 F.Cu 24.7 12.2", "F.Cu 24.7 12.2 F.Cu 6.2 12.2", "F.Cu 6.2 12.2 F.Cu 5.4 11.4"]
    text += "".join(f"TRACE W {w} {s}\n" for w, s in zip((0.3, 0.3, 2.5, 2.5), ways))
    text += "TRACE N1 0.2 F.Cu 26.65 10 F.Cu 26.65 11.4\nTRACE N1 0 F.Cu 26.65 11.4 B.Cu 26.65 11.4\nTRACE N1 0.2 B.Cu 26.65 11.4 B.Cu 26.65 16\n"
    r, _, _ = engine(tmp_path, text, 60)
    assert "planned 2 nets: 2 laid as planned, 0 lead the first search, 0 not used" in r["notes"], r["notes"]
    assert clean(r) and r["width_short"] == 0 and {s[4] for s in segs(tmp_path, "W")} == {0.3, 2.5}, (r, segs(tmp_path, "W"))
    at = [[float(v) for v in ln.split()[2:4]] for ln in open(tmp_path / "h.sol") if ln.startswith("VIA N1 ")]
    assert len(at) == 1 and abs(at[0][1] - 11.4) < 0.06, at                # it stays where it was, and is not laid anew further off


@needs_rust
def test_the_tracks_between_the_pieces_of_a_supply_are_handed_on(tmp_path):
    """The state for the next run was written before the pieces of the supplies were joined: every run laid some 600 joints anew on a
    large board, and what the repair had moved for them was lost. A run that ends early leaves its areas in pieces, joined by tracks."""
    parts = [("Q1", 5, 16, 5, 4, "VP"), ("Q2", 59, 16, 5, 4, "VP")] + field()
    text = heavy((64, 33), dict(LIGHT, VP=9), parts)
    for secs in (1, 1.5, 2, 3, 4, 6, 9):
        said = told(tmp_path, text, f"secs={secs}")
        if any(re.match(r"seams 0: .* ([1-9]\d*) joined by a track", ln) for ln in said) and any(ln.startswith("result ") and " open 0 " in ln for ln in said):
            break
    else:
        pytest.skip("no run ended between its areas and their joints on this machine")
    state, said = again(tmp_path, text)
    n = sum(ln.startswith("S ") for ln in state.splitlines())
    assert n > 0 and f"state: {n} of {n} joints between the pieces of supplies as they lay" in said, said
    stand = [re.match(r"seams: (\d+) joints of the earlier board stand, (\d+) ended nowhere", ln) for ln in said]
    assert [int(m[1]) + int(m[2]) for m in stand if m] == [n]
    last = [ln for ln in said if ln.startswith("result ")][0]
    assert all(f" {k} 0 " in last for k in ("conflicts", "sealed", "rule_errors", "open")), last
