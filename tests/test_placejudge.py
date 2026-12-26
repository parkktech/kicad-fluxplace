"""tournament: the router judges competing placements; a smaller outline only with a clean route.  Synthetic boards only."""
import os
import shutil

import pytest

import boardgen as G
from fluxplace import autoroute as AR, fastplace as F, routediag as RD, placejudge as T

# asked of the machine, not of the engines: building them here, while the tests are collected, would write outside the temp directory
pytestmark = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler (rustc)")

FAST = {"seconds": 0.4, "threads": 4, "tournament": {"route_seconds": 5, "sizes": 2, "rounds": 1}}


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    """A board of 3 chips with their small parts and a locked connector; its constraints with the tournament on."""
    d = tmp_path_factory.mktemp("small")
    return G.board(d, ics=3), G.cons(fast=FAST)


def fresh(small, tmp_path):
    board, cons = small
    for ext in ("kicad_pcb", "kicad_pro"):
        shutil.copy(board[:-len("kicad_pcb")] + ext, tmp_path / ("b." + ext))
    return str(tmp_path / "b.kicad_pcb"), cons


def routed(board, cons, tmp_path):
    """The router's own numbers for a board file (one thread, as the judge: the numbers then repeat)."""
    txt, sol = str(tmp_path / "check.txt"), str(tmp_path / "check.sol")
    assert not AR.export(board, txt, cons).get("refuse")
    return AR.solve(txt, sol, dict(AR.config(cons), seconds=10, threads=1), budget_s=10)


def test_off_without_the_key(small, tmp_path, monkeypatch):
    """Without `tournament` the step is the plain one; with it, the tournament runs."""
    board, cons = fresh(small, tmp_path)
    calls = []
    monkeypatch.setattr(F, "place", lambda *a, **k: calls.append("place") or {"status": "kept the old placement", "why": "", "moved": 0})
    monkeypatch.setattr(T, "run", lambda *a, **k: calls.append("tournament") or {"status": "kept the old placement", "why": "", "moved": 0})
    F.stage_step(board, G.cons(fast={}))
    F.stage_step(board, cons)
    F.stage_step(board, G.cons(fast={"tournament": True}))
    assert calls == ["place", "tournament", "tournament"]
    assert F.stage_step(board, G.cons()) is None


def test_judged_text_is_the_written_board(small, tmp_path):
    """The router's input made in memory equals its export of the written board, for a moved, a turned and a flipped part."""
    board, cons = fresh(small, tmp_path)
    B = RD.load(board, project=board[:-3] + "pro")
    held = F.held_parts(B, cons, None)
    J = T.Judge(board, cons, B, held, str(tmp_path))
    assert J.why is None and not J.exact
    P = B["parts"]
    free = sorted(r for r in P if r not in held and not P[r]["tht"])
    a, b, c = free[0], free[1], free[-1]
    mv = {a: (P[a]["pos"][0] + 1.0, P[a]["pos"][1], P[a]["angle"], False),
          b: (*P[b]["pos"], (P[b]["angle"] + 90.0) % 360.0, False),
          c: (P[c]["pos"][0], P[c]["pos"][1] + 0.5, (180.0 - P[c]["angle"] + 270.0) % 360.0, True)}
    box = (B["bbox"][0], B["bbox"][1], B["bbox"][2] - 1.0, B["bbox"][3] - 0.5)
    made, real = J.text(mv, box), J.exported(mv, box)
    assert T.same_text(made, real)
    assert not T.same_text(J.text({a: mv[a]}, box), real) and not T.same_text(J.text(mv), real)
    assert [ln for ln in made.splitlines() if ln.startswith("LOOP")] == ["LOOP 4 " + " ".join(f"{v:.4f}" for v in (box[0], box[1], box[2], box[1], box[2], box[3], box[0], box[3]))]
    assert not T.same_text(made.replace(f"{box[2]:.4f}", f"{box[2] + 0.1:.4f}"), real)


def test_rank_is_faults_widths_area_vias_length():
    def cand(faults=0, misses=0, widths=0, box=(0, 0, 10, 10), vias=5, length=100.0):
        return {"routed": {"faults": faults, "widths": widths, "vias": vias, "length_mm": length}, "box": box, "grade": {"rules": {"X": misses, "intent soft": 9}, "score": 1.0}}
    order = [cand(), cand(length=120.0), cand(vias=6, length=50.0), cand(box=(0, 0, 11, 10), vias=0), cand(widths=1, box=(0, 0, 5, 5)),
             cand(misses=1, box=(0, 0, 2, 2), vias=0), cand(faults=2, box=(0, 0, 1, 1), vias=0, length=1.0)]
    assert sorted(reversed(order), key=T.key) == order
    assert T.misses(cand(misses=3)["grade"]) == 3                      # a soft wish is no hard fault


