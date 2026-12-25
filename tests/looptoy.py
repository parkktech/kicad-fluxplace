"""Stand-ins for the pieces of the repair loop: a board is a dict of planted faults, every piece a few lines.

A fault names the check that sees it and the rung that cures it, so a test can say exactly what the loop has to find out:
  {"check", "kind", "rule", "cure": rung, "nets", "refs", "at", "missing", "hard",
   "from": first variation that cures, "breaks": {variation: [fault, ...]} side effects of the cure, "room": least history cost at
   its place before the cure works, "index": first placement that cures, "proof": text}
"""
import copy
import hashlib
import json

from fluxplace import loop as L


def fault(check, kind, rule, cure, name=None, **kw):
    return dict({"check": check, "kind": kind, "rule": rule, "cure": cure, "name": name or rule, "nets": [], "refs": [], "at": [10.0, 10.0],
                 "missing": 1.0, "hard": True}, **kw)


def planted():
    """One fault of every kind the real checks report, each cured by another rung."""
    return [fault("drc", "drc", "hole_clearance", "adjust", nets=["TIE_A"], at=[12, 8]),            # hole too near a net-tie bar
            fault("drc", "drc", "starved_thermal", "supplies", nets=["VA"], refs=["C4"], at=[30, 8]),   # starved spoke
            fault("signoff", "electrical", "supply_width", "supplies", nets=["VB"], at=[40, 22], missing=0.6),    # narrow supply
            fault("signoff", "electrical", "pair_uncoupled", "net", nets=["D+", "D-"], at=[55, 30], missing=0.4, **{"from": 1}),
            fault("signoff", "electrical", "return_path_slot", "area", nets=["CLK"], at=[20, 40]),   # signal over a slot
            fault("drc", "drc", "courtyards_overlap", "parts", refs=["R7", "U2"], at=[70, 12]),       # part too close
            fault("drc", "making", "isolated_copper", "adjust", nets=["GND"], at=[80, 50], missing=0.2),
            fault("silk", "silk", "silk_over_pad", "adjust", refs=["R9"], at=[66, 44], missing=0.3)]


def board(faults=(), cost=10.0, **kw):
    return dict({"faults": {f["name"]: f for f in faults}, "cost": cost, "tries": 0, "place": 0, "size": 0, "done": [], "no_input": []}, **kw)


def as_finding(x):
    return L.finding(x["kind"], x["rule"], hard=x["hard"], at=x["at"], nets=x["nets"], refs=x["refs"], missing=x["missing"],
                     proof=x.get("proof"), action=x.get("says"))


class Boards:
    def __init__(self):
        self.dropped = 0

    def digest(self, b):
        return hashlib.sha1(json.dumps(b, sort_keys=True).encode()).hexdigest()

    def discard(self, b):
        self.dropped += 1

    def save(self, b, path):
        with open(path, "w") as f:
            json.dump(b, f)


def check(name, scopes=None, final=False, costly=False):
    def run(b, scope):
        if scopes is not None:
            scopes.append((name, scope))
        fs = [as_finding(x) for x in b["faults"].values() if x["check"] == name]
        out = {"findings": [f for f in fs if L.touches(f, scope)], "scope": scope,
               "not_checked": [{"check": name, "missing_input": m} for c, m in b["no_input"] if c == name]}
        return dict(out, cost=b["cost"]) if costly else out
    return L.Check(name, run, final)


def _roomy(x, room):
    here = max([f for box, f in room if not L._apart(box, [x["at"][0], x["at"][1]] * 2)], default=1.0)
    return here >= x.get("room", 1.0)


def repair(rung, calls, top=2):
    """The repair of one rung: cures the faults that name it, changes the copper (tries) either way."""
    def run(b, f, v, room):
        calls.append((Boards().digest(b), L.key(f), rung, v))
        if v > top:
            return None
        new = copy.deepcopy(b)
        new["tries"] += 1
        changed = {"nets": f["nets"], "refs": f["refs"], "box": f["box"]}
        for name, x in b["faults"].items():
            if L.key(as_finding(x)) == L.key(f) and x["cure"] == rung and v >= x.get("from", 0) and _roomy(x, room):
                del new["faults"][name]
                new["faults"].update({y["name"]: y for y in (x.get("breaks") or {}).get(str(v), [])})
                new["no_input"] += x.get("loses", [])
        return {"board": new, "changed": changed, "note": rung}
    return L.Repair(rung, "toy-" + rung, run)


def start(rung, calls, count):
    """Another placement (index i) or a larger board step: a new board, the faults that only this cures are gone."""
    def run(b, f, i, room):
        calls.append((Boards().digest(b), None, rung, i))
        if i >= count:
            return None
        new = copy.deepcopy(b)
        new.update(place=i + 1) if rung == "placement" else new.update(size=b["size"] + 1, cost=b["cost"] + 5)
        new["faults"] = {n: x for n, x in b["faults"].items() if not (x["cure"] == rung and i >= x.get("index", 0))}
        return {"board": new, "changed": None, "note": f"{rung} {i}"}
    return L.Repair(rung, "toy-" + rung, run)


def optimizer(moves):
    """Moves that make the board cheaper; some of them would break it.  Variation i = the i-th move not yet made."""
    def run(b, f, v, room):
        todo = [m for m in moves if m["name"] not in b["done"]]
        if v >= len(todo):
            return None
        m, new = todo[v], copy.deepcopy(b)
        new["done"].append(m["name"])
        new["cost"] -= m["gain"]
        new["faults"].update({y["name"]: y for y in m.get("breaks", [])})
        return {"board": new, "changed": None, "note": m["name"]}
    return L.Repair(L.OPTIMIZE, "toy-optimize", run)


def pieces(calls=None, scopes=None, without=(), placements=0, steps=0, moves=(), top=2):
    calls = [] if calls is None else calls
    checks = [check("drc", scopes), check("signoff", scopes), check("silk", scopes), check("look", scopes, costly=True),
              check("kicad", scopes, final=True)]
    repairs = [repair(r, calls, top) for r in L.LOCAL if r not in without]
    repairs += [start("placement", calls, placements), start("board", calls, steps), optimizer(list(moves))]
    return L.Pieces(Boards(), checks, repairs)


class Clock:
    """Time that moves one second per round of the loop, so a budget cuts at the same place every time."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now
