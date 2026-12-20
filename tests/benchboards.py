"""Synthetic boards for placement benchmarks (tools/bench-placement.py) and tests.  Four generic architectures, no real design:

  procio     a 64-pin controller, four fixed edge connectors whose pins arrive in shuffled order, one series part per line
  powerbank  eight identical power channels to a fixed screw connector with shuffled destinations, wide output copper
  mixed      eight input filters in front of two quad amplifiers, four differential pairs through protection parts to a connector
  mech       procio on an outline with a narrow waist, mounting holes, keep-outs and a tall fixed part in the middle

build(kind, seed) -> (board text, constraints text, project json).  The parts start scattered in a legal random arrangement."""
import json
import math
import random

HEAD = '(kicad_pcb (version 20260206) (generator "bench") (generator_version "10.0")\n(general (thickness 1.6))\n(paper "A3")\n(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (1 "F.Mask" user) (3 "B.Mask" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (29 "B.CrtYd" user) (35 "F.Fab" user))\n(setup (pad_to_mask_clearance 0))\n'
KINDS = ("procio", "powerbank", "mixed", "mech")


class Part:
    def __init__(self, ref, pads, court, fixed=None, name="X"):
        self.ref, self.pads, self.court, self.fixed, self.name = ref, pads, court, fixed, name


def two(ref, a, b, name="R0603"):
    return Part(ref, [("1", -.8, 0, .8, .9, a), ("2", .8, 0, .8, .9, b)], (1.45, .75), name=name)


def row(ref, nets, pos, pitch=2.54, name="CONN"):
    n = len(nets)
    return Part(ref, [(str(i + 1), 0, (i - (n - 1) / 2) * pitch, 1.6, 1.6, v, .9) for i, v in enumerate(nets)],
                (1.6, n * pitch / 2 + .4), fixed=pos, name=f"{name}{n}")


def quad(ref, nets, pitch=.5):
    n = len(nets) // 4
    h = (n - 1) * pitch / 2 + 1.6
    pads = []
    for i, v in enumerate(nets):
        s, k = divmod(i, n)
        o = (k - (n - 1) / 2) * pitch
        pads.append((str(i + 1),) + [(-h, o, 1.2, .28), (o, h, .28, 1.2), (h, -o, 1.2, .28), (-o, -h, .28, 1.2)][s] + (v,))
    return Part(ref, pads, (h + .9, h + .9), name=f"QFP{len(nets)}")


def soic(ref, nets, pitch=1.27, half=2.7):
    n = len(nets) // 2
    pads = [(str(i + 1), -half, (i - (n - 1) / 2) * pitch, 1.5, .6, v) for i, v in enumerate(nets[:n])]
    pads += [(str(n + i + 1), half, ((n - 1) / 2 - i) * pitch, 1.5, .6, v) for i, v in enumerate(nets[n:])]
    return Part(ref, pads, (half + 1., n * pitch / 2 + .4), name=f"SOIC{2 * n}")


def fet(ref, g, s, d):
    return Part(ref, [("1", -2.3, 3.1, 1.2, 2., g), ("3", 2.3, 3.1, 1.2, 2., s), ("2", 0, -2., 5.6, 5.8, d)], (3.2, 5.2), name="DPAK")


def procio(rng, w=90, h=70, at=None):
    con = {"J1": [], "J2": [], "J3": [], "J4": []}
    parts, mcu = [], []
    lines = [f"IO{i}" for i in range(48)]
    order = lines[:]
    rng.shuffle(order)
    for i, n in enumerate(order):
        con[f"J{i // 12 + 1}"].append(n + "_X")
    for i in range(64):
        k = i % 16
        mcu.append("GND" if k == 15 else "VDD" if k == 7 else "")
    free = [i for i, v in enumerate(mcu) if not v][:48]
    for i, n in zip(free, lines):
        mcu[i] = n
    for i in range(64):
        mcu[i] = mcu[i] or f"NC{i}"
    parts.append(quad("U1", mcu))
    parts += [two(f"R{i + 1}", n, n + "_X") for i, n in enumerate(lines)]
    parts += [two(f"C{i + 1}", "VDD", "GND", "C0603") for i in range(4)]
    at = at or {"J1": (4, h / 2, 0), "J2": (w - 4, h / 2, 0), "J3": (w / 2, 4, 90), "J4": (w / 2, h - 4, 90)}
    parts += [row(j, v, at[j]) for j, v in con.items()]
    return parts, "", [(0, 0, w, h)]


