"""`plan-compare CASES.toml`: one netlist in several body / fabrication cases, judged and ranked the same way every time.

Every name below that is not a key is the project's own; what is not asked for is not judged (`n/a`), what is asked for and missing is `unknown`.

    netlist = "spec.json"                      # every case carries exactly this circuit
    require = ["approval", "process_source"]   # optional policy: approval = the `approved` line below; envelope = an [enclosure]; any other
                                               # name = a key every case must give, naming an existing file (a drawing, the fab's rules)
    approved = "D12"                           # the decision that approved these inputs (recorded)
    seed = 1                                   # the placement seed the case boards were made with (recorded)
    processes = ["process A", "process B"]     # preferred first; with bodies_mm every body x process must have a case
    bodies_mm = [[100, 80, 30], [90, 70, 25]]
    gates = ["thermal", "cost"]                # independent reviews every case needs, never computed here (default: those the cases mention);
                                               # {thermal = ["parts", "board"]} names the inputs a review depends on (default: all)
    rank = ["volume", "score", "process"]      # order of the feasible cases, smallest first: volume | board_area | score | process | a [case.measure]
    [[case]]
    name = "small"                             # default: body and process
    process = "process B"
    body_mm = [90, 70, 25]                     # optional, outside size; deduct_mm: lost on each side before the outline is judged ({} = nothing)
    deduct_mm = {wall = 2.5, seal = 1.5, tolerance = 0.5}
    board = "c3/board.kicad_pcb"
    constraints = "c3/c.toml"
    process_source = "c3/fab.pdf"
    [case.measure]
    unit_cost = 12.4
    [case.gate.thermal]
    status = "pass"                            # pass | fail | unknown
    evidence = "c3/thermal.md"

Status of a case: `rejected` (a check failed) beats `unknown` (an input, a limit or an evidence file is missing) beats `feasible`.
Only feasible cases are ranked, so no size or cost offsets a failed check.  PLAN_SCORE is an estimate of the placement; no case is called routable.

Writes `<cases>.compare.json` and `.md`.  Both hold input hashes, code revision and seed and no clock time, so the same inputs give
the same files.  A previous `.compare.json` is read first: every check whose inputs changed since is listed under `reopened`.
"""
import hashlib
import json
import os
import tomllib

from . import provenance as PV

ALL = ("parts", "nets", "board", "constraints")
CHECKS = {"inputs": ("cases",), "netlist": ("parts", "nets", "board"), "outline": ("board", "case"), "floorplan": ("board", "constraints", "parts", "nets"),
          "envelope": ("board", "constraints"), "escape and routing plan": ("board", "constraints", "parts", "nets")}
RANK = ("volume", "score", "process")


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _spec_pins(spec):
    from . import blockdef as BD
    return {n: sorted(f"{r}.{p}" for r, p in v) for n, v in BD.graph(spec)[0].items()}


def _board_pins(B):
    nets = {}
    for ref, p in B["parts"].items():
        for q in p["pads"]:
            if q.get("net") and not q.get("np"):
                nets.setdefault(q["net"], set()).add(f"{ref}.{q['num']}")
    return {n: sorted(v) for n, v in nets.items()}


def _union(B, cons):
    """{side: mm2 covered by courtyards with their escape rings and placement keep-outs, overlaps counted once}."""
    from . import floorplan as FP, legalise as LG
    G = FP.Grid(B["bbox"], 0.25)
    M = LG._Model(B, cons, set(), B["bbox"])
    out = {}
    for side in ("F", "B"):
        m = G.zeros()
        for ref, p in B["parts"].items():
            if p["side"][0] == side or p["tht"]:
                r = M.rel(ref, p["angle"])[0]
                G.rect((p["pos"][0] + r[0], p["pos"][1] + r[1], p["pos"][0] + r[2], p["pos"][1] + r[3]), 1, m)
        for k in ((cons.get("placement") or {}).get("keepout") or {}).values():
            if k.get("rect") and str(k.get("side", "both")).upper()[:1] in (side, "B" if str(k.get("side", "both")).lower() == "both" else side):
                G.rect(k["rect"], 1, m)
        out[side] = round(G.area(m), 1)
    return out


