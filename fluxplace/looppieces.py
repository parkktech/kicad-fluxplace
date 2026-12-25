"""looppieces: the pieces Fluxplace has today behind the interfaces of loop.py, and the `route` command with the loop switched on.

  [flow.loop]
  enable = true
  seconds = 600     # time for repairing and, after a pass, for making the board better
  threads = 4       # handed to every piece; never changes the result
  seed = 1

A board is a file in <out>.loop/ (a candidate is a new file, undo is removing it).  Each rung names the piece that does it today:

  adjust     silk: reference texts put where they are legal (only for findings on texts; copper has no piece on this rung yet)
  net        coplace without moving parts: the nets of a finding and of the nearest like it joined on the copper that is there,
             blockers anywhere along them taken out piece by piece and laid again.  Then scoperoute: those nets taken out whole and
             laid again in one go, then those of the one finding
  area       scoperoute: everything inside the box of the finding laid again, the box growing with the variation; the first
             repair for a starved pad or an island of a filled area (a net that owns a filled area is never taken out whole)
  supplies   autoroute: the whole board laid again with another seed (stand-in until the supplies can be planned alone)
  parts      coplace: a window round the finding in one engine for parts and copper: the small parts in the way are shifted, turned or
             swapped and what they touch is laid again, kept only when a fault falls and none is new.  Then the older pieces: two parts
             pushed apart, a small part shifted to make room.  No repair takes a part further than Files.limit from where it stood in
             the placement the board started from
  placement  fastplace with another seed where `[flow.fastplace]` is on, then the whole board laid again (stand-in for the tournament)
  optimize   the whole board laid again with another seed; kept only when shorter with fewer holes and every check still passes
  region, board: no piece yet.  The loop passes over them and names them in its record (`cannot`).

Checks: KiCad's own check is the final judge and, until the native check is in the tree, also the check inside the loop (one run
per board, the second is answered from memory).  The texts are checked by silk.py.  Electrical checks (signoff.py, switched on by
`[flow.signoff]`) and the look (quality.py, never hard) are taken when they can be imported; a check that is missing says so as
"not checked", which is never a pass.  With an `[intent]` table the placement rules are judged by intent.py on every board
whose parts a repair has moved: a rule broken by a move is a new hard fault like any other.
"""
import contextlib
import copy
import filecmp
import hashlib
import json
import math
import os
import re
import shutil
import signal
import threading
import time

from . import loop as L

VARIATIONS = 3              # alternatives a local rung offers for one finding on one board
GROUP_NETS = 32             # findings asking for the same cure whose nets are laid again in one go
GROUP_GROWS = 4             # times that number doubles while the group lay keeps being kept
AREA_MM = 2.0               # the box of a finding grows by this much per variation
WINDOWS_MM = (3.0, 6.0, 12.0)    # what the window for moving parts has round the finding, by variation
MOVES_FOR = ("open", "drc", "electrical")    # kinds of finding the engine for parts and copper is asked about
GROUP_WINDOWS = 8           # so many findings get their window in one step, before it doubles
CURES_PER_S = 2.7           # the fastest repair measured: 138 hard faults in 52 s (118 parts, 4 layers); a tangled start went at 0.8
WINDOW_S = 20.0             # one such window is given this long
GAP_MM = 0.25               # what a pushed part keeps beyond touching
ROOM_MM = 1.0               # a small part this near to a finding may be shifted to make room for its copper
ROOM_PADS = 4               # a part with more pads than this is not shifted for that
ROOM_PARTS = 3              # so many of the nearest such parts are tried, each along both axes
KILL_AFTER_S = 30.0         # an engine still running this long after the end of the loop's time is ended
SPOKE_REACH_MM = 1.5        # an own spoke is no longer than this
SPOKE_TURNS = 16            # directions tried for it
FIRST_SHARE = 0.25           # the first whole-board lay may take this part of the loop's time, when that is more than its own
LOOK_POOR = 0.5             # a number of the look nearer to a poor board than to a good one is a finding
VIA_MM = 2.0                # one hole counts like this much track when two passing boards are compared
SIDECARS = (".kicad_pro", ".kicad_dru")     # the rules of a board lie beside it
COPPER = ("open", "drc", "electrical", "heat", "making", "look")     # what laying copper again can cure; a text is not among them

_NET = re.compile(r"\[([^\]]+)\]")
_REF = re.compile(r"(?:^Footprint | of )([A-Za-z_]+[0-9]+\w*)")
_LAYER = re.compile(r"\(layer ([^;)]+)")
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
          "starved_thermal": "adjust", "isolated_copper": "area", "silk_over_copper": "adjust", "silk_overlap": "adjust"}


