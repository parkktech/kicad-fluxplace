"""The last step of the flow: the hand-over to an AI that finishes the board by hand.

`request()` writes the brief (data/ai-finish.md) followed by the facts of this board: what is open and what is in the way of it, the errors
and warnings of KiCad's check (those the input already had listed apart), what the router said, and the nets worth a second look.  It
changes no board and never fails a run."""
import collections
import math
import os

BRIEF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ai-finish.md")
SHOW = 40                                   # rows of one list; the rest is counted


def path_for(board):
    return os.path.splitext(board)[0] + ".ai-finish.md"


def in_the_way(M, net, a, b, wire):
    """{layer: [foreign items the straight track a-b would hit]}, for each layer in `wire`."""
    from . import hrgeom as HG
    rule = M.net_rule(net)
    hw, clr = rule["width"] / 2, rule["clearance"]
    pad = hw + clr + 0.5
    bb = (min(a[0], b[0]) - pad, min(a[1], b[1]) - pad, max(a[0], b[0]) + pad, max(a[1], b[1]) + pad)
    out = {}
    for ly in wire:
        hit = []
        for o in M.in_box(bb, ly):
            if M.foreign(o, net, "track") and HG.ob_gap(a, b, hw, o)[0] < max(clr, o.clr) - 1e-6:
                hit.append(o)
        out[ly] = hit
    return out


def detours(M, top=8):
    """The nets whose tracks are longest against what joins their pads: [(net, track mm, needed mm, vias)], worst first."""
    pads, mm, vias = collections.defaultdict(list), collections.Counter(), collections.Counter()
    for o in M.obs:
        if not o.net:
            continue
        if o.kind == "pad":
            pads[o.net].append(((o.bb[0] + o.bb[2]) / 2, (o.bb[1] + o.bb[3]) / 2))
        elif o.kind == "track" and o.g[0] == "seg":
            mm[o.net] += math.dist(o.g[1], o.g[2])
        elif o.kind == "via":
            vias[o.net] += 1
    rows = []
    for net, length in mm.items():
        P = sorted(set(pads[net]))
        if not 2 <= len(P) <= 12:
            continue
        need, seen, left = 0.0, [P[0]], P[1:]            # shortest set of straight lines that joins the pads
        while left:
            d, q = min((min(math.dist(p, s) for s in seen), p) for p in left)
            need, seen = need + d, seen + [q]
            left.remove(q)
        if length > 1.5 * need and length - need > 3:
            rows.append((net, round(length, 1), round(need, 1), vias[net]))
    return sorted(rows, key=lambda r: r[2] - r[1])[:top]


def _items(vs):
    out = []
    for v in vs[:SHOW]:
        its = v.get("items") or []
        p = (its[0].get("pos") or {}) if its else {}
        at = f" at {p['x']:.2f},{p['y']:.2f}" if "x" in p else ""
        out.append(f"- {v.get('type')}{at}: {v.get('description', '')} [{' | '.join(str(i.get('description', '')) for i in its[:2])}]")
    return out + ([f"- and {len(vs) - SHOW} more"] if len(vs) > SHOW else [])


def facts(board, d, only=None):
    """(rows of the open connections, rows of the detours) for `board`, whose KiCad check is `d`.  `only`: these nets."""
    from . import handroute as HR
    M = HR._model(board)
    O = HR.open_nets(board, raw=d, M=M)["connections"]
    planes = _planes(M)
    wire = [ly for ly in M.cu if ly not in planes]
    rows = []
    for c in O:
        if only is not None and c["net"] not in only:
            continue
        a, b = ((c[s]["x"], c[s]["y"]) for s in "ab")
        way = in_the_way(M, c["net"], a, b, wire)
        n = min((len(v) for v in way.values()), default=0)
        side = lambda s: f"{s.get('pin') or s.get('kind')} ({s.get('layer')}, {s['x']:.2f},{s['y']:.2f})"      # noqa: E731
        r = c["rules"]
        L = [f"- **{c['net']}**: {side(c['a'])} to {side(c['b'])}, {c['straight_mm']} mm straight; width {r['width']:.4g}, clearance "
             f"{r['clearance']:.4g}, via {r['via_dia']:.4g}/{r['via_drill']:.4g}" + (f"; {c['locked_copper_items']} locked items" if c["protected"] else "")]
        for ly, hit in way.items():
            names = collections.Counter(f"{o.kind} {o.net or o.ref or ''}".strip() + (" (locked)" if o.locked else "") for o in hit)
            txt = ", ".join(f"{k} x{v}" if v > 1 else k for k, v in names.most_common(6))
            L.append(f"  - {ly}: " + (f"{len(hit)} in the way: {txt}" + (", ..." if len(names) > 6 else "") if hit else "straight line free"))
        rows.append((n, c["straight_mm"], "\n".join(L)))
    return [r[2] for r in sorted(rows)], detours(M)


