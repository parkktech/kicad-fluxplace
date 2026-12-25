"""Neatness in the native placer (native/fastplace.rs) on synthetic boards: like parts in rows, circuits that repeat in one arrangement,
and never at the price of a rule or of wire."""
import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, routediag as RD
from fastkit import chip, circuit, cons_of, needs_rust, one_engine, quad   # noqa: F401  (one_engine: a fixture)


def in_rows(B):
    """Parts with a like part (face, courtyard as it stands, number of pads) on their centre line, at most three of their lengths away."""
    like = lambda p: (p["side"], round(20 * (p["court"][2] - p["court"][0])), round(20 * (p["court"][3] - p["court"][1])), len(p["pads"]))   # noqa: E731
    mid = lambda p: ((p["court"][0] + p["court"][2]) / 2, (p["court"][1] + p["court"][3]) / 2)                                               # noqa: E731
    n = 0
    for r, p in B["parts"].items():
        (x, y), w, h = mid(p), p["court"][2] - p["court"][0], p["court"][3] - p["court"][1]
        others = [mid(q) for o, q in B["parts"].items() if o != r and like(q) == like(p)]
        n += any((abs(v - y) < 0.03 and abs(u - x) <= 3 * w) or (abs(u - x) < 0.03 and abs(v - y) <= 3 * h) for u, v in others)
    return n


@needs_rust
def test_like_parts_go_into_rows_where_that_costs_nothing(tmp_path):
    """Neatness comes after every other rule.  The same search with and without it: no start breaks a rule more or is dearer by any
    amount, held parts stay, the capacitors stay at their pins, and more parts stand in a row of like parts."""
    B = RD.load(g.board(tmp_path, circuit(36), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 1})
    text, refs = F.export(B, cons)
    assert F.tidy({}) == F.tidy({"tidy": True}) == 0 and F.tidy({"tidy": False}) == -1 and F.tidy({"tidy": 0.5}) == 0.5
    off = {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), tidy=False), str(tmp_path), tag="off")[0]}
    on = {s["start"]: s for s in F.solve(text, refs, F.config(cons), str(tmp_path), tag="on")[0]}
    assert sorted(on) == sorted(off) == [0, 1, 2, 3]
    for k, s in on.items():
        assert s["hard"] <= off[k]["hard"] + 1e-9 and s["cost"] <= off[k]["cost"] + 1e-6, k
        assert "U1" not in s["at"] and off[k]["neat"]["moved"] == 0, k
        N = F.moved_board(B, F.poses(B, s["at"]))
        assert in_rows(N) == s["neat"]["in_a_row"], k                    # the engine's figure, counted again on the board
        assert in_rows(F.moved_board(B, F.poses(B, off[k]["at"]))) == off[k]["neat"]["in_a_row"], k
        for c in range(1, 5):
            cap = N["parts"][f"C{c}"]["pads"][0]
            assert min(math.hypot(cap["x"] - q["x"], cap["y"] - q["y"]) for u in range(1, 5) for q in N["parts"][f"U{u}"]["pads"] if q["net"] == "VDD") < 3.0, (k, c)
    rows = lambda v: sum(s["neat"]["in_a_row"] for s in v.values())     # noqa: E731
    assert rows(on) >= rows(off) + 8, (rows(on), rows(off))            # without the rule: as many as chance leaves
    assert sum(s["neat"]["moved"] for s in on.values()) > 0
    assert "in a row of like parts" in F.neatness(on[0]["neat"]) and "none" in F.neatness(dict(on[0]["neat"], blocks=0))


SMALL = ("C", "RA", "RB", "RC", "RP")
MODEL = {"C": (-3.9, -1.2, 0), "RA": (-3.9, 0.2, 0), "RB": (3.9, 1.2, 0), "RC": (3.9, -0.2, 0), "RP": (1.0, -3.4, 90)}