class Files:
    """Boards as files of one folder."""

    def __init__(self, work, spec=None):
        self.work, self.n, self._sha, self.reports, self._pours, self._fixed, self.spec = work, 0, {}, {}, {}, {}, spec
        self.heavy = None                                 # what to say about a start with too many faults
        self._pairs = (None, [])                          # digest of a board, its pairs in crossed order
        self.said, self._scene = {}, (None, None)       # finding key -> what the engine for parts and copper answered; its last scene
        self._starts = os.path.join(work, "starts.json")
        self.held = {}                                   # finding key -> the small parts beside it that a lock keeps in place; stored with the loop's state
        os.makedirs(work, exist_ok=True)

    def new(self):
        while True:
            self.n += 1
            p = os.path.join(self.work, f"c{self.n}.kicad_pcb")
            if not os.path.exists(p):
                _unlink(os.path.splitext(p)[0] + ext for ext in SIDECARS)       # rules another board left under this name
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

    def fixed(self, board, cons):
        """The parts of `board` that may not move: locked on the board or held by the constraints (asked once per board)."""
        if board not in self._fixed:
            from . import preroute as PR, routediag as RD
            self._fixed[board] = set(PR.fixed_parts(RD.load(board), cons))
        return self._fixed[board]

    def start(self, board):
        """Keep the placement of `board`: a run, or a new start of it, begins here, and the way of every part is measured from it."""
        from . import routediag as RD
        at, had = {r: list(p["pos"][:2]) for r, p in RD.load(board)["parts"].items()}, self.starts()
        if at not in had:
            with open(self._starts, "w") as f:
                json.dump(had + [at], f)

    def starts(self):
        if not os.path.exists(self._starts):
            return []
        with open(self._starts) as f:
            return json.load(f)

    def origins(self, board, B=None):
        """{part: (x, y)} of the placement `board` started from: the one most of its parts still stand in."""
        from . import routediag as RD
        at, had = {r: p["pos"][:2] for r, p in (B or RD.load(board))["parts"].items()}, self.starts()
        same = lambda s: sum(r in s and math.dist(s[r], p) < 1e-3 for r, p in at.items())        # noqa: E731
        best = max(had, key=same, default={})                          # the first of equals: the run's own input
        return {r: tuple(p) for r, p in best.items() if r in at}

    def crossed(self, board, cons, f):
        """Why no local repair can cure the finding: its copper is of pairs that stand in crossed order at their two parts; or None."""
        from . import preroute as PR, routediag as RD
        if len(f["nets"]) < 2:
            return None
        k = self.digest(board)
        if self._pairs[0] != k:
            self._pairs = (k, PR.pair_order_crossed(RD.load(board), cons))
        for x in self._pairs[1]:
            if any(set(f["nets"]) <= set(a.split("/")) | set(b.split("/")) and all(set(f["nets"]) & set(p.split("/")) for p in (a, b)) for a, b in x["cross"]):
                return PR.pair_order_text(x)
        return None

    def limit(self, part):
        """How far in mm a footprint may be moved from its place in all: DRIFT_MM, a large one its own length."""
        import pcbnew
        from . import coplace as CP
        bb = part.GetBoundingBox(False, False)
        return max(CP.DRIFT_MM, pcbnew.ToMM(max(bb.GetWidth(), bb.GetHeight())))

    def strays(self, board, part):
        """Whether the footprint `part`, moved from where it stands on `board`, is now too far from where the run started, and
        further than it was."""
        import pcbnew
        from . import routediag as RD
        ref = part.GetReference()
        home = self.origins(board).get(ref)
        if home is None:
            return False
        way = math.dist(home, (pcbnew.ToMM(part.GetPosition().x), pcbnew.ToMM(part.GetPosition().y)))
        return way > max(self.limit(part), math.dist(home, RD.load(board)["parts"][ref]["pos"][:2])) + 1e-3

    def scene(self, board, cons):
        """`board` as the engine for parts and copper reads it, once per board."""
        from . import coplace as CP, fastplace as FP, routediag as RD
        k = self.digest(board)
        if self._scene[0] != k:
            B = RD.load(board)
            self._scene = (k, CP.Scene(board, cons, self.work, self.spec, FP.held_parts(B, cons), self.origins(board, B), B=B))
        return self._scene[1]

    def save(self, path, out, origin=None):
        put(path, out, origin=origin)


def _unlink(paths):
    for p in paths:
        if os.path.exists(p):
            os.remove(p)


def aside(src, dst, say, origin=None):
    """A project or rules file beside `dst` that is not the one `src` brings would judge a board it was not written for, and it
    may be the user's own work: it is moved to the next free `<name>.old`, never removed and never written over.  `say` gets
    one line for each that names both places.  `origin`: the board `src` was made from; its own files are the input's too."""
    d = os.path.splitext(dst)[0]
    for ext in SIDECARS:
        have = d + ext
        if not os.path.exists(have) or _inputs(have, ext, src, origin):
            continue
        old = _free(have + ".old")
        os.rename(have, old)
        say(f"route: {have} is not the one of the input: moved to {old}, the result is judged by the input's")


def _inputs(have, ext, *boards):
    """Is `have` the file with the ending `ext` that one of `boards` brings?  KiCad writes the rules it knows into the project of
    a board it opens, so the copy the loop worked on and the input's own file differ as files and are the same project."""
    return any(os.path.exists(s + ext) and same_rules(s + ext, have) for s in (os.path.splitext(b)[0] for b in boards if b))


RULES = (("board", "design_settings", "rules"), ("board", "design_settings", "rule_severities"),
         ("board", "design_settings", "drc_exclusions"), ("net_settings",), ("component_class_settings",))    # what of a project file judges a board


def same_rules(src, have):
    """Does the file `have` judge a board as `src` does?  A rules file: the same text.  A project file: the same in RULES, each
    way.  KiCad writes the project out again whenever the board is opened (its own name, the views, the texts): that is the same
    project.  One with another value for a rule, a rule more or less, or a fault set aside is not."""
    if filecmp.cmp(src, have, shallow=False):
        return True
    if not src.endswith(".kicad_pro"):
        return False
    try:
        with open(src) as f, open(have) as g:
            a, b = json.load(f), json.load(g)
    except (OSError, ValueError):
        return False
    return all(_same(_at(a, path), _at(b, path)) for path in RULES)


def _at(doc, path):
    for k in path:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _same(a, b):
    """Equal as KiCad reads them: tables key for key, lists one for one, numbers as numbers."""
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_same(v, b[k]) for k, v in a.items())
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)):
        return abs(a - b) <= 1e-9
    return type(a) is type(b) and a == b


def _free(path):
    """`path`, or the first of path.1, path.2, ... that does not exist."""
    n, p = 0, path
    while os.path.exists(p):
        n += 1
        p = f"{path}.{n}"
    return p


def put(src, dst, sidecars=None, origin=None):
    """The board `src` and the project and rules files beside it (or beside `sidecars`) -> `dst`, each written beside its place
    and moved in whole: a run ended in the middle never leaves half a board.  A project at the target that carries the same
    rules, or those of the board `origin`, stays as it is: what else it holds is not ours to replace."""
    s, d = os.path.splitext(sidecars or src)[0], os.path.splitext(dst)[0]
    pairs = [(src, dst)] + [(s + ext, d + ext) for ext in SIDECARS
                            if os.path.exists(s + ext) and not (os.path.exists(d + ext) and _inputs(d + ext, ext, sidecars or src, origin))]
    for a, b in pairs:
        if os.path.abspath(a) == os.path.abspath(b):
            continue
        tmp = f"{b}.{os.getpid()}.part"
        try:
            shutil.copyfile(a, tmp)
            os.replace(tmp, b)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def _children():
    """The processes this one has started (Linux; elsewhere none are known and the engines' own time watch stands alone)."""
    out = []
    try:
        for tid in os.listdir("/proc/self/task"):
            with open(f"/proc/self/task/{tid}/children") as f:
                out += [int(v) for v in f.read().split()]
    except OSError:
        pass
    return out


class Budget:
    def __init__(self, seconds):
        self.end = time.monotonic() + float(seconds)

    def left(self):
        return max(5.0, self.end - time.monotonic())

    @contextlib.contextmanager
    def limit(self, secs, grace=None):
        """The hard end of a step that was given `secs`: a process started inside the block that still runs half as long again
        plus 2 x `grace`, or `grace` after the end of the loop's time, is killed.  The step then fails and counts as one that
        offered nothing."""
        had, grace = set(_children()), KILL_AFTER_S if grace is None else grace

        def end():
            for pid in set(_children()) - had:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        t = threading.Timer(min(1.5 * secs + 2 * grace, self.left() + grace), end)
        t.daemon = True
        t.start()
        try:
            yield
        finally:
            t.cancel()


