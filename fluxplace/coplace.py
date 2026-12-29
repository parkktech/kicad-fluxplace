"""coplace: parts and copper of a window of a board in one engine (native/coplace.rs), so that routing may move a part.

  run(board, out, cons, nets=[...], box=(x0, y0, x1, y1))     cure the faults of `nets` inside the box
  steps = 0                                                   copper only: no part is moved (looppieces.lay_through)

The engine gets the window as it is: every signal layer, the outline, all pads as they are drawn, the copper that is there.  It may
take out and lay again only unlocked copper that lies wholly inside the box, piece by piece.  What stays as it is, and why, is in
the report: `kept` {net: why} (pairs, nets with filled areas, RF and hard-locked nets, nets that want a ground via beside each via),
`still` {part: why} (held, too many pads, drilled, on copper it shares).  A part on a net with a filled area takes its own feed to
the area (track and via) along, or gets a new one; a pin of such a net that lost its area is joined to it again.  The areas are filled
again after the write.

A move is legal for the engine when it keeps: outline, courtyards, keep-outs and every rectangle the placement model forbids the
part (legalise._Model.forbidden_named), hard near and away distances of `[intent]`, hard support limits, DRIFT_MM from where the
part stood when the run started.  Afterwards the gates themselves judge the moved board (`guard`: intent.check, legality.issue_set):
a rule newly broken there, and the parts that broke it stay and the window is solved again; nothing illegal is written.

Refused by name, nothing written: custom rules autoroute cannot keep, more than one outline, a part name used twice for a part that
would have to move, nets asked for that must stay.
"""
import collections
import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile

from . import autoroute as AR, scoperoute as SR

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "coplace.rs")
DRIFT_MM = 2.0              # no part ends further than this from where it stood when the run started
MOVE_PADS = 8               # a part with more pads than this is not moved: too many nets hang on it
FEED_PIECES = 12            # so much copper of an area net goes with a part at most
REACH_MM = 5.0              # what lies this near to the box is an obstacle or a neighbour (`reach` in coplace.rs)
STEP_MM = 0.1               # the unit of the shifts that are tried
FINE_MM, FINE_AREA = 0.05, 400.0    # grid, and the box up to which (mm2) it is used; a larger box gets the grid of the whole-board engine
GUARD_TRIES = 3             # windows solved again without the parts whose move a gate refused
KEYS = ("open", "clash", "short", "soft", "moved", "tried", "kept", "pops", "cells", "time")


