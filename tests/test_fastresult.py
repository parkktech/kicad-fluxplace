"""What a result of the native placer is, on synthetic boards: the same for the same seed, laid out by its nets from a spring start,
written to the board as the model has it, and judged by the rules of the project it came from."""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, routediag as RD
from fastkit import chip, circuit, cons_of, needs_pcbnew, needs_rust, one_engine, quad, solved   # noqa: F401  (one_engine: a fixture)


@needs_rust
def test_same_seed_same_result_with_any_number_of_threads(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    a = solved(B, cons_of(fast={"threads": 1, "seconds": 0.5}), tmp_path)[1]
    b = solved(B, cons_of(fast={"threads": 4, "seconds": 0.5}), tmp_path)[1]
    c = solved(B, cons_of(fast={"threads": 4, "seconds": 0.5, "seed": 6}), tmp_path)[1]
    assert a == b and a != c


@needs_rust
def test_a_spring_start_lays_the_parts_out_by_their_nets(tmp_path):
    """Three scattered starts and three spring starts without one move of the search: only the engine's seating follows."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 3})
    text, refs = F.export(B, cons, starts=[(k, 1.0, 0.0, 1.0) for k in (2, 2, 2, 3, 3, 3)])
    sols, _ = F.solve(text, refs, F.config(cons), str(tmp_path))
    wire = {s["start"]: s["wire_mm"] for s in sols}
    assert all(s["hard"] == 0 for s in sols if s["start"] >= 3)                         # seated: no rule is broken
    assert max(wire[k] for k in (3, 4, 5)) < 0.5 * min(wire[k] for k in (0, 1, 2))
    assert len({tuple(sorted(s["at"].items())) for s in sols if s["start"] >= 3}) == 3   # each start its own layout
    again, _ = F.solve(text, refs, dict(F.config(cons), threads=1), str(tmp_path), tag="again")
    assert again == sols                                                                 # and the same one every time
    held = [r for r in refs if r not in sols[0]["at"]]
    assert held and all(r not in s["at"] for s in sols for r in held)                    # what is held stays where it is


@needs_rust
def test_a_spring_start_turns_a_part_to_face_its_nets(tmp_path):
    """Six resistors between a chip on the left and one on the right, each drawn with its left pad on the net of the right chip.
    The spring start, without one move of the search, turns them: no resistor is left with its pads crossed (the seating that
    follows only moves a part that breaks a rule, so a part that lies free between the chips keeps the turn the spring gave it)."""
    body = quad("U1", 10, 10, [""] * 6 + [f"A{k}" for k in range(6)], locked=True) + quad("U2", 30, 10, [f"B{k}" for k in range(6)] + [""] * 6, locked=True)
    body += "".join(chip(f"R{k + 1}", 5 + 6 * k, 2, f"B{k}", f"A{k}") for k in range(6))
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 40, 20)))
    assert {q["net"][0]: q["x"] for r in ("U1", "U2") for q in B["parts"][r]["pads"] if q["net"]} == {"A": 12.0, "B": 28.0}
    cons = cons_of(fast={"seconds": 0, "threads": 1, "tidy": False}, lock={"refs": ["U1", "U2"]})
    text, refs = F.export(B, cons, starts=[(3, 1.0, 0.0, 1.0)])
    sols, _ = F.solve(text, refs, F.config(cons), str(tmp_path))
    after = F.moved_board(B, F.poses(B, sols[0]["at"]))
    x = [{q["net"][0]: q["x"] for q in after["parts"][f"R{k + 1}"]["pads"]} for k in range(6)]
    assert sols[0]["hard"] == 0 and all(12 < q["A"] <= q["B"] < 28 for q in x), (x, sols[0]["at"])
    assert sum(q["A"] < q["B"] for q in x) >= 3                                         # turned round, not only set upright


@needs_rust
@needs_pcbnew
def test_flipped_parts_are_written_as_the_model_has_them(tmp_path):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    src = str(tmp_path / "even.kicad_pcb")
    shutil.copyfile(g.four_layers(p), src)
    B = RD.load(src)
    cons = cons_of(placement={"side": {"flip_cost": 0.0}})
    N, sols, _r = solved(B, cons, tmp_path, 1)
    mv = F.poses(B, sols[1]["at"])
    assert any(m[3] for m in mv.values())
    F.write(src, str(tmp_path / "out.kicad_pcb"), mv)
    W = RD.load(str(tmp_path / "out.kicad_pcb"))
    for r, q in N["parts"].items():
        w = W["parts"][r]
        assert w["side"] == q["side"], r
        assert all(abs(x["x"] - y["x"]) < 2e-3 and abs(x["y"] - y["y"]) < 2e-3 for x, y in zip(w["pads"], q["pads"])), r


@needs_rust
@needs_pcbnew
def test_both_placements_are_judged_by_the_rules_of_the_source_project(tmp_path, monkeypatch):
    """`place --out` runs before the project file lies beside the output, and pcbnew saves a default one with a flipped part."""
    src = g.four_layers(g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40)))
    pro = str(tmp_path / "rules.kicad_pro")
    with open(pro, "w") as f:
        json.dump({"net_settings": {"classes": [{"name": "Default", "track_width": 0.21, "clearance": 0.17}]}}, f)
    out = str(tmp_path / "elsewhere.kicad_pcb")
    shutil.copyfile(src, out)
    seen, real = [], F.grade
    monkeypatch.setattr(F, "grade", lambda B, c, s=None, quick=False: seen.append((B["track"], B["clearance"])) or real(B, c, s, quick))
    rec = F.stage_step(out, cons_of(placement={"side": {"flip_cost": 0.0}}), project=pro)
    assert rec["status"] == "placed" and rec["flipped"] and set(seen) == {(0.21, 0.17)}


@needs_rust
@needs_pcbnew
def test_a_plan_the_time_limit_ended_is_a_result_that_need_not_repeat(tmp_path, monkeypatch):
    """The plan of the traces and the loop that moves parts out of its jams end on the same time limit as the search.  When that
    limit ends them the engine says so for the start (`stop` of its plan) while no search was cut: another run need not give
    this result, and the record and the line say it as they do for a search that was cut."""
    cons = cons_of(fast={"seconds": 0.5, "plan": True})
    real, late = F.solve, []

    def solve(*a, **k):
        sols, res = real(*a, **k)
        assert all(s["plan"]["stop"] in F.STOPS for s in sols)
        for s in sols[:len(late)]:
            s["plan"]["stop"] = F.STOPS[5]                              # the engine's word for: the time limit of the run struck
        return sols, dict(res, cut=0)
    monkeypatch.setattr(F, "solve", solve)
    for n in (0, 2):
        late[:] = [1] * n
        src = str(tmp_path / f"b{n}.kicad_pcb")
        shutil.copyfile(g.four_layers(g.board(tmp_path, circuit(12), outline=(0, 0, 50, 40), name=f"raw{n}.kicad_pcb")), src)
        rec = F.stage_step(src, cons)
        assert rec["status"] == "placed", rec
        assert rec["repeatable"] is (n == 0) and rec.get("cut_short") == ("the plan of 2 start(s)" if n else None)
        assert ("the time cap cut the plan of 2 start(s) short: this result cannot be repeated" in rec["line"]) is (n == 2)
    assert F.cut_short([{"plan": {"stop": F.STOPS[5]}}, {}], {"cut": 3}) == "3 search(es); the plan of 1 start(s)" and F.cut_short([{}], {}) == ""
