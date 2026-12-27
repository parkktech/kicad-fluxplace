"""Fit pass on a routed board: the small things KiCad's check still finds after the router, cured on the copper itself.

KiCad's own report says what is wrong, the pass changes only that copper:
  length   a match group or pair member that is too short gets squared bumps on its straight pieces, as few and as tall as fit
  width    a track thinner than its net's width is widened as far as its neighbours allow; one that is still under the board's rule is
           moved aside by up to NUDGE with everything that joins it
  spokes   a pad with too few thermal spokes joins its copper area solid
  loose    dangling tracks and vias go (`tracefinish.clean`)
No route is searched: a track keeps its way.  A net that costs a new DRC item stays as it was (`tracefinish._guard_ok`)."""
import math
import re

CHAMFER = 0.1                    # mm, corner cut of a length bump
NUDGE = 0.05                     # mm, furthest a narrow track is moved to reach the board's own minimum
MANY_OPEN = 100              # open connections from which loose ends stay for the next run
OWN = 0.15                       # mm, copper to copper inside one net's bump
_NET = re.compile(r"\[([^\]]*)\]")


def wants(d):
    """What KiCad's report asks for -> {"length": {net: mm to add}, "width": {net: least mm}, "solid": [pad uuid]}"""
    length, width, solid = {}, {}, set()
    for v in d.get("violations") or []:
        t, items, text = v.get("type"), v.get("items") or [], str(v.get("description", ""))
        net = _NET.search(str(items[0].get("description", ""))) if items else None
        if t == "skew_out_of_range" and net:
            m = re.search(r"actual (-?[\d.]+) mm; target", text)
            if m and float(m[1]) < 0:
                length[net[1]] = max(length.get(net[1], 0.0), 0.05 - float(m[1]))
        elif t == "track_width" and net:
            m = re.search(r"min width ([\d.]+) mm", text)
            if m:
                width[net[1]] = max(width.get(net[1], 0.0), float(m[1]))
        elif t == "starved_thermal":
            solid |= {i["uuid"] for i in items if i.get("uuid") and re.match(r"(PTH )?pad ", str(i.get("description", "")), re.I)}
    return {"length": length, "width": width, "solid": sorted(solid)}


def _lay(o):
    return next(iter(o.layers))


