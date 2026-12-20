"""Trace-finishing stage driver (TRACE-FINISH-SPEC 3.3, 4; RECIPE-TRACE-FINISH T1a).

T2 (B8): the stage ends with a guarded clean pass (`clean`): zero-length segments, duplicate segments, stacked vias and dangling
segments / vias are removed category by category, each kept only when the DRC key multiset (opens per net) does not get worse;
the ends KiCad flags "track not centred on via" are then moved onto the via centre (`centre`, snapiter fallbacks, same guard).

T3: the guarded repairs of finishfix (stale copper, power width, acid traps, return vias) on the T2 board; a HARD row they make worse hands
the T2 board on instead.

T1a: F0 base record (HARD rows that have a measure now), the corner / bend / junction measures of tfmeasure, the score,
events, and finish.json. F8 is measured afresh when T2 changed copper, else F8 = F0 again. Disabled ([finish] enabled not
true): the stage is a no-op and writes nothing.
"""
import collections
import json
import math
import os
import shutil
import threading
import time

from . import events

RULES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "trace_finish_rules.json")
STAGE = "trace-finish"
HEARTBEAT_S = 2.0
H_MIN_WIDTH = 0.10          # H2 fab floor (PCBWay / JLCPCB); spec section 1


try:
    from .projfile import save_board as _save_board
except ImportError:                                   # run as a script (helper process)
    from projfile import save_board as _save_board


def load_rules():
    with open(RULES_PATH, encoding="utf-8") as f:
        return json.load(f)["rules"]


def _drc(path, **kw):
    from . import drcguard
    return drcguard.drc_json(path, **kw)


def _heartbeat(stop, label, stage=STAGE):
    """progress every HEARTBEAT_S while the DRC child runs (the only long step)."""
    while not stop.wait(HEARTBEAT_S):
        events.emit("progress", stage, phase=label, note="drc running")


def _beating(label, fn, stage=STAGE):
    """fn() with a progress event every HEARTBEAT_S while it runs (DRC, pair lengths and the manifest seed are the long steps)."""
    stop = threading.Event()
    events.emit("progress", stage, phase=label, note="start")
    t = threading.Thread(target=_heartbeat, args=(stop, label, stage), daemon=True)
    t.start()
    try:
        return fn()
    finally:
        stop.set()
        t.join(timeout=HEARTBEAT_S + 1)


def _drc_base(board, kicad_cli):
    """One DRC run (drcguard.drc_json, a temp copy): key multiset, violations and opens."""
    from . import drcguard
    d = _beating("F0 drc", lambda: _drc(board, kicad_cli=kicad_cli))
    keys, (vio, unc) = drcguard.keys_from_report(d, unconnected=False)
    for u in d.get("unconnected_items", []):                     # opens per NET: kicad-cli names another item pair for the same open each run
        for n in drcguard.unc_nets(u) or ["?"]:
            keys[("Unet", (n,))] += 1
    return {"keys": {json.dumps(list(k[0:1]) + [list(k[1])]): n for k, n in keys.items()},
            "types": collections.Counter(k[0] for k in keys.elements()), "violations": vio, "opens": unc,
            "report": d.get("violations", [])}


def _count_type(types, name):
    return sum(n for t, n in types.items() if t == name)


HARD_DETAIL = ("rows", "pairs", "unmeasured", "over", "graded", "sites", "drc")   # measure detail kept in finish.json legality


def _hard_row(hid, m, src, limit=None):
    """a HARD row from a measure result {base, ...} or {not_measured}."""
    if "not_measured" in m:
        return {"id": hid, "base": None, "limit": None, "source": None, "ok": None, "not_measured": m["not_measured"]}
    return {"id": hid, "base": m["base"], "limit": m.get("limit", limit), "source": src, "ok": None,
            **{k: m[k] for k in HARD_DETAIL if k in m}}