# ----------------------------------------------------------------------------------------------------------------- checks

def _finding(v, open_=False):
    """One row of a KiCad-layout report as a finding."""
    kind = "unconnected_items" if open_ else str(v.get("type", ""))
    items = v.get("items") or []
    text = [str(i.get("description", "")) for i in items]
    at = [i for i in items if isinstance(i.get("pos"), dict)]
    at = [i for i in at if not str(i.get("description", "")).startswith("Zone ")] or at       # an area's own place is a corner of it
    pts = [(i["pos"]["x"], i["pos"]["y"]) for i in at]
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


def _intent_finding(r, parts):
    """A row of the intent gate that is not met ({kind, name, hard, value, limit, refs}) as a finding at its first part."""
    at = next((list(parts[x]["pos"][:2]) for x in r["refs"] if x in parts), None)
    num = all(isinstance(r[k], (int, float)) and not isinstance(r[k], bool) for k in ("value", "limit")) and r["limit"]
    return L.finding("place", f"intent_{r['kind']}:{r['name']}", hard=r["hard"], at=at, refs=r["refs"], limit=r["limit"], value=r["value"],
                     missing=abs(r["value"] - r["limit"]) / abs(r["limit"]) if num else 1.0, action="parts")      # not capped: further off is worse


def intent_check(cons, files):
    """The placement rules of `[intent]` (near, away, edge, region, group, support) as the gate of intent.py judges them: a hard
    row not met is a hard fault.  Judged again only when parts have moved; a row the gate cannot judge it does not fail, and so
    neither does this.  None without an `[intent]` table: there is no rule to break."""
    from . import intent as IT, routediag as RD
    if not IT.enabled(cons):
        return None

    def run(board, scope):
        if scope is not None and not scope.get("refs"):
            return {"findings": [], "scope": {}, "not_checked": []}                     # copper only: the parts stand where they stood
        B = RD.load(board)
        return {"findings": [_intent_finding(r, B["parts"]) for r in IT.check(B, cons, files.spec) if r["met"] is False],
                "scope": None, "not_checked": []}
    return L.Check("intent", run)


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


def _given(cons, budget):
    """The seconds an engine run gets: its own, or what is left of the loop's when that is less."""
    return min(float(cons["flow"]["autoroute"].get("seconds", 120)), budget.left())


def _scoped(files, cons, seed, budget, board, **scope):
    """A scoped lay of `board` into a new file. -> (path, record) or (None, record)."""
    from . import scoperoute as SR
    out, c = files.new(), _seeded(cons, seed)
    _built()
    with budget.limit(_given(c, budget)):
        r = SR.run(board, out, c, rip=True, work=files.work, budget_s=budget.left(), **scope)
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


def _built():
    """The engine compiled before a step's timer starts: a first build can take longer than a short step is given, and the timer
    would end the compiler with the step."""
    from . import autoroute as AR
    AR.binary()


def _ready(log):
    """The engine built before the loop's time starts: a first short run is not spent on the compiler.  Without a compiler the
    step that needs the engine says so."""
    try:
        _built()
    except L.FAILS as e:
        log(f"loop: the engine is not built: {e}")


def _whole(files, cons, seed, budget, board):
    from . import autoroute as AR
    out, c = files.new(), _seeded(cons, seed)
    _built()
    with budget.limit(_given(c, budget)):
        r = AR.repair(board, out, c, files.work, budget_s=budget.left())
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


def _row(report, board, f):
    """KiCad's own row of a finding: its text says what the finding does not carry."""
    for v in report(board).get("violations") or []:
        if v.get("type") == f["rule"] and sorted(str(i.get("uuid", "")) for i in v.get("items") or []) == f["items"]:
            return v
    return None


def _thermal(b, row):
    """The pad, the filled area and the layer of a row about too few spokes."""
    ids = {str(i.get("uuid", "")) for i in row.get("items") or []}
    pads = [p for fp in b.GetFootprints() for p in fp.Pads() if p.m_Uuid.AsString() in ids]
    zones = [z for z in b.Zones() if z.m_Uuid.AsString() in ids]
    m = _LAYER.search(str(row.get("description", "")))
    layer = b.GetLayerID(m.group(1)) if m else -1
    if not pads or not zones or layer < 0 or not pads[0].IsOnLayer(layer):
        return None
    return pads[0], zones[0], layer


def _far(p, item, layer, hole):
    """Distance in mm from the point `p` to the copper of a track, a hole or a pad (a pad as its box: never too small).  What has
    a hole counts as `hole` mm nearer: the room a hole asks for beyond the room copper asks for."""
    import pcbnew
    mm = pcbnew.ToMM
    if item.GetClass() == "PCB_VIA":
        c = item.GetPosition()
        return math.dist(p, (mm(c.x), mm(c.y))) - mm(item.GetWidth(layer)) / 2 - hole
    if item.GetClass() == "PAD":
        bb = item.GetBoundingBox()
        dx = max(mm(bb.GetLeft()) - p[0], 0, p[0] - mm(bb.GetRight()))
        dy = max(mm(bb.GetTop()) - p[1], 0, p[1] - mm(bb.GetBottom()))
        return math.hypot(dx, dy) - (hole if item.HasHole() else 0.0)
    a, c = item.GetStart(), item.GetEnd()
    ax, ay, cx, cy = mm(a.x), mm(a.y), mm(c.x), mm(c.y)
    n = (cx - ax) ** 2 + (cy - ay) ** 2
    k = 0.0 if not n else max(0.0, min(1.0, ((p[0] - ax) * (cx - ax) + (p[1] - ay) * (cy - ay)) / n))
    return math.dist(p, (ax + k * (cx - ax), ay + k * (cy - ay))) - mm(item.GetWidth()) / 2


def _foreign(b, pad, layer):
    """The copper of other nets near the pad on its layer and the fills of other nets there, each with the room in mm that a
    track of the pad's net has to keep from it."""
    import pcbnew
    near = pad.GetBoundingBox()
    near.Inflate(pcbnew.FromMM(SPOKE_REACH_MM + 1.0))
    least = max(pad.GetOwnClearance(layer), b.GetDesignSettings().m_MinClearance)
    room = lambda i: pcbnew.ToMM(max(least, i.GetOwnClearance(layer)))                                                      # noqa: E731
    other = lambda i: i.GetNetCode() != pad.GetNetCode() and i.IsOnLayer(layer) and near.Intersects(i.GetBoundingBox())    # noqa: E731
    items = [t for t in b.GetTracks() if other(t)] + [p for fp in b.GetFootprints() for p in fp.Pads() if other(p)]
    fills = [z for z in b.Zones() if z.GetNetCode() != pad.GetNetCode() and z.IsOnLayer(layer) and not z.GetIsRuleArea()]
    return [(i, room(i)) for i in items], [(z.GetFilledPolysList(layer), pcbnew.ToMM(max(least, z.GetLocalClearance() or 0))) for z in fills]