class Fit:
    """The tracks of a board (hrgeom.Model) and their free room."""

    def __init__(self, M):
        from . import hrgeom as G, tracesmooth as TS
        self.M, self.G = M, G
        self.S = TS.Smooth(M, {o.net for o in M.obs if o.net})                 # all copper as it lies
        self.tr = {("o", i): o for i, o in enumerate(M.obs) if o.kind == "track" and o.net and not o.locked and not o.extra.get("arc")}
        self.new, self.gone = [], set()                                        # keys drawn, uuids replaced
        self.changed = set()                                                   # nets

    def swap(self, key, pieces):
        """replace a track by [(a, b, half width)] -> new keys"""
        o = self.tr.pop(key)
        self.S._drop(key)
        self.gone.add(o.id)
        self.changed.add(o.net)
        out = []
        for a, b, hw in pieces:
            k = ("f", len(self.new))
            t = self.G.Ob("track", o.net, o.layers, ("seg", a, b, hw), o.clr, o.clr_hole, id=o.id)
            self.new.append(k)
            self.tr[k] = t
            self.S._add(k, t)
            out.append(k)
        return out

    def room(self, o, a, b, hw=0.0):
        """widest half width a track of o's net can have from a to b"""
        return self.S.gap(o.net, _lay(o), 2 * hw, a, b, stop=False) + hw

    # -- length
    def lengthen(self, net, left):
        """-> mm still missing"""
        c, cut = CHAMFER, 4 * CHAMFER * (2 - math.sqrt(2))
        while left > 0.05:
            best = None
            for key, o in list(self.tr.items()):
                a, b, hw = o.g[1:4]
                L = math.dist(a, b)
                if o.net != net or L < 0.9:
                    continue
                ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
                pit = max(0.4, 4 * hw + 0.1)
                for i in range(int((L - 0.05 - c - pit - c - 0.05) / 0.1) + 1):
                    s = c + 0.05 + 0.1 * i
                    for side in (1, -1):
                        P = lambda x, y: (a[0] + ux * x - uy * y * side, a[1] + uy * x + ux * y * side)      # noqa: E731,B023
                        h = min(3.0, (left + cut) / 2)
                        while h > 0.2 and (best is None or 2 * h - cut > best[0] + 1e-9):
                            q = [P(s - c, 0), P(s, c), P(s, h - c), P(s + c, h), P(s + pit - c, h), P(s + pit, h - c), P(s + pit, c), P(s + pit + c, 0)]
                            if self._bump_ok(key, o, q):
                                best = (2 * h - cut, key, [a] + q + [b], hw)
                                break
                            h -= 0.1
            if best is None or best[0] <= 0.02:
                break
            g, key, line, hw = best
            self.swap(key, [(p, q, hw) for p, q in zip(line, line[1:]) if math.dist(p, q) > 1e-6])
            left -= g
        return left

    def _bump_ok(self, key, o, q):
        hw, lay = o.g[3], _lay(o)
        if any(self.S.gap(o.net, lay, 2 * hw, p, r) < 0.003 for p, r in zip(q, q[1:])):
            return False
        core = list(zip(q[1:], q[2:-1]))
        reach = hw + OWN
        xs, ys = [p[0] for p in q], [p[1] for p in q]
        for k in self.S.hash[lay].hits((min(xs) - reach, min(ys) - reach, max(xs) + reach, max(ys) + reach), "x"):
            x = self.S.ob[k]
            if k != key and x.net == o.net and x.kind in ("track", "pad", "via") and any(self.G.ob_gap(p, r, hw, x)[0] < OWN for p, r in core):
                return False
        return True

    # -- width
    def widen(self, target, least):
        """target: {net: mm}, least: {net: mm the board's rule asks for}"""
        for key, o in sorted(self.tr.items(), key=lambda kv: (-target.get(kv[1].net, 0), str(kv[0]))):
            if key not in self.tr:                                             # moved along with a neighbour
                continue
            a, b, hw = o.g[1:4]
            want = max(target.get(o.net, 0.0), least.get(o.net, 0.0)) / 2
            if hw >= want - 5e-5:
                continue
            got = math.floor(200 * min(want, self.room(o, a, b, hw) - 0.002) + 1e-6) / 200
            if got > hw + 0.002:
                key = self.swap(key, [(a, b, got)])[0]
                hw = got
            if hw < least.get(o.net, 0.0) / 2 - 5e-5:
                self._nudge(key, least[o.net] / 2)

    def _nudge(self, key, least):
        """move a narrow piece, and the narrow pieces that go on from it, aside until they may have the rule's width"""
        o0 = self.tr[key]
        same = [(k, o) for k, o in self.tr.items() if o.net == o0.net and o.layers == o0.layers]
        K = lambda p: (round(p[0], 4), round(p[1], 4))                                                     # noqa: E731
        pts, n = {K(o0.g[1]), K(o0.g[2])}, 0
        while n != len(pts):
            n = len(pts)
            for _, o in same:
                if o.g[3] < least - 5e-5 and {K(o.g[1]), K(o.g[2])} & pts:
                    pts |= {K(o.g[1]), K(o.g[2])}
        if any(K(e) in pts for o in self.M.obs if o.kind == "track" and o.net == o0.net and (o.locked or o.extra.get("arc")) for e in o.g[1:3]):
            return
        hit = [(k, o) for k, o in same if {K(o.g[1]), K(o.g[2])} & pts]
        for i in range(1, int(NUDGE * 100) + 1):
            for d in range(8):
                dx, dy = 0.01 * i * math.cos(d * math.pi / 4), 0.01 * i * math.sin(d * math.pi / 4)
                mv = lambda p: (p[0] + dx, p[1] + dy) if K(p) in pts else p                                 # noqa: E731,B023
                put = [(k, mv(o.g[1]), mv(o.g[2]), max(o.g[3], least)) for k, o in hit]
                if all(self.S.gap(o0.net, _lay(o0), 2 * hw, a, b) >= 0.0005 for _, a, b, hw in put):
                    for k, a, b, hw in put:
                        self.swap(k, [(a, b, hw)])
                    return