def f0(board, B, cons, spec, cls, kicad_cli="kicad-cli", X=None, audit=None, phase="F0"):
    """Base record: HARD rows (H1-H10) and the sites of every PRACTICE rule. `audit` (pairaudit result) is passed back in for F8
    so the 2-minute kicad-cli length run happens once (no pass edits copper in T1b)."""
    from . import tfmeasure as TM
    base = _drc_base(board, kicad_cli)
    types = base["types"]
    X = X or TM.context(B, cons, spec, board)
    if audit is None:
        audit = _beating("F0 pair lengths", lambda: TM.pair_audit(B, X, cons))
    widths = collections.defaultdict(lambda: None)
    for s in B["segs"]:
        c = cls.get(s["net"], "GEN")
        widths[c] = s["w"] if widths[c] is None else min(widths[c], s["w"])
    events.emit("progress", STAGE, phase=f"{phase} measure", note="HARD rows")
    hard = [{"id": "H1", "base": _count_type(types, "clearance"), "limit": 0, "source": "DRC", "ok": None},
            {"id": "H2", "base": {k: v for k, v in widths.items()}, "limit": H_MIN_WIDTH, "source": "FAB",
             "ok": all(v >= H_MIN_WIDTH for v in widths.values() if v is not None)},
            _hard_row("H3", TM.h3(B, X), "FAB"),
            _hard_row("H4", TM.h4(B, X, _count_type(types, "hole_to_hole")), "FAB"),
            {"id": "H5", "base": _count_type(types, "copper_edge_clearance"), "limit": 0, "source": "DRC", "ok": None},
            _hard_row("H6", TM.h6(B, X, board), "FAB"),
            _hard_row("H7", TM.h7(B, X), "DATASHEET"),
            _hard_row("H8", TM.h8(audit), "STD"),
            _hard_row("H9", TM.h9(audit, cons), "STD"),
            {"id": "H10", "base": {"opens": base["opens"], "drc_keys": sum(types.values())},
             "limit": "base record F0", "source": "DRC", "ok": None}]
    sites = {}
    sites["C1"] = TM.c1_sites(B)
    sites["C2"] = TM.c2_sites(B)
    sites["C3"] = TM.c3_sites(B)
    sites["C4"] = TM.c4_sites(B)
    sites["C5"] = TM.c5_sites(B, cls)
    sites["C11"] = TM.c11_sites(X, audit)
    sites["C13"] = TM.c13_sites(B)
    sites["C14"] = TM.c14_sites(B)
    sites["C15"] = TM.c15_sites(B)
    sites["M1"] = TM.m1_sites(B, float((cons.get("fab") or {}).get("acid_trap_deg", 60.0)))
    sites["M9"] = TM.m9_sites(B)
    sites["M2"] = TM.drc_sites(base["report"], "copper_sliver")
    sites["M4"] = TM.drc_sites(base["report"], "isolated_copper")
    for i, (rid, fn) in enumerate(sorted(TM.SITES.items())):
        events.emit("progress", STAGE, phase=f"{phase} measure {rid}", note="rule", pct=round(100.0 * i / len(TM.SITES), 1))
        sites[rid] = fn(B, X)
    return {"hard": hard, "drc": {str(k): v for k, v in base["keys"].items()}, "sites": sites, "facts": TM.facts(B, X),
            "violations": base["violations"], "opens": base["opens"], "_audit": audit, "_X": X}


def practice_rows(rec, cls, rules):
    """One PRACTICE row per rule: score per class, counts, and the rules with no measure yet listed by name."""
    rows, not_measured = [], []
    for r in rules:
        if r["tag"] != "PRACTICE":
            continue
        sites = rec["sites"].get(r["id"])
        if sites is None:
            not_measured.append(r["id"])
            continue
        by_cls = collections.defaultdict(list)
        for s in sites:
            by_cls[cls.get(s.get("net"), "GEN")].append(s["state"])
        from . import tfmeasure as TM
        if not sites:
            rows.append({"id": r["id"], "ok": None, "value": None, "limit": 0, "cls": "-", "already": 0, "applied": 0,
                         "not_possible": 0, "refused": 0, "open": 0, "report_only": r.get("report_only", False)})
        for c, states in sorted(by_cls.items()):
            val, elig = TM.score_of(states)
            rows.append({"id": r["id"], "ok": None, "value": val, "limit": elig, "cls": c,
                         "already": states.count("already"), "applied": states.count("applied"),
                         "not_possible": states.count("not_possible"), "refused": states.count("refused"),
                         "open": states.count("open"), "report_only": r.get("report_only", False),
                         "reasons": dict(collections.Counter(s.get("reason") for s in sites if s["state"] == "not_possible"
                                                             and cls.get(s.get("net"), "GEN") == c))})
    return rows, not_measured