def case_name(c):
    return c.get("name") or "x".join(f"{v:g}" for v in c.get("body_mm", ())) + " " + str(c.get("process", "?")).lower()


def gates_of(d):
    """{gate: inputs it depends on}: the file's `gates`, else every gate any case mentions."""
    g = d.get("gates")
    if g is None:
        g = [k for c in d.get("case") or [] for k in c.get("gate") or {}]
    return {k: tuple(v) for k, v in g.items()} if isinstance(g, dict) else dict.fromkeys(g, ALL)


def _judge(c, base, spec, approved, require=(), gates=None):
    """-> {name, status, checks: {check: [status, why]}, inputs, measures}"""
    from . import blockdef as BD, constraints as C, envelope as EN, floorplan as FP, planroute as PL, routediag as RD
    p = lambda k: os.path.join(base, c[k]) if c.get(k) else None
    ck, meas = {}, {}
    inputs = {"case": _h({k: v for k, v in c.items() if k not in ("gate", "measure")}), "board": PV.file_sha256(p("board")), "constraints": PV.file_sha256(p("constraints")),
              "parts": _h(spec.get("components")) if spec else None, "nets": _h(spec.get("nets")) if spec else None}
    files = [k for k in require if k not in ("approval", "envelope")]
    inputs.update({"file:" + k: PV.file_sha256(p(k)) for k in files})
    miss = [k for k in ("board", "constraints") if not inputs[k]] + [k for k in files if not inputs["file:" + k]]
    if not spec:
        miss.insert(0, "netlist")
    if "approval" in require and not approved:
        miss.insert(0, "approval of the inputs")
    ck["inputs"] = ["unknown", "missing: " + ", ".join(miss)] if miss else ["pass", ""]
    B = RD.load(p("board")) if inputs["board"] else None
    cons = C.load(p("constraints"), p("board")) if inputs["constraints"] else {}
    nob = ["unknown", "no board"]
    if B is None or not spec:
        ck["netlist"] = nob if B is None else ["unknown", "no netlist"]
    else:
        want, got = _spec_pins(spec), _board_pins(B)
        diff = sorted(n for n in set(want) | set(got) if want.get(n) != got.get(n))
        bad = [m for _l, _c, m in BD.policy_findings(spec, cons)]
        ck["netlist"] = (["fail", f"{len(diff)} net(s) differ from the netlist: {', '.join(diff[:5])}"] if diff else
                         ["unknown", "; ".join(bad)] if bad else ["pass", f"{len(want)} nets"])
    body, off = c.get("body_mm"), c.get("deduct_mm")
    if body is None:
        ck["outline"], body = ["n/a", "no body given"], []
    elif len(body) != 3 or not all(map(_num, body)) or not isinstance(off, dict) or not all(map(_num, off.values())) or B is None:
        ck["outline"] = ["unknown", "not given: " + ("board" if B is None else "body_mm [x, y, z]" if len(body) != 3 else "deduct_mm (numbers; {} = nothing)")]
    else:
        off = 2 * sum(map(float, off.values()))
        room = sorted((body[0] - off, body[1] - off), reverse=True)
        size = sorted((B["bbox"][2] - B["bbox"][0], B["bbox"][3] - B["bbox"][1]), reverse=True)
        meas["board_mm"], meas["room_mm"] = [round(v, 2) for v in size], [round(v, 2) for v in room]
        ok = all(s <= r + 1e-6 for s, r in zip(size, room))
        ck["outline"] = ["pass" if ok else "fail", f"board {size[0]:.1f} x {size[1]:.1f} in {room[0]:.1f} x {room[1]:.1f} mm"]
    if B is None or not inputs["constraints"]:
        for k in ("floorplan", "envelope", "escape and routing plan"):
            ck[k] = ["unknown", "no board or constraints"]
    else:
        f, rows = FP.check(B, cons, spec)
        env = [x for x in f if x["code"].startswith("ENVELOPE_")]
        over = [x for x in f if x not in env and x["level"] == "FAIL"]
        meas["area"] = {s: {"need_mm2": round(sum(r["demand"] + r["escape"] for r in rows if r["side"] == s), 1),
                            "free_mm2": round(sum(r["free"] for r in rows if r["side"] == s), 1)} for s in ("F", "B")}
        meas["union_mm2"] = _union(B, cons)
        ck["floorplan"] = ["fail", over[0]["msg"]] if over else ["pass", ""]
        v = EN.verdict(env) if EN.active(cons) else "unknown" if "envelope" in require else "n/a"
        depth = (cons.get("enclosure") or {}).get("inner_height_mm")
        if v == "fits" and len(body) == 3 and _num(depth) and depth > body[2]:
            v, env = "collision", [{"msg": f"inner height {depth:g} mm is more than the {body[2]:g} mm body"}]
        ck["envelope"] = [{"fits": "pass", "collision": "fail"}.get(v, v), env[0]["msg"] if env else "" if v == "fits" else "no [enclosure] declared"]
        if not cons.get("fab"):
            ck["escape and routing plan"] = ["unknown", "no [fab] rules in the case constraints"]
        else:
            V = PL.verdict(PL.run(B, cons, spec, ignore_routing=True, board_path=p("board")))
            meas["plan"] = {"score": V["score"], "confidence": V["confidence"], "counts": V["counts"]}
            ck["escape and routing plan"] = ["fail", "; ".join(str(x) for x in V["reasons"]) or "plan-route FAIL"] if V["result"] == "FAIL" else \
                ["pass", f"PLAN_SCORE {V['score']:g} (estimate, not a routed result)"]
    for g in gates or {}:
        row = (c.get("gate") or {}).get(g) or {}
        ev = os.path.join(base, row["evidence"]) if row.get("evidence") else None
        inputs["evidence:" + g] = _h([row.get("status"), PV.file_sha256(ev)])
        st = row.get("status")
        ck[g] = (["fail", row.get("note") or "review failed"] if st == "fail" else ["pass", row["evidence"]] if st == "pass" and PV.file_sha256(ev) else
                 ["unknown", "no evidence file" if st == "pass" else "not reviewed"])
    sts = {v[0] for v in ck.values()}
    return {"name": case_name(c), "body_mm": body, "process": str(c.get("process", "")).lower(), "measure": {k: v for k, v in (c.get("measure") or {}).items() if _num(v)},
            "status": "rejected" if "fail" in sts else "unknown" if "unknown" in sts else "feasible", "checks": ck, "measures": meas, "inputs": inputs}


