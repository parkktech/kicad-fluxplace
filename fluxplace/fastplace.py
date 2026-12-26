"""fastplace: the whole placement annealed in memory (native/fastplace.rs), as a last step of `place --strategy routable` and `floorplan`.

Why: the Python placers try hundreds of moves a second and mostly keep blocks where they first landed.  The engine tries about a million,
prices overlaps while the search is warm (parts can pass each other), and uses both faces where the constraints allow it.

It never decides alone.  The engine works with a simple price; the judges are the ones the flow already has: legality, the collision gate,
the preroute findings, [[intent.*]], support distances, the fan-out of the stage, and PLAN_SCORE.  A result replaces the placement on the
board only when PLAN_SCORE is lower and no rule is worse; otherwise the board stays and the log says why.

  [flow.fastplace]
  enable = true
  seconds = 20      # search effort per start.  It sets a number of moves, not a clock, so a result can be repeated
  threads = 4       # how many run at once, up to the cores (default a quarter of them, at most 8); never changes the result.  With
                    # fewer starts than threads the rest lay the traces of `plan` side by side
  starts = 8        # start 0 improves the placement on the board, the others begin warm or scattered
  seed = 1
  smallest = true   # also report the smallest outline the parts fit in (the board outline is never changed)
  tournament = true # several placements compete and the router judges them (placejudge.py); with `smallest` the outline is made smaller

Everything else is read from the board and the constraints: [placement] / [lock.at] / [[keepout]] / [[intent.*]] / [power] / [stackup].
Parts change side only with `[placement.side] flip_cost` (the switch of the other placers) and never against `[placement.side] override`.
Held where they stand: fixed and locked parts, edge connectors, rigid groups, and parts that carry a rule area.
"""
import contextlib
import copy
import fnmatch
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "fastplace.rs")
MOVES_PER_S = 400_000           # nominal engine speed: turns `seconds` into a number of moves
GRID = 0.05
JUDGED = 8                      # how many of the starts are measured with the flow's own score
UNLIMITED = -1


def config(cons):
    return ((cons or {}).get("flow") or {}).get("fastplace") or {}


def router_lays(cons):
    """True where the constraints of this board say that the whole-board router lays it: `[flow.autoroute] enable`, or the judged
    step (`[flow.fastplace] tournament`, which routes every candidate with it; `judged` is what that step sets for its own plain
    step).  Only then do the areas that router lays (its ground areas with their spokes) ask anything of a placement."""
    from . import autoroute as AR
    c = config(cons)
    return bool(AR.config(cons).get("enable") or c.get("tournament") or c.get("judged"))


