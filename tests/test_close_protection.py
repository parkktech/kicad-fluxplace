"""Close vs the boardwrite manifest: a pair-skew rung's release reaches the pipeline's commit point, a pair inside its maximum is not tuned or
released, and a final board that fails protection falls back to the newest accepted state that verifies (synthetic: measure/rungs stubbed)."""
import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
pytest.importorskip("pcbnew")
from fluxplace import boardwrite as BW, gaps as G, pipeline as PL
from test_boardwrite import BASE, board, seg
import planboards as PB

SKEW = {"id": "pair-skew:D_P/D_N", "base": "pair:D_P/D_N", "kind": "pair-skew", "sev": 1, "class": "pair", "nets": ["D_P", "D_N"],
        "at": None, "layer": None, "skew": 2.5, "limit": 0.5}
OPEN = {"id": "o1", "kind": "open-gap", "class": "plain", "nets": ["SIG"], "at": [10.0, 10.0], "layer": None}


def _m(gaps, opens):
    return {"opens": opens, "shorts": 0, "errors": 0, "gaps": [dict(g) for g in gaps], "opens_by_net": {}}


def _setup(tmp_path, monkeypatch, tuned, broken=None):
    """tuned: board text written by the tune rung; broken: written by the later open-gap rung (changes SIG)."""
    inp = board(tmp_path, "in.kicad_pcb", BASE())
    BW.seed(inp, why_by_net={"D_P": "pair D_P/D_N", "D_N": "pair D_P/D_N", "SIG": "kept"})
    pending = {"gaps": [SKEW, OPEN]}

    def remeasure(path, cli="kicad-cli"):
        return _m(pending["gaps"] if "r0" not in os.path.basename(path) and "best" in os.path.basename(path) else
                  ([OPEN] if "tune" in path else []), 2 if "best" in path else 1)
    monkeypatch.setenv("FLUXPLACE_NO_ISOLATE", "1")     # these tests patch BW.verify, which the real BW.commit calls: one process
    monkeypatch.setattr(G, "_remeasure", remeasure)
    monkeypatch.setattr(G, "_classify_into", lambda *a, **k: None)
    monkeypatch.setattr(G, "_protect", lambda *a, **k: set())
    monkeypatch.setattr(G, "_accept", lambda *a, **k: (True, ""))

    def rung(name, base, out, gaps, ctx):
        if name == "tune" and gaps and gaps[0]["kind"] == "pair-skew":
            shutil.copy(tuned, out)
            return {"status": "ran"}
        if name == "patch" and broken:
            shutil.copy(broken, out)
            return {"status": "ran"}
        return {}
    monkeypatch.setattr(G, "_call_rung", rung)
    return inp


def _moved(tmp_path):
    return board(tmp_path, "tuned.kicad_pcb", seg("D_P", (20, 20), (30, 20.6), True) + seg("D_N", (20, 21), (30, 21.7), True) + seg("SIG", (20, 23), (30, 23)))


def test_pair_skew_rung_release_is_reported_and_the_commit_point_accepts_it(tmp_path, monkeypatch):
    tuned = _moved(tmp_path)
    inp = _setup(tmp_path, monkeypatch, tuned)
    seen = {}
    monkeypatch.setattr(G, "_remeasure", lambda p, cli="kicad-cli": _m([OPEN] if "best" not in os.path.basename(p) or seen.get("go") else [SKEW, OPEN], 1))
    res = G.close(inp, str(tmp_path / "W"), cons={}, attempts=str(tmp_path / "a.jsonl"), log=lambda *a: None, max_rounds=1)
    assert set(res["released"]) == {"D_P", "D_N"} and res["protection_broken_by"] is None
    r = PL._commit_point("close", inp, {"verdict": "pass", "board": res["best"], "released": sorted(res["released"])})
    assert r["verdict"] == "pass"
    assert PL._commit_point("close", inp, {"verdict": "pass", "board": res["best"]})["verdict"] == "fail"      # no release reported: the old end-of-run refusal
    assert {"D_P", "D_N"} <= set(BW.load_manifest(res["best"])["nets"])                                         # re-sealed: protected at the new copper


def test_only_the_target_pairs_the_candidate_re_laid_are_released(tmp_path, monkeypatch):
    tuned = _moved(tmp_path)                                           # D_P/D_N re-laid, SIG as it was
    inp = _setup(tmp_path, monkeypatch, tuned)
    other = dict(SKEW, id="pair-skew:SIG/SIGB", base="pair:SIG/SIGB", nets=["SIG", "SIGB"])       # a second target pair, protected, untouched
    monkeypatch.setattr(G, "_remeasure", lambda p, cli="kicad-cli": _m([OPEN] if "best" not in os.path.basename(p) else [SKEW, other, OPEN], 1))
    res = G.close(inp, str(tmp_path / "W"), cons={}, attempts=str(tmp_path / "a.jsonl"), log=lambda *a: None, max_rounds=1)
    assert set(res["released"]) == {"D_P", "D_N"}
    assert not os.path.exists(str(tmp_path / "W" / "accepted"))        # the final board verified: no snapshot left on disk