def powerbank(rng, w=130, h=90):
    n = 8
    ch = list(range(n))
    rng.shuffle(ch)
    parts = [quad("U1", [f"IN{i // 2}" if i % 2 == 0 and i < 16 else f"FB{i // 2}" if i < 16 else "VDD" if i in (20, 40) else "GND" if i in (24, 44) else f"NC{i}" for i in range(48)])]
    for i in range(n):
        parts += [soic(f"U{i + 2}", [f"IN{i}", "VDD", f"SNS{i}", "GND", f"G{i}", f"OUT{i}", "VM", f"FB{i}"]),
                  fet(f"Q{i + 1}", f"GR{i}", f"SNS{i}", f"OUT{i}"),
                  two(f"R{4 * i + 1}", f"G{i}", f"GR{i}"), two(f"R{4 * i + 2}", f"SNS{i}", "GND", "R2512"),
                  two(f"R{4 * i + 3}", f"GR{i}", "GND"), two(f"R{4 * i + 4}", f"FB{i}", "GND"),
                  two(f"C{i + 1}", "VDD", "GND", "C0603")]
    parts.append(row("J1", [f"OUT{i}" for i in ch], (w - 6, h / 2, 0), pitch=5.08, name="POWER"))
    parts.append(row("J2", ["VM", "VM", "VDD", "GND", "GND"], (6, h / 2, 0), pitch=5.08, name="POWER"))
    cons = "".join(f'[power."OUT{i}"]\nmax_current_ma = 2000\nwidth_mm = 1.0\n' for i in range(n)) + '[power."VM"]\npour = true\n'
    return parts, cons, [(0, 0, w, h)]


def mixed(rng, w=100, h=75):
    n = 8
    ch = list(range(n))
    rng.shuffle(ch)
    parts = []
    for i in range(n):
        parts += [two(f"R{3 * i + 1}", f"AIN{i}", f"F{i}"), two(f"R{3 * i + 2}", f"F{i}", "GND"), two(f"C{i + 1}", f"F{i}", "GND", "C0603"),
                  two(f"R{3 * i + 3}", f"AO{i}", f"ADC{i}")]
    for u in range(2):
        a = [4 * u + k for k in range(4)]
        parts.append(soic(f"U{u + 2}", [f"AO{a[0]}", f"AO{a[0]}", f"F{a[0]}", "VDD", f"F{a[1]}", f"AO{a[1]}", f"AO{a[1]}",
                                        f"AO{a[2]}", f"AO{a[2]}", f"F{a[2]}", "GND", f"F{a[3]}", f"AO{a[3]}", f"AO{a[3]}"]))
    mcu = [f"NC{i}" for i in range(64)]
    for i in range(n):
        mcu[4 + i] = f"ADC{i}"
    for i in range(4):
        mcu[34 + 3 * i], mcu[35 + 3 * i] = f"LINK{i}_P", f"LINK{i}_N"
    mcu[0], mcu[16], mcu[1], mcu[17] = "VDD", "VDD", "GND", "GND"
    parts.append(quad("U1", mcu))
    order = list(range(4))
    rng.shuffle(order)
    for i in range(4):
        parts.append(Part(f"D{i + 1}", [("1", -1.1, -.95, .9, .5, f"LINK{i}_P"), ("2", -1.1, .95, .9, .5, f"LINK{i}_N"), ("3", 1.1, 0, .9, .5, "GND")], (1.8, 1.5), name="SOT23"))
    parts.append(row("J1", [f"AIN{i}" for i in ch], (4, h / 2, 0)))
    parts.append(row("J2", [x for i in order for x in (f"LINK{i}_P", f"LINK{i}_N", "GND")], (w - 4, h / 2, 0)))
    return parts, "[pairs.LINK]\nwidth_mm = 0.2\ngap_mm = 0.2\n", [(0, 0, w, h)]


