"""nativeplan.py: the Rust loops give the same bits as the numpy reference in pocket.py."""
import math
import os
import random
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np  # noqa: E402
from fluxplace import boardfile as BF, globalroute as GR, nativeplan as NP, pocket as PK  # noqa: E402

COPPER = ["F.Cu", "In1.Cu", "B.Cu"]
NETS = ["", "A", "B", "C", "D"]


@pytest.fixture
def both(monkeypatch):
    if not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))):
        pytest.skip("no Rust compiler")
    monkeypatch.delenv("FLUXPLACE_NATIVE", raising=False)
    assert NP.lib() is not None

    def run(fn):
        monkeypatch.delenv("FLUXPLACE_NATIVE", raising=False)
        native = fn()
        monkeypatch.setenv("FLUXPLACE_NATIVE", "0")
        return native, fn()
    return run


def board(rng):
    """A window of random items: pads of every shape and angle, tracks, vias, keep-outs, mask openings, edges; some outside the window."""
    at = lambda: (round(rng.uniform(-7, 7), 3), round(rng.uniform(-7, 7), 3))
    some = lambda: set(rng.sample(COPPER, rng.randint(1, 3)))
    pads = []
    for k in range(rng.randint(0, 25)):
        (x, y), w, h, ang = at(), rng.uniform(0.1, 3), rng.uniform(0.1, 3), rng.choice([0, 0, 90, 180, 45, 33.3, None])
        r = math.radians(ang or 0)
        pads.append({"ref": f"U{k % 5}", "num": str(k), "x": x, "y": y, "w": w, "h": h, "angle": ang, "layers": some(), "net": rng.choice(NETS), "np": rng.random() < 0.1,
                     "ex": abs(w * math.cos(r)) / 2 + abs(h * math.sin(r)) / 2, "ey": abs(w * math.sin(r)) / 2 + abs(h * math.cos(r)) / 2,
                     "shape": rng.choice(["rect", "oval", "circle", "roundrect", "custom"])})
    segs = [{"a": at(), "b": at(), "w": rng.choice([0.1, 0.25, 1.0]), "layer": rng.choice(COPPER), "net": rng.choice(NETS)} for _ in range(rng.randint(0, 10))]
    segs += [dict(s, b=s["a"]) for s in segs[:1]]                                      # a track of no length
    vias = [{"x": x, "y": y, "d": rng.choice([0.4, 0.6]), "layers": rng.choice([["F.Cu", "B.Cu"], ["F.Cu", "In1.Cu"]]), "net": rng.choice(NETS)}
            for x, y in (at() for _ in range(rng.randint(0, 10)))]
    zones = [{"keepout": rng.random() < 0.8, "no_tracks": rng.random() < 0.8, "pts": [at() for _ in range(rng.randint(2, 7))], "layers": rng.choice([set(), some()]),
              "name": rng.choice(["", "k"]), "owner": "U1"} for _ in range(rng.randint(0, 3))]
    opens = [{"name": "m", "layers": {rng.choice(COPPER)}, "pts": [at() for _ in range(rng.randint(3, 5))], "owner": rng.choice(NETS)} for _ in range(rng.randint(0, 2))]
    box = [(-5.5, -5.5), (5.5, -5.5), (5.5, 5.5), (-5.5, 5.5)]
    return {"copper": COPPER, "pads": pads, "segs": segs, "vias": vias, "zones": zones, "mask_open": opens, "edge": list(zip(box, box[1:] + box[:1])) if rng.random() < 0.7 else []}


def test_the_field_is_identical(both):
    rng = random.Random(5)
    for case in range(120):
        B = board(rng)
        own = rng.choice([set(), {"A"}, {"A", "B", ""}, {"not on the board"}])
        ignore = {("seg", 0), ("via", 1), ("seg", 999)} if case % 3 == 0 else set()
        late = board(rng)["segs"]

        def make():
            F = PK.Field(B, (0.0, 0.013), 3.0, 0.05, own=own, ignore=ignore, clearance=0.13, edge_clearance=0.4)
            for t in late:
                F.block_seg(t["a"], t["b"], t["w"], t["layer"], t["net"])
                F.block_via(*t["b"], 0.6, t["net"])
            return F
        n, p = both(make)
        assert n.pack is not None and p.pack is None
        assert n.items == p.items, case
        for l in COPPER:
            assert np.array_equal(n.dist[l], p.dist[l]) and np.array_equal(n.owner[l], p.owner[l]), (case, l)
        assert np.array_equal(n.maskd, p.maskd), case
        for net in NETS:
            want = np.zeros((p.ny, p.nx), bool)
            for q in B["pads"]:
                if q["net"] == net and abs(q["x"] - p.x0) < p.nx * p.step + 2 and abs(q["y"] - p.y0) < p.ny * p.step + 2:
                    want |= p.shape_mask(q, 0.3)
            assert np.array_equal(NP.net_pads(NP._LIB, n, net, 0.3), want), (case, net)


def test_the_path_length_is_identical(both):
    rng = np.random.default_rng(7)
    for case in range(150):
        ny, nx = rng.integers(1, 90, 2)
        mask = rng.random((ny, nx)) > (0.0, 0.2, 0.4, 0.55)[case % 4]
        if case % 5 == 0:                                                             # a comb: one long way round, longer than the round limit
            mask[:] = True
            mask[1::4, :-1] = mask[3::4, 1:] = False
        seeds = rng.random((ny, nx)) > 0.995
        seeds[0, 0] = mask[0, 0] = True
        n, p = both(lambda: PK.dist(mask, seeds, 0.05))
        assert n.dtype == p.dtype and np.array_equal(n, p), case
        n, p = both(lambda: PK.dist(mask, seeds, 0.05, limit=1.0))
        near = p <= np.float32(1.0)
        assert np.array_equal(n[near], p[near]) and (n[~near] > 1.0).all(), case