def _blocked(way, w, items, fills, layer, hole):
    """Whether a track of width `w` along the points `way` comes nearer to other copper than it may; `hole`: what a hole asks."""
    import pcbnew
    V = lambda p: pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1]))                       # noqa: E731
    return any(_far(p, i, layer, max(0.0, hole - room)) < w / 2 + room for i, room in items for p in way) or \
        any(f.Contains(V(p), -1, pcbnew.FromMM(w / 2 + room)) for f, room in fills for p in way)


def _spokes(b, pad, zone, layer):
    """Straight ways from the middle of the pad into the copper of its area where no spoke is and no other copper is nearer than
    the rules allow, the shortest first: [(x, y)] in mm, the far ends."""
    import pcbnew
    V = lambda p: pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1]))                       # noqa: E731
    fill, hole = zone.GetFilledPolysList(layer), pcbnew.ToMM(b.GetDesignSettings().m_HoleClearance)
    c = (pcbnew.ToMM(pad.GetPosition().x), pcbnew.ToMM(pad.GetPosition().y))
    w = min(pcbnew.ToMM(zone.GetThermalReliefSpokeWidth()), pcbnew.ToMM(min(pad.GetSize().x, pad.GetSize().y)))
    items, fills = _foreign(b, pad, layer)
    step, out = 0.02, []
    rs = [i * step for i in range(1, int(SPOKE_REACH_MM / step))]
    for k in range(SPOKE_TURNS):
        ux, uy = math.cos(2 * math.pi * k / SPOKE_TURNS), math.sin(2 * math.pi * k / SPOKE_TURNS)
        at = lambda r: (c[0] + r * ux, c[1] + r * uy)                                             # noqa: E731
        left = next((r for r in rs if not pad.HitTest(V(at(r)))), None)
        met = next((r for r in rs if left is not None and r >= left and fill.Contains(V(at(r)))), None)
        if met is None or met - left < 3 * step:                       # no copper of the area that way, or a spoke is there already
            continue
        end = met + w / 2 + step
        way = [at(r) for r in rs if r <= end] + [at(end)]
        if not fill.Contains(V(at(end))) or _blocked(way, w, items, fills, layer, hole):
            continue
        out.append((round(end, 6), k, at(end)))
    return [e for _, _, e in sorted(out)]


def _own_track(b, pad, layer):
    """Whether a track of the pad's net begins on the pad: it reaches its net without the filled area."""
    return any(t.GetClass() == "PCB_TRACK" and t.GetNetCode() == pad.GetNetCode() and t.GetLayer() == layer and
               (pad.HitTest(t.GetStart()) or pad.HitTest(t.GetEnd())) for t in b.GetTracks())


def _spoke(b, pad, zone, layer, end):
    import pcbnew
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pad.GetPosition())
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(end[0]), pcbnew.FromMM(end[1])))
    t.SetWidth(min(zone.GetThermalReliefSpokeWidth(), pad.GetSize().x, pad.GetSize().y))
    t.SetLayer(layer)
    t.SetNet(pad.GetNet())
    b.Add(t)


def join_thermal(files, report):
    """A pad with too few spokes into its filled area gets an own spoke: a short track from its middle into the area where there
    is room, the shortest first.  A pad that reaches its net by an own track is, as the last way, taken off the area; at once when
    the copper it touches there hangs on this pad alone (a pocket, which goes with the next fill).  Never a pad with copper on more
    than one layer: the switch is the pad's on all of them, and its good spokes on the other layers would go with it."""
    def run(board, f, v, room):
        import pcbnew
        from . import gaps as GP
        row = _row(report, board, f) if f["rule"] == "starved_thermal" else None
        if row is None or v >= VARIATIONS:
            return None
        b = pcbnew.LoadBoard(board)
        found = _thermal(b, row)
        if found is None:
            return None
        pad, zone, layer = found
        name = f"{pad.GetParentFootprint().GetReference()}.{pad.GetNumber()}"
        pocket = "isolated island" in row["description"]
        ways = [] if pocket else _spokes(b, pad, zone, layer)[:VARIATIONS - 1]
        ways += [None] * (_own_track(b, pad, layer) and len(list(pad.GetLayerSet().CuStack())) == 1)
        if v >= len(ways):
            return None
        if ways[v] is None:
            pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_NONE)
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
            note = f"{name} has its own track{' and of its area only a pocket' if pocket else ' and no room for a spoke'}: taken off the area"
        else:
            _spoke(b, pad, zone, layer, ways[v])
            note = f"{name}: own spoke to ({ways[v][0]:.2f}, {ways[v][1]:.2f})"
        out = files.new()
        GP._sidecars(board, out)
        b.Save(out)
        bb, m = pad.GetBoundingBox(), pcbnew.FromMM(SPOKE_REACH_MM)
        box = [pcbnew.ToMM(x) for x in (bb.GetLeft() - m, bb.GetTop() - m, bb.GetRight() + m, bb.GetBottom() + m)]
        return {"board": out, "changed": {"nets": [pad.GetNetname()], "box": box}, "note": note}
    return L.Repair("adjust", "thermal", run, kinds=("making",))


def _to_area(b, f, pours):
    """The straight ways from the open pads of a supply into the fill of an area of their net on their own layer, shortest first:
    [(mm, pad, area, layer, end)]."""
    import pcbnew
    pads = [p for fp in b.GetFootprints() for p in fp.Pads() if p.m_Uuid.AsString() in f["items"] and p.GetNetname() in pours]
    ways = []
    for n, pad in enumerate(pads):
        c = (pcbnew.ToMM(pad.GetPosition().x), pcbnew.ToMM(pad.GetPosition().y))
        for k, z in enumerate(b.Zones()):
            if z.GetIsRuleArea() or z.GetNetname() != pad.GetNetname():
                continue
            for layer in z.GetLayerSet().Seq():
                if pad.IsOnLayer(layer) and z.HasFilledPolysForLayer(layer):
                    ways += [(round(math.hypot(e[0] - c[0], e[1] - c[1]), 6), n, k, layer, pad, z, e) for e in _spokes(b, pad, z, layer)]
    return [(d, pad, z, layer, e) for d, _, _, layer, pad, z, e in sorted(ways, key=lambda w: w[:4])]


