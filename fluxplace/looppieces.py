"""looppieces: the pieces Fluxplace has today behind the interfaces of loop.py, and the `route` command with the loop switched on.

  [flow.loop]
  enable = true
  seconds = 600     # time for repairing and, after a pass, for making the board better
  threads = 4       # handed to every piece; never changes the result
  seed = 1

A board is a file in <out>.loop/ (a candidate is a new file, undo is removing it).  Each rung names the piece that does it today:

  adjust     silk: reference texts put where they are legal (only for findings on texts; copper has no piece on this rung yet)
  net        scoperoute: the nets of a finding and of the nearest findings that ask for the same cure taken out and laid again
             in one go, then those of the one finding
  area       scoperoute: everything inside the box of the finding laid again, the box growing with the variation; the first
             repair for a starved pad or an island of a filled area (a net that owns a filled area is never taken out whole)
  supplies   autoroute: the whole board laid again with another seed (stand-in until the supplies can be planned alone)
  parts      the parts of the finding pushed apart, their nets laid again (stand-in for the placer's move, turn, flip)
  placement  fastplace with another seed where `[flow.fastplace]` is on, then the whole board laid again (stand-in for the tournament)
  optimize   the whole board laid again with another seed; kept only when shorter with fewer holes and every check still passes
  region, board: no piece yet.  The loop passes over them and names them in its record (`cannot`).

Checks: KiCad's own check is the final judge and, until the native check is in the tree, also the check inside the loop (one run
per board, the second is answered from memory).  The texts are checked by silk.py.  Electrical checks (signoff.py, switched on by
`[flow.signoff]`) and the look (quality.py, never hard) are taken when they can be imported; a check that is missing says so as
"not checked", which is never a pass.
"""
import copy
import hashlib
import json
import math
import os
import re
import shutil
import time

from . import loop as L

VARIATIONS = 3              # alternatives a local rung offers for one finding on one board
GROUP_NETS = 32             # findings asking for the same cure whose nets are laid again in one go
GROUP_GROWS = 4             # times that number doubles while the group lay keeps being kept
AREA_MM = 2.0               # the box of a finding grows by this much per variation
GAP_MM = 0.25               # what a pushed part keeps beyond touching
FIRST_SHARE = 0.25           # the first whole-board lay may take this part of the loop's time, when that is more than its own
LOOK_POOR = 0.5             # a number of the look nearer to a poor board than to a good one is a finding
VIA_MM = 2.0                # one hole counts like this much track when two passing boards are compared
COPPER = ("open", "drc", "electrical", "heat", "making", "look")     # what laying copper again can cure; a text is not among them

_NET = re.compile(r"\[([^\]]+)\]")
_REF = re.compile(r"(?:^Footprint | of )([A-Za-z_]+[0-9]+\w*)")
_LIMIT = re.compile(r"([0-9.]+) mm; actual (-?[0-9.]+) mm")
PLACING = ("courtyards_overlap", "pth_inside_courtyard", "npth_inside_courtyard", "malformed_courtyard")
KIND = {"unconnected_items": "open", "silk_over_copper": "silk", "silk_overlap": "silk", "silk_edge_clearance": "silk",
        "text_height": "silk", "text_thickness": "silk", "isolated_copper": "making", "starved_thermal": "making",
        "solder_mask_bridge": "making", "annular_width": "making", "drill_out_of_range": "making", "copper_sliver": "making"}
MAKING = ("FAB_", "ACID_TRAP", "COPPER_", "DEAD_COPPER", "TRACK_STUB", "VIA_IN_PAD", "VIA_STUB", "MASK_DAM", "ASSEMBLY_GAP", "EDGE_TRACE", "TEST_ACCESS")
CURE = {"widen": "net", "reroute": "net", "widen_gap": "net", "lengthen": "net", "shorten": "net", "move": "parts",
        "add_via": "adjust", "add_copper": "adjust", "remove": "adjust", "resize_via": "adjust"}
ACTION = {"unconnected_items": "net", "clearance": "net", "shorting_items": "net", "tracks_crossing": "net", "hole_clearance": "net",
          "hole_to_hole": "net", "copper_edge_clearance": "net", "track_width": "net", "track_dangling": "net", "via_dangling": "net",
          "courtyards_overlap": "parts", "pth_inside_courtyard": "parts", "npth_inside_courtyard": "parts",
          "starved_thermal": "area", "isolated_copper": "area", "silk_over_copper": "adjust", "silk_overlap": "adjust"}