def test_the_spring_start_is_a_beginning_of_the_tournament(small, tmp_path):
    names = [e[0] for e in T.starts_of({"begin": ["board", "spring"], "variants": ["plain", "open"]})]
    assert names == ["plain/board/1", "open/board/1", "plain/spring/1", "open/spring/1"]
    assert [e[1] for e in T.starts_of({"begin": ["spring"]})] == [3] * len(T.VARIANTS)
    assert {e[0].split("/")[1] for e in T.starts_of({"begin": ["nothing"]})} == set(T.BEGINS)     # an unknown name: the usual ones
    assert {e[0].split("/")[1] for e in T.starts_of({"begin": list(T.BEGIN), "seeds": 2}, small=True)} == set(T.BEGIN)
    board, _ = fresh(small, tmp_path)
    rec = T.run(board, G.cons(fast=dict(FAST, plan=True, tournament=dict(FAST["tournament"], begin=["spring"], variants=["plain", "open"]))))
    rows = [rec["tournament"]["winner"]] + rec["tournament"]["losers"]
    sprung = [r for r in rows if "/spring/" in r["name"]]
    assert len(sprung) >= 2 and not any("/fresh/" in r["name"] for r in rows)
    for r in sprung:                                                   # with `plan` every candidate of the engine carries its plan of traces
        assert r["engine"]["plan"]["stop"] in F.STOPS and r["engine"]["plan"]["work"] > 0
    assert any(r.get("routed") for r in sprung) or all(r.get("reason") for r in sprung)


def test_winner_is_routed_and_losers_have_reasons(small, tmp_path):
    board, cons = fresh(small, tmp_path)
    cons = G.cons(fast=dict(FAST, tournament=dict(FAST["tournament"], finalists=2)))
    before = RD.load(board)
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    assert rec["status"] == "placed" and tn["shrink"] == "not asked"
    assert tn["winner"]["routed"]["faults"] == 0 and tn["winner"]["rule_misses"] == 0
    assert tn["winner"]["kicad"]["bad"] == 0 and tn["winner"]["kicad"]["unconnected"] == 0 and "KiCad's check" in rec["line"]
    assert tn["losers"] and all(x["reason"] for x in tn["losers"])
    assert any(x["name"] == "the board as it is" and x.get("routed") for x in tn["losers"])
    assert sum(1 for x in tn["losers"] if x.get("routed")) + 1 == tn["routed"] <= 1 + 2 + 1   # only the board, the finalists and the plain step reach the router
    assert sum(1 for x in tn["losers"] if "not among the best 2" in x["reason"]) >= 1
    after = RD.load(board)
    assert after["bbox"] == before["bbox"] and after["parts"]["J1"]["pos"] == before["parts"]["J1"]["pos"]
    r = routed(board, cons, tmp_path)                                  # the file routes as the record says
    assert sum(r[k] for k in T.FAULTS) == 0
    assert (r["vias"], round(r["length"])) == (tn["winner"]["routed"]["vias"], round(tn["winner"]["routed"]["length_mm"]))
    assert not F.worse(F.grade(after, cons), rec["before"])


def test_outline_shrinks_only_to_a_routed_size(small, tmp_path):
    board, cons = fresh(small, tmp_path)
    cons = G.cons(fast=dict(FAST, smallest=True))
    before = RD.load(board)
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    after = RD.load(board)
    w, h = after["bbox"][2] - after["bbox"][0], after["bbox"][3] - after["bbox"][1]
    assert tn["shrink"] == "outline made smaller" and w * h < 0.8 * before["diag"] ** 2 / 2
    assert [round(w, 2), round(h, 2)] == tn["winner"]["outline_mm"]
    assert {"outline_mm": tn["winner"]["outline_mm"], "routed_clean": True} in tn["sizes"] and tn["winner"]["kicad"]["bad"] == 0
    assert all(not s["routed_clean"] for s in tn["sizes"] if s["outline_mm"][0] * s["outline_mm"][1] < w * h)
    assert after["parts"]["J1"]["pos"] == before["parts"]["J1"]["pos"] and T.plain_outline(after)
    r = routed(board, cons, tmp_path)
    assert sum(r[k] for k in T.FAULTS) == 0
    g = F.grade(after, cons)
    assert not F.worse(g, rec["before"]) and not [k for k in g["rules"] if k.startswith("legality")]
    assert "smallest_mm" not in rec                                    # no size is reported that was not routed