def join_area(files):
    """An open pad of a supply that has a filled area of its net beside it on its own layer gets an own short track into that
    area, the shortest free way first.  (A scoped lay never lays a net that owns an area.)"""
    def run(board, f, v, room):
        import pcbnew
        from . import gaps as GP
        pours = files.pours(board)
        if f["kind"] != "open" or v >= VARIATIONS or not set(f["nets"]) & pours:
            return None
        b = pcbnew.LoadBoard(board)
        ways = _to_area(b, f, pours)
        if v >= len(ways):
            return None
        d, pad, zone, layer, end = ways[v]
        _spoke(b, pad, zone, layer, end)
        out = files.new()
        GP._sidecars(board, out)
        b.Save(out)
        bb, m = pad.GetBoundingBox(), pcbnew.FromMM(SPOKE_REACH_MM)
        box = [pcbnew.ToMM(x) for x in (bb.GetLeft() - m, bb.GetTop() - m, bb.GetRight() + m, bb.GetBottom() + m)]
        name = f"{pad.GetParentFootprint().GetReference()}.{pad.GetNumber()}"
        return {"board": out, "changed": {"nets": [pad.GetNetname()], "box": box}, "note": f"{name}: own track of {d:.2f} mm into its area"}
    return L.Repair("net", "to-area", run, kinds=("open",))


def _bare(board, out):
    """`board` without its unlocked tracks -> `out`.  Its copper areas stay: on the input board they are the user's, and whether
    they can be laid again is for the engine to say (it refuses a board whose areas it would lose)."""
    import pcbnew
    from . import gaps as GP
    b = pcbnew.LoadBoard(board)
    for t in [t for t in b.GetTracks() if not t.IsLocked()]:
        b.Delete(t)
    if len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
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
        files.start(tmp)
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
        files.start(tmp)
        return {"board": tmp, "changed": None, "note": note.rstrip(", ")}
    return L.Repair("placement", "fastplace-seed", run)


def _push(mover, other, turn):
    """The step that takes footprint `mover` away from `other` until their courtyard boxes are GAP_MM apart, along the line of
    their centres (`turn`: across it)."""
    import pcbnew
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
    return pcbnew.VECTOR2I(int(math.copysign(step, dx)) if along_x else 0, 0 if along_x else int(math.copysign(step, dy)))


def _wanted(f):
    """{net: mm} when the finding says how wide its nets have to be."""
    wide = f["rule"] == "track_width" or "WIDTH" in f["rule"].upper()
    return {n: float(f["limit"]) for n in f["nets"]} if wide and isinstance(f["limit"], (int, float)) and 0 < f["limit"] <= 10 else {}


def _along(sc, nets, box, margin):
    """`box` grown round all pads and copper of the nets that may be laid whole, and then round every track that crosses it: the
    engine takes out only what lies wholly in its window."""
    import pcbnew
    from . import coplace as CP, scoperoute as SR
    mm = lambda t: [pcbnew.ToMM(v) for b in (t.GetBoundingBox(),) for v in (b.GetLeft(), b.GetTop(), b.GetRight(), b.GetBottom())]     # noqa: E731
    hull = lambda bs: (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))                       # noqa: E731
    own = [t for n in nets if n not in sc.kept for _, t in sc.tracks.get(n, ())]
    own += [p for f in sc.b.GetFootprints() for p in f.Pads() if p.GetNetname() in nets and p.GetNetname() not in sc.kept]
    box = hull([box] + [CP._grown(mm(t), margin) for t in own])
    cross = [mm(t) for n, ts in sc.tracks.items() if n and n not in sc.kept for _, t in ts if not t.IsLocked()]
    return hull([box] + [CP._grown(b, 0.01) for b in cross if not SR._apart(b, box)])


def _window(files, cons, seed, budget, board, f, margin, whole=False, **kw):
    """The engine for parts and copper on a window round the finding, `whole`: round all of its nets. -> its record, or None; what it
    answered goes to files.said and, one line each, to coplace.jsonl in the work folder."""
    from . import coplace as CP
    nets = sorted(f["nets"]) + sorted({n for g in f.get("made") or () for n in g["nets"]} - set(f["nets"]))
    if not f["box"] or not nets:
        return None
    b, out, secs = [f["box"]] + [g["box"] for g in f.get("made") or () if g["box"]], files.new(), min(WINDOW_S, budget.left())
    box = min(x[0] for x in b) - margin, min(x[1] for x in b) - margin, max(x[2] for x in b) + margin, max(x[3] for x in b) + margin
    if whole:
        box = _along(files.scene(board, cons), nets, box, margin)
    with budget.limit(secs):
        r = CP.cure(files.scene(board, cons), out, box, nets, files.work, _wanted(f), secs=secs, seed=seed, **kw)
    said = {k: r[k] for k in ("status", "why", "moved", "kept", "still", "refused_moves") if r.get(k)}
    good = "result" in r and not r["result"]["open"] + r["result"]["clash"] and not r["kept"] and (r["status"] == "cured" or not r["result"]["kept"])
    if r["status"] == "nothing" and r["result"].get("cut") not in (None, "none"):
        said["why"] = f"the window ran out of time ({r['result']['time']:.0f} s), it may still be curable"
    files.said[L.key(f)] = dict(said, clean=good, box=box)
    with open(os.path.join(files.work, "coplace.jsonl"), "a") as g:
        g.write(json.dumps(dict(said, finding=L.key(f), **{k: r[k] for k in ("box", "start", "result", "written") if k in r})) + "\n")
    return dict(r, board=out) if r["status"] == "cured" else None


def _windows(files, cons, seed, budget, board, group, margin, **kw):
    """One window after the other, each on the board the one before left; of those the longest row that KiCad finds no new hard
    fault in. -> a step for the loop, or None when none cured anything."""
    from . import coplace as CP, scoperoute as SR
    if not CP.binary():
        return None
    row, clean = [{"board": board, "changed": {"refs": [], "nets": []}, "box": None}], []
    for f in group:
        if any(set(f["nets"]) <= nets and f["box"] and SR.within(box, [f["box"][:2], f["box"][2:]]) for nets, box in clean):
            continue                                                   # a window before has left these nets without a fault here
        r = _window(files, cons, seed, budget, row[-1]["board"], f, margin, **kw)
        said = files.said.get(L.key(f), {})
        if said.get("clean"):
            clean.append((set(f["nets"]), said["box"]))
        row += [r] if r else []
        if budget.left() <= 5.0:
            break
    if len(row) == 1:
        return None
    k = _unbroken(files, row)
    for r in row[1:]:
        if r["board"] != row[k]["board"]:
            files.discard(r["board"])
    took = row[1:k + 1]
    nets, refs = ({x for r in took for x in r["changed"][what]} for what in ("nets", "refs"))
    box = [fn(r["box"][i] for r in took) for i, fn in enumerate((min, min, max, max))]
    return {"board": row[k]["board"], "changed": {"refs": sorted(refs), "nets": sorted(nets), "box": box},
            "note": f"{', '.join(sorted(refs)) or 'no part'} moved, {len(nets)} net(s) laid, {len(took)} window(s)"}


