"""layerplan: what each copper layer is for, whether the layer count is enough, and the question when it is not.

A table of structures per layer count (STRUCTURES) says which layer carries signals, ground or supply areas, and when a structure
applies.  Rules every structure follows; one that breaks a rule names it in `gives_up`, and violations() finds exactly those:
  * every signal layer lies next to a ground layer, so every track has its return path beside it;
  * a supply layer lies next to ground;
  * planes lie in mirrored places, so the board does not warp.
Controlled pairs and RF go on layers next to a ground layer (controlled_layers), those that touch no supply layer first.

Roles written in the constraints always win: `[preroute] signal_layers / plane_layers`, `[stackup] planes` (preroute.layer_split).  Where
they leave a supply that needs an area without a layer that may carry one, conflict() says so before routing and gives the lines to
write.  "Needs an area" = `[power."NET"]` asks for a pour and its width is over the pour limit (power.POUR_OVER_MM); a narrower one is
laid as a track of its full width.  The whole-board engine lays supply areas only on plane layers BETWEEN the first and the last
plane layer, so it needs three plane layers; the net-by-net flow pours on the layers the tracks lie on.

FluxPlace never adds a layer by itself: it reports, it asks (questions.py), the person decides."""
import math
import re

from . import netclass as NC, power as PW, preroute as PR

FAIL, WARN = "FAIL", "WARN"
ALTIUM4 = "Altium, PCB Stackup Basics (resources.altium.com/p/pcb-stackup-basics)"
ICD = "ICD application note AN2011_2, Multilayer PCB Stackup Planning (B. Olney)"
RULES = "derived from the three rules above, no published structure cited"

# one letter per copper layer from the front to the back: S signals, G ground, P supply areas.  Per count: the lightest first, the
# first one with enough P layers is taken.
STRUCTURES = {
    2: [{"stack": "SS", "when": "no controlled pair or RF net; ground is a pour on both sides, supplies are tracks or local pours",
         "gives_up": ["signal without ground"], "source": RULES}],
    4: [{"stack": "SGGS", "when": "no supply needs an area: supplies are tracks on the signal layers", "gives_up": [], "source": ALTIUM4},
        {"stack": "SGPS", "when": "supplies need areas; controlled pairs only on the front, the back refers to the supply layer",
         "gives_up": ["signal without ground"], "source": ICD + ": planes in the centre, each signal layer close to its plane"}],
    6: [{"stack": "SGSSGS", "when": "no supply needs an area; most signal layers", "gives_up": [],
         "source": ICD + ": two signal layers between the planes of a four-layer board"},
        {"stack": "SGSPGS", "when": "supplies need areas", "gives_up": ["planes not mirrored"], "source": ALTIUM4}],
    8: [{"stack": "SGSGGSGS", "when": "no supply needs an area", "gives_up": [],
         "source": ICD + ": two planes added in the centre of the six-layer board"},
        {"stack": "SGSPGSGS", "when": "supplies need one layer of areas", "gives_up": [], "source": ALTIUM4},
        {"stack": "SGPGSPGS", "when": "supplies need two layers of areas", "gives_up": ["planes not mirrored"], "source": RULES}],
    10: [{"stack": "SGSSGGSSGS", "when": "no supply needs an area; six signal layers", "gives_up": [],
          "source": ICD + ": six routing layers and four planes"},
         {"stack": "SGSSGPGSGS", "when": "supplies need one layer of areas", "gives_up": ["planes not mirrored"], "source": RULES},
         {"stack": "SGSPGGPSGS", "when": "supplies need two layers of areas", "gives_up": [], "source": RULES}],
}
COUNTS = tuple(sorted(STRUCTURES))
WORD = {"S": "Sig", "G": "GND", "P": "PWR"}


def spell(stack):
    """'SGPS' -> 'Sig/GND/PWR/Sig'"""
    return "/".join(WORD[c] for c in stack)


def violations(stack):
    """The rules a structure breaks, each once."""
    beside = lambda i: stack[max(0, i - 1):i] + stack[i + 1:i + 2]                                 # noqa: E731
    out = []
    if any(c == "S" and "G" not in beside(i) for i, c in enumerate(stack)):
        out.append("signal without ground")
    if any(c == "P" and "G" not in beside(i) for i, c in enumerate(stack)):
        out.append("supply without ground")
    if any((a == "S") != (b == "S") for a, b in zip(stack, reversed(stack))):
        out.append("planes not mirrored")
    return out