def _emit_criteria(phase, rec, rows, scores, worse=()):
    for h in rec["hard"]:
        ok = (h["id"] not in worse) if phase == "F8" else h.get("ok")
        text = h.get("not_measured") or f"{h['id']} base {h.get('base')} limit {h.get('limit')}"
        events.emit("criteria", STAGE, phase=phase, hard=True, id=h["id"], value=h.get("base"), text=text, base=h.get("base"),
                    limit=h.get("limit"), ok=ok, note=h.get("not_measured", ""))
    for r in rows:
        events.emit("criteria", STAGE, phase=phase, hard=False, id=r["id"], ok=None, value=r["value"],
                    limit=r["limit"], cls=r["cls"], already=r["already"], applied=r["applied"],
                    not_possible=r["not_possible"], refused=r["refused"], open=r["open"])
    for k, v in scores.items():
        events.emit("criteria", STAGE, phase=phase, hard=False, id="SCORE", ok=None, value=v, cls=k)


def _worse(f0_rec, f8_rec):
    """HARD rows (base numbers) that got worse from F0 to F8: the stage gate is 'not worse'."""
    worse = []
    a = {h["id"]: h.get("base") for h in f0_rec["hard"]}
    b = {h["id"]: h.get("base") for h in f8_rec["hard"]}
    for k in ("H1", "H3", "H4", "H5", "H6", "H7", "H8", "H9"):
        if isinstance(a.get(k), int) and isinstance(b.get(k), int) and b[k] > a[k]:
            worse.append(k)
    if isinstance(a.get("H2"), dict) and isinstance(b.get("H2"), dict) and \
            any(v is not None and b["H2"].get(c) is not None and b["H2"][c] < v for c, v in a["H2"].items()):
        worse.append("H2")
    if isinstance(a.get("H10"), dict) and isinstance(b.get("H10"), dict) and (
            b["H10"]["opens"] > a["H10"]["opens"] or
            any(n > f0_rec["drc"].get(k, 0) for k, n in f8_rec["drc"].items())):
        worse.append("H10")
    return worse


# ---- T2 clean pass (B8) ------------------------------------------------------------------------------------------------------

CLEAN_CATS = ("zero", "duplicate", "stacked", "dangling")      # order matters: dangling last (it sees the copper the others left)


def authorize(base, cand, clean_rows=()):
    """The authorized write set of the T2 passes (B8): {net: {"remove": [hash], "add": [hash]}} for the items that differ between `base`
    and `cand` AND qualify: an item the clean pass named (zero-length, exact duplicate, KiCad-flagged dangling); a track end moved
    (old and new point both inside the copper of a same-net via); a track inside one via's copper dropped; a via moved by no more than its
    radius onto a same-net track end; a joiner inside via copper. Any other difference is left out, so the commit point refuses it."""
    from . import boardwrite as BW
    A, C = BW.net_rows(base), BW.net_rows(cand)
    allow = {}

    def put(net, kind, h):
        allow.setdefault(net, {"remove": [], "add": []})[kind].append(h)

    for net in sorted(set(A) | set(C)):
        ca, cc = {}, {}
        for h, r in A.get(net, []):
            ca.setdefault(h, [r, 0])[1] += 1
        for h, r in C.get(net, []):
            cc.setdefault(h, [r, 0])[1] += 1
        rem = [(h, r) for h, (r, n) in ca.items() for _ in range(max(0, n - cc.get(h, [0, 0])[1]))]
        add = [(h, r) for h, (r, n) in cc.items() for _ in range(max(0, n - ca.get(h, [0, 0])[1]))]
        if not rem and not add:
            continue
        named = {}
        for n_, h, _cat in clean_rows:
            if n_ == net:
                named[h] = named.get(h, 0) + 1
        left = []
        for h, r in rem:
            if named.get(h, 0) > 0:
                named[h] -= 1
                put(net, "remove", h)
            else:
                left.append((h, r))
        rem = left
        vias = [r for _h, r in A.get(net, []) + C.get(net, []) if r[0] == "via"]

        def in_via(p, v):
            return math.hypot(p[0] - v[1][0], p[1] - v[1][1]) <= v[2] / 2 + 1e-3

        def same_via(p, q):
            return any(in_via(p, v) and in_via(q, v) for v in vias)

        # tracks inside one via's copper vanish (both ends on the centre)
        left = []
        for h, r in rem:
            if r[0] != "via" and same_via(r[2][0], r[2][1]):
                put(net, "remove", h)
            else:
                left.append((h, r))
        rem = left
        # track end moves: same net, layer, width, lock; one end kept, the other moved inside one via's copper
        add_left = list(add)
        left = []
        for h, r in rem:
            hit = None
            if r[0] != "via":
                for i, (_h2, r2) in enumerate(add_left):
                    if r2[0] == r[0] and r2[1] == r[1] and r2[3:] == r[3:]:
                        shared = set(r[2]) & set(r2[2])
                        if len(shared) == 1:
                            p = (set(r[2]) - shared).pop()
                            q = (set(r2[2]) - shared).pop()
                            if same_via(p, q):
                                hit = i
                                break
            else:                                       # a via moved by at most its radius onto a same-net track end of the candidate
                for i, (_h2, r2) in enumerate(add_left):
                    if r2[0] == "via" and r2[2:] == r[2:] and math.hypot(r2[1][0] - r[1][0], r2[1][1] - r[1][1]) <= r[2] / 2 + 1e-3 and any(
                            r3[0] != "via" and r2[1] in r3[2] for _h3, r3 in C.get(net, [])):
                        hit = i
                        break
            if hit is None:
                left.append((h, r))
            else:
                h2, _r2 = add_left.pop(hit)
                put(net, "remove", h)
                put(net, "add", h2)
        rem = left
        for h, r in add_left:                           # a joiner: a short track inside a via's copper
            if r[0] != "via" and same_via(r[2][0], r[2][1]):
                put(net, "add", h)
    return allow


