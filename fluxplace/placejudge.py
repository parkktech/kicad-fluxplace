"""tournament: several placements of the whole board compete, and the router is the judge.

Why: the annealing engine (fastplace.py) prices a placement with an estimate; whether it can be routed is only known when it is routed.
Here every candidate that passes the cheap checks is laid by the whole-board router (autoroute.py) in memory, with a short budget, and
the candidates are ranked by what was measured:

  1. hard faults = 0 first: conflicts, sealed pins, open connections and rule errors of the router, and placement rules that are missed
  2. supply widths met
  3. board area
  4. vias, then track length

Candidates = ways to weigh the price (VARIANTS) x where the search begins (the board as it is, or parts scattered) x seeds x outlines.
The engine runs them at once; what breaks a rule is dropped by the engine's own count, then by the cheap part of the gate; the best few
are laid by the router, one thread each (so its numbers repeat); the whole gate, the slow part, judges only what can win.  The placement
on the board is a candidate too: the result is never worse than what came in.

With `smallest = true` the outline may shrink (a plain rectangle only): towards the smallest box that still holds everything that may
not move (held parts with their copper, keep-outs, regions, height regions, rule areas).  A smaller outline wins only when a placement
in it passed every rule AND was routed with zero hard faults; a size that was not routed is never claimed.

  [flow.fastplace]
  enable = true
  tournament = true          # or the table below
  smallest = true            # allow a smaller outline
  [flow.fastplace.tournament]
  variants = ["plain", "uncrossed", "open", "tight"]
  begin = ["board", "fresh"] # where the searches begin; "spring" may be named
  seeds = 1                  # per variant and beginning
  rounds = 3                 # further rounds (other seeds, longer search) while no placement is routed clean and passes the whole gate
  finalists = 8              # how many placements per outline are routed at most (default: `threads`, one thread each)
  seconds = 8                # the engine's search per outline (default: 0.08 s per movable part, 1 s at least, `seconds` above at most)
  route_seconds = 20         # the router's budget for one of them
  sizes = 5                  # how many smaller outlines are tried
  kicad = true               # the winner is routed in full and KiCad's own check reads the result (default); false = the router's word
  check_seconds = 60         # the router's budget for that

The winner is checked as written: the gate on the file, the router's input of the file against the one that was judged, and (unless
`kicad = false`) a full route of the file with KiCad's design rule check on it.  A smaller outline with an error there is not taken; in
the outline as it is, the best placement KiCad passes wins, and when it passes none the best by the router's numbers stays with KiCad's
findings in the record.  The record names the winner with its measured numbers and every loser with the reason.
"""
import concurrent.futures as CF
import glob
import hashlib
import json
import os
import re
import shutil
import tempfile
import time

from . import fastplace as F

# name: (channel room, mm per crossed pair of connections, pin escape room) as multiples of the plain price
VARIANTS = {"plain": (1.0, 0.0, 1.0), "uncrossed": (1.0, 3.0, 1.0), "open": (2.0, 1.5, 3.0), "tight": (0.5, 0.0, 0.5)}
# where a start begins: it improves the placement on the board / scatters every free part first / lays the free parts out by
# their nets and the room on each face first (the engine's spring start)
BEGIN = {"board": 0, "fresh": 2, "spring": 3}
BEGINS = ("board", "fresh")                     # the beginnings of a tournament that names none (`begin`)
FAULTS = ("conflicts", "sealed", "open", "rule_errors", "blind")
PLAIN = "plain step"                            # what the step writes without the tournament: always a finalist
OF_THE_ROUTE = {"starved_thermal"}              # KiCad errors that one route makes and another of the same placement need not
SOFT = ("intent soft", "intent not judged")     # rules that are wishes: counted, never a hard fault


def config(cons):
    t = F.config(cons).get("tournament")
    return t if isinstance(t, dict) else {}


def plain_outline(B):
    """True when the outline is one rectangle along the axes."""
    edge, (x0, y0, x1, y1) = B.get("edge") or [], B["bbox"]
    corners = {(round(p[0], 3), round(p[1], 3)) for s in edge for p in s}
    return len(edge) == 4 and corners == {(round(a, 3), round(b, 3)) for a in (x0, x1) for b in (y0, y1)}


def with_outline(B, box):
    """The model `B` (changed in place, returned) with the rectangle `box` as its outline."""
    import math
    x0, y0, x1, y1 = box
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    B["bbox"], B["edge"], B["diag"] = tuple(box), list(zip(pts, pts[1:] + pts[:1])), math.hypot(x1 - x0, y1 - y0)
    return B


def core_box(B, cons, held):
    """The smallest rectangle the outline may shrink to: everything that may not move stays inside with its clearances.
    -> (x0, y0, x1, y1), or None when nothing holds the outline (then the middle of the board is kept)."""
    from . import budget as BG, intent as IT, legality as LGL
    L = LGL.Legal(B, cons, held)
    em, cem = L.M.em + 1e-3, L.cem + 1e-3
    keep = []
    for r in held:
        p = B["parts"][r]
        c = p["court"]
        keep.append((c[0] - em, c[1] - em, c[2] + em, c[3] + em))
        keep += [(q["x"] - q["ex"] - cem, q["y"] - q["ey"] - cem, q["x"] + q["ex"] + cem, q["y"] + q["ey"] + cem) for q in p["pads"]]
    keep += [tuple(k["rect"]) for k in BG.keepouts(B, cons) if not k.get("owner")]
    keep += [tuple(float(v) for v in k["rect"]) for k in (cons.get("placement") or {}).get("height_region") or [] if k.get("rect")]
    keep += [tuple(float(v) for v in k["rect"]) for k in cons.get("keepout") or [] if isinstance(k, dict) and k.get("rect")]
    for r in IT.items(B, cons)["region"]:
        rect = IT.region_rect(B, r)
        if rect:
            keep.append(tuple(rect))
    for z in B.get("zones") or []:
        if z.get("pts"):
            keep.append((min(p[0] for p in z["pts"]), min(p[1] for p in z["pts"]), max(p[0] for p in z["pts"]), max(p[1] for p in z["pts"])))
    x0, y0, x1, y1 = B["bbox"]
    if not keep:
        return None
    return (max(x0, min(k[0] for k in keep)), max(y0, min(k[1] for k in keep)), min(x1, max(k[2] for k in keep)), min(y1, max(k[3] for k in keep)))