def controlled_layers(stack):
    """Indices of the signal layers a controlled pair or RF net may use: next to ground; those beside a supply layer come last."""
    beside = lambda i: stack[max(0, i - 1):i] + stack[i + 1:i + 2]                                 # noqa: E731
    ok = [i for i, c in enumerate(stack) if c == "S" and "G" in beside(i)]
    return sorted(ok, key=lambda i: ("P" in beside(i), i))


def names(n):
    return ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]


def structure(n, power_layers=0):
    """The first structure of `n` layers with at least `power_layers` supply layers, else the one with the most; None for a count
    without a table (an odd one, one or more than ten)."""
    rows = STRUCTURES.get(n)
    if not rows:
        return None
    return next((r for r in rows if r["stack"].count("P") >= power_layers), max(rows, key=lambda r: r["stack"].count("P")))


# ------------------------------------------------------------------ what the board asks for
def engine_on(cons):
    from . import autoroute as AR
    return bool(AR.config(cons).get("enable"))


def supplies(cons, layers):
    """{net: power.rail()} of the declared supplies that are no ground."""
    return {n: r for n, r in PW.plan(cons, layers=layers).items() if r and not NC.is_ground(n)}


def needs_area(rail):
    """A pour whose width no reasonable track has."""
    return bool(rail["pour"]) and (rail.get("track_mm") or 0) > rail["pour_over_mm"]


def area_layers(copper, planes):
    """The plane layers the whole-board engine lays supply areas on (see the head of this file)."""
    return [l for l in copper if l in planes][1:-1]


def written(cons):
    """The constraint that fixes the roles, or None."""
    pc, st = (cons or {}).get("preroute") or {}, (cons or {}).get("stackup") or {}
    for key in ("signal_layers", "plane_layers"):
        if isinstance(pc.get(key), list):
            return f"[preroute] {key}"
    return "[stackup] planes" if st.get("planes") else None


def roles(B, cons, rails=None):
    """The role of every copper layer.  -> {stack, roles {layer: S|G|P}, source, structure (row of the table | None)}.
    Written roles win, then what the board shows (preroute.layer_split); a board that shows no plane at all gets the structure for its
    count and its supplies as a proposal."""
    cu = list(B["copper"])
    rails = supplies(cons, len(cu)) if rails is None else rails
    sig, planes = PR.layer_split(B, cons)
    src = written(cons) or ("planes of the board" if planes else None)
    if src is None:
        row = structure(len(cu), int(any(needs_area(r) for r in rails.values())))
        stack, src = (row["stack"], "structure table") if row else ("S" * len(cu), "no structure for this count")
    else:
        mid = set(area_layers(cu, planes)) if any(r["pour"] for r in rails.values()) else set()
        held = {l: {z["net"] for z in B["zones"] if z["net"] and not z["keepout"] and l in z["layers"]} for l in planes}
        mid |= {l for l, on in held.items() if on and not any(NC.is_ground(n) for n in on)}      # a plane that carries only supplies
        stack = "".join("S" if l in sig else "P" if l in mid else "G" for l in cu)
        row = next((r for r in STRUCTURES.get(len(cu), ()) if r["stack"] == stack), None)
    return {"stack": stack, "roles": dict(zip(cu, stack)), "source": src, "structure": row}


def lines_for(copper, stack):
    """The constraint lines that write a structure down."""
    q = lambda want: ", ".join(f'"{l}"' for l, c in zip(copper, stack) if (c == "S") == want)        # noqa: E731
    return ["[preroute]", f"signal_layers = [{q(True)}]", f"plane_layers = [{q(False)}]"]