def test_no_smaller_outline_without_a_clean_route(small, tmp_path, monkeypatch):
    """The router finds a fault in every smaller outline: the outline stays, whatever the placer could seat."""
    board, cons = fresh(small, tmp_path)
    cons = G.cons(fast=dict(FAST, smallest=True))
    before = RD.load(board)
    real = T.Judge.route

    def route(self, text, *a):
        r = real(self, text, *a)
        loop = [float(v) for v in next(ln for ln in text.splitlines() if ln.startswith("LOOP")).split()[2:]]
        if max(loop[0::2]) - min(loop[0::2]) < before["bbox"][2] - before["bbox"][0] - 0.01:
            r.update(open=1, faults=r["faults"] + 1)
        return r
    monkeypatch.setattr(T.Judge, "route", route)
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    assert RD.load(board)["bbox"] == before["bbox"]
    assert tn["shrink"] == "no smaller outline was routed clean and passed as written" and tn["winner"]["outline_mm"] == tn["sizes"][0]["outline_mm"]
    assert len(tn["sizes"]) > 1 and not any(s["routed_clean"] for s in tn["sizes"][1:])
    assert any("not routed clean in" in x["reason"] for x in tn["losers"])


def test_a_search_that_fails_in_a_smaller_outline_keeps_what_was_routed(small, tmp_path, monkeypatch):
    """The engine is stopped on an overloaded machine: that size is not judged, and the winner of the outline as it is stays."""
    board, cons = fresh(small, tmp_path)
    cons = G.cons(fast=dict(FAST, smallest=True))
    before, real, calls = RD.load(board)["bbox"], F.solve, []

    def solve(text, refs, cfg, workdir, log=None, tag="fastplace"):
        calls.extend([tag] if tag != "fastplace" else [])                    # the plain step's own search is not one of the contest
        if len(calls) > 1:
            raise RuntimeError("the engine stopped (exit -9)")
        return real(text, refs, cfg, workdir, log, tag)
    monkeypatch.setattr(F, "solve", solve)
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    assert rec["status"] == "placed" and len(calls) == 2 and RD.load(board)["bbox"] == before
    assert tn["winner"]["routed"]["faults"] == 0 and tn["shrink"] == "no smaller outline was routed clean and passed as written"
    assert tn["sizes"][-1]["routed_clean"] is False and "the engine stopped" in tn["sizes"][-1]["why"]


def test_no_smaller_outline_that_kicad_does_not_pass(small, tmp_path, monkeypatch):
    """The router lays the smaller board, KiCad's check finds an error in it: that size is not taken."""
    board, cons = fresh(small, tmp_path)
    before = RD.load(board)
    real = T.kicad_check

    def check(judge, cand, *a):
        r = real(judge, cand, *a)
        if RD.load(cand)["bbox"] != before["bbox"]:
            r.update(bad=1, errors={"clearance": 1}, why="KiCad's check of the routed board: 0 unconnected, 1 clearance")
        return r
    monkeypatch.setattr(T, "kicad_check", check)
    rec = F.stage_step(board, G.cons(fast=dict(FAST, smallest=True)))
    tn = rec["tournament"]
    assert RD.load(board)["bbox"] == before["bbox"] and tn["winner"]["kicad"]["bad"] == 0
    assert any(s["routed_clean"] for s in tn["sizes"][1:]) and tn["shrink"] == "no smaller outline was routed clean and passed as written"
    assert any("1 clearance" in x["reason"] and x["outline_mm"] != tn["winner"]["outline_mm"] for x in tn["losers"])
    kept = tn["routed_board"]                                           # the routed board KiCad passed is kept beside the placed one
    assert kept == board[:-len("kicad_pcb")] + "tournament.kicad_pcb" and os.path.exists(kept[:-3] + "pro")
    K = RD.load(kept)
    assert F.same_placement(K, RD.load(board)) and K["segs"] and not RD.load(board)["segs"]