class Files:
    """Boards as files of one folder."""

    def __init__(self, work):
        self.work, self.n, self._sha, self.reports, self._pours = work, 0, {}, {}, {}
        os.makedirs(work, exist_ok=True)

    def new(self):
        while True:
            self.n += 1
            p = os.path.join(self.work, f"c{self.n}.kicad_pcb")
            if not os.path.exists(p):
                return p

    def digest(self, path):
        st = os.stat(path)
        k = (path, st.st_mtime_ns, st.st_size)
        if k not in self._sha:
            with open(path, "rb") as f:
                self._sha[k] = hashlib.sha1(f.read()).hexdigest()
        return self._sha[k]

    def discard(self, path):
        if os.path.dirname(os.path.abspath(path)) != os.path.abspath(self.work):
            return                                                     # the input board is not ours to remove
        for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".kicad_prl"):
            if os.path.exists(os.path.splitext(path)[0] + ext):
                os.remove(os.path.splitext(path)[0] + ext)

    def pours(self, board):
        """The nets that own a filled area on `board` (a board file never changes: asked once)."""
        if board not in self._pours:
            import pcbnew
            zones = pcbnew.LoadBoard(board).Zones()
            self._pours[board] = {z.GetNetname() for z in zones if not z.GetIsRuleArea() and z.GetNetname()}
        return self._pours[board]

    def save(self, path, out):
        from . import gaps as GP
        if os.path.abspath(path) != os.path.abspath(out):
            shutil.copyfile(path, out)
            GP._sidecars(path, out)


class Budget:
    def __init__(self, seconds):
        self.end = time.monotonic() + float(seconds)

    def left(self):
        return max(5.0, self.end - time.monotonic())


# ----------------------------------------------------------------------------------------------------------------- checks

def _finding(v, open_=False):
    """One row of a KiCad-layout report as a finding."""
    kind = "unconnected_items" if open_ else str(v.get("type", ""))
    items = v.get("items") or []
    text = [str(i.get("description", "")) for i in items]
    pts = [(i["pos"]["x"], i["pos"]["y"]) for i in items if isinstance(i.get("pos"), dict)]
    box = [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)] if pts else None
    m = _LIMIT.search(str(v.get("description", "")))
    lim, act = (float(m.group(1)), float(m.group(2))) if m else (None, None)
    return L.finding(KIND.get(kind, "drc"), kind, hard=open_ or v.get("severity") == "error", at=pts[0] if pts else None, box=box,
                     items=[str(i.get("uuid", "")) for i in items], nets={n for t in text for n in _NET.findall(t)},
                     refs=() if open_ else {r for t in text for r in _REF.findall(t)}, limit=lim, value=act,   # an open net is one fault whichever two ends KiCad names
                     missing=(lim - act) / lim if lim and act is not None and act < lim else 1.0, action=ACTION.get(kind))


def report_findings(d):
    """Findings of a report in the layout of `kicad-cli pcb drc --format json` (KiCad's and the native check's)."""
    return [_finding(v) for v in d.get("violations") or []] + [_finding(u, True) for u in d.get("unconnected_items") or []]


def kicad_reports(files):
    """KiCad's check of a board, once per content."""
    from . import drcguard as DG
    seen = files.reports

    def report(board):
        k = files.digest(board)
        if k not in seen:
            for old in list(seen)[:-1]:                                # the loop asks about one candidate and the board it has
                del seen[old]
            seen[k] = DG.drc_json(board)
        return seen[k]
    return report


def kicad_check(report, name="kicad", final=True):
    return L.Check(name, lambda board, scope: {"findings": report_findings(report(board)), "scope": None, "not_checked": []}, final)


def native_check(cons):
    """The native rule check when it is in the tree and switched on, else None.  What it does not check is KiCad's to judge."""
    try:
        from . import drcnative as DN
    except ImportError:
        return None
    n = int(L.config(cons).get("threads") or 4)
    return L.Check("drc", lambda b, scope: {"findings": report_findings(DN.check(b, threads=n)), "scope": None, "not_checked": []}) if DN.enabled(cons) else None


def _missing(name, what):
    return L.Check(name, lambda board, scope: {"findings": [], "scope": None, "not_checked": [{"check": name, "missing_input": what}]})