def authorize_diff(base, cand, allow):
    """`allow` plus every item that differs between `base` and `cand`: the write set of the T3 repairs (finishfix), each of which was
    kept by its own guard. -> allow."""
    from . import boardwrite as BW
    A, C = BW.net_rows(base), BW.net_rows(cand)
    for net in sorted(set(A) | set(C)):
        ca, cc = (collections.Counter(h for h, _r in X.get(net, [])) for X in (A, C))
        for kind, hs in (("remove", ca - cc), ("add", cc - ca)):
            if hs:
                allow.setdefault(net, {"remove": [], "add": []})[kind] += list(hs.elements())
    return allow


def _clean_worker(src, dst, cats, dangling=()):
    """Fresh-process worker of `clean`: remove the items of the categories `cats` from `src`, save as `dst`.
    -> {category: count, "nets": [net names of the removed items]}. `dangling`: the item uuids KiCad's DRC reports as track_dangling /
    via_dangling (KiCad's own connectivity decides, never a geometry of ours). Items are only marked while the passes run and removed at the end (a board.Remove mid-way decays pcbnew's bindings)."""
    import pcbnew
    b = pcbnew.LoadBoard(src)
    got = {c: 0 for c in cats}
    if b is None:                                       # a file pcbnew cannot read has nothing to clean (and nothing is written)
        return got
    gone = {}                                           # uuid -> item

    def uid(t):
        return t.m_Uuid.AsString()

    def items():
        trk = [t for t in b.GetTracks() if uid(t) not in gone]
        return ([t for t in trk if t.Type() == pcbnew.PCB_TRACE_T], [t for t in trk if t.Type() == pcbnew.PCB_VIA_T])

    from . import boardwrite as BW
    rows = []                                           # [net, hash, category] of every item removed: the authorized write set

    def kill(t, cat):
        gone[uid(t)] = t
        got[cat] += 1
        rows.append([t.GetNetname(), BW.row_hash(BW.item_row(b, t)), cat])

    tracks, vias = items()
    if "zero" in cats:
        for t in tracks:
            if t.GetStart() == t.GetEnd():
                kill(t, "zero")
        tracks, vias = items()
    if "duplicate" in cats:                             # EXACT duplicates only: same net, layer, ends, width and lock
        seen = set()
        for t in tracks:
            h = BW.row_hash(BW.item_row(b, t))
            if (t.GetNetCode(), h) in seen:
                kill(t, "duplicate")
            seen.add((t.GetNetCode(), h))
        tracks, vias = items()
    if "stacked" in cats:                               # identical stacked vias (same position, size, drill, span, lock)
        seen = set()
        for v in vias:
            h = BW.row_hash(BW.item_row(b, v))
            if (v.GetNetCode(), h) in seen:
                kill(v, "stacked")
            seen.add((v.GetNetCode(), h))
    if "dangling" in cats:
        want = set(dangling)
        areas = [z.Outline() for z in b.Zones() if z.GetIsRuleArea()]
        for t in tracks + vias:
            in_area = t.Type() == pcbnew.PCB_VIA_T and any(a.Contains(t.GetPosition()) for a in areas)
            if uid(t) in want and not in_area:          # a via inside a rule area (thermal array / forbid window, B7) stays
                kill(t, "dangling")
    got["nets"] = sorted({t.GetNetname() for t in gone.values()})
    got["rows"] = rows
    for t in gone.values():
        b.Remove(t)
    if gone:
        _save_board(pcbnew, b, dst)
    return got