def test_no_winner_that_kicad_has_not_read(small, tmp_path, monkeypatch):
    """KiCad finds an error in the first three clean routes: the fourth is read as well, and no unread placement wins."""
    board, cons = fresh(small, tmp_path)
    open(board[:-len("kicad_pcb")] + "tournament.kicad_pcb", "w").write("an older run")
    calls = []

    def check(judge, cand, *a):
        calls.append(cand)
        bad = int(len(calls) <= 3)
        return {"faults": 0, "unconnected": 0, "errors": {"clearance": 1} if bad else {}, "bad": bad, "vias": 0, "length_mm": 0.0,
                "why": "KiCad's check of the routed board: 0 unconnected, " + ("1 clearance" if bad else "no error")}
    monkeypatch.setattr(T, "kicad_check", check)
    tn = F.stage_step(board, cons)["tournament"]
    clean = [x for x in [tn["winner"]] + tn["losers"] if x.get("routed") and x["routed"]["faults"] + x["rule_misses"] == 0]
    assert len(clean) > 3, "this board must give more than three clean candidates"
    assert len(calls) == 4 and tn["winner"]["kicad"]["bad"] == 0
    assert sum("1 clearance" in x["reason"] for x in tn["losers"]) == 3
    assert "routed_board" not in tn and not os.path.exists(board[:-len("kicad_pcb")] + "tournament.kicad_pcb")   # no file of this check: none claimed


def test_kicad_passes_none_the_best_read_one_wins(small, tmp_path, monkeypatch):
    """KiCad finds errors in every clean route: all were read, the one with the fewest wins with its findings on record."""
    board, cons = fresh(small, tmp_path)
    calls = []

    def check(judge, cand, *a):
        calls.append(cand)
        n = 1 if len(calls) == 2 else 3
        return {"faults": 0, "unconnected": 0, "errors": {"clearance": n}, "bad": n, "vias": 0, "length_mm": 0.0,
                "why": f"KiCad's check of the routed board: 0 unconnected, {n} clearance"}
    monkeypatch.setattr(T, "kicad_check", check)
    tn = F.stage_step(board, cons)["tournament"]
    rows = [tn["winner"]] + tn["losers"]
    clean = [x for x in rows if x.get("routed") and x["routed"]["faults"] == 0 and "refused" not in x.get("reason", "") and x["name"] != "the board as it is"]
    assert len(calls) > 3 and tn["winner"]["kicad"]["bad"] == 1 and "routed_board" not in tn
    assert sum("3 clearance" in x["reason"] for x in tn["losers"]) == len(calls) - 1
    assert all(x.get("kicad") for x in clean), [x["name"] for x in clean if not x.get("kicad")]


def test_an_error_of_the_route_alone_gets_another_route(small, tmp_path, monkeypatch):
    """KiCad finds a starved spoke in the first route of the best placement and none in its second: it wins, no later candidate is read."""
    board, cons = fresh(small, tmp_path)
    calls = []

    def check(judge, cand, seconds, threads, again=0):
        calls.append(again)
        bad = int(again == 0)
        return {"faults": 0, "unconnected": 0, "errors": {"starved_thermal": 1} if bad else {}, "bad": bad, "vias": 0, "length_mm": 0.0,
                "why": "KiCad's check of the routed board: 0 unconnected, " + ("1 starved_thermal" if bad else "no error")}
    monkeypatch.setattr(T, "kicad_check", check)
    tn = F.stage_step(board, cons)["tournament"]
    rows = [tn["winner"]] + tn["losers"]
    first = min((x for x in rows if x.get("routed") and "refused" not in x.get("reason", "")), key=lambda x: (rank(x), x["name"]))
    assert calls == [0, 1] and tn["winner"]["kicad"] == dict(check(None, None, 0, 1, 1), routes=2)
    assert tn["winner"]["name"] == first["name"] and not any("starved_thermal" in x["reason"] for x in tn["losers"])


def rank(x):
    """The order of the tournament from a record: hard faults (KiCad's too), supply widths, area, vias, length."""
    r = x["routed"]
    return (r["faults"] + x["rule_misses"] + x.get("kicad", {}).get("bad", 0), r["widths"], x["area_mm2"], r["vias"], r["length_mm"])


