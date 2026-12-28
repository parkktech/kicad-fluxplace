"""loop: one board repaired until every check passes, then made better with the time that is left.

Why: placer, router, supply planner and the checks each did their part once and wrote a report; what was left was repaired by
hand.  Here the findings of all checks drive the repairs: the worst finding gets the cheapest repair that can cure it, only what
changed is judged again, and a repair is kept only when no hard fault is new and the total is better.  A repair that fails goes
one rung up and is never repeated unchanged; a stall raises the variation or opens another start, it is not an end.

This module only orders calls.  It knows no board format and no rule; the pieces are handed in (looppieces.py holds today's):

  Check(name, run, final)      run(board, scope) -> {"findings": [finding()], "not_checked": [{"check", "missing_input"}], "cost": x,
                               "scope": the scope it judged or None for the whole board}.  scope = {"nets", "refs", "box"} of what
                               the last repair changed, None = everything.  not_checked is always the complete list.
                               final = the closing judge (KiCad's own check): run when all others pass; what it finds goes back in
                               as findings and is written down as an escape of the other checks.
  Repair(rung, name, run, scope, kinds, but)  run(board, finding, variation, room) -> {"board": a NEW board, "changed": scope or None, "note"} or
                               None (cannot cure this, or no further variation: also none for any higher one).  The board handed in
                               is never changed: undo is dropping the new one, and the loop verifies it.  room = [(box, factor)]:
                               places where repairs kept failing, to be given more room.  Rungs "placement" and "board" get
                               finding None and make a new start; rung "optimize" gets finding None once everything has passed.
                               scope says what one try covers, so that nothing is tried twice on one board: "finding" (the one
                               handed in), "group" (it and finding["like"], the other findings that ask for the same cure,
                               nearest first; finding["streak"] = how often in a row this repair was kept for this cure, so
                               that it may take more at once), or "board" (the whole board whatever the finding).  kinds = the kinds of finding
                               it can cure (None: all), but = the rules of these it cannot; it is never asked about another.  finding["made"] = the hard faults
                               ({key, nets, refs, box, at}) that refused tries for this finding made with a net or a part
                               they did not take: they belong to the cure, and with a new one among them the same repair is
                               asked once more.  A step that did not help a finding is not asked for it again until a kept step changes
                               its nets, its parts or its place, and such a finding is not put into the group of another.
  boards                       digest(board) -> id of the content, discard(board), save(board, path).  A board handle is a value
                               that json can write (a path, a dict).

End states: PASSED = every check ran and passed and the final judge is clean (exit 0).  Everything else is exit 1 with the best
board saved, what is left and the repair it would try next: BUDGET (time), IMPOSSIBLE (every fault left carries a proof),
NOT_CHECKED (a check lacks an input: named), EXHAUSTED (every repair of every rung said it has nothing further).
No limit is relaxed here and no finding is dropped: the loop has no access to either.

Same pieces + same board + same seed = same sequence of rounds; the clock only cuts it.  The state is written after every round,
and a run with the same input continues where the last one stopped.
"""
import collections
import json
import math
import os
import subprocess
import time

SHORTS = ("shorting_items", "tracks_crossing")
RUNGS = ("adjust", "net", "area", "supplies", "parts", "region", "placement", "board")
LOCAL, STARTS, OPTIMIZE = RUNGS[:6], RUNGS[6:], "optimize"
KINDS = ("open", "drc", "electrical", "heat", "making", "place", "silk", "look")
PASSED, BUDGET, IMPOSSIBLE, NOT_CHECKED, EXHAUSTED = "PASSED", "BUDGET", "IMPOSSIBLE", "NOT_CHECKED", "EXHAUSTED"
FAILS = (RuntimeError, OSError, subprocess.SubprocessError)      # how a piece says that it could not run at all
MADE_MAX = 4                # so many faults of refused tries are handed on with one finding
STATE = 7                   # layout of the stored state: a state of another layout is not continued
CELL_MM = 5.0               # grid of the history cost
NEVER_FURTHER = ("place",)   # a hard rule of these kinds that is broken already is never broken further for a gain elsewhere
DEMOTE_AFTER = 3            # a rung that never cured a kind of finding in this many tries is tried last for it