def test_a_pair_inside_its_maximum_is_not_a_tune_target_and_releases_nothing():
    ok = dict(SKEW, skew=0.4, limit=0.5)
    assert not G._skew_fails(ok) and G._skew_fails(SKEW)
    man = {"nets": {"D_P": {}, "D_N": {}}}
    assert G._release_nets("pair-skew", [ok], man) == set()
    assert G._release_nets("pair-skew", [SKEW], man) == {"D_P", "D_N"}
    assert G._release_nets("open-gap", [SKEW], man) == set()


def test_tune_rung_skips_a_pair_that_passes_its_maximum(monkeypatch, tmp_path):
    from fluxplace import tune as TU
    monkeypatch.setattr(G, "_pair_block", lambda b, c, g: {"legs": {"D_P": 10.0, "D_N": 10.3}, "skew_limit_mm": 0.2})
    monkeypatch.setattr(TU, "tune_pairs", lambda *a, **k: pytest.fail("tuned a pair inside its maximum"))
    r = G._r_tune("x", str(tmp_path / "o"), [dict(SKEW, skew=0.4, limit=0.5)], {"cons": {}, "budget_s": 1})
    assert r == {"status": "no pair"}


def test_final_commit_falls_back_to_the_newest_verified_accepted_state(tmp_path, monkeypatch):
    tuned = _moved(tmp_path)
    broken = board(tmp_path, "broken.kicad_pcb", seg("D_P", (20, 20), (30, 20.6), True) + seg("D_N", (20, 21), (30, 21.7), True) + seg("SIG", (20, 23), (30, 29)))
    inp = _setup(tmp_path, monkeypatch, tuned, broken)
    monkeypatch.setattr(G, "CLOSE_FIRST", ())          # the premise is pair-skew (tune) accepted BEFORE the open-gap patch; w78 puts connections first
    state = {"n": 0}

    def rm(p, cli="kicad-cli"):
        b = os.path.basename(p)
        if "tune" in b:
            return _m([OPEN], 1)
        if "patch" in b:
            return _m([], 0)
        return _m([SKEW, OPEN] if state["n"] == 0 else [OPEN], 2 if state["n"] == 0 else 1)
    monkeypatch.setattr(G, "_remeasure", rm)
    real = BW.verify
    monkeypatch.setattr(BW, "verify", lambda base, cand, release=(), manifest=None, allow=None: (
        {"ok": True, "why": "", "changed": [], "duplicates": 0, "uuid_collisions": 0} if "patch" in os.path.basename(cand) and state.update(n=1) is None
        else real(base, cand, release, manifest)))
    res = G.close(inp, str(tmp_path / "W"), cons={}, attempts=str(tmp_path / "a.jsonl"), log=lambda *a: None, max_rounds=3)
    assert res["protection_broken_by"] and "patch" in res["protection_broken_by"]
    assert res["stop"] == "protection" and res["exit"] != 0           # the patch state was clean; the state handed on has its gap back
    assert os.path.isdir(str(tmp_path / "W" / "accepted"))            # kept as evidence after a fallback
    assert real(inp, res["best"], release=set(res["released"]), manifest=BW.load_manifest(inp))["ok"]
    assert set(res["released"]) == {"D_P", "D_N"}


