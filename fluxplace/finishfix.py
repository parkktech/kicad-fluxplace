"""Trace-finish T3: the board-quality repairs the review otherwise only reports, each one DRC-guarded and kept only when no DRC key
(opens counted per net) is new and no net contract is broken.

stale        STALE_COPPER: placechecks.heal_stale (dead copper deleted, loose ends cut back onto the copper they touch).
acid         ACID_TRAP: acidtrap.fix_junctions (folded overlaps trimmed, bare acute junctions chamfered); never on a
             length-controlled net.
power        POWER_WIDTH / POWER_WIDTH_TARGET / POWER_NECKDOWN_OK: power.widen on every rail that still has a run narrower than
             its solved current needs (failing, inside the hard limit, or a proven neck; e.g. one T2 just uncovered by removing its
             duplicate): each run to that width where the probe accepts it; kept only when the rail's shortfall fell.
return_vias  RETURN_VIA_MISSING: a via of the reference plane's net beside each layer-change via that has none within
             [review] return_via_mm, at a site the hand-route probe finds legal and where the plane's fill is; a via with no such
             site is reported ("no legal site") and stays a WARN.
Stored fills are refreshed at the end when copper changed (an isolated fill piece does not survive that refill: KiCad's island removal).
"""
import math
import os

from . import drcguard as DG
from . import tracefinish as TF

RING_STEP = 0.15            # mm: radial step of the return-via site search
RING_SITES = 24             # sites per ring
VIA_ROUNDS = 3              # a refused return via gets its next site this many times


def _apply(src, dst, ed):
    """Fresh-process worker: apply the edit set `ed` to `src`, save as `dst`. ed: "drop" [item uuid], "move" {track uuid: [a, b]} (mm),
    "vias" [[net, x, y, dia, drill]]. -> uuids of the vias added, in order (None, nothing written: pcbnew cannot read the board)."""
    import pcbnew
    b = pcbnew.LoadBoard(src)
    if b is None:
        return None
    P = lambda p: pcbnew.VECTOR2I(int(round(p[0] * 1e6)), int(round(p[1] * 1e6)))      # noqa: E731
    drop, move = set(ed.get("drop") or ()), ed.get("move") or {}
    gone = []
    for t in b.GetTracks():
        u = t.m_Uuid.AsString()
        if u in drop:
            gone.append(t)
        elif u in move:
            t.SetStart(P(move[u][0]))
            t.SetEnd(P(move[u][1]))
    added = []
    for net, x, y, dia, drill in ed.get("vias") or ():
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(P((x, y)))
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        v.SetWidth(pcbnew.FromMM(dia))
        v.SetDrill(pcbnew.FromMM(drill))
        v.SetNet(b.FindNet(net))
        b.Add(v)
        added.append(v.m_Uuid.AsString())
    for t in gone:                                      # removed last: a board.Remove mid-way decays pcbnew's bindings
        b.Remove(t)
    pcbnew.SaveBoard(dst, b)
    return added


class _Guard:
    """The accepted board `cur` and its DRC report; `attempt(ed)` keeps an edit set only when it is not worse."""

    def __init__(self, cur, report, cons, spec, kicad_cli):
        self.cur, self.cons, self.spec, self.kicad_cli = cur, cons, spec, kicad_cli
        self._d = report
        self.changed = False

    @property
    def report(self):
        if self._d is None:
            self._d = TF._drc(self.cur, kicad_cli=self.kicad_cli)
        return self._d

    def edited(self):
        """the board was edited by another guarded tool: its report is read again when next needed."""
        self._d, self.changed = None, True

    def attempt(self, ed):
        """-> (kept, uuids of the vias added, DRC report of the trial)."""
        from .freshproc import in_fresh_process
        trial = self.cur + ".fix-trial.kicad_pcb"
        try:
            added = in_fresh_process("fluxplace.finishfix", "_apply", self.cur, trial, ed)
            if added is None:
                return False, [], {}
            return self.keep(trial), added, self._trial
        finally:
            TF._rm(trial)

    def keep(self, trial):
        """the trial board replaces the accepted one when no DRC key is new and no net contract is broken -> kept."""
        from . import boardwrite as BW
        TF._pro_copy(self.cur, trial)
        d = self._trial = TF._drc(trial, kicad_cli=self.kicad_cli)
        ok = not DG.new_keys(DG.keys_per_net(self.report), DG.keys_per_net(d))
        if ok and self.cons is not None:
            ok = BW.contract_check(self.cur, trial, self.cons, self.spec)["ok"]
        if ok:
            os.replace(trial, self.cur)
            self._d, self.changed = d, True
        return ok