def binary(cache=None):
    """Path of the compiled engine, built when the source changed; None without a Rust compiler."""
    rc = shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)
    if not rc:
        return None
    with open(SRC, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, f"coplace-{key}-{AR._cpu()}")
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=d) as own:                # as in autoroute.binary: two first builds do not meet
            tmp = os.path.join(own, "coplace")
            r = subprocess.run([rc, "--edition", "2021", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort", "-o", tmp, SRC], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("coplace.rs does not compile: " + r.stderr[-2000:])
            os.replace(tmp, exe)
    return exe


def _ring(c, mm):
    return [(mm(c.CPoint(i).x), mm(c.CPoint(i).y)) for i in range(c.PointCount())]


def _rect(r):
    return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]


def _grown(r, m):
    return r[0] - m, r[1] - m, r[2] + m, r[3] + m


def _court(f, pcbnew):
    """(outline points, sides) of a part: its courtyard, both together where it has two, the box of its pads where it has none."""
    f.BuildCourtyardCaches()
    mm, both = pcbnew.ToMM, [f.GetCourtyard(k) for k in (pcbnew.F_CrtYd, pcbnew.B_CrtYd)]
    have = [c for c in both if c.OutlineCount()]
    side = 2 if f.GetLayer() == pcbnew.B_Cu else 1
    if any(p.HasHole() for p in f.Pads()):
        side = 3
    if not have:
        bb = f.GetBoundingBox(False, False)
        for p in f.Pads():
            bb.Merge(p.GetBoundingBox())
        return _rect([mm(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())]), side
    side |= sum(1 << k for k, c in enumerate(both) if c.OutlineCount())
    if len(have) == 1 and have[0].OutlineCount() == 1:
        return _ring(have[0].Outline(0), mm), side
    b = [c.BBox() for c in have]
    return _rect((min(mm(v.GetLeft()) for v in b), min(mm(v.GetTop()) for v in b), max(mm(v.GetRight()) for v in b), max(mm(v.GetBottom()) for v in b))), side


class Scene:
    """What a board says once: the engine's rows for its pads, areas and rules (autoroute.export of the board without copper), its
    copper by net, what has to stay and why, the distances that hold.  The board itself is only read."""

    def __init__(self, board, cons, work, spec=None, held=(), origins=None, rules=None, B=None):
        import pcbnew
        from . import gaps as GP, power as PW, routediag as RD
        self.path, self.cons, self.spec, self.rules = board, cons or {}, spec, rules or {}
        self.b, self.B, self.refuse = pcbnew.LoadBoard(board), B or RD.load(board), None
        self.origins, self.pcb, self.ids = origins or {}, pcbnew, list(self.b.GetEnabledLayers().CuStack())
        tmp, txt = os.path.join(work, "coplace-bare.kicad_pcb"), os.path.join(work, "coplace-bare.txt")
        bare = pcbnew.LoadBoard(board)
        for t in list(bare.GetTracks()) + [z for z in bare.Zones() if not z.GetIsRuleArea()]:
            bare.Delete(t)
        GP._sidecars(board, tmp)
        bare.Save(tmp)
        r = AR.export(tmp, txt, self.cons)
        if r.get("refuse"):
            self.refuse = r["refuse"]
            return
        with open(txt) as f:
            self.rows = [ln.split(" ") for ln in f.read().splitlines()]
        self.word = r["word"]
        self.rule = [float(v) for v in next(w for w in self.rows if w[0] == "RULE")[1:]]
        self.tracks = collections.defaultdict(list)
        for i, t in enumerate(self.b.GetTracks()):
            self.tracks[t.GetNetname()].append((i, t))
        self.net = {w[1]: dict(kind=w[2], w=float(w[3]), cl=float(w[4]), mate=w[6], ret=float(w[8]), vd=float(w[9]) if len(w) > 9 and float(w[9]) else self.rule[1],
                               vh=float(w[10]) if len(w) > 10 and float(w[10]) else self.rule[2], rf=len(w) > 11) for w in self.rows if w[0] == "NET"}
        self.pours = {z.GetNetname() for z in self.b.Zones() if not z.GetIsRuleArea() and not z.IsTeardropArea() and z.GetNetname()}
        drops = {z.GetNetname() for z in self.b.Zones() if z.IsTeardropArea()}
        rails = {n: PW.rail(self.cons, n, layers=len(self.ids)) or {} for n in self.cons.get("power") or {}}
        self.kept, self.want = {}, {}
        for n, w in self.word.items():
            t = self.net.get(w)
            why = ("has a filled area" if n in self.pours else "has teardrops" if n in drops else "hard-locked" if n in r["hard_laid"] else
                   "has no pad" if t is None else "is an RF net" if t["rf"] else "is one of a pair" if t["mate"] != "-" else
                   "wants a ground via beside each via" if t["ret"] else None)
            if why:
                self.kept[n] = why
            elif (rails.get(n) or {}).get("track_mm"):
                self.want[n] = rails[n]["track_mm"]
        for n in self.pours:                                           # a new feed is as wide as the feeds the net has
            wide = collections.Counter(round(self.pcb.ToMM(t.GetWidth()), 4) for _, t in self.tracks[n] if t.Type() == pcbnew.PCB_TRACE_T)
            self.want[n] = max(wide, key=lambda w: (wide[w], w), default=0.0)
        self.want.update(self.rules.get("widths") or {})
        self.b.BuildConnectivity()
        self.open = self.b.GetConnectivity().GetUnconnectedCount(False)
        self.parts = {f.GetReference(): f for f in self.b.GetFootprints()}
        self.twice = {r for r, k in collections.Counter(f.GetReference() for f in self.b.GetFootprints()).items() if k > 1}
        self.held = set(held) | set(self.rules.get("fixed") or ())
        self.limits = _limits(self.B, self.cons, spec, self.rules)
        self.model = None
        self.over = self._overrides()

    def again(self, board):
        """The scene of `board`, which differs from this one in tracks and vias only: just these are read again."""
        import copy
        new = copy.copy(self)
        new.path, new.b, new.open = board, self.pcb.LoadBoard(board), None
        new.tracks, new.parts = collections.defaultdict(list), {f.GetReference(): f for f in new.b.GetFootprints()}
        for i, t in enumerate(new.b.GetTracks()):
            new.tracks[t.GetNetname()].append((i, t))
        return new

    def _overrides(self):
        """{(part, pad, x, y): clearance} of the pads that ask for more than their net."""
        mm, out = self.pcb.ToMM, {}
        for f in self.b.GetFootprints():
            for p in f.Pads():
                if p.GetAttribute() == self.pcb.PAD_ATTRIB_NPTH:
                    continue
                own = mm(p.GetOwnClearance(self.ids[0] if p.IsOnLayer(self.ids[0]) else self.ids[-1]))
                out[f.GetReference().replace(" ", "_") or "?", (p.GetNumber() or "_").replace(" ", "_"), f"{mm(p.GetPosition().x):.4f}", f"{mm(p.GetPosition().y):.4f}"] = own
        return out

    def placing(self):
        """The placement model (legalise._Model): the rectangles it keeps a part out of, its distance from courtyard to outline."""
        from . import legality as LGL
        if self.model is None:
            self.model = LGL.Legal(self.B, self.cons, self.held).M
        return self.model


def _limits(B, cons, spec, rules):
    """The hard distances as the engine reads them: links [(limit, [[((ref, x, y), (ref, x, y)), ...], ...])], aways [(a, b, mm)]."""
    from . import clusters as CL, intent as IT
    P, links, aways = B["parts"], [], []
    end = lambda r, q: (r, q["x"], q["y"])                                                         # noqa: E731
    it = IT.items(B, cons)
    nets = IT._signal_nets(B)
    for n in [n for n in it["near"] if n["hard"]]:
        for pairs in ([list(zip(n["chain"], n["chain"][1:]))] if n.get("chain") else [[(r, n["to"])] for r in n["refs"]]):
            steps = []
            for a, b in pairs:
                both = IT.common_nets(P[a]["pads"], P[b]["pads"], nets)
                steps.append([(end(a, p), end(b, q)) for p in P[a]["pads"] for q in P[b]["pads"]
                              if not p.get("np") and not q.get("np") and (not both or (p["net"] == q["net"] and p["net"] in both))])
            if steps and all(steps):
                links.append((n["max"], steps))
    graded = {"decap": it["support"]["decap_hard"], "other": it["support"]["hard"]}
    clusters, _ = CL.build(B, cons, spec)
    hard = {f["ref"] for f in CL.graded_supports(clusters, it["support"]["waive"], IT.near_refs(it)) if graded[f["kind"]]}
    for c in clusters:
        for s in [s for s in c["supports"] if s["ref"] in hard]:
            a = next(q for q in P[s["ref"]]["pads"] if q["num"] == s["via"])
            b = next(q for q in P[c["ic"]]["pads"] if q["num"] == s["pad"])
            now = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            links.append((now + max(0.0, s["limit"] - s["dist"]), [[(end(s["ref"], a), end(c["ic"], b))]]))
    for a in [a for a in it["away"] if a["hard"]]:
        aways += [(x, y, a["min"]) for x in a["a"] for y in a["b"] if x != y]
    for a, b, d in rules.get("near") or []:
        links.append((d, [[((a, *P[a]["pos"][:2]), (b, *P[b]["pos"][:2]))]]))
    return links, aways + [tuple(a) for a in rules.get("away") or []]


def _feed(sc, f, box):
    """The copper that has to go along with part `f`: what hangs on its pads on nets whose copper stays, and on nothing else.
    -> ([index of the track or via], None) or ([], why the part has to stay)."""
    pcb, take = sc.pcb, {}
    for net in sorted({p.GetNetname() for p in f.Pads()}):
        mine = [p for p in f.Pads() if p.GetNetname() == net]
        pieces = [(i, t) for i, t in sc.tracks.get(net, ()) if net]
        on = lambda t, p: any(p.HitTest(q) for q in SR._ends(t)) and any(p.IsOnLayer(k) and t.IsOnLayer(k) for k in sc.ids)     # noqa: E731
        first = [(i, t) for i, t in pieces if any(on(t, p) for p in mine)]
        if any(t.IsLocked() for _, t in first):
            return [], f"locked copper of {net} on its pad"
        if net not in sc.kept:
            continue                                                   # free copper: the engine lays it again
        if first and net not in sc.pours:
            return [], f"{net} on its pad {sc.kept[net]}"
        got, todo = dict(first), [t for _, t in first]
        while todo and len(got) <= FEED_PIECES:
            t = todo.pop()
            more = [(i, o) for i, o in pieces if i not in got and _meet(t, o, sc.ids)]
            got.update(more)
            todo += [o for _, o in more]
        if len(got) > FEED_PIECES:
            return [], f"its copper of {net} goes on to other parts"
        others = [p for g in sc.b.GetFootprints() for p in g.Pads() if p.GetNetname() == net and (g.GetReference() != f.GetReference())]
        for t in got.values():
            if t.IsLocked() or t.Type() == pcb.PCB_ARC_T or not _through(t, pcb):
                return [], f"its copper of {net} is locked, an arc or a blind via"
            if any(on(t, p) for p in others):
                return [], f"it shares its copper of {net} with another part"
            if not SR.within(_grown(box, REACH_MM - 1), SR._pts(t)):
                return [], f"its copper of {net} leaves the window"
        take.update(got)
    return sorted(take), None


def _through(t, pcb):
    return t.Type() != pcb.PCB_VIA_T or t.GetViaType() == pcb.VIATYPE_THROUGH


def _meet(a, b, ids):
    if not a.GetBoundingBox().Intersects(b.GetBoundingBox()) or not any(a.IsOnLayer(k) and b.IsOnLayer(k) for k in ids):
        return False
    return any(b.HitTest(p) for p in SR._ends(a)) or any(a.HitTest(p) for p in SR._ends(b))


def _stays(sc, f, box, wide):
    """Why part `f` is not moved in this window, or None."""
    ref, mm = f.GetReference(), sc.pcb.ToMM
    if f.IsLocked():
        return "locked"
    if ref in sc.held:
        return "held by the constraints"
    if ref in sc.twice or not ref:
        return "its name stands for more than one part"
    if f.GetPadCount() > MOVE_PADS:
        return f"{f.GetPadCount()} pads"
    if any(p.HasHole() for p in f.Pads()):
        return "drilled pads"
    if not list(f.Pads()):
        return "no pads"
    if any(d.IsOnLayer(k) for d in f.GraphicalItems() for k in sc.ids) or len(f.Zones()):
        return "copper or areas of its own beside its pads"
    if ref in wide:
        return "its mask windows are wider than its clearance"
    bb = f.GetBoundingBox(False, False)
    if not SR.within(box, [(mm(bb.GetLeft()), mm(bb.GetTop())), (mm(bb.GetRight()), mm(bb.GetBottom()))]):
        return "not wholly in the window"
    return None


def _w(name):
    return name.replace(" ", "_") or "?"


def _windows(sc):
    """The mask windows of the rows, each with the pad it belongs to: {part name in the rows} of the parts that have one, and the
    MASK records.  A drawn window takes the net of the one net whose pads lie under it."""
    pads = [(w[1], w[3], int(w[4]), SR._rowbox(w, 9), w) for w in sc.rows if w[0] == "PAD" and w[1][:1] != "@"]
    parts, out = set(), []
    for w in [w for w in sc.rows if w[0] == "OPEN"]:
        bb, mask = SR._rowbox(w, 3), int(w[2])
        under = [p for p in pads if p[2] & mask and not SR._apart(p[3], bb)]
        parts |= {p[0] for p in under}
        nets = {p[1] for p in under}
        net = w[1] if w[1] != "*" else next(iter(nets)) if len(nets) == 1 else "-"
        out.append((bb, f"MASK {net} {mask} " + " ".join(w[3:])))
    return parts, out


def window(sc, box, nets, want=None, still=(), steps=True, grid=None, hold=(), leave=()):
    """The engine's input for a box of the scene. -> {"text", "still": {part: why}, "names": {word: net}} or {"refuse": why}.
    `hold`: nets whose copper stays here.  `leave`: groups of pins that only have to reach the layer `to`, wherever that is, each
    {"word", "net", "pads": {(part, pin, x, y) as in the rows}, "items": {track number}, "to": layer number}; such a group is a net of
    its own for the engine."""
    pcb, mm, rules = sc.pcb, sc.pcb.ToMM, sc.rules
    ask = [n for n in nets if n in sc.word and (n not in sc.kept or n in sc.pours)]
    if not ask and not leave:
        return {"refuse": "; ".join(f"{n} {sc.kept.get(n, 'is not on the board')}" for n in nets) or "no net to cure"}
    f4 = lambda *v: " ".join(f"{x:.4f}" for x in v)                                                # noqa: E731
    out_box, want = _grown(box, REACH_MM), dict(sc.want, **(want or {}))
    word = lambda n: sc.word[n] if n else "-"                                                      # noqa: E731
    wide, masks = _windows(sc)
    _, _, hc, hh, edge = sc.rule[1:6]
    grid = grid or rules.get("grid") or (FINE_MM if (box[2] - box[0]) * (box[3] - box[1]) <= FINE_AREA else sc.rule[0])
    signal = {w[1] for w in sc.rows if w[0] == "LAYER" and w[2] == "S"}
    top = [f"RULE {grid} {f4(hc, hh, edge, rules.get('margin', sc.placing().em if steps else 0.0), rules.get('part_gap', 0.0), rules.get('step', STEP_MM), rules.get('drift', DRIFT_MM))}",
           "WINDOW " + f4(*box)]
    top += [f"LAYER {w[1]} {int(w[1] in signal)}" for w in sc.rows if w[0] == "LAYER"]
    top += ["LOOP " + " ".join(w[1:]) for w in sc.rows if w[0] == "LOOP"]
    body, used, stay, feed, idx = [], set(sc.word[n] for n in ask), {}, {}, {}
    refs = {}                                                          # name in the rows -> reference of every part in reach
    for ref, f in sorted(sc.parts.items()):
        bb = f.GetBoundingBox(False, False)
        if ref and ref not in sc.twice and not SR._apart([mm(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())], out_box):
            refs[_w(ref)] = ref
    group = {r: k + 1 for k, g in enumerate(rules.get("groups") or []) for r in g}
    part_rows, keeps = [], []
    for w, ref in sorted(refs.items()):
        f = sc.parts[ref]
        why = "copper only" if not steps else "its move was refused by a gate" if ref in still else _stays(sc, f, box, wide)
        if why is None:
            feed[w], why = _feed(sc, f, box)
        if why:
            stay[ref] = why
        at = (mm(f.GetPosition().x), mm(f.GetPosition().y))
        court, side = _court(f, pcb)
        like = _w(str(f.GetFPIDAsString()))
        part_rows.append(f"PART {w} {like} {f4(*at)} {f4(*sc.origins.get(ref, at))} {int(f.GetLayer() == pcb.B_Cu)} {int(bool(why))} {int(ref in (rules.get('can_flip') or ()))} "
                         f"{group.get(ref, 0)} {side} {AR._poly(court)}")
        if not why:
            keeps += [f"KEEP {w} 3 {AR._poly(_rect(r))}" for _, r in sc.placing().forbidden_named(ref)]
    # a net that may be laid again brings all its copper, however far: what is joined out there is joined
    near = lambda bb: not SR._apart(bb, out_box)                                                   # noqa: E731
    def lies(t):
        bb = t.GetBoundingBox()
        return near([mm(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())])
    pin_as, copper_as = {q: g["word"] for g in leave for q in g["pads"]}, {i: g["word"] for g in leave for i in g["items"]}
    inside = {n for n, ts in sc.tracks.items() if n and n not in sc.kept and n not in hold and any(SR.within(box, SR._pts(t)) for _, t in ts)}
    whole = {sc.word[n] for n in inside | set(ask)}
    whole |= {w[3] for w in sc.rows if w[0] == "PAD" and w[1] in refs and refs[w[1]] not in stay and w[3] != "-"}
    whole -= {sc.word[n] for n in set(sc.kept) | set(hold) if n in sc.word}
    none = max([mm(sc.b.GetDesignSettings().m_NetSettings.GetDefaultNetclass().GetClearance()), mm(sc.b.GetDesignSettings().m_MinClearance)])
    for w in sc.rows:
        if w[0] == "PAD" and (w[3] in whole or near(SR._rowbox(w, 9))):
            owner = w[1] if w[1] in refs else "-"
            n = 2 * int(w[9])
            cl = 0.0 if w[4] == "0" else max(sc.over.get((w[1], w[2], w[7], w[8]), 0.0), sc.net[w[3]]["cl"] if w[3] in sc.net else none)
            body.append(f"PAD {owner} {w[2]} {pin_as.get((w[1], w[2], w[7], w[8]), w[3])} {w[4]} {w[5]} {cl:.4f} {w[7]} {w[8]} {int(w[1][:1] != '@' and w[4] != '0')} {' '.join(w[9:10 + n])}")
            used.add(w[3])
        elif w[0] == "AREA" and near(SR._rowbox(w, 4)):
            body.append(" ".join(w))
        elif w[0] == "NOHOLE" and near(SR._rowbox(w, 1)):
            body.append("BAR " + " ".join(w[1:]))
    body += [row for bb, row in masks if near(bb)]
    goes = {i: w for w, ids in feed.items() if refs[w] not in stay for i in ids}
    for net, ts in sorted(sc.tracks.items()):
        for i, t in ts:
            if not (net and sc.word[net] in whole) and not lies(t):
                continue
            through, arc = _through(t, pcb), t.Type() == pcb.PCB_ARC_T
            loose = bool(net) and net not in sc.kept and net not in hold and not t.IsLocked() and through and not arc and SR.within(box, SR._pts(t))
            cl, own, name = sc.net.get(word(net), {}).get("cl", none), goes.get(i, "-"), copper_as.get(i, word(net))
            used.add(word(net))
            idx[i] = SR._key(t)
            if arc or not through:
                body.append(_odd(t, name, cl, sc))
            elif t.Type() == pcb.PCB_VIA_T:
                body.append(f"VIA {i} {own} {name} {f4(mm(t.GetWidth(sc.ids[0])), mm(t.GetDrillValue()), cl)} {int(loose)} {f4(*SR._pts(t)[0])}")
            else:
                (a, c), k = SR._pts(t), sc.ids.index(t.GetLayer())
                body.append(f"SEG {i} {own} {name} {1 << k} {f4(mm(t.GetWidth()), cl)} {int(loose)} {f4(*a, *c)}")
    for z in list(sc.b.Zones()) + [z for f in sc.b.GetFootprints() for z in f.Zones()]:
        if z.GetIsRuleArea() and (z.GetDoNotAllowFootprints() or z.GetDoNotAllowPads()):
            side = sum(1 << k for k, i in enumerate((sc.ids[0], sc.ids[-1])) if z.IsOnLayer(i))
            keeps += [f"KEEP - {side} " + AR._poly(_ring(z.Outline().Outline(k), mm)) for k in range(z.Outline().OutlineCount()) if side]
    keeps += [f"KEEP - {s} {AR._poly(_rect(q))}" for s, _, q in rules.get("keep") or []]
    keeps += [f"ROOM {_w(r)} {f4(*q)}" for r, q in sorted((rules.get("rooms") or {}).items()) if _w(r) in refs]
    names = {sc.word[n]: n for n in sc.word}
    net_rows = []
    for w in sorted(used - {"-"}):
        n = sc.net.get(w) or dict(w=0.1, cl=none, vd=sc.rule[1], vh=sc.rule[2])
        net_rows.append(f"NET {w} {f4(n['w'], max(n['w'], want.get(names[w], 0)), n['cl'], n['vd'], n['vh'])} {int(w in whole)}")
    for g in leave:
        n = sc.net[sc.word[g["net"]]]
        net_rows.append(f"NET {g['word']} {f4(n['w'], n['w'], n['cl'], n['vd'], n['vh'])} 0")
        names[g["word"]] = g["net"]
    asks = _fills(sc, used, out_box) + [f"FILL {g['word']} {1 << g['to']} 1 {AR._poly(_rect(out_box))}" for g in leave]
    asks += [f"ASK {sc.word[n]}" for n in ask] + [f"ASK {g['word']}" for g in leave]
    text = top + net_rows + asks + part_rows + body + keeps + _limit_rows(sc, refs, f4)
    return {"text": "\n".join(text) + "\n", "still": stay, "names": names, "refs": refs, "idx": idx}


def _fills(sc, used, box):
    """FILL records: where the areas of the nets in reach are filled, cut to the box (the rest is out of reach).  A new feed ends in a
    plane when the net has one: an area between tracks may fall into islands when it is filled again."""
    mm, out = sc.pcb.ToMM, []
    signal = {w[1] for w in sc.rows if w[0] == "LAYER" and w[2] == "S"}
    plane = {z.GetNetname() for z in sc.b.Zones() if not z.GetIsRuleArea() for i in sc.ids if z.IsOnLayer(i) and sc.b.GetLayerName(i) not in signal}
    for z in sc.b.Zones():
        if z.GetIsRuleArea() or z.IsTeardropArea() or sc.word.get(z.GetNetname()) not in used:
            continue
        for k, i in enumerate(sc.ids):
            if not z.IsOnLayer(i) or not z.HasFilledPolysForLayer(i):
                continue
            ps = sc.pcb.SHAPE_POLY_SET(z.GetFilledPolysList(i))
            ps.Fracture()
            for o in range(ps.OutlineCount()):
                pts = SR.clip(_ring(ps.Outline(o), mm), box)
                if len(pts) > 2:
                    out.append(f"FILL {sc.word[z.GetNetname()]} {1 << k} {int(sc.b.GetLayerName(i) not in signal or z.GetNetname() not in plane)} {AR._poly(pts)}")
    return out


def _odd(t, net, cl, sc):
    """An arc or a via that does not go through: copper that stays, with its true outline."""
    pcb, mm = sc.pcb, sc.pcb.ToMM
    via, ps = t.Type() == pcb.PCB_VIA_T, pcb.SHAPE_POLY_SET()
    on = [k for k, i in enumerate(sc.ids) if t.IsOnLayer(i)]
    t.TransformShapeToPolygon(ps, sc.ids[on[0]], 0, pcb.FromMM(AR.LOCK_ERR), pcb.ERROR_OUTSIDE)
    c = t.GetPosition() if via else t.GetCenter()
    return f"PAD - _ {net} {sum(1 << k for k in on)} {mm(t.GetDrillValue()) if via else 0:.4f} {cl:.4f} {mm(c.x):.4f} {mm(c.y):.4f} 0 " + AR._poly(_ring(ps.Outline(0), mm))


def _limit_rows(sc, refs, f4):
    """LINK and AWAY records of the hard distances that name a part in reach."""
    by, out = {r: w for w, r in refs.items()}, []
    links, aways = sc.limits
    for limit, steps in links:
        if any(e[0] in by for s in steps for pair in s for e in pair):
            end = lambda e: f"{by.get(e[0], '-')} {f4(e[1], e[2])}"                                # noqa: E731
            out.append(f"LINK {limit:.4f} {len(steps)} " + " ".join(f"{len(s)} " + " ".join(f"{end(a)} {end(b)}" for a, b in s) for s in steps))
    for a, b, d in aways:
        if a in by or b in by:
            out.append(f"AWAY {by.get(a, '-')} {by.get(b, '-')} {d:.4f} {f4(*sc.B['parts'][a]['court'])} {f4(*sc.B['parts'][b]['court'])}")
    return out


def _numbers(row):
    w = row.split()
    return {k: float(w[w.index(k) + 1]) for k in KEYS if k in w} | ({"cut": w[w.index("cut") + 1]} if "cut" in w else {})


def solve(txt, sol, steps=300, pops=60_000_000, secs=60, seed=1, check=False, log=None):
    """Run the engine. -> its report, or {"skipped": why} without a compiler.  `steps` 0 keeps every part where it is."""
    exe = binary()
    if not exe:
        return {"skipped": "no Rust compiler"}
    r = subprocess.run([exe, txt, sol, f"steps={steps}", f"pops={pops}", f"secs={secs}", f"seed={seed}", f"check={int(check)}"],
                       capture_output=True, text=True, preexec_fn=lambda: os.nice(10))
    if log:
        with open(log, "w") as f:
            f.write(r.stdout + r.stderr)
    if r.returncode:
        raise RuntimeError("coplace failed: " + (r.stderr or r.stdout)[-600:])
    rep = {"moved": [], "nets": {}, "log": r.stdout}
    for row in r.stdout.splitlines():
        head, _, rest = row.partition(" ")
        if head in ("start", "result"):
            rep[head] = _numbers(rest)
        elif head == "moved":
            way, _, why = rest.partition(": ")
            name, _, way = way.partition(" from ")
            rep["moved"].append({"part": name, "from": way.split(" to ")[0], "to": way.split(" to ")[1], "why": why})
        elif head == "net":
            m = re.match(r"(\S+) open (\d+) -> (\d+) clash (\d+) -> (\d+) short (\d+) -> (\d+)", rest)
            rep["nets"][m.group(1)] = {k: (int(m.group(i)), int(m.group(i + 1))) for k, i in (("open", 2), ("clash", 4), ("short", 6))}
    return rep


def _pins(f, mm):
    return sorted((_w(p.GetNumber() or "_"), mm(p.GetPosition().x), mm(p.GetPosition().y)) for p in f.Pads() if p.GetLayerSet().CuStack())


def _pose(f, row, want, pcbnew):
    """Bring the footprint to the engine's pose: mirrored first, then quarter turns, then set down.  The pins say whether it is right."""
    x, y, turn, flip = float(row[2]), float(row[3]), int(row[4]), row[6] == "1"
    base = f.GetPosition(), f.GetOrientation(), f.IsFlipped()
    for sign in (-1, 1):
        f.SetPosition(base[0])
        if f.IsFlipped() != base[2]:
            f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
        f.SetOrientation(base[1])
        if flip:
            f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
        f.Rotate(f.GetPosition(), pcbnew.EDA_ANGLE(sign * 90.0 * turn, pcbnew.DEGREES_T))
        f.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
        have = _pins(f, pcbnew.ToMM)
        if all(any(p[0] == q[0] and abs(p[1] - q[1]) < 1.5e-3 and abs(p[2] - q[2]) < 1.5e-3 for q in want) for p in have) and len(have) == len(want):
            return True
    return False


def apply(board, sol, out, win, fill=True):
    """`board` with what the engine changed -> `out`: copper gone, parts and their feeds at their new places, new copper, the
    areas filled again (`fill` False: left as they are)."""
    import pcbnew
    from . import gaps as GP
    V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))             # noqa: E731
    b, names = pcbnew.LoadBoard(board), win["names"]
    parts = {f.GetReference(): f for f in b.GetFootprints()}
    with open(sol) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    have = collections.defaultdict(list)
    for t in b.GetTracks():
        have[SR._key(t)].append(t)
    piece = lambda i: have[win["idx"][int(i)]].pop()                                               # noqa: E731
    gone = [piece(w[1]) for w in rows if w[0] == "GONE"]
    along = [(piece(w[1]), w) for w in rows if w[0] == "ALONG"]
    for t in gone:
        b.Delete(t)
    for t, w in along:
        if len(w) == 4:
            t.SetPosition(V(w[2], w[3]))
        else:
            t.SetStart(V(w[2], w[3]))
            t.SetEnd(V(w[4], w[5]))
    n = {"parts": 0, "gone": len(gone), "tracks": 0, "vias": 0}
    for w in rows:
        if w[0] == "PART":
            f = parts[win["refs"][w[1]]]
            want = [(q[2], float(q[3]), float(q[4])) for q in rows if q[0] == "PIN" and q[1] == w[1]]
            if not _pose(f, w, want, pcbnew):
                raise RuntimeError(f"{w[1]}: the pads do not come to lie where the engine has them")
            n["parts"] += 1
        elif w[0] == "SEG":
            b.Add(SR._track(b, {"kind": "seg", "net": names[w[1]], "layer": w[2], "pts": [(float(w[3]), float(w[4])), (float(w[5]), float(w[6]))], "w": float(w[7])}))
            n["tracks"] += 1
        elif w[0] == "VIA":
            b.Add(SR._track(b, {"kind": "via", "net": names[w[1]], "pts": [(float(w[2]), float(w[3]))], "d": float(w[4]), "drill": float(w[5])}))
            n["vias"] += 1
    if fill and len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.BuildConnectivity()
    n["open"] = b.GetConnectivity().GetUnconnectedCount(False)
    GP._sidecars(board, out)
    b.Save(out)
    return n