def _signoff_finding(f, hard):
    """A finding of signoff.py (rule, limit, actual, net, items, at, action) as a finding of the loop."""
    rule = str(f.get("rule", "?"))
    kind = "open" if rule == "NET_OPEN" else "heat" if rule.startswith("HEAT") else "making" if rule.startswith(MAKING) else "electrical"
    lim, val = f.get("limit"), f.get("actual", f.get("value"))
    num = isinstance(lim, (int, float)) and isinstance(val, (int, float)) and lim
    return L.finding(kind, rule, hard=hard, at=(f.get("at") or [])[:2] or None, items=f.get("items") or (), nets=[f["net"]] if f.get("net") else (),
                     refs={str(i).split(".")[0] for i in f.get("items") or ()}, limit=lim, value=val,
                     missing=min(1.0, abs(val - lim) / abs(lim)) if num else 1.0, action=CURE.get(f.get("action")))


def _signoff_gap(u):
    """A row signoff.py could not check ({check, net, why}), in the loop's words."""
    if not isinstance(u, dict):
        return {"check": "signoff", "missing_input": str(u)}
    return {"check": f"signoff:{u.get('check', '?')}", "missing_input": u.get("why") or u.get("missing_input") or "?", "net": u.get("net") or ""}


def signoff_check(cons, work):
    """Electrical, heat and making checks; without the module or its switch the loop is told what was not checked."""
    try:
        from . import signoff as SO
    except ImportError:
        return _missing("signoff", "fluxplace/signoff.py is not in this tree")
    if not SO.config(cons).get("enable"):
        return _missing("signoff", "[flow.signoff] enable")

    def run(board, scope):
        r = SO.check(board, cons, work=work)
        if r is None:
            return {"findings": [], "scope": None, "not_checked": [{"check": "signoff", "missing_input": "a Rust compiler (rustc)"}]}
        nc = [_signoff_gap(u) for u in r.get("not_checked") or []]
        return {"findings": [_signoff_finding(f, True) for f in r.get("hard") or []] + [_signoff_finding(f, False) for f in r.get("soft") or []],
                "scope": None, "not_checked": nc}
    return L.Check("signoff", run)


def _silk_finding(f):
    at = (f["x"], f["y"]) if f.get("x") is not None else None
    return L.finding("silk", f["code"], hard=f["level"] == "FAIL", at=at, items=[f["msg"]], refs=f.get("refs") or (), action="adjust")


def silk_check(cons):
    """The texts on the board: over a pad, a hole or the edge is hard, the rest is look."""
    from . import silk as SK
    if not SK.settings(cons)["enabled"]:
        return _missing("silk", "[silk] enabled")

    def run(board, scope):
        try:
            found = SK.run_check(board, cons)[2]
        except RuntimeError as e:
            return {"findings": [], "scope": None, "not_checked": [{"check": "silk", "missing_input": f"pcbnew for the text helper ({e})"}]}
        return {"findings": [_silk_finding(f) for f in found], "scope": None, "not_checked": []}
    return L.Check("silk", run)


def look_findings(m, marks):
    """The numbers of quality.py that are poor (`marks`: 0 = poor .. 1 = good), each at its worst offender."""
    out = []
    for name, mark in sorted(marks.items()):
        worst = (m["numbers"][name].get("worst") or [{}])[0]
        if mark < LOOK_POOR:
            out.append(L.finding("look", name, hard=False, at=worst.get("at"), items=[worst["what"]] if worst.get("what") else (), missing=1.0 - mark))
    return out


def look_check(files):
    """The look of the copper in numbers; never hard, it ranks boards that pass."""
    try:
        from . import quality as QL
    except ImportError:
        return _missing("look", "fluxplace/quality.py is not in this tree")

    def run(board, scope):
        txt = os.path.join(files.work, "look.txt")
        QL.dump(board, txt)
        m = QL.measure(txt)
        if m is None:
            return {"findings": [], "scope": None, "not_checked": [{"check": "look", "missing_input": "a Rust compiler (rustc)"}]}
        return {"findings": look_findings(m, QL.score(m, placement=False)[1]), "scope": None, "not_checked": []}
    return L.Check("look", run)