def _worker(src, dst, want, hold, skip, cons_path=None):
    """fresh-process body.  hold: nets whose width is part of their impedance (they get back the width most of them has, no more)."""
    import pcbnew
    from collections import defaultdict
    from . import hrgeom as G
    from .projfile import save_board
    M = G.Model(src, cons_path, refill=False)
    F, skip = Fit(M), set(skip)
    short = {}
    for net, mm in sorted(want["length"].items()):
        if net not in skip:
            left = F.lengthen(net, mm)
            if left > 0.05:
                short[net] = round(left, 3)
    run, target = defaultdict(float), {}
    for o in F.tr.values():
        run[(o.net, round(2 * o.g[3], 3))] += math.dist(o.g[1], o.g[2])
    for net in {o.net for o in F.tr.values()} - skip:
        target[net] = max((L, w) for (n, w), L in run.items() if n == net)[1] if net in hold else M.net_rule(net)["width"]
    F.widen(target, {n: w for n, w in want["width"].items() if n not in skip})
    b = M.b
    P = lambda p: pcbnew.VECTOR2I(int(round(p[0] * 1e6)), int(round(p[1] * 1e6)))                          # noqa: E731
    for key in F.new:
        o = F.tr.get(key)
        if o is None or P(o.g[1]) == P(o.g[2]):
            continue
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(P(o.g[1])); t.SetEnd(P(o.g[2])); t.SetWidth(int(round(2e6 * o.g[3])))                   # noqa: E702
        t.SetLayer(M.lid[_lay(o)]); t.SetNet(b.FindNet(o.net))                                        # noqa: E702
        b.Add(t)
    for t in [t for t in b.GetTracks() if t.m_Uuid.AsString() in F.gone]:
        b.Remove(t)
    solid = set(want["solid"])
    pads = [p for p in b.GetPads() if p.m_Uuid.AsString() in solid and p.GetNetname() not in skip]
    for p in pads:
        p.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
    if pads:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    save_board(pcbnew, b, dst)
    return {"nets": sorted(F.changed | {p.GetNetname() for p in pads}), "solid_pads": len(pads), "too_short": short}


def fit(board, out, cls, cons, kicad_cli="kicad-cli", cons_path=None):
    """Fit `board` into `out`, kept only as far as KiCad's check is not worse -> record {"kept", "nets", ...}"""
    import os
    import shutil
    from . import drcguard as DG, gaps as GP, tracefinish as TF
    from .freshproc import in_fresh_process
    from .tracesmooth import protected
    hold, skip, d0, why = sorted(protected(cls, cons)), set(), DG.drc_json(board, kicad_cli=kicad_cli), ""
    want = wants(d0)
    GP._sidecars(board, out)
    for _ in range(4):                                            # a net that costs a new DRC item stays as it was
        res = in_fresh_process("fluxplace.trackfit", "_worker", board, out, want, hold, sorted(skip), cons_path)
        d1 = DG.drc_json(out, kicad_cli=kicad_cli)
        if TF._guard_ok(d0, d1):
            break
        new = DG.new_keys(DG.keys_per_net(d0), DG.keys_per_net(d1))
        why = "; ".join(str(k)[:80] for k in list(new)[:3])
        bad = {n for n in res["nets"] if any(n in str(k) for k in new)} - skip
        if not bad:
            shutil.copyfile(board, out)
            return dict(res, kept=False, why="the DRC got worse: " + why)
        skip |= bad
    else:
        shutil.copyfile(board, out)
        return dict(res, kept=False, why="the DRC got worse: " + why)
    # each step of taking loose ends away costs a full check of the board, minutes on a large one; with this many connections open the
    # next run lays these nets again
    if len(d1.get("unconnected_items") or []) <= MANY_OPEN and any(v.get("type") in TF.DANGLING_TYPES for v in d1.get("violations") or []):
        tmp = os.path.splitext(out)[0] + ".clean.kicad_pcb"
        GP._sidecars(out, tmp)
        TF.clean(out, tmp, kicad_cli=kicad_cli, cats=("dangling",))
        for x in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
            if os.path.exists(tmp[:-10] + x):
                os.replace(tmp[:-10] + x, os.path.splitext(out)[0] + x)
    return dict(res, kept=True, left_alone=sorted(skip))
