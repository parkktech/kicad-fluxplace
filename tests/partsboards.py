"""partsboards: synthetic boards for the engine that moves parts and copper together, made like real work: four layers with two planes,
a fine-pitch chip with its capacitors, small chips, resistors in rows, turned parts, a cut corner, a pair, 100 parts and more.

  /usr/bin/python3 tests/partsboards.py FOLDER [SEEDS] [SECONDS]     one line per seed: faults planted, left by each repair, time
"""
import json
import math
import os
import pathlib
import random
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG

NAMES = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
SIZE = (62.0, 50.0)
FINE = {"name": "Default", "track_width": 0.13, "clearance": 0.13, "via_diameter": 0.45, "via_drill": 0.2, "diff_pair_width": 0.13, "diff_pair_gap": 0.15}
LEAST = {"min_clearance": 0.13, "min_track_width": 0.13, "min_via_diameter": 0.45, "min_through_hole_diameter": 0.2, "min_hole_clearance": 0.2,
         "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.3, "min_via_annular_width": 0.125}


def cons(seconds=60, **kw):
    c = {"flow": {"autoroute": {"enable": True, "threads": 4, "seconds": seconds, "seed": 1}, "loop": {"enable": True, "seconds": 300, "threads": 4, "seed": 1}},
         "preroute": {"plane_layers": ["In1.Cu", "In2.Cu"], "signal_layers": ["F.Cu", "B.Cu"]}, "power": {"VDD": {"pour": True, "max_current_ma": 300}}}
    c.update(kw)
    return c


def outline(cut=6.0):
    (x, y), c = SIZE, cut
    pts = [(0, 0), (x - c, 0), (x, c), (x, y), (0, y)]
    return "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n' for a, b in zip(pts, pts[1:] + pts[:1]))


def write(tmp, body, name="b.kicad_pcb"):
    p = PG.board(tmp, body, name, edge=outline())
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    new = '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (29 "B.CrtYd" user))'
    with open(p, "w") as f:
        f.write(t.replace(old, new, 1))
    with open(p[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        json.dump({"board": {"design_settings": {"rules": LEAST}}, "net_settings": {"classes": [FINE]}}, f)
    return p


def two(ref, x, y, a, b, turn=0, side="F"):
    """A small two-pad part with its courtyard, turned about its middle."""
    return PG.fp(ref, x, y, [PG.pad("1", -0.48, 0, a, 0.56, 0.6), PG.pad("2", 0.48, 0, b, 0.56, 0.6)], angle=turn, side=side, court=(-0.9, -0.45, 0.9, 0.45), name="small")


def quad(ref, x, y, nets, body=7.0, pitch=0.5):
    """A chip with pins on four sides and a large ground pad."""
    n, pads, half = len(nets) // 4, [], body / 2 - 0.1
    for i, net in enumerate(nets):
        side, k = i // n, (i % n - (n - 1) / 2) * pitch
        dx, dy = ((-half, k), (k, half), (half, -k), (-k, -half))[side]
        w, h = (0.75, 0.27) if side % 2 == 0 else (0.27, 0.75)
        pads.append(PG.pad(str(i + 1), round(dx, 3), round(dy, 3), net, w, h))
    c, e = body / 2 + 0.4, body - 2.0
    return PG.fp(ref, x, y, pads + [PG.pad(str(len(nets) + 1), 0, 0, "GND", e, e)], court=(-c, -c, c, c), name="quad" + str(len(nets)))


def dense(tmp, seed=1, mix=0):
    """One 48-pin chip with a capacitor at every supply pin, four 16-pin chips, rows of resistors between them; `mix` pairs of its nets
    go to the wrong corner and have to cross the board. -> the bare board."""
    rnd = random.Random(seed)
    cx, cy, body, refs = 30.0, 25.0, "", 0
    pins, sig, caps = [], [], []
    for i in range(48):
        kind = {2: "VDD", 9: "VDD", 5: "GND"}.get(i % 12)
        pins.append(kind or f"S{i}")
        if kind == "VDD":
            caps.append(i)
        elif kind is None:
            sig.append(f"S{i}")
    pins[36], pins[37] = "D+", "D-"
    sig = [s for s in sig if s not in ("S36", "S37")]
    body += quad("U1", cx, cy, pins)
    for n, i in enumerate(caps):                                       # each capacitor in front of its pin, along the row of pins
        side, k = i // 12, (i % 12 - 5.5) * 0.5
        d = 5.0
        x, y = ((-d, k), (k, d), (d, -k), (-k, -d))[side]
        body += two(f"C{n + 1}", round(cx + x, 3), round(cy + y, 3), "GND", "VDD", (0, 270, 180, 90)[side])
    small = [(10, 10), (50, 11), (10, 40), (50, 40)]
    at = lambda s: (int(s[1:]) // 12, int(s[1:]) % 12)                 # side of the chip and place on it   # noqa: E731
    corner = lambda s: ((0 if at(s)[1] < 6 else 2), (2 if at(s)[1] < 6 else 3), (3 if at(s)[1] < 6 else 1), (1 if at(s)[1] < 6 else 0))[at(s)[0]]      # noqa: E731
    todo, r = {q: [s for s in sig if corner(s) == q] for q in range(4)}, 0
    for _ in range(mix):
        a, b = rnd.sample(range(4), 2)
        i, k = rnd.randrange(len(todo[a])), rnd.randrange(len(todo[b]))
        todo[a][i], todo[b][k] = todo[b][k], todo[a][i]
    for q, (x, y) in enumerate(small):
        nets = []
        for i in range(16):
            nets.append("VDD" if i in (3, 11) else "GND" if i in (7, 15) else f"T{q}_{i}")
        body += quad(f"U{q + 2}", x, y, nets, body=4.4)
        body += two(f"C{20 + 2 * q}", x - 4, y - 3.6, "GND", "VDD", 90) + two(f"C{21 + 2 * q}", x + 4, y + 3.6, "GND", "VDD", 270)
        for i, net in enumerate(n for n in nets if n[0] == "T"):         # every signal of the small chip goes through a resistor
            a = 2 * math.pi * i / 12 + 0.2
            px, py = x + 7.6 * math.cos(a), y + 6.6 * math.sin(a)
            r += 1
            other = todo[q].pop() if todo[q] and i % 4 != 3 else f"Y{q}_{i // 2}"
            body += two(f"R{r}", round(px, 2), round(py, 2), net, other, rnd.choice((0, 90, 180, 270, 30, 45)))
    for i in range(24):                                                # rows on the free ground between, half of them on the back
        row, k = i // 8, i % 8
        for n, y in enumerate(((2.6, 4.5), (6.6, 8.5), (47.4, 45.5))[row]):
            r += 1
            body += two(f"R{r}", 20 + 3.2 * k, y, f"X{row}_{k}" if k else "GND", f"X{row}_{k + 1}" if n else f"Z{row}_{k // 2}", 0, "FB"[i % 2])
    body += PG.fp("J1", 30, 14, [PG.pad("1", 0, 0, "D+", 0.5, 0.5), PG.pad("2", 0.9, 0, "D-", 0.5, 0.5)], court=(-0.5, -0.5, 1.4, 0.5))
    return write(tmp, body)


def laid(tmp, seed=1, seconds=60, threads=4):
    """dense() laid by the whole-board engine. -> (board, its record).  With one thread and time to spare it is the same board
    every time; with four it came out another one in each of four runs."""
    from fluxplace import autoroute as AR
    b = dense(tmp, seed)
    out = str(tmp / "laid.kicad_pcb")
    c = cons(seconds)
    c["flow"]["autoroute"]["threads"] = threads
    r = AR.repair(b, out, c, str(tmp))
    return (out if os.path.exists(out) else None), r


def displace(board, out, k, seed=1, by=(0.25, 0.6)):
    """`k` small parts of a laid board set a little aside, their copper left where it was: conflicts and opens that a small move cures.
    -> the names."""
    import pcbnew
    from fluxplace import gaps as GP
    rnd, b = random.Random(seed), pcbnew.LoadBoard(board)
    small = sorted(f.GetReference() for f in b.GetFootprints() if f.GetPadCount() == 2 and f.GetReference() != "J1")
    names = rnd.sample(small, k)
    for ref in names:
        f, d, a = b.FindFootprintByReference(ref), rnd.uniform(*by), rnd.choice((0, 1, 2, 3)) * math.pi / 2
        p = f.GetPosition()
        f.SetPosition(pcbnew.VECTOR2I(p.x + pcbnew.FromMM(round(d * math.cos(a), 2)), p.y + pcbnew.FromMM(round(d * math.sin(a), 2))))
    if len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    GP._sidecars(board, out)
    b.Save(out)
    return names


def main(folder, seeds=3, seconds=60):
    from fluxplace import loop as L, looppieces as LP
    for seed in range(1, seeds + 1):
        d = pathlib.Path(folder) / f"s{seed}"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        b, r = laid(d, seed)
        if not b:
            print(f"seed {seed}: the board is not laid: {r['status']}", flush=True)
            continue
        bad = str(d / "bad.kicad_pcb")
        displace(b, bad, 8, seed)
        import pcbnew
        parts = len(pcbnew.LoadBoard(b).GetFootprints())
        hard = lambda p, files: sum(f["hard"] for f in LP.report_findings(LP.kicad_reports(files)(p)))      # noqa: E731
        line = []
        for name, only in (("engine", ("coplace", "coplace-group")), ("python", ("push-apart", "make-room"))):
            w = d / name
            w.mkdir()
            files, budget, c = LP.Files(str(w)), LP.Budget(seconds), cons(5)
            p = LP.today(c, files, bad, budget)
            p = p._replace(checks=[k for k in p.checks if k.name in ("drc", "copper", "kicad")], repairs=[q for q in p.repairs if q.name in only])
            t = time.monotonic()
            rec = L.Loop(p, seconds=seconds).run(bad)
            kept = [h for h in rec["history"] if h["kept"] and h["target"] != "-"]
            line.append(f"{name} {hard(rec['board'], files)} left after {time.monotonic() - t:.0f} s, {len(rec['history']) - 1} tries, {len(kept)} kept, {rec['state']}")
        print(f"seed {seed}: {parts} parts, laid {r['status']} ({hard(b, files)} hard), planted {hard(bad, files)} hard: " + "; ".join(line), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], *(int(v) for v in sys.argv[2:]))
