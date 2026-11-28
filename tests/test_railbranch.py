"""W46: rail branches routed at each connection's D71da width before the plain step; the plain step skips rail nets."""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fluxplace import railbranch as RB, krtchain as K, power as PW  # noqa: E402

CONS = {"power": {"V5": {"max_current_ma": 3000, "max_v": 5.0, "pour": True, "source": "U1"}},
        "dcdrop": [{"net": "V5", "from": "U1", "to": "U2", "current_a": 1.0}]}
R = PW.rail(CONS, "V5", layers=6)
TRK = 0.15


def test_width_per_current():
    w1 = RB.conn_width(R, 1.0, TRK)
    assert w1 == pytest.approx(PW._ceil05(PW.ipc2221_width_mm(1.0, R["rise_c"], R["oz_outer"])), abs=1e-6) and w1 > 0.15
    assert RB.conn_width(R, 0.0, TRK) == 0.15                       # a decap: the minimum
    assert RB.conn_width(R, None, TRK) == RB.conn_width(R, 3.0, TRK) > w1    # unknown load: the rail total (flagged by the caller)


def test_ladder_only_proven_necks():
    lad = RB.conn_ladder(CONS, "V5", R, 1.0, 0.5, TRK)              # 0.5 mm neck at 1 A: narrower rungs are proven
    assert lad[0][1] is None and len(lad) > 1 and all(p is not None and p <= R["rise_c"] for _w, p in lad[1:])
    assert [w for w, _p in lad] == sorted({w for w, _p in lad}, reverse=True)
    far = RB.conn_ladder(CONS, "V5", R, 1.0, 40.0, TRK)             # 40 mm run at 1 A: nothing narrower is proven
    assert [w for w, _p in far] == [max(lad[0][0], RB.rail_floor(CONS, "V5", R))]    # only the contract floor lifts it


def _fake(monkeypatch, comps, routable):
    """plan() over a fake world: comps = {key: (amps, ladder)}; the router 'connects' the pads whose class it is called for when routable."""
    state = {"open": dict(comps), "calls": []}

    def plan(board, cons, nets, track, nl=None, ctx=None):
        return {"V5": {"rail": R, "main": 5, "comps": [{"pads": [k], "amps": a, "how": "t", "unknown": [], "len_mm": 0.5, "ladder": lad}
                                                       for k, (a, lad) in state["open"].items()]}}
    monkeypatch.setattr(RB, "plan", plan)
    monkeypatch.setattr(RB, "hold", lambda s, d, h: (open(d, "w").write("h"), state.setdefault("held", []).append(dict(h))))
    monkeypatch.setattr(RB, "unhold", lambda p, h: None)

    def mk(s, o, lay, widths, ns):
        return ["py", "route.py", s, o, widths, lay]

    def runner(cmd, log, cap_s=0):
        w = cmd[4]["V5"]
        held = state["held"][-1]
        state["calls"].append((w, sorted(k for k in state["open"] if k not in held)))
        open(cmd[3], "w").write("o")
        if routable(w):
            for k in [k for k in state["open"] if k not in held]:
                del state["open"][k]
        return 0, 0.1
    return state, mk, runner


def test_branches_widest_first_decap_at_minimum(tmp_path, monkeypatch):
    big = [(0.25, None)]
    cap = [(0.15, None)]
    state, mk, runner = _fake(monkeypatch, {("U2", "1"): (1.0, big), ("C1", "1"): (0.0, cap)}, lambda w: True)
    (tmp_path / "in.kicad_pcb").write_text("x")
    rec = {}
    RB.route(str(tmp_path / "in.kicad_pcb"), str(tmp_path / "out.kicad_pcb"), CONS, ["V5"], TRK, 6, ["F.Cu", "B.Cu"], mk, runner, lambda: 100.0, rec)
    assert [c[0] for c in state["calls"]] == [0.25, 0.15]               # the 1 A load at its D71da width, the decap at the minimum
    assert state["calls"][0][1] == [("U2", "1")] and state["held"][0] == {("C1", "1"): "V5"}   # the decap is held while the wide class routes
    assert {r["pads"][0][0]: r["width"] for r in rec["V5"]["routed"]} == {"U2": 0.25, "C1": 0.15}
    assert not rec["V5"].get("open")