def stale(g, log=print):
    """-> {"removed": n, "moved": n, "refused": [nets]}: the whole plan first, a refused one net by net."""
    from . import placechecks as PCK, routediag as RD
    B = RD.load(g.cur, project=None)
    drop, moved, vdead = PCK.heal_stale(B)
    plan = {}                                           # net -> edit set
    for i in drop:
        plan.setdefault(B["segs"][i]["net"], {"drop": [], "move": {}})["drop"].append(B["segs"][i]["uuid"])
    for i in vdead:
        plan.setdefault(B["vias"][i]["net"], {"drop": [], "move": {}})["drop"].append(B["vias"][i]["uuid"])
    for i, ends in moved.items():
        plan.setdefault(B["segs"][i]["net"], {"drop": [], "move": {}})["move"][B["segs"][i]["uuid"]] = ends
    res = {"removed": 0, "moved": 0, "refused": []}
    if not plan:
        return res

    def run(nets):
        ed = {"drop": [u for n in nets for u in plan[n]["drop"]], "move": {u: e for n in nets for u, e in plan[n]["move"].items()}}
        if g.attempt(ed)[0]:
            res["removed"] += len(ed["drop"])
            res["moved"] += len(ed["move"])
            return True
        return False

    if not run(sorted(plan)) and len(plan) > 1:
        res["refused"] = [n for n in sorted(plan) if not run([n])]
    elif not res["removed"] and not res["moved"]:
        res["refused"] = sorted(plan)
    log(f"    stale copper: removed {res['removed']}, loose ends re-landed {res['moved']}"
        + (f", refused on {', '.join(res['refused'])}" if res["refused"] else ""))
    return res


def acid(g, skip_nets, log=print):
    """-> {"fixed": n}: acidtrap.fix_junctions on the accepted board (its own DRC guard) until a pass fixes nothing."""
    from . import acidtrap as AT, constraints as C, routediag as RD
    deg = C.fab_profile(g.cons)["acid_trap_deg"] if g.cons else AT.DEFAULT_ACID_DEG
    segs = [{"net": s["net"], "layer": s["layer"], "x1": s["a"][0], "y1": s["a"][1], "x2": s["b"][0], "y2": s["b"][1]}
            for s in RD.load(g.cur, project=None)["segs"] if s["net"] not in skip_nets and s.get("mid") is None]
    fixed, skip = 0, set(skip_nets)                     # grows by the nets a pass was refused on
    if not AT.acute_junctions(segs, deg):               # nothing to trim or chamfer: no DRC run
        return {"fixed": fixed}
    for _ in range(3):                                  # one chamfer per track per pass
        n = AT.fix_junctions(g.cur, kicad_cli=g.kicad_cli, min_deg=deg, log=log, skip_nets=skip)
        if not n:
            break
        fixed += n
        g.edited()
    return {"fixed": fixed}


def _sites(x, y, r0, r1):
    """Candidate centres round (x, y), nearest ring first."""
    r = r0
    while r <= r1 + 1e-9:
        for k in range(RING_SITES):
            a = 2 * math.pi * k / RING_SITES
            yield round(x + r * math.cos(a), 4), round(y + r * math.sin(a), 4)
        r += RING_STEP


def _power_short(board, cons):
    """Fresh-process worker -> {net: shortfall}: power.check's own figure (equivalent narrow mm) summed over the rail's runs that are
    narrower than their solved current needs; rails with none are left out."""
    from . import boardfile, power as PW
    det = {}
    PW.check(boardfile.facts_from_file(board), cons, PW.dcdrop_status(board, cons), board=board, detail=det)
    v = {n: round(sum(d["run"].get("short_mm", 0.0) for d in runs if not d["cleared"]), 3) for n, runs in det.items()}
    return {n: x for n, x in v.items() if x > 0}


def _power_widen(src, dst, cons, net):
    """Fresh-process worker: power.widen of rail `net` -> [its shortfall on `dst` (None: nothing widened, no `dst`), mm widened]."""
    from . import power as PW
    w = PW.widen(src, cons, dst, nets={net})
    return [_power_short(dst, cons).get(net, 0.0) if os.path.exists(dst) else None, w["widened_mm"]]


def power(g, log=print):
    """-> {"nets": {net: [shortfall before, after]}, "widened_mm", "refused": [nets]}: rail by rail, same guard."""
    from .freshproc import in_fresh_process
    res = {"nets": {}, "widened_mm": 0.0, "refused": []}
    if g.cons is None:
        return res
    trial = g.cur + ".fix-trial.kicad_pcb"
    for net, v0 in sorted(in_fresh_process("fluxplace.finishfix", "_power_short", g.cur, g.cons).items()):
        try:
            v1, mm = in_fresh_process("fluxplace.finishfix", "_power_widen", g.cur, trial, g.cons, net)
            if v1 is not None and v1 < v0 - 1e-9 and g.keep(trial):
                res["nets"][net] = [v0, v1]
                res["widened_mm"] += mm
            else:
                res["refused"].append(net)
        finally:
            TF._rm(trial)
            TF._rm(os.path.splitext(trial)[0] + ".kicad_dru")
    if res["nets"] or res["refused"]:
        log(f"    power width: {', '.join(f'{n} {a:g} -> {b:g}' for n, (a, b) in res['nets'].items()) or 'nothing widened'}"
            + (f", refused on {', '.join(res['refused'])}" if res["refused"] else ""))
    return res