def conflict(B, cons, rails=None):
    """The written or shown roles against the supplies.  -> [(level, code, text, {"nets", "propose"})].
    `propose`: a structure of the same count that has a layer for them; None when only another count has one."""
    cu = list(B["copper"])
    rails = supplies(cons, len(cu)) if rails is None else rails
    wide = sorted(n for n, r in rails.items() if needs_area(r))
    out = []
    engine = engine_on(cons)
    sig, planes = PR.layer_split(B, cons)
    stack = roles(B, cons, rails)["stack"]
    if wide and not (area_layers(cu, planes) if engine else "P" in stack):
        row = structure(len(cu), 1)
        may = row and "P" in row["stack"] and (not engine or area_layers(cu, [l for l, c in zip(cu, row["stack"]) if c != "S"]))
        propose = row["stack"] if may else None
        big = max(wide, key=lambda n: rails[n]["track_mm"])
        text = (f"{len(wide)} supply(ies) need an area and no layer may carry one ({', '.join(wide[:6])}{' ...' if len(wide) > 6 else ''}; "
                f"{big} needs {rails[big]['track_mm']:g} mm): plane layers {', '.join(planes) or 'none'}"
                + (", supply areas go only between the first and the last of at least three" if engine else "")
                + ("; they would be laid as tracks over the signal layers. " if engine else "; their copper takes its room from the signal layers. "))
        text += (f"Write {spell(propose)}: " + " ".join(lines_for(cu, propose)[1:]) if propose else
                 f"No structure of {len(cu)} layers has such a layer" + (" for the whole-board engine" if engine else ""))
        out.append((FAIL if engine else WARN, "LAYER_ROLES_NO_AREA", text, {"nets": wide, "propose": propose}))
    ok = {cu[i] for i in controlled_layers(stack)}
    if planes:                                                       # a board without planes has its ground in pours
        for fam, p in sorted(((cons or {}).get("pairs") or {}).items()):
            on = p.get("layers") if isinstance(p, dict) else None
            bad = [l for l in on or () if l in sig and l not in ok] if isinstance(on, list) else []
            if bad:
                out.append((WARN, "LAYER_PAIR_NO_GROUND", f"pairs {fam} may run on {', '.join(bad)}: no ground layer beside it; "
                            f"layers with one: {', '.join(cu[i] for i in controlled_layers(stack)) or 'none'}", {"nets": [], "propose": None}))
    return out


# ------------------------------------------------------------------ is the count enough
# key: (value, calibrated, reason).  Overridable: `[layer_plan] <key>`.  A number that is not calibrated may say TIGHT, never NOT ENOUGH.
# Calibration: docs/LAYERS.md.
THRESHOLDS = {
    "wire_tight": (0.15, True, "24 synthetic boards laid by the whole-board engine on 2 and 4 signal layers: all up to 0.157 came out clean, "
                   "0.159 to 0.189 was mixed"),
    "wire_short": (0.21, True, "same boards: none of the three from 0.214 on came out clean, the last that did had 0.189"),
    "supply_tight": (0.5, False, "areas follow the parts, not a straight line, and keep gaps to each other and to every via; half the layer is an estimate"),
    "pins_tight": (23.0, False, "the densest of the finished public boards looked at has 22.6"),
}
OK, TIGHT, SHORT = "OK", "TIGHT", "NOT ENOUGH"
_ORDER = (OK, TIGHT, SHORT)


def limit(cons, key):
    return float(((cons or {}).get("layer_plan") or {}).get(key, THRESHOLDS[key][0]))


def _outline_mm2(B):
    from . import fluxmap as FM
    p = FM._outline(B)
    x0, y0, x1, y1 = B["bbox"]
    box = (x1 - x0) * (y1 - y0)
    got = abs(sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))) / 2
    return got if got > 0.1 * box else box                          # an outline that could not be chained: its box


OFF_BOARD = 0.05                 # more than this share of the parts beside the outline: not placed yet, no wire length means anything


def measure(B, cons, spec=None, cls=None):
    """The numbers of a placed board that do not depend on its layers.  Lengths are Manhattan lengths of each net's shortest tree."""
    from . import budget as BG, density as DN, ratsnest as RN
    cls = cls if cls is not None else NC.classify(B, cons, spec)
    rails = supplies(cons, len(B["copper"]))
    way, ways = {}, {}
    for net, a, b in RN.board_edges(B, cls, also=set(rails)):
        ways[net] = ways.get(net, 0) + 1
        way[net] = way.get(net, 0.0) + abs(a[0] - b[0]) + abs(a[1] - b[1])
    x0, y0, x1, y1 = B["bbox"]
    off = [r for r, p in B["parts"].items() if not (x0 <= p["pos"][0] <= x1 and y0 <= p["pos"][1] <= y1)]
    lim, util = DN.limits(cons), None
    try:
        sides = DN.usage(B, cons, spec)["sides"]
        util = max(s["util"] for s in sides.values())
    except Exception:                                                # noqa: BLE001 - parts density only orders the ways out, it is no verdict
        pass
    pitch = B["track"] + B["clearance"]
    return {"copper": list(B["copper"]), "area_mm2": _outline_mm2(B), "size": (x1 - x0, y1 - y0), "pitch_mm": pitch,
            "pins": sum(1 for p in B["pads"] if p["net"] and not p.get("np")),
            "signal_mm": sum(v for n, v in way.items() if n not in rails),
            "rails": {n: {"mm": way.get(n, 0.0), "width": r.get("track_mm") or B["track"], "pour": r["pour"], "area": needs_area(r),
                          # equal loads along a chain: the full width at the source, none behind the last load
                          "mm2": way.get(n, 0.0) * (r.get("track_mm") or B["track"]) * (ways.get(n, 1) + 1) / (2 * ways.get(n, 1))} for n, r in rails.items()},
            "clearance": B["clearance"], "placed": len(off) <= OFF_BOARD * len(B["parts"]), "controlled": controlled(cons) or any(v["class"] in ("pair", "rf") for v in cls.values()),
            "parts_util": util, "parts_warn": lim["warn"],
            "rings": [(e["name"], e["rows_deep"], e["layers_needed"]) for e in BG.escape_rows(B, cons)]}