def test_unroutable_wide_branch_stays_open_never_signal_width(tmp_path, monkeypatch):
    state, mk, runner = _fake(monkeypatch, {("U2", "1"): (1.0, [(0.25, None)])}, lambda w: False)
    (tmp_path / "in.kicad_pcb").write_text("x")
    rec = {}
    RB.route(str(tmp_path / "in.kicad_pcb"), str(tmp_path / "out.kicad_pcb"), CONS, ["V5"], TRK, 6, ["F.Cu", "B.Cu"], mk, runner, lambda: 100.0, rec)
    assert [c[0] for c in state["calls"]] == [0.25]                      # no 0.15 mm retry
    assert rec["V5"]["open"][0]["pads"] == [("U2", "1")] and "no proven width" in rec["V5"]["open"][0]["reason"]
    assert RB.summary(rec) == (0, 0, 1)


def test_proven_neck_down_is_taken_and_recorded(tmp_path, monkeypatch):
    lad = [(0.25, None), (0.15, 4.0)]
    state, mk, runner = _fake(monkeypatch, {("U2", "1"): (1.0, lad)}, lambda w: w < 0.2)
    (tmp_path / "in.kicad_pcb").write_text("x")
    rec = {}
    RB.route(str(tmp_path / "in.kicad_pcb"), str(tmp_path / "out.kicad_pcb"), CONS, ["V5"], TRK, 6, ["F.Cu", "B.Cu"], mk, runner, lambda: 100.0, rec)
    assert [c[0] for c in state["calls"]] == [0.25, 0.15]
    assert rec["V5"]["necked"][0]["proof_rise_c"] == 4.0 and rec["V5"]["routed"][0]["width"] == 0.15


def test_plain_step_skips_rail_nets(tmp_path, monkeypatch):
    from test_krtchain import _ctx
    c, calls, runner = _ctx(tmp_path, monkeypatch, [0, 0, 0])
    c.cons["power"] = {"X": {"max_current_ma": 500, "max_v": 3.3}}
    monkeypatch.setattr(K.RC, "open_by_net", lambda b, **k: {})
    monkeypatch.setattr(K, "_all_nets", lambda b: ["USB_DP", "USB_DM", "X", "Y"])
    monkeypatch.setattr(RB, "route", lambda s, o, *a, **k: (open(o, "w").write("y"), 0)[1])
    r = K.run(c, 5, str(tmp_path / "in.kicad_pcb"), runner)
    plain = calls[-1]
    nets = plain[plain.index("--nets") + 1:plain.index("--power-nets")] if "--power-nets" in plain else plain[plain.index("--nets") + 1:plain.index("--layers")]
    assert nets == ["Y"]                                               # X is a rail: not a plain net
    assert "rails-branch" in [s["step"] for s in r["steps"]]


def _board(path, tracks):
    import pcbnew
    b = pcbnew.BOARD()
    ni = pcbnew.NETINFO_ITEM(b, "N")
    b.Add(ni)
    for i, (ref, x) in enumerate((("U1", 0), ("R1", 3), ("C1", 6))):
        fp = pcbnew.FOOTPRINT(b)
        fp.SetReference(ref)
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        p = pcbnew.PAD(fp)
        p.SetNumber("1")
        p.SetShape(pcbnew.PAD_SHAPE_RECT)
        p.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(0.8), pcbnew.FromMM(0.8)))
        p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        p.SetLayerSet(pcbnew.LSET.AllCuMask())
        fp.Add(p)
        p.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        p.SetNet(ni)
        b.Add(fp)
    for x1, x2 in tracks:
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), 0))
        t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), 0))
        t.SetWidth(pcbnew.FromMM(0.5))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(ni)
        b.Add(t)
    pcbnew.SaveBoard(path, b)