def _guard_ok(d0, d1, ignore=()):
    """True when the DRC report d1 is not worse than d0: no key (opens counted per net) that d0 does not have at least as often.
    `ignore`: violation types left out of the comparison."""
    from . import drcguard as DG
    return not [k for k in DG.new_keys(DG.keys_per_net(d0), DG.keys_per_net(d1)) if k[0] not in ignore]


DANGLING_TYPES = ("track_dangling", "via_dangling")
T2_BUDGET_S = 900.0                             # T2 guarded clean: no new batch split after this (stage time box)


def _dangling_by_net(d, typ):
    """{net: [uuid]} of the items KiCad reports under violation `typ` (the net comes from the item description 'Track [NET] on ...')."""
    import re
    out = {}
    for v in d.get("violations", []):
        if v.get("type") == typ:
            for it in v.get("items", []):
                if it.get("uuid"):
                    m = re.search(r"\[([^\]]*)\]", str(it.get("description", "")))
                    out.setdefault(m.group(1) if m else "?", set()).add(it["uuid"])
    return {n: sorted(u) for n, u in out.items()}


def clean(board, out, kicad_cli="kicad-cli", cats=CLEAN_CATS):
    """T2 guarded clean pass: each category in `cats` is applied to the accepted board and kept only when `_guard_ok` (no DRC key that the
    accepted board does not have as often, opens counted per net); `out` is written (a copy of `board` when nothing was kept).
    "dangling" removes what KiCad's DRC reports as track_dangling, then via_dangling, repeated while something is removed (a removed
    stub can expose the next one), each batch its own guarded step.
    -> {"removed": {cat: n}, "refused": {cat: reason}, "nets": [nets touched], "drc_before": n, "drc_after": n, "report": DRC of out}."""
    from .freshproc import in_fresh_process
    cur = out + ".clean-cur.kicad_pcb"
    shutil.copyfile(board, cur)
    _pro_copy(board, cur)
    d_full0 = _drc(cur, kicad_cli=kicad_cli)
    import subprocess, sys
    subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "fill_helper.py"), cur], capture_output=True, timeout=600)
    _pro_copy(board, cur)                       # fills saved in `cur`: the fill-free trial DRCs see zone-joined ends as joined
    # 2026-11-27 (W16 route-9 copy: T2 ran > 43 min, ~100 guarded steps x 20 s refilled DRC): every trial only REMOVES copper, and a
    # stale zone fill cannot add a violation where copper was removed, so the per-step guard compares fill-free DRCs (6 s); one refilled
    # DRC at the end must not be worse than the refilled start, else the input board is kept. T2_BUDGET_S stops further splitting.
    d_cur = _drc(cur, kicad_cli=kicad_cli, refill=False)
    t_end = time.time() + T2_BUDGET_S
    res = {"removed": {}, "refused": {}, "nets": [], "rows": [], "drc_before": len(d_full0.get("violations", []))}
    trial = out + ".clean-trial.kicad_pcb"

    def step(cat, uuids=(), count_refused=True, cascade=False):
        """one guarded batch -> True when kept (the accepted board and its report advance). `cascade`: the tracks the removal leaves
        dangling (a via was their only far end) go in the same batch, so a dead-end via and its stub leave together (w70)."""
        nonlocal d_cur
        r = in_fresh_process("fluxplace.tracefinish", "_clean_worker", cur, trial, [cat], uuids)
        n = r[cat]
        if not n or not os.path.exists(trial):
            return False
        _pro_copy(board, trial)
        d_new = _drc(trial, kicad_cli=kicad_cli, refill=False)
        if cascade:
            def dangling_tracks(d):
                return {u for v in _dangling_by_net(d, "track_dangling").values() for u in v}
            seen = dangling_tracks(d_cur)
            nxt = trial + ".next"
            for _ in range(8):
                new = sorted(dangling_tracks(d_new) - seen)
                if not new:
                    break
                r2 = in_fresh_process("fluxplace.tracefinish", "_clean_worker", trial, nxt, [cat], new)
                if not r2[cat] or not os.path.exists(nxt):
                    break
                os.replace(nxt, trial)
                _pro_copy(board, trial)
                n += r2[cat]
                r["nets"] += r2["nets"]
                r["rows"] += r2["rows"]
                d_new = _drc(trial, kicad_cli=kicad_cli, refill=False)
        # a removed duplicate / zero-length / stacked item can only UNMASK a dangling end its twin hid (W16: 54 duplicates refused
        # for one such +5V stub); the dangling pass that follows removes it, and the refilled guard at the end still counts it
        ok = _guard_ok(d_cur, d_new, ignore=() if cat == "dangling" else DANGLING_TYPES)
        if ok:
            res["removed"][cat] = res["removed"].get(cat, 0) + n
            res["nets"] = sorted(set(res["nets"]) | set(r["nets"]))
            res["rows"] += r["rows"]
            shutil.copyfile(trial, cur)
            d_cur = d_new
        elif count_refused:
            res["refused"][cat] = res["refused"].get(cat, 0) + n
        _rm(trial)
        return ok

    def _batch(by_net, depth, cascade=False):
        """the whole batch first; a refused one is split by net (halves, at most `depth` levels) so one bad net does not cost the rest."""
        if not by_net:
            return False
        if time.time() > t_end:
            res["refused"]["budget"] = res["refused"].get("budget", 0) + sum(len(v) for v in by_net.values())
            return False
        if step("dangling", [u for n in sorted(by_net) for u in by_net[n]], count_refused=depth == 0 or len(by_net) == 1, cascade=cascade):
            return True
        if len(by_net) < 2 or depth == 0:
            return False
        ns = sorted(by_net)
        h = len(ns) // 2
        a = _batch({n: by_net[n] for n in ns[:h]}, depth - 1, cascade)
        b = _batch({n: by_net[n] for n in ns[h:]}, depth - 1, cascade)
        return a or b

    try:
        for cat in cats:
            if cat != "dangling":
                step(cat)
                continue
            for _ in range(3):
                kept = False
                for typ in DANGLING_TYPES:
                    kept = _batch(_dangling_by_net(d_cur, typ), 3, cascade=typ == "via_dangling") or kept
                if not kept:
                    break
        d_full = _drc(cur, kicad_cli=kicad_cli) if res["removed"] else d_full0
        if not _guard_ok(d_full0, d_full):                  # the fill-free guard missed something: keep the input board
            res["refused"]["final_refill"] = sum(res["removed"].values())
            res["removed"], res["nets"], res["rows"] = {}, [], []
            shutil.copyfile(board, cur)
            d_full = d_full0
        shutil.copyfile(cur, out)
        _pro_copy(board, out)
        res["drc_after"] = len(d_full.get("violations", []))
        res["report"] = d_full
    finally:
        _rm(cur)
        _rm(trial)
    return res