def test_final_commit_falls_back_to_the_tuned_state_when_a_later_connection_state_breaks_protection(tmp_path, monkeypatch):
    """w78 order (connections first): patch accepted (A), pair-skew tune accepted and released (B), a later patch accepted but it moves
    protected SIG (C): the final commit lands on B, the newest accepted state that verifies, with the pair released."""
    extra = seg("X", (40, 40), (45, 40))
    inp = board(tmp_path, "in.kicad_pcb", BASE())
    BW.seed(inp, why_by_net={"D_P": "pair D_P/D_N", "D_N": "pair D_P/D_N", "SIG": "kept"})
    tuned = board(tmp_path, "tuned.kicad_pcb", seg("D_P", (20, 20), (30, 20.6), True) + seg("D_N", (20, 21), (30, 21.7), True) + seg("SIG", (20, 23), (30, 23)) + extra)
    stage_a = board(tmp_path, "a.kicad_pcb", BASE() + extra)
    broken = board(tmp_path, "c.kicad_pcb", seg("D_P", (20, 20), (30, 20.6), True) + seg("D_N", (20, 21), (30, 21.7), True) + seg("SIG", (20, 23), (30, 29)) + extra)
    o1, o2 = dict(OPEN, id="o1"), dict(OPEN, id="o2", nets=["SIG2"], at=[50.0, 50.0])

    def remeasure(path, cli="kicad-cli"):
        t = open(path, errors="replace").read()
        if "30 29" in t:
            return _m([], 0)
        if "20.6" in t:
            return _m([o2], 1)
        if "(40 40)" in t:
            return _m([SKEW, o2], 1)
        return _m([SKEW, o1, o2], 2)
    monkeypatch.setenv("FLUXPLACE_NO_ISOLATE", "1")     # BW.verify is patched below and the real BW.commit calls it: one process
    monkeypatch.setattr(G, "_remeasure", remeasure)
    monkeypatch.setattr(G, "_classify_into", lambda *a, **k: None)
    monkeypatch.setattr(G, "_protect", lambda *a, **k: set())
    monkeypatch.setattr(G, "_accept", lambda *a, **k: (True, ""))

    def rung(name, base, out, gaps, ctx):
        t = open(base, errors="replace").read()
        if name == "tune" and gaps and gaps[0]["kind"] == "pair-skew":
            shutil.copy(tuned, out)
        elif name == "patch":
            shutil.copy(broken if "20.6" in t else stage_a, out)
        else:
            return {}
        return {"status": "ran"}
    monkeypatch.setattr(G, "_call_rung", rung)
    real = BW.verify         # the per-accept verify passes for every patch candidate (as in the test above); only the final commit point judges C
    monkeypatch.setattr(BW, "verify", lambda base, cand, release=(), manifest=None, allow=None: (
        {"ok": True, "why": "", "changed": [], "duplicates": 0, "uuid_collisions": 0} if "patch" in os.path.basename(cand)
        else real(base, cand, release, manifest)))
    res = G.close(inp, str(tmp_path / "W"), cons={}, attempts=str(tmp_path / "a.jsonl"), log=lambda *a: None, max_rounds=3)
    monkeypatch.setattr(BW, "verify", real)
    assert res["stop"] == "protection" and res["protection_broken_by"]
    assert real_ok(inp, res)
    assert set(res["released"]) == {"D_P", "D_N"}
    assert "20.6" in open(res["best"], errors="replace").read() and "30 29" not in open(res["best"], errors="replace").read()


def real_ok(inp, res):
    return BW.verify(inp, res["best"], release=set(res["released"]), manifest=BW.load_manifest(inp))["ok"]


# ---------------------------------------------------------------- D71gn: the unseal rung's via moves at the commit point (fable-unseal)
def via(net, at, locked=True):
    uid = "%08x-0000-4000-8000-%012x" % (0xB0000000 + next(VU), next(VU))
    return (f'(via (at {at[0]} {at[1]}) (size 0.46) (drill 0.2) (layers "F.Cu" "B.Cu"){" (locked yes)" if locked else ""}'
            f' (net "{net}") (uuid "{uid}"))\n')


VU = iter(range(10_000_000))
# W16 HUB_RBIAS shape: a fan-out net (FAN: pad stub, via, B.Cu run, all locked; one more locked piece far away), a pair, an open net
FAN = lambda: (seg("FAN", (20, 25), (25, 25), True) + via("FAN", (25, 25)) + seg("FAN", (25, 25), (30, 25), True, "B.Cu")      # noqa: E731
               + seg("FAN", (30, 25), (30, 28), True, "B.Cu"))


def _fan_board(tmp_path, name="in.kicad_pcb", extra=""):
    b = PB.write(tmp_path, PB.fp("U1", 20, 20, [PB.pad("1", 0, 0, "D_P"), PB.pad("2", 0, 1, "D_N"), PB.pad("3", 0, 3, "SIG"),
                                               PB.pad("4", 0, 5, "FAN")]) + BASE() + FAN() + extra, name=name)
    return b


def _slide(tmp_path, src, to, name="cand.kicad_pcb", frm=(25.0, 25.0)):
    out = str(tmp_path / name)
    G._move_via(src, out, frm[0], frm[1], to[0], to[1])
    return out, {"status": "ran", "moved": [{"net": "FAN", "from": list(frm), "to": list(to)}], "laid": ["SIG"]}


@pytest.fixture
def free(monkeypatch):
    from fluxplace import lockpolicy as LP
    lv = {"FAN": LP.FREE}
    monkeypatch.setattr(LP, "level", lambda n, cons, names=None: lv.get(n, LP.HARD))
    return lv