def test_the_plain_step_and_the_board_are_finalists_and_the_winner_is_no_worse(small, tmp_path, monkeypatch):
    """What the step writes without the tournament is routed and ranked like every candidate, and so is the board as given."""
    board, cons = fresh(small, tmp_path)
    tn = F.stage_step(board, cons)["tournament"]
    rows = {x["name"]: x for x in [tn["winner"]] + tn["losers"]}
    assert tn["plain"]["name"] == T.PLAIN and rows[T.PLAIN].get("routed") and rows["the board as it is"].get("routed")
    assert rank(tn["winner"]) <= rank(rows[T.PLAIN]) and rank(tn["winner"]) <= rank(rows["the board as it is"])
    board, cons = fresh(small, tmp_path)                                # the engine's own candidates all lost: the plain step is still there
    real = F.solve
    monkeypatch.setattr(F, "solve", lambda text, refs, cfg, wd, log=None, tag=None: ([], real(text, refs, cfg, wd, log)[1]) if tag else real(text, refs, cfg, wd, log))
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    rows = {x["name"]: x for x in [tn["winner"]] + tn["losers"]}
    assert set(rows) == {T.PLAIN, "the board as it is"} and tn["winner"]["name"] == min(rows.values(), key=lambda x: (rank(x), x["name"]))["name"]
    assert rank(rows[T.PLAIN]) < rank(rows["the board as it is"]) and rec["status"] == "placed" and rec["start"] == T.PLAIN


def test_the_route_stage_delivers_the_board_kicad_passed(small, tmp_path):
    """What KiCad passed in the tournament is what the route stage hands on, for the same board, rules, constraints and router only."""
    board, cons = fresh(small, tmp_path)
    judged = F.stage_step(board, cons)["tournament"]["routed_board"]
    calls, said = [], []

    class Router:
        @staticmethod
        def repair(base, out, cons, work, budget_s=None, log=None):
            calls.append(base)
            return {"status": "routed again"}

    def stage(base, c, near=()):
        out = str(tmp_path / f"out{len(said)}.kicad_pcb")
        said.append("")
        return T.route_stage(Router, base, out, c, str(tmp_path), log=lambda m: said.__setitem__(-1, m), near=near), out

    def same(a, b):
        return open(a, "rb").read() == open(b, "rb").read()
    r, out = stage(board, cons)
    assert r["status"] == "ran" and r["taken"] == judged and not calls and same(out, judged) and os.path.exists(out[:-len("kicad_pcb")] + "kicad_pro")
    assert sum(r[k] for k in T.FAULTS) == 0 and RD.load(out)["segs"] and "taken as KiCad passed it" in said[-1]
    os.makedirs(tmp_path / "next")                                     # a later stage works on a copy in its own folder
    for ext in ("kicad_pcb", "kicad_pro"):
        shutil.copy(board[:-len("kicad_pcb")] + ext, tmp_path / "next" / ("board." + ext))
    later = str(tmp_path / "next" / "board.kicad_pcb")
    assert stage(later, cons)[0] == {"status": "routed again"} and said[-1] == "" and len(calls) == 1      # nothing known there: routed as before
    r, out = stage(later, cons, near=[str(tmp_path)])
    assert r["status"] == "ran" and same(out, judged) and len(calls) == 1
    longer = dict(cons, flow=dict(cons["flow"], autoroute=dict(cons["flow"]["autoroute"], seconds=99, seed=7)))
    assert stage(board, longer)[0]["status"] == "ran"                  # the router's budget is no other input
    other = dict(cons, flow=dict(cons["flow"], autoroute=dict(cons["flow"]["autoroute"], something_else=1)))
    assert stage(board, other)[0] == {"status": "routed again"} and "the constraints" in said[-1] and "routed again" in said[-1]
    with open(later, "a") as f:                                        # the board is no longer the file that was judged
        f.write("\n")
    assert stage(later, cons, near=[str(tmp_path)])[0] == {"status": "routed again"} and "the board file" in said[-1]
    with open(board[:-len("kicad_pcb")] + "kicad_dru", "w") as f:      # a rule KiCad did not judge by
        f.write("(version 1)\n")
    assert stage(board, cons)[0] == {"status": "routed again"} and "the rules of its project" in said[-1]
    os.remove(board[:-len("kicad_pcb")] + "kicad_dru")
    assert stage(board, cons)[0]["status"] == "ran"
    with open(judged, "a") as f:                                       # the routed copy itself was touched after KiCad read it
        f.write("\n")
    assert stage(board, cons)[0] == {"status": "routed again"} and "changed after KiCad read it" in said[-1] and len(calls) == 5