def judge(m, stack, cons, grow_mm=0.0):
    """Is `stack` enough for the board measured in `m`, grown by `grow_mm` on every side?  -> {level, stack, rows [{key, level, value,
    tight, short, text}]}.  The level is the worst row's."""
    engine, n_sig, planes = engine_on(cons), stack.count("S"), len(stack) - stack.count("S")
    w, h = m["size"]
    area = max(m["area_mm2"] + 2 * grow_mm * (w + h) + 4 * grow_mm ** 2, 1e-6)
    lay = (max(0, planes - 2) if engine else stack.count("P"))       # layers that carry supply areas
    on_tracks = [r for r in m["rails"].values() if not (r["pour"] and lay)]
    wire = m["signal_mm"] + sum(r["mm"] * (r["width"] + m["clearance"]) / m["pitch_mm"] for r in on_tracks)
    rows = []

    def row(key, value, tight, short, text):
        level = SHORT if short is not None and value > short else TIGHT if tight is not None and value > tight else OK
        rows.append({"key": key, "level": level, "value": round(value, 3), "tight": tight, "short": short, "text": text})
    room = n_sig * area / m["pitch_mm"]
    if not m["placed"]:
        rows.append({"key": "wire", "level": OK, "value": None, "tight": None, "short": None, "text": "parts not placed yet: wires and supply areas not judged"})
    else:
        row("wire", wire / room if room else math.inf, limit(cons, "wire_tight"), limit(cons, "wire_short"),
            f"wire {wire:.0f} mm on {n_sig} signal layer(s) with {room:.0f} mm of tracks side by side: {100 * wire / room if room else 999:.0f} %")
    wide = [r for r in m["rails"].values() if r["area"]]
    if wide and lay and m["placed"]:
        need = sum(r["mm2"] for r in wide)
        row("supplies", need / (lay * area), limit(cons, "supply_tight"), None,
            f"supply areas {need:.0f} mm2 on {lay} layer(s) of {area:.0f} mm2: {100 * need / (lay * area):.0f} %")
    elif wide and not lay:
        rows.append({"key": "supplies", "level": SHORT if engine else TIGHT, "value": None, "tight": None, "short": None,
                     "text": f"{len(wide)} supply(ies) need an area, no layer for one"})
    deep = [r for r in m["rings"] if r[2]]
    if deep:
        name, rings, need = max(deep, key=lambda r: r[2])
        # closed form that counts every ball as a signal: it may warn, not refuse
        row("rings", need, n_sig, None, f"{name}: {rings} ring(s) of pins need {need} signal layer(s) of {n_sig}")
    pins = m["pins"] / (area / 100) / max(n_sig, 1)
    row("pins", pins, limit(cons, "pins_tight"), None, f"{pins:.1f} pins per cm2 and signal layer")
    return {"level": max((r["level"] for r in rows), key=_ORDER.index), "stack": stack, "rows": rows}


def power_layers(m, cons):
    """How many layers of supply areas the board wants: enough that they stay under the tight limit."""
    need = sum(r["mm2"] for r in m["rails"].values() if r["area"]) if m["placed"] else 0
    return max(1, math.ceil(need / (limit(cons, "supply_tight") * max(m["area_mm2"], 1e-6)))) if any(r["area"] for r in m["rails"].values()) else 0


def controlled(cons):
    """Does the board have pairs or RF nets of a controlled impedance?"""
    c = cons or {}
    return bool((c.get("rf") or {}).get("nets")) or any(isinstance(p, dict) and p.get("impedance_diff") for p in (c.get("pairs") or {}).values())


def fewest(m, cons):
    """The smallest layer count of the table whose structure is OK for the board, None when none is."""
    for n in COUNTS:
        row = structure(n, power_layers(m, cons))
        if not (n == 2 and m["controlled"]) and judge(m, row["stack"], cons)["level"] == OK:
            return n
    return None


def assess(B, cons, spec=None, cls=None):
    """The verdict on the board as it is laid out now.  -> judge()'s dict with the measured numbers, the roles and the fewest layers."""
    m = measure(B, cons, spec, cls)
    r = roles(B, cons)
    return dict(judge(m, r["stack"], cons), measured=m, source=r["source"], roles=r["roles"], fewest=fewest(m, cons) if m["placed"] else None)


