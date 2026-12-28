"""Synthetic boards for the tournament tests and its benchmark: chips with their capacitor and a series resistor in every signal to the
neighbours, one locked connector at the left edge, everything else thrown on a grid in random order.  Four copper layers: tracks on the
outer two, ground and the supply as areas on the inner two.  Nothing here comes from a real design."""
import json
import math
import random

import pcbgen as g

LAYERS = '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
RULES = {"min_clearance": 0.13, "min_track_width": 0.13, "min_via_diameter": 0.45, "min_through_hole_diameter": 0.2, "min_hole_clearance": 0.25,
         "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.5, "min_via_annular_width": 0.125}
CLASS = {"name": "Default", "track_width": 0.13, "clearance": 0.13, "via_diameter": 0.45, "via_drill": 0.2, "diff_pair_gap": 0.25, "diff_pair_width": 0.2}
PINS = 12


def chip(ref, x, y, n1, n2, **kw):
    return g.fp(ref, x, y, [g.pad("1", -0.5, 0, n1, 0.5, 0.5), g.pad("2", 0.5, 0, n2, 0.5, 0.5)], name="R_0402", court=(-0.95, -0.5, 0.95, 0.5), **kw)


def quad(ref, x, y, nets, **kw):
    n = (len(nets) + 1) // 2
    return g.ic(ref, x, y, nets, pitch=0.8, court=(-2.7, -0.4 * n - 0.3, 2.7, 0.4 * n + 0.3), **kw)


def design(ics=4, seed=1, room=4.0):
    """-> (body, (w, h)): `ics` chips in a mesh, `room` = board area over the area of the courtyards."""
    rng = random.Random(seed)
    cols = max(2, round(math.sqrt(ics)))
    pins = {u: ["VDD", "GND"] + [None] * (PINS - 2) for u in range(ics)}
    wires, k = [], 0
    for turn in range(PINS):                                           # a signal to the right and one down, in turn, while pins are left
        for u in range(ics):
            for v in (u + 1 if (u + 1) % cols else None, u + cols):
                if v is None or v >= ics or None not in pins[u] or None not in pins[v] or sum(1 for w in wires if w[1:] == (u, v)) > turn:
                    continue
                pins[u][pins[u].index(None)], pins[v][pins[v].index(None)] = f"A{k}", f"B{k}"
                wires.append((k, u, v))
                k += 1
    for u in range(min(4, ics)):                                       # the connector talks to the first chips
        if None in pins[u]:
            pins[u][pins[u].index(None)] = f"J{u}"
    for v in pins.values():
        head = v[:2]
        tail = v[2:]
        rng.shuffle(tail)
        v[:] = head + tail
    parts = [(f"C{u + 1}", "VDD", "GND") for u in range(ics)] + [(f"R{k + 1}", f"A{k}", f"B{k}") for k, _u, _v in wires]
    area = ics * 5.4 * (0.8 * (PINS // 2) + 0.6) + len(parts) * 1.9 + 30
    w = round(math.sqrt(area * room * 1.25))
    h = round(area * room / w)
    spots = [(9 + 2.4 * i, 2 + 1.6 * j) for j in range(int((h - 4) / 1.6)) for i in range(int((w - 11) / 2.4))]
    rng.shuffle(spots)
    body = g.fp("J1", 3.0, h / 2, [g.pad(str(i + 1), 0, (i - 2.5) * 1.5, n, 1.6, 0.9) for i, n in enumerate(["VDD", "GND", "J0", "J1", "J2", "J3"])],
                name="Conn", court=(-1.3, -4.6, 1.3, 4.6), locked=True)
    seats = [(x, y) for y in range(5, h - 4, 7) for x in range(10, w - 4, 7)]     # chips on a coarse grid, the small parts between them
    rng.shuffle(seats)
    seats = seats[:ics]
    for u, at in enumerate(seats):
        body += quad(f"U{u + 1}", *at, [n or "" for n in pins[u]])
    spots = [s for s in spots if all(abs(s[0] - x) > 3.8 or abs(s[1] - y) > 3.4 for x, y in seats)]
    return body + "".join(chip(r, *spots.pop(), a, b) for r, a, b in parts), (w, h)


def cons(fast=None, route=None, **kw):
    c = {"preroute": {"signal_layers": ["F.Cu", "B.Cu"], "plane_layers": ["In1.Cu", "In2.Cu"]},
         "power": {"VDD": {"pour": True, "max_current_ma": 500}},
         "flow": {"autoroute": dict({"enable": True, "threads": 4, "seconds": 30, "seed": 1}, **(route or {}))}}
    if fast is not None:
        c["flow"]["fastplace"] = dict({"enable": True, "seconds": 2, "starts": 4, "threads": 4, "seed": 5}, **fast)
    return dict(c, **kw)


def toml(c, path):
    """The constraints as a file, for the commands."""
    def val(v):
        return json.dumps(v) if not isinstance(v, bool) else str(v).lower()

    def table(name, d):
        rows = [f"[{name}]"] + [f"{k} = {val(v)}" for k, v in d.items() if not isinstance(v, dict)]
        return "\n".join(rows) + "\n" + "".join(table(f'{name}.{k}', v) for k, v in d.items() if isinstance(v, dict))
    with open(path, "w") as f:
        f.write("".join(table(k, v) for k, v in c.items()))
    return str(path)


def board(tmp_path, ics=4, seed=1, room=4.0, name="b.kicad_pcb"):
    """-> path of a board with its project file (fine rules) beside it."""
    body, size = design(ics, seed, room)
    pts = [(0, 0), (size[0], 0), size, (0, size[1])]                  # drawn as lines: KiCad reads a bare rectangle as a filled one
    edge = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n' for a, b in zip(pts, pts[1:] + pts[:1]))
    p = g.board(tmp_path, body, name=name, outline=(0, 0, *size), edge=edge)
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    with open(p, "w") as f:
        f.write(t.replace(old, LAYERS, 1))
    with open(p[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        json.dump({"board": {"design_settings": {"rules": RULES}}, "net_settings": {"classes": [CLASS]}}, f)
    return p