def copper_cost(board):
    """Track length in mm plus VIA_MM per hole: what "shorter, fewer vias" means until the look has its own number."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    vias = sum(1 for t in b.GetTracks() if t.Type() == pcbnew.PCB_VIA_T)
    return round(sum(pcbnew.ToMM(t.GetLength()) for t in b.GetTracks() if t.Type() != pcbnew.PCB_VIA_T) + VIA_MM * vias, 3)


def cost_check():
    return L.Check("copper", lambda board, scope: {"findings": [], "scope": None, "not_checked": [], "cost": copper_cost(board)})


# ----------------------------------------------------------------------------------------------------------------- repairs

def _seeded(cons, seed):
    """The constraints with the engine switched on at this seed and the loop's thread count."""
    c = copy.deepcopy(cons)
    ar = c.setdefault("flow", {}).setdefault("autoroute", {})
    ar.update(seed=seed, enable=True)
    if L.config(cons).get("threads"):
        ar["threads"] = L.config(cons)["threads"]
    return c


def _scoped(files, cons, seed, budget, board, **scope):
    """A scoped lay of `board` into a new file. -> (path, record) or (None, record)."""
    from . import scoperoute as SR
    out = files.new()
    r = SR.run(board, out, _seeded(cons, seed), rip=True, work=files.work, budget_s=budget.left(), **scope)
    if r["status"] not in ("ran", "partial") or not os.path.exists(out):
        return None, r
    return out, r


def _laid_nets(files, cons, seed, budget, board, nets):
    if not nets:
        return None                                                    # a finding that names no net: nothing to take out
    out, r = _scoped(files, cons, seed, budget, board, nets=nets)
    if out and not r["free"]:
        files.discard(out)
    if not out or not r["free"]:
        return None
    return {"board": out, "changed": {"nets": r["free"]}, "note": f"{len(r['free'])} net(s), {len(r['items'])} item(s) laid, {r['status']}"}


def _to_lay(files, board, f):
    """The nets to take out for a finding, with those of the faults a refused try made.  Never a net that owns a filled area: it
    reaches every part, and what starves its pad, cuts its island off or leaves its pad open is local, which the area repair takes."""
    return sorted((set(f["nets"]) | {n for m in f.get("made") or () for n in m["nets"]}) - files.pours(board))


def lay_nets(files, cons, seed, budget):
    """The nets of one finding taken out and laid again; the variation is another seed."""
    def run(board, f, v, room):
        if v >= VARIATIONS:
            return None
        return _laid_nets(files, cons, seed + v, budget, board, _to_lay(files, board, f))
    return L.Repair("net", "scoperoute-nets", run, kinds=COPPER)


def lay_group(files, cons, seed, budget):
    """The nets of a finding and of the nearest findings that ask for the same cure laid again in one go: up to GROUP_NETS findings,
    twice as many after every such lay that was kept, half as many while the lay offers nothing.  The variation is another seed."""
    def run(board, f, v, room):
        group = ([f] + f["like"])[:GROUP_NETS << min(f.get("streak", 0), GROUP_GROWS)]
        if len(group) < 2 or v >= VARIATIONS:
            return None
        k = len(group)
        while k >= 2:
            res = _laid_nets(files, cons, seed + v, budget, board, sorted({n for g in group[:k] for n in _to_lay(files, board, g)}))
            if res:
                return res
            k //= 2
        return None
    return L.Repair("net", "scoperoute-group", run, "group", COPPER)


def lay_area(files, cons, seed, budget):
    def run(board, f, v, room):
        if not f["box"] or v >= VARIATIONS:
            return None
        m = AREA_MM * (v + 1)
        b = [f["box"]] + [g["box"] for g in f.get("made") or () if g["box"]]                # what a refused try made lies inside
        box = (min(x[0] for x in b) - m, min(x[1] for x in b) - m, max(x[2] for x in b) + m, max(x[3] for x in b) + m)
        out, r = _scoped(files, cons, seed, budget, board, area=box)
        if out and not r["ripped"]:
            files.discard(out)
        if not out or not r["ripped"]:
            return None
        return {"board": out, "changed": {"nets": r["free"], "box": list(box)}, "note": f"{len(r['ripped'])} item(s) laid again, {r['status']}"}
    return L.Repair("area", "scoperoute-area", run, kinds=COPPER)


def _whole(files, cons, seed, budget, board):
    from . import autoroute as AR
    out = files.new()
    r = AR.repair(board, out, _seeded(cons, seed), files.work, budget_s=budget.left())
    return (out, r) if os.path.exists(out) else (None, r)


