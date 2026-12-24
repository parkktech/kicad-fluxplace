"""autoroute: off by default, first on the ladder when enabled, clean boards by KiCad's own rule check, one test per rule learned."""
import json
import math
import os
import random
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import autoroute as AR, closeexec as CX, gaps as GP

pcbnew = pytest.importorskip("pcbnew")
needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")
EIGHT = ["F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu", "B.Cu"]
SUPPLIES = ("VA", "VB", "VC")


def cons(planes=(), **kw):
    c = {"flow": {"autoroute": dict({"enable": True, "threads": 4, "seconds": 40, "seed": 1}, **kw)}}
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


def rules(board, **kw):
    """Write the net class of a dense board into the project file beside it."""
    cls = dict(FINE, name="Default", diff_pair_gap=0.25, diff_pair_width=0.2, **kw)
    least = {"min_clearance": 0.13, "min_track_width": 0.13, "min_via_diameter": 0.45, "min_through_hole_diameter": 0.2,
             "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.5, "min_via_annular_width": 0.125}
    with open(board[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        json.dump({"board": {"design_settings": {"rules": least}}, "net_settings": {"classes": [cls]}}, f)
    return board


def crossing(tmp_path):
    """A and B lie crosswise on two layers: one has to go round or through the back."""
    return make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + PG.two("R3", 10, 5, "A", "B"), (14, 10), layers=2)


def supplies(tmp_path, seed=1, nx=5, ny=4):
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
    return rules(make(tmp_path, body, (8 * nx + 2, 8 * ny + 2)))


def run(board, tmp_path, c):
    out = str(tmp_path / "out.kicad_pcb")
    log = []
    return AR.repair(board, out, c, str(tmp_path), log=log.append), out, log


def violations(path):
    """KiCad's verdict on copper: {type: count} of rule errors, and the open connections."""
    rep = path + ".json"
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-error", "--output", rep, path], check=True, capture_output=True)
    d = json.load(open(rep))
    copper = ("clearance", "shorting_items", "hole_clearance", "hole_to_hole", "tracks_crossing", "copper_edge_clearance", "annular_width",
              "drill_out_of_range", "via_diameter", "track_width", "zones_intersect")
    n = {}
    for v in d["violations"]:
        if v["type"] in copper:
            n[v["type"]] = n.get(v["type"], 0) + 1
    return n, len(d["unconnected_items"])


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
    """0.3 mm pads in 0.5 mm steps with 0.2 mm track and gap: only a track near the pad's middle fits, and half of the middles lie
    between the points of a 0.1 mm grid."""
    nets = [f"N{i}" for i in range(8)]
    b = make(tmp_path, PG.ic("U1", 5, 5, nets) + PG.ic("U2", 15, 5, nets), (20, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "ran" and r["blind"] == 0 and r["grid_mm"] == 0.05
    assert violations(out) == ({}, 0)


@needs_rust
@needs_cli
def test_what_cannot_be_joined_is_reported_and_adds_no_rule_error(tmp_path):
    """Both layers closed by a wall of locked copper."""
    wall = "".join(f'(segment (start 6 0.8) (end 6 9.2) (width 0.3) (locked yes) (layer "{n}") (net "W"))\n' for n in ("F.Cu", "B.Cu"))
    b = make(tmp_path, PG.two("R1", 3, 5, "A", "B") + PG.two("R2", 10, 5, "A", "B") + wall, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons(seconds=5))
    assert r["status"] == "partial" and r["sealed"] == 2
    bad, opens = violations(out)
    assert bad == {} and opens >= 2


def lines(board, tmp_path, c, word):
    txt = str(tmp_path / "x.txt")
    r = AR.export(board, txt, c)
    assert "refuse" not in r, r
    return r, [ln.split() for ln in open(txt) if ln.startswith(word + " ")]


def test_areas_that_would_be_lost_are_refused(tmp_path):
    """A pour on a board without a plane layer: the engine deletes the areas and would lay none back."""
    zone = '(zone (net "A") (layer "B.Cu") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 13 1) (xy 13 9) (xy 1 9))))\n'
    b = make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + zone, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "not applicable" and not os.path.exists(out)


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
def test_the_route_command_lays_the_board_and_lets_kicad_judge(tmp_path):
    b, out = crossing(tmp_path), str(tmp_path / "laid.kicad_pcb")
    assert AR.command(b, out, cons()) == 0
    rec = json.load(open(tmp_path / "laid.route.json"))
    assert rec["engine"]["status"] == "ran" and rec["kicad"]["unconnected"] == 0 and not rec["kicad"]["error"]
    assert (tmp_path / "laid.review-request.md").exists() and violations(out) == ({}, 0)
    assert AR.command(b, b, cons()) == 1 and os.path.exists(b)


def test_the_count_form_of_signal_layers(tmp_path):
    c = cons()
    c["preroute"] = {"signal_layers": 2}
    r, _ = lines(crossing(tmp_path), tmp_path, c, "LAYER")
    assert r["signal"] == ["F.Cu", "B.Cu"]


def test_locked_areas_are_refused(tmp_path):
    zone = '(zone (net "A") (locked yes) (layer "F.Cu") (hatch edge 0.5) (polygon (pts (xy 1 1) (xy 5 1) (xy 5 5) (xy 1 5))))\n'
    b = make(tmp_path, PG.two("R1", 3, 2, "A", "B") + PG.two("R2", 3, 8, "B", "A") + zone, (14, 10), layers=2)
    r, out, _ = run(b, tmp_path, cons())
    assert r["status"] == "not applicable" and "locked" in r["why"] and not os.path.exists(out)