def _unbroken(files, row):
    """The number of the last board of `row` that has no hard fault the first one lacks, found by halving; at least 1: what a single
    window breaks is for the loop to see and to write down.  A pad that a move left with too few spokes gets its spoke first."""
    report = kicad_reports(files)
    hard = lambda b: {L.key(f): f for f in report_findings(report(b)) if f["hard"]}                # noqa: E731
    was = hard(row[0]["board"])

    def fresh(r):
        new = {k: f for k, f in hard(r["board"]).items() if k not in was}
        for k, v in [(k, v) for k, f in new.items() if f["rule"] == "starved_thermal" for v in range(VARIATIONS)]:
            f = hard(r["board"]).get(k)
            res = join_thermal(files, report).run(r["board"], f, v, []) if f else None
            if res and len(now := {k: g for k, g in hard(res["board"]).items() if k not in was}) < len(new):
                files.discard(r["board"])
                r["board"], new = res["board"], now
            elif res:
                files.discard(res["board"])
        return new
    if not fresh(row[-1]):
        return len(row) - 1
    good, bad = 0, len(row) - 1
    while bad - good > 1:
        k = (good + bad) // 2
        good, bad = (k, bad) if not fresh(row[k]) else (good, k)
    return max(good, 1)


def lay_through(files, cons, seed, budget):
    """The nets of a finding and of the nearest like it joined on the copper that is there, a window for each finding: what is in the
    way anywhere along them, if it is not locked, is taken out piece by piece and laid again.  No part is moved.  (All in one window
    takes longer: every net asked for has to come out better or equal.)  The variation is the room round the nets."""
    def run(board, f, v, room):
        group = ([f] + f["like"])[:GROUP_WINDOWS << min(f.get("streak", 0), GROUP_GROWS)]
        return _windows(files, cons, seed, budget, board, group, WINDOWS_MM[v], whole=True, steps=0) if v < len(WINDOWS_MM) else None
    return L.Repair("net", "coplace-through", run, "group", MOVES_FOR, PLACING)


def move_parts(files, cons, seed, budget):
    """The small parts in the way of a net moved and the copper they touch laid again in one engine run on a window round the
    finding (coplace.py); the window grows with the variation."""
    def run(board, f, v, room):
        return _windows(files, cons, seed + v, budget, board, [f], WINDOWS_MM[v]) if v < len(WINDOWS_MM) else None
    return L.Repair("parts", "coplace", run, kinds=MOVES_FOR, but=PLACING)


def move_group(files, cons, seed, budget):
    """move_parts for a finding and the nearest that ask for the same cure, a window for each: the engine needs a fraction of a
    second for one, the judge seconds for a board.  Twice as many after every such step that was kept."""
    def run(board, f, v, room):
        group = ([f] + f["like"])[:GROUP_WINDOWS << min(f.get("streak", 0), GROUP_GROWS)]
        return _windows(files, cons, seed, budget, board, group, WINDOWS_MM[0]) if v == 0 and len(group) > 1 else None
    return L.Repair("parts", "coplace-group", run, "group", MOVES_FOR, PLACING)


def push_parts(files, cons, seed, budget, lay=True):
    """Two parts of a finding pushed apart: variation 0 and 1 move one of them along the line of their centres, 2 and 3 across it.
    The copper of the moved part's nets is taken out and laid again (`lay`: the place flow has no copper); a net with a filled
    area keeps its copper, and the part's feeds to such an area move with it.  A part that is locked or held by the constraints
    is never moved."""
    def run(board, f, v, room):
        import pcbnew
        from . import gaps as GP
        if len(f["refs"]) != 2 or v >= 4:
            return None
        b, pours, held = pcbnew.LoadBoard(board), files.pours(board), files.fixed(board, cons)
        fps = [b.FindFootprintByReference(r) for r in f["refs"]]
        if None in fps:
            return None
        fps.sort(key=lambda p: (p.GetBoundingBox(False, False).GetArea(), p.GetReference()))       # the smaller one moves first
        mover, other = (fps[0], fps[1]) if v % 2 == 0 else (fps[1], fps[0])
        files.held[L.key(f)] = sorted(p.GetReference() for p in fps if p.IsLocked() or p.GetReference() in held)
        if mover.GetReference() in files.held[L.key(f)]:
            return None
        step = _push(mover, other, turn=v >= 2)
        for item in [mover] + _feeds(b, mover, pours):
            item.Move(step)
        if files.strays(board, mover):
            return None
        nets = sorted({p.GetNetname() for p in mover.Pads() if p.GetNetname()} - pours)
        for t in [t for t in b.GetTracks() if not t.IsLocked() and t.GetNetname() in nets]:
            b.Delete(t)
        if len(b.Zones()):                                              # also before a lay: one that ends without a board leaves this one
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        moved = files.new()
        GP._sidecars(board, moved)
        b.Save(moved)
        changed = {"refs": [mover.GetReference()], "nets": nets}
        out, r = _scoped(files, cons, seed, budget, moved, nets=nets) if nets and lay else (None, {"status": "not laid"})
        if out:
            files.discard(moved)
        return {"board": out or moved, "changed": changed, "note": f"{mover.GetReference()} moved, its nets: {r['status']}"}
    return L.Repair("parts", "push-apart", run, kinds=tuple(k for k in L.KINDS if k != "place"))


def _beside(b, f, held, kept=None):
    """The small parts at a finding that may move: its own first, then the nearest.  Those a lock keeps in place go to `kept`."""
    import pcbnew
    if not f["box"]:
        return []                                                      # a fault of a whole net has no place to make room at
    x0, y0, x1, y1 = f["box"]

    def far(fp):
        bb = fp.GetBoundingBox(False, False)
        return math.hypot(max(pcbnew.ToMM(bb.GetLeft()) - x1, 0, x0 - pcbnew.ToMM(bb.GetRight())),
                          max(pcbnew.ToMM(bb.GetTop()) - y1, 0, y0 - pcbnew.ToMM(bb.GetBottom())))
    small = [fp for fp in b.GetFootprints() if len(fp.Pads()) <= ROOM_PADS and far(fp) <= ROOM_MM]
    fast = sorted(fp.GetReference() for fp in small if fp.IsLocked() or fp.GetReference() in held)
    if kept is not None:
        kept += fast
    near = sorted((fp.GetReference() not in f["refs"], round(far(fp), 3), fp.GetReference()) for fp in small if fp.GetReference() not in fast)
    return [b.FindFootprintByReference(r) for _, _, r in near[:ROOM_PARTS]]


