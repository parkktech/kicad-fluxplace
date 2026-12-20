"""Repeated circuits, found from the netlist alone: the N channels of a board without anyone naming them.

Two parts are alike when they have the same footprint and value and sit in the same surroundings: colour refinement over the part /
net graph (pin numbers count), where a part whose surroundings exist once (a controller, a connector, a fixed part) is told apart from
the others but the pin it is reached through is not: channel 3 is channel 3 whichever pin of the controller drives it.  What is left
after the one-of-a-kind parts and nets (a controller, a supply) are taken out falls into connected pieces; pieces with the same colours are instances of one
circuit, and equal colours name the corresponding parts.  Explicit replicated blocks (`[placement.template.X] kind = "replicate"`,
blockdef.py) need none of this; nothing here is ever a requirement, only a proposal the placer may use when it is legal and no worse."""
import hashlib
from collections import Counter, defaultdict

from . import netclass as NC


def _h(*a):
    return hashlib.sha1(repr(a).encode()).hexdigest()[:16]


def colours(B, fixed=()):
    """{ref: colour}, {net: colour} at the fixed point."""
    parts = B["parts"]
    pads = NC.net_pads(B)
    col = {r: _h(p.get("fp"), p.get("value"), len(p["pads"]), p["side"], r if r in fixed else "") for r, p in parts.items()}
    net = {}
    classes = 0
    for _ in range(len(parts) + 1):
        count = Counter(col.values())
        # through a one-of-a-kind part the pin number says which channel it is, not what the channel is
        net = {n: _h(sorted((col[p["ref"]], "" if count[col[p["ref"]]] == 1 else str(p["num"])) for p in ps)) for n, ps in pads.items()}
        new = {}
        for r, p in parts.items():
            if count[col[r]] == 1:
                new[r] = col[r]
            else:
                new[r] = _h(col[r], sorted((str(q["num"]), net.get(q["net"], "")) for q in p["pads"]))
        k = len(set(new.values()))
        col = new
        if k == classes:
            break
        classes = k
    return col, net


def find(B, fixed=(), min_parts=2):
    """[[{colour key: ref}, ...], ...]: groups of instances, each instance a dict with the same keys; largest group first."""
    col, net = colours(B, fixed)
    count = Counter(col.values())
    live = {r for r in B["parts"] if count[col[r]] > 1 and r not in fixed}
    par = {r: r for r in live}

    def root(r):
        while par[r] != r:
            par[r] = par[par[r]]
            r = par[r]
        return r

    adj = defaultdict(set)
    nets = Counter(net.values())
    for n, ps in NC.net_pads(B).items():
        if nets[net[n]] < 2:                      # a net that exists once is common to the instances (a supply, a bus), not part of one
            continue
        rs = sorted({p["ref"] for p in ps if p["ref"] in live})
        for r in rs[1:]:
            par[root(r)] = root(rs[0])
        for r in rs:
            adj[r].update(x for x in rs if x != r)
    comp = defaultdict(list)
    for r in sorted(live):
        comp[root(r)].append(r)
    kinds = defaultdict(list)
    for rs in comp.values():
        if len(rs) >= min_parts:
            kinds[tuple(sorted(col[r] for r in rs))].append(rs)
    out = []
    for key, insts in sorted(kinds.items()):
        if len(insts) < 2:
            continue
        named = [_name(rs, col, adj) for rs in sorted(insts)]
        if all(set(n) == set(named[0]) for n in named):
            out.append(named)
    return sorted(out, key=lambda g: (-len(g) * len(g[0]), sorted(g[0].values())))


def _name(rs, col, adj):
    """{key: ref}: the colour, and for parts of equal colour inside one instance their order in a walk from the parts already told apart."""
    left, out, seen = set(rs), {}, {}
    while left:
        c = Counter(col[r] for r in left)
        one = sorted(r for r in left if c[col[r]] == 1)
        if not one:
            one = [min(left, key=lambda r: (sorted(str(seen[x]) for x in adj[r] if x in seen) == [], sorted(str(seen[x]) for x in adj[r] if x in seen), col[r], r))]
        for r in one:
            k = (col[r], sum(1 for q in out if q[0] == col[r]))
            out[k] = r
            seen[r] = k
            left.discard(r)
    return out


def module_sets(groups, M):
    """the same instances as lists of movable module indices [[i, j, ...] per instance] per group, corresponding by position; only
    instances whose parts make up whole modules."""
    idx = {m["name"]: i for i, m in enumerate(M["modules"])}
    out = []
    for g in groups:
        rows = []
        for inst in g:
            refs = set(inst.values())
            row, ok = [], True
            for k in sorted(inst):
                r = inst[k]
                i = idx[M["of"][r]]
                m = M["modules"][i]
                if m["anchor"] == r and not m["fixed"]:
                    row.append((k, i))
                ok &= m["anchor"] in refs
            if ok and row:
                rows.append(row)
        keys = Counter(tuple(k for k, _ in r) for r in rows)
        if not keys:
            continue
        best = max(sorted(keys), key=keys.get)
        rows = [[i for _, i in r] for r in rows if tuple(k for k, _ in r) == best]
        if len(rows) > 1:
            out.append(rows)
    return out