def summary(v):
    """One line: the verdict with the numbers behind it."""
    n = len(v["stack"])
    worst = [r for r in v["rows"] if r["level"] != OK] or v["rows"][:1]
    few = v.get("fewest")
    hint = f"; {few} layers would do by these numbers" if few and few < n else ""
    return f"{n} layers {spell(v['stack'])}: {v['level']} ({'; '.join(r['text'] for r in worst)}){hint}"


# ------------------------------------------------------------------ has the search stalled
# Counted in rounds and in work, never in time: a busy machine makes a round slower, not less useful.
PLATEAU = {
    "plateau_rounds": (120, "runs that ended clean went at most 54 rounds without fewer conflicts; the engine starts anew after 60, so 120 leaves the "
                            "new order the same time"),
    "plateau_work": (30.0, "the most a run that ended clean had spent since its last best: 28.7 layings of all connections"),
    "plateau_local": (0.03, "not calibrated: up to 3 % of the connections is a few places, not a lack of room"),
}


def _plateau(cons, key):
    return float(((cons or {}).get("layer_plan") or {}).get(key, PLATEAU[key][0]))


class Plateau:
    """Reads the whole-board engine's log line by line.  line() returns the verdict once the search has stalled, else None:
    the number of connections in conflict has not fallen for `plateau_rounds` rounds, the engine has begun anew in another order in that
    time without getting below its best, and the work since the best equals `plateau_work` layings of all connections (steps against the
    steps of the first round).  `warn` = a log line for a run that has used half of its time with conflicts left; time decides nothing."""
    ROUND = re.compile(r"^route (\d+): laid (\d+) in conflict (\d+) \(\d+ places\) sealed (\d+) pres \S+ ([\d.]+)M steps ([\d.]+) s")
    PADS = re.compile(r"^units \d+ blind pads (\d+)")
    AGAIN = re.compile(r"^route \d+: \d+ left in conflict, start \d+ in another order")

    def __init__(self, cons, seconds=None):
        self.need, self.work = _plateau(cons, "plateau_rounds"), _plateau(cons, "plateau_work")
        self.seconds, self.warn = seconds, None
        self.best = self.best_at = self.first = None
        self.conns = self.last = 0
        self.spent, self.starts, self.warned, self.blind = 0.0, 0, False, 0

    def line(self, text):
        text = text.strip()
        if self.AGAIN.match(text):
            self.starts += 1
            return None
        m = self.PADS.match(text)
        self.blind = int(m[1]) if m else self.blind
        m = self.ROUND.match(text)
        if not m:
            return None
        at, laid, left, sealed, steps, secs = int(m[1]), int(m[2]), int(m[3]), int(m[4]), float(m[5]), float(m[6])
        if self.first is None:
            self.first, self.conns = max(steps, 0.05), laid
        self.spent += steps * max(1, at - self.last)                 # the engine prints every fifth round
        self.last = at
        if self.best is None or left < self.best:
            self.best, self.best_at, self.spent, self.starts = left, at, 0.0, 0
        if self.seconds and not self.warned and left and secs > self.seconds / 2:
            self.warned = True
            self.warn = f"WARN half of the {self.seconds:.0f} s is used, {left} connections still in conflict (time decides nothing, the machine may be busy)"
        if left and self.starts and at - self.best_at >= self.need and self.spent >= self.work * self.first:
            return {"best": self.best, "connections": self.conns, "round": at, "best_round": self.best_at, "sealed": sealed, "blind": self.blind,
                    "work": round(self.spent / self.first, 1), "seconds": secs}
        return None


def plateau_text(p):
    return (f"the search has stalled: {p['best']} of {p['connections']} connections in conflict at best (round {p['best_round']}), no fewer in "
            f"{p['round'] - p['best_round']} rounds and {p['work']:g} times the work of laying them all once, with a new start in between")


def watch(cons, seconds, log=None):
    """The reader autoroute.repair() hands the engine's log to, or None where the search is left to end by itself: `[layer_plan] plateau_stop
    = false`, and `[flow.loop]`, whose repairs start from the lay the engine writes at its end."""
    from . import loop as LO
    if ((cons or {}).get("layer_plan") or {}).get("plateau_stop") is False or LO.config(cons).get("enable"):
        return None
    p = Plateau(cons, seconds)

    def read(ln):
        got = p.line(ln)
        if p.warn and log:
            log("autoroute: " + p.warn)
        p.warn = None
        return got
    return read