def test_plan_real_board_finds_open_connections_and_widths(tmp_path):
    pytest.importorskip("pcbnew")
    p = str(tmp_path / "b.kicad_pcb")
    _board(p, [(0, 3)])                                              # U1-R1 joined; C1 open
    cons = {"power": {"N": {"max_current_ma": 2000, "max_v": 5.0, "source": "U1"}}, "dcdrop": []}
    pl = RB.plan(p, cons, ["N"], 0.15, 6)["N"]
    assert pl["main"] == 2 and [c["pads"] for c in pl["comps"]] == [[("C1", "1")]]
    assert pl["comps"][0]["amps"] == 0.0 and pl["comps"][0]["ladder"][0][0] == (0.15 if pl["comps"][0]["len_mm"] <= 1.5 else 0.6)   # a decap branch: the minimum (the rail contract floor past a pad neck)
    assert pl["comps"][0]["len_mm"] == pytest.approx(3.0, abs=0.1)
    # hold/unhold: the pad leaves the net for a router call and comes back
    h = str(tmp_path / "h.kicad_pcb")
    RB.hold(p, h, {("C1", "1"): "N"})
    import pcbnew
    assert {pp.GetNetname() for pp in pcbnew.LoadBoard(h).GetPads() if pp.GetParentFootprint().GetReference() == "C1"} == {"N~hold"}
    RB.unhold(h, {("C1", "1"): "N"})
    assert {pp.GetNetname() for pp in pcbnew.LoadBoard(h).GetPads()} == {"N"}


# ---- W67 chain-aware widths -------------------------------------------------------------------------------------------------
def _chain_board(path, width, extra=()):
    """U1 (source) - C1 (decap) - U2 (1 A load) in a row on net N, tracks of `width` between them."""
    import pcbnew
    b = pcbnew.BOARD()
    ni = pcbnew.NETINFO_ITEM(b, "N")
    b.Add(ni)
    for ref, x, val in (("U1", 0, "reg"), ("C1", 4, "100n"), ("U2", 8, "load")):
        fp = pcbnew.FOOTPRINT(b)
        fp.SetReference(ref)
        fp.SetValue(val)
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        p = pcbnew.PAD(fp)
        p.SetNumber("1")
        p.SetShape(pcbnew.PAD_SHAPE_RECT)
        p.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(0.8), pcbnew.FromMM(0.8)))
        p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        p.SetLayerSet(pcbnew.LSET.AllCuMask())
        fp.Add(p)
        p.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        p.SetNet(ni)
        b.Add(fp)
    for x1, x2 in ((0, 4), (4, 8)):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), 0))
        t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), 0))
        t.SetWidth(pcbnew.FromMM(width))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(ni)
        b.Add(t)
    pcbnew.SaveBoard(path, b)


CHAIN = {"power": {"N": {"max_current_ma": 1000, "max_v": 3.3, "nominal_v": 3.3, "source": "U1"}},
         "dcdrop": [{"net": "N", "from": "U1", "to": "U2", "current_a": 1.0}]}


def test_undersized_names_the_chain_run_the_solved_current_loads(tmp_path):
    pytest.importorskip("pcbnew")
    p = str(tmp_path / "n.kicad_pcb")
    _chain_board(p, 0.15)
    bad, short = RB.undersized(p, CHAIN, {"N"})
    assert bad["N"] and bad["N"][0]["amps"] == pytest.approx(1.0, abs=0.05) and bad["N"][0]["need"] > 0.15 and short["N"] > 0
    w = str(tmp_path / "w.kicad_pcb")
    _chain_board(w, 0.5)
    assert RB.undersized(w, CHAIN, {"N"})[0] == {}                      # wide enough for the solved current: nothing to fix


def test_fix_undersized_relays_branch_copper_and_never_touches_other_copper(tmp_path, monkeypatch):
    pytest.importorskip("pcbnew")
    narrow, wide = str(tmp_path / "narrow.kicad_pcb"), str(tmp_path / "wide.kicad_pcb")
    _chain_board(narrow, 0.15)
    _chain_board(wide, 0.5)
    laid = {"N": RB.track_keys(narrow, ["N"])["N"]}                      # both tracks were laid by the branch steps
    calls = []

    def runner(cmd, log, cap_s=0):                                       # the router stub lays the wide copper
        calls.append(cmd[4])
        open(cmd[3], "wb").write(open(wide, "rb").read())
        return 0, 0.1
    rec = {}
    RB.fix_undersized(narrow, str(tmp_path / "o.kicad_pcb"), CHAIN, ["N"], 0.15, 6, ["F.Cu", "B.Cu"],
                      lambda s, o, lay, widths, ns: ["py", "route.py", s, o, widths], runner, lambda: 100.0, laid, rec)
    assert rec["N"]["reladed"] and not rec["N"].get("undersized")
    assert calls and calls[0]["N"] >= 0.25                                # the group's solved width, not the pad's own
    assert RB.undersized(str(tmp_path / "o.kicad_pcb"), CHAIN, {"N"})[0] == {}


