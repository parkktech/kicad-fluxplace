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
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_no_area_is_filled_in_the_mask_window_of_a_pad_of_another_net(tmp_path):
    """Ground on the front was filled up to the clearance of every pad, also where the pad's window in the mask reaches further:
    bare ground beside a bare pad, a bridge for KiCad. One pad without a net and one of a net that is laid as tracks."""
    body = window("X1", 8, 8, "") + window("X2", 8, 4, "A")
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
def test_a_routed_board_is_changed_only_for_the_better(tmp_path, capsys):
    b, one, two = rules(crossing(tmp_path)), str(tmp_path / "one.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    assert AR.command(b, one, cons()) == 0 and "the board was routed" not in capsys.readouterr().out
    assert AR.command(one, two, cons()) == 0                           # as good as it gets already
    rec = json.load(open(tmp_path / "two.route.json"))
    assert rec["taken"] == "old" and "the old routing stays" in capsys.readouterr().out and open(two).read() == open(one).read()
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


def test_hard_locked_nets_keep_their_copper(tmp_path):
    """An RF net is laid by its own step; the engine works around the copper, locked or not."""
    seg = '(segment (start 2.5 5) (end 9.5 5) (width 0.35) (layer "F.Cu") (net "ANT"))\n'
    b = make(tmp_path, PG.two("R1", 3, 5, "ANT", "B") + PG.two("R2", 10, 5, "ANT", "B") + PG.two("R3", 6, 8, "B", "C") + seg, (14, 10), layers=2)
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"]}), "NET")
    assert r["kept"] == ["ANT"] and "ANT" not in [w[1] for w in rows]
    r, rows = lines(b, tmp_path, dict(cons(), rf={"nets": ["ANT"]}), "PAD")
    assert sum(w[1] == "@lock" for w in rows) == 1 and all(w[3] != "ANT" for w in rows)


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
    assert oz(c) == ["3", "0.5"]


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


TWO = [("Q1", 6, 8, 4, 3, "VP"), ("Q2", 34, 8, 4, 3, "VP")]


@needs_rust
def test_a_supply_gets_the_vias_its_current_needs_and_its_width_is_measured(tmp_path):
    r, w, vias = engine(tmp_path, heavy((40, 20), {"VP": 4}, TWO))
    need, got, _, _ = w["VP"]
    one = PW.via_current_a(0.2, 20, 10)                                # 0.2 mm drill, 20 um of plating, 10 K
    assert r["width_short"] == 0 and got >= need - 0.05 and abs(need - PW.ipc2221_width_mm(4, 10, 2, True)) < 0.1
    assert vias["VP"] >= 2 * math.ceil(4 / one)                       # each of the two pads takes the whole current down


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


def test_the_plating_goes_to_the_engine(tmp_path):
    _, rows = lines(crossing(tmp_path), tmp_path, cons(), "RULE")
    assert len(rows[0]) == 10 and float(rows[0][9]) == PW._plating_um() / 1000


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
    assert clean(r) and r["width_short"] == 1 and len(said) == 1 and said[0].endswith("SHORT"), r
    assert max(s[4] for s in segs(tmp_path, "W")) >= least, said


@needs_rust
def test_a_result_cut_by_the_time_limit_says_so(tmp_path):
    r, _, _ = engine(tmp_path, gate(2.2), seconds=0)
    said = [ln for ln in r["notes"] if ln.startswith("stopped ")]
    assert r["stopped"] == 1 and r["conflicts"] > 0 and len(said) == 1 and "time limit of 0 s" in said[0], r
    r, _, _ = engine(tmp_path, gate(2.2))
    assert r["stopped"] == 0 and clean(r) and not any(ln.startswith("stopped") for ln in r["notes"]), r


@needs_rust
def test_a_track_that_must_stay_narrow_is_laid_and_counted_as_short(tmp_path):
    fence = [(f"F{i}_{x}", "AB"[i % 2], x, 1.0 + 1.8 * i, 0.8, 0.8, 0.4) for i in range(11) for x in (20, 24)]
    r, _, _ = engine(tmp_path, two((40, 20), WIDE, ENDS + fence))
    said = [ln for ln in r["notes"] if ln.startswith("width W ")]
    assert clean(r) and r["width_short"] == 1 and len(said) == 1 and said[0].endswith("SHORT")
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
def test_an_outline_of_four_slanted_sides_keeps_the_copper_inside(tmp_path):
    pads = [("J1", "A", 6, 6, 1, 1), ("J2", "A", 34, 6, 1, 1), ("J3", "B", 8, 9, 1, 1), ("J4", "B", 32, 9, 1, 1)]
    r, _, _ = engine(tmp_path, two((40, 30), {"A": (0.2, 0.2, 0), "B": (0.2, 0.2, 0)}, pads, outline="4 0 0 20 10 40 0 20 30"))
    inside = lambda x, y: y > 0.5 * min(x, 40 - x) + 0.5 and y < 1.5 * min(x, 40 - x)       # noqa: E731
    assert clean(r) and all(inside(s[0], s[1]) and inside(s[2], s[3]) for n in "AB" for s in segs(tmp_path, n))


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
def test_a_track_changes_layer_through_the_vias_its_current_needs(tmp_path):
    r, _, vias = engine(tmp_path, two((40, 20), WIDE, [ENDS[0], ENDS[1] + ("B",), ("R1", "A", 10, 4, 1, 1), ("R2", "A", 30, 4, 1, 1)]))
    assert vias["W"] >= math.ceil(3 / PW.via_current_a(0.2, 20, 10)) > 1 and r["width_short"] == 0 and clean(r)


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


def shut_pin(tmp_path):
    """A drilled ground pin whose spokes on the front are shut but one: a pad of another net sits in three of the four ways, on the
    front only.  Three more ground pins stand free, and two nets have to be laid."""
    near = [f'(pad "{i + 2}" smd rect (at {x} {y}) (size 0.6 0.6) (layers "F.Cu") (net "N{i}"))'
            for i, (x, y) in enumerate([(1.15, 1.15), (-1.15, 1.15), (-1.15, -1.15)])]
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
        gaps = {ln.split()[1]: float(ln.split()[4]) for ln in open(tmp_path / "h.sol") if ln.startswith("ZONE ") and " In" in ln}
        assert gaps["VP"] == 0.2 and gaps.get("VS", cl) == cl, (cl, gaps)          # each area carries its own net's clearance
    assert all(got[cl] >= got[0.2] - 2 * (cl - 0.2) - 0.4 - 1e-6 for cl in got), got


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
    """Two planes only: a 20 A supply is laid as a track of 19 mm across 300 thin nets. More than 255 nets in one place end with a sentence;
    a large board lays 3 mm and says what is missing."""
    rng, n = random.Random(1), 300
    rows = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02"] + [f"LAYER {a} {k} 1" for a, k in (("F.Cu", "S"), ("In1.Cu", "P"), ("In2.Cu", "P"), ("B.Cu", "S"))]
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
    assert any("CHECK: 2 planes" in ln and "VBUS 18.7 mm of 18.7" in ln for ln in heard)