def test_the_router_is_every_module_it_routes_by(tmp_path, monkeypatch):
    """A routed board that KiCad passed is taken again for the same router only.  The router is its engine, its module and every
    module that one loads, itself or through another: a changed width rule or layer rule is another router."""
    code = T.router_code()
    names = {os.path.basename(p) for p in code}
    assert {"autoroute.rs", "autoroute.py", "power.py", "preroute.py", "constraints.py", "lockpolicy.py", "routediag.py", "netclass.py"} <= names
    assert len(code) == len(names) and all(os.path.exists(p) for p in code)
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    before = T.inputs(str(board), {})
    copies = [shutil.copy(p, tmp_path / os.path.basename(p)) for p in code]
    monkeypatch.setattr(T, "router_code", lambda: copies)
    assert T.inputs(str(board), {}) == before                         # the same bytes: the same router
    for name in ("power.py", "netclass.py", "autoroute.rs"):
        with open(tmp_path / name, "a") as f:
            f.write("\n# a rule changed\n")
        now = T.inputs(str(board), {})
        assert now["router"] != before["router"] and {k for k in now if now[k] != before[k]} == {"router"}, name
        before = now


def test_the_whole_gate_judges_what_was_routed_clean_and_has_the_last_word(small, tmp_path, monkeypatch):
    """The slow checks run for the candidates the router laid without a fault, not for every finalist; what they refuse does not win,
    and a further round with other seeds is tried before the board is kept as it is."""
    board, cons = fresh(small, tmp_path)
    cons = G.cons(fast=dict(FAST, tournament=dict(FAST["tournament"], rounds=2)))
    txt, real, first = open(board).read(), F.grade, []

    def grade(B, c, s=None, quick=False):
        g = real(B, c, s, quick)
        if not quick:
            if first:                                                  # every placement but the one on the board breaks a rule of the slow part
                g["rules"]["PIN_ESCAPE_BLOCKED"] = 3
            first.append(1)
        return g
    monkeypatch.setattr(F, "grade", grade)
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    assert rec["status"] == "kept the old placement" and open(board).read() == txt and tn["winner"]["name"] == "the board as it is"
    gate = [x for x in tn["losers"] if "refused by the gate: PIN_ESCAPE_BLOCKED" in x["reason"]]
    assert gate and all(x["routed"]["faults"] == 0 for x in gate)
    assert tn["sizes"][0]["rounds"] == 2 and {x["name"].rsplit("/", 1)[1] for x in gate} == {"1", "2"}


def test_core_box_keeps_what_may_not_move(small):
    board, cons = small
    B = RD.load(board, project=board[:-3] + "pro")
    held = F.held_parts(B, cons, None)
    j = B["parts"]["J1"]
    core = T.core_box(B, cons, held)
    assert core[0] <= j["court"][0] - 0.3 or core[0] == B["bbox"][0]
    assert core[1] <= j["court"][1] - 0.3 and core[3] >= j["court"][3] + 0.3 and core[2] >= j["court"][2] + 0.3
    assert core[2] < B["bbox"][2] - 5
    zone = dict(cons, placement={"height_region": [{"rect": [20.0, 3.0, 24.0, 6.0], "max_height_mm": 2.0}]})
    wide = T.core_box(B, zone, held)
    assert wide[2] >= 24.0 and wide[1] <= 3.0
    notch = dict(B, edge=B["edge"] + B["edge"][:2])
    assert T.plain_outline(B) and not T.plain_outline(notch)


def test_no_shrink_of_an_outline_that_is_no_rectangle(small, tmp_path, monkeypatch):
    board, cons = fresh(small, tmp_path)
    monkeypatch.setattr(T, "plain_outline", lambda B: False)
    before = RD.load(board)["bbox"]
    rec = F.stage_step(board, G.cons(fast=dict(FAST, smallest=True)))
    assert rec["tournament"]["shrink"] == "the outline is not a plain rectangle" and RD.load(board)["bbox"] == before
    assert len(rec["tournament"]["sizes"]) == 1