def test_the_board_text_reads_the_same(both, monkeypatch):
    rng = random.Random(11)
    atoms = ["at", "1.5", "-0", '""', '"R1"', '"a b"', '"x\\"y"', '"C:\\\\n\\t\\q"', '"tab\there\nline"', '"\u03a9 \u2028 \U0001f600 \ufffd"', 'mid"quote', "\x7f", '"\x01\x1f"', "back\\slash"]

    def node(depth):
        kids = [node(depth - 1) if depth and rng.random() < 0.5 else rng.choice(atoms) for _ in range(rng.randint(0, 6))]
        return "(" + rng.choice([" ", "\n\t", "\x1c", "\r\n"]).join(kids) + rng.choice(["", " "]) + ")"

    monkeypatch.setattr(BF, "NATIVE_FROM", 0)
    for case in range(400):
        text = rng.choice(["", "\n", " "]) + node(5) + rng.choice(["", "\n"])
        assert NP.sexpr(NP._LIB, text) is not None, case
        n, p = both(lambda: BF.parse(text))
        assert n == p, case
    for odd in ("", "(a", "(a (b)", "(a) (b c)", '(a "x', "(a\xa0b)", "(\u03a9)", '(a "\\'):    # the Python parser keeps its answer for these
        assert NP.sexpr(NP._LIB, odd) is None, odd
        n, p = both(lambda: BF.parse(odd))
        assert n == p, odd
    for broken in ("a", ")", "(a))", "(a) b"):
        assert NP.sexpr(NP._LIB, broken) is None
        with pytest.raises(IndexError):
            BF.parse(broken)


def test_without_a_compiler_the_numpy_versions_run(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "none"))
    monkeypatch.setattr(NP, "_LIB", None)
    monkeypatch.setattr(NP.shutil, "which", lambda c: None)
    monkeypatch.setattr(NP.os.path, "expanduser", lambda p: str(tmp_path))
    assert NP.lib() is None
    F = PK.Field(board(random.Random(1)), (0, 0), 1.0)
    assert F.pack is None and F.dist["F.Cu"].shape == (40, 40)


def grid(rng):
    """A GlobalRoute with random cells and nets, without a board."""
    g = GR.GlobalRoute.__new__(GR.GlobalRoute)
    g.nx, g.ny, g.nl, g.cell = rng.randint(1, 14), rng.randint(1, 14), rng.randint(1, 5), rng.choice([1.0, 2.0, 1.7])
    g.N = g.nx * g.ny
    some = lambda values: [rng.choice(values) for _ in range(g.N)]
    g.capH, g.capV = ([some([0, 0, 1, 2, 5]) for _ in range(g.nl)] for _ in "HV")
    g.uH, g.uV = ([some([0.0, 0.0, 1.0, 2.5]) for _ in range(g.nl)] for _ in "HV")
    g.hH, g.hV = ([some([0.0, 0.0, 0.5, 1.5]) for _ in range(g.nl)] for _ in "HV")
    g.vcap, g.vu, g.hv, g.mult = some([1, 3, 6]), some([0.0, 1.0, 4.0]), some([0.0, 0.5]), some([1.0, 1.0, 1.35])
    g.pref, g.wrong = [rng.choice([None, 0, 1]) for _ in range(g.nl)], rng.choice([1.0, 1.5])
    g.outer_ids = {0, g.nl - 1}
    g.pr = {"via_cost_mm": rng.choice([0.0, 1.0, 3.3]), "outer_cost": rng.choice([1.0, 1.3]), "via_units": rng.choice([0, 0.35])}
    g.nets, g.routes = {}, {}
    for k in range(rng.randint(1, 12)):
        terms = []
        for t in range(rng.randint(2, 7)):
            fine = rng.random() < 0.3
            terms.append({"pad": f"R{t}.1", "cell": rng.randrange(g.N), "layers": rng.choice([None, [rng.randrange(g.nl)], [rng.randrange(g.nl)], [] if rng.random() < 0.1 else [0]]),
                          "xy": (0.0, 0.0), "free": (rng.randint(0, 1),) if fine else (0, 1), "fine": fine})
        g.nets[f"N{k}"] = {"units": rng.choice([1.0, 1.0, 3.0]), "terms": terms, "rf": rng.random() < 0.2, "pair": rng.random() < 0.2, "fixedw": rng.random() < 0.3}
    return g


def test_the_global_router_takes_the_same_paths(both):
    paths = missed = 0
    for seed in range(400):
        def make():
            g = grid(random.Random(seed))
            g.route_nets(list(g.nets), 0.8)
            g.rip("N0")
            g.route_nets(["N0"], 2.3)
            return g
        n, p = both(make)
        assert n.routes == p.routes, seed
        assert (n.uH, n.uV, n.vu) == (p.uH, p.uV, p.vu), seed
        got = [c["path"] for r in n.routes.values() for c in r["conns"]]
        paths, missed = paths + sum(map(bool, got)), missed + got.count(None)
    assert paths > 1000 and missed > 5