def _lane(b, nets):
    """What one more track of the thinnest of `nets` needs between two coppers: its width and its room on both sides."""
    import pcbnew
    w = [t.GetWidth() + 2 * t.GetOwnClearance(t.GetLayer()) for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetname() in nets]
    return max(min(w) if w else 0, pcbnew.FromMM(GAP_MM))


def _feeds(b, part, pours):
    """What moves with a part: the tracks that go from its pads on a net with a filled area straight to a hole, and those holes.
    A scoped lay never lays such a net, so the feed of a moved part would stay behind."""
    vias = {(v.GetPosition().x, v.GetPosition().y, v.GetNetCode()): v for v in b.GetTracks() if v.GetClass() == "PCB_VIA" and not v.IsLocked()}
    out = {}
    for p in [p for p in part.Pads() if p.GetNetname() in pours]:
        for t in [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetCode() == p.GetNetCode() and p.IsOnLayer(t.GetLayer())]:
            for near, end in ((t.GetStart(), t.GetEnd()), (t.GetEnd(), t.GetStart())):
                v = vias.get((end.x, end.y, t.GetNetCode()))
                if v is not None and p.HitTest(near) and not t.IsLocked():
                    out[t.m_Uuid.AsString()], out[v.m_Uuid.AsString()] = t, v
    return [out[k] for k in sorted(out)]


def _shift(b, part, f, across, pours):
    """Move `part` with its feeds away from the place of the finding by one lane: along the axis in which it lies less far from
    that place (a track squeezed past its side gets room), `across`: along the other."""
    import pcbnew
    c = part.GetBoundingBox(False, False).Centre()
    dx = pcbnew.ToMM(c.x) - (f["box"][0] + f["box"][2]) / 2
    dy = pcbnew.ToMM(c.y) - (f["box"][1] + f["box"][3]) / 2
    step = _lane(b, set(f["nets"]) - pours)
    along_y = (abs(dy) <= abs(dx)) != across
    vec = pcbnew.VECTOR2I(0, int(math.copysign(step, dy or 1))) if along_y else pcbnew.VECTOR2I(int(math.copysign(step, dx or 1)), 0)
    for item in [part] + _feeds(b, part, pours):
        item.Move(vec)


