"""w69: blocker data on a real board (pcbnew, no kicad-cli)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from fluxplace import closeexec as CX
from fluxplace import gaps as GP


def _blocker_board(tmp_path):
    import planboards as PB

    def seg(net, x0, y0, x1, y1):
        return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "F.Cu") (net "{net}"))\n'
    body = (PB.fp("A", 0, 0, [PB.pad("1", 10, 10, "T1"), PB.pad("2", 10, 14, "T2"), PB.pad("3", 80, 60, "T3")])
            + seg("X", 8, 12, 12, 12) + seg("Y", 10, 5, 10, 18) + seg("LONG", 0, 12, 90, 12))
    return PB.write(tmp_path, body)


def test_blockers_are_read_from_a_real_board_per_gap_and_for_a_gap_without_a_position(tmp_path):
    f = _blocker_board(tmp_path)
    g1 = {"id": "g1", "nets": ["T1"], "at": [10, 10]}
    assert GP._blockers_of(f, [g1], r=2.5) == ["LONG", "X", "Y"]
    assert GP._blockers_of(f, [g1], skip={"LONG"}, r=2.5) == ["X", "Y"]
    assert GP._blockers_of(f, [{"id": "g2", "nets": ["T2"], "at": None}], r=2.5) == ["LONG", "X", "Y"]      # no `at`: windowed at the net's pads
    assert GP._blockers_of(f, [{"id": "g0", "nets": ["NOPADS"], "at": None}]) is None


def test_gaps_group_by_shared_copper_not_by_a_net_that_runs_through_every_window(tmp_path):
    f = _blocker_board(tmp_path)
    gs = [{"id": "g1", "nets": ["T1"], "at": [10, 10]}, {"id": "g2", "nets": ["T2"], "at": [10, 14]},
          {"id": "g3", "nets": ["T3"], "at": [80, 60]}]
    items = {g["id"]: GP._blocker_items(f, [g], (), 2.5) for g in gs}
    assert items["g1"] & items["g2"] and not items["g1"] & items["g3"]          # g1/g2 see the same X/Y copper; LONG copper is the same item only where both windows meet
    groups = CX.group_by_shared([(g["id"], g["nets"], items[g["id"]]) for g in gs])
    assert sorted(map(sorted, groups)) == [["g1", "g2"], ["g3"]]


def test_pair_signature_changes_only_with_the_legs_copper_or_open_state(tmp_path):
    import planboards as PB

    def board(extra, name):
        body = (PB.fp("A", 0, 0, [PB.pad("1", 10, 10, "D_P"), PB.pad("2", 10, 12, "D_N")])
                + '(segment (start 10 10) (end 30 10) (width 0.2) (layer "F.Cu") (net "D_P"))\n' + extra)
        return PB.write(tmp_path, body, name)
    a = board('(segment (start 50 50) (end 60 50) (width 0.2) (layer "F.Cu") (net "OTHER"))\n', "a.kicad_pcb")
    b = board('(segment (start 50 50) (end 70 50) (width 0.2) (layer "F.Cu") (net "OTHER"))\n', "b.kicad_pcb")
    c = board('(segment (start 10 12) (end 30 12) (width 0.2) (layer "F.Cu") (net "D_N"))\n', "c.kicad_pcb")
    sig = lambda f, opn=(): GP._pair_sig(f, "D_P", "D_N", set(opn), "k")
    assert sig(a) == sig(b)                                  # an unrelated net's copper: the pair row is reused
    assert sig(a) != sig(c)                                  # a leg got copper
    assert sig(a) != sig(a, {"D_N"}) and sig(a) != GP._pair_sig(a, "D_P", "D_N", set(), "other-cons")


def test_pair_audit_measures_only_the_pairs_whose_signature_is_new(tmp_path, monkeypatch):
    from fluxplace import qualaudit as QA
    import planboards as PB
    body = PB.fp("A", 0, 0, [PB.pad("1", 10, 10, "D_P"), PB.pad("2", 10, 12, "D_N")])
    f = PB.write(tmp_path, body)
    calls = []
    monkeypatch.setattr(QA, "pair_rows", lambda B, cls, cons, opn, pairs=None: calls.append(pairs) or
                        [{"pair": f"{p}/{n}", "p": p, "n": n, "status": "open"} for p, n in pairs])
    from fluxplace import pairaudit as PA
    monkeypatch.setattr(PA, "pair_list", lambda cls: [("D_P", "D_N")])
    GP._PAIR_ROWS.clear()
    r1 = GP._pair_audit(f, {}, set())[2]
    r2 = GP._pair_audit(f, {}, set())[2]
    assert calls == [[("D_P", "D_N")]] and r1 == r2          # the second audit of the same legs measured nothing


def test_a_spent_budget_still_gives_the_needed_drc_its_floor():
    from fluxplace import tune as TU
    t = [0.0]
    b = TU.Budget(10, 0, clock=lambda: t[0])
    t[0] = 500.0                                          # spent: remaining < 0
    assert b.drc_timeout() >= 120.0 and TU.Budget(None, 0).drc_timeout() == 600


def test_critroute_lays_without_an_attempt_log(tmp_path, monkeypatch):
    """The close driver calls the rung with attempts=None: the connection is tried and reported, and no log is written."""
    from fluxplace import calllog, critroute as CR, gaps, handroute as HR
    end = lambda x: {"kind": "pad", "x": x, "y": 20.0, "layer": "F.Cu"}
    rec = {"net": "RF1", "a": end(10.0), "b": end(30.0), "rules": {"class": "Default", "width": 0.2, "clearance": 0.2, "via_dia": 0.6, "via_drill": 0.3}}
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: None)
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec]})
    monkeypatch.setattr(HR, "suggest", lambda *a, **kw: {"found": False, "reason": "walled in"})
    monkeypatch.setattr(gaps, "measure", lambda p, kicad_cli="kicad-cli": {"opens": 1, "shorts": 0})
    monkeypatch.setattr(gaps, "signal_layers", lambda b: ["F.Cu", "B.Cu"])
    board = tmp_path / "b.kicad_pcb"
    board.write_text("base")
    logged = []
    monkeypatch.setattr(calllog, "append", lambda r, path, **k: logged.append(path))
    run = lambda attempts: CR.apply(str(board), str(tmp_path / "o.kicad_pcb"), None, None, {}, attempts, crit=[{"net": "RF1", "class": "rf", "reason": ""}])
    r = run(None)
    assert r["tried"] == 1 and "walled in" in r["lines"][0] and logged == []
    assert run("log.jsonl")["tried"] == 1 and logged == ["log.jsonl"]


def test_slow_rungs_get_a_share_of_the_close_budget_not_the_full_cap():
    assert GP._rung_cap({}, "rfroute", 2400) == 240 and GP._rung_cap({}, "handrepair", 2400) == 360 and GP._rung_cap({}, "krt", 2400) == 900


def _pair_gap(nets, kind, sev, cls="hs-pair"):
    return {"id": f"{kind}:{'/'.join(nets)}", "kind": kind, "class": cls, "nets": nets, "sev": sev}


def test_a_pair_counts_once_by_its_worst_state_and_copper_on_an_open_pair_is_not_worse():
    base = [_pair_gap(["P", "N"], "pair-open", 3)]
    cand = [_pair_gap(["P", "N"], "pair-open", 3), _pair_gap(["P", "N"], "pair-impedance", 1), _pair_gap(["P", "N"], "pair-skew", 1)]
    assert GP.pair_worst(base, "hs-pair") == {("N", "P"): 3} == GP.pair_worst(cand, "hs-pair")
    m = lambda gaps: {"opens": 4, "shorts": 0, "errors": 0, "gaps": gaps}
    assert GP.score_terms(m(base), base)["hs_pair"] == GP.score_terms(m(cand), cand)["hs_pair"] == 3
    worse = [_pair_gap(["P", "N"], "pair-open", 3), _pair_gap(["Q", "R"], "pair-skew", 1)]
    assert GP.score_terms(m(worse), worse)["hs_pair"] == 4         # a pair that was clean and is now a gap IS worse


def test_open_gap_reaches_two_mm_and_pair_open_falls_back_to_krt_after_pairgroup():
    from fluxplace import joingaps
    assert joingaps.GAP_MAX == 2.0
    assert GP.DISPATCH["open-gap"][-2:] == ["krt", "unseal"] and GP.DISPATCH["pair-open"][:2] == ["pairgroup", "krt"]
    assert {"pair-open", "open-gap", "open-free"} <= set(GP.CLOSE_FIRST)


def test_krt_takes_every_target_in_one_call_and_falls_back_to_singles_when_it_closes_nothing(monkeypatch, tmp_path):
    import types
    from fluxplace import routerloc as RL, routerules as RR, adaptive, batchroute as BR, procs
    monkeypatch.setattr(RL, "resolve", lambda *a, **k: {"py": "/usr/bin/python3", "dir": str(tmp_path / "krt")})
    monkeypatch.setattr(RR, "rules", lambda cons, board=None, default=None, **k: {"track": 0.2})
    monkeypatch.setattr(RR, "size_args", lambda R: [])
    monkeypatch.setattr(RR, "flags", lambda R, d, w, script="route.py": [])
    monkeypatch.setattr(adaptive, "krt_extra", lambda d, s: [])
    monkeypatch.setattr(BR, "has_fanout", lambda src: False)
    monkeypatch.setattr(GP, "signal_layers", lambda b: ["F.Cu", "B.Cu"])
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[cmd.index("--nets") + 1:])
        open(cmd[cmd.index("--output") + 1], "w").write("routed")
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(procs, "run", fake_run)
    state = {"open": {"A", "B"}}
    # the group call leaves A open and trades nothing: closes B only; the A single then closes A
    seq = iter([{"A", "B"}, {"A"}, {"A"}, {"A"}, set()])
    monkeypatch.setattr(GP, "_krt_open", lambda b, cp: next(seq, set()))
    monkeypatch.setattr(GP, "_krt_rip", lambda b, net, cp, skip: [])
    gaps = [{"id": "a", "kind": "open-free", "class": "plain", "nets": ["A"]}, {"id": "b", "kind": "open-free", "class": "plain", "nets": ["B"]}]
    res = GP._r_krt(str(tmp_path / "in.kicad_pcb"), str(tmp_path / "o.kicad_pcb"), gaps, {"cons": {}, "work": str(tmp_path), "budget_s": 60})
    assert calls[0] == ["A", "B"] and len(calls) == 2 and res["calls"] == 2 and res["closed"] == 2