def lay_all(files, cons, seed, budget, rung, top=VARIATIONS):
    """The whole board laid again with another seed."""
    def run(board, f, v, room):
        if v >= top:
            return None
        out, r = _whole(files, cons, seed + 1 + v, budget, board)
        return {"board": out, "changed": None, "note": f"seed {seed + 1 + v}, {r['status']}"} if out else None
    return L.Repair(rung, "autoroute-seed", run, "board", COPPER)


def fit_silk(files, cons):
    """The reference texts put where they are legal; parts and copper stay as they are."""
    def run(board, f, v, room):
        from . import silk as SK, gaps as GP
        if v:
            return None
        out = files.new()
        GP._sidecars(board, out)
        try:
            res = SK.fix_board(board, out, cons, log=lambda m: None)[2]
        except RuntimeError:
            return None
        return {"board": out, "changed": {"refs": res["moved"]}, "note": f"{len(res['moved'])} text(s) moved, {len(res['hidden'])} hidden"}
    return L.Repair("adjust", "silk-fit", run, "board", ("silk",))


def _bare(board, out):
    """`board` without its unlocked tracks and its copper areas -> `out`."""
    import pcbnew
    from . import gaps as GP
    b = pcbnew.LoadBoard(board)
    for t in [t for t in b.GetTracks() if not t.IsLocked()]:
        b.Delete(t)
    for z in [z for z in b.Zones() if not z.GetIsRuleArea()]:
        b.Delete(z)
    GP._sidecars(board, out)
    b.Save(out)


def _placed(files, cons, origin, i):
    """The input board without copper, placed again with seed number `i` where the placer is switched on. -> (path, note)"""
    from . import fastplace as FP
    tmp = files.new()
    _bare(origin, tmp)
    if not FP.config(cons).get("enable"):
        return tmp, ""
    c = copy.deepcopy(cons)
    c["flow"]["fastplace"]["seed"] = int(FP.config(cons).get("seed", 1)) + 1 + i
    return tmp, "fastplace " + FP.place(tmp, c)["status"] + ", "


def other_start(files, cons, seed, budget, origin):
    """Another placement of the input board where the placer is switched on, and the whole board laid with another seed."""
    def run(board, f, i, room):
        tmp, note = _placed(files, cons, origin, i)
        out, r = _whole(files, cons, seed + 101 + i, budget, tmp)
        files.discard(tmp)
        return {"board": out, "changed": None, "note": f"{note}seed {seed + 101 + i}, {r['status']}"} if out else None
    return L.Repair("placement", "new-start", run)


def other_placement(files, cons, origin):
    """The place flow's new start: the placer with another seed; nothing without the placer."""
    def run(board, f, i, room):
        tmp, note = _placed(files, cons, origin, i)
        if not note:
            files.discard(tmp)
            return None
        return {"board": tmp, "changed": None, "note": note.rstrip(", ")}
    return L.Repair("placement", "fastplace-seed", run)


def _push(b, mover, other, turn):
    """Move footprint `mover` away from `other` until their courtyard boxes are GAP_MM apart, along the line of their centres
    (`turn`: across it). -> False when it may not move."""
    import pcbnew
    if mover.IsLocked():
        return False
    a, c = mover.GetBoundingBox(False, False), other.GetBoundingBox(False, False)
    dx, dy = a.Centre().x - c.Centre().x, a.Centre().y - c.Centre().y
    if turn:
        dx, dy = -dy, dx
    if not dx and not dy:
        dx = 1
    need_x = (a.GetWidth() + c.GetWidth()) / 2 + pcbnew.FromMM(GAP_MM) - abs(a.Centre().x - c.Centre().x)
    need_y = (a.GetHeight() + c.GetHeight()) / 2 + pcbnew.FromMM(GAP_MM) - abs(a.Centre().y - c.Centre().y)
    along_x = abs(dx) >= abs(dy)
    step = max(need_x if along_x else need_y, pcbnew.FromMM(GAP_MM))
    mover.Move(pcbnew.VECTOR2I(int(math.copysign(step, dx)) if along_x else 0, 0 if along_x else int(math.copysign(step, dy))))
    return True