def _centred(d):
    return sum(1 for v in d.get("violations", []) if v.get("type") == "track_not_centered_on_via")


def centre(board, out, d0, kicad_cli="kicad-cli", log=print):
    """Ends KiCad flags `track_not_centered_on_via` in the DRC report `d0` of `board`: snapiter's guarded fallbacks in order (end onto the
    via centre, then joiners), each DRC-guarded by snapiter (a via whose fix creates a new key is left alone). `out` is written with its zones refilled.
    -> {"before": n, "after": n, "moves": n, "report": DRC report of out}."""
    from . import snapiter as SN
    shutil.copyfile(board, out)
    _pro_copy(board, out)
    n0, moved, d = _centred(d0), 0, d0
    if n0:
        for fn in (SN.centre_run, SN.via_run, SN.centre_run, SN.joiner_run):
            nxt = out + ".step.kicad_pcb"
            _pro_copy(board, nxt)
            r = fn(out, nxt, log=log, **({"locked_ok": True} if fn is not SN.centre_run else {}))
            if r.get("moved") and os.path.exists(nxt):
                shutil.copyfile(nxt, out)
                moved += r["moved"]
            _rm(nxt)
            d = _drc(out, kicad_cli=kicad_cli)
            if not _centred(d):
                break
    from . import opengate as OG
    OG.refill(out)       # the board handed on stores fills that match its copper (W16: vias moved here kept the old fills; fab plots stored fills)
    return {"before": n0, "after": _centred(d), "moves": moved, "report": d}