def test_judged_by_the_rules_of_the_source_project(small, tmp_path):
    """The board lies where its project file does not (`place --out`): the router's input is made with the project's rules all the same."""
    board, cons = small
    out = str(tmp_path / "elsewhere.kicad_pcb")
    shutil.copyfile(board, out)
    B = RD.load(out, project=board[:-3] + "pro")
    held = F.held_parts(B, cons, None)
    work = [str(tmp_path / k) for k in "abc"]                          # pcbnew remembers a project by its path: one folder each
    for d in work:
        os.mkdir(d)
    there = T.Judge(out, cons, B, held, work[0], board[:-3] + "pro")
    here = T.Judge(board, cons, RD.load(board), held, work[1])
    alone = T.Judge(out, cons, B, held, work[2])
    width = lambda J: {ln.split()[3] for ln in J.lines if ln.startswith("NET ")}                   # noqa: E731
    assert there.lines == here.lines and width(there) == {"0.1300"} and width(alone) != {"0.1300"}
    assert T.same_text(there.exported({}), "\n".join(here.lines) + "\n")
    assert not os.path.exists(out[:-3] + "pro")


def test_no_router_no_tournament(small, tmp_path, monkeypatch):
    """A board the router refuses gets the plain step, and the record says why."""
    board, cons = fresh(small, tmp_path)
    monkeypatch.setattr(AR, "export", lambda *a, **k: {"refuse": "no layer to route on"})
    rec = F.stage_step(board, cons)
    assert "tournament" not in rec and "no tournament: the router cannot judge this board (no layer to route on)" in rec["why"]


def test_crossings_are_priced_and_counted_exactly(small, tmp_path):
    """The start that prices crossings ends with fewer of them, and the price the single steps add up is the price from scratch."""
    board, cons = small
    B = RD.load(board, project=board[:-3] + "pro")
    text, refs = F.export(B, cons, starts=[(2, 1.0, 0.0, 1.0), (2, 1.0, 3.0, 1.0), (0, 1.0, 0.0, 1.0), (0, 1.0, 3.0, 1.0)])
    assert text.count("\nSTART ") == 4
    sols, res = F.solve(text, refs, dict(F.config(cons), seconds=1.0, seed=5), str(tmp_path))
    by = {s["start"]: s for s in sols}
    assert len(by) == 4 and all(s["hard"] < 1e-6 for s in sols)
    assert by[1]["crossings"] < by[0]["crossings"] and by[3]["crossings"] <= by[2]["crossings"]
    assert res["drift"] < 1e-3
    again, _ = F.solve(text, refs, dict(F.config(cons), seconds=1.0, seed=5, threads=1), str(tmp_path))
    assert again == sols                                               # the same with any number of threads


def test_grades_together_are_the_grades_one_by_one(small, tmp_path):
    board, cons = small
    B = RD.load(board, project=board[:-3] + "pro")
    text, refs = F.export(B, cons)
    sols, _ = F.solve(text, refs, dict(F.config(cons), starts=3), str(tmp_path))
    moves = [F.poses(B, s["at"]) for s in sols] + [{}]
    one = [F.grade(F.moved_board(B, mv), cons) for mv in moves]
    assert F.grades(B, cons, None, moves, workers=3) == one
    quick = F.grades(B, cons, None, moves, workers=3, quick=True)
    for q, g in zip(quick, one):                                       # the cheap part: the same counts for the rules it knows
        assert q["score"] is None and all(g["rules"].get(k) == v for k, v in q["rules"].items())
    assert F.same_placement(B, F.moved_board(B, {})) and not F.same_placement(B, F.moved_board(B, moves[0]))


HANG = []


def hang(k):
    """Candidate 1 never comes back in a copy of the process, and the copy does not listen to the polite signal."""
    import signal
    import time
    if k == 1 and os.getpid() != HANG[0]:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(600)
    return HANG[1](k)


def copies():
    """The processes this one has started and that still exist."""
    import subprocess
    got = subprocess.Popen(["ps", "-o", "pid=", "--ppid", str(os.getpid())], stdout=subprocess.PIPE, text=True)
    return {int(v) for v in got.communicate()[0].split()} - {got.pid}