def write_outline(path, box):
    """Replace the Edge.Cuts drawings of the board file `path` by the rectangle `box` (text only)."""
    from . import boardwrite as BW
    with open(path, errors="surrogateescape") as f:
        text = f.read()
    old = [(s, e) for s, e in BW._children(text, 0, len(text)) if text.startswith("(gr_", s) and '(layer "Edge.Cuts")' in text[s:e]]
    if not old:
        raise RuntimeError("no outline drawing to replace")
    x0, y0, x1, y1 = box
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    new = "".join(f'(gr_line (start {a[0]:.4f} {a[1]:.4f}) (end {b[0]:.4f} {b[1]:.4f}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n\t'
                  for a, b in zip(pts, pts[1:] + pts[:1]))
    out, at = [], 0
    for k, (s, e) in enumerate(old):
        out.append(text[at:s] + (new if k == 0 else ""))
        at = e
    with open(path, "w", errors="surrogateescape") as f:
        f.write("".join(out) + text[at:])


# ---------------------------------------------------------------- the router as judge
class Judge:
    """The router's input of the board, written once; a candidate is that text with the pads of the moved parts moved (no board file)."""

    def __init__(self, board, cons, B, held, workdir, project=None):
        from . import autoroute as AR
        self.B, self.cons, self.wd, self.board = B, cons, workdir, board
        self.rules = project or board                                  # the project whose rules count (it may lie elsewhere)
        self.cfg = dict(AR.config(cons))
        self.supplies = bool(self.cfg.get("supplies"))                 # the supplies are planned and laid first: judged as boards (`laid`)
        self.why = None if AR.binary() else "no Rust compiler"
        txt, base = os.path.join(workdir, "judge-base.txt"), os.path.join(workdir, "judge-base.kicad_pcb")
        if not self.why:
            written(board, base, {}, None, self.rules)                 # read with the rules of its project beside it
        r = {} if self.why else AR.export(base, txt, cons)
        self.why = self.why or r.get("refuse")
        if self.why:
            return
        with open(txt) as f:
            self.lines = f.read().splitlines()
        self.layers = sum(1 for ln in self.lines if ln.startswith("LAYER "))
        self.by_ref, self.loops, loose = {}, [], []
        for i, ln in enumerate(self.lines):
            w = ln.split(" ", 2)
            if w[0] == "PAD" and w[1] in ("@copper", "@lock"):
                loose.append(self._box(ln.split(" ")[9:]))
            elif w[0] == "PAD":
                self.by_ref.setdefault(w[1], []).append(i)
            elif w[0] == "AREA":
                loose.append(self._box(ln.split(" ")[4:]))
            elif w[0] == "LOOP":
                self.loops.append(i)
        free = [p["court"] for r, p in B["parts"].items() if r not in held]
        hit = lambda a, b: a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]            # noqa: E731
        # copper drawings and rule areas carry no part name: where one lies on a part that may move, the candidates are written as
        # boards and read by the router's own export (slower, exact)
        self.exact = any(hit(a, c) for a in loose for c in free)

    @staticmethod
    def _box(w):
        v = [float(x) for x in w[1:1 + 2 * int(w[0])]]
        return (min(v[0::2]), min(v[1::2]), max(v[0::2]), max(v[1::2]))

    def text(self, mv, box=None):
        """The router's input after the moves `mv` ({ref: (x, y, angle, flipped)}), in the outline `box`."""
        from . import boardfile as BF
        if self.exact:
            return self.exported(mv, box)
        out = list(self.lines)
        for ref, (x, y, ang, flip) in mv.items():
            p = self.B["parts"][ref]
            (ox, oy), turn = p["pos"], ang - ((180.0 - p["angle"]) % 360.0 if flip else p["angle"])
            for i in self.by_ref.get(ref.replace(" ", "_") or "?", ()):
                w = out[i].split(" ")
                if flip:
                    w[4] = str(int(format(int(w[4]), f"0{self.layers}b")[::-1], 2))
                n = int(w[9])
                xy = [float(v) for v in w[7:9] + w[10:10 + 2 * n]]
                for k in range(0, len(xy), 2):
                    rx, ry = BF._rot((ox - xy[k]) if flip else (xy[k] - ox), xy[k + 1] - oy, turn)
                    xy[k], xy[k + 1] = x + rx, y + ry
                out[i] = " ".join(w[:7] + [f"{v:.4f}" for v in xy[:2]] + [w[9]] + [f"{v:.4f}" for v in xy[2:]])
        if box and tuple(box) != tuple(self.B["bbox"]):
            x0, y0, x1, y1 = box
            out[self.loops[0]] = "LOOP 4 " + " ".join(f"{v:.4f}" for v in (x0, y0, x1, y0, x1, y1, x0, y1))
            out = [ln for i, ln in enumerate(out) if i not in self.loops[1:]]
        return "\n".join(out) + "\n"

    def exported(self, mv, box=None, keep=None):
        """The same through a board file: what the router's own export reads from the written candidate."""
        from . import autoroute as AR
        with tempfile.TemporaryDirectory(prefix="judge-", dir=self.wd) as d:
            cand = keep or os.path.join(d, "cand.kicad_pcb")
            if not keep:
                written(self.board, cand, mv, box if box and tuple(box) != tuple(self.B["bbox"]) else None, self.rules)
            txt = os.path.join(d, "x.txt")
            r = AR.export(cand, txt, self.cons)
            if r.get("refuse"):
                raise RuntimeError("the router refuses the candidate: " + r["refuse"])
            with open(txt) as f:
                return f.read()

    def route(self, text, tag, seconds, threads):
        """A short run of the router on `text`. -> its numbers (`measured`)."""
        from . import autoroute as AR
        d = os.path.join(self.wd, "judge-" + tag)
        os.makedirs(d, exist_ok=True)
        txt, sol = os.path.join(d, "in.txt"), os.path.join(d, "out.sol")
        with open(txt, "w") as f:
            f.write(text)
        r = AR.solve(txt, sol, dict(self.cfg, seconds=seconds, threads=threads), budget_s=seconds)
        shutil.rmtree(d, ignore_errors=True)
        return measured(r)

    def laid(self, mv, box, tag, seconds, threads):
        """The same for a board whose constraints ask for the supplies first (`[flow.autoroute] supplies = true`): the candidate is
        written as a board and laid as the route stage lays it, its heavy supplies planned, laid and measured before any signal
        (the router's own `repair`).  Ranked from its text alone a candidate would be judged without the copper its supplies take."""
        from . import autoroute as AR
        d = os.path.join(self.wd, "judge-" + tag)
        os.makedirs(d, exist_ok=True)
        cand, out = os.path.join(d, "cand.kicad_pcb"), os.path.join(d, "laid.kicad_pcb")
        written(self.board, cand, mv, box if box and tuple(box) != tuple(self.B["bbox"]) else None, self.rules)
        cons = dict(self.cons, flow=dict(self.cons.get("flow") or {}, autoroute=dict(self.cfg, enable=True, seconds=seconds, threads=threads)))
        r = AR.repair(cand, out, cons, d, budget_s=seconds)
        m = measured(r, d)                                             # with the measurement of its supplies, before the folder goes
        shutil.rmtree(d, ignore_errors=True)
        if r.get("status") in ("not applicable", "no Rust compiler", "off"):
            raise RuntimeError("the router refuses the candidate: " + str(r.get("why") or r.get("status")))
        return m