def _pro_copy(board, dst):
    for x in (".kicad_pro", ".kicad_dru"):
        s, d = os.path.splitext(board)[0] + x, os.path.splitext(dst)[0] + x
        if os.path.exists(s) and os.path.abspath(s) != os.path.abspath(d):
            shutil.copyfile(s, d)


def _rm(path):
    for f in (path, *(os.path.splitext(path)[0] + x for x in (".kicad_pro", ".kicad_dru", ".kicad_prl"))):
        if os.path.exists(f):
            os.remove(f)


def stage(c, n, board):
    """Stage entry (pipeline FUNCS['trace-finish']). Disabled -> pass, nothing written. Enabled -> F0, F8, outputs."""
    cons = getattr(c, "cons", None) or {}
    fin = cons.get("finish") or {}
    if fin.get("enabled") is not True:
        return {"verdict": "pass", "line": "trace-finish: skipped ([finish] enabled is not set)", "board": board}
    from . import routediag, tfmeasure as TM
    d = c.dir(n, STAGE)
    kicad_cli = fin.get("kicad_cli", "kicad-cli")
    rules = load_rules()
    B = routediag.load(board, project=None)
    cls = TM.classes(B, cons, getattr(c, "spec", None))
    rec0 = f0(board, B, cons, getattr(c, "spec", None), cls, kicad_cli)
    rows0, nm = practice_rows(rec0, cls, rules)
    sc0 = TM.class_scores(rows0, rules)
    _emit_criteria("F0", rec0, rows0, sc0)
    cleaned = os.path.join(d, "clean.kicad_pcb")
    out = os.path.join(d, "board.kicad_pcb")
    events.emit("progress", STAGE, phase="T2 clean", note="guarded pass")
    clean_rec = _beating("T2 clean", lambda: clean(board, cleaned, kicad_cli))
    d_clean = clean_rec.pop("report", None) or {}
    centre_rec = _beating("T2 centre", lambda: centre(cleaned, out, d_clean, kicad_cli))
    d_out = centre_rec.pop("report", None) or None
    authorized = authorize(board, out, clean_rec.pop("rows", []))
    _rm(cleaned)
    smooth_rec = {"kept": False, "why": "[finish] smooth = false"}
    if fin.get("smooth", True) is not False:
        from . import netclass as NC, tracesmooth as TS
        events.emit("progress", STAGE, phase="F1 smooth", note="shortcuts, removable vias, bundles" + (", arcs" if fin.get("curves") is True else ""))
        sm, before = os.path.join(d, "smooth.kicad_pcb"), os.path.join(d, "unsmoothed.kicad_pcb")
        try:
            smooth_rec = _beating("F1 smooth", lambda: TS.smooth(out, sm, NC.classify(B, cons, getattr(c, "spec", None)), cons, kicad_cli, getattr(c, "cons_path", None),
                                                                 leave=[n for n, k in cls.items() if k in ("RF", "HSF", "HSS")]))
            if smooth_rec["kept"]:
                shutil.copyfile(out, before)
                shutil.copyfile(sm, out)
                from . import opengate as OG
                OG.refill(out)                          # the board handed on stores fills that match its copper
                d_sm = _drc(out, kicad_cli=kicad_cli)
                authorize_diff(before, out, authorized)
                d_out = d_sm
        except Exception as e:                          # noqa: BLE001 - the board as routed stands
            if os.path.exists(before):
                shutil.copyfile(before, out)
            smooth_rec = {"kept": False, "why": f"{type(e).__name__}: {str(e)[:120]}"}
        for p in (sm, before):
            if os.path.exists(p):
                os.remove(p)
    from . import finishfix as FX
    t2 = os.path.join(d, "t2.kicad_pcb")                # the board before the repairs: their write set, and the way back
    shutil.copyfile(out, t2)
    events.emit("progress", STAGE, phase="T3 repair", note="stale copper, power width, acid traps, return vias")
    fix_rec = _beating("T3 repair", lambda: FX.run(out, d_out, cons, getattr(c, "spec", None), getattr(c, "cons_path", None),
                                                    sorted(n for n, k in cls.items() if k in ("RF", "HSF", "HSS")), kicad_cli))
    changed = bool(clean_rec["removed"]) or bool(centre_rec["moves"]) or fix_rec["changed"] or smooth_rec["kept"]
    if changed:
        B8 = routediag.load(out, project=None)
        rec8 = f0(out, B8, cons, getattr(c, "spec", None), cls, kicad_cli, phase="F8")     # new copper: measured afresh
    else:
        rec8 = f0(board, B, cons, getattr(c, "spec", None), cls, kicad_cli, X=rec0["_X"], audit=rec0["_audit"], phase="F8")
    rows8, _ = practice_rows(rec8, cls, rules)
    sc8 = TM.class_scores(rows8, rules)
    worse = _worse(rec0, rec8)
    if worse and fix_rec["changed"]:                    # a repair made a HARD row worse: the T2 board is handed on instead
        shutil.copyfile(t2, out)
        fix_rec = dict(fix_rec, changed=False, reverted=worse)
        rec8 = f0(out, routediag.load(out, project=None), cons, getattr(c, "spec", None), cls, kicad_cli, phase="F8")
        rows8, _ = practice_rows(rec8, cls, rules)
        sc8 = TM.class_scores(rows8, rules)
        worse = _worse(rec0, rec8)
    if fix_rec["changed"]:
        authorize_diff(t2, out, authorized)
    os.remove(t2)
    _emit_criteria("F8", rec8, rows8, sc8, worse)
    fj = {"stage": STAGE, "passes": {"F0": "done", "T2": "done", "F1": "done" if smooth_rec["kept"] else "kept nothing", "T3": "done", "F8": "done"}, "clean": clean_rec, "centre": centre_rec,
          "repair": fix_rec, "smooth": {k: v for k, v in smooth_rec.items() if k != "rows"},
          "not_built": ["F2", "F3", "F4", "F5", "F6", "F7"],
          "legality": rec8["hard"], "score": rows8, "not_measured_rules": nm, "facts": rec8["facts"],
          "degenerate": rec8["facts"]["degenerate"], "worse_hard": worse,
          "class_score": {"F0": sc0, "F8": sc8}, "sites_total": {k: len(v) for k, v in rec8["sites"].items()},
          "sites": {k: [x for x in v if x["state"] != "already"][:200] for k, v in rec8["sites"].items()}}
    fpath = os.path.join(d, "finish.json")
    with open(fpath, "w", encoding="utf-8") as f:
        json.dump(fj, f, indent=1, default=str)
    events.artifact("report", fpath, "finish.json")
    verdict = "fail" if worse else "pass"
    line = (f"trace-finish: {verdict} (F0 base: opens {rec0['opens']}, DRC violations {rec0['violations']}; "
            f"not_measured rules {len(nm)})" + (f" ILLEGAL: {','.join(worse)}" if worse else "")
            + f"; T2 removed {sum(clean_rec['removed'].values())} {clean_rec['removed']}, off-centre {centre_rec['before']} -> {centre_rec['after']}"
            + (f"; F1 {smooth_rec['shorter_mm']:g} mm shorter, {smooth_rec['bends']} bends and {smooth_rec['vias']} vias fewer, {smooth_rec['arcs']} arcs" if smooth_rec["kept"] else f"; F1 kept nothing ({smooth_rec.get('why')})")
            + (f"; T3 reverted ({','.join(fix_rec['reverted'])} worse)" if fix_rec.get("reverted") else
               f"; T3 stale -{fix_rec['stale']['removed']} ~{fix_rec['stale']['moved']}, power width {len(fix_rec['power']['nets'])} rail(s) widened, acid traps fixed {fix_rec['acid']['fixed']}, "
               f"return vias +{fix_rec['return_vias']['placed']} of {fix_rec['return_vias']['missing']} ({len(fix_rec['return_vias']['no_site'])} no legal site)")
            + f" score board {sc0.get('board')} -> {sc8.get('board')}")
    return {"verdict": verdict, "line": line, "board": out, "authorized": authorized}