def test_fix_undersized_keeps_copper_it_did_not_lay_and_reports_why(tmp_path):
    pytest.importorskip("pcbnew")
    narrow = str(tmp_path / "narrow.kicad_pcb")
    _chain_board(narrow, 0.15)
    import pcbnew
    b = pcbnew.LoadBoard(narrow)
    [t.SetLocked(True) for t in b.GetTracks()]
    pcbnew.SaveBoard(narrow, b)
    rec = {}
    RB.fix_undersized(narrow, str(tmp_path / "o.kicad_pcb"), CHAIN, ["N"], 0.15, 6, ["F.Cu", "B.Cu"], None, None, lambda: 100.0, {}, rec)
    assert rec["N"]["undersized"][0]["reason"].startswith("not rippable")
    assert RB.track_keys(str(tmp_path / "o.kicad_pcb"), ["N"]) == RB.track_keys(narrow, ["N"])      # untouched


def test_fix_undersized_drops_a_trial_that_leaves_a_connection_open(tmp_path):
    pytest.importorskip("pcbnew")
    narrow = str(tmp_path / "narrow.kicad_pcb")
    _chain_board(narrow, 0.15)
    laid = {"N": RB.track_keys(narrow, ["N"])["N"]}

    def runner(cmd, log, cap_s=0):                                       # no corridor: the router lays nothing
        open(cmd[3], "wb").write(open(cmd[2], "rb").read())
        return 0, 0.1
    rec = {}
    RB.fix_undersized(narrow, str(tmp_path / "o.kicad_pcb"), CHAIN, ["N"], 0.15, 6, ["F.Cu", "B.Cu"],
                      lambda s, o, lay, widths, ns: ["py", "route.py", s, o, widths], runner, lambda: 100.0, laid, rec)
    assert rec["N"]["undersized"][0]["reason"].startswith("no corridor")
    assert RB.track_keys(str(tmp_path / "o.kicad_pcb"), ["N"]) == RB.track_keys(narrow, ["N"])      # the old copper stays


def test_ladder_never_under_the_rail_contract():
    """W67: a connection longer than a pad neck never gets a rung under the rail's width contract (CONTRACT_CHANGED VBATT_IN 0.15 < 0.6)."""
    floor = RB.rail_floor(CONS, "V5", R)
    assert floor == min(R["track_mm"], min(PW.LADDER_MM))
    for amps in (0.0, 0.05, 1.0):
        lad = RB.conn_ladder(CONS, "V5", R, amps, 10.0, TRK)
        assert all(w >= floor - 1e-6 for w, _p in lad)
    assert RB.conn_ladder(CONS, "V5", R, 0.0, 0.5, TRK)[0][0] == 0.15      # a pad neck keeps the signal width


def test_fix_undersized_second_phase_relays_unlocked_copper_a_branch_step_did_not_lay(tmp_path):
    """K14: the VBATT_PROT remainder of route-9 was earlier-stage unlocked copper the widen's clearance refused: it is re-laid at its solved width."""
    pytest.importorskip("pcbnew")
    narrow, wide = str(tmp_path / "narrow.kicad_pcb"), str(tmp_path / "wide.kicad_pcb")
    _chain_board(narrow, 0.15)
    _chain_board(wide, 0.5)

    def runner(cmd, log, cap_s=0):
        open(cmd[3], "wb").write(open(wide, "rb").read())
        return 0, 0.1
    rec = {}
    RB.fix_undersized(narrow, str(tmp_path / "o.kicad_pcb"), CHAIN, ["N"], 0.15, 6, ["F.Cu", "B.Cu"],
                      lambda s, o, lay, widths, ns: ["py", "route.py", s, o, widths], runner, lambda: 100.0, {}, rec)       # laid = {}
    assert rec["N"]["reladed"] and not rec["N"].get("undersized")