NEEDS = re.compile(r"needs (\d+(?:\.\d+)?) mm\b.*?(?:reaches|,)(?: at least)? (\d+(?:\.\d+)?) mm\b")
UNNAMED = "(not named)"                                   # short supplies the router counts without a line of their own


def lack(said, record=None):
    """The share of its width a short supply lacks, 0 to 1.  `said`: the router's own words of it (`needs X mm, reaches Y mm`,
    `needs X mm for T K, Y mm measured`); `record`: the measurement of that supply the words were made from, where it is at
    hand ({"sets": [..]} of the supply planner's judge).  The words are rounded to a tenth of a millimetre and a supply is short
    from a twentieth of a per cent, so the widths are taken from the record whenever its tightest set is the one the words name;
    without it they are the ones in the words.  A width that prints as all there is short by less than the print shows: half
    its last digit.  Words without both widths, or short for another reason than its width (its vias, a current that is not
    known), count as the whole: nothing is read into them."""
    text = str(said)
    m = NEEDS.search(text)
    if not m or (text.startswith("NOT ") and not text.startswith("NOT MET (width)")) or " vias at a layer change" in text:
        return 1.0
    need, got, step = float(m.group(1)), float(m.group(2)), 10.0 ** -len(m.group(2).partition(".")[2])
    sets = [d for d in (record or {}).get("sets") or [] if "need_mm" in d and "reached_mm" in d]
    if sets:
        t = min(sets, key=lambda d: (d["carried"] / d["amps"] if d.get("amps") else 1.0, -d.get("amps", 0.0)))   # as the words choose it
        if (f"{t['need_mm']:.1f}", f"{t['reached_mm']:.1f}") == (m.group(1), m.group(2)):
            need, got, step = t["need_mm"], t["reached_mm"], 0.01      # the measurement writes hundredths
    if not need > 0.0 or not got > 0.0:
        return 1.0
    return round(1.0 - got / need if got < need else min(1.0, step / 2.0 / need), 4)


def records(r, work):
    """{supply: its measurement} behind the words of the run `r`, read from the folder `work` the router laid it in: the last
    measurement of the supply planner's judge.  {} when the run has no plan of the supplies or the file cannot be read."""
    path = os.path.join(work or "", "supplymeasure.out")
    if not (work and r.get("supplies") and os.path.exists(path)):
        return {}
    try:
        from . import supplyplan as SP
        return SP._measured(path)
    except (ImportError, OSError, ValueError, KeyError):
        return {}


def measured(r, work=None):
    """The numbers of one run of the router (the result of its `solve` or of its `repair`) as the ranking reads them: `faults`
    (hard: its own count, and every reason a plan of the supplies fails), `widths` (supplies narrower than their current needs:
    the router's own count `width_short`, and each supply a plan laid that does not measure as met), `lacks` (how much each is
    short: {supply: the share of its width it lacks}, see `lack`; with the measurement in `work` from its numbers), `branches`
    (the same for every short track of a supply, most first: the router writes one line per track and a supply can have several),
    `worst` and `lack` (the largest of the branches and the sum of all; with the count alone a supply that got narrower would look
    the same, with the worst branch alone the others could), `stopped` (its own words when the time limit ended it: the numbers are then what stood, not
    what it reaches), and with a plan of the supplies the router's `status` and what it says of each supply."""
    said, fail = dict(r.get("supplies") or {}), list(r.get("supply_fail") or [])
    unmet = sorted(n for n, v in said.items() if not str(v).startswith("met"))
    lines = [n for n in r.get("notes") or [] if n.startswith("width ") and "SHORT" in n]
    own = int(r.get("width_short") or 0)
    exact, branches = records(r, work), {}
    for n in sorted(lines, key=lack, reverse=True)[:own]:
        branches.setdefault((n.split() + ["", ""])[1], []).append(lack(n))
    lacks = {n: v[0] for n, v in branches.items()}
    if own > len(lines):                                               # several without a name are one entry, a whole each
        branches[UNNAMED] = [1.0] * (own - len(lines))
        lacks[UNNAMED] = float(own - len(lines))
    for n in unmet:                                                    # the plan's word on a supply stands for it; its short tracks count too
        lacks[n] = lack(said[n], exact.get(n))
        branches[n] = sorted(branches.get(n, []) + [lacks[n]], reverse=True)
    out = dict({k: int(r.get(k) or 0) for k in FAULTS + ("vias", "tracks")}, length_mm=r.get("length") or 0.0, seconds=r.get("time") or 0.0,
               faults=int(sum(r.get(k) or 0 for k in FAULTS)) + len(fail), widths=own + len(unmet), lacks=lacks, branches=branches,
               worst=max((v[0] for v in branches.values()), default=0.0), lack=round(sum(map(sum, branches.values())), 4))
    if r.get("stopped"):
        out["stopped"] = next((n for n in r.get("notes") or [] if n.startswith("stopped ")), "stopped on the time limit")
    if said or fail:
        out.update(status=r.get("status"), supplies=said, supply_fail=fail, unmet=unmet)
    return out


def said_of(m):
    """What a line says of a run of the router beyond its counts ("" = nothing): the time limit that ended it, the supplies that
    are short or failed."""
    out = [m["stopped"]] if m.get("stopped") else []
    out += [f"supply {n}: {m['supplies'][n]}" for n in m.get("unmet") or []] + ["supplies failed: " + t for t in m.get("supply_fail") or []]
    return "; ".join(out)


SAME_ROUTE = ("enable", "seconds", "threads", "seed")     # router keys that change how long it works, not what it may lay
PARTS = {"board": "the board file", "rules": "the rules of its project", "constraints": "the constraints", "router": "the router", "kicad": "KiCad"}


def router_code():
    """The files a routed board depends on as code: the router's engine, its module, every module of this package that module
    loads, itself or through another one (the widths, the layers, the locks and the rules it routes by are theirs), and every
    engine source such a module names (the planner and the judge of the supplies lay and measure copper of that board too)."""
    import ast
    from . import autoroute as AR
    here, seen, todo, first = os.path.dirname(os.path.abspath(AR.__file__)), {}, ["autoroute"], os.path.abspath(AR.SRC)
    engines = {first}
    while todo:
        name = todo.pop()
        path = os.path.join(here, name + ".py")
        if name in seen or not os.path.exists(path):
            continue
        with open(path) as f:
            seen[name] = path
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.level == 1:
                todo += [n.module.split(".")[0]] if n.module else [a.name for a in n.names]
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.endswith(".rs") and os.sep not in n.value:
                engines.update({os.path.join(here, "native", n.value)} if os.path.exists(os.path.join(here, "native", n.value)) else ())
    return [first] + sorted(engines - {first}) + [seen[k] for k in sorted(seen)]