def channels(n=4, seed=1, model=None):
    """One circuit `n` times: a chip with the same five small parts on the same pins, each time thrown round its chip in another order
    and with the chip at another turn, and a held connector.  `model`: the first circuit is held, its small parts at these offsets."""
    rng = random.Random(seed)
    pins = ["VDD", "GND"] + [f"IN{u}" for u in range(n)] + [f"X{u}" for u in range(n)]
    w, h = 36, max(1.5 * len(pins) + 3, 10 * -(-n // 2) + 2)
    body = g.fp("J1", 3.0, h / 2, [g.pad(str(i + 1), 0, (i - (len(pins) - 1) / 2) * 1.5, p, 1.6, 0.9) for i, p in enumerate(pins)],
                name="Conn", court=(-1.3, -0.75 * len(pins) - 0.1, 1.3, 0.75 * len(pins) + 0.1), locked=True)
    for u in range(n):
        x, y, held = 14 + 12 * (u % 2), 6 + 10 * (u // 2), model is not None and u == 0
        nets = {"C": ("VDD", "GND"), "RA": (f"IN{u}", f"I{u}"), "RB": (f"F{u}", f"O{u}"), "RC": (f"O{u}", f"X{u}"), "RP": (f"P{u}", "VDD")}
        body += quad(f"U{u}", x, y, ["VDD", "GND", f"I{u}", f"F{u}", f"O{u}", f"P{u}", "", ""], angle=0 if held else rng.choice([0, 90, 180, 270]), locked=held)
        seats = rng.sample([(-3.9, -1.5, 0), (-3.9, 1.5, 0), (3.9, -1.5, 0), (3.9, 1.5, 0), (0.0, -3.0, 0)], 5)
        for r, seat in zip(SMALL, seats):
            dx, dy, turn = model[r] if held else seat
            body += chip(f"{r}{u}", x + dx, y + dy, *nets[r], angle=turn, locked=held)
    return body, (0, 0, w, h)


def alike(B, n):
    """The circuits of `channels` that stand like another one: every pad as far from every other pad of its circuit, pad for pad."""
    def figure(u):
        pads = [q for r in ("U",) + SMALL for q in B["parts"][f"{r}{u}"]["pads"]]
        return [math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for k, p in enumerate(pads) for q in pads[:k]]
    return [u for u in range(n) if any(t != u and max(abs(a - b) for a, b in zip(figure(u), figure(t))) < 0.02 for t in range(n))]


@needs_rust
def test_circuits_that_repeat_take_one_arrangement(tmp_path):
    """Four times the same circuit, each thrown down differently.  Without the rule no two end alike.  With it they are searched as one
    arrangement and that result is taken where it breaks no rule and is within the allowance; with none (the default) no start is dearer
    than without the rule.  A circuit that is held is the model: the others take its arrangement and it stays."""
    power = {"VDD": {"pour": True, "max_current_ma": 500}}
    body, outline = channels(4)
    B = RD.load(g.board(tmp_path, body, outline=outline))
    cons = cons_of(fast={"seconds": 1}, power=power)
    text, refs = F.export(B, cons)
    run = lambda tag, **kw: {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), **kw), str(tmp_path), tag=tag)[0]}    # noqa: E731
    off, free, wide = run("off", tidy=False), run("free"), run("wide", tidy=5.0)
    done = 0
    for k, s in off.items():
        assert s["neat"]["blocks"] == 4 and s["neat"]["alike"] == 0 and alike(F.moved_board(B, F.poses(B, s["at"])), 4) == [], k
        assert free[k]["hard"] <= s["hard"] + 1e-9 and free[k]["cost"] <= s["cost"] + 1e-6, k     # nothing given: never dearer
        N = F.moved_board(B, F.poses(B, wide[k]["at"]))
        assert alike(N, 4) == ([0, 1, 2, 3] if wide[k]["neat"]["alike"] == 4 else []), k          # the engine's figure, measured again
        if wide[k]["neat"]["alike"] == 4:
            done += 1
            assert wide[k]["hard"] <= s["hard"] + 1e-9 and "J1" not in wide[k]["at"], k
            for u in range(4):                                           # every capacitor at the supply pin of its own chip
                cap, pin = N["parts"][f"C{u}"]["pads"][0], N["parts"][f"U{u}"]["pads"][0]
                assert cap["net"] == pin["net"] == "VDD" and math.hypot(cap["x"] - pin["x"], cap["y"] - pin["y"]) < 3.0, (k, u)
    assert done >= 2, done
    again = {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), tidy=5.0, threads=1), str(tmp_path), tag="again")[0]}
    assert all(again[k]["at"] == wide[k]["at"] and again[k]["cost"] == wide[k]["cost"] for k in wide)   # the same board from the same seed
    body, outline = channels(4, model=MODEL)
    H = RD.load(g.board(tmp_path, body, name="held.kicad_pcb", outline=outline))
    text, refs = F.export(H, cons)
    held = [s for s in F.solve(text, refs, dict(F.config(cons), tidy=5.0), str(tmp_path), tag="held")[0] if s["neat"]["alike"] == 4]
    assert held
    for s in held:
        assert s["hard"] < 1e-6 and not ({"U0"} | {r + "0" for r in SMALL}) & set(s["at"])
        assert alike(F.moved_board(H, F.poses(H, s["at"])), 4) == [0, 1, 2, 3]