def _planes(M):
    """Layers that carry no track of their own and one or more areas: a run there would cut a plane."""
    used = {ly for o in M.obs if o.kind == "track" for ly in o.layers}
    zoned = {ly for z in M.zones for ly in z["fills"]}
    return {ly for ly in M.cu[1:-1] if ly in zoned and ly not in used}


def request(board, out, d, engine=None, d_in=None, routed=True):
    """Write the hand-over for `board` to `out` -> out.  d: its KiCad check; d_in: that of the board before routing (its items are listed
    apart); engine: the router's record; routed False: the router wrote no board, so `board` is its input."""
    from . import drcguard as DG
    from .freshproc import in_fresh_process
    with open(BRIEF, encoding="utf-8") as fh:
        L = [fh.read().rstrip(), "", "# This board", f"Start from: {os.path.abspath(board)}"]
    notes = list((engine or {}).get("notes") or [])
    only = None
    if not routed:
        L.append("The router's result broke a rule, so it wrote no board: this is its INPUT. The nets it could not place are listed; "
                 "route those by hand first, lock them, and run the router again for the rest.")
        only = {w for n in notes if n.split(" ", 1)[0] in ("sealed", "open", "conflict") for w in n.replace(":", " ").replace(",", " ").split()[1:]}
    n = len(d.get("unconnected_items") or [])
    try:
        opens, far = in_fresh_process("fluxplace.aifinish", "facts", board, d, sorted(only) if only else None)
    except Exception as e:                                       # the lists help; the hand-over must not depend on them
        opens, far = [f"- could not list them ({type(e).__name__}); KiCad counts {n}"], []
    else:
        n = len(opens)
    old = DG.keys_from_report(d_in, unconnected=False)[0] if d_in else collections.Counter()
    new, had = collections.defaultdict(list), []
    for v in d.get("violations") or []:
        k = DG.key_of(v)
        if old[k] > 0:
            old[k] -= 1
            had.append(v)
        else:
            new[v.get("severity")].append(v)
    L += ["", f"## Open connections: {n} (do them in this order)"] + (opens[:SHOW] or ["none"])
    L += [f"- and {len(opens) - SHOW} more"] if len(opens) > SHOW else []
    for sev in ("error", "warning"):
        L += ["", f"## {sev.capitalize()}s from KiCad's check: {len(new[sev])}"] + (_items(new[sev]) or ["none"])
    if had:
        n = collections.Counter(f"{v.get('severity')} {v.get('type')}" for v in had)
        L += ["", f"## In the input already, before routing: {len(had)}"] + [f"- {k} x{v}" for k, v in n.most_common()]
    if (engine or {}).get("layers"):
        L += ["", "## Layers, as the router used them"] + [f"- {x}" for x in engine["layers"]] + [f"- **check**: {x}" for x in engine.get("layer_notes") or []]
    L += ["", "## What the router said"] + ([f"- {n}" for n in notes[:SHOW]] or ["nothing to add"])
    L += ["", "## Worth a look: the longest detours"]
    L += [f"- {n}: {a} mm of track where {b} mm joins its pads, {v} vias" for n, a, b, v in far] or ["none over 1.5 times the straight lines"]
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return out


def last_step(board, before=None, engine=None, kicad_cli="kicad-cli"):
    """The hand-over as the last step of a flow that stops at `board`, routed or not -> the line that names it.  before: the flow's input."""
    from . import drcguard as DG
    try:
        d_in = DG.drc_json(before, kicad_cli) if before and os.path.exists(before) else None
        ask = request(board, path_for(board), DG.drc_json(board, kicad_cli), engine=engine, d_in=d_in)
    except Exception as e:                                       # a note must never turn a finished flow into a failed one
        return f"last step, the AI finish: no hand-over written ({type(e).__name__}: {e})"
    return f"last step, the AI finish: read and do {ask}"