def inputs(board, cons, project=None):
    """What a routed board that KiCad judged depends on, one hash each: the board file, the rules (design and net settings of the
    project, its custom rules), the constraints (without the placer's keys and the router's budget), the router's code
    (`router_code`), KiCad."""

    def sha(*data):
        h = hashlib.sha256()
        for d in data:
            h.update(d if isinstance(d, bytes) else json.dumps(d, sort_keys=True, default=str).encode())
        return h.hexdigest()

    def read(path):
        if not os.path.exists(path):
            return b""
        with open(path, "rb") as f:
            return f.read()
    pro = project or os.path.splitext(board)[0] + ".kicad_pro"
    try:
        j = json.loads(read(pro) or b"{}")
        rules = {"design": (j.get("board") or {}).get("design_settings"), "nets": j.get("net_settings")}
    except ValueError:
        rules = read(pro)
    flow = dict((cons or {}).get("flow") or {})
    flow.pop("fastplace", None)
    flow["autoroute"] = {k: v for k, v in (flow.get("autoroute") or {}).items() if k not in SAME_ROUTE}
    try:
        import pcbnew
        kicad = pcbnew.GetBuildVersion()
    except Exception:                                                  # noqa: BLE001 - no KiCad: nothing was judged by it either
        kicad = ""
    return {"board": sha(read(board)), "rules": sha(rules, read(os.path.splitext(pro)[0] + ".kicad_dru")), "constraints": sha(dict(cons or {}, flow=flow)),
            "router": sha(*(read(p) for p in router_code())), "kicad": sha(kicad)}