def make_room(files, cons, seed, budget):
    """A small part beside a finding shifted by the room one more track needs, its feeds to the filled areas with it; the copper
    of its other nets and of the finding's nets is taken out and laid again.  Variation 2k and 2k + 1: the k-th nearest part along
    the one and the other axis.  A part that is locked or held by the constraints is never shifted."""
    def run(board, f, v, room):
        import pcbnew
        from . import gaps as GP
        b, pours = pcbnew.LoadBoard(board), files.pours(board)
        fast = []
        near = _beside(b, f, files.fixed(board, cons), fast)
        files.held[L.key(f)] = fast
        if v >= 2 * len(near):
            return None
        part = near[v // 2]
        _shift(b, part, f, bool(v % 2), pours)
        if files.strays(board, part):
            return None
        own = {p.GetNetname() for p in part.Pads() if p.GetNetname()}
        nets = sorted((own | set(f["nets"])) - pours)
        for t in [t for t in b.GetTracks() if not t.IsLocked() and t.GetNetname() in nets]:
            b.Delete(t)
        if len(b.Zones()):                                              # also before a lay: one that ends without a board leaves this one
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        moved = files.new()
        GP._sidecars(board, moved)
        b.Save(moved)
        out, r = _scoped(files, cons, seed, budget, moved, nets=nets) if nets else (None, {"status": "not laid"})
        if out:
            files.discard(moved)
        changed = {"refs": [part.GetReference()], "nets": sorted(own | set(f["nets"]))}
        return {"board": out or moved, "changed": changed, "note": f"{part.GetReference()} shifted to make room, {len(nets)} net(s): {r['status']}"}
    return L.Repair("parts", "make-room", run, kinds=COPPER)


def _not_for_crossed(files, cons, repair):
    """The local repair `repair`, not asked for a fault between pairs whose order at their two parts makes them cross: the fault is
    left with that reason, and the time goes to the others."""
    def run(board, f, v, room):
        why = files.crossed(board, cons, f)
        if why:
            files.said[L.key(f)] = {"why": why}
            return None
        if repair.scope == "group":
            f = dict(f, like=[g for g in f["like"] if not files.crossed(board, cons, g)])
        return repair.run(board, f, v, room)
    return repair._replace(run=run)


def today(cons, files, origin, budget):
    """The pieces this tree has."""
    seed = int(L.config(cons).get("seed", 1))
    files.start(origin)
    report = kicad_reports(files)
    own = native_check(cons) or kicad_check(report, "drc", final=False)
    checks = [own, signoff_check(cons, files.work), silk_check(cons), look_check(files), cost_check(), intent_check(cons, files), kicad_check(report)]
    checks = [c for c in checks if c is not None]
    repairs = [fit_silk(files, cons), join_thermal(files, report), join_area(files), lay_through(files, cons, seed, budget),
               lay_group(files, cons, seed, budget), lay_nets(files, cons, seed, budget), lay_area(files, cons, seed, budget), lay_all(files, cons, seed, budget, "supplies"),
               move_group(files, cons, seed, budget), move_parts(files, cons, seed, budget), push_parts(files, cons, seed, budget),
               make_room(files, cons, seed, budget), other_start(files, cons, seed, budget, origin),
               lay_all(files, cons, seed, budget, L.OPTIMIZE, top=10 ** 6)]
    repairs = [_not_for_crossed(files, cons, r) if r.rung in ("net", "area", "parts") else r for r in repairs]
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
    files.start(origin)
    checks = [c for c in (intent_check(cons, files), parts_check(kicad_reports(files))) if c is not None]
    return L.Pieces(files, checks, [push_parts(files, cons, seed, budget, lay=False), other_placement(files, cons, origin)])


# ----------------------------------------------------------------------------------------------------------------- command

def _input(board, cons, project=None, spec=None):
    """What a run is started from: the board, the project and rules files beside it (or beside `project`), the spec the placement
    rules are judged with and the constraints but the time and the threads, which never change a result.  A stored state of other
    rules is not continued."""
    c = copy.deepcopy(cons)
    for k in ("seconds", "threads"):
        c.get("flow", {}).get("loop", {}).pop(k, None)
    h = hashlib.sha1(json.dumps([c, spec], sort_keys=True, default=str).encode())
    for p in [board] + [os.path.splitext(project or board)[0] + ext for ext in SIDECARS]:
        h.update(p[-10:].encode())
        if os.path.exists(p):
            with open(p, "rb") as f:
                h.update(hashlib.sha1(f.read()).digest())
    return h.hexdigest()


def _rough(files, board, r):
    """The engine's last lay with its rule errors still in it, when the loop ranks that better than the bare board: the errors
    are findings like any other."""
    from . import autoroute as AR, gaps as GP
    sol = os.path.join(files.work, "autoroute.sol")
    if r.get("status") != "not clean" or not os.path.exists(sol):
        return None
    out, report = files.new(), kicad_reports(files)
    GP._sidecars(board, out)
    AR.apply(board, sol, out, r.get("kept", ()))
    hard = lambda b: L.rank({"kicad": {"findings": [f for f in report_findings(report(b)) if f["hard"]], "not_checked": [], "cost": 0.0}})   # noqa: E731
    if hard(out) < hard(board):                          # as the loop ranks: a short or an open less outweighs narrow gaps
        return out
    files.discard(out)
    return None


def _heavy(hard, seconds):
    """What to say when the start has more hard faults than the repairs can clear in the time, or None.  Not refused: the best board
    is still worth having."""
    if hard <= CURES_PER_S * seconds:
        return None
    return (f"the start has {hard} hard faults; the repairs clear at most about {CURES_PER_S:g} a second, so {seconds:.0f} s are not enough for them: "
            f"a longer first lay ([flow.autoroute] seconds) or a better placement comes first")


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
        if not out and r.get("stopped"):
            log("loop: the first lay ended because its time was used up, not because the board cannot be laid: [flow.autoroute] seconds")
        rough = None if out else _rough(files, board, r)
        if rough:
            log("loop: no clean first lay; starting from the last one, its rule errors are findings")
            files.heavy = _heavy(sum(f["hard"] for f in report_findings(kicad_reports(files)(rough))), budget.left())
            if files.heavy:
                log("loop: " + files.heavy)
        return out or rough or board
    return make


def _name_locks(files, rec):
    """A fault that is left and whose room a lock keeps shut names the parts that lock holds; one the engine for parts and copper
    refused says why."""
    for f in rec["left"]:
        if files.held.get(f["key"]):
            f["held"] = files.held[f["key"]]
        if files.said.get(f["key"], {}).get("why"):
            f["refused"] = files.said[f["key"]]["why"]


def command(board, out, cons, pieces=today, log=None, spec=None):
    """`route --board B --out O` with `[flow.loop] enable`: lay, then repair until every check passes.  -> exit code, 0 only for
    PASSED.  The record goes to <out>.route.json; state, what was learned and the escapes lie in <out>.loop/.
    `pieces(cons, files, origin, budget)` -> the pieces to run with."""
    log = log or (lambda m: print("  " + m.rstrip(), flush=True))
    stem, cfg = os.path.splitext(out)[0], L.config(cons)
    if os.path.abspath(out) == os.path.abspath(board):
        print("route: --out must be another file than --board")
        return 1
    _unlink((out, stem + ".route.json", stem + ".review-request.md"))         # what an earlier run left is not this run's result
    _ready(log)
    files, budget = Files(stem + ".loop", spec), Budget(cfg.get("seconds", 600))
    lp = L.Loop(pieces(cons, files, board, budget), seconds=cfg.get("seconds", 600), seed=int(cfg.get("seed", 1)),
                store=L.FileStore(os.path.join(files.work, "state.json")), log=log, notes=files.held)
    rec = lp.run(_first(files, cons, board, budget, log), input=_input(board, cons, spec=spec))
    aside(rec["board"], out, print, origin=board)
    files.save(rec["board"], out, origin=board)
    for name in ("learned", "escapes"):
        with open(os.path.join(files.work, name + ".json"), "w") as f:
            json.dump(rec[name], f, indent=1)
    _name_locks(files, rec)
    with open(stem + ".route.json", "w") as f:
        json.dump({"loop": dict(rec, board=out, heavy_start=files.heavy)}, f, indent=1, default=str)
    if rec["state"] == L.PASSED:
        from . import critique as CQ
        CQ.request(out, stem + ".review-request.md", beside=board)
    for u in rec["not_checked"]:
        print(f"route: not checked: {u.get('check')}: needs {u.get('missing_input')}")
    for f in rec["left"][:20]:
        print(f"route: left: {'hard' if f['hard'] else 'soft'} {f['key']} at {f['at']}" + (f" (proof: {f['proof']})" if f.get("proof") else "")
              + (f" (held in place beside it: {', '.join(f['held'])})" if f.get("held") else "") + (f" (not repaired: {f['refused']})" if f.get("refused") else ""))
    print(f"route: loop {rec['state']} after {rec['rounds']} round(s), {rec['seconds']:.0f} s -> {out}"
          + ("; review request written" if rec["state"] == L.PASSED else f"; next: {rec['next']}"))
    if files.heavy and rec["exit"]:
        print("route: " + files.heavy)
    return rec["exit"]


def stage_step(board, cons, project=None, log=None, spec=None):
    """The hook of the placement stages: nothing without `[flow.loop] enable`.  The placement in `board` is repaired in its place until
    KiCad finds no part too close and no hard rule of `[intent]` is broken.  -> the record (also <board>.loop/record.json) or None;
    `record["exit"]` is 0 only for PASSED."""
    if not L.config(cons).get("enable"):
        return None
    log = log or (lambda m: print("  " + m.rstrip(), flush=True))
    stem, cfg = os.path.splitext(board)[0], L.config(cons)
    files, budget = Files(stem + ".loop", spec), Budget(cfg.get("seconds", 600))

    def start():
        p = files.new()
        put(board, p, sidecars=project or board)
        return p
    lp = L.Loop(placing(cons, files, board, budget), seconds=cfg.get("seconds", 600), seed=int(cfg.get("seed", 1)),
                store=L.FileStore(os.path.join(files.work, "place-state.json")), log=log, notes=files.held)
    rec = lp.run(start, input=_input(board, cons, project, spec))
    _name_locks(files, rec)
    if files.digest(rec["board"]) != files.digest(board):
        put(rec["board"], board, sidecars=board)                     # the board alone: its project file is the user's
    with open(os.path.join(files.work, "record.json"), "w") as f:
        json.dump(rec, f, indent=1, default=str)
    print(f"place: loop {rec['state']} after {rec['rounds']} round(s), {rec['seconds']:.0f} s"
          + ("" if rec["state"] == L.PASSED else f"; left {len(rec['left'])}; next: {rec['next']}"), flush=True)
    return rec