def test_unseal_allow_lets_go_only_the_moved_via_and_the_track_ends_on_it(tmp_path, free):
    inp = _fan_board(tmp_path)
    man = BW.seed(inp, why_by_net={"D_P": "pair D_P/D_N", "D_N": "pair D_P/D_N"})
    cand, summ = _slide(tmp_path, inp, (24.8, 25.0))
    assert "PROTECTED_CHANGED FAN" in BW.verify(inp, cand)["why"]                       # W16 resume-6 attempt 010
    al, no = G._unseal_allow(summ, inp, cand, man, {}, {"opens_by_net": {}}, {"opens_by_net": {}})
    assert not no and set(al) == {"FAN"} and len(al["FAN"]["remove"]) == 3              # the via and the two track ends on it
    assert BW.verify(inp, cand, allow=al)["ok"]
    # the same move plus another locked piece of the net changed: nothing is let go
    txt = open(cand).read()
    assert "(end 30 28)" in txt
    worse = str(tmp_path / "worse.kicad_pcb")
    open(worse, "w").write(txt.replace("(end 30 28)", "(end 30 29)"))
    al2, no2 = G._unseal_allow(summ, inp, worse, man, {}, {}, {})
    assert not al2 and "other protected item" in no2["FAN"] and not BW.verify(inp, worse, allow=al)["ok"]


def test_unseal_allow_refuses_far_moves_hard_nets_pairs_and_new_opens(tmp_path, free):
    from fluxplace import lockpolicy as LP
    inp = _fan_board(tmp_path)
    man = BW.seed(inp)
    cand, summ = _slide(tmp_path, inp, (24.8, 25.0))
    ok = lambda **kw: G._unseal_allow(summ, inp, cand, kw.pop("man", man), kw.pop("cons", {}), kw.pop("m0", {}), kw.pop("m1", {}), **kw)   # noqa: E731
    assert ok()[0]
    assert "opens 0->1" in ok(m1={"opens_by_net": {"FAN": 1}})[1]["FAN"]
    assert "lock level r5" in ok(protect={"FAN"})[1]["FAN"]
    assert "limit 0.3" in ok(origins={("FAN", 25.0, 25.0): (25.2, 25.0)})[1]["FAN"]     # 0.2 now, 0.4 from where it stood on the input
    assert "limit 0.1" in ok(cons={"close": {"unseal_move_mm": 0.1}})[1]["FAN"]
    pairman = {"nets": {"FAN": dict(man["nets"]["FAN"], why="pair FAN/FAN_N")}}
    assert "pair" in ok(man=pairman)[1]["FAN"]
    free["FAN"] = LP.HARD
    assert "lock level hard" in ok()[1]["FAN"]
    free["FAN"] = LP.FREE
    far, summ_far = _slide(tmp_path, inp, (24.6, 25.0), "far.kicad_pcb")
    assert "limit 0.3" in G._unseal_allow(summ_far, inp, far, man, {}, {}, {})[1]["FAN"]
    assert G._unseal_allow(summ_far, inp, far, man, {"close": {"unseal_move_mm": 0.5}}, {}, {})[0]


def test_close_accepts_an_unseal_move_and_the_commit_point_takes_its_item_release(tmp_path, monkeypatch, free):
    inp = _fan_board(tmp_path)
    BW.seed(inp, why_by_net={"D_P": "pair D_P/D_N", "D_N": "pair D_P/D_N"})
    ran = []
    monkeypatch.setattr(G, "_remeasure", lambda p, cli="kicad-cli": _m([] if ran else [OPEN], 0 if ran else 1))
    monkeypatch.setattr(G, "_classify_into", lambda *a, **k: None)
    monkeypatch.setattr(G, "_protect", lambda *a, **k: set())
    monkeypatch.setattr(G, "_accept", lambda *a, **k: (True, ""))

    def rung(name, base, out, gaps, ctx):
        if name != "unseal":
            return {}
        ran.append(1)
        G._move_via(base, out, 25.0, 25.0, 24.8, 25.0)
        txt = open(out).read()
        open(out, "w").write(txt[:txt.rindex(")")] + seg("SIG", (30, 23), (33, 23)) + ")\n")
        return {"status": "ran", "moved": [{"net": "FAN", "from": [25.0, 25.0], "to": [24.8, 25.0]}], "laid": ["SIG"]}
    monkeypatch.setattr(G, "_call_rung", rung)
    lines = []
    res = G.close(inp, str(tmp_path / "W"), cons={"x": 1}, attempts=str(tmp_path / "a.jsonl"), log=lines.append, max_rounds=2)
    assert res["stop"] == "clean" and res["protection_broken_by"] is None and not res["released"], (res["stop"], lines, open(str(tmp_path / "W" / "refusals.jsonl")).read() if os.path.exists(str(tmp_path / "W" / "refusals.jsonl")) else "")
    assert set(res["authorized"]) == {"FAN"} and len(res["authorized"]["FAN"]["remove"]) == 3
    assert any("unseal moved 1 via(s); item release" in x for x in lines)
    assert "(at 24.8 25)" in open(res["best"]).read()
    r = PL._commit_point("close", inp, {"verdict": "pass", "board": res["best"], "released": [], "authorized": res["authorized"]})
    assert r["verdict"] == "pass", r
    assert PL._commit_point("close", inp, {"verdict": "pass", "board": res["best"], "released": []})["verdict"] == "fail"
    # FAN stays protected at its new copper: a later edit of the moved via is PROTECTED_CHANGED again
    later, _s = _slide(tmp_path, res["best"], (24.6, 25.0), "later.kicad_pcb", frm=(24.8, 25.0))
    assert "PROTECTED_CHANGED FAN" in BW.verify(res["best"], later)["why"]