def judged(board, cons, near=()):
    """The routed board of a tournament that KiCad passed for exactly this board, these rules and constraints and this router.
    -> (path, None), (None, why it is not taken) or (None, None) when no tournament left one beside the board or under `near`."""
    stem = os.path.splitext(os.path.abspath(board))[0]
    found = [stem + ".tournament.json"] + sorted(p for d in near for pat in ("*.tournament.json", os.path.join("*", "*.tournament.json")) for p in glob.glob(os.path.join(d, pat)))
    now, why = inputs(board, cons), None
    for p in dict.fromkeys(found):
        try:
            with open(p) as f:
                rec = json.load(f)
            routed = os.path.join(os.path.dirname(p), rec["routed_board"])
            differ = [PARTS[k] for k in PARTS if rec["inputs"].get(k) != now[k]]
            with open(routed, "rb") as f:
                touched = hashlib.sha256(f.read()).hexdigest() != rec["sha256"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not differ and not touched:
            return routed, None
        why = why or ("the routed board of the tournament is not taken: " + ("it was changed after KiCad read it" if not differ else
                                                                              "changed since KiCad judged it: " + ", ".join(differ)))
    return None, why


def route_stage(engine, base, out, cons, work, budget_s=None, log=None, near=()):
    """The route stage's call of the whole-board router.  What KiCad passed is what is delivered: the tournament's routed board is
    written to `out` when it was judged from exactly this input; otherwise the board is routed again and the reason is said."""
    path, why = judged(base, cons, near)
    if path is None:
        if why and log:
            log(why + "; routed again")
        return engine.repair(base, out, cons, work, budget_s=budget_s, log=log)
    shutil.copyfile(path, out)
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(os.path.splitext(base)[0] + ext) and not os.path.exists(os.path.splitext(out)[0] + ext):
            shutil.copyfile(os.path.splitext(base)[0] + ext, os.path.splitext(out)[0] + ext)
    with open(os.path.splitext(path)[0] + ".json") as f:
        rec = json.load(f)
    if log:
        log(f"the routed board of the tournament is taken as KiCad passed it ({rec.get('winner')}): board, rules, constraints and router are the same")
    k = rec.get("kicad") or {}                                         # the router's own word for that board: short supplies stay short
    return dict({f: 0 for f in FAULTS}, status=k.get("status") or "ran", taken=path,
                **{f: k[f] for f in ("vias", "length_mm", "supplies", "supply_fail", "stopped") if k.get(f) is not None},
                **({"width_short": k["widths"]} if k.get("widths") else {}))


def kicad_check(judge, cand, seconds, threads, again=0):
    """Route the written candidate `cand` in full (`again`: with the seed that many further on) and let KiCad's design rule check read it.
    -> {"faults": the router's, "unconnected": n, "errors": {kind: n}, "bad": their sum} (a board the router cannot lay clean has no file),
    with the router's own `status` ("ran", "partial", "supplies short", ...), `widths`, and `stopped` / `supplies` where it said so."""
    import collections
    from . import autoroute as AR, drcguard as DG
    out = os.path.splitext(cand)[0] + ".routed.kicad_pcb"
    if os.path.exists(out):
        os.remove(out)
    cons = dict(judge.cons, flow=dict(judge.cons.get("flow") or {}, autoroute=dict(judge.cfg, enable=True, seconds=seconds, threads=threads,
                                                                                    seed=int(judge.cfg.get("seed", 1)) + again)))
    r = AR.repair(cand, out, cons, os.path.dirname(cand), budget_s=seconds)
    m = measured(r, os.path.dirname(cand))
    faults = m["faults"]
    more = {"status": r.get("status"), **{k: m[k] for k in ("widths", "lacks", "branches", "worst", "lack", "stopped", "supplies", "supply_fail", "unmet") if k in m}}
    also = "; " + said_of(m) if said_of(m) else ""
    if not os.path.exists(out):
        return dict(more, faults=faults, unconnected=None, errors={}, bad=max(1, faults), why=f"the router lays no clean board ({r.get('status')}, {faults} fault(s)){also}")
    for ext in (".kicad_pro", ".kicad_dru"):                           # the rules of the candidate, not what pcbnew saved
        if os.path.exists(os.path.splitext(cand)[0] + ext):
            shutil.copy(os.path.splitext(cand)[0] + ext, os.path.splitext(out)[0] + ext)
    d = DG.drc_json(out)
    errors = dict(collections.Counter(v.get("type") for v in d.get("violations") or [] if v.get("severity") == "error"))
    loose = len(d.get("unconnected_items") or [])
    bad = faults + loose + sum(errors.values())
    return dict(more, faults=faults, unconnected=loose, errors=errors, bad=bad, vias=int(r.get("vias") or 0), length_mm=r.get("length"),
                why=f"KiCad's check of the routed board: {loose} unconnected, " + (", ".join(f"{n} {k}" for k, n in sorted(errors.items())) or "no error") + also)


def same_text(a, b, tol=2e-3):
    """True when two router inputs describe the same board: the same records with every number within `tol`."""
    def rows(t):
        out = []
        for ln in t.splitlines():
            w = ln.split(" ")
            if w[0] == "PAD":                                          # a mirrored shape is the same shape: compare its box
                n = int(w[9])
                v = [float(x) for x in w[10:10 + 2 * n]]
                w = w[:9] + [min(v[0::2]), min(v[1::2]), max(v[0::2]), max(v[1::2])]
            elif w[0] == "LOOP":                                       # a ring may begin at any corner
                v = [float(x) for x in w[2:]]
                w = w[:2] + [x for p in sorted(zip(v[0::2], v[1::2])) for x in p]
            out.append(w)
        return sorted(out, key=lambda w: [str(x) if not isinstance(x, float) else "" for x in w[:5]] + [str(round(float(x), 1)) for x in w[7:9]] if w[0] == "PAD" else [str(x) for x in w])
    ra, rb = rows(a), rows(b)
    if len(ra) != len(rb):
        return False
    for u, v in zip(ra, rb):
        if len(u) != len(v):
            return False
        for x, y in zip(u, v):
            if x == y:
                continue
            try:
                if abs(float(x) - float(y)) > tol:
                    return False
            except ValueError:
                return False
    return True


def written(src, dst, mv, box, rules_from):
    """`src` with the moves and the outline `box` (None = as it is) written to `dst`, the project rules of `rules_from` beside it."""
    if mv:
        F.write(src, dst, mv)
    else:
        shutil.copyfile(src, dst)
    if box:
        write_outline(dst, box)
    for ext in (".kicad_pro", ".kicad_dru"):
        rules, own = os.path.splitext(rules_from)[0] + ext, os.path.splitext(dst)[0] + ext
        if os.path.exists(rules):
            shutil.copy(rules, own)
        elif os.path.exists(own):                                      # pcbnew saves a default project with a flipped part: not this board's rules
            os.remove(own)


# ---------------------------------------------------------------- ranking
def misses(grade):
    """Placement rules a candidate misses (hard ones)."""
    return sum(v for k, v in grade["rules"].items() if v and not k.startswith(SOFT))


def area(box):
    return round((box[2] - box[0]) * (box[3] - box[1]), 2)


RANKED = ("hard faults (router and placement rules)", "supply widths missed", "share of its width the shortest supply lacks",
          "share of their width the short supplies lack", "area", "vias", "length")


def key(c):
    """Smaller is better, in the order of RANKED: hard faults, supplies that are short, how much the one that lacks most is
    short, how much they all are, area, vias, length.  The measure stands before the area, and the worst supply before the
    sum: an outline that makes a short supply shorter is no smaller board, whatever another supply gains."""
    r = c["routed"]
    return (r["faults"] + misses(c["grade"]), r["widths"], r.get("worst", 0.0), r.get("lack", 0.0), area(c["box"]), r["vias"], r["length_mm"])


def shorter(c, ref):
    """["NET lacks A of its width against B"] for every supply that is shorter on the candidate `c` than on `ref`: each supply
    for itself, one that got worse is not paid for by another that got better.  A supply with several short tracks is shorter
    when the worst of them is, and when they lack more together: a worst one that stays hides nothing.  More short widths than
    on `ref` are a reason of their own, whatever they lack."""
    a, b, out = c["routed"], ref["routed"], []
    mine, theirs = a.get("lacks") or {}, b.get("lacks") or {}
    for n, v in sorted(mine.items()):
        p, q = ((r.get("branches") or {}).get(n) or [r["lacks"][n]] if n in (r.get("lacks") or {}) else [0.0] for r in (a, b))
        if v > theirs.get(n, 0.0):
            out.append(f"{n} lacks {v:g} of its width against {theirs.get(n, 0.0):g}")
        elif p[0] > q[0]:
            out.append(f"{n} lacks {p[0]:g} of its width on its worst track against {q[0]:g}")
        elif round(sum(p), 4) > round(sum(q), 4):                      # rounded as `lack` is: the order of adding is no difference
            out.append(f"{n} lacks {round(sum(p), 4):g} widths over {len(p)} short track(s) against {round(sum(q), 4):g} over {len(q)}")
    if a.get("widths", 0) > b.get("widths", 0):
        out.append(f"{a['widths']} short supply width(s) against {b['widths']}")
    return out


def numbers(c):
    """What was measured on a candidate, for the record."""
    out = {"name": c["name"], "outline_mm": [round(c["box"][2] - c["box"][0], 2), round(c["box"][3] - c["box"][1], 2)], "area_mm2": area(c["box"])}
    if c.get("engine"):
        out["engine"] = c["engine"]
    if c.get("grade"):
        out.update(rule_misses=misses(c["grade"]), score=c["grade"]["score"])
    if c.get("routed"):
        out["routed"] = c["routed"]
    if c.get("kicad"):
        out["kicad"] = c["kicad"]
    return out


# ---------------------------------------------------------------- the tournament
def starts_of(tc, small=False):
    """[(name, kind, crowd, cross, allow)] of the engine's starts."""
    names = [v for v in tc.get("variants") or VARIANTS if v in VARIANTS] or list(VARIANTS)
    seeds = max(1, int(tc.get("seeds", 1)))
    begins = [v for v in tc.get("begin") or BEGINS if v in BEGIN] or list(BEGINS)
    out = []
    for s in range(seeds):
        for begin in begins:
            for v in names:
                out.append((f"{v}/{begin}/{s + 1}", BEGIN[begin], *VARIANTS[v]))
    if small and len(out) > 4:                                         # a smaller outline: half of them, every beginning
        half = len(out) // 2
        out = out[:half:2] + out[half + 1::2]
    return out


def run(board, cons, spec=None, fixed=None, check=None, refuse=None, log=None, project=None):
    """The tournament on `board`; the winner is written in its place. -> the record of fastplace.place() plus `tournament`."""
    from . import routediag as RD
    cons, t0 = cons or {}, time.time()
    cfg, tc = F.config(cons), config(cons)
    log = log or (lambda m: None)
    pro = project or os.path.splitext(board)[0] + ".kicad_pro"
    B = RD.load(board, project=pro)
    B["project"] = pro
    rec = {"status": "kept the old placement", "why": "", "moved": 0}
    if B["segs"] or B["vias"]:
        return dict(rec, status="not applicable", why="the board already carries tracks")
    if F.binary() is None:
        return dict(rec, status="not applicable", why="no Rust compiler (rustc)")
    B, back = F.seated(board, B, cons, pro, log)                       # a locked part is on its row before any start is made or judged
    if back:
        rec["seated"] = back
    if fixed is not None and callable(fixed):
        fixed = fixed(B, cons)
    held = F.held_parts(B, cons, fixed)
    if len(held) == len(B["parts"]):
        return dict(rec, status="not applicable", why="no part may move")
    bad = F.stuck(B, cons, held)
    if bad:                                                            # the gate refuses every candidate: said before the search, by name
        log("fastplace: " + F._stuck_why(bad))
        old = F.grade(B, cons, spec)
        return dict(rec, before=old, after=old, stuck=bad, why=F._stuck_why(bad))
    n = F.copies(cfg)
    with tempfile.TemporaryDirectory(prefix="tournament-") as wd:
        judge = Judge(board, cons, B, held, wd, pro)
        if judge.why:                                                  # no judge, no tournament: the plain step with its own gate
            rec = F.place(board, cons, spec, fixed, check, refuse, log, project)
            rec.update({"seated": back} if back else {})
            rec["why"] = (rec.get("why") + "; " if rec.get("why") else "") + f"no tournament: the router cannot judge this board ({judge.why})"
            return rec
        old = F.grade(B, cons, spec)
        rec.update(before=old, after=old, movable=len(B["parts"]) - len(held))
        full = tuple(B["bbox"])
        finalists, secs = max(1, int(tc.get("finalists", n))), float(tc.get("route_seconds", 20))
        search = float(tc.get("seconds") or min(float(cfg.get("seconds", 20)), max(1.0, 0.08 * rec["movable"])))
        losers, judged, sizes, count, cuts = [], [], [], [], []
        lost = lambda c, why: losers.append(dict(numbers(c), reason=why))                         # noqa: E731

        def routed(cands):
            """The router on each candidate: one thread each (its result then repeats), as many at a time as the thread budget has."""
            if judge.supplies:                                         # each a board of its own, read and written by KiCad: one after the other
                for k, c in enumerate(cands):
                    c["routed"] = judge.laid(c["mv"], c["box"], f"{len(judged)}-{k}", secs, 1)
            else:
                with CF.ThreadPoolExecutor(max(1, min(n, len(cands)))) as pool:
                    jobs = [pool.submit(judge.route, judge.text(c["mv"], c["box"]), f"{len(judged)}-{k}", secs, 1) for k, c in enumerate(cands)]
                    for c, j in zip(cands, jobs):
                        c["routed"] = j.result()
            count.append(len(cands))

        def exact(c):
            """The whole gate for a candidate that only had its cheap part (once). -> [why it is refused]"""
            if c["grade"]["score"] is None:
                M = F.moved_board(B, c["mv"])
                c["grade"] = F.grade(with_outline(M, c["box"]) if c["box"] != full else M, cons, spec)
            return F.worse(c["grade"], old)

        def gate(cands, box):
            """The whole gate for the candidates of one outline that were routed clean, side by side.  What it refuses is a loser.
            -> the ones that stay clean."""
            ask = [c for c in cands if c["routed"]["faults"] + misses(c["grade"]) == 0]
            todo = [c for c in ask if c["grade"]["score"] is None]
            shape = (lambda M: with_outline(M, box)) if box != full else None
            for c, g in zip(todo, F.grades(B, cons, spec, [c["mv"] for c in todo], n, outline=shape, log=log)):
                c["grade"] = g
            keep = []
            for c in ask:
                bad = F.worse(c["grade"], old)
                if bad:
                    c["refused"] = True
                    lost(c, "routed clean, refused by the gate: " + "; ".join(bad[:3]))
                elif misses(c["grade"]) == 0:
                    keep.append(c)
            return keep

        def contest(box, small, again=0):
            """One outline: engine, cheap checks, router. -> the candidates that were routed.  `again`: a further round, other seeds, more search."""
            shape = (lambda M: with_outline(M, box)) if box != full else None
            entries = [(f"{e[0].rsplit('/', 1)[0]}/{int(e[0].rsplit('/', 1)[1]) + again * max(1, int(tc.get('seeds', 1)))}", *e[1:]) for e in starts_of(tc, small)]
            text, refs = F.export(B, cons, spec, fixed, box=None if box == full else box, starts=[e[1:] for e in entries])
            fast = dict(cfg, seconds=max(0.2, search / 2 if small else min(search * (1 + again), max(search, float(cfg.get("seconds", 20))))),
                        seed=int(cfg.get("seed", 1)) + again)
            if small and sum((p["court"][2] - p["court"][0]) * (p["court"][3] - p["court"][1]) for p in B["parts"].values() if not p["tht"]) > 2 * area(box):
                return []                                              # more courtyard than both sides of the box hold: no search
            sols, res = F.solve(text, refs, fast, wd, tag=f"t{len(sizes)}")
            cuts.extend([F.cut_short(sols, res)] if F.cut_short(sols, res) else [])
            cands, seen = [], set()
            for s in sols:
                c = {"name": entries[s["start"]][0], "box": box, "mv": F.poses(B, s["at"]),
                     "engine": {"rule_violations": round(s["hard"], 3), "crossings": s["crossings"], "wire_mm": s["wire_mm"],
                                **({"plan": s["plan"]} if "plan" in s else {}), **({"neat": s["neat"]} if "neat" in s else {})}}
                same = tuple(sorted((r, round(v[0], 2), round(v[1], 2), v[2], v[3]) for r, v in c["mv"].items()))
                if s["hard"] > 1e-6:
                    lost(c, f"dropped by the engine: it breaks a placement rule (weight {s['hard']:.2f})")
                elif not c["mv"] and box == full:
                    lost(c, "no part moved: it is the placement on the board")
                elif same in seen:
                    lost(c, "the same placement as another candidate")
                else:
                    seen.add(same)
                    cands.append(c)
            first = F.grades(B, cons, spec, [c["mv"] for c in cands], n, quick=True, outline=shape, log=log)
            alive = []
            for c, g in zip(cands, first):
                c["grade"] = g
                bad = [f"{k} {v}" for k, v in g["rules"].items() if v and k.startswith("legality")] or F.worse(g, old)
                if bad:
                    lost(c, "dropped by the cheap checks: " + "; ".join(bad[:3]))
                else:
                    alive.append(c)
            alive.sort(key=lambda c: (c["engine"]["wire_mm"] + 3.0 * c["engine"]["crossings"], c["name"]))
            for c in alive[finalists:]:
                lost(c, f"not among the best {finalists} by wire and crossings ({c['engine']['wire_mm']:.0f} mm, {c['engine']['crossings']} crossings)")
            alive = alive[:finalists]
            routed(alive)                                              # the whole gate comes later, only for what can win (it is the slow part)
            return alive

        # --- the outline as it is: the board itself and the engine's candidates
        here = {"name": "the board as it is", "box": full, "mv": {}, "grade": old}
        routed([here])
        judged.append(here)
        sizes.append({"outline_mm": numbers(here)["outline_mm"], "routed_clean": here["routed"]["faults"] == 0})
        took, own = {}, os.path.join(wd, "plain.kicad_pcb")            # what the step writes without the tournament: the winner is never worse
        shutil.copyfile(board, own)
        alone = dict(cons, flow=dict(cons.get("flow") or {}, fastplace=dict({k: v for k, v in cfg.items() if k not in ("tournament", "smallest")}, judged=True)))
        try:
            step = F.place(own, alone, spec, fixed, check, refuse, lambda m: log("tournament: the plain step: " + m), pro, taken=took)
        except Exception as e:                                         # the contest goes on without it; the record says so
            step, took = {"status": f"failed ({str(e)[:120]})"}, {}
        plain = here
        if step.get("status") == "placed" and took:
            plain = {"name": PLAIN, "box": full, "mv": took, "grade": step["after"]}
            routed([plain])
            judged.append(plain)
        log(f"tournament: the plain step: {step.get('status')}, routed with {plain['routed']['faults']} fault(s), {time.time() - t0:.0f} s")
        got, rounds = [], 0
        while rounds < max(1, int(tc.get("rounds", 3))):               # until a placement is routed clean and passes the whole gate
            try:
                more = contest(full, False, rounds)
            except RuntimeError as e:                                  # the search or the router gave up: the board and the plain step still stand
                sizes[-1]["why"] = str(e)[:200]
                log(f"tournament: round {rounds + 1} ended without candidates ({str(e)[:120]}), {time.time() - t0:.0f} s")
                break
            rounds += 1
            got += more
            clean = gate(more, full)
            judged += [c for c in more if not c.get("refused")]
            log(f"tournament: {sizes[-1]['outline_mm'][0]:g} x {sizes[-1]['outline_mm'][1]:g} mm, round {rounds}: {len(more)} routed, "
                f"{len(clean)} clean and through the gate, {time.time() - t0:.0f} s")
            if clean:
                break
        sizes[-1]["routed_clean"] = any(c["routed"]["faults"] + misses(c["grade"]) == 0 for c in judged)
        sizes[-1]["rounds"] = rounds

        # --- smaller outlines: halving between the box that must stay and the last size that was routed clean
        why_not = None
        if cfg.get("smallest"):
            core = core_box(B, cons, held)
            if not plain_outline(B):
                why_not = "the outline is not a plain rectangle"
            elif not sizes[-1]["routed_clean"]:
                why_not = "no placement routes without faults in the outline as it is"
            else:
                core = core or tuple(v for _ in (0, 1) for v in ((full[0] + full[2]) / 2, (full[1] + full[3]) / 2))
                at = lambda t: tuple(round(a + (b - a) * t, 2) for a, b in zip(core, full))       # noqa: E731
                lo, hi = 0.0, 1.0
                for _ in range(max(0, int(tc.get("sizes", 5)))):
                    mid = (lo + hi) / 2
                    box = at(mid)
                    if box == at(hi) or box[2] - box[0] < 1.0 or box[3] - box[1] < 1.0:
                        break
                    try:
                        got = sorted(contest(box, True), key=lambda c: (key(c), c["name"]))
                    except RuntimeError as e:                          # the search or the router gave up here: what was routed so far stands
                        sizes.append({"outline_mm": [round(box[2] - box[0], 2), round(box[3] - box[1], 2)], "routed_clean": False, "why": str(e)[:200]})
                        log(f"tournament: {sizes[-1]['outline_mm'][0]:g} x {sizes[-1]['outline_mm'][1]:g} mm: not judged ({str(e)[:120]}), {time.time() - t0:.0f} s")
                        break
                    clean = gate(got, box)                             # a smaller outline is only claimed with a clean route and the whole gate
                    for c in got:
                        if c not in clean and not c.get("refused"):
                            lost(c, f"not routed clean in {box[2] - box[0]:g} x {box[3] - box[1]:g} mm: {c['routed']['faults']} fault(s) within {secs:g} s, {misses(c['grade'])} rule miss(es)"
                                    + ("; the router " + said_of(c["routed"]) if said_of(c["routed"]) else ""))
                    ref = min((c for c in judged if key(c)[0] == 0), key=lambda c: (key(c), c["name"]))   # the best clean one so far: no outline for less
                    for c in [c for c in clean if shorter(c, ref)]:
                        clean.remove(c)
                        lost(c, f"routed clean in {box[2] - box[0]:g} x {box[3] - box[1]:g} mm, but its supplies are shorter there: " + "; ".join(shorter(c, ref))
                                + ("; the router " + said_of(c["routed"]) if said_of(c["routed"]) else ""))
                    judged += clean
                    sizes.append({"outline_mm": [round(box[2] - box[0], 2), round(box[3] - box[1], 2)], "routed_clean": bool(clean)})
                    log(f"tournament: {sizes[-1]['outline_mm'][0]:g} x {sizes[-1]['outline_mm'][1]:g} mm: {'routed clean' if clean else 'no clean route'}, {time.time() - t0:.0f} s")
                    lo, hi = (lo, mid) if clean else (mid, hi)

        # --- the winner: best by what was measured, written, and checked as written
        judged.sort(key=lambda c: (key(c), c["name"]))
        rec["search_s"] = round(time.time() - t0, 1)
        cand, spare = os.path.join(wd, "cand.kicad_pcb"), os.path.join(wd, "spare.kicad_pcb")
        winner, second, ranked, kept = None, None, list(judged), None
        best = min((c for c in judged if c["box"] == full and key(c)[0] == 0), key=lambda c: (key(c), c["name"]), default=None)   # what a smaller outline is measured against

        def read(c, again=0):
            """KiCad's word on the written candidate; None when it could not be read: that is no reason to lose the others."""
            try:
                return kicad_check(judge, cand, float(tc.get("check_seconds", 3 * secs)), 1, *([again] if again else []))
            except Exception as e:                                     # a time limit, or a check that wrote no report
                log(f"tournament: {c['name']}: KiCad's check gave no answer ({str(e)[:120]}), {time.time() - t0:.0f} s")
                return None

        def supplies_shorter(c, r):
            """why the smaller outline of `c`, routed with the numbers `r`, is no gain: its supplies are shorter than on the best clean one in full"""
            return ["its supplies are shorter in the smaller outline: " + "; ".join(s)] if best and (s := shorter({"routed": r}, best)) else []

        while judged:
            c = judged[0]
            if c is here:
                winner = c
                break
            if c["grade"]["score"] is None:                            # the whole gate now, and its place in the order again
                bad = exact(c)
                if bad:
                    lost(c, "refused by the gate: " + "; ".join(bad[:3]))
                    judged.pop(0)
                else:
                    judged.sort(key=lambda c: (key(c), c["name"]))
                continue
            box = None if c["box"] == full else c["box"]
            if second and not box and c["routed"]["faults"]:           # KiCad passed none of the clean ones: no worse one wins unread
                break
            judged.pop(0)
            written(board, cand, c["mv"], box, pro)
            W = RD.load(cand, project=pro)
            W["project"] = pro
            M = F.moved_board(B, c["mv"])
            as_written = c["grade"] if F.same_placement(W, with_outline(M, c["box"]) if box else M) else F.grade(W, cons, spec)
            why = F.worse(as_written, old)
            if not why:                                                # the router's input of the written file against the one that was judged
                real = judge.exported(c["mv"], keep=cand)
                if not judge.exact and not judge.supplies and not same_text(real, judge.text(c["mv"], c["box"])):
                    c["routed"] = judge.route(real, "written", secs, 1)
                    c["judged_again"] = True
                    if box and c["routed"]["faults"]:
                        why = [f"the written board does not route clean: {c['routed']['faults']} fault(s)"]
                    elif box and supplies_shorter(c, c["routed"]):
                        why = supplies_shorter(c, c["routed"])
                    elif key(c) > key(here):
                        why = ["the written board routes worse than the board as it is"]
            if not why and check:
                b0, b1 = check(board), check(cand)
                why = [f"the fan-out blocks {b1} pin(s), {b0} before"] if b1 > b0 else []
            if not why and refuse:
                why = [w for w in [refuse(board, cand)] if w]
            if not why and tc.get("kicad", True) and (box or c["routed"]["faults"] == 0):   # every clean one in turn: none wins unread
                k0 = read(c)
                if k0 is None:                                         # not read: it cannot win, and the next one is tried
                    lost(c, "refused as written: KiCad's check of its routed board gave no answer")
                    continue
                c["kicad"] = k0
                for k in range(1, max(1, int(tc.get("route_tries", 3)))):   # an error of the route alone: the same placement is routed again
                    k0 = c["kicad"]
                    if not (k0["bad"] and not k0["faults"] and not k0["unconnected"] and set(k0["errors"]) <= OF_THE_ROUTE):
                        break
                    k1 = read(c, k)
                    if k1 is None:
                        break
                    c["kicad"] = dict(k1 if k1["bad"] < k0["bad"] else k0, routes=k + 1)
                log(f"tournament: {c['name']}: {c['kicad']['why']}, {time.time() - t0:.0f} s")
                if c["kicad"]["bad"] and box:                          # a smaller outline is only taken when KiCad passes its routed board
                    why = [c["kicad"]["why"]]
                elif box and supplies_shorter(c, c["kicad"]):          # the full route has the last word on the supplies too
                    why = supplies_shorter(c, c["kicad"])
                elif c["kicad"]["bad"]:                                # the outline as it is: the one with the fewest findings is kept in reserve
                    if second is None or c["kicad"]["bad"] < second[0]["kicad"]["bad"]:
                        second = (c, as_written)
                        shutil.copyfile(cand, spare)
                    continue
            if why:
                lost(c, "refused as written: " + "; ".join(why[:3]))
                continue
            shutil.copyfile(cand, board)
            c["grade"] = as_written
            winner = c
            if c.get("kicad") and not c["kicad"]["bad"] and os.path.exists(os.path.splitext(cand)[0] + ".routed.kicad_pcb"):
                kept = os.path.splitext(cand)[0] + ".routed.kicad_pcb"
            break
        if second and winner is here:                                  # KiCad passed no other: the board as it came is read by the same measure
            written(board, cand, {}, None, pro)
            here["kicad"] = read(here) or {"bad": None, "why": "KiCad's check of the board as it is gave no answer"}
            log(f"tournament: {here['name']}: {here['kicad']['why']}, {time.time() - t0:.0f} s")
        if second and (winner is None or winner is here and (here["kicad"]["bad"] or 0) > second[0]["kicad"]["bad"]):   # the fewest findings win, on record; a tie leaves the board alone
            winner, as_written = second
            shutil.copyfile(spare, board)
            winner["grade"] = as_written
        for c in ranked:
            if c is not winner and not any(x["name"] == c["name"] and x["area_mm2"] == area(c["box"]) for x in losers):
                more = [f"{a} {u} > {v}" for a, u, v in zip(RANKED, key(c), key(winner)) if u != v][:1]
                if c.get("kicad", {}).get("bad"):
                    lost(c, c["kicad"]["why"])
                else:
                    lost(c, "routed, ranked behind the winner: " + (more[0] if more and key(c) > key(winner) else "equal numbers, later name" if not more else "not tried as written"))
        w = numbers(winner)
        r = winner["routed"]
        smaller = winner["box"] != full
        rec["tournament"] = {"winner": w, "plain": numbers(plain), "losers": losers, "sizes": sizes, "candidates": len(losers) + 1, "routed": sum(count),
                             "shrink": ("not asked" if not cfg.get("smallest") else why_not or ("outline made smaller" if smaller else "no smaller outline was routed clean and passed as written")),
                             "line": (f"tournament: {w['name']} wins of {len(losers) + 1}, routed with {r['faults']} fault(s), {r['vias']} vias, {r['length_mm']:.0f} mm"
                                      + (f", outline now {w['outline_mm'][0]:g} x {w['outline_mm'][1]:g} mm" if smaller else "")
                                      + (f", {r['widths']} supply width(s) missed" if r["widths"] else "")
                                      + ("; the router " + said_of(r) + (f": raise route_seconds ({secs:g} s)" if r.get("stopped") else "") if said_of(r) else "")
                                      + ("; " + winner["kicad"]["why"] if winner.get("kicad") else ""))}
        if step.get("repeatable") is False:
            cuts.append("the plain step: " + (step.get("cut_short") or "the search"))
        late = len({(x["name"], x["area_mm2"]) for x in [w] + losers if (x.get("routed") or {}).get("stopped") or (x.get("kicad") or {}).get("stopped")})
        cuts.extend([f"the router on {late} candidate(s)"] if late else [])   # the ones it lost with too: a router cut short there decided the outline
        rec["repeatable"] = not cuts                                   # what a time limit ended need not come out the same again
        rec.update({"cut_short": "; ".join(dict.fromkeys(cuts))} if cuts else {})
        beside = os.path.splitext(board)[0] + ".tournament.kicad_pcb"    # the routed board KiCad passed: what was judged can be what is delivered
        for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".json"):
            if os.path.exists(os.path.splitext(beside)[0] + ext):
                os.remove(os.path.splitext(beside)[0] + ext)
            if kept and os.path.exists(os.path.splitext(kept)[0] + ext):
                shutil.copyfile(os.path.splitext(kept)[0] + ext, os.path.splitext(beside)[0] + ext)
        if kept:                                                       # with what it was judged from: the route stage takes it only for the same input
            rec["tournament"]["routed_board"] = beside
            with open(beside, "rb") as f:
                mark = hashlib.sha256(f.read()).hexdigest()
            with open(os.path.splitext(beside)[0] + ".json", "w") as f:
                json.dump({"inputs": inputs(board, cons, pro), "routed_board": os.path.basename(beside), "sha256": mark, "winner": w["name"], "kicad": winner["kicad"]}, f, indent=1, default=str)
        if winner is here:
            return dict(rec, why="the board as it is ranks first: " + ", ".join(f"{k} {v}" for k, v in zip(("faults", "widths", "worst lack", "lack", "area", "vias", "length"), key(here))))
        mv = winner["mv"]
        return dict(rec, status="placed", after=winner["grade"], start=winner["name"], moved=len(mv), flipped=sorted(r for r, m in mv.items() if m[3]))