def run(path):
    from . import blockdef as BD
    with open(path, "rb") as fh:
        raw = fh.read()
    d = tomllib.loads(raw.decode())
    base = os.path.dirname(os.path.abspath(path))
    nl = os.path.join(base, d["netlist"]) if d.get("netlist") else None
    spec = BD.load_spec(nl) if nl and os.path.isfile(nl) else None
    gates, order = gates_of(d), list(d.get("rank") or RANK)
    cases = [_judge(c, base, spec, d.get("approved"), d.get("require") or (), gates) for c in d.get("case") or []]
    have = {(tuple(c["body_mm"]), c["process"]) for c in cases}
    absent = ["x".join(f"{v:g}" for v in b) + " " + p.lower() for b in d.get("bodies_mm") or [] for p in d.get("processes") or []
              if (tuple(b), p.lower()) not in have]
    if len({c["name"] for c in cases}) != len(cases):
        raise SystemExit("plan-compare: two cases have the same name")
    procs = [str(x).lower() for x in d.get("processes") or []]

    def value(c, k):
        b = c["body_mm"]
        v = {"volume": lambda: b[0] * b[1] * b[2] if len(b) == 3 else None, "score": lambda: c["measures"]["plan"]["score"],
             "board_area": lambda: round((c["measures"].get("board_mm") or [0, 0])[0] * (c["measures"].get("board_mm") or [0, 0])[1], 2),
             "process": lambda: procs.index(c["process"]) if c["process"] in procs else len(procs)}.get(k, lambda: c["measure"].get(k))()
        return (v is None, v or 0)                       # a case without the measure comes last
    ok = [c for c in cases if c["status"] == "feasible"]
    for k in order:
        if ok and all(value(c, k)[0] for c in ok) and k != "volume":
            raise SystemExit(f"plan-compare: rank = {k!r}: no case has that measure")
    rank = [c["name"] for c in sorted(ok, key=lambda c: ([value(c, k) for k in order], c["name"]))]
    return {"format": 1, "provenance": PV.record(seed=d.get("seed"), cases=path, spec=nl), "approved": d.get("approved"), "require": sorted(d.get("require") or []), "gates": {k: list(v) for k, v in gates.items()},
            "rank": order, "cases": cases, "not_supplied": absent, "ranking": rank, "complete": bool(cases) and not absent and all(c["status"] != "unknown" for c in cases)}