def mech(rng):
    w, h = 110, 75
    parts, cons, _ = procio(rng, w, h, at={"J1": (4, 40, 0), "J2": (w - 4, 40, 0), "J3": (25, 4, 90), "J4": (85, h - 4, 90)})
    for k, (x, y) in enumerate(((4, 4), (w - 4, 4), (4, h - 4), (w - 4, h - 4))):
        parts.append(Part(f"H{k + 1}", [("1", 0, 0, 5.5, 5.5, "GND", 3.2)], (3.2, 3.2), fixed=(x, y, 0), name="MountingHole"))
    parts.append(Part("T1", [(str(k + 1), (k % 2 * 2 - 1) * 5, (k // 2 * 2 - 1) * 5, 2, 2, "GND" if k else "VDD", 1.2) for k in range(4)], (8, 8), fixed=(55, 37, 0), name="TALL"))
    return parts, cons, [(0, 0, w, h), (48, 0, 62, 16), (48, 60, 62, 75)]          # the outline, then the two notches of the waist


def _outline(rects):
    x0, y0, x1, y1 = rects[0]
    if len(rects) == 1:
        p = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    else:
        a, b = rects[1], rects[2]
        p = [(x0, y0), (a[0], y0), (a[0], a[3]), (a[2], a[3]), (a[2], y0), (x1, y0), (x1, y1), (b[2], y1), (b[2], b[1]), (b[0], b[1]), (b[0], y1), (x0, y1)]
    return "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.05) (type solid)) (layer "Edge.Cuts"))\n' for a, b in zip(p, p[1:] + p[:1]))


def _scatter(parts, rects, rng):
    """legal random poses: the fixed parts first, then the largest first."""
    x0, y0, x1, y1 = rects[0]
    boxes = [(r[0] - 1, r[1] - 1, r[2] + 1, r[3] + 1) for r in rects[1:]]
    out = {}

    def box(p, x, y, a):
        cx, cy = p.court if a % 180 == 0 else p.court[::-1]
        return (x - cx, y - cy, x + cx, y + cy)

    for p in sorted(parts, key=lambda p: (p.fixed is None, -p.court[0] * p.court[1], p.ref)):
        if p.fixed:
            out[p.ref] = p.fixed
            boxes.append(box(p, *p.fixed))
            continue
        for k in range(20000):
            x, y, a = round(rng.uniform(x0, x1) * 2) / 2, round(rng.uniform(y0, y1) * 2) / 2, rng.choice((0, 90, 180, 270))
            b = box(p, x, y, a)
            g = .6 if k < 12000 else .25
            if b[0] > x0 + 1 and b[1] > y0 + 1 and b[2] < x1 - 1 and b[3] < y1 - 1 and not any(
                    b[0] - g < q[2] and b[2] + g > q[0] and b[1] - g < q[3] and b[3] + g > q[1] for q in boxes):
                out[p.ref] = (x, y, a)
                boxes.append(b)
                break
        else:
            raise RuntimeError(f"no room for {p.ref}")
    return out


def build(kind, seed=1):
    rng = random.Random(f"{kind}-net")                    # the circuit is the same for every seed; the seed is the starting arrangement
    parts, cons, rects = globals()[kind](rng)
    pose = _scatter(parts, rects, random.Random(seed))
    t = [HEAD, _outline(rects)]
    for p in parts:
        x, y, a = pose[p.ref]
        pads = []
        for q in p.pads:
            num, dx, dy, w, h, net = q[:6]
            net = f' (net "{net}")' if net and not net.startswith("NC") else ""
            if len(q) > 6:
                pads.append(f'(pad "{num}" thru_hole circle (at {dx:g} {dy:g} {a}) (size {w:g} {h:g}) (drill {q[6]:g}) (layers "*.Cu" "*.Mask"){net})')
            else:
                pads.append(f'(pad "{num}" smd rect (at {dx:g} {dy:g} {a}) (size {w:g} {h:g}) (layers "F.Cu" "F.Mask"){net})')
        cx, cy = p.court
        t.append(f'(footprint "bench:{p.name}" (layer "F.Cu") (at {x:g} {y:g} {a}) (property "Reference" "{p.ref}" (at 0 0 0) (layer "F.SilkS") (hide yes)) '
                 f'(property "Value" "{p.name}" (at 0 0 0) (layer "F.Fab") (hide yes)) (attr {"through_hole" if len(p.pads[0]) > 6 else "smd"}) '
                 f'(fp_rect (start {-cx:g} {-cy:g}) (end {cx:g} {cy:g}) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd")) {" ".join(pads)})\n')
    x0, y0, x1, y1 = rects[0]
    for net, layer in (("GND", "In1.Cu"), ("VM" if kind == "powerbank" else "VDD", "In2.Cu")):
        t.append(f'(zone (net "{net}") (net_name "{net}") (layer "{layer}") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.2) '
                 f'(fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) (polygon (pts (xy {x0 + .5} {y0 + .5}) (xy {x1 - .5} {y0 + .5}) (xy {x1 - .5} {y1 - .5}) (xy {x0 + .5} {y1 - .5}))))\n')
    t.append(")\n")
    fixed = [p.ref for p in parts if p.fixed]
    cons = f'[flow]\ncustody = "off"\n[placement]\nfixed = {json.dumps(fixed)}\nsides = "front"\n[preroute]\nsignal_layers = ["F.Cu", "B.Cu"]\n[power.VDD]\npour = true\n' + cons
    cls = {"name": "Default", "clearance": .15, "track_width": .2, "via_diameter": .6, "via_drill": .3, "diff_pair_gap": .2, "diff_pair_width": .2,
           "microvia_diameter": .3, "microvia_drill": .1, "priority": 2147483647}
    pro = {"board": {"design_settings": {"rules": {"min_clearance": .15, "min_track_width": .15, "min_via_diameter": .5, "min_through_hole_diameter": .3, "min_copper_edge_clearance": .3}}},
           "meta": {"filename": "bench.kicad_pro", "version": 3}, "net_settings": {"classes": [cls], "meta": {"version": 4}}}
    return "".join(t), cons, json.dumps(pro, indent=1)


def write(folder, kind, seed=1):
    """-> (board path, constraints path)"""
    b, c, p = build(kind, seed)
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / f"{kind}-{seed}"
    for ext, s in ((".kicad_pcb", b), (".toml", c), (".kicad_pro", p)):
        stem.with_suffix(ext).write_text(s)
    return str(stem) + ".kicad_pcb", str(stem) + ".toml"
