"""Synthetic boards with heavy supplies (pure text, generic names): a large one in the proportions of a controller with a 48 A
feed, and small ones that each force one decision of the supply plan."""
import json
import random

import pcbgen as PG

EIGHT = ["F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu", "B.Cu"]
PLANES = ("In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu")
IDS = {"F.Cu": 0, "B.Cu": 2, **{f"In{i}.Cu": 2 + 2 * i for i in range(1, 7)}}


def thru(num, dx, dy, net, size, drill):
    return f'(pad "{num}" thru_hole circle (at {dx} {dy}) (size {size} {size}) (drill {drill}) (layers "*.Cu") (net "{net}"))'


def stud(ref, x, y, net, n=4, size=6.0, drill=3.2, pitch=8.0):
    """A connector: n round pins of one supply in a column, and a ground pin beside each."""
    pads = []
    for i in range(n):
        dy = (i - (n - 1) / 2) * pitch
        pads += [thru(str(2 * i + 1), 0, dy, net, size, drill), thru(str(2 * i + 2), -pitch, dy, "GND", size, drill)]
    return PG.fp(ref, x, y, pads)


def power(ref, x, y, vin, vout="", w=6.0, h=7.0, ground=True):
    """A switch, regulator or load: a large pad on each of its supplies, a ground pad and four small pins."""
    pads = [PG.pad("1", -w / 2 - 0.6, 0, vin, w, h)]
    if vout:
        pads.append(PG.pad("2", w / 2 + 0.6, 0, vout, w, h))
    if ground:
        pads.append(PG.pad("3", 0 if vout else w / 2 + 0.2, h / 2 + 1.6, "GND", 2.0, 1.2))
    pads += [PG.pad(str(4 + i), -w + 1.2 * i, -h / 2 - 1.2, "", 0.6, 1.0) for i in range(4)]
    return PG.fp(ref, x, y, pads)


def edge(pts):
    return "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
                   for a, b in zip(pts, pts[1:] + pts[:1]))


def keepout(x0, y0, x1, y1, layers="*.Cu", vias="not_allowed", copper="not_allowed"):
    return (f'(zone (net 0) (net_name "") (layers "{layers}") (name "wall") (hatch edge 0.5) '
            f'(keepout (tracks {copper}) (vias {vias}) (pads allowed) (copperpour {copper}) (footprints allowed)) '
            f'(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n')