def test_a_copy_that_hangs_is_killed_and_its_share_done_here(small, monkeypatch):
    """A loaded board library catches the polite signal, so a copy of the process that hangs is killed outright: grades() comes back
    with every answer and leaves no copy behind."""
    import signal
    board, cons = small
    B = RD.load(board)
    moves = [{"C1": (*B["parts"]["C1"]["pos"], B["parts"]["C1"]["angle"], False)}, {"R1": (12.0, 12.0, 90.0, False)}, {}]
    one = [F.grade(F.moved_board(B, mv), cons, None, True) for mv in moves]
    HANG[:] = [os.getpid(), F._job]
    monkeypatch.setattr(F, "_job", hang)
    monkeypatch.setattr(F, "GRADE_WAIT", (3.0, 0.0), raising=False)
    old = signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError("grades() waits for a copy that hangs")))
    signal.alarm(90)
    try:
        before = copies()                                              # helpers other tests of this process still keep are not ours
        assert F.grades(B, cons, None, moves, workers=3, quick=True) == one
        assert copies() <= before                                      # none of the copies is left
    finally:
        signal.alarm(0), signal.signal(signal.SIGALRM, old)


def said(n, **more):
    return dict({"faults": 0, "unconnected": 0, "errors": {"clearance": n} if n else {}, "bad": n, "vias": 0, "length_mm": 0.0,
                 "why": f"KiCad's check of the routed board: 0 unconnected, {n} clearance"}, **more)


@pytest.mark.parametrize("own,stays", [(0, True), (2, True), (3, False)])
def test_no_placement_kicad_fails_replaces_a_board_that_is_no_worse(small, tmp_path, monkeypatch, own, stays):
    """KiCad finds two errors in every candidate: the board as it came is read by the same measure and only a worse one is replaced."""
    board, cons = fresh(small, tmp_path)
    B0 = RD.load(board)
    monkeypatch.setattr(T, "kicad_check", lambda judge, cand, *a: said(own if F.same_placement(RD.load(cand), B0) else 2))
    rec = F.stage_step(board, cons)
    w = rec["tournament"]["winner"]
    assert (w["name"] == "the board as it is") == stays and F.same_placement(RD.load(board), B0) == stays, rec["line"]
    assert w["kicad"]["bad"] == (own if stays else 2)


def test_a_smaller_outline_is_refused_when_its_full_route_leaves_a_supply_shorter(small, tmp_path, monkeypatch):
    """The short run gives every size the same widths; the full route in a smaller outline leaves a supply at a quarter: no smaller board."""
    board, cons = fresh(small, tmp_path)
    before = RD.load(board)["bbox"]

    def check(judge, cand, *a):
        less = RD.load(cand)["bbox"] != before
        return said(0, widths=int(less), lacks={"VIN": 0.75} if less else {}, branches={"VIN": [0.75]} if less else {}, worst=0.75 * less, lack=0.75 * less)
    monkeypatch.setattr(T, "kicad_check", check)
    tn = F.stage_step(board, G.cons(fast=dict(FAST, smallest=True)))["tournament"]
    assert RD.load(board)["bbox"] == before and any(s["routed_clean"] for s in tn["sizes"][1:])
    assert any("VIN lacks 0.75 of its width against 0" in x["reason"] for x in tn["losers"])


def test_the_full_check_carries_what_the_supplies_lack(small, tmp_path, monkeypatch):
    board, cons = fresh(small, tmp_path)
    monkeypatch.setattr(AR, "repair", lambda *a, **k: {"status": "partial", "width_short": 1, "notes": ["width VIN needs 4.0 mm, has 1.0 mm SHORT"]})
    judge = type("J", (), {"cons": cons, "cfg": {}})()
    r = T.kicad_check(judge, str(tmp_path / "cand.kicad_pcb"), 1, 1)
    assert r["widths"] == 1 and set(r["lacks"]) == set(r["branches"]) == {"VIN"} and r["worst"] == r["lack"] == r["lacks"]["VIN"] > 0


def test_a_check_without_an_answer_loses_one_candidate_and_not_the_run(small, tmp_path, monkeypatch):
    board, cons = fresh(small, tmp_path)
    calls = []

    def check(judge, cand, *a):
        calls.append(cand)
        if len(calls) == 1:
            raise RuntimeError("no report")
        return said(0)
    monkeypatch.setattr(T, "kicad_check", check)
    tn = F.stage_step(board, cons)["tournament"]
    assert len(calls) == 2 and tn["winner"]["kicad"]["bad"] == 0
    assert sum("gave no answer" in x["reason"] for x in tn["losers"]) == 1


def test_an_engine_that_dies_in_its_plan_gives_no_repeatable_result():
    assert "the engine ended in it" in F.cut_short([], {"cut": 0, "unplanned": "killed"}) and F.cut_short([], {"cut": 0}) == ""