def reopened(old, new):
    """[{case, check, changed}]: checks of `old` whose inputs are not those of `new`."""
    was, out = {c["name"]: c for c in (old or {}).get("cases", [])}, []
    for c in new["cases"]:
        if c["name"] not in was:
            continue
        a, b = was[c["name"]]["inputs"], c["inputs"]
        ch = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
        if {"tool", "kicad", "provenance"} & set(PV.changed(old.get("provenance"), new["provenance"])):
            ch.add("revision")
        for k, deps_ in {**CHECKS, **{g: (*v, "evidence:" + g) for g, v in new["gates"].items()}}.items():
            hit = sorted(x for x in ch if x in deps_ or (x == "case" or x.startswith("file:") if k == "inputs" else x == "revision"))
            if hit:
                out.append({"case": c["name"], "check": k, "changed": hit})
    return out


def markdown(r):
    L = ["# Case comparison", "", PV.line(r["provenance"])[0].upper() + PV.line(r["provenance"])[1:] + ". Approved by "
         f"{r['approved'] or ('nobody' if 'approval' in r['require'] else 'nobody (not required)')}.", ""]
    if r["ranking"]:
        L.append("Ranking: " + ", ".join(f"{i + 1}. {n}" for i, n in enumerate(r["ranking"])) + ".")
    else:
        L.append("No case is ranked.")
    if not r["complete"]:
        L.append("The comparison is incomplete: " + str(sum(c["status"] == "unknown" for c in r["cases"])) + " case(s) unknown"
                 + (f", not supplied: {', '.join(r['not_supplied'])}" if r["not_supplied"] else "") + ". No overall winner follows from it.")
    L += ["PLAN_SCORE estimates the placement; no case has been routed.", "", "| Case | Status | PLAN_SCORE | Board mm | Decided by |", "|---|---|---|---|---|"]
    for c in r["cases"]:
        want = {"rejected": "fail", "unknown": "unknown"}.get(c["status"])
        why = "; ".join(f"{k}: {v[1]}" for k, v in c["checks"].items() if v[0] == want) if want else "every check passed"
        m = c["measures"]
        L.append(f"| {c['name']} | {c['status']} | {m.get('plan', {}).get('score', '-')} | {' x '.join(map(str, m.get('board_mm', []))) or '-'} | {why.replace('|', '/')} |")
    if r.get("reopened"):
        L += ["", "Reopened since the previous comparison:"] + [f"- {x['case']}: {x['check']} ({', '.join(x['changed'])} changed)" for x in r["reopened"]]
    return "\n".join(L) + "\n"


def cmd(a):
    stem = os.path.splitext(a.map_a)[0] + ".compare"
    old = None
    if os.path.isfile(stem + ".json"):
        with open(stem + ".json") as fh:
            old = json.load(fh)
    r = run(a.map_a)
    r["reopened"] = reopened(old, r)
    if old and not r["reopened"] and {k: v for k, v in old.items() if k != "reopened"} == {k: v for k, v in r.items() if k != "reopened"}:
        print("plan-compare: same inputs, same result")
    with open(stem + ".json", "w") as fh:
        json.dump(r, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(stem + ".md", "w") as fh:
        fh.write(markdown(r))
    print(markdown(r) + f"\nwrote {stem}.json, {stem}.md")
    if not r["complete"] or not r["ranking"]:
        raise SystemExit(1)