def make(tmp_path, body, outline, layers=EIGHT, name="b.kicad_pcb", via=(0.6, 0.3), apart=None):
    """The board file and its project (net class, least sizes).  `outline`: (w, h) or a list of corner points.
    `apart` = {net: clearance}: these nets get a class of their own with that clearance."""
    pts = outline if isinstance(outline, list) else [(0, 0), (outline[0], 0), (outline[0], outline[1]), (0, outline[1])]
    p = PG.board(tmp_path, body, name=name, edge=edge(pts))
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    open(p, "w").write(t.replace(old, "(layers " + " ".join(f'({IDS[n]} "{n}" signal)' for n in layers) + ' (25 "Edge.Cuts" user))', 1))
    cls = {"name": "Default", "track_width": 0.15, "clearance": 0.15, "via_diameter": via[0], "via_drill": via[1], "diff_pair_gap": 0.25, "diff_pair_width": 0.2}
    least = {"min_clearance": 0.15, "min_track_width": 0.15, "min_via_diameter": via[0], "min_through_hole_diameter": via[1],
             "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25, "min_copper_edge_clearance": 0.5, "min_via_annular_width": 0.125}
    with open(p[:-len("kicad_pcb")] + "kicad_pro", "w") as f:
        own = [dict(cls, name=f"Apart{i}", clearance=mm) for i, mm in enumerate((apart or {}).values())]
        named = [{"netclass": f"Apart{i}", "pattern": net} for i, net in enumerate(apart or {})]
        json.dump({"board": {"design_settings": {"rules": least}}, "net_settings": {"classes": [cls] + own, "netclass_patterns": named}}, f)
    return p


def cons(supplies, layers=EIGHT, planes=PLANES, small=("V3",), seconds=60, peaks=None, **kw):
    """Constraints: `supplies` = {net: (source part, {load part: amps or None})}; a load with None has no declared current.
    `peaks` = {net: (amps, seconds)}: the short case of a supply beside the current that lasts."""
    c = {"flow": {"autoroute": dict({"enable": True, "threads": 4, "seconds": seconds, "seed": 1}, **kw)},
         "preroute": {"plane_layers": [n for n in layers if n in planes], "signal_layers": [n for n in layers if n not in planes]},
         "stackup": {"layers": [{"name": n, "type": "copper", "weight_oz": 2 if n in planes else 1} for n in layers]},
         "power": {n: {"pour": True, "max_current_ma": 500} for n in small}, "dcdrop": []}
    for net, (src, loads, *total) in supplies.items():
        amps = total[0] if total else sum(a for a in loads.values() if a)
        c["power"][net] = {"pour": True, "max_current_ma": round(amps * 1000), "source": src}
        c["dcdrop"] += [{"net": net, "from": src, "to": ref, "current_a": a} for ref, a in loads.items() if a]
    for net, (amps, secs) in (peaks or {}).items():
        c["power"][net].update(peak_a=amps, peak_s=secs)
    return c


# ------------------------------------------------------------------ the large board
# net: (amps, source, its place, {load: (amps, place)});  a part that is the load of one supply and the source of the next
# appears once, with both pads.  `SPREAD`: sources and loads far apart, as a placer without a supply term leaves them.
BIG = {
    "VBAT": ("J1", {"UA": 6.0, "UB": 3.0, "UC": 2.5, "QD": 1.5}),
    "VSW": ("UA", {"MA": 12.0, "MB": 10.0}),
    "VA": ("UB", {"LA": 3.0, "LB": 3.0, "UF": 3.0}),
    "VB": ("UC", {"UE": 4.5, "LC": 4.5}),
    "VC": ("QD", {"LD": 2.3, "LE": 3.0}),
    "VD": ("UE", {"LF": 5.0}),
    "VE": ("UF", {"LG": 2.4, "LH": 2.0}),
}
PEAKS = {"VBAT": (30.0, 0.1), "VSW": (35.0, 0.05), "VA": (14.0, 0.2)}       # the short case of the three heaviest: amps, seconds
SPREAD = {"J1": (14, 80), "UA": (97, 30), "UB": (60, 101), "UC": (97, 96), "QD": (42, 44), "MA": (142, 24), "MB": (142, 62),
          "LA": (62, 146), "LB": (92, 142), "UF": (30, 138), "UE": (130, 96), "LC": (136, 126), "LD": (22, 18), "LE": (62, 14),
          "LF": (148, 150), "LG": (14, 118), "LH": (14, 150)}
NEAR = {"J1": (14, 80), "UA": (34, 62), "UB": (34, 92), "UC": (34, 108), "QD": (34, 46), "MA": (64, 56), "MB": (64, 70),
        "LA": (60, 88), "LB": (60, 100), "UF": (50, 124), "UE": (62, 112), "LC": (50, 136), "LD": (50, 30), "LE": (64, 40),
        "LF": (84, 112), "LG": (72, 124), "LH": (72, 136)}


def big_parts(at, supplies=None):
    """The power parts of the large board at the places `at`."""
    supplies = supplies or BIG
    out_of = {src: net for net, (src, _) in supplies.items()}
    in_of = {ref: net for net, (_, loads) in supplies.items() for ref in loads}
    body = stud("J1", *at["J1"], "VBAT")
    for ref in sorted(set(in_of) | set(out_of) - {"J1"}):
        size = (8.0, 9.0) if ref in ("UA", "MA", "MB") else (6.0, 7.0)
        body += power(ref, *at[ref], in_of[ref], out_of.get(ref, ""), *size)
    return body


def filler(size, holes, seed=1, pitch=(6.0, 5.0), supply="V3"):
    """Small parts over the whole board except around `holes` (x, y, half width, half height): ICs with signals to their neighbours,
    resistors on those signals and capacitors on the small supply.  -> (text, count)"""
    rnd = random.Random(seed)
    nx, ny = int((size[0] - 8) / pitch[0]), int((size[1] - 8) / pitch[1])
    free = lambda x, y: not any(abs(x - hx) < hw and abs(y - hy) < hh for hx, hy, hw, hh in holes)      # noqa: E731
    cells = [(i, j) for j in range(ny) for i in range(nx) if free(5 + pitch[0] * i, 5 + pitch[1] * j)]
    ics = [c for c in cells if (c[0] + c[1]) % 2 == 0]
    index = {c: k for k, c in enumerate(ics)}
    nets = {c: ["GND", supply] for c in ics}
    for (i, j) in ics:
        for other in ((i + 1, j + 1), (i + 2, j), (i - 1, j + 1)):
            if other in index:
                for k in range(2):
                    name = f"S{index[(i, j)]}_{index[other]}_{k}"
                    nets[(i, j)].append(name)
                    nets[other].append(name)
    body, count = "", 0
    for c in cells:
        x, y = 5 + pitch[0] * c[0], 5 + pitch[1] * c[1]
        if c in index:
            v = nets[c]
            rnd.shuffle(v)
            body += PG.ic(f"U{100 + index[c]}", x, y, v, pitch=0.5)
        else:
            near = [n for d in ((1, 0), (-1, 0), (0, 1), (0, -1)) for n in nets.get((c[0] + d[0], c[1] + d[1]), [])[2:]]
            a = rnd.choice(near) if near and count % 3 else supply
            body += PG.two(f"{'R' if a != supply else 'C'}{200 + count}", x, y, a, "GND")
        count += 1
    return body, count


def big(tmp_path, near=False, fill=True, seed=1, name="big.kicad_pcb", at=None):
    """160 x 160 mm, 8 layers (4 planes of 2 oz, 4 signal layers of 1 oz), seven supplies: a feed of 13 A that lasts with 30 A for 0.1 s, one of
    22 A and one of 9 A, each with a short case, and four smaller ones; some 680 parts.
    `at`: other places for the power parts.  -> (board, constraints, part count)"""
    at = at or (NEAR if near else SPREAD)
    body = big_parts(at)
    holes = [(x, y, 13 if ref != "J1" else 14, 9 if ref != "J1" else 20) for ref, (x, y) in at.items()]
    text, count = filler((160, 160), holes, seed) if fill else ("", 0)
    return make(tmp_path, body + text, (160, 160), name=name), cons(BIG, peaks=PEAKS), count + len(at)


MID = {"VBAT": ("J1", {"UA": 8.0, "UB": 5.0}), "VSW": ("UA", {"MA": 12.0, "MB": 10.0}), "VA": ("UB", {"LA": 3.0, "LB": 3.0, "LC": 3.0})}
MID_AT = {"J1": (14, 50), "UA": (36, 30), "UB": (36, 70), "MA": (66, 22), "MB": (66, 40), "LA": (62, 60), "LB": (62, 74), "LC": (62, 88)}


def mid(tmp_path, seed=1, **kw):
    """120 x 100 mm, 8 layers, a feed of 13 A that lasts with 30 A for 0.1 s, a supply of 22 A and one of 9 A, each with a short
    case, the parts of each near each other; with the small parts 129 parts whose signals the router lays.
    -> (board, constraints, part count)"""
    holes = [(x, y, 13 if ref != "J1" else 14, 9 if ref != "J1" else 20) for ref, (x, y) in MID_AT.items()]
    text, count = filler((120, 100), holes, seed, pitch=(7.5, 6.5))
    return (make(tmp_path, big_parts(MID_AT, MID) + text, (120, 100), name="mid.kicad_pcb"), cons(MID, peaks=PEAKS, **kw),
            count + len(MID_AT))


# ------------------------------------------------------------------ small boards, one decision each
def two_parts(tmp_path, amps=12.0):
    """A source and a load 40 mm apart on an open board."""
    return make(tmp_path, power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP"), (60, 30)), cons({"VP": ("U1", {"U2": amps})})


def channel(tmp_path, amps=12.0, wide=5.0, layers=EIGHT, planes=PLANES):
    """A source and a load 40 mm apart with a wall across the board between them that leaves one channel `wide` mm open."""
    y0 = 15 - wide / 2
    body = power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + keepout(29, 0.2, 31, y0) + keepout(29, y0 + wide, 31, 29.8)
    return make(tmp_path, body, (60, 30), layers=layers), cons({"VP": ("U1", {"U2": amps})}, layers=layers, planes=planes)


def tree(tmp_path, loads=(6.0, 3.0, 1.5), unknown=False):
    """One source and loads in a row behind each other: every branch carries only what lies behind it."""
    body = power("U1", 10, 12, "VP")
    for i, _ in enumerate(loads):
        body += power(f"U{i + 2}", 30 + 20 * i, 12, "VP")
    if unknown:
        body += power("U9", 30, 30, "VP")
    draws = {f"U{i + 2}": a for i, a in enumerate(loads)}
    c = cons({"VP": ("U1", dict(draws, **({"U9": None} if unknown else {})), sum(loads) + (2.0 if unknown else 0))})
    return make(tmp_path, body, (40 + 20 * len(loads), 40 if unknown else 24)), c


def neck(tmp_path, amps=40.0, waist=6.0, ground=(), apart=None):
    """The outline itself narrows between source and load: no placement and no layer gives the width.
    `ground`: planes with a ground area in the file; all but the first give area.  `apart`: see make()."""
    a, b = 20 - waist / 2, 20 + waist / 2
    pts = [(0, 0), (30, 0), (30, a), (40, a), (40, 0), (70, 0), (70, 40), (40, 40), (40, b), (30, b), (30, 40), (0, 40)]
    body = power("U1", 14, 20, "VP", w=8.0, h=9.0) + power("U2", 56, 20, "VP", w=8.0, h=9.0)
    body += "".join(ground_area(n, size=(70, 40)) for n in ground)
    return make(tmp_path, body, pts, apart=apart), cons({"VP": ("U1", {"U2": amps})}, ground_gives=list(ground[1:]))


def crowd(tmp_path, amps=20.0, moved=None):
    """A row of through-hole pins of other nets stands across the way between source and load: they have to step aside.
    `moved` = {part: (dx, dy)}: the same board after a placer has followed the moves a plan named."""
    def at(ref, x, y):
        dx, dy = (moved or {}).get(ref, (0.0, 0.0))
        return x + dx, y + dy
    pins = "".join(PG.fp(f"J{i}", *at(f"J{i}", 30, 2.2 + 2.0 * i), [thru("1", 0, 0, f"N{i}", 1.7, 1.0)]) for i in range(13))
    tails = "".join(PG.two(f"R{i}", *at(f"R{i}", 36, 2.2 + 2.0 * i), f"N{i}", "GND") for i in range(13))
    body = power("U1", *at("U1", 12, 14), "VP") + power("U2", *at("U2", 48, 14), "VP") + pins + tails
    return make(tmp_path, body, (60, 28)), cons({"VP": ("U1", {"U2": amps})})


def two_supplies(tmp_path):
    """Two supplies that cross: each needs most of the board's width, on planes they have to share."""
    body = (power("U1", 8, 20, "VP") + power("U2", 52, 20, "VP") + power("U3", 30, 6, "VQ", ground=False) + power("U4", 30, 35, "VQ", ground=False))
    return make(tmp_path, body, (60, 41)), cons({"VP": ("U1", {"U2": 14.0}), "VQ": ("U3", {"U4": 9.0})})


def lanes(tmp_path, amps=12.0, gap=None, shut=False):
    """Three supplies one above the other, each from left to right in a way of its own.  `gap`: a wall across the board leaves
    one channel of that width for all three.  `shut`: copper gets nowhere near the load of the first one."""
    body = "".join(power(f"U{2 * i + 1}", 10, 8 + 14 * i, f"SUP{i + 1}") + power(f"U{2 * i + 2}", 50, 8 + 14 * i, f"SUP{i + 1}") for i in range(3))
    if gap:
        body += keepout(29, 0.2, 31, 22 - gap / 2) + keepout(29, 22 + gap / 2, 31, 43.8)
    if shut:
        body += keepout(40, 0.2, 59.8, 14.5)
    return make(tmp_path, body, (60, 44)), cons({f"SUP{i + 1}": (f"U{2 * i + 1}", {f"U{2 * i + 2}": amps}) for i in range(3)})


def no_vias(tmp_path, amps=12.0):
    """A source and a load on the top with a wall across the top between them, and no via may stand on the side of the load."""
    body = power("U1", 10, 15, "SUP1") + power("U2", 50, 15, "SUP1") + keepout(29, 0.2, 31, 29.8, layers="F.Cu") + keepout(31, 0.2, 59.8, 29.8, copper="allowed")
    return make(tmp_path, body, (60, 30)), cons({"SUP1": ("U1", {"U2": amps})})


def returning(tmp_path, amps=12.0, pad=(6.0, 2.4), peak=None, walled=False, declared=True, hole=0.0, more="", thermal=0.0):
    """What U2 takes comes back through its one pad on the ground, of the size `pad`; a row on GND declares it (`peak`: amps
    and seconds of its short case).  `walled`: vias may stand nowhere round that pad but in the gap to the supply's pad.
    `hole`: the drill of that pad when it is a pin through the board.  `more`: what else is on the board.  `thermal`: the
    drill of one plated hole in the middle of that pad (a pad of the same number, 0.3 mm of copper round the hole)."""
    back = [thru("3", 1.0 + pad[0] / 2, 0, "GND", pad[1], hole) if hole else PG.pad("3", 1.0 + pad[0] / 2, 0, "GND", *pad)]
    back += [thru("3", 1.0 + pad[0] / 2, 0, "GND", thermal + 0.6, thermal)] if thermal else []
    load = PG.fp("U2", 46, 15, [PG.pad("1", -3.6, 0, "VP", 6.0, 7.0)] + back)
    x1, y = 47 + pad[0], pad[1] / 2 + 0.6
    walls = keepout(46.6, 0.2, 59.8, 15 - y) + keepout(46.6, 15 + y, 59.8, 29.8) + keepout(x1 + 0.6, 15 - y, 59.8, 15 + y) if walled else ""
    c = cons({"VP": ("U1", {"U2": amps})})
    if declared:
        c["dcdrop"].append(dict({"net": "GND", "from": "U2", "current_a": amps}, **({"peak_a": peak[0], "peak_s": peak[1]} if peak else {})))
    return make(tmp_path, power("U1", 10, 15, "VP") + load + walls + more, (60, 30)), c


def vias_only_in(room, far=5.0):
    """Vias may stand nowhere within `far` of the box `room` (x0, y0, x1, y1) but inside it; copper may be everywhere."""
    x0, y0, x1, y1 = room
    boxes = [(x0 - far, y0 - far, x1 + far, y0), (x0 - far, y1, x1 + far, y1 + far), (x0 - far, y0, x0, y1), (x1, y0, x1 + far, y1)]
    return "".join(keepout(*b, copper="allowed") for b in boxes)


def two_returns(tmp_path, small=1.9, room=None, **kw):
    """The board of returning() with a second, small load U5 beside it: each returns its own current through its own ground
    pad, each declared in a row of its own.  `room`: the only box in which vias may stand round the ground pad of U5 (at 31.2, 11.1; 2.0 x 1.2 mm)."""
    fence = vias_only_in(room) if room else ""
    board, c = returning(tmp_path, more=power("U5", 28, 6, "VP") + fence, **kw)
    amps = c["power"]["VP"]["max_current_ma"] / 1000
    d = cons({"VP": ("U1", {"U2": amps, "U5": small})})
    d["dcdrop"] += [r for r in c["dcdrop"] if r["net"] == "GND"] + [{"net": "GND", "from": "U5", "current_a": small}]
    return board, d


# ---- boards on which a plan can look good and the filled copper is not (the measurement has to say so) ----

def _pair(body, loads=None, amps=12.0):
    return body, cons({"VP": ("U1", loads or {"U2": amps})})


def area_wall(tmp_path, open_mm=0.0):
    """The channel board with a wall that forbids only copper areas (tracks and vias may pass), `open_mm` left open."""
    wall = lambda y0, y1: keepout(29, y0, 31, y1).replace("(tracks not_allowed) (vias not_allowed)", "(tracks allowed) (vias allowed)")   # noqa: E731
    walls = wall(0.2, 15 - open_mm / 2) + wall(15 + open_mm / 2, 29.8) if open_mm else wall(0.2, 29.8)
    body, c = _pair(power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + walls)
    return make(tmp_path, body, (60, 30)), c


def spokes(tmp_path):
    """Source and load in the open, but the load's pad joins areas through thermal spokes only (set on the pad itself)."""
    body, c = _pair(power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP"))
    board = make(tmp_path, body, (60, 30))
    with open(board) as f:
        text = f.read()
    head, _, tail = text.rpartition('(net "VP"))')                    # the last VP pad is the load's
    with open(board, "w") as f:
        f.write(head + '(net "VP") (zone_connect 1) (thermal_bridge_width 0.25) (thermal_gap 0.5))' + tail)
    return board, c


def small_source(tmp_path):
    """12 A out of a source pad of 0.5 x 0.5 mm."""
    pads = [PG.pad("1", 0, 0, "VP", 0.5, 0.5), PG.pad("2", 0, 3, "GND", 0.5, 0.5)] + [PG.pad(str(i), i, -3, "", 0.5, 0.5) for i in range(3, 7)]
    body, c = _pair(PG.fp("U1", 10, 15, pads) + power("U2", 50, 15, "VP"))
    return make(tmp_path, body, (60, 30)), c


def through_part(tmp_path):
    """U2 has two pads of the supply 16 mm apart with a closed wall between them; U3 lies behind the wall.  The only way to U3
    is through U2 itself, which is not copper of the board."""
    two = PG.fp("U2", 30, 15, [PG.pad("1", -8, 0, "VP", 4, 7), PG.pad("2", 8, 0, "VP", 4, 7), PG.pad("3", 0, 10, "GND", 2, 1.2)])
    body, c = _pair(power("U1", 8, 15, "VP") + two + power("U3", 54, 15, "VP") + keepout(29.5, 0.2, 30.5, 29.8), loads={"U2": 2.0, "U3": 10.0})
    return make(tmp_path, body, (60, 30)), c


def close_pads(tmp_path, gap=2.6, open_mm=1.0):
    """Two 4 x 4 mm pads `gap` apart with a wall between them that leaves `open_mm` open."""
    part = lambda r, x: PG.fp(r, x, 15, [PG.pad("1", 0, 0, "VP", 4, 4), PG.pad("2", 0, 6, "GND", 1, 1)]   # noqa: E731
                              + [PG.pad(str(i), i - 4, -6, "", 0.5, 0.5) for i in range(3, 7)])
    x = 22 + gap / 2
    body, c = _pair(part("U1", 20) + part("U2", 24 + gap) + keepout(x - 0.15, 0.2, x + 0.15, 15 - open_mm / 2) + keepout(x - 0.15, 15 + open_mm / 2, x + 0.15, 29.8))
    return make(tmp_path, body, (60, 30)), c


# ---- boards on which the ground or a pair is at stake (the count of KiCad's own fill has to say so) ----

def ground_area(layer, size=(60, 30), net="GND"):
    """A copper area of `net` over the whole board on one layer, as a board file has it."""
    w, h = size
    return (f'(zone (net_name "{net}") (net "{net}") (layer "{layer}") (hatch edge 0.5) (connect_pads yes (clearance 0.2)) (min_thickness 0.2) '
            f'(fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) (polygon (pts (xy 0.5 0.5) (xy {w - 0.5} 0.5) (xy {w - 0.5} {h - 0.5}) (xy 0.5 {h - 0.5}))))\n')


def pins_across(x=30):
    """Through pins of other nets in a column: a loose row in the middle and, at both ends, pins so close to each other and to
    the board edge that no copper passes between them."""
    loose = "".join(PG.fp(f"J{i}", x, 6 + 2.0 * i, [thru("1", 0, 0, f"N{i}", 1.0, 0.5)]) for i in range(10))
    tight = "".join(PG.fp(f"K{i}", x, y, [thru("1", 0, 0, f"M{i}", 1.5, 0.8)]) for i, y in enumerate([1.3, 2.9, 4.3, 25.7, 27.1, 28.7]))
    return loose + tight


def across_pins(tmp_path, amps=6.0):
    """Source and load on either side of a column of pins.  The file has ground on In1 and In6, and the constraints let In6 give
    area: what a supply takes there across the column leaves the ground joined only by the strips along the edge, and those
    the pins close."""
    body = power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + pins_across() + ground_area("In1.Cu") + ground_area("In6.Cu")
    return make(tmp_path, body, (60, 30)), cons({"VP": ("U1", {"U2": amps})}, ground_gives=["In6.Cu"])


def ground_in_file(tmp_path, gives=(), walled=False):
    """The board file has ground on In3 and In4 and the supply on In1: not where the position in the stack would put them.
    `walled`: a wall on every layer but the two ground planes stands between source and load."""
    wall = keepout(29, 0.2, 31, 29.8, '" "'.join(n for n in EIGHT if n not in ("In3.Cu", "In4.Cu"))) if walled else ""
    body = power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + ground_area("In3.Cu") + ground_area("In4.Cu") + ground_area("In1.Cu", net="VP") + wall
    return make(tmp_path, body, (60, 30)), cons({"VP": ("U1", {"U2": 14.0})}, **({"ground_gives": list(gives)} if gives else {}))


def edge_pocket(tmp_path, amps=6.0):
    """A wide wall that the supply crosses only on the ground plane that gives, in a window beside the board edge; two short
    walls on that plane reach from the edge inward.  The supply's area closes the ground between them off: too near the edge
    for the supply to take, so it is ground that needs a via."""
    others = '" "'.join(n for n in EIGHT if n not in ("In1.Cu", "In6.Cu"))
    wall = keepout(22, 0.2, 38, 29.8, others, vias="allowed") + keepout(22, 8, 38, 25, "In6.Cu")
    notch = keepout(24, 0.2, 24.5, 5, "In6.Cu") + keepout(35.5, 0.2, 36, 5, "In6.Cu")
    body = power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + ground_area("In1.Cu") + ground_area("In6.Cu") + wall + notch
    return make(tmp_path, body, (60, 30)), cons({"VP": ("U1", {"U2": amps})}, ground_gives=["In6.Cu"])


def pair_over(tmp_path, is_laid=True):
    """The board of across_pins with a pair on the back, from one short edge to the other, between source and load: laid and
    held by the constraints, or only its pads."""
    net = lambda n, dx: f'(pad "{n}" smd rect (at {dx} 0) (size 0.3 0.6) (layers "B.Cu") (net "USB_{"P" if n == "1" else "N"}"))'    # noqa: E731
    ends = "".join(PG.fp(f"R{i}", 24.25, y, [net("1", -0.25), net("2", 0.25)]) for i, y in ((1, 2.2), (2, 27.8)))
    track = lambda n, x: f'(segment (start {x} 2.2) (end {x} 27.8) (width 0.2) (layer "B.Cu") (net "{n}"))\n'                      # noqa: E731
    body = (power("U1", 10, 15, "VP") + power("U2", 50, 15, "VP") + pins_across() + ends + ground_area("In1.Cu") + ground_area("In6.Cu")
            + (track("USB_P", 24) + track("USB_N", 24.5) if is_laid else ""))
    c = cons({"VP": ("U1", {"U2": 5.5})}, ground_gives=["In6.Cu"])
    if is_laid:
        c["route"] = {"controlled": ["USB_P", "USB_N"]}
    return make(tmp_path, body, (60, 30)), c


def field(tmp_path, amps=12.0, cols=6, pitch=1.0, boxed=False):
    """Between source and load stands a field of small signal pads over the whole width of the board, each with its partner half a
    board away.  A hole kept for every one of them leaves the supply no way on any layer; led out on their own layer they leave all.
    `boxed`: one more small pad inside the field, with a ring of a bare pad's copper round it: it has no way out but a hole."""
    rows = int(28 / pitch) // 2 * 2
    pads = [PG.pad(str(1 + r * cols + c), (c - (cols - 1) / 2) * pitch, (r - (rows - 1) / 2) * pitch, f"F{r % (rows // 2)}_{c}", 0.4, 0.4)
            for r in range(rows) for c in range(cols)]
    more = ""
    if boxed:
        ring = [PG.pad("2", 0, -1.4, "", 3.2, 0.4), PG.pad("3", 0, 1.4, "", 3.2, 0.4), PG.pad("4", -1.4, 0, "", 0.4, 3.2), PG.pad("5", 1.4, 0, "", 0.4, 3.2)]
        more = PG.fp("U5", 42, 15, [PG.pad("1", 0, 0, "BOX", 0.4, 0.4)] + ring) + PG.fp("U6", 42, 25, [PG.pad("1", 0, 0, "BOX", 0.4, 0.4)])
    body = power("U1", 10, 15, "VP") + power("U2", 56, 15, "VP") + PG.fp("U3", 32, 15, pads) + more
    return make(tmp_path, body, (66, 30)), cons({"VP": ("U1", {"U2": amps})})