def push_parts(files, cons, seed, budget, lay=True):
    """Two parts of a finding pushed apart: variation 0 and 1 move one of them along the line of their centres, 2 and 3 across it.
    The copper of the moved part's nets is taken out and laid again (`lay`: the place flow has no copper)."""
    def run(board, f, v, room):
        import pcbnew
        from . import gaps as GP
        if len(f["refs"]) != 2 or v >= 4:
            return None
        b = pcbnew.LoadBoard(board)
        fps = [b.FindFootprintByReference(r) for r in f["refs"]]
        if None in fps:
            return None
        fps.sort(key=lambda p: (p.GetBoundingBox(False, False).GetArea(), p.GetReference()))       # the smaller one moves first
        mover, other = (fps[0], fps[1]) if v % 2 == 0 else (fps[1], fps[0])
        if not _push(b, mover, other, turn=v >= 2):
            return None
        nets = sorted({p.GetNetname() for p in mover.Pads() if p.GetNetname()})
        for t in [t for t in b.GetTracks() if not t.IsLocked() and t.GetNetname() in nets]:
            b.Delete(t)
        moved = files.new()
        GP._sidecars(board, moved)
        b.Save(moved)
        changed = {"refs": [mover.GetReference()], "nets": nets}
        out, r = _scoped(files, cons, seed, budget, moved, nets=nets) if nets and lay else (None, {"status": "not laid"})
        if out:
            files.discard(moved)
        return {"board": out or moved, "changed": changed, "note": f"{mover.GetReference()} moved, its nets: {r['status']}"}
    return L.Repair("parts", "push-apart", run)


def today(cons, files, origin, budget):
    """The pieces this tree has."""
    seed = int(L.config(cons).get("seed", 1))
    report = kicad_reports(files)
    own = native_check(cons) or kicad_check(report, "drc", final=False)
    checks = [own, signoff_check(cons, files.work), silk_check(cons), look_check(files), cost_check(), kicad_check(report)]
    repairs = [fit_silk(files, cons), lay_group(files, cons, seed, budget), lay_nets(files, cons, seed, budget), lay_area(files, cons, seed, budget), lay_all(files, cons, seed, budget, "supplies"),
               push_parts(files, cons, seed, budget), other_start(files, cons, seed, budget, origin),
               lay_all(files, cons, seed, budget, L.OPTIMIZE, top=10 ** 6)]
    return L.Pieces(files, checks, repairs)


def parts_check(report):
    """KiCad's check of a placement: only what the parts themselves break; copper is the route flow's."""
    def run(board, scope):
        fs = [f for f in report_findings({"violations": report(board).get("violations")}) if f["rule"] in PLACING]
        return {"findings": fs, "scope": None, "not_checked": []}
    return L.Check("kicad", run, True)


def placing(cons, files, origin, budget):
    """The pieces of the place flow."""
    seed = int(L.config(cons).get("seed", 1))
    return L.Pieces(files, [parts_check(kicad_reports(files))], [push_parts(files, cons, seed, budget, lay=False), other_placement(files, cons, origin)])


# ----------------------------------------------------------------------------------------------------------------- command

def _input(board, cons):
    """What a run is started from: the board and the constraints but the time and the threads, which never change a result."""
    c = copy.deepcopy(cons)
    for k in ("seconds", "threads"):
        c.get("flow", {}).get("loop", {}).pop(k, None)
    with open(board, "rb") as f:
        return hashlib.sha1(f.read() + json.dumps(c, sort_keys=True, default=str).encode()).hexdigest()


def _rough(files, board, r):
    """The engine's last lay with its rule errors still in it, when that leaves less to repair than the bare board: the errors are
    findings like any other."""
    from . import autoroute as AR, gaps as GP
    sol = os.path.join(files.work, "autoroute.sol")
    if r.get("status") != "not clean" or not os.path.exists(sol):
        return None
    out, report = files.new(), kicad_reports(files)
    GP._sidecars(board, out)
    AR.apply(board, sol, out, r.get("kept", ()))
    hard = lambda b: sum(f["hard"] for f in report_findings(report(b)))                         # noqa: E731
    if hard(out) < hard(board):
        return out
    files.discard(out)
    return None