def binary(cache=None):
    """Path of the compiled engine, built when the source changed; None without a Rust compiler."""
    rc = shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)
    if not rc:
        return None
    with open(SRC, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, "fastplace-" + key)
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        tmp = f"{exe}.{os.getpid()}"
        r = subprocess.run([rc, "--edition", "2021", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort", "-o", tmp, SRC], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("fastplace.rs does not compile: " + r.stderr[-2000:])
        os.replace(tmp, exe)
    return exe


# ---------------------------------------------------------------- export
def held_parts(B, cons, fixed=None):
    """refs the engine may not move.  `fixed` = the calling stage's own list (default: the routable placer's)."""
    from . import escapeplan as EP, intent as IT, legality as LGL, preroute as PR
    P, it = B["parts"], IT.items(B, cons)
    held = set(PR.fixed_parts(B, cons) if fixed is None else fixed) | set(((cons or {}).get("lock") or {}).get("at", {}))
    held |= {r for r, p in P.items() if p.get("locked") or EP.is_mech(r) or not p["pads"]}
    held |= {r for e in it["edge"] for r in e["refs"]} | set(LGL.edge_mounted(B, cons))
    held |= {r for g in it["group"] for r in g["refs"]} | {r["under"] for r in it["region"] if r["under"]}
    held |= {r for g in ((cons.get("placement") or {}).get("group") or {}).values() if isinstance(g, dict) for r in g.get("refs") or []}
    held |= {z.get("owner") for z in B["zones"]}                       # its rule area moves with it: every other part's limits would change
    return {r for r in held if r in P}


def seats(B, cons):
    """{ref: (x, y, angle, flipped)} of the parts that do not stand on their `[lock.at]` row (place, face or angle; `lock.tol_mm`):
    the moves that put them there, as `write` and `moved_board` take them.  A row is [x, y, "F"|"B"?, angle?], as lockat reads it."""
    lock = (cons or {}).get("lock") or {}
    tol, out = float(lock.get("tol_mm", 0.01)), {}
    for r, v in sorted((lock.get("at") or {}).items()):
        p = B["parts"].get(r)
        if p is None:
            continue
        side = next((str(s).upper()[:1] for s in v[2:] if isinstance(s, str)), None)
        ang = next((float(a) for a in v[2:] if not isinstance(a, str)), None)
        flip = side is not None and side != p["side"][0]
        now = (180.0 - p["angle"]) % 360.0 if flip else p["angle"] % 360.0            # what the flip alone leaves
        ang = now if ang is None else ang % 360.0
        off = abs((ang - now + 180.0) % 360.0 - 180.0) > 1e-3
        if flip or off or abs(p["pos"][0] - float(v[0])) > tol or abs(p["pos"][1] - float(v[1])) > tol:
            out[r] = (float(v[0]), float(v[1]), ang, flip)
    return out


def seated(board, B, cons, project, log=None):
    """`board` with every `[lock.at]` part on its row, before anything is judged or searched: a board that comes from an older layout
    does not hand the old place of a locked part to the search (the start from the board and the warm starts begin from the file), and
    the parts that belong to it are judged against the row.  -> (the model to go on with, [{"ref", "from", "to"}] of the parts moved back;
    places as [x, y, angle, side])."""
    from . import routediag as RD
    mv = seats(B, cons)
    if not mv:
        return B, []
    with tempfile.TemporaryDirectory(prefix="fastplace-") as wd:
        tmp = os.path.join(wd, "seated.kicad_pcb")
        write(board, tmp, mv)
        shutil.copyfile(tmp, board)
    was = {r: [*B["parts"][r]["pos"], B["parts"][r]["angle"] % 360.0, B["parts"][r]["side"][0]] for r in mv}
    B = RD.load(board, project=project)
    B["project"] = project
    left = seats(B, cons)
    if left:
        raise RuntimeError("the written board does not have " + ", ".join(sorted(left)) + " on the [lock.at] row")
    back = [{"ref": r, "from": [round(v, 4) if isinstance(v, float) else v for v in was[r]],
             "to": [x, y, ang, B["parts"][r]["side"][0]]} for r, (x, y, ang, _flip) in sorted(mv.items())]
    place_ = lambda v: f"({v[0]:.2f},{v[1]:.2f} {v[3]} {v[2]:g})"                                 # noqa: E731
    if log:
        log("fastplace: [lock.at] moved back " + ", ".join(f"{b['ref']} {place_(b['from'])} -> {place_(b['to'])}" for b in back[:12])
            + (f" and {len(back) - 12} more" if len(back) > 12 else ""))
    return B, back


def seats_of(back):
    """the moves of `seated`'s list, as `write` takes them."""
    return {b["ref"]: (b["to"][0], b["to"][1], b["to"][2], b["from"][3] != b["to"][3]) for b in back}


ALONE = ("forbidden", "no_tht", "outside", "hardware")                 # what a part breaks by where it stands, whatever the others do


def stuck(B, cons, held):
    """[{"ref", "fault"}]: the held parts that stand where no part may (in a keep-out or a rule area of the board or of another part,
    outside the outline), and the held parts that stand nearer than a hard `[[separation]]` allows to another held part or to a
    keep-out that cannot move either (one of the board, or the room that goes with a held part).  The engine does not move a held
    part and does not count it, the gate counts every part: with one of these no result can pass, so it is said before the search,
    with the part's name."""
    from . import budget as BG, geom as GM, intent as IT, legality as LGL
    L, P = LGL.Legal(B, cons, ()), B["parts"]
    said = {"forbidden": "stands in {}", "no_tht": "has a through-hole pad in {}", "outside": "stands outside the outline {}", "hardware": "stands on {}"}
    out = [{"ref": r, "fault": said[kind].format(d).strip()} for r in sorted(held) for kind, d in L.part_issues(r) if kind in ALONE]
    ko = {BG.KO + k["name"]: k for k in BG.keepouts(B, cons)}

    def group(items):                                                  # as budget.separation_rows reads a group; only what cannot move
        items = [items] if isinstance(items, str) else list(items or [])
        rects = {x: ko[x]["rect"] for x in items if x in ko and (not ko[x]["owner"] or ko[x]["owner"] in held)}
        rects.update({r: P[r]["court"] for r in IT.match(P, [x for x in items if not str(x).startswith(BG.KO)]) if r in held})
        return rects
    for i, e in enumerate((cons or {}).get("separation") or []):
        if e.get("enabled", True) is False or e.get("min_mm") is None or not e.get("hard", True):
            continue
        ga, gb = group(e.get("a")), group(e.get("b"))
        for x in sorted(ga):
            for y in sorted(k for k in gb if k not in ga):
                gap = round(GM.rect_gap(ga[x], gb[y]), 2)
                if gap >= float(e["min_mm"]) or any(p in ko and ko[p]["owner"] == q for p, q in ((x, y), (y, x))):
                    continue
                for r, other in ((x, y), (y, x)):
                    if r in P:
                        whose = f" (it goes with {ko[other]['owner']})" if other in ko and ko[other]["owner"] else ""
                        out.append({"ref": r, "fault": f"stands {gap:g} mm from {other}{whose}, which cannot move either: "
                                                       f"{BG.sep_name(e, i)} asks {float(e['min_mm']):g} mm"})
    return out


def _stuck_why(bad):
    return ("held in place and " + "; ".join(f"{b['ref']} {b['fault']}" for b in bad[:6]) + (f" and {len(bad) - 6} more" if len(bad) > 6 else "")
            + ": no placement of the other parts can pass, move or free the part")


def _rooms(B, cons, held, idx, f):
    """ROOM records: a least distance to a keep-out that lies under a part the engine may move (`[placement.keepout.N] under`).  The
    keep-out goes with its part, so the distance is one between parts: to the owner's courtyard grown by the keep-out's margin."""
    from . import budget as BG, intent as IT
    P = B["parts"]
    ko = {BG.KO + k["name"]: k for k in BG.keepouts(B, cons) if k["owner"] in P and k["owner"] not in held}
    as_list = lambda v: [v] if isinstance(v, str) else list(v or [])                              # noqa: E731
    out = []
    for e in cons.get("separation") or []:
        if e.get("enabled", True) is False or e.get("min_mm") is None:
            continue
        for mine, other in ((as_list(e.get("a")), as_list(e.get("b"))), (as_list(e.get("b")), as_list(e.get("a")))):
            refs = IT.match(P, [x for x in mine if not str(x).startswith(BG.KO)])
            for x in other:
                a = sorted(idx[r] for r in refs if x in ko and r != ko[x]["owner"])
                if a:
                    own = ko[x]["owner"]
                    out.append(f"ROOM {f(float(e['min_mm']), P[own]['court'][0] - ko[x]['rect'][0])} {len(a)} {' '.join(map(str, a))} 1 {idx[own]}")
    return out


def _forbidden(B, cons, L, ref, held=None):
    """rectangles `ref` must stay out of on the side it is on now.  `held` = the parts the engine does not move: a keep-out under a
    part that may move is no rectangle (`_rooms`)."""
    from . import budget as BG, intent as IT
    L.M.intent._for.pop(ref, None)
    part = B["parts"][ref]
    any_ = lambda globs: any(fnmatch.fnmatch(ref, g) for g in globs)                              # noqa: E731
    out = [r for name, r in L.M.forbidden_named(ref) if not (name.startswith("hardware:") and any_(L.hw_allow))]
    if part["tht"]:
        out += [r for _name, r, allow in L.tht_regions if not any_(allow)]
    for k in (cons.get("placement") or {}).get("height_region") or []:
        h = IT.height(B, cons, ref)
        if part["side"][0] == str(k.get("side", "B")).upper()[0] and h is not None and h > float(k["max_height_mm"]):
            out.append(tuple(float(v) for v in k["rect"]))
    ko = {BG.KO + k["name"]: k for k in BG.keepouts(B, cons)}
    as_list = lambda v: [v] if isinstance(v, str) else list(v or [])                              # noqa: E731
    for e in cons.get("separation") or []:                             # a distance to a named keep-out (between parts: IT.items has it)
        if e.get("enabled", True) is False or e.get("min_mm") is None:
            continue
        for mine, other in ((as_list(e.get("a")), as_list(e.get("b"))), (as_list(e.get("b")), as_list(e.get("a")))):
            if ref in IT.match(B["parts"], [x for x in mine if not str(x).startswith(BG.KO)]):
                out += [tuple(v + d * float(e["min_mm"]) for v, d in zip(ko[x]["rect"], (-1, -1, 1, 1))) for x in other
                        if x in ko and ko[x]["owner"] != ref and (held is None or not ko[x]["owner"] or ko[x]["owner"] in held)]
    return out


def export(B, cons, spec=None, fixed=None, box=None, starts=None, laid=None):
    """The engine's input for the board model `B`. -> (text, [ref of part 0, 1, ...]).  `box` = a smaller outline to try;
    `starts` = [(kind, crowd, cross, allow)] of a tournament: where each start begins (0 the board, 1 warm, 2 scattered, 3 spring) and its weights;
    `laid` = the traces of an earlier plan (`solve`), which a plan of this board begins from."""
    from . import clusters as CL, escapeplan as EP, geom as GM, intent as IT, legality as LGL, netclass as NC, pairs as PA, power as PW, preroute as PR
    cons, P = cons or {}, B["parts"]
    refs = sorted(P)
    idx = {r: i for i, r in enumerate(refs)}
    held = held_parts(B, cons, fixed)
    L = LGL.Legal(B, cons, held)
    cls = NC.classify(B, cons, spec)
    planes = set(EP.plane_nets(B, cons, cls, EP.plan_params(cons)))
    track, clr = float(B.get("track") or 0.15), float(B.get("clearance") or 0.15)
    wide = PW.route_widths(cons, layers=len(B["copper"]), track_mm=track)
    pc = cons.get("preroute") or {}                                  # the congestion check's own grid and capacity
    f = lambda *v: " ".join(f"{x:.4f}" for x in v)                                                # noqa: E731
    x0, y0, x1, y1 = box or B["bbox"]
    edge = B.get("edge") or []
    corners = {(round(p[0], 3), round(p[1], 3)) for s in edge for p in s}
    plain = bool(box) or not edge or (len(edge) == 4 and corners == {(round(a, 3), round(b, 3)) for a in (x0, x1) for b in (y0, y1)})
    out = [f"RULE {f(L.pclr, L.hclr if L.hole_sev['hole_clearance'] != 'ignore' else 0.0, L.M.em + 1e-4, PR.signal_layer_count(B, cons), GRID, float(pc.get('cell_mm', 2.0)), float(pc.get('utilisation', 0.7)) / 2)}",
           f"OUTLINE {f(x0, y0, x1, y1)} {int(plain)}"]
    # (+1e-4 on the edge margin: a part exactly on it is outside by a rounding error for the legality check)
    out += [] if plain else [f"SEG {f(*a, *b)}" for a, b in edge]
    nets = sorted({q["net"] for p in P.values() for q in p["pads"] if q["net"]})
    nid = {n: i for i, n in enumerate(nets)}
    project = PA.project_classes(B["file"]) if B.get("file") else ({}, [], {})
    for n in nets:
        c = cls.get(n) or {}
        own = float(PA.class_of(n, *project).get("clearance") or 0.0)   # what the net's class keeps clear, when more than the board's
        w = 0.0 if n in planes or NC.is_ground(n) else c.get("weight", 0.0)
        if n not in planes and c.get("class") == "rail" and not NC.is_ground(n):
            w = max(w, 0.3)                                            # a rail without a plane is laid as tracks: it counts
        lim = NC.effective_budget(c) if c and w > 0 else None
        out.append(f"NET {f(w, wide.get(n, track) + clr, UNLIMITED if lim is None else lim, PR.W_HARD if c.get('class') in PR.HARD else PR.W_SOFT, own if own > clr else 0.0)}")
    side = (cons.get("placement") or {}).get("side") or {}
    pinned = list(side.get("override") or {})
    may_flip = side.get("flip_cost") is not None
    pad_no, forbid, pads, turn = {}, [], [], set()
    for r in refs:
        p, (px, py) = P[r], P[r]["pos"]
        i, free = idx[r], r not in held
        rel = lambda c: (c[0] - px, c[1] - py, c[2] - px, c[3] - py)                              # noqa: E731,B023
        court = rel(p["court"])
        room = (min(court[0], q[0]), min(court[1], q[1]), max(court[2], q[2]), max(court[3], q[3])) if (q := L.M.rel(r, p["angle"])[0]) else court
        g = max(0.0, L.cem - L.M.em)                                   # copper may have to stay farther from the edge than courtyards
        cu = [(q["x"] - q["ex"] - g, q["y"] - q["ey"] - g, q["x"] + q["ex"] + g, q["y"] + q["ey"] + g) for q in p["pads"]]
        edge_ = rel(tuple(fn(c[k] for c in cu + [p["court"]]) for k, fn in enumerate((min, min, max, max))))
        sides = sum({"F": 1, "B": 2}[s] for s in L.M.sides(r))
        flips = free and may_flip and not p["tht"] and not any(fnmatch.fnmatch(r, x) for x in pinned)
        out.append(f"PART {int(not free)} {int(flips)} {f(px, py, *court, *room, *edge_)} {1 if p['side'] == 'F.Cu' else 2} {sides}")
        for k, q in enumerate(p["pads"]):
            layers = 3 if q["tht"] else ("F.Cu" in q["layers"]) + 2 * ("B.Cu" in q["layers"])
            if not q.get("np") and layers:
                pad_no[r, k] = len(pad_no)
                pads.append(f"PAD {i} {f(q['x'] - px, q['y'] - py, q['ex'], q['ey'])} {layers} {nid.get(q['net'], -1)}")
        for h in GM.holes_of(p):
            pads.append(f"HOLE {i} {f(h['x'] - px, h['y'] - py, h['drill'] / 2, h['drill'] / 2)} 3 {nid.get(h.get('net'), -1)}")
        if free:
            forbid += [f"FORBID {i} 0 {f(*z)}" for z in _forbidden(B, cons, L, r, held)]
            if flips:
                turn.add(r)
                GM.flip(p)
                forbid += [f"FORBID {i} 1 {f(*z)}" for z in _forbidden(B, cons, L, r, held)]
                GM.flip(p)
                L.M.intent._for.pop(r, None)
    out += pads + forbid
    joint, taps = {}, []
    for nd in needs(B, cons, spec, planes, turn, taps):                       # room for spokes and vias: counted as a rule, like a collision
        (px, py), net = P[nd["ref"]]["pos"], nid.get(nd["net"], -1)
        group = -1 if nd["group"] is None else joint.setdefault(nd["group"], len(joint))
        out.append(f"NEED {idx[nd['ref']]} {net} {nd['need']} {nd['layers']} {group} {nd['side']} {len(nd['rects'])} "
                   + " ".join(f(r[0] - px, r[1] - py, r[2] - px, r[3] - py) for r in nd["rects"]))
    for w in ways(B, cons):                                             # the width of a heavy supply: a rule as well
        (ax, ay), (bx, by) = P[w["a"]]["pos"], P[w["b"]]["pos"]
        out.append(f"WAY {idx[w['a']]} {f(w['pa'][0] - ax, w['pa'][1] - ay)} {w['la']} {idx[w['b']]} {f(w['pb'][0] - bx, w['pb'][1] - by)} {w['lb']} "
                   f"{nid.get(w['net'], -1)} {f(w['width'])} 1")
    num = lambda r, q: next((pad_no[r, k] for k, x in enumerate(P[r]["pads"]) if x is q and (r, k) in pad_no), None)       # noqa: E731
    X, pr = _file(B), EP.plan_params(cons)                              # what the trace planner lays by: the board's own rules
    out.append(f"PLAN {f(track, clr, X['via'] or pr['via_mm'], X['drill'] or pr['drill_mm'], X['holes'] or 0.0, L.cem)}")
    out += [f"TAP {k}" for k in sorted({num(r, q) for r, q in taps} - {None})]
    out += _bars(B, cons, held, f)
    out += [f"LAID {net} {int(tap)} " + " ".join(f"{layer} {x:.4f} {y:.4f}" for layer, x, y in pts) for net, tap, pts in laid or []]
    out += _links(B, cons, spec, num, f) + [f"FREE {idx[a]} {idx[b]}" for a, b in sorted(sorted(s) for s in L.allow if len(s) == 2) if a in idx and b in idx]
    for a in IT.items(B, cons)["away"]:
        if a["a"] and a["b"]:
            out.append(f"AWAY {f(a['min'])} {int(a['hard'])} " + " ".join(f"{len(v)} " + " ".join(str(idx[r]) for r in v) for v in (a["a"], a["b"])))
    out += _rooms(B, cons, held, idx, f)
    for c in CL.build(B, cons, spec)[0]:
        own = sorted({s["ref"] for s in c["supports"]} - held - {c["ic"]})
        if own and c["ic"] not in held:
            out.append(f"CLUSTER {len(own) + 1} {idx[c['ic']]} " + " ".join(str(idx[r]) for r in own))
    out += [f"START {int(k)} {f(crowd, cross, allow)}" for k, crowd, cross, allow in starts or []]
    return "\n".join(out) + "\n", refs


def _links(B, cons, spec, num, f):
    """LINK records: every support at the pin it serves (and a capacitor's other end at the ground pin beside it), and [[intent.near]]."""
    from . import clusters as CL, intent as IT, netclass as NC
    P, out = B["parts"], []

    def link(limit, weight, hard, same, steps):
        steps = [[(num(a, p), num(b, q)) for (a, p), (b, q) in s] for s in steps]
        steps = [[x for x in s if None not in x] for s in steps]
        if steps and all(steps):
            out.append(f"LINK {f(limit, weight)} {int(hard)} {int(same)} {len(steps)} "
                       + " ".join(f"{2 * len(s)} " + " ".join(f"{a} {b}" for a, b in s) for s in steps))

    for c in CL.build(B, cons, spec)[0]:
        ic = P[c["ic"]]
        halo = CL.HALO_MM if CL._pitch(ic) <= 0.5 else 0.0
        for s in c["supports"]:
            part = P[s["ref"]]
            sp = next(q for q in part["pads"] if q["num"] == s["via"])
            pin = next(q for q in ic["pads"] if q["num"] == s["pad"])
            more = min(sp["ex"], sp["ey"]) + min(pin["ex"], pin["ey"]) if s["edge"] else halo      # the engine measures centre to centre
            link(s["limit"] + more, 2.0 if s["sure"] else 1.0, s["sure"], True, [[((s["ref"], sp), (c["ic"], pin))]])
            back = [q for q in part["pads"] if q is not sp and NC.is_ground(q["net"] or "")]
            ground = [q for q in ic["pads"] if back and q["net"] == back[0]["net"]]
            if len(part["pads"]) == 2 and ground:                      # the loop: supply pin, capacitor, ground pin
                link(1e6, 0.5, False, False, [[((s["ref"], back[0]), (c["ic"], q)) for q in ground]])
    nets = IT._signal_nets(B)
    for n in IT.items(B, cons)["near"]:
        for pairs in ([list(zip(n["chain"], n["chain"][1:]))] if n.get("chain") else [[(r, n["to"])] for r in n["refs"]]):
            steps = []
            for a, b in pairs:
                pa, pb = P[a]["pads"], P[b]["pads"]
                both = IT.common_nets(pa, pb, nets)
                steps.append([((a, p), (b, q)) for p in pa for q in pb if not both or (p["net"] == q["net"] and p["net"] in both)])
            if pairs and all(a != b for a, b in pairs):
                link(n["max"], min(4.0, n["weight"] / 5), n["hard"], False, steps)
    return out


# ---------------------------------------------------------------- room a placement must leave: spokes of copper areas, vias, net ties
_FILE = {}
SPOKES = 2                                                             # KiCad's own minimum of connected spokes when the project names none
ROOM = {"relief": "copper area: a pad with too few free sides", "via": "no room for the via of a pad", "tie": "no room for a via at a net tie",
        "hop": "no room for the via of a net on both faces"}
SMALL = 4                                                              # pads: a larger net has many places for its via and is not counted


def _bars(B, cons, held, f):
    """BAR records: the board's rule areas that allow no tracks or no vias, on the layers the planner lays on (front first, back
    last; where the planner's layers are a number and not the board's names, an inner layer closes every inner layer).  The area
    of a footprint counts while its part is held; one that moves with its part is not followed."""
    from . import preroute as PR
    sig, nl, out = PR.layer_split(B, cons)[0], PR.signal_layer_count(B, cons), []
    inner = ((1 << nl) - 1) & ~1 & ~(1 << (nl - 1))
    for z in B.get("zones") or []:
        if not z.get("keepout") or not (z.get("no_tracks") or z.get("no_vias")) or len(z["pts"]) < 3 or ("owner" in z and z["owner"] not in held):
            continue
        cu, mask = [l for l in z["layers"] if l in B["copper"]], 0
        for l in cu:
            if l == B["copper"][0]:
                mask |= 1
            elif l == B["copper"][-1]:
                mask |= 1 << (nl - 1)
            elif len(sig) != nl:
                mask |= inner
            elif l in sig:
                mask |= 1 << sig.index(l)
        if cu:
            out.append(f"BAR {int(bool(z.get('no_tracks')))} {int(bool(z.get('no_vias')))} {mask} " + " ".join(f(x, y) for x, y in z["pts"]))
    return out


def _file(B):
    """What the model does not carry, read once per board file: the settings of its copper areas, its net ties and the via of its rules."""
    from . import boardfile as BF
    path = B["file"]
    pro = B.get("project") or os.path.splitext(path)[0] + ".kicad_pro"
    key = (path, os.path.getmtime(path), pro, os.path.getmtime(pro) if os.path.exists(pro) else 0)
    if key in _FILE:
        return _FILE[key]
    root = BF.parse(open(path, errors="replace").read())
    copper = [a[1] for a in (BF._first(root, "layers") or [])[1:] if isinstance(a, list) and len(a) > 1 and a[1].endswith(".Cu")]
    num = lambda node, tag: (BF._nums(BF._first(node or [], tag) or []) or [None])[0]             # noqa: E731
    X = {"zones": [], "ties": {}, "via": None, "drill": None, "holes": None, "spokes": SPOKES}
    for z in BF._kids(root, "zone"):
        pts = [BF._nums(xy)[:2] for xy in BF._kids(BF._first(BF._first(z, "polygon") or [], "pts") or [], "xy")]
        cp, fill = BF._first(z, "connect_pads") or [], BF._first(z, "fill") or []
        if BF._first(z, "keepout") or not pts:
            continue
        lay = set()
        for a in BF._atoms(BF._first(z, "layers")) + BF._atoms(BF._first(z, "layer")):
            lay |= set(copper) if a == "*.Cu" else {copper[0], copper[-1]} if a == "F&B.Cu" else {a}
        X["zones"].append({"net": (BF._atoms(BF._first(z, "net_name")) or [""])[0] or BF._net(z), "layers": lay,
                           "box": (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)),
                           "connect": (BF._atoms(cp) or ["thermal"])[0], "clearance": num(cp, "clearance"), "min": num(z, "min_thickness"),
                           "gap": num(fill, "thermal_gap"), "spoke": num(fill, "thermal_bridge_width")})
    for fp in BF._kids(root, "footprint"):
        groups = [[s.strip() for s in a.split(",")] for a in BF._atoms(BF._first(fp, "net_tie_pad_groups"))]
        if groups:
            ref = next((a[1] for a in map(BF._atoms, BF._kids(fp, "property")) if len(a) >= 2 and a[0] == "Reference"), "")
            X["ties"][ref] = groups
    try:
        with open(pro) as fh:
            doc = json.load(fh)
        rules = ((doc.get("board") or {}).get("design_settings") or {}).get("rules") or {}
        X["spokes"] = int(rules.get("min_resolved_spokes", SPOKES))
        X["holes"] = float(rules.get("min_hole_to_hole") or 0) or None
        c = next((c for c in (doc.get("net_settings") or {}).get("classes") or [] if c.get("name") == "Default"), {})
        X["via"] = max(float(c.get("via_diameter") or 0), float(rules.get("min_via_diameter") or 0)) or None
        X["drill"] = max(float(c.get("via_drill") or 0), float(rules.get("min_through_hole_diameter") or 0)) or None
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    _FILE[key] = X
    return X


def _cut(a, b):
    return min(a[2], b[2]) - max(a[0], b[0]) > 1e-6 and min(a[3], b[3]) - max(a[1], b[1]) > 1e-6


def needs(B, cons, spec=None, planes=None, turn=None, taps=None):
    """[{ref, pad, net, kind, need, layers, rects, group, side}]: of `rects` (board coordinates) at least `need` must stay free of the
    copper of other nets and of other parts' holes on `layers` (1 front, 2 back, 3 through the board), or the placement cannot be routed
    and poured:
      relief  a pad joined to a copper area by spokes: the gap, the spoke and the least width of the fill on enough of its four sides
      via     a pad of a net that lives on another layer: a place for its via, a clearance away from every pad as the escape plan asks
      tie     a pad of a net tie: a place for its via that keeps the hole clearance to the bar, which for a hole has no net
      hop     a pad of a small net that has pads on both faces and no drilled pad: a place for the one via the net needs.  The rows of
              one net share a `group`: their free rectangles are one sum.  `side` is the face of the pad.  With `turn` (the parts that
              may change face) the nets that would come to lie on both faces are listed too, for the search.
    What the part's own copper takes away is left out: only what a placement can change is asked for.  Every size comes from the copper
    areas of the board and from the board's rules.  A ground without an area on the board gets the areas of the whole-board router
    (`autoroute.POUR`) only where the constraints of this board switch that router on (`router_lays`): what a module holds decides
    nothing for a board routed another way."""
    from . import autoroute as AR, escapeplan as EP, geom as GM, netclass as NC
    cons, X, pr, out = cons or {}, _file(B), EP.plan_params(cons), []
    if planes is None:
        planes = EP.plane_nets(B, cons, NC.classify(B, cons, spec), pr)
    clr, hclr = float(B.get("clearance") or pr["clearance_mm"]), float(B.get("hole_clearance") or 0.0)
    via, drill = X["via"] or pr["via_mm"], X["drill"] or pr["drill_mm"]
    # the areas the whole-board router lays itself: only on a board whose constraints switch that router on, and only when it says how
    laid = getattr(AR, "POUR", None) if router_lays(cons) else None
    outer = (B["copper"][0], B["copper"][-1])

    def area(net, lay, q):
        """The copper area that takes pad `q` on `lay`: its settings, False when it joins without spokes, None when there is none."""
        own = [z for z in X["zones"] if z["net"] == net and lay in z["layers"]]
        for z in own:
            if z["box"][0] <= q["x"] <= z["box"][2] and z["box"][1] <= q["y"] <= z["box"][3]:
                spoked = z["connect"] == "thermal" or (z["connect"] == "thru_hole_only" and q["tht"])
                return z if spoked and None not in (z["gap"], z["spoke"], z["min"]) else False
        if not own and laid and NC.is_ground(net) and len(B["copper"]) > 1:
            return laid
        return None

    half, step = via / 2 + clr, pr["slot_mm"]

    def sites(pads, holes, q, far=()):
        """Places for a via at pad `q` which the part's own copper and holes leave: eight a clearance from the pad and four one via
        further out, clear of every pad as the escape plan asks."""
        rects = []
        for sx, sy, ring in [(a, b, 0) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b] + [(1, 0, 1), (-1, 0, 1), (0, 1, 1), (0, -1, 1)]:
            cx, cy = q["x"] + sx * (q["ex"] + half + ring * step), q["y"] + sy * (q["ey"] + half + ring * step)
            r = (cx - half, cy - half, cx + half, cy + half)
            own = any(o is not q and _cut(r, _box(o)) for o in pads) or any(_cut(r, h[:4]) for h in holes)
            if not own and not any(f[0] < cx < f[2] and f[1] < cy < f[3] for f in far):
                rects.append(r)
        return rects

    own, by, got = {}, {}, set()
    for ref in sorted(B["parts"]):
        part = B["parts"][ref]
        pads = [q for q in part["pads"] if not q.get("np")]
        holes = [(h["x"] - h["drill"] / 2 - hclr, h["y"] - h["drill"] / 2 - hclr, h["x"] + h["drill"] / 2 + hclr, h["y"] + h["drill"] / 2 + hclr, h.get("net"))
                 for h in GM.holes_of(part)]
        tied = {n: g for g in X["ties"].get(ref, ()) for n in g}
        own[ref] = (pads, holes)
        for q in pads:
            net, x, y, ex, ey = q["net"], q["x"], q["y"], q["ex"], q["ey"]
            if not net:
                continue
            by.setdefault(net, []).append((ref, q))
            mine = lambda r, mask, through: (                                                     # noqa: E731,B023
                any(o is not q and o["net"] != net and (through or mask & _mask(o, outer)) and _cut(r, _box(o)) for o in pads)          # noqa: B023
                or any(_cut(r, h[:4]) for h in holes if through or h[4] != net))                  # noqa: B023
            served = False
            for lay in [v for v in outer if v in q["layers"]]:
                z = area(net, lay, q)
                served |= z is not None
                if not z:
                    continue
                c = max(clr, float(z.get("clearance") or 0.0))
                deep, hx, hy = z["gap"] + z["min"] + c, min(z["spoke"] / 2, ex) + c, min(z["spoke"] / 2, ey) + c
                mask = 1 if lay == outer[0] else 2
                sides = [(x + ex, y - hy, x + ex + deep, y + hy), (x - ex - deep, y - hy, x - ex, y + hy),
                         (x - hx, y + ey, x + hx, y + ey + deep), (x - hx, y - ey - deep, x + hx, y - ey)]
                rects = [r for r in sides if not mine(r, mask, False)]
                if rects:
                    out.append({"ref": ref, "pad": q["num"], "net": net, "kind": "relief", "need": min(X["spokes"], len(rects)), "layers": mask, "rects": rects,
                                "group": None, "side": 0})
            tie = q["num"] in tied
            if q["tht"] or not (tie or (net in planes and not served and 4 * ex * ey < pr["thermal_pad_mm2"])):
                continue
            keep, far = hclr + drill / 2, []
            if tie:                                                     # for a hole the whole bar is foreign copper: here it is taken as
                bar = [_box(o) for o in pads if o["num"] in tied[q["num"]]]                       # what lies between the tied pads
                far.append((min(b[0] for b in bar) - keep, min(b[1] for b in bar) - keep, max(b[2] for b in bar) + keep, max(b[3] for b in bar) + keep))
            got.add(net)
            if taps is not None and not tie:
                taps.append((ref, q))
            if rects := sites(pads, holes, q, far):
                out.append({"ref": ref, "pad": q["num"], "net": net, "kind": "tie" if tie else "via", "need": 1, "layers": 3, "rects": rects,
                            "group": None, "side": 0})
    for net, pq in sorted(by.items()):                                  # the one via of a small net that has pads on both faces
        if net in planes or net in got or len(pq) > SMALL or any(q["tht"] for _r, q in pq) or any(h[4] == net for r in {r for r, _q in pq} for h in own[r][1]):
            continue
        faces = {_mask(q, outer) for _r, q in pq}
        if not (faces >= {1, 2} or (faces <= {1, 2} and len({r for r, _q in pq}) > 1 and any(r in (turn or ()) for r, _q in pq))):
            continue
        rows = [{"ref": r, "pad": q["num"], "net": net, "kind": "hop", "need": 1, "layers": 3, "rects": sites(*own[r], q), "group": net, "side": _mask(q, outer)}
                for r, q in pq]
        if any(n["rects"] for n in rows):
            out += rows
    return out


def _box(q):
    return (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"])


def _mask(q, outer):
    return 3 if q["tht"] else (outer[0] in q["layers"]) + 2 * (outer[1] in q["layers"])


def _lanes(B, cons):
    """[(net, ax, ay, dx, dy, length, half width)] of the copper the heavy supplies need, straight from the source to each load."""
    out = []
    for w in ways(B, cons):
        (ax, ay), (cx, cy) = w["pa"], w["pb"]
        ln = math.hypot(cx - ax, cy - ay)
        if w["la"] & w["lb"] and ln > 1e-6:
            out.append((w["net"], ax, ay, (cx - ax) / ln, (cy - ay) / ln, ln, w["width"] / 2))
    return out


def _inside(lane, r):
    _net, ax, ay, dx, dy, ln, h = lane
    pts = [((x - ax) * dx + (y - ay) * dy, (y - ay) * dx - (x - ax) * dy) for x in (r[0], r[2]) for y in (r[1], r[3])]
    return (max(p[0] for p in pts) > 1e-6 and min(p[0] for p in pts) < ln - 1e-6 and max(p[1] for p in pts) > -h + 1e-6 and min(p[1] for p in pts) < h - 1e-6
            and r[2] > min(ax, ax + dx * ln) - h and r[0] < max(ax, ax + dx * ln) + h and r[3] > min(ay, ay + dy * ln) - h and r[1] < max(ay, ay + dy * ln) + h)


def lacking(B, cons, recs):
    """{kind: free rectangles missing} for the needs `recs` as the parts stand in `B`: what the engine prices, counted for the judge.
    A place for a via is not free either where it reaches into the copper a heavy supply of another net needs (`ways`)."""
    from . import geom as GM
    lanes = _lanes(B, cons) if any(nd["layers"] == 3 for nd in recs) else []
    em = float(((cons or {}).get("placement") or {}).get("edge_clearance_mm", 0.3))
    hclr, outer = float(B.get("hole_clearance") or 0.0), (B["copper"][0], B["copper"][-1])
    x0, y0, x1, y1 = B["bbox"]
    cell, grid = 2.0, {}
    for ref, part in B["parts"].items():
        items = [(_box(q), _mask(q, outer), q["net"] or None, False) for q in part["pads"] if not q.get("np")]
        items += [((h["x"] - h["drill"] / 2 - hclr, h["y"] - h["drill"] / 2 - hclr, h["x"] + h["drill"] / 2 + hclr, h["y"] + h["drill"] / 2 + hclr), 3, h.get("net") or None, True)
                  for h in GM.holes_of(part)]
        for it in items:
            b = it[0]
            for cx in range(int(b[0] // cell), int(b[2] // cell) + 1):
                for cy in range(int(b[1] // cell), int(b[3] // cell) + 1):
                    grid.setdefault((cx, cy), []).append((ref,) + it)
    out, joint = {}, {}
    for nd in recs:
        free = 0
        for r in nd["rects"]:
            if r[0] < x0 + em or r[1] < y0 + em or r[2] > x1 - em or r[3] > y1 - em:
                continue
            if nd["layers"] == 3 and any(ln[0] != nd["net"] and _inside(ln, r) for ln in lanes):
                continue
            near = {id(it): it for cx in range(int(r[0] // cell), int(r[2] // cell) + 1) for cy in range(int(r[1] // cell), int(r[3] // cell) + 1)
                    for it in grid.get((cx, cy), ())}
            free += not any(ref != nd["ref"] and _cut(r, b) and ((nd["layers"] == 3 or net != nd["net"]) if hole else (mask & nd["layers"] and net != nd["net"]))
                            for ref, b, mask, net, hole in near.values())
        if nd.get("group") is not None:                                # counted together, and only while the pads lie on both faces
            g = joint.setdefault(nd["group"], [nd["kind"], nd["need"], 0, 0])
            g[2], g[3] = g[2] + free, g[3] | nd["side"]
        elif free < nd["need"]:
            out[ROOM[nd["kind"]]] = out.get(ROOM[nd["kind"]], 0) + nd["need"] - free
    for kind, need, free, faces in joint.values():
        if faces == 3 and free < need:
            out[ROOM[kind]] = out.get(ROOM[kind], 0) + need - free
    return out


# ---------------------------------------------------------------- the width a heavy supply finds between its source and its loads
WAY = "supply: parts stand in the way of its width"


_ENDS = None                                                            # (constraints, board file, rows): terminals read once, for the checks that follow
_COPY = False                                                           # True in a forked copy of grades(): it reads no board


@contextlib.contextmanager
def ends_read(B, cons):
    """The terminals of the heavy supplies of this board file, read once for every check inside the block: they are what the file and the
    constraints declare, the same for every placement of its parts.  grades() reads them before it forks: the supply planner reads the
    board with KiCad's library, and a forked copy of a process that has used that library hangs in it."""
    global _ENDS
    was = _ENDS
    if not (was is not None and was[0] is cons and was[1] == B.get("file")):
        _ENDS = (cons, B.get("file"), _read_terminals(B, cons))
    try:
        yield _ENDS[2]
    finally:
        _ENDS = was


def _terminals(B, cons):
    """[(net, source part, load part, amps)] of the supplies that are laid as areas: the ones `ends_read` holds for this board file and
    these constraints, else read now."""
    if _ENDS is not None and _ENDS[0] is cons and _ENDS[1] == B.get("file"):
        return _ENDS[2]
    return _read_terminals(B, cons)


def _read_terminals(B, cons):
    """[(net, source part, load part, amps)] of the supplies that are laid as areas: what is declared, nothing guessed.  The supply
    planner's own list when that module is there, else the `[[dcdrop]]` rows with a current, each from its own `from` part (the `source`
    of `[power.NET]` when the row names none) to each part it feeds."""
    from . import power as PW
    if _COPY:
        raise RuntimeError("a forked copy of grades() must not read the board: the terminals of the supplies are read before the fork")
    rails = {n: r for n in (cons or {}).get("power") or {} if (r := PW.rail(cons, n, layers=len(B["copper"]))) and r["pour"] and r.get("current_a")}
    out = []
    try:
        from . import supplyplan as SP
    except ImportError:
        SP = None
    if SP is not None:
        name = {n.replace(" ", "_"): n for n in rails}
        rows = [r.split() for r in SP.terminals(B["file"], cons, len(B["copper"]))]
        src = {}
        for r in rows:
            if r[0] == "SRC" and r[1] in name:
                src.setdefault(name[r[1]], r[2])
        return [(name[r[1]], src[name[r[1]]], r[2], float(r[3])) for r in rows if r[0] == "LOAD" and name.get(r[1]) in src and r[3] != "?" and float(r[3]) > 0]
    for net, r in sorted(rails.items()):
        sources, main, rows = PW._rail_sources(cons, net, r["current_a"])
        for d in rows:
            src = str(d.get("from") or main or "").split(".")[0]
            for to in d["to"] if isinstance(d.get("to"), list) else [d.get("to")]:
                ref = str(to or "").split(".")[0]
                if src and ref and ref != src and d.get("current_a") and (net, src, ref) not in {x[:3] for x in out}:
                    out.append((net, src, ref, float(d["current_a"])))
    return out


def ways(B, cons):
    """[{net, a, b, pa, pb, la, lb, amps, width}]: from the source part `a` of a heavy supply to each load `b` with a declared current, the
    middle of the pads each has on the net, their layers (1 front, 2 back), and the width that current needs by the supply's own figures."""
    from . import power as PW
    outer, out = (B["copper"][0], B["copper"][-1]), []
    for net, a, b, amps in _terminals(B, cons):
        r, ends = PW.rail(cons, net, layers=len(B["copper"])), []
        for ref in (a, b):
            pads = [q for q in (B["parts"].get(ref) or {"pads": []})["pads"] if q["net"] == net and not q.get("np")]
            mask = 0
            for q in pads:
                mask |= _mask(q, outer)
            ends.append(((sum(q["x"] for q in pads) / len(pads), sum(q["y"] for q in pads) / len(pads)), mask) if pads else None)
        if None in ends or a == b:
            continue
        own = ((cons or {}).get("power") or {}).get(net) or {}
        width = float(own["width_mm"]) if "width_mm" in own else PW._ceil05(PW.ipc2221_width_mm(amps, r["rise_c"], r["oz_outer"], False))
        out.append({"net": net, "a": a, "b": b, "pa": ends[0][0], "pb": ends[1][0], "la": ends[0][1], "lb": ends[1][1], "amps": amps, "width": round(width, 3)})
    return out


def narrowed(B, cons, rows=None):
    """[(way, free mm)] of the ways that find less than their width: counted as the engine counts it, in straight lanes from the source to
    the load, up to the width to either side, which no copper of another net and no hole of another part stands in."""
    from . import geom as GM
    clr, hclr, outer, out = float(B.get("clearance") or 0.0), float(B.get("hole_clearance") or 0.0), (B["copper"][0], B["copper"][-1]), []
    for w in ways(B, cons) if rows is None else rows:
        (ax, ay), (cx, cy), layers, W = w["pa"], w["pb"], w["la"] & w["lb"], w["width"]
        ln = math.hypot(cx - ax, cy - ay)
        if not layers or ln < 1e-6:
            continue
        dx, dy, shade = (cx - ax) / ln, (cy - ay) / ln, []
        for ref, part in B["parts"].items():
            if ref in (w["a"], w["b"]):
                continue
            items = [(_box(q), clr) for q in part["pads"] if not q.get("np") and q["net"] != w["net"] and layers & _mask(q, outer)]
            items += [((h["x"] - h["drill"] / 2, h["y"] - h["drill"] / 2, h["x"] + h["drill"] / 2, h["y"] + h["drill"] / 2), hclr) for h in GM.holes_of(part) if h.get("net") != w["net"]]
            for r, g in items:
                pts = [((x - ax) * dx + (y - ay) * dy, (y - ay) * dx - (x - ax) * dy) for x in (r[0], r[2]) for y in (r[1], r[3])]
                u, v = (min(p[0] for p in pts), max(p[0] for p in pts)), (min(p[1] for p in pts), max(p[1] for p in pts))
                if u[1] + g > 0 and u[0] - g < ln and v[1] + g > -W and v[0] - g < W:
                    shade.append((max(v[0] - g, -W), min(v[1] + g, W)))
        free, at = 0.0, -W
        for lo, hi in sorted(shade):
            free, at = free + max(0.0, lo - at), max(at, hi)
        free += max(0.0, W - at)
        if free < W - 1e-6:
            out.append((w, round(free, 3)))
    return out


# ---------------------------------------------------------------- solve
PLAN_WORK = 30_000                                                     # cells the trace planner may look at for each part: its whole budget
PLAN = ("jammed", "open", "close", "exact", "vias", "length_mm", "rounds", "work", "loops", "faults_before")        # the figures of a plan of traces, see `solve`
STOPS = ("clean", "no fewer faults for the rounds it may wait", "the work it may do is used", "no trace collides, but a pad is not reached",
         "clean on the grid, but the exact check faults a trace or a via", "the time limit of the run struck")


WORDS = {"yes": True, "true": True, "on": True, "no": False, "false": False, "off": False, "": False}

NEAT = ("parts", "on_a_line", "in_a_row", "blocks", "alike", "moved")                # the figures of neatness of a start, see `solve`


def tidy(cfg):
    """`tidy` of `[flow.fastplace]`: weighted mm a part may cost when it is moved for neatness (without the key 0: only what costs
    nothing); false = no such pass (-1)."""
    v = cfg.get("tidy", 0.0)
    return -1.0 if v is None or v is False else 0.0 if v is True else max(0.0, float(v))


def threads(cfg):
    """`threads` of `[flow.fastplace]`: as many as named, up to the cores there are; without it a quarter of them, at most 8."""
    cores = os.cpu_count() or 4
    return max(1, min(cores, int(cfg["threads"]))) if cfg.get("threads") else max(1, min(8, cores // 4))


def copies(cfg):
    """How many copies of this process judge placements at once, and how many placements a tournament keeps: each copy holds the board
    model, so never more than 8."""
    return min(8, threads(cfg))


def cut_short(sols, res):
    """What the time limit of the run ended early, in words ("" = nothing): a search (`cut` of the result line) or the plan of a
    start's traces with its jam loop, which moves parts too (`stop` of the plan), and an engine that died in its plan (`unplanned`).
    Either way another run need not give this result."""
    n = sum(1 for s in sols if (s.get("plan") or {}).get("stop") == STOPS[5])
    return "; ".join(t for t in (f"{int(res['cut'])} search(es)" if res.get("cut") else "", f"the plan of {n} start(s)" if n else "",
                                 "the plan of all starts (the engine ended in it)" if res.get("unplanned") else "") if t)


def plan_work(cfg, parts):
    """`plan` of `[flow.fastplace]`: true = the usual budget for this many parts, a number = that many cells, nothing = no plan."""
    v = cfg.get("plan")
    if isinstance(v, str):                                              # "yes" for true is a slip of the pen, not a reason to lose a run
        word = v.strip().lower()
        if word not in WORDS and not word.isdigit():
            raise ValueError(f'[flow.fastplace] plan = "{v}": true, false or a number of cells')
        v = WORDS.get(word, word)
    return PLAN_WORK * parts if v is True else max(0, int(v or 0))


def neatness(m):
    """The report line of a placement's neatness, from its figures (`NEAT`)."""
    share = lambda a, b: f"{a} of {b} ({100 * a / b:.0f} %)" if b else "none"                    # noqa: E731
    return (f"neatness: {share(m['on_a_line'], m['parts'])} parts on a line with a neighbour, {share(m['in_a_row'], m['parts'])} in a row of like parts, "
            f"repeated circuits placed alike: {share(m['alike'], m['blocks'])}")


def solve(text, refs, cfg, workdir, log=None, tag="fastplace"):
    """Runs the engine. -> ([{start, hard, cost, at: {ref: (x, y, quarter turns, flipped)}}] cheapest first, {the engine's totals}).
    With `plan` every start also carries `plan`: the figures of the traces laid over its placement (PLAN), why the planner stopped and
    where the faults are (`hot`: x, y, weight), and `laid`: its traces, [(net number, a tap to a plane, [(layer, x, y), ...])].  Given
    to `export` with the same or a slightly moved placement (`laid=`), the next plan begins from them.  With `jam` (rounds) the
    parts where a plan has faults are moved apart and the plan is laid again, as long as that leaves fewer faults.
    Every start carries `neat` (NEAT): of its `parts`, how many stand `on_a_line` with a neighbour and `in_a_row` of like parts, of the
    `blocks` of circuits that repeat how many are placed `alike`, and how many parts the pass for neatness `moved` (`tidy`).
    The engine writes every start's placement before it lays a trace.  When it ends during the plan (killed, out of memory), the
    placements are returned without `plan` and the totals carry `unplanned`: why; `no_plan` when the planner could not take the board."""
    exe = binary()
    if exe is None:
        raise RuntimeError("no Rust compiler")
    txt, sol = os.path.join(workdir, tag + ".txt"), os.path.join(workdir, tag + ".sol")
    with open(txt, "w") as fh:
        fh.write(text)
    if os.path.exists(sol):
        os.remove(sol)                                                 # what is read below is this run's file
    starts, n = text.count("\nSTART ") or max(1, int(cfg.get("starts", 8))), threads(cfg)
    secs = float(cfg.get("seconds", 20))
    cap = (60 + 6 * secs * -(-starts // n)) * (2 if tidy(cfg) >= 0 else 1)   # only for a machine that is badly overloaded; neatness may search twice
    p = subprocess.Popen([exe, txt, sol, f"starts={starts}", f"threads={n}", f"moves={int(secs * MOVES_PER_S)}", f"seed={int(cfg.get('seed', 1))}", f"cap={cap:g}",
                          f"plan={plan_work(cfg, len(refs))}", f"jam={int(cfg.get('jam', 0))}", f"tidy={tidy(cfg):g}"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, preexec_fn=lambda: os.nice(19))
    stop = threading.Timer(cap + 60, p.kill)
    stop.start()
    res, last, placed, none = {}, "", {}, None
    try:
        for line in p.stdout:
            last = line.strip() or last
            if line.startswith(("result ", "placed ")):
                w = line.split()[1:]
                got = {k: float(v) for k, v in zip(w[::2], w[1::2])}
                res, placed = (got, placed) if line.startswith("result ") else (res, got)
                continue
            if line.startswith("no plan:"):
                none = line.strip()
            if log:
                log("fastplace: " + line.rstrip())
        code = p.wait()
    finally:
        stop.cancel()
    if (code or not res) and placed and os.path.exists(sol):            # ended while it laid traces: the search is on file
        res = dict(placed, unplanned=f"the engine ended while it laid the traces (exit {code}): the placements are kept without a plan")
        if log:
            log("fastplace: " + res["unplanned"])
    elif code or not res:
        raise RuntimeError(f"the engine stopped (exit {code}): {last[:200]}")
    if none:
        res["no_plan"] = none
    sols = []
    with open(sol) as fh:
        for line in fh:
            w = line.split()
            if w[0] == "SOL":
                sols.append({"start": int(w[1]), "hard": float(w[2]), "cost": float(w[3]), "crossings": int(w[4]), "wire_mm": float(w[5]), "at": {}})
            elif w[0] == "NEAT":
                sols[-1]["neat"] = dict(zip(NEAT, map(int, w[2:])))
            elif w[0] == "PLAN":
                sols[-1]["plan"] = dict(zip(PLAN, (float(v) if "." in v else int(v) for v in w[2:])), stop=STOPS[int(w[-1])], hot=[])
            elif w[0] == "HOT":
                sols[-1]["plan"]["hot"].append(tuple(float(v) for v in w[1:]))
            elif w[0] == "LAID":
                sols[-1].setdefault("laid", []).append((int(w[1]), w[2] == "1", [(int(a), float(x), float(y)) for a, x, y in zip(w[3::3], w[4::3], w[5::3])]))
            else:
                sols[-1]["at"][refs[int(w[1])]] = (float(w[2]), float(w[3]), int(w[4]), w[5] == "1")
    return sols, res


def short_room(text, refs):
    """Hard distances that cannot all be met, read from the engine's own input: for every part that others must stand near and
    every limit, the courtyards of the parts that must stand within it against the room there is round its pads (the box of those
    pads, wider by the limit and the longest reach of such a part, inside the outline when it is held, less its own courtyard, on
    both faces when a part may turn over).  Area alone is counted, and generously: a row is a contradiction for certain, no row is
    no promise.  -> [{"to", "limit_mm", "parts", "need_mm2", "room_mm2"}], the tightest limit of each part first."""
    parts, pads, links, outline = [], [], [], None
    for w in (ln.split() for ln in text.splitlines()):
        v = [float(x) for x in w[1:]] if w and w[0] in ("OUTLINE", "PART", "PAD", "LINK") else []
        if w and w[0] == "OUTLINE":
            outline = v[:4]
        elif w and w[0] == "PART":
            parts.append({"fixed": v[0] > 0, "flips": v[1] > 0, "at": v[2:4], "court": v[4:8]})
        elif w and w[0] == "PAD":
            pads.append((int(v[0]), v[1], v[2]))
        elif w and w[0] == "LINK" and v[2] > 0 and v[4] == 1:          # hard, and one step: a chain shares its limit out itself
            links.append((v[0], v[3] > 0, [(int(a), int(b)) for a, b in zip(v[6::2], v[7::2])]))
    area = lambda r: max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])                              # noqa: E731
    cut = lambda a, b: [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]      # noqa: E731
    near = {}                                                          # partner -> [(limit, part, its pads, the partner's pads, one face)]
    for limit, same, pairs in links:
        a, b = pads[pairs[0][0]][0], pads[pairs[0][1]][0]
        if a == b:
            continue
        me, to = sorted((a, b), key=lambda i: (parts[i]["fixed"], area(parts[i]["court"]), i))  # the one that moves to the other
        mine = {q for pr in pairs for q in pr if pads[q][0] == me}
        near.setdefault(to, []).append((limit, me, mine, {q for pr in pairs for q in pr if pads[q][0] == to}, same or not parts[me]["flips"]))
    rows = []
    for to, rs in sorted(near.items()):
        T = parts[to]
        for limit in sorted({r[0] for r in rs}):
            inside = {}
            for r in rs:
                if r[0] <= limit + 1e-9:
                    inside[r[1]] = r if r[1] not in inside else (min(r[0], inside[r[1]][0]), r[1], r[2] | inside[r[1]][2], r[3] | inside[r[1]][3], r[4] or inside[r[1]][4])
            reach = max(math.hypot(max(abs(c[0] - pads[q][1]), abs(c[2] - pads[q][1])), max(abs(c[1] - pads[q][2]), abs(c[3] - pads[q][2])))
                        for _l, i, mine, _t, _s in inside.values() for q in mine for c in [parts[i]["court"]])
            xs, ys = zip(*[(pads[q][1], pads[q][2]) for r in inside.values() for q in r[3]])
            box = [min(xs) - limit - reach, min(ys) - limit - reach, max(xs) + limit + reach, max(ys) + limit + reach]   # round the partner, at its place
            if T["fixed"] and outline:
                box = cut(box, [outline[0] - T["at"][0], outline[1] - T["at"][1], outline[2] - T["at"][0], outline[3] - T["at"][1]])
            faces = 1 if all(r[4] for r in inside.values()) else 2
            room = faces * area(box) - area(cut(box, T["court"]))
            need = sum(area(parts[i]["court"]) for i in inside)
            if need > room + 1e-6:
                rows.append({"to": refs[to], "limit_mm": round(limit, 3), "parts": len(inside), "need_mm2": round(need, 2), "room_mm2": round(room, 2)})
    return rows


def smallest(B, cons, spec, fixed, cfg, workdir):
    """The smallest rectangle around the held parts in which the engine still seats every part without breaking a rule. -> (w, h) mm.
    A report for the owner of the outline: nothing is written.  Short searches, so a longer one may do better."""
    P, held = B["parts"], held_parts(B, cons, fixed)
    em = float((cons.get("placement") or {}).get("edge_clearance_mm", 0.3))
    x0, y0, x1, y1 = B["bbox"]
    keep = [P[r]["court"] for r in held] or [((x0 + x1) / 2, (y0 + y1) / 2) * 2]
    core = (max(x0, min(c[0] for c in keep) - em), max(y0, min(c[1] for c in keep) - em),
            min(x1, max(c[2] for c in keep) + em), min(y1, max(c[3] for c in keep) + em))
    lo, hi = 0.0, 1.0                                                  # 0 = the held parts alone, 1 = the board as it is
    quick = dict(cfg, seconds=min(3.0, float(cfg.get("seconds", 20))), starts=min(4, int(cfg.get("starts", 8))))
    box = lambda t: tuple(a + (b - a) * t for a, b in zip(core, (x0, y0, x1, y1)))                # noqa: E731
    for _ in range(5):
        mid = (lo + hi) / 2
        b = box(mid)
        ok = False
        if b[2] - b[0] > 1.0 and b[3] - b[1] > 1.0:
            text, refs = export(B, cons, spec, fixed, box=b)
            ok = solve(text, refs, quick, workdir, tag="smallest")[0][0]["hard"] < 1e-6
        lo, hi = (lo, mid) if ok else (mid, hi)
    b = box(hi)
    return round(b[2] - b[0], 1), round(b[3] - b[1], 1)


# ---------------------------------------------------------------- judge and apply
def grade(B, cons, spec=None, quick=False):
    """What the flow's own checks say about a placement: {"rules": {name: count, 0 = fine}, "score": PLAN_SCORE}.
    `quick` = only the checks that cost little (legality, collision gate, intent, separations) and no score: a placement these refuse is
    refused by the whole gate too, so many candidates can be thinned out before the slow checks run on the few that are left."""
    with ends_read(B, cons):                                           # the board file is read once, not by every check that asks
        return _grade(B, cons, spec, quick)


def _grade(B, cons, spec, quick):
    from . import budget as BG, intent as IT, legality as LGL, planplace as PP, preroute as PR, wlrefine as WL
    rules = {}

    def add(name, n=1):
        rules[name] = rules.get(name, 0) + n

    for x in [] if quick else PR.run(B, cons, spec)[0]:
        if x["level"] == "FAIL" or x["code"] in ("SIDE_POLICY", "HEIGHT_REGION", "PLACE_ESCAPE_UNRESERVED"):
            add(x["code"], math.ceil(x.get("value") or 1) if x["code"] in ("SIDE_POLICY", "PLACEMENT_ILLEGAL", "PIN_ESCAPE_BLOCKED", "CONGESTION") else 1)
    for kind, v in LGL.Legal(B, cons, ()).issues().items():
        if v:
            add("legality " + kind, len(v))
    for x in LGL.collisions(B, cons):
        if x["level"] == "FAIL":
            add("collision gate")
    for r in IT.check(B, cons, spec):
        if r["met"] is not True:
            add(f"intent {'hard' if r['hard'] else 'soft'} ({r['kind']})" if r["met"] is False else "intent not judged")
    for r in BG.separation_rows(B, cons):
        if r["verdict"] == "fail":
            add("separation")
    for name, n in lacking(B, cons, needs(B, cons, spec)).items():
        add(name, n)
    if n := len(narrowed(B, cons)):
        add(WAY, n)
    if quick:
        return {"rules": rules, "score": None}
    ps = PP.PlanState(B, cons, spec)
    for k in ("sealed", "oversub", "no_via_site", "unreached"):
        add("plan " + k, ps.comp[k])
    m = WL.measure(B, cons, spec)
    add("decoupling beyond its limit", m["decap_over"])
    add("support beyond its limit", m["support_over"])
    return {"rules": rules, "score": round(ps.score, 2), "hpwl_mm": m["hpwl_all_mm"], "decap_mean_mm": m["decap_mean_mm"]}


_JOBS = None
GRADE_WAIT = (120.0, 60.0)                                             # seconds the copies of grades() may take: at least, and more per candidate
GRADED = {"copies": 0, "here": 0}                                      # of the last grades(): answers the copies gave, and the ones done here


def _no_board(*_a, **_k):
    raise RuntimeError("a forked copy of grades() must not load a board: what the checks need of the file is read before the fork")


def _job(k):
    B, cons, spec, moves, quick, outline = _JOBS
    return grade(outline(moved_board(B, moves[k])) if outline else moved_board(B, moves[k]), cons, spec, quick)


def grades(B, cons, spec, moves, workers=1, quick=False, outline=None, log=None):
    """grade() of the board after each of `moves`, several at a time in forked copies of this process (the checks are plain Python and
    take one core each).  `outline(model)` -> the model to judge, for a candidate with another outline.  Same answers as one after the
    other.  A copy writes its answers to a pipe and leaves at once; one that hangs or dies is killed (not asked: a loaded board library
    catches the polite signal) and its share is done here.  What the checks need of the board file (the terminals of the heavy supplies)
    is read here, before the fork: a copy never loads a board, KiCad's library hangs in the copy of a process that has used it.  A copy
    that tries is ended by the error, and `GRADED` says how many answers the copies gave.  When copies were made and answers are
    missing, `log` is told how many are done here one after the other: the same answers, but the time of one core."""
    import pickle
    import select
    import signal
    import warnings
    from . import budget, intent, legality, planplace, preroute, wlrefine  # noqa: F401  (loaded here: the copies must not import)
    global _JOBS, _COPY
    moves = list(moves)
    _JOBS = (B, cons, spec, moves, quick, outline)
    out, kids, kids_made = {}, {}, False
    held = contextlib.ExitStack()
    try:
        held.enter_context(ends_read(B, cons))                         # before any copy is made
        k = min(workers, len(moves))
        if k > 1 and hasattr(os, "fork"):
            kids_made = True
            sys.stdout.flush(), sys.stderr.flush()
            for w in range(k):
                r, s = os.pipe()
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", DeprecationWarning)  # the copies run plain Python on their own data
                    pid = os.fork()
                if pid == 0:                                           # the copy: its share, the answers, gone (no cleanup of the parent's things)
                    code = 1
                    try:
                        _COPY = True
                        if "pcbnew" in sys.modules:
                            sys.modules["pcbnew"].LoadBoard = _no_board
                        os.close(r)
                        data = pickle.dumps({j: _job(j) for j in range(w, len(moves), k)})
                        with os.fdopen(s, "wb") as f:
                            f.write(data)
                        code = 0
                    finally:
                        os._exit(code)
                os.close(s)
                kids[r] = (pid, bytearray())
            end, live = time.time() + GRADE_WAIT[0] + GRADE_WAIT[1] * len(moves), set(kids)
            while live and time.time() < end:
                for r in select.select(list(live), [], [], 1.0)[0]:
                    part = os.read(r, 1 << 20)
                    if part:
                        kids[r][1].extend(part)
                    else:
                        live.discard(r)
            for r, (pid, data) in kids.items():
                os.close(r)
                if r in live:
                    os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                try:
                    out.update(pickle.loads(bytes(data)) if r not in live else {})
                except Exception:                                      # a copy that died half way: its share is done below
                    pass
            kids = {}
        GRADED.update(copies=len(out), here=len(moves) - len(out))
        if kids_made and len(out) < len(moves) and log:
            log(f"fastplace: the {k} copies that judge placements gave {len(out)} of {len(moves)} answers; the other {len(moves) - len(out)} "
                "are judged here, one after the other (same answers, slower)")
        return [out[j] if j in out else _job(j) for j in range(len(moves))]
    finally:
        held.close()
        _JOBS = None
        for r, (pid, _d) in kids.items():                              # only after an error above: no copy is left behind
            try:
                os.kill(pid, signal.SIGKILL), os.waitpid(pid, 0), os.close(r)
            except OSError:
                pass


def same_placement(A, B, tol=2e-4):
    """True when two models have every part and pad at the same place on the same side: what the checks say of one holds for the other."""
    if set(A["parts"]) != set(B["parts"]) or A["bbox"] != B["bbox"]:
        return False
    for r, p in A["parts"].items():
        q = B["parts"][r]
        if p["side"] != q["side"] or len(p["pads"]) != len(q["pads"]) or any(abs(u - v) > tol for u, v in zip((*p["pos"], *p["court"]), (*q["pos"], *q["court"]))):
            return False
        if abs((p["angle"] - q["angle"] + 180.0) % 360.0 - 180.0) > 1e-3:
            return False
        for a, b in zip(p["pads"], q["pads"]):
            if a["layers"] != b["layers"] or any(abs(a[k] - b[k]) > tol for k in ("x", "y", "ex", "ey")):
                return False
    return True


def worse(new, old):
    """[reasons] why `new` breaks more rules than `old`."""
    return [f"{k} {old['rules'].get(k, 0)} -> {v}" for k, v in sorted(new["rules"].items()) if v > old["rules"].get(k, 0)]


def poses(B, at):
    """{ref: (x, y, angle, flipped)} of the parts a solution moves (angles as KiCad has them after the flip)."""
    out = {}
    for r, (x, y, turn, flip) in at.items():
        p = B["parts"][r]
        if flip or turn or abs(x - p["pos"][0]) > 1e-4 or abs(y - p["pos"][1]) > 1e-4:
            out[r] = (x, y, ((180.0 - p["angle"] if flip else p["angle"]) + 90.0 * turn) % 360.0, flip)
    return out


def moved_board(B, mv):
    """A copy of the model with the moves made."""
    from . import geom as GM
    C = copy.deepcopy(B)
    for r, (x, y, ang, flip) in mv.items():
        if flip:
            GM.flip(C["parts"][r])
        GM.place(C["parts"][r], x, y, ang)
    return C


def write(src, dst, mv):
    """`src` with the moves made, as a new file; pcbnew does the flips and must agree with the model."""
    from . import boardwrite as BW, flip as FL, routediag as RD
    flips = sorted(r for r, m in mv.items() if m[3])
    BW.move_file(src, dst, {r: (x, y, (180.0 - ang) % 360.0 if flip else ang) for r, (x, y, ang, flip) in mv.items()}, post=not flips)
    if flips:
        pre = RD.load(dst)
        bad = FL.verify(pre, dst, flips, FL.flip_file(dst, dst, flips))
        if bad:
            raise RuntimeError(f"model and pcbnew disagree about a flip: {bad[0]}")


def place(board, cons, spec=None, fixed=None, check=None, refuse=None, log=None, project=None, taken=None):
    """Anneal `board` and put the result in its place when the flow's checks prefer it. -> the record (`status`, `why`, `line`, ...).
    `check(path)` -> blocked pins and `refuse(before, after)` -> a reason: the calling stage's own tests, as for the wire-length step.
    `project` = the .kicad_pro with the board's rules when it does not lie beside `board` yet: both placements are judged by the same rules.
    `taken` = a dict that receives the moves of the placement that was written ({ref: (x, y, angle, flipped)})."""
    from . import routediag as RD
    cfg, cons, t0 = config(cons), cons or {}, time.time()
    log = log or (lambda m: None)
    pro = project or os.path.splitext(board)[0] + ".kicad_pro"
    B = RD.load(board, project=pro)
    B["project"] = pro
    rec = {"status": "kept the old placement", "why": "", "moved": 0}
    if B["segs"] or B["vias"]:
        return dict(rec, status="not applicable", why="the board already carries tracks")
    if binary() is None:
        return dict(rec, status="not applicable", why="no Rust compiler (rustc)")
    B, back = seated(board, B, cons, pro, log)
    if back:                                                           # the locks are the owner's: they stand whatever this step then does
        rec["seated"] = back
        if taken is not None:
            taken.update(seats_of(back))
    if fixed is not None and callable(fixed):
        fixed = fixed(B, cons)
    old = grade(B, cons, spec)
    rec.update(before=old, after=old)
    bad = stuck(B, cons, held_parts(B, cons, fixed))
    if bad:
        log("fastplace: " + _stuck_why(bad))
        return dict(rec, stuck=bad, why=_stuck_why(bad))
    with tempfile.TemporaryDirectory(prefix="fastplace-") as wd:
        text, refs = export(B, cons, spec, fixed)
        short = short_room(text, refs)                                 # said before the search: no run can meet these
        for r in short:
            log(f"fastplace: {r['parts']} part(s) must stand within {r['limit_mm']:g} mm of {r['to']}: their courtyards take "
                f"{r['need_mm2']:g} mm2, there are {r['room_mm2']:g} mm2 there")
        if short:
            rec["short_room"] = short
        sols, res = solve(text, refs, cfg, wd, log)
        rec.update(movable=int(res["movable"]), search_s=round(time.time() - t0, 1), repeatable=not cut_short(sols, res))
        rec.update({"cut_short": cut_short(sols, res)} if cut_short(sols, res) else {})
        rec.update({k: res[k] for k in ("unplanned", "no_plan") if res.get(k)})
        if not sols:
            return dict(rec, status="not applicable", why="no part may move")
        if cfg.get("smallest"):
            rec["smallest_mm"] = smallest(B, cons, spec, fixed, cfg, wd)
        legal = [s for s in sols if s["hard"] < 1e-6]
        tried, models = [], {}
        cands = [(s, mv) for s in (legal or sols)[:JUDGED] if (mv := poses(B, s["at"]))]
        # the cheap checks first, on all of them at once; the slow ones only for what these let through (the verdict is the same:
        # a rule that is worse in the cheap part is worse in the whole)
        first = grades(B, cons, spec, [mv for _s, mv in cands], copies(cfg), quick=True, log=log)
        crowded = lambda g: [k for k in g["rules"] if k.startswith("legality")]                   # noqa: E731
        stay = [k for k, g in enumerate(first) if not crowded(g) and not worse(g, old)]
        full = dict(zip(stay, grades(B, cons, spec, [cands[k][1] for k in stay], copies(cfg), log=log)))
        for k, (s, mv) in enumerate(cands):
            new = full.get(k) or first[k]
            crowd = crowded(new)
            why = [f"still {k[9:]}: {new['rules'][k]}" for k in crowd] or worse(new, old) or ([] if new["score"] < old["score"] - 0.005 else [f"PLAN_SCORE {old['score']:.1f} -> {new['score']:.1f}"])
            tried.append((bool(why), new["score"] if new["score"] is not None else math.inf, s["start"], mv, bool(crowd), why))
            models[s["start"]] = new
        tried.sort(key=lambda t: (t[0], any(not w.startswith("PLAN_SCORE") for w in t[5]), t[1], t[2]))   # of the refused, first those no rule holds back
        plans = {s["start"]: s["plan"] for s in sols if "plan" in s}
        neat = {s["start"]: s["neat"] for s in sols if "neat" in s}
        rec["judged"] = [{"start": t[2], "score": t[1], "refused": t[5], **({"plan": plans[t[2]]} if t[2] in plans else {}),
                          **({"neat": neat[t[2]]} if t[2] in neat else {})} for t in tried]
        if not legal and tried and all(t[4] for t in tried):           # (a hard limit nobody can meet is not a lack of room: legality decides)
            return dict(rec, status="no room", why=f"none of {len(sols)} starts seats all {rec['movable']} movable parts legally; best start: {', '.join(tried[0][5])}")
        for bad, _score, start, mv, _crowd, why in tried:
            if bad:
                break
            cand = os.path.join(wd, "cand.kicad_pcb")
            write(board, cand, mv)
            for ext in (".kicad_pro", ".kicad_dru"):
                rules, own = os.path.splitext(pro)[0] + ext, os.path.splitext(cand)[0] + ext
                if os.path.exists(rules):
                    shutil.copy(rules, own)
                elif os.path.exists(own):                              # pcbnew saves a default project with a flipped part: not this board's rules
                    os.remove(own)
            W = RD.load(cand, project=pro)                              # the file, not the model, is what the flow goes on with:
            W["project"] = pro
            as_written = models[start] if same_placement(W, moved_board(B, mv)) else grade(W, cons, spec)   # judged again when they differ
            why = worse(as_written, old) or ([] if as_written["score"] < old["score"] else ["the written board scores no better"])
            if not why and check:
                b0, b1 = check(board), check(cand)
                why = [f"the fan-out blocks {b1} pin(s), {b0} before"] if b1 > b0 else []
            if not why and refuse:
                why = [w for w in [refuse(board, cand)] if w]
            if not why:
                shutil.copyfile(cand, board)
                if taken is not None:
                    taken.update(mv)
                if start in neat and log:
                    log("fastplace: " + neatness(neat[start]))
                return dict(rec, status="placed", after=as_written, start=start, moved=len(mv), flipped=sorted(r for r, m in mv.items() if m[3]),
                            **({"neat": neat[start]} if start in neat else {}))
            rec["judged"][[j["start"] for j in rec["judged"]].index(start)]["refused"] = why
        first = rec["judged"][0] if tried else {"refused": ["no part moved"]}
        return dict(rec, why="; ".join(first["refused"][:4]))


def stage_step(board, cons, spec=None, fixed=None, check=None, refuse=None, project=None):
    """The hook of the placement stages: nothing without `[flow.fastplace] enable`.  Never fails the stage: on an error the board stays as it
    was.  -> the record (also written to <board>.fastplace.json) or None."""
    if not config(cons).get("enable"):
        return None
    t0 = time.time()
    try:
        say = lambda m: print("  " + m, flush=True)                                               # noqa: E731
        if config(cons).get("tournament"):
            from . import placejudge as TN
            rec = TN.run(board, cons, spec, fixed, check, refuse, log=say, project=project)
        else:
            rec = place(board, cons, spec, fixed, check, refuse, log=say, project=project)
    except Exception as e:                                             # noqa: BLE001 - an optional step never loses a placement
        rec = {"status": "failed", "why": f"{type(e).__name__}: {str(e)[:200]}", "moved": 0}
    rec["total_s"] = round(time.time() - t0, 1)
    a, b = rec.get("before"), rec.get("after")
    if rec["status"] == "placed":
        rec["line"] = (f"fastplace: PLAN_SCORE {a['score']:.1f} -> {b['score']:.1f}, wire {a['hpwl_mm']:g} -> {b['hpwl_mm']:g} mm, {rec['moved']} part(s) moved, "
                       f"{len(rec['flipped'])} to the other side, start {rec['start']}, {rec['total_s']:g} s")
    else:
        rec["line"] = f"fastplace: {rec['status']} ({rec['why']}); " + ("nothing else was moved" if rec.get("seated") else "the placement is unchanged") + f", {rec['total_s']:g} s"
    if rec.get("seated"):
        rec["line"] += "; moved back to the [lock.at] row first: " + ", ".join(b["ref"] for b in rec["seated"])
    if rec.get("tournament"):
        rec["line"] += "; " + rec["tournament"]["line"]
    if rec.get("smallest_mm"):
        rec["line"] += "; the parts also fit in {:g} x {:g} mm (outline not changed)".format(*rec["smallest_mm"])
    if rec.get("repeatable") is False:
        rec["line"] += f"; the time cap cut {rec.get('cut_short') or 'the search'} short: this result cannot be repeated"
    with open(os.path.splitext(board)[0] + ".fastplace.json", "w") as fh:
        json.dump(rec, fh, indent=1, default=str)
    print(rec["line"], flush=True)
    return rec
