"""layerplan: what each copper layer is for, whether the count is enough, when a search has stalled, and the question to the person."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import layerplan as LY, routediag as RD


def grid(tmp_path, layers, nx=4, ny=4, links=2, pitch=8.0, supply="VA"):
    """nx x ny ICs on `layers` copper layers, each with ground, a supply and `links` signals to its right and lower neighbour."""
    nets = [["GND", supply] for _ in range(nx * ny)]
    for i in range(nx * ny):
        for j in [i + 1] * (i % nx < nx - 1) + [i + nx] * (i < nx * (ny - 1)):
            for k in range(links):
                nets[i].append(f"S{i}_{j}_{k}")
                nets[j].append(f"S{i}_{j}_{k}")
    body = "".join(PG.ic(f"U{i}", 5 + pitch * (i % nx), 5 + pitch * (i // nx), v, pitch=0.5) for i, v in enumerate(nets))
    w, h = pitch * nx + 2, pitch * ny + 2
    pts = [(0, 0), (w, 0), (w, h), (0, h)]
    edge = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
                   for a, b in zip(pts, pts[1:] + pts[:1]))
    p = PG.board(tmp_path, body, edge=edge)
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    ids = {"F.Cu": 0, "B.Cu": 2}
    new = " ".join(f'({ids.get(n, 2 + 2 * i)} "{n}" signal)' for i, n in enumerate(LY.names(layers)))
    open(p, "w").write(t.replace(old, f'(layers {new} (25 "Edge.Cuts" user))', 1))
    return p


def cons(planes=None, layers=6, amps=5.0, engine=True, **kw):
    c = {"flow": {"autoroute": {"enable": engine}}, "power": {"VA": {"pour": True, "current_a": amps}}}
    if planes is not None:
        c["preroute"] = {"plane_layers": list(planes), "signal_layers": [n for n in LY.names(layers) if n not in planes]}
    return dict(c, **kw)


# ------------------------------------------------------------------ 1 roles
def test_every_structure_keeps_the_rules_or_names_the_one_it_breaks():
    for n, rows in LY.STRUCTURES.items():
        for r in rows:
            assert len(r["stack"]) == n and set(r["stack"]) <= set("SGP") and r["stack"][0] == r["stack"][-1] == "S"
            assert LY.violations(r["stack"]) == r["gives_up"], r["stack"]
            assert r["source"] and r["when"]
        supply = [r["stack"].count("P") for r in rows]
        assert supply == sorted(supply)                              # the lightest first: structure() takes the first that will do


def test_the_rules_find_a_bad_structure():
    assert "signal without ground" in LY.violations("SPSSGS")
    assert "supply without ground" in LY.violations("SGSPSS")
    assert "planes not mirrored" in LY.violations("SGSSSS")


def test_structure_follows_the_supplies():
    assert LY.spell(LY.structure(6, 0)["stack"]) == "Sig/GND/Sig/Sig/GND/Sig"
    assert LY.spell(LY.structure(6, 1)["stack"]) == "Sig/GND/Sig/PWR/GND/Sig"
    assert LY.structure(6, 2)["stack"] == "SGSPGS"                   # the most this count offers
    assert LY.structure(5) is None


def test_controlled_nets_get_layers_beside_ground():
    assert LY.controlled_layers("SGPS") == [0]                       # the back refers to the supply layer
    assert LY.controlled_layers("SGSPGS") == [0, 5, 2]               # beside a supply layer comes last
    b = {"copper": LY.names(4), "bbox": (0, 0, 10, 10), "zones": [
        {"net": net, "keepout": False, "layers": [l], "pts": [(0, 0), (10, 0), (10, 10), (0, 10)]} for net, l in (("GND", "In1.Cu"), ("VA", "In2.Cu"))]}
    c = {"preroute": {"plane_layers": ["In1.Cu", "In2.Cu"]},
         "pairs": {"USB": {"layers": ["F.Cu", "B.Cu"]}}}
    said = [f for f in LY.conflict(b, c) if f[1] == "LAYER_PAIR_NO_GROUND"]
    assert said and "B.Cu" in said[0][2].split(":")[0] and "F.Cu" not in said[0][2].split(":")[0]


def test_a_board_that_shows_nothing_gets_the_structure_of_its_supplies(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    assert LY.roles(B, cons())["stack"] == "SGSPGS" and LY.roles(B, cons(amps=0.2))["stack"] == "SGSSGS"
    assert LY.roles(B, cons())["source"] == "structure table"


def test_written_roles_win(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    r = LY.roles(B, cons(["In1.Cu", "In4.Cu"]))
    assert r["stack"] == "SGSSGS" and r["source"].startswith("[preroute]")


def test_a_supply_without_a_layer_is_said_before_routing(tmp_path):
    """Two ground planes, a 5 A supply as a pour: the engine laid it as a thin track over the signal layers and nothing said so."""
    B = RD.load(grid(tmp_path, 6))
    c = cons(["In1.Cu", "In4.Cu"])
    (level, code, text, d), = LY.conflict(B, c)
    assert (level, code) == ("FAIL", "LAYER_ROLES_NO_AREA") and d["propose"] == "SGSPGS"
    assert 'plane_layers = ["In1.Cu", "In3.Cu", "In4.Cu"]' in text and 'signal_layers = ["F.Cu", "In2.Cu", "B.Cu"]' in text
    assert LY.conflict(B, cons(["In1.Cu", "In3.Cu", "In4.Cu"])) == []            # the proposed lines cure it
    assert LY.conflict(B, cons(["In1.Cu", "In4.Cu"], engine=False))[0][0] == "WARN"      # that flow pours on the layers of its tracks


def test_a_narrow_pour_is_a_track_and_no_finding(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    assert LY.conflict(B, cons(["In1.Cu", "In4.Cu"], amps=0.3)) == []


def test_four_layers_have_no_area_layer_for_the_engine(tmp_path):
    B = RD.load(grid(tmp_path, 4))
    (_, _, text, d), = LY.conflict(B, cons(["In1.Cu", "In2.Cu"], layers=4))
    assert d["propose"] is None and "No structure of 4 layers" in text


def test_ready_carries_the_finding(tmp_path):
    from fluxplace import questions as QS, ready as RY
    p = grid(tmp_path, 6)
    c, detail = cons(["In1.Cu", "In4.Cu"]), {}
    ln = RY.layer_line({}, c, RD.load(p), QS.Session(p, c, {}, False, "ready"), detail)
    assert ln["status"] == "FAIL" and "LAYER_ROLES_NO_AREA" in ln["blockers"][0] and detail["layers"]["roles"]["In3.Cu"] == "S"