Check = collections.namedtuple("Check", "name run final", defaults=(False,))
Repair = collections.namedtuple("Repair", "rung name run scope kinds but", defaults=("finding", None, ()))
Pieces = collections.namedtuple("Pieces", "boards checks repairs")


def config(cons):
    return ((cons or {}).get("flow") or {}).get("loop") or {}


def finding(kind, rule, hard=True, at=None, box=None, items=(), nets=(), refs=(), limit=None, value=None, missing=1.0, action=None,
            proof=None):
    """One fault as every piece reports it.  missing = how far it is from its limit, > 0, in units of the limit."""
    if kind not in KINDS or (action is not None and action not in RUNGS):
        raise ValueError(f"finding: unknown kind or action ({kind}, {action})")
    if box is None and at is not None:
        box = [at[0], at[1], at[0], at[1]]
    return {"kind": kind, "rule": rule, "hard": bool(hard), "at": list(at) if at else None, "box": list(box) if box else None,
            "items": sorted(items), "nets": sorted(nets), "refs": sorted(refs), "limit": limit, "value": value,
            "missing": max(float(missing), 1e-9), "action": action, "proof": proof}


def _cell(f):
    b = f.get("box")
    return None if not b else (int((b[0] + b[2]) / 2 // CELL_MM), int((b[1] + b[3]) / 2 // CELL_MM))


def key(f):
    """What a fault is, wherever its copper lies now: the same fault after a repair has the same key."""
    who = ",".join(f["nets"]) + "|" + ",".join(f["refs"])
    return f"{f['kind']}|{f['rule']}|{who if who != '|' else _cell(f)}"


def _ident(f):
    return "-" if f is None else f"{key(f)}@{_cell(f)}"


def _family(f):
    """Findings one repair can take together: those with the same suggested cure, else those of one rule."""
    return f["action"] or f"{f['kind']}|{f['rule']}"


def _apart(a, b):
    return a[0] > b[2] or b[0] > a[2] or a[1] > b[3] or b[1] > a[3]


def touches(f, scope):
    """Whether a finding lies in what a repair changed."""
    if scope is None:
        return True
    if set(f["nets"]) & set(scope.get("nets") or ()) or set(f["refs"]) & set(scope.get("refs") or ()):
        return True
    return bool(scope.get("box") and f.get("box") and not _apart(f["box"], scope["box"]))


def _beyond(f, scope):
    """Whether a finding names a net or a part outside what a repair changed."""
    return bool(set(f["nets"]) - set(scope.get("nets") or ()) or set(f["refs"]) - set(scope.get("refs") or ()))


def klass(f):
    """How bad a kind of fault is, 0 worst: shorts and opens, then spacing and holes, then supply width and heat, then the rest."""
    if f["kind"] == "open" or f["rule"] in SHORTS:
        return 0
    return 1 if f["kind"] == "drc" else 2 if f["kind"] in ("electrical", "heat") else 3


def _worst_first(f):
    return (not f["hard"], klass(f), -f["missing"], KINDS.index(f["kind"]), key(f), f.get("at") or [])


def findings(view):
    """Every finding once, worst first: what two checks both report (same rule, same items, same place) is one fault, and it is
    hard when one of them says so."""
    seen = {}
    for c in view.values():
        n = collections.Counter()
        for f in c["findings"]:
            n[_ident(f)] += 1
            k = (_ident(f), n[_ident(f)])
            if k not in seen or (f["hard"] and not seen[k]["hard"]):
                seen[k] = f
    return sorted(seen.values(), key=_worst_first)


def unchecked(view):
    return [u for c in view.values() for u in c["not_checked"]]


def rank(view):
    """Lower is better: (not checked, then the hard faults class by class, worst class first, each as count and missing sum,
    soft, their sum, cost).  What was not checked stands above every judged fault, and one short more is never paid for by
    many narrow gaps less."""
    fs = findings(view)
    hard, soft = [f for f in fs if f["hard"]], [f for f in fs if not f["hard"]]
    by = [[f["missing"] for f in hard if klass(f) == k] for k in range(4)]
    return (len(unchecked(view)), *(v for m in by for v in (len(m), round(sum(m), 6))), len(soft),
            round(sum(f["missing"] for f in soft), 6), round(sum(c["cost"] for c in view.values()), 6))


def counts(view):
    n = {"hard": collections.Counter(), "soft": collections.Counter()}
    for f in findings(view):
        n["hard" if f["hard"] else "soft"][f["kind"]] += 1
    return {k: dict(sorted(v.items())) for k, v in n.items()}


def made(old, new):
    """The hard faults of `new` that `old` did not have, one per key."""
    had = {key(f) for f in findings(old) if f["hard"]}
    return list({key(f): f for f in findings(new) if f["hard"] and key(f) not in had}.values())


def refusal(old, new):
    """Why the board `new` must not replace `old`, or None."""
    hard = lambda v: collections.Counter(key(f) for f in findings(v) if f["hard"])                 # noqa: E731
    fresh = hard(new) - hard(old)
    if fresh:
        return "new hard fault: " + sorted(fresh)[0]
    lost = collections.Counter(json.dumps(u, sort_keys=True) for u in unchecked(new)) - \
        collections.Counter(json.dumps(u, sort_keys=True) for u in unchecked(old))
    if lost:
        return "a check lost its input: " + sorted(lost)[0]
    if _further(old, new):
        return "hard rule broken further: " + _further(old, new)
    return None if rank(new) < rank(old) else "not better"


def _further(old, new):
    """The first hard rule of a kind in NEVER_FURTHER that both boards break and `new` breaks by more, or None."""
    def far(view):
        out = {}
        for f in findings(view):
            if f["hard"] and f["kind"] in NEVER_FURTHER:
                out[key(f)] = max(out.get(key(f), 0.0), f["missing"])
        return out
    was, now = far(old), far(new)
    return next((k for k in sorted(was) if now.get(k, 0.0) > was[k] + 1e-9), None)


class FileStore:
    """The state of a run as one JSON file, replaced whole."""

    def __init__(self, path):
        self.path = path

    def load(self):
        if not os.path.exists(self.path):
            return None
        with open(self.path) as f:
            return json.load(f)

    def save(self, state):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, self.path)


class Loop:
    def __init__(self, pieces, seconds=600.0, seed=1, store=None, log=None, clock=time.monotonic, notes=None):
        """`notes`: a dict the pieces write into (JSON values); it is stored with the state and filled again in a continued run."""
        self.notes = {} if notes is None else notes
        self.boards, self.checks = pieces.boards, list(pieces.checks)
        self.repairs = {r: [p for p in pieces.repairs if p.rung == r] for r in RUNGS + (OPTIMIZE,)}
        self.seconds, self.seed, self.store, self.clock = float(seconds), seed, store, clock
        self.log = log or (lambda m: None)
        self.s, self.fails = None, []

    # ------------------------------------------------------------------------------------------------------------ state

    def _fresh(self, board, ident):
        view = self._judge(board, None, None, final=False)
        d = self.boards.digest(board)
        return {"ident": ident, "round": 0, "spent": 0.0, "phase": "repair", "board": board, "digest": d, "view": view,
                "best": {"board": board, "digest": d, "rank": list(rank(view))}, "final_ok": None,
                "variation": 0, "stalls": 0, "dry": 0, "offers": 0, "starts": {}, "seen": [d], "grown": 0, "tried": [],
                "mem": {}, "heat": {}, "escapes": [], "cannot": {}, "failed": self.fails, "stuck": {}, "streak": {}, "history": [], "end": None, "times": {"start": 0.0, "repair": 0.0, "judge": 0.0}}

    def _open(self, board, input):
        names = [c.name for c in self.checks] + [f"{p.rung}:{p.name}" for r in self.repairs.values() for p in r]
        ident = {"input": input or self.boards.digest(board), "seed": self.seed, "pieces": names, "state": STATE}
        old = self.store.load() if self.store else None
        if old and old.get("ident") == ident and old.get("end") != PASSED and self._there(old):
            self.s = dict(old, end=None)
            self.log(f"loop: continuing at round {old['round']} ({old['spent']:.0f} s spent so far)")
        else:
            t = self.clock()
            self.s = self._fresh(board() if callable(board) else board, ident)
            self.s["times"]["start"] = self.clock() - t
            self.notes.clear()
        self.notes.update(self.s.get("notes") or {})
        self.s["notes"] = self.notes
        self.tried, self.fails = set(self.s["tried"]), self.s["failed"]

    def _there(self, old):
        """The boards a stored state names are still what they were."""
        try:
            return all(self.boards.digest(b["board"]) == b["digest"] for b in (old, old["best"]))
        except OSError:
            return False

    def _save(self):
        if self.store:
            self.s["tried"] = sorted(self.tried)
            self.store.save(self.s)

    def _held(self):
        return {self.s["digest"], self.s["best"]["digest"]}

    def _release(self, board):
        if self.boards.digest(board) not in self._held():
            self.boards.discard(board)

    # ------------------------------------------------------------------------------------------------------------ judging

    def _judge(self, board, changed, old, final):
        """Every check on `board`: on what changed where the check can, the rest of its findings carried over."""
        view = {}
        for c in self.checks:
            if c.final and not final:
                continue
            prev = (old or {}).get(c.name)
            prev = None if prev and prev.get("failed") else prev              # nothing is carried over from a check that fell over
            r = self._checked(c, board, changed if prev is not None else None)
            fs, scope = list(r["findings"]), r.get("scope")
            if scope is not None and prev is not None:
                fs = [f for f in prev["findings"] if not touches(f, scope)] + fs
            view[c.name] = {"findings": sorted(fs, key=_worst_first), "not_checked": list(r.get("not_checked") or []),
                            "cost": float(r.get("cost", prev["cost"] if prev else 0.0)), "failed": bool(r.get("failed"))}
        return view

    def _checked(self, c, board, scope):
        """The result of one check.  A check that fell over has not checked: that is said, never read as a pass."""
        try:
            return c.run(board, scope)
        except FAILS as e:
            self._failed(f"check:{c.name}", e)
            return {"findings": [], "failed": True, "not_checked": [{"check": c.name, "missing_input": f"the check failed to run: {e}"}]}

    def _asked(self, r, f, v):
        """What a repair offers.  One that fell over offers nothing here; the next step is tried and the failure is written down."""
        try:
            return r.run(self.s["board"], self._handed(f, r), v, self._room())
        except FAILS as e:
            self._failed(f"{r.rung}:{r.name}#{v}", e)
            return None

    def _failed(self, step, e):
        self.fails.append({"round": self.s["round"] if self.s else 0, "step": step, "why": str(e)})
        self.log(f"loop: {step} failed to run: {e}")

    def _armed(self):
        """The final judge has open findings, or everything has passed: from then on it judges every candidate too."""
        mine = [self.s["view"].get(c.name) for c in self.checks if c.final]
        return self.s["phase"] == "optimize" or any(v and (v["findings"] or v["cost"]) for v in mine)

    def _final(self):
        """All other checks pass: the closing judge.  What it finds is an escape of ours and goes back in as findings."""
        s = self.s
        s["view"] = self._judge(s["board"], None, None, final=True)
        fresh = [f for c in self.checks if c.final for f in s["view"][c.name]["findings"] if f["hard"]]
        for f in fresh:
            s["escapes"].append({"round": s["round"], "rule": f["rule"], "kind": f["kind"], "at": f["at"], "items": f["items"],
                                 "nets": f["nets"], "refs": f["refs"]})
        s["final_ok"] = None if fresh else s["digest"]
        self._rerank()
        self.log(f"loop: final judge: {len(fresh)} fault(s) the other checks did not report" if fresh else "loop: final judge: clean")

    def _rerank(self):
        """The best board ranked by every check, the final judge among them: a rank from before the final judge has spoken says
        too little, and a board it stands for would be handed out in place of a better one that was kept later."""
        s = self.s
        mine, was = list(rank(s["view"])), s["best"]
        if was["digest"] != s["digest"]:
            theirs = list(rank(self._judge(was["board"], None, None, final=True)))
            if theirs <= mine:
                was["rank"] = theirs
                return
        s["best"] = {"board": s["board"], "digest": s["digest"], "rank": mine}
        if was["board"] != s["board"]:
            self._release(was["board"])

    # ------------------------------------------------------------------------------------------------------------ learning

    def _order(self, f):
        """Local rungs for a finding: what cured its kind before first, then the suggested one, then cheapest first; a rung that
        never cured this kind goes last."""
        mem = self.s["mem"].get(f"{f['kind']}|{f['rule']}", {})

        def place(rung):
            tries, cures = mem.get(rung, (0, 0))
            if cures:
                return (0, -cures / tries, LOCAL.index(rung))
            if tries >= DEMOTE_AFTER:
                return (3, 0, LOCAL.index(rung))
            return (1 if rung == f.get("action") else 2, 0, LOCAL.index(rung))
        return sorted(LOCAL, key=place)

    def _learn(self, f, rung, kept):
        if f is None:
            return
        m = self.s["mem"].setdefault(f"{f['kind']}|{f['rule']}", {}).setdefault(rung, [0, 0])
        m[0] += 1
        m[1] += int(kept)
        if not kept and _cell(f) is not None:
            c = "%d,%d" % _cell(f)
            self.s["heat"][c] = self.s["heat"].get(c, 0) + 1

    def _room(self):
        out = []
        for c, n in sorted(self.s["heat"].items()):
            i, j = (int(v) for v in c.split(","))
            out.append(([i * CELL_MM, j * CELL_MM, (i + 1) * CELL_MM, (j + 1) * CELL_MM], 1.0 + 0.5 * n))
        return out

    # ------------------------------------------------------------------------------------------------------------ one round

    def _sig(self, f, r, v):
        """What one try covers: tried once on a board, whichever finding leads to it."""
        if f is None or r.scope == "board":
            return f"{r.name}|{v}"
        return (_family(f) if r.scope == "group" else _ident(f)) + "|" + self._step(f, r, v)

    def _stuck(self, f):
        return self.s["stuck"].get(_ident(f)) or {"steps": [], "refused": 0, "made": []}

    def _step(self, f, r, v):
        """A step as the memory of a finding names it; with the faults of a refused try it is another step."""
        return f"{r.name}|{v}|+{len(self._stuck(f)['made'])}"

    def _handed(self, f, r):
        """The finding as a repair gets it."""
        if f is None:
            return None
        g = dict(f, made=self._stuck(f)["made"])
        return dict(g, like=self._like(f), streak=self.s["streak"].get(f"{_family(f)}|{r.name}", 0)) if r.scope == "group" else g

    def _note(self, f, step, res=None, view=None):
        """A step that did not help `f`.  With the view of a refused try: the hard faults it made with a net or a part it did not
        take join the finding."""
        if f is None:
            return
        m = self.s["stuck"].setdefault(_ident(f), {"steps": [], "refused": 0, "made": [], "nets": f["nets"], "refs": f["refs"], "box": f["box"]})
        m["steps"].append(step)
        if view is None:
            return
        m["refused"] += 1
        for g in made(self.s["view"], view) if res.get("changed") else ():
            if len(m["made"]) < MADE_MAX and _beyond(g, res["changed"]) and key(g) not in {x["key"] for x in m["made"]}:
                m["made"].append({"key": key(g), "nets": g["nets"], "refs": g["refs"], "box": g["box"], "at": g["at"]})

    def _like(self, f):
        """The other open findings that ask for the same cure as `f`, the nearest first."""
        far = lambda g: (math.dist(f["at"], g["at"]) if f["at"] and g["at"] else math.inf, _ident(g))      # noqa: E731
        fit = lambda g: g is not None and g is not f and _family(g) == _family(f) and not self._stuck(g)["refused"]      # noqa: E731
        same = [g for g in self._targets() if fit(g)]
        return sorted(same, key=far)

    def _steps(self, f):
        rungs = [OPTIMIZE] if f is None else self._order(f)
        for v in range(self.s["variation"] + 1):
            for rung in rungs:
                for r in self.repairs[rung]:
                    able = f is None or ((r.kinds is None or f["kind"] in r.kinds) and f["rule"] not in r.but and self._step(f, r, v) not in self._stuck(f)["steps"])
                    if able and self._sig(f, r, v) not in self.tried:
                        yield r, v

    def _targets(self):
        fs = findings(self.s["view"])
        if self.s["phase"] == "optimize":
            return [f for f in fs if not f["hard"]] + [None]
        return [f for f in fs if f["hard"] and not f.get("proof")]

    def _pick(self):
        for f in self._targets():
            for r, v in self._steps(f):
                return f, r, v
        return None

    def _row(self, what, target, kept, why=""):
        s = self.s
        n = counts(s["view"])
        row = {"round": s["round"], "t": round(s["spent"] + self.clock() - self.t0, 1), "hard": n["hard"], "soft": n["soft"],
               "not_checked": len(unchecked(s["view"])), "step": what, "target": target, "kept": kept, "why": why}
        s["history"].append(row)
        per = lambda d: f"{sum(d.values())}" + (" (" + ", ".join(f"{k} {v}" for k, v in d.items()) + ")" if d else "")    # noqa: E731
        self.log(f"loop: round {row['round']} {row['t']:.1f}s hard {per(n['hard'])} soft {per(n['soft'])} not-checked {row['not_checked']}"
                 f" | {what} {target} -> {'kept' if kept else 'undone'}{': ' + why if why else ''}")

    def _take(self, board, view, changed=None):
        """`board` becomes the board of the run.  What was learned about a finding stays while `changed` does not touch it."""
        s, old = self.s, self.s["board"]
        stuck = {} if changed is None else {i: m for i, m in s["stuck"].items() if not touches(m, changed)}
        s.update(board=board, digest=self.boards.digest(board), view=view, variation=0, stalls=0, stuck=stuck)
        self.tried.clear()
        if tuple(rank(view)) < tuple(s["best"]["rank"]):
            was, s["best"] = s["best"]["board"], {"board": board, "digest": s["digest"], "rank": list(rank(view))}
            if was != old:
                self._release(was)
        self._release(old)

    def _attempt(self, f, r, v):
        """One repair tried and judged. -> True kept, False undone, None when the piece has nothing to offer here."""
        s = self.s
        step = None if f is None else self._step(f, r, v)
        self.tried.add(self._sig(f, r, v))
        t = self.clock()
        res = self._asked(r, f, v)
        s["times"]["repair"] += self.clock() - t
        if res is None:
            self._note(f, step)
            s["cannot"][f"{r.rung}:{r.name}"] = s["cannot"].get(f"{r.rung}:{r.name}", 0) + 1
            return None
        s["offers"] += 1
        s["round"] += 1
        t = self.clock()
        view = self._judge(res["board"], res.get("changed"), s["view"], final=self._armed())
        s["times"]["judge"] += self.clock() - t
        why = refusal(s["view"], view)
        if self.boards.digest(s["board"]) != s["digest"]:
            raise RuntimeError(f"loop: repair {r.name} changed the board it was given; undo would not be exact")
        self._learn(f, r.rung, why is None)
        if f is not None and r.scope == "group":                     # a group repair that keeps curing may take more at once
            s["streak"][f"{_family(f)}|{r.name}"] = s["streak"].get(f"{_family(f)}|{r.name}", 0) + 1 if why is None else 0
        if why is None:
            self._take(res["board"], view, res.get("changed"))
            if s["phase"] == "optimize":                 # the final judge was part of the view: this board has passed too
                s["final_ok"] = s["digest"]
        else:
            self._note(f, step, res, view)
            self.boards.discard(res["board"])
        self._row(f"{r.rung}:{r.name}#{v}", _ident(f), why is None, why or res.get("note") or "")
        return why is None

    def _new_start(self):
        """Another placement, or as the last rung a larger board: a new start, judged whole.  The best board so far stays kept."""
        s = self.s
        for rung in STARTS:
            for r in self.repairs[rung]:
                i = s["starts"].get(r.name, 0)
                res = None if i < 0 else self._asked(r, None, i)
                s["starts"][r.name] = i + 1 if res else -1
                if not res:
                    continue
                d = self.boards.digest(res["board"])
                if d in s["seen"]:
                    self.boards.discard(res["board"])
                    continue
                s["seen"].append(d)
                s["offers"] += 1
                s["round"] += 1
                s["grown"] += rung == "board"
                self._take(res["board"], self._judge(res["board"], None, None, final=False))
                self._row(f"{rung}:{r.name}#{i}", "new start", True, res.get("note") or "")
                return True
        return False

    def _stall(self):
        """Nothing left to try on this board at this variation. -> False only when no piece has anything further to offer."""
        s = self.s
        s["dry"] = 0 if s["offers"] else s["dry"] + 1
        s["offers"] = 0
        if s["dry"] >= 2 or (s["dry"] and s["phase"] == "optimize"):
            return False
        s["stalls"] += 1
        if s["phase"] == "optimize" or s["stalls"] % 2 or not self._new_start():
            s["variation"] += 1
        return True

    def _round(self):
        while True:
            p = self._pick()
            if p is None:
                return self._stall()
            if self._attempt(*p) is not None or self._over():        # a step that offered nothing has cost time all the same
                return True

    # ------------------------------------------------------------------------------------------------------------ the run

    def _state(self):
        """The end state reached, or None while there is work."""
        s = self.s
        hard = [f for f in findings(s["view"]) if f["hard"]]
        if hard:
            return IMPOSSIBLE if all(f.get("proof") for f in hard) else None
        if s["final_ok"] != s["digest"]:
            self._final()
            return self._state()
        if unchecked(s["view"]):
            return NOT_CHECKED
        if s["phase"] != "optimize":
            s.update(phase="optimize", variation=0, stalls=0, dry=0, offers=1)
            self.tried.clear()
            self.log(f"loop: PASSED after {s['round']} round(s); the rest of the time makes the board better")
        return None

    def _over(self):
        return self.clock() - self.t0 >= self.seconds

    def run(self, board, input=None):
        """Repair `board` (never changed) and return the record; the best board is `record["board"]`.
        `input` names what the run was started from when `board` is made from it: then `board` may be a function that makes the
        start, called only when there is no stored state of the same input to continue."""
        self.t0 = self.clock()
        self._open(board, input)
        while True:
            end = self._state()
            if end is None and self._over():
                end = PASSED if self.s["phase"] == "optimize" else BUDGET
            if end is None and not self._round():
                end = PASSED if self.s["phase"] == "optimize" else EXHAUSTED
            if end:
                return self._end(end)
            self._save()

    def _next(self, end):
        if end == NOT_CHECKED:
            return "give the checks the inputs they name and run again"
        if end == IMPOSSIBLE:
            return "none: change the need or the parts the proofs name"
        p = self._pick()
        if p:
            return f"{p[1].rung}:{p[1].name}#{p[2]} on {_ident(p[0])}"
        return "variation " + str(self.s["variation"] + 1) + " of every rung, then another placement, then a larger board"

    def _end(self, end):
        s = self.s
        s["spent"] += self.clock() - self.t0
        s["end"] = end
        out = s["board"] if end == PASSED else s["best"]["board"]             # after a pass every kept board has passed
        view = s["view"] if end == PASSED else self._judge(out, None, None, final=True)
        left = [dict(f, key=key(f)) for f in findings(view)]
        rec = {"state": end, "exit": 0 if end == PASSED else 1, "board": out, "rounds": s["round"], "seconds": round(s["spent"], 1),
               "rank": list(rank(view)), "counts": counts(view), "left": left, "not_checked": unchecked(view),
               "next": None if end == PASSED else self._next(end), "escapes": s["escapes"], "learned": {"cured": s["mem"], "room": self._room()},
               "cannot": s["cannot"], "failed": s["failed"], "larger_board_steps": s["grown"], "history": s["history"],
               "times": {k: round(v, 1) for k, v in s["times"].items()}}
        self._save()
        n = rec["counts"]
        self.log(f"loop: {end} after {rec['rounds']} round(s), {rec['seconds']:.1f} s: hard {sum(n['hard'].values())}, "
                 f"soft {sum(n['soft'].values())}, not checked {len(rec['not_checked'])}" + (f"; next: {rec['next']}" if rec["next"] else ""))
        return rec
