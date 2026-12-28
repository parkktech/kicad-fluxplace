"""Stage 8 gate checks: STALE_COPPER, CONNECTOR_BLOCKED, HEIGHT_REGION, ANCHOR_SPACING.
Pure text (routediag model). Findings use preroute's shape."""
import fnmatch
import math
import re
from collections import Counter

from . import geom as GM
from . import netclass as NC

PLUG_MM = 15.0
_HORIZ = re.compile(r"horizontal|right.?angle|angled|edge|_RA_|_H_|sideentry|side.?entry", re.I)
_VERT = re.compile(r"vertical|_V_|top.?entry|topentry|_Vert", re.I)
_DIRS = {"+x": (1, 0), "-x": (-1, 0), "+y": (0, 1), "-y": (0, -1)}


def _f(*a, **k):
    from .preroute import _f as f
    return f(*a, **k)


# ------------------------------------------------------------------ stale copper
def _pad_hit(p, x, y, tol):
    return abs(x - p["x"]) <= p["ex"] + tol and abs(y - p["y"]) <= p["ey"] + tol


def _seg_d(px, py, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / L))
    return math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy))


def _loose(B, pads, sdead, vdead):
    """One pass over the copper left when `sdead` / `vdead` are gone: ({segment index: [loose end key 'a' / 'b']}, {via indices})."""
    segs, vias = B["segs"], B["vias"]
    zone_nets = {z["net"] for z in B["zones"] if z["net"] and not z["keepout"]}
    by_s, by_v = {}, {}
    for i, s in enumerate(segs):
        if i not in sdead:
            by_s.setdefault(s["net"], []).append(i)
    for i, v in enumerate(vias):
        if i not in vdead:
            by_v.setdefault(v["net"], []).append(i)
    ends_at = Counter((s["net"], *p) for i, s in enumerate(segs) if i not in sdead for p in {tuple(s["a"][:2]), tuple(s["b"][:2])})

    def anchored(net, x, y, w, skip_seg=None, skip_via=None):
        if ends_at[(net, x, y)] > (skip_seg is not None):            # another track of the net ends exactly here: most ends stop at this
            return True
        tol = w / 2 + 0.02
        if any(_pad_hit(p, x, y, tol) for p in pads.get(net, ())):
            return True
        if any(math.hypot(x - vias[j]["x"], y - vias[j]["y"]) <= vias[j]["d"] / 2 + 0.02
               for j in by_v.get(net, ()) if j != skip_via):
            return True
        return any(_seg_d(x, y, segs[j]["a"], segs[j]["b"]) <= segs[j]["w"] / 2 + 0.02
                   for j in by_s.get(net, ()) if j != skip_seg)

    new_s, new_v = {}, set()
    for net, idx in by_s.items():
        for i in idx:
            s = segs[i]
            ends = [k for k in ("a", "b") if not anchored(net, *s[k], s["w"], skip_seg=i)]
            if ends:
                new_s[i] = ends
    for net, idx in by_v.items():
        if net in zone_nets:                 # a via of a poured net is anchored by the pour
            continue
        for i in idx:
            v = vias[i]
            if not anchored(net, v["x"], v["y"], v["d"], skip_via=i):
                new_v.add(i)
    return new_s, new_v


def stale_items(B):
    """(segment indices, via indices) whose ends no longer land on a pad, via or other
    track of their own net. Removing one can strand its neighbour, so this runs to a
    fixpoint (what a --strip-stale would leave is itself clean)."""
    pads = NC.net_pads(B)
    sdead, vdead = set(), set()
    while True:
        new_s, new_v = _loose(B, pads, sdead, vdead)
        if not new_s and not new_v:
            return sorted(sdead), sorted(vdead)
        sdead |= set(new_s)
        vdead |= new_v