def guard(sc, out, moved):
    """The gates of the placement on the moved board: what is broken there and was not on the scene's board, or is broken further.
    -> [(text, parts named)]."""
    from . import intent as IT, legality as LGL, routediag as RD
    B, bad = RD.load(out), []
    rows = lambda X: {(r["kind"], r["name"].split(" (")[0]): r for r in IT.check(X, sc.cons, sc.spec) if r["hard"] and r["met"] is False}       # noqa: E731
    was = rows(sc.B)
    for k, r in rows(B).items():
        old = was.get(k)
        worse = old is None or (isinstance(r["value"], (int, float)) and isinstance(old["value"], (int, float)) and isinstance(r["limit"], (int, float))
                                and abs(r["value"] - r["limit"]) > abs(old["value"] - old["limit"]) + 0.005)
        if worse:
            bad.append((f"{r['kind']} {r['name']}", set(r["refs"]) & moved))
    for s in sorted(LGL.issue_set(B, sc.cons, sc.held) - LGL.issue_set(sc.B, sc.cons, sc.held)):
        hit = LGL._refs_in([s], B["parts"]) & moved
        if hit:
            bad.append((s, hit))
    return bad


def cure(sc, out, box, nets, work, want=None, grid=None, **budget):
    """One window of a scene. -> the record: "status" "cured" (written to `out`: a fault fell, none is new) | "nothing" | "refused"
    (with "why") | "skipped"; "moved", "start" and "result" of the engine, "still", "kept", "written", "refused_moves"."""
    if sc.refuse:
        return {"status": "refused", "why": sc.refuse}
    steps, still, refused = budget.get("steps", 300), set(), []
    for k in range(GUARD_TRIES + 1):
        win = window(sc, box, nets, want, still, steps > 0 and k < GUARD_TRIES, grid)
        if win.get("refuse"):
            return {"status": "refused", "why": win["refuse"]}
        txt, sol = os.path.join(work, "coplace.txt"), os.path.join(work, "coplace.sol")
        with open(txt, "w") as f:
            f.write(win["text"])
        rep = solve(txt, sol, log=os.path.join(work, "coplace.log"), **budget)
        if "skipped" in rep:
            return dict(rep, status="skipped")
        rep.update(still=win["still"], kept={n: sc.kept[n] for n in nets if n in sc.kept}, refused_moves=refused, box=list(box))
        if not rep["result"]["kept"]:
            return dict(rep, status="nothing")
        rep["written"] = apply(sc.path, sol, out, win)
        moved = {win["refs"][m["part"]] for m in rep["moved"]}
        bad = guard(sc, out, moved) if moved else []
        joined = sum(n["open"][0] - n["open"][1] for n in rep["nets"].values())
        if rep["written"]["open"] > sc.open - joined:                  # the engine sees the areas as they were filled before
            bad.append(("a filled area no longer joins what it joined", set(moved)))
        if not bad:
            rep["changed"] = {"refs": sorted(moved), "nets": sorted(_touched(sol, win, sc) | {n for n in nets if n not in sc.kept}), "box": list(box)}
            return dict(rep, status="cured")
        os.remove(out)
        refused += [s for s, _ in bad]
        if not moved:
            break
        still |= set().union(*(r for _, r in bad)) or moved
    return dict(rep, status="nothing")