def return_vias(g, cons_path, log=print):
    """-> {"missing": n, "placed": n, "no_site": [[net, x, y, why]]}."""
    from . import handroute as HR, hrgeom as G, netclass as NC, pourtie as PTF, returnpath as RP, routediag as RD
    B = RD.load(g.cur, project=None)
    lim = RP.return_via_limit(g.cons)
    P = RP.Planes(g.cur, B["copper"])
    todo = RP.missing_return_vias(B, P, RP.controlled_nets({"net_pads": NC.net_pads(B)}, g.cons), lim)
    res = {"missing": len(todo), "placed": 0, "no_site": []}
    if not todo:
        return res
    M = HR._model(g.cur, cons_path)
    pcbnew = M.pcbnew

    def legal(net, need, x, y, vd, vdr, new):
        if not HR.probe_prims(M, net, [("via", (x, y))], None, (vd, vdr))["ok"]:
            return False
        clr = M.net_rule(net)["clearance"]
        if any(math.hypot(x - nx, y - ny) < vd + clr for _n, nx, ny, _d, _h in new):
            return False
        for o in M.in_box((x - vd, y - vd, x + vd, y + vd)):         # not in a pad of its own net either (no via-in-pad)
            if o.kind == "pad" and o.net == net and G.ob_gap((x, y), (x, y), vd / 2, o)[0] < clr:
                return False
        ring = [(x, y)] + [(x + vd / 2 * dx, y + vd / 2 * dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        return all(PTF.fill_hit(M.b, net, M.lid[l], pcbnew.FromMM(px), pcbnew.FromMM(py)) for l in need for px, py in ring)

    jobs = []                                           # [signal via, plane net, needed layers, site iterator]
    for v, _touched, missing, _all in todo:
        nets = set.intersection(*[set(rn) for _r, rn, _d in missing])
        if not nets:
            res["no_site"].append([v["net"], v["x"], v["y"], "no legal site: the reference planes share no net"])
            continue
        net = sorted(nets, key=lambda n: (not NC.is_ground(n), n))[0]
        rule = M.net_rule(net)
        vd, vdr = rule["via_dia"], rule["via_drill"]
        jobs.append([v, net, [r for r, _rn, _d in missing], (vd, vdr),
                     _sites(v["x"], v["y"], (v["d"] + vd) / 2 + max(rule["clearance"], M.net_rule(v["net"])["clearance"]), lim - 0.05)])
    kept = []
    for _ in range(VIA_ROUNDS):
        new, owner = [], []
        for job in jobs:
            v, net, need, (vd, vdr), sites = job
            if any(n == net and math.hypot(v["x"] - x, v["y"] - y) <= lim for n, x, y, _d, _h in kept + new):
                continue                                # a via placed for its neighbour (the other leg of a pair) serves it too
            site = next(((x, y) for x, y in sites if legal(net, need, x, y, vd, vdr, kept + new)), None)
            if site is None:
                res["no_site"].append([v["net"], v["x"], v["y"], "no legal site"])
                continue
            new.append([net, site[0], site[1], vd, vdr])
            owner.append(job)
        if not new:
            break
        ok, uuids, d = g.attempt({"vias": new})
        if ok:
            kept += new
            break
        named = {it.get("uuid") for x in d.get("violations", []) + d.get("unconnected_items", []) for it in x.get("items") or []}
        bad = [i for i, u in enumerate(uuids) if u in named] or list(range(len(new)))
        good = [n for i, n in enumerate(new) if i not in bad]
        if good and g.attempt({"vias": good})[0]:       # the vias no DRC item names are kept; the others try their next site
            kept += good
            jobs = [owner[i] for i in bad]
        else:
            jobs = owner
    else:
        res["no_site"] += [[j[0]["net"], j[0]["x"], j[0]["y"], "no legal site: DRC refused every site tried"] for j in jobs]
    res["placed"] = len(kept)
    log(f"    return vias: {res['missing']} missing, {res['placed']} placed, {len(res['no_site'])} with no legal site")
    return res


def run(board, report, cons, spec, cons_path, skip_nets, kicad_cli="kicad-cli", log=print):
    """Repair `board` in place (its DRC report `report`). -> {"stale", "power", "acid", "return_vias", "changed"}."""
    g = _Guard(board, report, cons, spec, kicad_cli)
    res = {"stale": stale(g, log), "power": power(g, log), "acid": acid(g, skip_nets, log), "return_vias": return_vias(g, cons_path, log)}
    res["changed"] = g.changed
    if g.changed:
        from . import opengate as OG
        OG.refill(board)                                # the board handed on stores fills that match its copper
    return res