def _seg_touch(a, b, c, d):
    """Closest approach of segment a-b to segment c-d: (distance, parameter 0..1 on a-b, point on c-d)."""
    den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
    if abs(den) > 1e-12:
        t = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den
        u = ((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / den
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            return 0.0, t, (c[0] + u * (d[0] - c[0]), c[1] + u * (d[1] - c[1]))
    best = None
    for t, p in ((0.0, a), (1.0, b)):
        q = _foot(p, c, d)[1]
        dd = math.hypot(p[0] - q[0], p[1] - q[1])
        best = min(best or (dd, t, q), (dd, t, q))
    for q in (c, d):
        t, p = _foot(q, a, b)
        dd = math.hypot(p[0] - q[0], p[1] - q[1])
        best = min(best, (dd, t, q))
    return best


def _foot(p, a, b):
    """(parameter 0..1, point) of the point of segment a-b nearest to p."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return t, (a[0] + t * dx, a[1] + t * dy)


def heal_stale(B):
    """The repair of STALE_COPPER: (segment indices to delete, {segment index: (a, b)} new ends, via indices to delete).
    A loose track end is cut back to the last own-net copper its track still touches (via: its centre; pad: the track point over it;
    track: its centre line, or fully inside it when it is the wider one), so a dead tail goes and an off-centre joint lands on centre; a track that touches
    nothing past its other end is deleted, and what that strands follows (the stale_items fixpoint). Arcs are only ever deleted."""
    pads = NC.net_pads(B)
    W = dict(B, segs=[dict(s) for s in B["segs"]])
    segs, vias = W["segs"], W["vias"]
    drop, moved, vdead = set(), {}, set()
    for _ in range(4 * len(segs) + 4):
        loose, new_v = _loose(W, pads, drop, vdead)
        if not loose and not new_v:
            break
        vdead |= new_v
        for i, ends in loose.items():
            s = segs[i]
            k = ends[0]
            A, E = s["b" if k == "a" else "a"], s[k]
            best = None                                  # (parameter from A, anchor point): the touching copper farthest from A
            if s.get("mid") is None:
                for p in pads.get(s["net"], ()):
                    t, q = _foot((p["x"], p["y"]), A, E)
                    if s["layer"] in p["layers"] and _pad_hit(p, q[0], q[1], 0.0):
                        best = max(best or (t, q), (t, q))
                for j, v in enumerate(vias):
                    if v["net"] == s["net"] and j not in vdead:
                        t, q = _foot((v["x"], v["y"]), A, E)
                        if math.hypot(q[0] - v["x"], q[1] - v["y"]) < v["d"] / 2 + s["w"] / 2 - 1e-3:
                            best = max(best or (t, (v["x"], v["y"])), (t, (v["x"], v["y"])))
                for j, o in enumerate(segs):
                    if j != i and j not in drop and o["net"] == s["net"] and o["layer"] == s["layer"]:
                        d, t, q = _seg_touch(A, E, o["a"], o["b"])
                        if d < (o["w"] + s["w"]) / 2 - 1e-3:
                            keep = min(d, max(0.0, (o["w"] - s["w"]) / 2))          # inside a wider track: fully embedded is enough
                            if keep > 1e-9:
                                px, py = A[0] + t * (E[0] - A[0]), A[1] + t * (E[1] - A[1])
                                q = (q[0] + (px - q[0]) / d * keep, q[1] + (py - q[1]) / d * keep)
                            best = max(best or (t, q), (t, q))
            if best is None or best[0] * math.hypot(E[0] - A[0], E[1] - A[1]) < 1e-3 or math.hypot(best[1][0] - E[0], best[1][1] - E[1]) < 1e-4:
                drop.add(i)
                moved.pop(i, None)
            else:
                s[k] = (round(best[1][0], 4), round(best[1][1], 4))
                moved[i] = (s["a"], s["b"])
    return drop, moved, vdead


def stale_copper(B):
    s, v = stale_items(B)
    if not (s or v):
        return []
    nets = sorted({B["segs"][i]["net"] for i in s} | {B["vias"][i]["net"] for i in v})
    return [_f("WARN", "STALE_COPPER",
               f"{len(s)} track(s) and {len(v)} via(s) have an end that no longer lands on a pad or "
               f"track of their net ({len(nets)} net(s), e.g. {', '.join(nets[:5])}); "
               f"--strip-stale removes them", value=len(s) + len(v))]


def strip_stale_text(text, B):
    """Text with the stale tracks/vias removed (indices follow routediag.load order)."""
    from . import boardwrite as BW
    s, v = stale_items(B)
    return BW.strip_indexed(text, set(s), set(v)), len(s) + len(v)


# ------------------------------------------------------------------ connectors
def opening(B, ref, cons):
    """World unit vector of a connector's opening, or None: declared
    `[placement.connectors] J12 = {opening = "-y"}` (footprint coordinates) else the side
    where the courtyard extends > 1 mm beyond the pad bounding box."""
    part = B["parts"][ref]
    decl = (((cons or {}).get("placement") or {}).get("connectors") or {}).get(ref, {}).get("opening")
    if decl == "z":
        return None, "declared"          # mates along z: no in-plane plug keep-out
    if decl in _DIRS:
        from . import connectors as CN
        lx, ly = _DIRS[CN._library_to_file(part, None, decl)[1]]      # one convention with [intent.connectors]: as drawn in the library
        dx, dy = GM.rot(lx, ly, part["angle"])
        return (round(dx, 6), round(dy, 6)), "declared"
    name = str(part.get("fp", ""))
    horiz = bool(_HORIZ.search(name))
    if not horiz and _VERT.search(name):
        return None, "vertical"          # footprint name says it mates along z
    pads = [(p["x"] - part["pos"][0], p["y"] - part["pos"][1], p["ex"], p["ey"]) for p in part["pads"]]
    # undo the footprint rotation to work in footprint coordinates
    loc = [GM.rot(x, y, -part["angle"]) + (ex, ey) for x, y, ex, ey in pads]
    cx0, cy0, cx1, cy1 = part["court"]
    cs = [GM.rot(x - part["pos"][0], y - part["pos"][1], -part["angle"]) for x, y in ((cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1))]
    c = (min(a for a, _ in cs), min(b for _, b in cs), max(a for a, _ in cs), max(b for _, b in cs))
    pb = (min(l[0] - 0 for l in loc), min(l[1] for l in loc), max(l[0] for l in loc), max(l[1] for l in loc))
    slack = {"-x": pb[0] - c[0], "+x": c[2] - pb[2], "-y": pb[1] - c[1], "+y": c[3] - pb[3]}
    k, v = max(slack.items(), key=lambda kv: kv[1])
    if v < 1.0 or sorted(slack.values())[-2] > 0.6 * v:
        return None, "ambiguous"
    if not horiz:   # name is silent: the asymmetry must be strong AND the part at a board edge
        bx0, by0, bx1, by1 = B["bbox"]
        if v < 2.0 or min(cx0 - bx0, cy0 - by0, bx1 - cx1, by1 - cy1) >= 1.5:
            return None, "ambiguous"
    dx, dy = GM.rot(*_DIRS[k], part["angle"])
    return (round(dx, 6), round(dy, 6)), "inferred"


def connector_blocked(B, cons=None):
    """Edge connectors: the opening must face outward across the nearest board edge and
    the plug box projected outward (`plug_mm`, 15) must hit no other part."""
    from . import anchors as AN
    pl = (cons or {}).get("placement") or {}
    plug = float(pl.get("plug_mm", PLUG_MM))
    bx0, by0, bx1, by1 = B["bbox"]
    refs = set((pl.get("connectors") or {}))
    for a in AN.detect(B, cons):
        for r in a["refs"]:
            c = B["parts"][r]["court"]
            if min(c[0] - bx0, c[1] - by0, bx1 - c[2], by1 - c[3]) < 1.5:
                refs.add(r)
    out = []
    for ref in sorted(refs & set(B["parts"])):
        part = B["parts"][ref]
        d, how = opening(B, ref, cons)
        if d is None:
            continue
        c = part["court"]
        edges = {(-1, 0): c[0] - bx0, (1, 0): bx1 - c[2], (0, -1): c[1] - by0, (0, 1): by1 - c[3]}
        near = min(edges, key=edges.get)
        if d[0] * near[0] + d[1] * near[1] < 0.7:
            out.append(_f("FAIL" if how == "declared" else "WARN", "CONNECTOR_BLOCKED",
                          f"{ref}: opening ({how}) faces ({d[0]:+.0f},{d[1]:+.0f}) but the nearest board edge is "
                          f"({near[0]:+d},{near[1]:+d}), {edges[near]:.1f} mm away; the plug cannot enter",
                          refs=[ref]))
            continue
        if abs(d[0]) > abs(d[1]):
            box = (c[2], c[1], c[2] + plug, c[3]) if d[0] > 0 else (c[0] - plug, c[1], c[0], c[3])
        else:
            box = (c[0], c[3], c[2], c[3] + plug) if d[1] > 0 else (c[0], c[1] - plug, c[2], c[1])
        hit = sorted(r for r, p in B["parts"].items() if r != ref and p["side"] == part["side"]
                     and GM.overlap(box, p["court"], -0.05) and not r.startswith(("MH", "MK", "FID", "TP")))
        # the plug is outside the board when the box leaves the outline: nothing to hit there
        if hit:
            out.append(_f("FAIL" if how == "declared" else "WARN", "CONNECTOR_BLOCKED",
                          f"{ref}: a {plug:g} mm plug box ({how} opening) hits {', '.join(hit[:5])}",
                          refs=[ref] + hit[:5], value=len(hit), limit=0))
    return out


# ------------------------------------------------------------------ supply capacitors
def supply_caps(B, cons=None, spec=None, clusters=None):
    """SUPPORT_MAP: a `[power."NET"] support = {REF = "IC.PAD"}` row that cannot hold (unknown part, or that pad is not on NET):
    it used to be dropped without a word and the part went to whatever chip stood nearest. SUPPLY_NO_CAP: a chip with four or
    more pads on a planned rail that owns no capacitor there, while capacitors of that rail serve a chip whose pads only read it."""
    parts, out = B["parts"], []
    power = {n: v for n, v in ((cons or {}).get("power") or {}).items() if isinstance(v, dict)}
    for net, pw in sorted(power.items()):
        for ref, tgt in sorted((pw.get("support") or {}).items()):
            ic, _, pad = str(tgt).partition(".")
            if ref not in parts or ic not in parts:
                why = f"{ref if ref not in parts else ic} is not on the board"
            elif not any(q["net"] == net for q in parts[ref]["pads"]):
                why = f"{ref} has no pad on {net}"
            else:
                nets = {q["net"] for q in parts[ic]["pads"] if str(q["num"]) == pad}
                if net in nets:
                    continue
                right = [str(q["num"]) for q in parts[ic]["pads"] if q["net"] == net]
                why = f"{tgt} is on {', '.join(sorted(nets)) or 'no pad'}; pads on {net}: {', '.join(right[:6]) or 'none'}"
            out.append(_f("FAIL", "SUPPORT_MAP", f'[power."{net}"] support {ref} = "{tgt}": {why}', refs=[r for r in (ref, ic) if r in parts]))
    if clusters is None:
        from . import clusters as CL
        clusters, _ = CL.build(B, cons, spec)
    owned = {(c["ic"], x["net"]) for c in clusters for x in c["supports"] if x["ref"].startswith("C")}
    serves = {(x["ref"], x["net"]): c["ic"] for c in clusters for x in c["supports"]}
    for ref, p in sorted(parts.items()):
        if not re.match(r"^U\d", ref):
            continue
        n = Counter(q["net"] for q in p["pads"] if q["net"] in power and not NC.is_ground(q["net"]))
        for net, k in sorted(n.items()):
            if k >= 4 and (ref, net) not in owned:
                # name what the rail has: a capacitor that is drawn but given to another part is a row to change, not a part to add
                caps = sorted(r for r, x in parts.items() if re.match(r"^C\d", r) and any(q["net"] == net for q in x["pads"]))
                named = (power[net].get("support") or {})
                by = [f"{c} ({named.get(c) or serves.get((c, net)) or 'no owner'})" for c in caps]
                why = (f"the {len(caps)} capacitors of that rail serve other parts: {', '.join(by[:8])}{', ...' if len(by) > 8 else ''}; "
                       f'give it one of them in [power."{net}"] support, or draw one more') if caps else "the netlist has no capacitor on that rail: draw one"
                out.append(_f("FAIL" if len(p["pads"]) > 16 else "WARN", "SUPPLY_NO_CAP",
                              f"{ref}: {k} pads on {net} and no capacitor of that rail belongs to it; {why}", refs=[ref], value=k))
    return out + bulk_owners(B, cons)


def bulk_owners(B, cons=None):
    """BULK_NO_OWNER (WARN, one per rail): a bulk capacitor of a supply the planner lays that no support or near row names, while
    other capacitors of that rail are named. Nothing holds it: the placer may leave it at the far end of the board."""
    from . import clusters as CL, powerbudget as PB, supplyplan as SP
    out, near = [], set()
    for e in ((cons or {}).get("intent") or {}).get("near") or []:
        near |= {str(r) for k in ("chain", "refs") for r in e.get(k) or []}
    for net in sorted(SP.heavy(cons)):
        named = set(cons["power"][net].get("support") or {})
        bulk = sorted(r for r, p in B["parts"].items() if r.startswith("C") and any(q["net"] == net for q in p["pads"])
                      and any(NC.is_ground(q["net"] or "") for q in p["pads"]) and (CL.cap_uf(p.get("value")) or 0) > PB.BULK_UF)
        lone = [r for r in bulk if r not in named | near]
        if named and lone:
            out.append(_f("WARN", "BULK_NO_OWNER", f'{net}: no row names the part that bulk capacitor {", ".join(lone)} belongs to, so the placer has to guess; '
                          f'add it to [power."{net}"] support, as REF = "PART.PAD"', refs=lone, value=len(lone)))
    return out


# ------------------------------------------------------------------ supply sources
def supply_sources(B, cons=None):
    """SUPPLY_NO_SOURCE: `[flow.autoroute] supplies = true` and a supply the planner has to lay has no source part on the board
    (`[power."NET"] source`, or `from` of a `[[dcdrop]]` row). The planner can bring it no current: it used to say so only after
    minutes of planning. The message names the parts that join the rail to another net, most likely sources first.
    SUPPLY_SOURCE_SMALL (WARN): the declared source has narrower pads than its current needs, and another part that joins
    the rail to another net has at least three times as much: most likely the wrong part is named, and every branch starts too narrow."""
    if not ((((cons or {}).get("flow") or {}).get("autoroute")) or {}).get("supplies"):
        return []
    from . import power as PW, supplyplan as SP
    parts, out = B["parts"], []
    for net, rail in sorted(SP.heavy(cons).items()):
        on = {r for r, p in parts.items() if any(q["net"] == net for q in p["pads"])}
        named = PW._rail_sources(cons, net, rail.get("current_a"))[0]
        ways = []
        for ref in on:
            kind = re.match(r"^(J|P|L|FB|F|Q)\d", ref)
            others = {q["net"] for q in parts[ref]["pads"]} - {net, ""}
            if kind and (kind[1] in "JP" or any(not NC.is_ground(n) for n in others)):
                ways.append(("JPLFQ".index(kind[1][0]), ref))
        ways = [r for _, r in sorted(ways)]
        if named & on:
            wide = {r: sum(max(q["w"], q["h"]) for q in parts[r]["pads"] if q["net"] == net) for r in {*ways, *(named & on)}}
            has, need = sum(wide[r] for r in named & on), rail.get("width_outer") or rail.get("track_mm") or 0.0
            big = max((r for r in ways if r not in named), key=lambda r: wide[r], default=None)
            if big and has < need and wide[big] >= 3 * has:
                src = ", ".join(sorted(named & on))
                out.append(_f("WARN", "SUPPLY_SOURCE_SMALL", f"{net}: its source {src} has {has:.1f} mm of pads for {rail['current_a']:g} A, which need "
                              f"{need:.1f} mm; {big} has {wide[big]:.1f} mm on that rail: is {src} really the part that carries the current?",
                              refs=[*sorted(named & on), big], value=round(has, 2), limit=round(need, 2)))
            continue
        why = f"{', '.join(sorted(named))} has no pad on it" if named else "none is declared"
        hint = (f"; parts that join it to another net: {', '.join(ways[:8])}{', ...' if len(ways) > 8 else ''}" if ways else
                "; no connector, coil, fuse or transistor on the board feeds it: its source part is not placed yet")
        out.append(_f("FAIL", "SUPPLY_NO_SOURCE", f'{net}: no source for the supply planner ({why}); set [power."{net}"] source = "REF"{hint}',
                      refs=ways[:8]))
    return out


# ------------------------------------------------------------------ height regions
def height_regions(B, cons=None):
    """[[placement.height_region]] name, rect=[x0,y0,x1,y1], side="B", max_height_mm; part
    heights from [placement.heights] (ref or glob -> mm). A part in the region with no known
    height is reported as unknown (WARN); a known one above the limit is a FAIL."""
    pl = (cons or {}).get("placement") or {}
    heights = pl.get("heights") or {}
    out = []
    for k in pl.get("height_region", []) or []:
        rect, side, mx = tuple(k["rect"]), str(k.get("side", "B")).upper()[0], float(k["max_height_mm"])
        unknown, over = [], []
        for ref, p in sorted(B["parts"].items()):
            if p["side"][0] != side or ref.startswith(("MH", "MK", "FID", "TP")) \
                    or not GM.overlap(p["court"], rect, -0.01):
                continue
            h = next((float(v) for g, v in heights.items() if fnmatch.fnmatch(ref, g)), None)
            if h is None:
                unknown.append(ref)
            elif h > mx:
                over.append((ref, h))
        name = k.get("name", "height region")
        if over:
            out.append(_f("FAIL", "HEIGHT_REGION",
                          f"{name}: {', '.join(f'{r} ({h:g} mm)' for r, h in over[:6])} exceed {mx:g} mm",
                          refs=[r for r, _ in over], value=max(h for _, h in over), limit=mx))
        if unknown:
            out.append(_f("WARN", "HEIGHT_REGION",
                          f"{name}: height unknown for {len(unknown)} part(s) in the region "
                          f"({', '.join(unknown[:8])}); give [placement.heights] (no STEP bbox is read)",
                          refs=unknown))
    return out


# ------------------------------------------------------------------ side policy
def side_policy(B, cons=None, spec=None):
    """`[placement.side]`: default = "F"|"B" (side movable parts belong on), `override` =
    {ref-or-glob: side}, `flip_cost` (score units a flip must gain; flips go through pcbnew, see flip.py). WARN for
    every part off its side without an override, and for a support part on a different side
    than its IC unless it sits directly beneath one of the IC's pins (< 1 mm)."""
    from . import clusters as CL
    sp = ((cons or {}).get("placement") or {}).get("side") or {}
    if not sp:
        return []
    want = str(sp.get("default", "")).upper()[:1]
    over = sp.get("override") or {}
    skip = ("MH", "MK", "FID", "TP")
    off = []
    for ref, p in sorted(B["parts"].items()):
        if ref.startswith(skip) or p.get("locked"):
            continue
        side = p["side"][0]
        o = next((str(v).upper()[:1] for g, v in over.items() if fnmatch.fnmatch(ref, g)), None)
        if (o or want) and side != (o or want):
            off.append(ref)
    out = []
    if off:
        out.append(_f("WARN", "SIDE_POLICY",
                      f"{len(off)} part(s) are not on their policy side ({want or 'per override'}): "
                      f"{', '.join(off[:10])}", refs=off, value=len(off), limit=0))
    cl, _ = CL.build(B, cons, spec)
    bad = []
    for c in cl:
        ic = B["parts"][c["ic"]]
        for s in c["supports"]:
            part = B["parts"][s["ref"]]
            if part["side"] == ic["side"]:
                continue
            under = any(math.hypot(q["x"] - p["x"], q["y"] - p["y"]) < 1.0
                        for q in ic["pads"] for p in part["pads"])
            if not under:
                bad.append(s["ref"])
    if bad:
        out.append(_f("WARN", "SIDE_POLICY",
                      f"{len(bad)} support part(s) are on the opposite side of their IC and not directly "
                      f"beneath one of its pins: {', '.join(bad[:10])}", refs=bad, value=len(bad), limit=0))
    return out


# ------------------------------------------------------------------ block cohesion
def blocks_of(B, spec=None, cons=None):
    """{block: [refs]} from `[placement.blocks]` (name = [refs or globs]), `[placement] blocks_dir`
    (a folder of block JSONs like docs/v16-blocks: {"block": name, "add_components": [{"ref": ...}]}),
    spec["blocks"] / a component "block" field, else (with `[placement] block_refdes = true`) the
    reference-designator hundreds digit."""
    import glob
    import json
    import os
    out = {}
    pl = (cons or {}).get("placement") or {}
    if not (pl.get("blocks") or pl.get("blocks_dir")) and (cons or {}).get("blocks"):
        # legacy callers with only `[blocks]` set get the explicitly claimed blocks, never automatic groups
        # (a clash raises BlockError: use blocks_safe at a caller boundary)
        from . import blocks as BK
        out = {k: list(v) for k, v in BK.explicit_claims(B, cons, spec if isinstance(spec, str) else None).items()}
    for k, v in (pl.get("blocks") or {}).items():
        if isinstance(v, list):
            refs = [r for r in B["parts"] if any(fnmatch.fnmatch(r, g) for g in v)]
            out.setdefault(k, []).extend(refs)
    if pl.get("blocks_dir"):
        for f in sorted(glob.glob(os.path.join(pl["blocks_dir"], "*.json"))):
            try:
                d = json.load(open(f))
            except (OSError, ValueError):
                continue
            name = d.get("block") or os.path.splitext(os.path.basename(f))[0]
            for c in list(d.get("add_components", [])) + list(d.get("modify_components", [])):
                if isinstance(c, dict) and c.get("ref") in B["parts"] and c["ref"] not in out.get(name, []):
                    out.setdefault(name, []).append(c["ref"])
    if spec and not out:
        for k, v in (spec.get("blocks") or {}).items():
            out[k] = [r for r in v if r in B["parts"]]
        for c in spec.get("components", []):
            if c.get("block") and c["ref"] in B["parts"]:
                out.setdefault(c["block"], []).append(c["ref"])
    if not out and pl.get("block_refdes"):
        from .clusters import block
        for r in B["parts"]:
            if block(r) and not r.startswith(("MH", "MK", "FID", "TP")):
                out.setdefault(f"{block(r)}xx", []).append(r)
    return {k: v for k, v in out.items() if len(v) >= 2}


def blocks_safe(B, spec=None, cons=None):
    """blocks_of at a caller boundary: a `[blocks]` clash yields no blocks here; review.check_blocks reports it as
    the WARN finding BLOCK_CONFIG."""
    from . import blocks as BK
    try:
        return blocks_of(B, spec, cons)
    except BK.BlockError:
        return {}


def block_mm(B, spec=None, cons=None):
    """Sum over blocks of the half-perimeter of their parts' bounding box (mm): the
    cohesion term of the placement score."""
    t = 0.0
    for refs in blocks_safe(B, spec, cons).values():
        xs = [B["parts"][r]["pos"][0] for r in refs]
        ys = [B["parts"][r]["pos"][1] for r in refs]
        t += (max(xs) - min(xs)) + (max(ys) - min(ys))
    return t