def _touched(sol, win, sc):
    """The nets whose copper or pads the engine changed."""
    with open(sol) as f:
        got = _touched_rows(f.read(), win)
        f.seek(0)
        for w in (ln.split() for ln in f):
            if w[0] == "PART":
                got |= {p.GetNetname() for p in sc.parts[win["refs"][w[1]]].Pads() if p.GetNetname()}
    return got


def _touched_rows(rows, win):
    """The nets whose copper these lines of a solution take out, take along or lay."""
    got, key = set(), {i: k[1] for i, k in win["idx"].items()}
    for w in (ln.split() for ln in rows.splitlines()):
        if w[0] in ("GONE", "ALONG"):
            got.add(key[int(w[1])])
        elif w[0] in ("SEG", "VIA"):
            got.add(win["names"][w[1]])
    return got


def run(board, out, cons=None, nets=None, box=None, rules=None, work=None, spec=None, held=(), origins=None, want=None, grid=None, **budget):
    """cure() on a board file.  Without `nets` every net that may be laid is asked about, without `box` the window is the board.
    `rules` (all optional, mm): grid, step, drift, part_gap, margin, widths {net: mm}, fixed [ref], can_flip [ref], groups [[ref]]
    (shifted as one), keep [[sides, 0, rect]], rooms {ref: rect}, near / away [[a, b, mm]] (origins, courtyards)."""
    work = work or os.path.dirname(os.path.abspath(out))
    sc = Scene(board, cons, work, spec, held, origins, rules)
    if sc.refuse:
        return {"status": "refused", "why": sc.refuse}
    if nets is None:
        count = collections.Counter(p.GetNetname() for f in sc.b.GetFootprints() for p in f.Pads())
        nets = [n for n in sorted(count) if n and count[n] > 1 and n not in sc.kept]
    if box is None:
        loops = [[float(v) for v in w[2:]] for w in sc.rows if w[0] == "LOOP"]
        box = min(loops[0][0::2]), min(loops[0][1::2]), max(loops[0][0::2]), max(loops[0][1::2])
    return cure(sc, out, box, nets, work, want, grid, **budget)