def _first(files, cons, board, budget, log):
    """The start of the loop: the board laid once by the whole-board engine; without a clean lay its last one when that is nearer
    to the end than the input, else the input."""
    from . import autoroute as AR

    def make():
        c = copy.deepcopy(cons)
        secs = max(float(AR.config(cons).get("seconds", 120)), budget.left() * FIRST_SHARE)     # a lay that is clean earlier ends earlier
        c["flow"]["autoroute"]["seconds"] = secs
        try:
            out, r = _whole(files, c, int(L.config(cons).get("seed", 1)), budget, board)
        except L.FAILS as e:                             # the repairs start from the input: every open net is a finding of it
            log(f"loop: first lay failed to run: {e}")
            return board
        log(f"loop: first lay, {secs:.0f} s allowed: {json.dumps({k: v for k, v in r.items() if k != 'notes'}, default=str)}")
        rough = None if out else _rough(files, board, r)
        if rough:
            log("loop: no clean first lay; starting from the last one, its rule errors are findings")
        return out or rough or board
    return make


def command(board, out, cons, pieces=today, log=None):
    """`route --board B --out O` with `[flow.loop] enable`: lay, then repair until every check passes.  -> exit code, 0 only for
    PASSED.  The record goes to <out>.route.json; state, what was learned and the escapes lie in <out>.loop/.
    `pieces(cons, files, origin, budget)` -> the pieces to run with."""
    log = log or (lambda m: print("  " + m.rstrip(), flush=True))
    stem, cfg = os.path.splitext(out)[0], L.config(cons)
    if os.path.abspath(out) == os.path.abspath(board):
        print("route: --out must be another file than --board")
        return 1
    files, budget = Files(stem + ".loop"), Budget(cfg.get("seconds", 600))
    lp = L.Loop(pieces(cons, files, board, budget), seconds=cfg.get("seconds", 600), seed=int(cfg.get("seed", 1)),
                store=L.FileStore(os.path.join(files.work, "state.json")), log=log)
    rec = lp.run(_first(files, cons, board, budget, log), input=_input(board, cons))
    files.save(rec["board"], out)
    for name in ("learned", "escapes"):
        with open(os.path.join(files.work, name + ".json"), "w") as f:
            json.dump(rec[name], f, indent=1)
    with open(stem + ".route.json", "w") as f:
        json.dump({"loop": dict(rec, board=out)}, f, indent=1, default=str)
    if rec["state"] == L.PASSED:
        from . import critique as CQ
        CQ.request(out, stem + ".review-request.md", beside=board)
    for u in rec["not_checked"]:
        print(f"route: not checked: {u.get('check')}: needs {u.get('missing_input')}")
    for f in rec["left"][:20]:
        print(f"route: left: {'hard' if f['hard'] else 'soft'} {f['key']} at {f['at']}" + (f" (proof: {f['proof']})" if f.get("proof") else ""))
    print(f"route: loop {rec['state']} after {rec['rounds']} round(s), {rec['seconds']:.0f} s -> {out}"
          + ("; review request written" if rec["state"] == L.PASSED else f"; next: {rec['next']}"))
    return rec["exit"]


def stage_step(board, cons, project=None, log=None):
    """The hook of the placement stages: nothing without `[flow.loop] enable`.  The placement in `board` is repaired in its place until
    KiCad finds no part too close.  -> the record (also <board>.loop/record.json) or None; `record["exit"]` is 0 only for PASSED."""
    from . import gaps as GP
    if not L.config(cons).get("enable"):
        return None
    log = log or (lambda m: print("  " + m.rstrip(), flush=True))
    stem, cfg = os.path.splitext(board)[0], L.config(cons)
    files, budget = Files(stem + ".loop"), Budget(cfg.get("seconds", 600))

    def start():
        p = files.new()
        shutil.copyfile(board, p)
        GP._sidecars(project or board, p)
        return p
    lp = L.Loop(placing(cons, files, board, budget), seconds=cfg.get("seconds", 600), seed=int(cfg.get("seed", 1)),
                store=L.FileStore(os.path.join(files.work, "place-state.json")), log=log)
    rec = lp.run(start, input=_input(board, cons))
    if files.digest(rec["board"]) != files.digest(board):
        shutil.copyfile(rec["board"], board)
    with open(os.path.join(files.work, "record.json"), "w") as f:
        json.dump(rec, f, indent=1, default=str)
    print(f"place: loop {rec['state']} after {rec['rounds']} round(s), {rec['seconds']:.0f} s"
          + ("" if rec["state"] == L.PASSED else f"; left {len(rec['left'])}; next: {rec['next']}"), flush=True)
    return rec