def test_stripped_branch_is_relaid_in_the_route_stage_and_the_record_made_true(tmp_path, monkeypatch):
    """ledger 2026-11-28 (W16 VBATT_PROT C113.1): rails-branch said "routed 0.6", the contract strip removed the copper, nothing
    laid it again.  The strip of a branch net now re-lays its open connections; what stays open leaves "routed" for "open"."""
    from test_krtchain import _ctx
    from fluxplace import boardwrite as BW, gaps as GP
    c, calls, runner = _ctx(tmp_path, monkeypatch, [0, 0, 0])
    c.cons["power"] = {"X": {"max_current_ma": 500, "max_v": 3.3}}
    monkeypatch.setattr(K.RC, "open_by_net", lambda b, **k: {})
    monkeypatch.setattr(K, "_all_nets", lambda b: ["USB_DP", "USB_DM", "X", "Y"])
    pads_a, pads_b = [("C1", "1")], [("C2", "1")]

    def route(s, o, cons, nets, trk, nl, sig, mk, rn, left, rec, **k):
        open(o, "w").write("routed")
        rec["X"] = {"routed": [{"pads": pads_a, "width": 0.6, "amps": 0.1, "how": "t"}, {"pads": pads_b, "width": 0.6, "amps": 0.1, "how": "t"}]}
        return 0
    monkeypatch.setattr(RB, "route", route)
    monkeypatch.setattr(RB, "track_keys", lambda b, nets: {n: set() for n in nets})
    strips = []

    def strip(prev, cand, cons, spec=None):
        strips.append((os.path.basename(prev), os.path.basename(cand)))
        hit = open(cand).read() == "routed"                           # the branch step's copper is off contract; the re-lay is not
        if hit:
            open(cand, "w").write("stripped")
        return {"removed": 13 if hit else 0, "nets": {"X": 13} if hit else {}}
    monkeypatch.setattr(BW, "strip_contract", strip)
    links = []

    def link(cur, out, net, ctx, left_s=None):
        links.append((net, open(cur).read(), left_s() > 0))
        open(out + ".rail0.kicad_pcb", "w").write("relaid")
        return out + ".rail0.kicad_pcb", [{"pads": pads_a, "width": 0.6}, {"pads": pads_b, "failed": [0.6, 0.3]}]
    monkeypatch.setattr(GP, "_rail_link", link)
    monkeypatch.setattr(RB, "plan", lambda b, cons, nets, *a, **k: {"X": {"comps": [{"pads": pads_b}]}} if open(b).read() != "routed" else {})
    r = K.run(c, 5, str(tmp_path / "in.kicad_pcb"), runner)
    row = next(s for s in r["steps"] if s["step"] == "rails-branch")
    assert row["contract_stripped"]["removed"] == 13
    assert row["contract_relaid"]["X"] == {"relaid": [{"pads": pads_a, "width": 0.6}], "open": 1}
    assert links[0] == ("X", "stripped", True) and open(row["board"]).read() == "relaid"
    assert "rail branches routed 1 (0 neck-down(s) proven), 1 left open" in r["line"]
    # a re-lay that is itself off contract is dropped: the stripped board stands and both rows are open
    rec = {"X": {"routed": [{"pads": pads_a, "width": 0.6}, {"pads": pads_b, "width": 0.6}]}}
    monkeypatch.setattr(BW, "strip_contract", lambda *a, **k: {"removed": 2, "nets": {"X": 2}})
    monkeypatch.setattr(RB, "plan", lambda *a, **k: {"X": {"comps": [{"pads": pads_a}, {"pads": pads_b}]}})
    d = str(tmp_path / "s.kicad_pcb")
    open(d, "w").write("stripped")
    out = K._relay_stripped(d, ["X"], c, 0.2, 6, rec, lambda: 10.0)
    assert out["X"]["refused"] and out["X"]["open"] == 2 and open(d).read() == "stripped"
    assert rec["X"]["routed"] == [] and [o["pads"] for o in rec["X"]["open"]] == [pads_a, pads_b]
    assert K._relay_stripped(d, [], c, 0.2, 6, rec, lambda: 10.0) == {}