def test_close_refuses_an_unseal_move_of_a_hard_net_with_the_reason(tmp_path, monkeypatch, free):
    from fluxplace import lockpolicy as LP
    free["FAN"] = LP.HARD
    inp = _fan_board(tmp_path)
    BW.seed(inp)
    monkeypatch.setattr(G, "_remeasure", lambda p, cli="kicad-cli": _m([] if "unseal" in os.path.basename(p) else [OPEN], 0 if "unseal" in os.path.basename(p) else 1))
    monkeypatch.setattr(G, "_classify_into", lambda *a, **k: None)
    monkeypatch.setattr(G, "_protect", lambda *a, **k: set())
    monkeypatch.setattr(G, "_accept", lambda *a, **k: (True, ""))
    monkeypatch.setattr(G, "_call_rung", lambda name, base, out, gaps, ctx: (
        G._move_via(base, out, 25.0, 25.0, 24.8, 25.0) and {"status": "ran", "moved": [{"net": "FAN", "from": [25.0, 25.0], "to": [24.8, 25.0]}]})
        if name == "unseal" else {})
    res = G.close(inp, str(tmp_path / "W"), cons={"x": 1}, attempts=str(tmp_path / "a.jsonl"), log=lambda *a: None, max_rounds=1)
    assert not res["authorized"] and res["stop"] != "clean"
    rows = [json.loads(x) for x in open(str(tmp_path / "W" / "refusals.jsonl"))]
    assert any("PROTECTED_CHANGED FAN" in (r.get("why") or "") and "lock level hard" in r["why"] for r in rows)
    assert "(at 25 25)" in open(res["best"]).read()


def test_close_snap_cleanup_hands_the_ends_the_snap_left_to_the_via_and_joiner_fallbacks(tmp_path, monkeypatch):
    """W16 resume-6 attempt 011: KRT laid HPL_PRI_N with an end 0.05 mm off its own via; the snap refused the joint for clearance and
    the candidate was refused R2. Locked-entry nets are not skipped (their unlocked copper may change), whole-protected nets are."""
    from fluxplace import snapiter as SI
    inp = _fan_board(tmp_path)
    BW.seed(inp, why_by_net={"D_P": "pair D_P/D_N", "D_N": "pair D_P/D_N"})
    out, calls = str(tmp_path / "o.kicad_pcb"), []
    monkeypatch.setattr(SI, "run", lambda b, o, **kw: {"moved": 1, "centred_left": 2})
    monkeypatch.setattr(SI, "via_run", lambda b, o, **kw: calls.append(("via", os.path.exists(o), kw["protect"])) or {"moved": 1, "centred_left": 1})
    monkeypatch.setattr(SI, "joiner_run", lambda b, o, **kw: calls.append(("joiner", b == o, kw["protect"])) or {"moved": 1, "centred_left": 0})
    r = G._r_snapiter(inp, out, [], {"log": lambda *a: None, "protect": {"RF1"}})
    assert calls == [("via", True, ["D_N", "D_P", "RF1"]), ("joiner", True, ["D_N", "D_P", "RF1"])] and r["centred_left"] == 0
    calls.clear()
    monkeypatch.setattr(SI, "run", lambda b, o, **kw: {"moved": 1, "centred_left": 0})
    assert G._r_snapiter(inp, out, [], {"log": lambda *a: None})["centred_left"] == 0 and not calls
