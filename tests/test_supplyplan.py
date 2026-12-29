"""Heavy supplies are solved before any signal is routed: width per branch from its own current, layers in parallel with the vias
that make them share, area from the plane that may give it with the ground left whole, parts to move when a placement cannot
carry the current, and a last resort only when no layout can."""
import filecmp
import json
import math
import re
import os
import shutil
import subprocess

import pytest

import supplyboards as SB
from fluxplace import autoroute as AR, power as PW, supplyplan as SP

pytestmark = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")


BUILD = SP.binary                 # the tests below run with programs built once: this is the function itself


@pytest.fixture(scope="session")
def engine(tmp_path_factory):
    """The planner and the measurement, each built once: {source: program}."""
    cache = str(tmp_path_factory.mktemp("engine"))
    return {src: SP.binary(cache=cache, src=src) for src in (SP.SRC, SP.JUDGE)}


@pytest.fixture(autouse=True)
def _built_once(monkeypatch, engine):
    """The tests' cache is a new folder per test: the programs are built once per session instead."""
    monkeypatch.setattr(SP, "binary", lambda cache=None, src=SP.SRC: engine.get(src) or BUILD(cache=cache, src=src))


def solve(tmp_path, made, **opts):
    """-> (plan, board, constraints) of a generated board."""
    board, c = made[0], made[1]
    txt = str(tmp_path / "in.txt")
    AR.export(board, txt, c)
    return SP.plan(txt, board, c, str(tmp_path), **opts), board, c


def branches(p, net="VP"):
    return [e for e in p["edges"] if e["net"] == net]


def test_each_branch_is_sized_by_its_own_current(tmp_path):
    p, _, _ = solve(tmp_path, SB.tree(tmp_path))
    e = branches(p)
    assert [round(x["amps"], 1) for x in e] == [10.5, 4.5, 1.5]
    assert e[0]["need"] > e[1]["need"] > e[2]["need"] and e[2]["need"] < 0.3 * e[0]["need"]
    assert not p["short"] and all(x["got"] >= x["need"] for x in e)
    assert p["nets"]["VP"]["carried"] == pytest.approx(10.5, abs=0.01)


def test_a_load_without_a_current_is_named_not_guessed(tmp_path):
    p, _, _ = solve(tmp_path, SB.tree(tmp_path, unknown=True))
    assert [n for n, text in p["missing"] if "not declared for U9" in text] == ["VP"]
    assert not p["short"]


def test_a_narrow_channel_is_carried_on_layers_in_parallel_with_their_vias(tmp_path):
    p, _, _ = solve(tmp_path, SB.channel(tmp_path))
    (e,) = branches(p)
    assert e["need"] > 5.0 and e["got"] >= e["need"] and not p["short"]          # one layer of the 5 mm channel is not enough
    assert len(e["layers"].split(",")) >= 3
    assert e["vias"] >= 12.0 / p["nets"]["VP"]["via_limit"]
    assert p["nets"]["VP"]["carried"] == pytest.approx(12.0, abs=0.01)
    d = p["nets"]["VP"]                                     # a via above its own limit is counted, never passed over
    assert (d["via_max"] > d["via_limit"] * 1.001) == bool(d["via_over"]) == (p["via_over"] == ["VP"])


def test_supplies_that_cross_are_both_met(tmp_path):
    p, _, _ = solve(tmp_path, SB.two_supplies(tmp_path))
    assert set(p["nets"]) == {"VP", "VQ"} and not p["short"]


def test_ground_that_gives_area_stays_one_piece(tmp_path):
    p, _, _ = solve(tmp_path, SB.neck(tmp_path))
    assert p["ground"] and all(g["taken_mm2"] > 0 and g["pieces"] == 1 for g in p["ground"])


def test_a_placement_that_cannot_carry_it_names_the_parts_to_move(tmp_path):
    p, _, _ = solve(tmp_path, SB.crowd(tmp_path))
    assert p["short"] == ["VP"] and not p["last_resort"]
    m = {x["ref"]: x for x in p["moves"]}
    assert m["U2"]["dx"] < -5 and m["U2"]["net"] == "VP"
    assert {"J0", "U2"} <= set(m) and m["J0"]["why"] == "stands_in_the_cut"
    assert [(a, b, net) for a, b, net, _, _ in SP.links(p)] == [("U1", "U2", "VP")]


def test_following_the_named_moves_ends_in_a_placement_that_carries_it(tmp_path):
    moved, rounds = {}, 0
    for rounds in range(4):
        d = tmp_path / str(rounds)
        d.mkdir()
        p = solve(d, SB.crowd(d, moved=moved))[0]
        if not p["short"]:
            break
        for m in p["moves"]:
            x, y = moved.get(m["ref"], (0.0, 0.0))
            moved[m["ref"]] = (x + m["dx"], y + m["dy"])
    assert rounds >= 1 and not p["short"] and not p["last_resort"] and not p["moves"]


def test_a_last_resort_only_when_no_layout_carries_it_and_with_numbers(tmp_path):
    p, _, _ = solve(tmp_path, SB.neck(tmp_path))
    assert p["short"] == ["VP"] and not p["moves"]
    r = {x["kind"]: x for x in p["last_resort"]}
    assert set(r) == {"copper", "board", "bar"}
    assert float(r["copper"]["factor"]) >= 63.3 / 20.7 and float(r["board"]["grow_mm"]) > 0
    w, h, t = (float(v) for v in r["bar"]["bar_mm"].split("x"))
    assert h * t >= float(r["bar"]["section_mm2"]) > 0 and len(r["bar"]["at"].split(",")) == 4 and w > 30
    q, _, _ = solve(tmp_path, SB.neck(tmp_path, amps=8.0))
    assert not q["short"] and not q["last_resort"]


def test_the_short_case_is_sized_by_its_time(tmp_path):
    def need(sub, **kw):
        d = tmp_path / sub
        d.mkdir()
        board, c = SB.channel(d, wide=24.0, **kw)[:2]
        c["power"]["VP"].update(kw.get("extra", {}))
        return solve(d, (board, c))[0]
    lasting = branches(need("a", amps=6.0))[0]["need"]
    heavy = branches(need("b", amps=20.0))[0]["need"]
    board, c = SB.channel(tmp_path, amps=6.0, wide=24.0)
    for sub, secs in (("c", 0.1), ("d", 0.0)):
        d = tmp_path / sub
        d.mkdir()
        c["power"]["VP"].update(peak_a=20.0, peak_s=secs)
        p = solve(d, (board, c))[0]
        (e,) = branches(p)
        if secs:
            assert lasting <= e["need"] < 0.6 * heavy and not p["missing"]
            assert p["nets"]["VP"]["peak_a"] == 20.0 and p["nets"]["VP"]["peak_s"] == 0.1
        else:
            assert e["need"] == pytest.approx(heavy, rel=0.01)
            assert [n for n, text in p["missing"] if "no time" in text] == ["VP"]


def test_a_peak_comes_on_top_of_the_rise_of_the_lasting_current(tmp_path):
    """13 A that last and 30 A for 0.1 s on top.  Reckoned here from the two laws alone (IPC-2221 for what lasts, copper that
    keeps all its heat for the peak): at the width and at the via current the plan allows, both rises together use the 10 K
    and no more; at the width of the lasting current alone, which a peak counted from cold copper asked, they pass it."""
    last, top, secs, rise, oz = 13.0, 30.0, 0.1, 10.0, 2.0
    warm = lambda amps, mm2: (amps / (0.024 * (mm2 / 0.0254 ** 2) ** 0.725)) ** (1 / 0.44)                       # noqa: E731
    jump = lambda amps, mm2: 1.41 * 1.72e-5 * (amps ** 2 - (amps * last / top) ** 2) * secs / (3.45e-3 * mm2 ** 2)    # noqa: E731
    both = lambda amps, mm2: warm(amps, mm2) + jump(amps * top / last, mm2)                                      # noqa: E731
    (tmp_path / "cold").mkdir()
    alone = branches(solve(tmp_path / "cold", SB.channel(tmp_path / "cold", amps=last, wide=24.0))[0])[0]["need"]
    board, c = SB.channel(tmp_path, amps=last, wide=24.0)
    c["power"]["VP"].update(peak_a=top, peak_s=secs)
    p, m, tight = laid(tmp_path, (board, c))
    need = branches(p)[0]["need"]
    assert warm(last, alone * oz * 0.035) == pytest.approx(rise, abs=0.1) and both(last, alone * oz * 0.035) > rise + 0.4
    assert rise - 0.2 < both(last, need * oz * 0.035) <= rise + 0.02
    assert tight["need_mm"] == pytest.approx(need, rel=0.01)                 # the judge reckons the same need by its own code
    barrel = math.pi / 4 * ((0.3 + 2 * 0.02) ** 2 - 0.3 ** 2)
    for limit in (p["nets"]["VP"]["via_limit"], m["via_limit"]):
        assert rise - 0.3 < both(limit, barrel) <= rise + 0.05 and limit < 0.75
    assert m["met"] and m["via_over"] == 0 and m["via_max"] <= m["via_limit"]


def test_the_same_board_gives_the_same_plan(tmp_path):
    board, c = SB.two_supplies(tmp_path)
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        solve(tmp_path / sub, (board, c))
    strip = lambda f: [line for line in open(f) if not line.startswith("TIME")]      # noqa: E731
    assert strip(tmp_path / "a" / "supplyplan.out") == strip(tmp_path / "b" / "supplyplan.out")


def test_the_rows_for_the_router_cover_exactly_the_planned_copper(tmp_path):
    p, _, _ = solve(tmp_path, SB.channel(tmp_path))
    h = p["grid"]["cell"]
    cells = sum(x1 - x0 + 1 for _, _, _, x0, x1 in p["rows"])
    r = SP.rects(p)
    assert sum((x1 - x0) * (y1 - y0) for _, _, x0, y0, x1, y1 in r) == pytest.approx(cells * h * h, rel=1e-6)
    rows = SP.router_rows(p)
    assert sum(w.startswith("SRECT ") for w in rows) == len(r) and sum(w.startswith("SVIA ") for w in rows) == len(p["vias"])
    assert sum(w.startswith("SUPPLY ") for w in rows) == len(p["areas"])


def test_nothing_to_plan_without_a_heavy_supply_or_a_compiler(tmp_path, monkeypatch):
    board, c = SB.channel(tmp_path, amps=1.0)[:2]
    assert solve(tmp_path, (board, c))[0] is None
    board, c = SB.channel(tmp_path, amps=12.0)[:2]
    monkeypatch.setattr(SP, "binary", lambda cache=None: None)
    assert SP.plan(str(tmp_path / "in.txt"), board, c, str(tmp_path)) is None


def kicad(path):
    """KiCad's verdict: ({copper rule: count}, open connections by net)."""
    rep = path + ".json"
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-error", "--output", rep, path], check=True, capture_output=True)
    d = json.load(open(rep))
    n = {}
    for v in d["violations"]:
        if v["type"] not in ("lib_footprint_issues", "lib_footprint_mismatch", "silk_overlap", "silk_over_copper", "silk_edge_clearance"):
            n[v["type"]] = n.get(v["type"], 0) + 1
    return n, [u["items"][0]["description"] for u in d.get("unconnected_items", [])]


@needs_cli
@pytest.mark.parametrize("which", ["channel", "tree", "two_supplies"])
def test_the_planned_copper_passes_the_kicad_check_and_joins_every_pad(tmp_path, which):
    p, board, _ = solve(tmp_path, getattr(SB, which)(tmp_path))
    out = str(tmp_path / "laid.kicad_pcb")
    SP.lay(board, p, out)
    faults, open_ = kicad(out)
    assert not faults
    assert not [d for d in open_ if any(f"[{net}]" in d for net in p["nets"])]


def fitted(tmp_path, made, **opts):
    """A generated board planned, laid and measured until the measurement gains nothing more.  -> (plan, log lines)."""
    board, c = made[0], made[1]
    txt, log = str(tmp_path / "in.txt"), []
    AR.export(board, txt, c)
    return SP.fit(txt, board, c, str(tmp_path), str(tmp_path / "fit.kicad_pcb"), log=log.append, **opts), log


def test_the_large_board_is_measured_met_on_every_supply_when_the_parts_stand_together(tmp_path):
    p, log = fitted(tmp_path, SB.big(tmp_path, near=True))
    loaded = {n: d for n, d in p["nets"].items() if d["amps"] > 0}
    assert len(loaded) == 6 and not p["short"] and not p["moves"] and not p["last_resort"]
    assert p["nets"]["VBAT"]["carried"] == pytest.approx(13.0, abs=0.01)
    assert all(g["pieces"] == 1 for g in p["ground"])
    assert [n for n, _ in p["missing"]] == ["VD"]
    assert p["secs"] < 60
    # the measurement on KiCad's fill, not the plan's figures, says met: every set of loads wide enough, every via inside its limit
    assert p["met"] == sorted(loaded) and not p["fail"]
    for net in loaded:
        m = p["measured"][net]
        assert m["carried"] == pytest.approx(loaded[net]["amps"], abs=0.01) and m["via_max"] <= m["via_limit"]
        assert all(s["reached_mm"] >= s["need_mm"] for s in m["sets"])
    feed = SP.tightest(p["measured"]["VBAT"])
    assert feed["need_mm"] > PW.ipc2221_width_mm(13.0, 10, 2.0, True) + 0.3                  # 30 A for 0.1 s on top of 13 A
    assert p["measured"]["VD"]["met"] is False and p["measured"]["VD"]["why"] == "no_load"
    assert all((g["pieces_before"], g["pieces_after"]) == (1, 1) for g in p["ground_measured"])
    # the first plan measured one supply's vias above their limit: it was planned again, and only what changed was measured
    assert p["plans"] == 2 and p["asks"]["tight"].keys() == {"VB"} and not p["asks"]["wider"]
    again = [line for line in log if line.startswith("supplies, plan 2:")]
    assert again and "VB" in again[0] and "VBAT" not in again[0] and "VSW" not in again[0]


def test_vias_that_measure_above_their_limit_are_planned_again_until_they_measure_inside(tmp_path):
    made = SB.ground_in_file(tmp_path, gives=("In4.Cu",), walled=True)
    first, m, _ = laid(tmp_path, made)
    assert not first["short"] and not first["via_over"]                         # by its own figures the first plan is good
    assert m["met"] is False and m["why"] == "vias" and m["via_max"] > 1.1 * m["via_limit"]
    p, _ = fitted(tmp_path, made)
    m = p["measured"]["VP"]
    assert p["plans"] >= 2 and p["met"] == ["VP"] and m["via_max"] <= m["via_limit"] and not p["fail"]
    assert p["asks"]["tight"]["VP"] > 1.1 and p["nets"]["VP"]["vias"] > first["nets"]["VP"]["vias"]
    assert p["nets"]["VP"]["via_limit"] == pytest.approx(first["nets"]["VP"]["via_limit"] / p["asks"]["tight"]["VP"], rel=0.01)


def test_a_width_the_fill_lost_is_asked_for_again_and_what_the_room_does_not_give_is_short(tmp_path):
    p, board, c = solve(tmp_path, SB.two_parts(tmp_path))
    e = branches(p)[0]
    p["measured"] = {"VP": {"met": False, "why": "width", "sets": [{"loads": ["U2"], "need_mm": e["need"], "reached_mm": 0.8 * e["got"]}]}}
    want = SP.asks(p)
    assert want == {"wider": {("VP", "U2"): pytest.approx(1.03 / 0.8, abs=0.001)}, "tight": {}}
    q = SP.plan(str(tmp_path / "in.txt"), board, c, str(tmp_path), asks=want)
    wide = branches(q)[0]
    assert wide["asked"] == pytest.approx(e["need"] * 1.2875, abs=0.02) and wide["got"] >= wide["asked"] - 0.02 and not q["short"]
    assert "of the %.1f mm the measurement asks" % wide["asked"] in "\n".join(SP.report(q))
    # 12 A through a channel of 3.5 mm fits; with 1.6 times the width asked it does not, and the plan says so and what has to move
    made = SB.channel(tmp_path, wide=3.5)
    room, board, c = solve(tmp_path, made)
    tight, _, _ = solve(tmp_path, made, asks={"wider": {("VP", "U2"): 1.6}, "tight": {}})
    assert not room["short"] and not room["moves"] and tight["short"] == ["VP"]
    assert [(m["ref"], m["why"]) for m in tight["moves"]] == [("U2", "nearer_its_source")]              # handed back to the placer
    assert branches(tight)[0]["got"] < branches(tight)[0]["asked"]


def test_a_load_measured_short_alone_asks_the_branch_that_ends_at_it(tmp_path):
    p, _, _ = solve(tmp_path, SB.tree(tmp_path))
    assert [(e["from"], e["to"]) for e in branches(p)][0] == ("U1", "U2")               # U3 and U4 hang behind U2: no branch feeds U2 alone
    p["measured"] = {"VP": {"met": False, "why": "width", "sets": [{"loads": ["U2"], "need_mm": 2.0, "reached_mm": 0.0},
                                                                     {"loads": ["U3"], "need_mm": 2.0, "reached_mm": 2.5}]}}
    assert SP.asks(p) == {"wider": {("VP", "U2"): SP.WIDEST}, "tight": {}}
    p["measured"]["VP"]["sets"][0]["reached_mm"] = 1.6
    assert SP.asks(p)["wider"] == {("VP", "U2"): pytest.approx(1.03 * 2.0 / 1.6, abs=0.001)}


def test_a_branch_the_plan_could_not_lay_is_not_asked_again():
    p = {"edges": [{"net": "VP", "from": "U1", "to": "U2", "got": 0.0}], "asks": {"wider": {}, "tight": {}},
         "measured": {"VP": {"sets": [{"loads": ["U2"], "need_mm": 2.0, "reached_mm": 0.0}]}}}
    assert SP.asks(p) == {"wider": {}, "tight": {}}           # was a division by zero: the run ended without a report


def fills(path):
    """{(net, layer): [filled mm2 of each area]} of a board, as KiCad filled it."""
    import pcbnew
    out = {}
    b = pcbnew.LoadBoard(path)
    for z in b.Zones():
        out.setdefault((z.GetNetname(), b.GetLayerName(z.GetFirstLayer())), []).append(round(z.GetFilledArea() / 1e12, 1))
    return {k: sorted(v) for k, v in out.items()}


@needs_cli
def test_an_area_in_the_hole_of_another_supplys_area_keeps_its_copper(tmp_path):
    board, _ = SB.two_supplies(tmp_path)
    ring = [(5, 5), (55, 5), (55, 36), (5, 36)]                     # written as its outer ring: the hole is not in the outline
    inner, corner = [(20, 15), (30, 15), (30, 25), (20, 25)], [(30, 25), (36, 25), (36, 30), (30, 30)]
    p = {"areas": [("VQ", "In3.Cu", inner), ("VP", "In3.Cu", ring), ("VQ", "In3.Cu", corner), ("VP", "In4.Cu", ring)],
         "vias": [("VQ", 25, 20), ("VQ", 33, 27.5), ("VP", 10, 10)]}
    rank = SP.ranks(p["areas"])
    assert sorted(rank.values()) == [0, 1, 2, 3] and rank[1] < min(rank[0], rank[2])        # no two alike, the enclosed ones last
    out = str(tmp_path / "nested.kicad_pcb")
    SP._put(board, p, out)
    got = fills(out)
    assert got[("VQ", "In3.Cu")] == [pytest.approx(30, abs=0.5), pytest.approx(100, abs=0.5)]
    assert got[("VP", "In3.Cu")] == [pytest.approx(50 * 31 - 10.4 * 10.4 - 6.4 * 5.4, abs=3)]       # clear of the two by its 0.2 mm
    rules, open_ = kicad(out)
    assert not {"zones_intersect", "clearance", "shorting_items"} & set(rules) and not [u for u in open_ if "[VQ]" in u and "Via" in u]


def test_48_a_through_a_neck_cannot_be_met_and_the_result_says_so(tmp_path):
    p, _ = fitted(tmp_path, SB.neck(tmp_path, amps=48.0))
    m, e = p["measured"]["VP"], branches(p)[0]
    assert p["met"] == [] and m["why"] == "width" and p["short"] == ["VP"] and p["plans"] == 1
    assert SP.tightest(m)["reached_mm"] < 0.4 * SP.tightest(m)["need_mm"] and e["got"] < 0.4 * e["need"]
    kinds = {r["kind"]: r for r in p["last_resort"]}
    assert set(kinds) == {"copper", "board", "bar"} and float(kinds["board"]["grow_mm"]) > 5
    text = "\n".join(SP.report(p))
    assert "NOT MET (width)" in text and "plan SHORT" in text and "last resort" in text


def test_only_the_supplies_named_are_measured_and_the_others_keep_their_result(tmp_path):
    p, board, c = solve(tmp_path, SB.two_supplies(tmp_path))
    out = str(tmp_path / "laid.kicad_pcb")
    SP.lay(board, p, out, cons=c)
    whole = {n: dict(d) for n, d in p["measured"].items()}
    p["measured"]["VP"] = {"met": False, "why": "kept", "sets": []}
    one = SP.judge(out, c, str(tmp_path), p, nets=["VQ"])
    assert set(one) == {"VQ"} and one["VQ"] == whole["VQ"]
    assert p["measured"]["VP"]["why"] == "kept" and p["met"] == (["VQ"] if whole["VQ"]["met"] else [])
    with open(tmp_path / "supplymeasure.in") as f:
        assert {line.split()[1] for line in f if line.split()[0] in ("NET", "SRC", "LOAD", "SET", "POLY", "VIA", "PAD")} == {"VQ"}


# ---- "met" is measured on the copper, never read from the plan ----

LAYERS = "LAYER F.Cu 1 0\nLAYER In1.Cu 2 1\nLAYER B.Cu 2 0\n"


def box(x0, y0, x1, y1, turn=0.0, about=(30.0, 30.0)):
    """A rectangle as the rings of a POLY or PAD row, turned by `turn` degrees about a point."""
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    pts = [(about[0] + (x - about[0]) * c - (y - about[1]) * s, about[1] + (x - about[0]) * s + (y - about[1]) * c)
           for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return "4 " + " ".join(f"{x:.4f} {y:.4f}" for x, y in pts)


def measure(tmp_path, engine, body, amps, rule="RULE 10 0.02 1.6", loads=None):
    """The measurement of copper written by hand: one supply V from part A to part B.  -> (its row, its tightest set)."""
    src, dst = tmp_path / "m.in", tmp_path / "m.out"
    src.write_text(f"{rule}\n{LAYERS}NET V {amps}\nSRC V A\n{loads or f'LOAD V B {amps}'}\n{body}")
    subprocess.run([engine[SP.JUDGE], str(src), str(dst)], check=True)
    m = SP._measured(str(dst))["V"]
    return m, SP.tightest(m)


def strip(width, turn, cut=0.0):
    """A strip of 40 mm on the inner layer between two pads, with a gap of `cut` across its middle."""
    a, b = 30 - width / 2, 30 + width / 2
    copper = [box(10, a, 50, b, turn)] if not cut else [box(10, a, 30 - cut / 2, b, turn), box(30 + cut / 2, a, 50, b, turn)]
    return ("".join(f"POLY V In1.Cu {r}\n" for r in copper)
            + f"PAD V A 1 In1.Cu 0 0 0 {box(10, a, 12, b, turn)}\nPAD V B 1 In1.Cu 0 0 0 {box(48, a, 50, b, turn)}\n")


@pytest.mark.parametrize("turn", [0, 13, 26.565, 45, 77])
def test_a_strip_is_never_measured_wider_than_it_is(tmp_path, engine, turn):
    for width in (1.0, 3.0, 10.0):
        m, t = measure(tmp_path, engine, strip(width, turn), 12.0)
        assert 0.84 * width <= t["reached_mm"] <= width and not m["met"] and m["why"] == "width"       # 12 A needs 12.03 mm
    m, t = measure(tmp_path, engine, strip(13.0, turn), 12.0)
    assert m["met"] and t["need_mm"] == pytest.approx(12.03, abs=0.01) and t["need_mm"] <= t["reached_mm"] <= 13.0


@pytest.mark.parametrize("turn", [0, 13, 26.565, 45, 77])
def test_a_gap_narrower_than_a_cell_is_not_bridged(tmp_path, engine, turn):
    m, t = measure(tmp_path, engine, strip(13.0, turn, cut=0.06), 12.0)
    assert not m["met"] and t["carried"] == 0 and t["reached_mm"] == 0


def test_a_supply_too_large_for_cells_that_see_its_gaps_gets_no_verdict(tmp_path, engine):
    body = f"POLY V In1.Cu {box(0, 0, 400, 400)}\nPAD V A 1 In1.Cu 0 0 0 {box(0, 0, 2, 400)}\nPAD V B 1 In1.Cu 0 0 0 {box(398, 0, 400, 400)}\n"
    m, _ = measure(tmp_path, engine, body, 12.0)
    assert not m["met"] and m["why"] == "too_large_to_measure"


def fork(branch):
    """A source, a trunk of 20 mm and two loads behind it on 2 oz inside: B behind a branch `branch` mm wide, C behind one of 9 mm."""
    copper = [box(10, 20, 30, 40), box(29, 20, 50, 20 + branch), box(29, 31, 50, 40)]
    pads = [("A", box(10, 20, 12, 40)), ("B", box(48, 20, 50, 20 + branch)), ("C", box(48, 31, 50, 40))]
    return "".join(f"POLY V In1.Cu {r}\n" for r in copper) + "".join(f"PAD V {p} 1 In1.Cu 0 0 0 {r}\n" for p, r in pads)


def test_the_whole_peak_is_counted_on_the_way_to_one_load_unless_it_declares_its_own(tmp_path, engine):
    """12 A that last, 6 A to each of two loads, and 30 A for 0.1 s: the fault that draws the peak can sit at one load.  The peak
    was shared out by the lasting currents (15 A to each), and a branch of 5.5 mm passed that the whole peak heats beyond the rise.
    The need is reckoned here from the two laws alone, as in the test of the peak."""
    rise, oz, secs = 10.0, 2.0, 0.1
    warm = lambda amps, mm2: (amps / (0.024 * (mm2 / 0.0254 ** 2) ** 0.725)) ** (1 / 0.44)                       # noqa: E731
    both = lambda top, mm: warm(6.0, mm * oz * 0.035) + 1.41 * 1.72e-5 * (top ** 2 - 36.0) * secs / (3.45e-3 * (mm * oz * 0.035) ** 2)   # noqa: E731
    alone = lambda m: next(d for d in m["sets"] if d["loads"] == ["B"])                                          # noqa: E731
    ask = lambda loads: measure(tmp_path, engine, "PEAK V 30 0.1\n" + fork(5.5), 12.0, loads=loads)[0]             # noqa: E731
    m = ask("LOAD V B 6\nLOAD V C 6")
    b = alone(m)
    assert rise - 0.2 < both(30.0, b["need_mm"]) <= rise + 0.02 and both(30.0, 5.5) > rise + 1.0 > both(15.0, 5.5) + 1.0
    assert b["reached_mm"] <= 5.5 < b["need_mm"] and not b["met"] and (m["met"], m["why"]) == (False, "width")
    assert b["amps"] == 6.0 and next(d for d in m["sets"] if d["loads"] == ["C"])["met"]          # 9 mm carry the whole peak
    own = ask("LOAD V B 6 15\nLOAD V C 6")
    assert rise - 0.2 < both(15.0, alone(own)["need_mm"]) <= rise + 0.02 and alone(own)["met"] and own["met"]
    assert next(d for d in own["sets"] if sorted(d["loads"]) == ["B", "C"])["need_mm"] == next(d for d in m["sets"] if sorted(d["loads"]) == ["B", "C"])["need_mm"]


def test_every_width_is_told_with_the_rise_it_takes(tmp_path, engine):
    """A width alone says little: beside the need stands the rise it is sized for, beside the width reached the rise that width
    takes, in the plan and in the measurement.  Reckoned here from the two laws, lasting and peak."""
    oz = 2.0
    warm = lambda amps, mm: (amps / (0.024 * (mm * oz * 0.035 / 0.0254 ** 2) ** 0.725)) ** (1 / 0.44)                # noqa: E731
    jump = lambda top, last, mm: 1.41 * 1.72e-5 * (top ** 2 - last ** 2) * 0.1 / (3.45e-3 * (mm * oz * 0.035) ** 2)   # noqa: E731
    for width in (6.0, 13.0):
        m, t = measure(tmp_path, engine, strip(width, 0), 12.0)
        assert m["rule_c"] == 10.0 and t["rise_c"] == pytest.approx(warm(12.0, t["reached_mm"]), abs=0.1 + 0.02 * t["rise_c"])
        assert (t["rise_c"] <= 10.0) == m["met"]
    m, _ = measure(tmp_path, engine, "PEAK V 30 0.1\n" + fork(5.5), 12.0, loads="LOAD V B 6\nLOAD V C 6")
    b = next(d for d in m["sets"] if d["loads"] == ["B"])
    assert b["rise_c"] == pytest.approx(warm(6.0, b["reached_mm"]) + jump(30.0, 6.0, b["reached_mm"]), abs=0.15) and b["rise_c"] > 10.0
    p, m, _ = laid(tmp_path, SB.two_parts(tmp_path))
    e = branches(p)[0]
    assert p["nets"]["VP"]["rise_c"] == 10.0 and e["rise"] == pytest.approx(warm(e["amps"], e["got"]), abs=0.1) and e["rise"] <= 10.0
    said = SP.report(p)
    assert any(f"needs {e['need']:.1f} mm for 10 K, plan reaches {e['got']:.1f} mm ({e['rise']:.1f} K) on" in line for line in said), said
    assert " mm for 10 K, " in SP.verdicts(p)["VP"] and " K) at " in SP.verdicts(p)["VP"]


def test_a_load_names_its_own_peak_in_its_row_of_the_constraints(tmp_path):
    board, c = SB.tree(tmp_path)
    c["power"]["VP"].update(peak_a=25, peak_s=0.1)
    first = c["dcdrop"][0]
    assert not [r for r in SP.terminals(board, c) if r.startswith("LOAD") and len(r.split()) > 4]
    first["peak_a"] = 9.0
    rows = [r.split() for r in SP.terminals(board, c) if r.startswith("LOAD")]
    assert [r[4:] for r in rows if r[2] == first["to"]] == [["9.0000"]] and all(len(r) == 4 for r in rows if r[2] != first["to"])


def test_the_plan_sizes_a_branch_for_the_peak_its_own_loads_declare(tmp_path):
    """Three loads in a row, 10.5 A that last and 25 A for 0.1 s.  The measurement counts the whole peak on the way to a load
    unless every load behind declares its own; the plan took the whole peak for every branch all the same and asked the last
    branch of 1.5 A for the copper of 25 A, which no load there can draw.  The widths are reckoned here from the two laws."""
    rise, oz, secs = 10.0, 2.0, 0.1
    warm = lambda amps, mm: (amps / (0.024 * (mm * oz * 0.035 / 0.0254 ** 2) ** 0.725)) ** (1 / 0.44)                 # noqa: E731
    jump = lambda top, last, mm: 1.41 * 1.72e-5 * (top ** 2 - last ** 2) * secs / (3.45e-3 * (mm * oz * 0.035) ** 2)   # noqa: E731

    def width(last, top):
        lo, hi = 0.01, 200.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (lo, mid) if warm(last, mid) + jump(max(top, last), last, mid) <= rise else (mid, hi)
        return hi

    def needs(name, own):
        (tmp_path / name).mkdir()
        board, c = SB.tree(tmp_path / name)
        c["power"]["VP"].update(peak_a=25, peak_s=secs)
        for row, a in zip(c["dcdrop"], own):
            if a:
                row["peak_a"] = a
        return [e["need"] for e in branches(solve(tmp_path / name, (board, c))[0])]

    whole = [width(a, 25) for a in (10.5, 4.5, 1.5)]
    assert needs("none", (0, 0, 0)) == pytest.approx(whole, abs=0.03) and whole[2] > 3 * width(1.5, 2)
    assert needs("first", (12, 0, 0)) == pytest.approx(whole, abs=0.03)                 # one load behind every branch declares none
    assert needs("last", (0, 0, 2)) == pytest.approx(whole[:2] + [width(1.5, 2)], abs=0.03)
    assert needs("all", (12, 5, 2)) == pytest.approx([width(10.5, 19), width(4.5, 7), width(1.5, 2)], abs=0.03)
    assert needs("above", (20, 9, 2)) == pytest.approx([width(10.5, 25), width(4.5, 11), width(1.5, 2)], abs=0.03)   # never above the supply's


def test_the_engines_are_built_by_the_builder_all_engines_share_where_the_tree_has_one(tmp_path, monkeypatch):
    """One builder knows the compiler, the processor and two builds at once; the planner kept a copy of its own that knew less."""
    import sys
    import types
    import fluxplace
    asked = []
    core = types.ModuleType("fluxplace.nativecore")
    core.build = lambda name, root, extra=(), cache=None: asked.append((name, root, cache)) or f"{cache}/{name}-shared"
    monkeypatch.setitem(sys.modules, "fluxplace.nativecore", core)
    monkeypatch.setattr(fluxplace, "nativecore", core, raising=False)
    assert [BUILD(cache="c", src=s) for s in (SP.SRC, SP.JUDGE)] == ["c/supplyplan-shared", "c/supplymeasure-shared"]
    assert asked == [("supplyplan", SP.SRC, "c"), ("supplymeasure", SP.JUDGE, "c")]
    monkeypatch.setitem(sys.modules, "fluxplace.nativecore", None)                                  # a tree without it: built here
    monkeypatch.delattr(fluxplace, "nativecore")
    own = BUILD(cache=str(tmp_path))
    assert own and os.path.dirname(own) == str(tmp_path) and os.path.basename(own).startswith("supplyplan-") and os.access(own, os.X_OK)


@pytest.mark.skipif(not hasattr(AR, "words"), reason="a router without a table of net words")
def test_a_supply_with_a_blank_in_its_name_is_planned_as_itself_beside_a_net_with_the_line(tmp_path):
    """"V P" carries 12 A; "V_P" is a small net of two resistors.  The router reads the first as `V_P~`, since `V_P` is taken.
    The plan spelt every blank as a line, so its rows named the small net: the 12 A were planned on the copper of the wrong one."""
    import pcbnew
    import pcbgen as PG
    body = SB.power("U1", 10, 15, "V P") + SB.power("U2", 50, 15, "V P") + PG.two("R1", 30, 4, "V_P", "GND") + PG.two("R2", 34, 4, "V_P", "GND")
    board, c = SB.make(tmp_path, body, (60, 30)), SB.cons({"V P": ("U1", {"U2": 12.0})})
    assert SP.net_words(["V P", "V_P", "GND"]) == AR.words(["V P", "V_P", "GND"]) == {"V P": "V_P~", "V_P": "V_P", "GND": "GND"}
    assert [r.split()[:3] for r in SP.terminals(board, c)] == [["SRC", "V_P~", "U1"], ["LOAD", "V_P~", "U2"]]
    p, _, _ = solve(tmp_path, (board, c))
    SP.lay(board, p, str(tmp_path / "laid.kicad_pcb"), cons=c)
    assert list(p["nets"]) == ["V_P~"] and {net for net, _, _ in p["areas"]} == {"V_P~"} and p["measured"]["V_P~"]["met"]
    zones = {z.GetNetname() for z in pcbnew.LoadBoard(str(tmp_path / "laid.kicad_pcb")).Zones() if not z.GetIsRuleArea()}
    assert "V P" in zones and "V_P" not in zones


def plates(amps):
    """A pad on the front and one on the back, joined by four barrels: each lies between the same two potentials."""
    vias = "".join(f"VIA V {x} {y} 0.6 0.3 F.Cu B.Cu\n" for x in (12, 18) for y in (12, 18))
    return f"PAD V A 1 F.Cu 0 15 15 {box(10, 10, 20, 20)}\nPAD V B 1 B.Cu 0 15 15 {box(10, 10, 20, 20)}\n" + vias, amps


def test_equal_barrels_share_alike_and_carry_no_more_than_their_limit(tmp_path, engine):
    m, t = measure(tmp_path, engine, *plates(3.0))
    assert m["via_limit"] == pytest.approx(0.80, abs=0.005) and m["via_max"] == pytest.approx(0.75, rel=0.01) and m["met"]
    m, t = measure(tmp_path, engine, *plates(3.4))
    assert not m["met"] and t["carried"] == pytest.approx(4 * m["via_limit"], rel=0.01) and t["cut_vias"] == 4


def ladder(amps, width):
    """Two barrels 10 mm apart along a strip: 1 oz from the source to both, 2 oz from both to the load."""
    y = 10 + width
    return (f"POLY V F.Cu {box(10, 10, 40, y)}\nPOLY V B.Cu {box(20, 10, 60, y)}\nPAD V A 1 F.Cu 0 0 0 {box(10, 10, 12, y)}\n"
            f"PAD V B 1 B.Cu 0 0 0 {box(58, 10, 60, y)}\nVIA V 25 {10 + width / 2} 0.6 0.3 F.Cu B.Cu\nVIA V 35 {10 + width / 2} 0.6 0.3 F.Cu B.Cu\n"), amps


@pytest.mark.parametrize("width", [1.0, 2.0])
def test_barrels_share_by_the_resistance_of_their_ways(tmp_path, engine, width):
    """Worked by hand: the first barrel's way has 10 mm of 2 oz after it, the second's 10 mm of 1 oz before it."""
    rho, plating, board = 1.72e-5, 0.02, 1.6
    barrel = rho * board / (math.pi / 4 * ((0.3 + 2 * plating) ** 2 - 0.3 ** 2))
    thin, thick = rho * 10 / (0.035 * width), rho * 10 / (0.070 * width)
    first = (barrel + thin) / (2 * barrel + thin + thick)
    m, _ = measure(tmp_path, engine, *ladder(1.0, width))
    assert first > 0.59 and m["via_max"] == pytest.approx(first, rel=0.02) and m["met"]


def test_a_barrel_above_its_limit_is_not_met_though_the_width_is_there(tmp_path, engine):
    m, t = measure(tmp_path, engine, *ladder(1.5, 2.0))
    assert t["met"] and t["carried"] == pytest.approx(1.5)                       # two barrels could carry 1.6 A between them
    assert not m["met"] and m["why"] == "vias" and m["via_over"] == 1 and m["via_max"] > m["via_limit"]


def test_the_measurement_gives_the_same_rows_every_time(tmp_path, engine):
    rows = []
    for _ in range(2):
        measure(tmp_path, engine, *ladder(1.5, 2.0))
        rows.append([r for r in (tmp_path / "m.out").read_text().splitlines() if not r.startswith("TIME")])
    assert rows[0] == rows[1] and len(rows[0]) == 2


def traced(tmp_path, engine, body, loads, amps):
    """The measurement of one supply V with its trace.  -> (its row, seconds of its questions, seconds of the run, rounds)"""
    src, dst = tmp_path / "t.in", tmp_path / "t.out"
    src.write_text(f"RULE 10 0.02 1.6\n{LAYERS}NET V {amps}\nSRC V A\n{loads}\n{body}")
    done = subprocess.run([engine[SP.JUDGE], str(src), str(dst)], check=True, capture_output=True, text=True,
                          env={**os.environ, "SUPPLYMEASURE_TRACE": "1"})
    asked, run = (float(SP._fields(r.split()[1:])["secs"]) for r in dst.read_text().splitlines() if r.startswith("TIME"))
    rounds = [int(w[1]) for w in (line.split() for line in done.stderr.splitlines()) if w and w[0] == "potentials:"]
    return SP._measured(str(dst))["V"], asked, run, rounds


def test_the_sets_of_one_supply_are_asked_side_by_side(tmp_path, engine):
    """One sheet, three loads: seven sets.  They were asked one after the other, so the supply with the most copper set the
    time of the whole measurement however many threads stood idle."""
    pads = "".join(f"PAD V {p} 1 In1.Cu 0 0 0 {box(38, y, 40, y + 4)}\n" for p, y in (("B", 11), ("C", 23), ("D", 35)))
    sheet = f"POLY V In1.Cu {box(10, 10, 40, 40)}\nPAD V A 1 In1.Cu 0 0 0 {box(10, 10, 12, 40)}\n" + pads
    m, asked, run, _ = traced(tmp_path, engine, sheet, "LOAD V B 1\nLOAD V C 1\nLOAD V D 1", 3)
    assert m["met"] and len(m["sets"]) == 7 and all(t["met"] for t in m["sets"])
    assert asked > 1.5 * run                                                     # one after the other: the same time


def test_the_currents_of_the_barrels_are_found_in_a_fraction_of_the_rounds(tmp_path, engine):
    """Two sheets of 12 mm joined by nine barrels, fed at one corner and loaded at the other: 27 466 points.  Scaled by the
    diagonal alone the search took 668 rounds, each a pass over all the copper; with a sweep down and up it takes 136."""
    vias = "".join(f"VIA V {x} {y} 0.6 0.3 F.Cu B.Cu\n" for x in (12, 16, 20) for y in (12, 16, 20))
    sheets = (f"POLY V F.Cu {box(10, 10, 22, 22)}\nPOLY V B.Cu {box(10, 10, 22, 22)}\n"
              f"PAD V A 1 F.Cu 0 0 0 {box(10, 10, 12, 12)}\nPAD V B 1 B.Cu 0 0 0 {box(20, 20, 22, 22)}\n" + vias)
    m, _, _, rounds = traced(tmp_path, engine, sheets, "LOAD V B 6", 6)
    assert len(rounds) == 1 and rounds[0] < 250
    assert m["why"] == "vias" and m["via_over"] == 2 and m["via_max"] == pytest.approx(1.461, abs=0.002)   # as before


def laid(tmp_path, made, **opts):
    """A generated board planned, laid, filled and measured.  -> (plan, the measurement of VP, its tightest set)."""
    p, board, c = solve(tmp_path, made, **opts)
    SP.lay(board, p, str(tmp_path / "laid.kicad_pcb"), cons=c)
    m = p["measured"]["VP"]
    return p, m, SP.tightest(m)


def test_a_plan_is_not_met_before_its_copper_is_measured(tmp_path):
    p, board, c = solve(tmp_path, SB.channel(tmp_path))
    assert not p["short"] and p["met"] == [] and p["measured"] is None
    assert [r for r in SP.report(p) if "measured on the copper" in r] == ["  measured on the copper: NOT MEASURED (planned only)"]
    SP.lay(board, p, str(tmp_path / "laid.kicad_pcb"))                           # laid without the constraints: still not measured
    assert p["met"] == [] and p["measured"] is None


@pytest.mark.parametrize("which", ["channel", "tree", "two_supplies"])
def test_what_the_plan_carries_is_met_on_the_filled_copper(tmp_path, which):
    p, m, t = laid(tmp_path, getattr(SB, which)(tmp_path))
    assert not p["short"] and p["met"] == sorted(p["nets"])
    assert m["why"] == "ok" and t["reached_mm"] >= t["need_mm"] and m["via_max"] <= m["via_limit"] and not m["via_over"]
    assert any(r.startswith("  measured on the copper: met: ") for r in SP.report(p))


def test_a_wall_that_forbids_only_areas_is_not_met(tmp_path):
    p, m, t = laid(tmp_path, SB.area_wall(tmp_path))
    assert not p["short"]                                                        # the plan's own figures see no wall
    assert p["met"] == [] and m["why"] == "width" and t["carried"] == 0 and t["reached_mm"] == 0


def test_the_opening_of_a_wall_is_measured_as_wide_as_it_is(tmp_path):
    p, m, t = laid(tmp_path, SB.area_wall(tmp_path, open_mm=3.0))
    x, y = (float(v) for v in t["at"].split(","))
    assert p["met"] == [] and t["need_mm"] == pytest.approx(12.03, abs=0.01) and 2.4 <= t["reached_mm"] <= 3.0
    assert 28.5 <= x <= 31.5 and 13.0 <= y <= 17.0
    assert "NOT MET (width): U2 12.0 A needs 12.0 mm for 10 K, " in "\n".join(SP.report(p))


def test_thermal_spokes_are_measured_as_the_copper_they_are(tmp_path):
    p, m, t = laid(tmp_path, SB.spokes(tmp_path))
    assert not p["short"] and p["met"] == []
    assert 0 < t["carried"] <= 12.0 * 4 * 0.25 / 9.25                            # four spokes of 0.25 mm on 1 oz outside; 12 A needs 9.25 mm there


def test_a_tiny_source_pad_passes_no_more_than_its_rim(tmp_path):
    p, m, t = laid(tmp_path, SB.small_source(tmp_path))
    x, y = (float(v) for v in t["at"].split(","))
    assert p["met"] == [] and 0 < t["carried"] <= 12.0 * 4 * 0.5 / 9.25 and abs(x - 10) < 1 and abs(y - 15) < 1


def test_a_part_is_no_way_through_for_the_current(tmp_path):
    p, m, _ = laid(tmp_path, SB.through_part(tmp_path))
    by = {"+".join(s["loads"]): s for s in m["sets"]}
    assert by["U2"]["met"] and by["U3"]["carried"] == 0 and by["U3"]["reached_mm"] == 0 and not m["met"] and p["met"] == []


def test_two_pads_close_together_with_a_wall_between_are_not_met(tmp_path):
    p, m, t = laid(tmp_path, SB.close_pads(tmp_path))
    assert p["met"] == [] and t["reached_mm"] < 0.5 * t["need_mm"]


def test_a_copper_weight_that_is_not_declared_is_not_met(tmp_path):
    p, board, c = solve(tmp_path, SB.channel(tmp_path))
    out = str(tmp_path / "laid.kicad_pcb")
    SP.lay(board, p, out)
    blank = json.loads(json.dumps(c))
    next(r for r in blank["stackup"]["layers"] if r.get("name") == "In3.Cu").pop("weight_oz")
    m = SP.judge(out, blank, str(tmp_path), p)
    assert p["met"] == [] and m["VP"]["why"] == "copper_weight_unknown:In3.Cu"
    assert "NOT MET (copper weight unknown:In3.Cu)" in "\n".join(SP.report(p))


def test_a_copper_weight_needs_no_type_and_one_that_is_not_used_is_named(tmp_path):
    """The plan and the judge read a stackup row with a weight and no type alike, as copper; a weight on a row of another type is named."""
    board, c = SB.channel(tmp_path)
    for r in c["stackup"]["layers"]:
        r.pop("type")
    rows, blank, _ = SP.judge_rows(board, c)
    assert blank == {} and any(r.startswith("LAYER ") for r in rows)
    names = [r["name"] for r in c["stackup"]["layers"]]
    assert SP.weights(c, names)[1] == []
    c["stackup"]["layers"][2]["type"] = "core"
    notes = SP.weights(c, names)[1]
    assert any(f"of {names[2]} in [[stackup.layers]] is not used" in n and "core" in n for n in notes), notes
    assert SP.judge_rows(board, c)[1] == {"VP": f"copper_weight_unknown:{names[2]}"}


# ---- the ground and the pairs, counted on KiCad's own fill ----

def strip_on(p, layer, x0, x1, net="VP"):
    """The plan with one more area of the supply: a strip from one long edge to the other."""
    more = dict(p, areas=p["areas"] + [(net, layer, [(x0, 0.6), (x1, 0.6), (x1, 29.4), (x0, 29.4)])])
    return more


def test_ground_that_pins_would_cut_off_gives_no_area(tmp_path):
    board, c = SB.across_pins(tmp_path)
    p, _, _ = laid(tmp_path, (board, c))
    out = str(tmp_path / "laid.kicad_pcb")
    assert p["roles"]["In1.Cu"] == "G" and p["roles"]["In6.Cu"] == "R"
    assert SP.ground(out, ["In1.Cu", "In6.Cu"])["In6.Cu"]["pieces"] == SP.ground(board, ["In6.Cu"])["In6.Cu"]["pieces"] == 1
    assert p["fail"] == [] and [g["pieces_after"] for g in p["ground_measured"]] == [1, 1]


def test_an_area_across_a_ground_plane_is_a_fail_of_the_plan(tmp_path):
    board, c = SB.across_pins(tmp_path)
    p, _, _ = solve(tmp_path, (board, c))
    for layer, kinds in (("In6.Cu", ["ground_cut"]), ("In1.Cu", ["ground_cut", "ground_taken"])):       # In6 may give area, never be cut
        cut = strip_on(p, layer, 27.0, 33.0)
        SP.lay(board, cut, str(tmp_path / "cut.kicad_pcb"), cons=c)
        assert [f["kind"] for f in cut["fail"] if f["layer"] == layer] == kinds
        row = next(g for g in cut["ground_measured"] if g["layer"] == layer)
        assert (row["pieces_before"], row["pieces_after"]) == (1, 2) and row["mm2_after"] < row["mm2_before"] - 150
        assert any(r.startswith("FAIL ground cut: ground on " + layer + " is in 2 pieces") for r in SP.report(cut))


def kicad_pieces(board, layer, net="GND"):
    """Counted here and not by the code under test: the pieces of the ground areas of the file as KiCad fills them, none dropped."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    zones = [z for z in b.Zones() if z.GetNetname() == net and z.IsOnLayer(b.GetLayerID(layer))]
    for z in zones:
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_NEVER)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    return sum(z.GetFilledPolysList(b.GetLayerID(layer)).OutlineCount() for z in zones)


def frame_on(p, layer, at, hole, via=False, net="VP"):
    """The plan with four more strips of the supply that close a square of ground of side `hole` in; `via`: a ground via in it."""
    (x, y), h, w = at, hole / 2, hole / 2 + 1.5
    strips = [(x - w, y - w, x + w, y - h), (x - w, y + h, x + w, y + w), (x - w, y - w, x - h, y + w), (x + h, y - w, x + w, y + w)]
    areas = [(net, layer, [(a, b), (c, b), (c, d), (a, d)]) for a, b, c, d in strips]
    return dict(p, areas=p["areas"] + areas, vias=p["vias"] + ([("GND", x, y)] if via else []))


def test_ground_between_the_vias_of_a_field_is_not_left_hanging(tmp_path):
    """Four vias round a free place of the via grid leave a spot of ground of 0.16 mm2 that KiCad fills and nothing holds."""
    made = SB.neck(tmp_path, ground=("In1.Cu", "In6.Cu"))
    p, _, _ = laid(tmp_path, made)
    out = str(tmp_path / "laid.kicad_pcb")
    assert len(p["vias"]) > 100 and [kicad_pieces(made[0], n) for n in ("In1.Cu", "In6.Cu")] == [1, 1]
    assert [kicad_pieces(out, n) for n in ("In1.Cu", "In6.Cu")] == [1, 1]
    assert [(g["pieces_after"], g["loose_after"]) for g in p["ground_measured"]] == [(1, 0), (1, 0)] and p["fail"] == []


@pytest.mark.parametrize("apart", [0.3, 0.4, 0.5])
def test_a_supply_in_a_class_with_a_wide_clearance_leaves_no_ground_closed_in_between_its_vias(tmp_path, apart):
    """The fill keeps the larger clearance of the two classes round a via, not the least gap of the board: with 0.4 mm three
    vias close a piece of ground in that 0.2 mm would leave joined to the plane."""
    made = SB.neck(tmp_path, ground=("In1.Cu", "In6.Cu"), apart={"VP": apart})
    p, _, _ = laid(tmp_path, made)
    out = str(tmp_path / "laid.kicad_pcb")
    assert len(p["vias"]) > 50 and [kicad_pieces(made[0], n) for n in ("In1.Cu", "In6.Cu")] == [1, 1]
    assert [kicad_pieces(out, n) for n in ("In1.Cu", "In6.Cu")] == [1, 1]
    assert [(g["pieces_after"], g["loose_after"]) for g in p["ground_measured"]] == [(1, 0), (1, 0)] and p["fail"] == []


@pytest.mark.parametrize("layer, hole, via, kinds, after", [("In6.Cu", 2.0, False, ["ground_cut"], (2, 1)), ("In6.Cu", 2.0, True, [], (2, 0)),
                                                             ("In1.Cu", 2.0, True, ["ground_cut", "ground_taken"], (2, 0))])
def test_a_piece_of_ground_fails_unless_a_via_holds_it_on_a_plane_that_gives(tmp_path, layer, hole, via, kinds, after):
    board, c = SB.across_pins(tmp_path)
    p, _, _ = solve(tmp_path, (board, c))
    cut = frame_on(p, layer, (42.0, 6.0), hole, via)
    SP.lay(board, cut, str(tmp_path / "cut.kicad_pcb"), cons=c)
    assert kicad_pieces(str(tmp_path / "cut.kicad_pcb"), layer) == 2
    row = next(g for g in cut["ground_measured"] if g["layer"] == layer)
    assert [f["kind"] for f in cut["fail"] if f["layer"] == layer] == kinds and (row["pieces_after"], row["loose_after"]) == after
    if not via:
        assert 2.0 < row["parts_after"][1] < 3.0 and re.search(r"is in 2 pieces \(16\d\d, 2\.\d\d mm2\), 1 before; 1 hang on no via \(2\.\d\d mm2 at 42\.0, 6\.0\), 0 before", cut["fail"][0]["text"])
    said = [r for r in SP.report(cut) if r.startswith("ground " + layer)][0]
    assert ("1 cut off and held by a via or a pad, 0 hanging on nothing" if via else "0 cut off and held by a via or a pad, 1 hanging on nothing") in said


@pytest.mark.parametrize("layer, keep, fails", [("In6.Cu", False, 0), ("In1.Cu", False, 0), ("In6.Cu", True, 1)])
def test_a_crumb_of_ground_the_fill_drops_is_said_and_fails_nothing(tmp_path, layer, keep, fails):
    """A loose piece under CRUMB_MM2 is no copper of the finished board: KiCad takes it away when it fills.  Where the area of
    the file keeps its islands it stays there, and stays a FAIL."""
    board, c = SB.across_pins(tmp_path)
    if keep:
        text = open(board).read()
        assert "(fill yes" in text
        open(board, "w").write(text.replace("(fill yes", "(fill yes (island_removal_mode 1)"))
    p, _, _ = solve(tmp_path, (board, c))
    cut = frame_on(p, layer, (42.0, 6.0), 1.0)
    out = str(tmp_path / "cut.kicad_pcb")
    SP.lay(board, cut, out, cons=c)
    assert kicad_pieces(out, layer) == 2                                                       # counted with every piece kept
    row = next(g for g in cut["ground_measured"] if g["layer"] == layer)
    assert [f["kind"] for f in cut["fail"] if f["layer"] == layer].count("ground_cut") == fails
    said = [r for r in SP.report(cut) if r.startswith("ground " + layer)][0]
    if keep:
        assert (row["pieces_after"], row["loose_after"], row["dropped"]) == (2, 1, [])
    else:
        assert (row["pieces_after"], row["loose_after"], [d["mm2"] for d in row["dropped"]]) == (1, 0, [pytest.approx(0.34, abs=0.02)])
        assert "1 loose piece(s) under 2 mm2 dropped by the fill (0.34 mm2 at 42.0, 6.0)" in said


def test_a_branch_the_plane_cannot_give_to_reaches_what_the_other_layers_carry(tmp_path):
    """Across the column of pins the supply would cut the plane that gives in two: the branch is planned as if that plane
    were not named, and the width it is said to reach is the width of that plan."""
    board, c = SB.across_pins(tmp_path)
    p, _, _ = solve(tmp_path, (board, c))
    plain = json.loads(json.dumps(c))
    plain["flow"]["autoroute"]["ground_gives"] = []
    (tmp_path / "plain").mkdir()
    q, _, _ = solve(tmp_path / "plain", (board, plain))
    e, f = branches(p)[0], branches(q)[0]
    assert p["roles"]["In6.Cu"] == "R" and q["roles"]["In6.Cu"] == "G" and "In6.Cu" not in e["layers"]
    assert (e["got"], e["vias"], e["short"]) == (f["got"], f["vias"], f["short"])


def test_ground_the_supply_closes_off_beside_the_edge_is_joined_by_a_via(tmp_path):
    """The supply may not take ground within the edge strip: what its area closes off there stays ground and gets a via."""
    made = SB.edge_pocket(tmp_path)
    p, _, _ = laid(tmp_path, made)
    out = str(tmp_path / "laid.kicad_pcb")
    held = [v for v in p["vias"] if v[0] == "GND"]
    assert len(held) == 1 and 24.5 < held[0][1] < 35.5 and held[0][2] < 5.0
    assert (kicad_pieces(made[0], "In6.Cu"), kicad_pieces(out, "In6.Cu")) == (1, 2)
    row = next(g for g in p["ground_measured"] if g["layer"] == "In6.Cu")
    assert (row["pieces_after"], row["loose_after"]) == (2, 0) and p["fail"] == []
    assert next(g for g in p["ground"] if g["layer"] == "In6.Cu")["loose"] == 0


@pytest.mark.parametrize("gives, walled, takes", [((), True, False), (("In4.Cu",), True, True), (("In4.Cu",), False, False)])
def test_a_ground_plane_of_the_board_file_gives_area_only_when_it_is_named(tmp_path, gives, walled, takes):
    """Ground on In3 and In4, the supply's own plane on In1.  Behind a wall that only the ground planes pass, the supply gets
    across on the plane the constraints name and stays short without a name; with no wall the named plane is left alone."""
    p, _, _ = laid(tmp_path, SB.ground_in_file(tmp_path, gives, walled))
    assert [p["roles"][n] for n in ("In1.Cu", "In3.Cu", "In4.Cu")] == ["P", "G", "R" if gives else "G"]
    on = {layer for _, layer, _ in p["areas"]}
    assert "In3.Cu" not in on and ("In4.Cu" in on) == takes and p["fail"] == []
    assert (p["short"] == ["VP"]) == (walled and not gives)
    lost = {g["layer"]: g["mm2_before"] - g["mm2_after"] for g in p["ground_measured"]}
    vias = len(p["vias"]) * 1.2                           # what the holes for the supply's vias take, at most
    assert lost["In3.Cu"] <= vias and (lost["In4.Cu"] > 400 if takes else lost["In4.Cu"] <= vias)
    assert all(g["pieces_after"] == 1 for g in p["ground_measured"])


@pytest.mark.parametrize("is_laid", [True, False])
def test_no_supply_is_laid_under_a_pair(tmp_path, is_laid):
    board, c = SB.pair_over(tmp_path, is_laid)
    p, _, _ = laid(tmp_path, (board, c))
    assert "In6.Cu" in {layer for _, layer, _ in p["areas"]}                     # the plane gives area, only not under the pair
    assert p["fail"] == [] and SP.under_pairs(str(tmp_path / "laid.kicad_pcb"), c, p["roles"]) == []
    under = strip_on(p, "In6.Cu", 21.0, 27.0)
    SP.lay(board, under, str(tmp_path / "under.kicad_pcb"), cons=c)
    found = [f for f in under["fail"] if f["kind"] == "supply_under_pair"]
    assert len(found) == 2 and all(f["layer"] == "In6.Cu" and f["nets"] == ["VP"] and 24.0 < f["value"] <= 25.6 for f in found)


def _rail(c):
    return c["power"]["VP"]


WRONG = {       # what is wrong in the constraints -> (the change, the reason the supply is not met or None, words of the note)
    "rail above its loads": (lambda c: _rail(c).update(max_current_ma=30000), "current_unassigned", "18.00 A of the 30.00 A"),
    "peak is no number": (lambda c: _rail(c).update(peak_a=float("nan"), peak_s=1), "peak_unknown", "peak_a = nan is not a current"),
    "peak below zero": (lambda c: _rail(c).update(peak_a=-5, peak_s=1), "peak_unknown", "peak_a = -5 is not a current"),
    "peak below what lasts": (lambda c: _rail(c).update(peak_a=8, peak_s=0.1), None, "peak_a of 8 A is not above the 12 A that last"),
    "peak time is no number": (lambda c: _rail(c).update(peak_a=20, peak_s=float("nan")), None, "peak_s = nan is not a time"),
    "a weight is empty": (lambda c: c["stackup"]["layers"][1].update(weight_oz=None), "copper_weight_unknown:In1.Cu", "copper weight of In1.Cu is not declared"),
    "stackup names in capitals": (lambda c: [r.update(name=r["name"].upper()) for r in c["stackup"]["layers"]], "copper_weight_unknown:F.Cu",
                                  "names no copper layer of the board: B.CU, F.CU"),
    "source has no pad": (lambda c: _rail(c).update(source="U7"), None, "source U7 has no pad on the net"),
    "no source at all": (lambda c: (_rail(c).pop("source"), c.update(dcdrop=[])), "no_source", "source not declared"),
    "no plane": (lambda c: c["preroute"].update(plane_layers=[], signal_layers=list(SB.EIGHT)), "width", "the board has no plane layer: nothing is planned"),
}


@pytest.mark.parametrize("case", sorted(WRONG))
def test_a_fact_that_is_missing_or_wrong_is_said_and_never_met(tmp_path, case):
    change, why, words = WRONG[case]
    board, c = SB.two_parts(tmp_path)
    change(c)
    p, m, _ = laid(tmp_path, (board, c))
    assert any(net == "VP" and words in text for net, text in p["missing"]), p["missing"]
    assert any(line.startswith("missing VP: ") and words in line for line in SP.report(p))
    assert (m["met"], p["met"]) == (False, []) and m["why"].startswith(why) if why else m["met"]
    assert all(e["from"] != e["to"] for e in p["edges"])
    need = branches(p)[0]["need"] if p["edges"] else None
    if case == "stackup names in capitals":
        assert need > 40                                   # planned for the thin copper that may be there, not for 1 oz
    if case == "peak time is no number":
        assert need == pytest.approx(PW.ipc2221_width_mm(20.0, 10, 2.0, True), rel=0.02)       # as a current that lasts
    if case == "no plane":
        assert p["nets"] == {} and "supply VP: nothing planned" in SP.report(p)


def loose(p, txt):
    """Pieces of planned copper that hold neither a via nor a pad of their supply: [(net, layer, cells)]."""
    g, layers, pads = p["grid"], [], []
    for w in (ln.split() for ln in open(txt)):
        if w[0] == "LAYER":
            layers.append(w[1])
        elif w[0] == "PAD":
            v = [float(x) for x in w[10:10 + 2 * int(w[9])]]
            pads.append((w[3], int(w[4]), min(v[0::2]), min(v[1::2]), max(v[0::2]), max(v[1::2])))
    h, cells = g["cell"], {}
    for net, layer, y, x0, x1 in p["rows"]:
        cells.setdefault((net, layer), set()).update((x, y) for x in range(x0, x1 + 1))
    out = []
    for (net, layer), left in sorted(cells.items()):
        at = lambda c: (g["x0"] + c[0] * h, g["y0"] + c[1] * h)                               # noqa: E731
        vias = [(x, y) for n, x, y in p["vias"] if n == net]
        mine = [d[2:] for d in pads if d[0] == net and d[1] >> layers.index(layer) & 1]
        while left:
            piece, todo = set(), [left.pop()]
            while todo:
                c = todo.pop()
                piece.add(c)
                for n in ((c[0] + 1, c[1]), (c[0] - 1, c[1]), (c[0], c[1] + 1), (c[0], c[1] - 1)):
                    if n in left:
                        left.remove(n)
                        todo.append(n)
            held = any(math.dist(at(c), v) < 1.5 * h for c in piece for v in vias) or any(
                x0 - h <= at(c)[0] <= x1 + h and y0 - h <= at(c)[1] <= y1 + h for c in piece for x0, y0, x1, y1 in mine)
            if not held:
                out.append((net, layer, len(piece)))
    return out


def test_no_planned_copper_without_a_pad_or_via_of_its_supply(tmp_path):
    """A single cell of a supply left between the via places of small parts is a loose piece of the net: the router has to reach
    it, and nothing can.  Such copper goes back to the board, however small."""
    said = []
    p, _, _ = solve(tmp_path, SB.big(tmp_path), log=said.append)
    assert len(p["rows"]) > 1000 and loose(p, str(tmp_path / "in.txt")) == []
    assert any("without a pad or via of their supply given back" in ln for ln in said), "this board no longer makes such a piece"


def _open_through(p, x0, y0, x1, y1, need):
    """Is there a place in the box where a hole through all layers stands `need` mm clear of every planned supply?"""
    g = p["grid"]
    near = [(g["x0"] + a * g["cell"], g["x0"] + b * g["cell"], g["y0"] + y * g["cell"]) for _, _, y, a, b in p["rows"]
            if y0 - need <= g["y0"] + y * g["cell"] <= y1 + need]
    steps = lambda a, b: [a + 0.1 * i for i in range(int((b - a) / 0.1) + 1)]                                   # noqa: E731
    return any(all(max(a - x, x - b, 0) ** 2 + (y - v) ** 2 >= need ** 2 for a, b, v in near) for x in steps(x0, x1) for y in steps(y0, y1))


def test_a_field_of_small_pads_does_not_close_the_way_of_a_supply(tmp_path):
    """A hole kept for every small pad between source and load leaves no copper on any layer.  The supply comes first: those pads are led
    out on their own layer, and only what the supply would wall in keeps a hole in its way."""
    made = SB.field(tmp_path)
    kept, _, _ = solve(tmp_path, made, aside=0)
    assert kept["short"] == ["VP"] and branches(kept)[0]["got"] < 0.1 * branches(kept)[0]["need"]
    p, _, _ = solve(tmp_path, made)
    assert not p["short"] and not p["walled"]


def test_a_small_pad_shut_in_by_its_neighbours_keeps_a_hole_through_the_supply(tmp_path):
    """The pad in the ring cannot leave on its own layer: the supply that takes the others' places leaves this one open."""
    p, _, _ = solve(tmp_path, SB.field(tmp_path, amps=24.0, boxed=True))
    assert branches(p)[0]["got"] > 15.0 and not p["walled"]
    assert _open_through(p, 41.0, 14.0, 43.0, 16.0, 0.3 + 0.15)


def test_a_pad_the_supplies_wall_in_is_named(tmp_path):
    f = tmp_path / "o.txt"
    f.write_text("GRID x0=0 y0=0 cell=0.25 nx=4 ny=4\nWALLED part=U5 net=BOX at=42.00,5.00\n")
    p = SP.read(str(f))
    assert p["walled"] == [("U5", "BOX", 42.0, 5.0)]
    assert any("U5 BOX at 42.0, 5.0" in ln and ln.startswith("WARN 1 small pad") for ln in SP.report(p))


def test_the_verdict_comes_from_the_copper_of_the_board_it_is_given(tmp_path):
    """`final` judges the board as it is: the plan on its copper is met, the same plan on a board without that copper is not."""
    board, c = SB.two_supplies(tmp_path)
    p, _ = fitted(tmp_path, (board, c))
    SP.final(str(tmp_path / "fit.kicad_pcb"), c, str(tmp_path), p)
    assert p["met"] == sorted(p["nets"]) and not p["fail"] and all(v.startswith("met: ") for v in SP.verdicts(p).values())
    SP.final(board, c, str(tmp_path), p)
    assert p["met"] == [] and all(v.startswith("NOT MET") for v in SP.verdicts(p).values())


@needs_cli
@pytest.mark.skipif(not hasattr(AR, "_supplies"), reason="a router that does not take the plan")
def test_a_board_of_129_parts_is_routed_to_the_end_round_the_planned_supplies(tmp_path):
    """22 A, 9 A and a feed of 13 A with 30 A for 0.1 s: planned, laid, then every signal routed round them; KiCad finds nothing
    and every supply measures met on the finished board."""
    board, c, parts = SB.mid(tmp_path)
    c["flow"]["autoroute"].update(supplies=True, seconds=600)
    out = str(tmp_path / "out.kicad_pcb")
    r = AR.repair(board, out, c, str(tmp_path))
    assert parts == 129 and r["status"] == "ran" and r["open"] == 0 and r["supply_fail"] == [], r
    assert sorted(r["supplies"]) == ["VA", "VBAT", "VSW"] and all(v.startswith("met: ") for v in r["supplies"].values()), r["supplies"]
    assert kicad(out) == ({}, [])


def chain(tmp_path, out=22.0, volts=None, fuse=None):
    """A part that takes 6 A from the first supply and is the source of the second, which is declared with `out` A."""
    body = SB.power("U1", 10, 12, "VP") + SB.power("U2", 30, 12, "VP", "VQ") + SB.power("U3", 50, 12, "VQ")
    c = SB.cons({"VP": ("U1", {"U2": 6.0}), "VQ": ("U2", {"U3": out})})
    for net, v in zip(("VP", "VQ"), volts or ()):
        c["power"][net]["max_v"] = v
    if fuse:
        c["power"]["VP"]["fuse_a"] = fuse
    return SB.make(tmp_path, body, (60, 24)), c


def told(board, c):
    t = SP._terminals(board, c)[2]
    return ["current {}: {}".format(*r) for r in t["currents"]], [" ".join(r) for r in t["doubts"]]


def test_every_current_names_the_place_it_was_declared(tmp_path, engine):
    board, c = SB.tree(tmp_path)
    c["power"]["VP"].update(peak_a=25, peak_s=0.1)
    c["dcdrop"][0]["peak_a"] = 9.0
    lines, doubts = told(board, c)
    assert lines == ["current VP: 10.5 A that last from [power.VP] max_current_ma, peak 25 A for 0.1 s from peak_a, peak_s",
                     "current VP: U2 6 A (budget (dcdrop)), its own peak 9 A from peak_a of its [[dcdrop]] row",
                     "current VP: U3 3 A (budget (dcdrop))", "current VP: U4 1.5 A (budget (dcdrop))"] and not doubts
    board, c = SB.tree(tmp_path, unknown=True)
    assert "current VP: U9 no current declared" in told(board, c)[0]
    p = laid(tmp_path, SB.two_parts(tmp_path))[0]
    assert "current VP: U2 12 A (budget (dcdrop))" in SP.report(p) and not p["doubts"]


def test_a_current_above_what_feeds_or_fuses_it_is_told(tmp_path):
    assert told(*chain(tmp_path, 5.0))[1] == []                       # less than the 6 A that go in
    assert told(*chain(tmp_path, 22.0))[1] == ["VQ 22 A declared, above what its source takes (6 A from VP): one of the figures is wrong, unless "
                                               "the source turns a higher voltage into this current (declare max_v on both supplies and it "
                                               "is reckoned in watts)"]
    assert told(*chain(tmp_path, 14.0, volts=(12.0, 5.0)))[1] == []   # 70 W out of 72 W in: a converter may do that
    assert told(*chain(tmp_path, 22.0, volts=(12.0, 5.0)))[1] == ["VQ 22 A at 5 V are 110 W, above the 72 W its source takes (6 A from VP): one of "
                                                                  "the declared currents is wrong"]
    assert told(*chain(tmp_path, 5.0, fuse=5.0))[1] == ["VP 6 A that last are above the 5 A its fuse lets through (fuse_a): one of the two "
                                                        "figures is wrong"]
    board, c = chain(tmp_path, 5.0)
    c["power"]["VQ"]["max_current_ma"] = 3000
    assert told(board, c)[1] == ["VQ the declared loads take 5.00 A together, above the 3.00 A of the supply: one of the figures is wrong"]
    rows = SP.terminals(board, c)
    c["power"]["VP"]["fuse_a"] = 1.0
    assert SP.terminals(board, c) == rows                              # a doubt changes no row the plan is sized by


def test_the_moves_are_a_file_a_placer_reads_without_the_plan(tmp_path):
    made = SB.channel(tmp_path, wide=3.5)
    tight, _, _ = solve(tmp_path, made, asks={"wider": {("VP", "U2"): 1.6}, "tight": {}})
    path = tight["moves_file"]
    assert path == str(tmp_path / "supplymoves.txt") and open(path).read().startswith(SP.MOVES_HEAD)
    found, moves = SP.read_moves(path)
    assert found == SP.links(tight) and [(m["ref"], m["toward"], m["net"], m["why"]) for m in moves] == [("U2", "U1", "VP", "nearer_its_source")]
    for m, n in zip(moves, tight["moves"]):
        assert {k: m[k] for k in ("dx", "dy", "limit")} == pytest.approx({k: n[k] for k in ("dx", "dy", "limit")}, abs=0.006)
    room, _, _ = solve(tmp_path, made)                                # the next plan needs no move: the file says so, no row is left over
    assert SP.read_moves(path) == (SP.links(room), [])
    rows = [line.split() for line in open(path) if not line.startswith("#")]
    assert rows and all(r[0] == "LINK" and len(r) == 6 for r in rows)


def test_a_part_the_placer_may_not_move_is_not_told_to_move(tmp_path):
    made = SB.channel(tmp_path, wide=3.5)
    ask = {"wider": {("VP", "U2"): 1.6}, "tight": {}}
    free, board, c = solve(tmp_path, made, asks=ask)
    (m,) = free["moves"]
    assert (m["ref"], m["toward"], m["why"]) == ("U2", "U1", "nearer_its_source") and free["held"] == []
    assert SP.free_moves([m], {"U9"}) == ([m], [])
    c["lock"] = {"at": {"U2": [0, 0]}}                                # the load is held: its source comes to it, the same way back
    turned = solve(tmp_path, (board, c), asks=ask)[0]
    (t,) = turned["moves"]
    assert (t["ref"], t["toward"], t["why"]) == ("U1", "U2", "nearer_its_load") and (t["dx"], t["dy"]) == (-m["dx"], -m["dy"])
    assert SP.read_moves(turned["moves_file"])[1][0]["ref"] == "U1"
    c["lock"]["at"]["U1"] = [0, 0]                                    # both held: no row for the placer, and the report says what stays
    none = solve(tmp_path, (board, c), asks=ask)[0]
    assert none["moves"] == [] and [h["ref"] for h in none["held"]] == ["U2"] and SP.read_moves(none["moves_file"])[1] == []
    assert "held U2: may not move (nearer its source, VP), %.1f mm too far from U1" % math.hypot(m["dx"], m["dy"]) in SP.report(none)
    cut = {"ref": "C7", "dx": 1.0, "dy": 0.0, "toward": "-", "limit": 2.5, "net": "VP", "why": "stands_in_the_cut"}
    assert SP.free_moves([cut], {"C7"}) == ([], [cut])


# ---- what comes back through the pads of a part on the ground ----

def barrel_a(drill):
    """What one plated hole of that drill carries at 10 K, by the rule itself."""
    return 0.024 * 10 ** 0.44 * (math.pi / 4 * ((drill + 2 * 0.02) ** 2 - drill ** 2) / 0.0254 ** 2) ** 0.725


BARREL_A = barrel_a(0.3)                                  # one via barrel
ROUND_U2 = (44.0, 9.0, 59.0, 21.0)                        # the ground pad of SB.returning and the room round it


def ground_vias(path, box):
    """The ground vias inside a box (x0, y0, x1, y1), counted on the board file."""
    import pcbnew
    b = pcbnew.LoadBoard(path)
    at = [t.GetPosition() for t in b.GetTracks() if t.Type() == pcbnew.PCB_VIA_T and t.GetNetname() == "GND"]
    return [p for p in at if box[0] <= pcbnew.ToMM(p.x) <= box[2] and box[1] <= pcbnew.ToMM(p.y) <= box[3]]


@needs_cli
def test_a_declared_return_gets_its_barrels_to_the_planes_and_measures_met(tmp_path):
    p, _ = fitted(tmp_path, SB.returning(tmp_path))
    r, out = p["returns"][0], str(tmp_path / "fit.kicad_pcb")
    assert (r["part"], r["net"], r["layer"], r["why"]) == ("U2", "GND", "F.Cu", "-")
    assert r["by_current"] == math.ceil(12.0 / BARREL_A) and r["vias"] >= r["need"] >= r["by_current"] and not r["short"]
    stand = ground_vias(out, ROUND_U2)
    assert len(stand) == r["vias"] and len(stand) * BARREL_A >= 12.0                 # the same by counting them on the file
    m = p["measured"]["GND@return"]
    assert m["met"] and "GND@return" in p["met"] and not p["fail"]
    assert m["via_max"] <= BARREL_A * 1.001 and SP.tightest(m)["reached_mm"] >= SP.tightest(m)["need_mm"]
    assert not kicad(out)[0]
    assert any(line.startswith("return U2: 12 A to GND, 15 barrels") for line in SP.report(p))
    assert "current GND: U2 returns 12 A through its pads: its [[dcdrop]] row on GND sizes barrels to the ground planes, less what the plated holes of its own pads carry" in SP.report(p)


def test_a_drop_row_on_a_ground_says_in_one_line_that_it_sizes_barrels():
    rows = [{"net": "GND", "from": "U2", "current_a": 12.0, "max_mv": 50}, {"net": "GND", "from": "U3", "current_a": 0},
            {"net": "GND", "from": "U4", "to": "J1", "current_a": 6.0, "peak_a": 20.0, "peak_s": 0.1},
            {"net": "VP", "from": "U1", "to": "U2", "current_a": 12.0}]
    back, said = SP._returns({"dcdrop": rows}, {})
    sized = "sizes barrels to the ground planes, less what the plated holes of its own pads carry"
    assert sorted(b.split()[2] for b in back) == ["J1", "U2", "U4"]                  # the row on the supply sizes no barrel
    assert dict((t.split()[0], t) for _, t in said) == {
        "U2": "U2 returns 12 A through its pads: its [[dcdrop]] row on GND " + sized,
        "U3": "U3 returns 0 A through its pads: its [[dcdrop]] row on GND asks no barrel",
        "U4": "U4 returns 6 A through its pads, 20 A for 0.1 s: its [[dcdrop]] row on GND " + sized,
        "J1": "J1 returns 6 A through its pads, 20 A for 0.1 s: its [[dcdrop]] row on GND " + sized}
    assert all(net == "GND" for net, _ in said)


def test_a_return_that_is_not_declared_is_named_and_gets_no_barrel(tmp_path):
    board, c = SB.returning(tmp_path, declared=False)
    p = solve(tmp_path, (board, c))[0]
    assert p["returns"] == [] and not [v for v in p["vias"] if v[0] == "GND"]
    assert [net for net, _ in p["open_returns"]] == ["GND"] and "U2 (takes 12 A, gives 0 A)" in p["open_returns"][0][1]
    assert any(line.startswith("open return GND: ") for line in SP.report(p))
    c["dcdrop"].append({"net": "GND", "from": "U2", "current_a": 0})             # declared: it leaves through other pins
    q = solve(tmp_path, (board, c))[0]
    assert q["returns"] == [] and "U2" not in q["open_returns"][0][1]


def test_a_peak_on_a_return_asks_more_barrels_the_longer_it_lasts(tmp_path):
    asked = lambda **kw: solve(tmp_path, SB.returning(tmp_path, **kw))[0]["returns"][0]["by_current"]            # noqa: E731
    plain, short, long_ = asked(), asked(peak=(30.0, 0.1)), asked(peak=(30.0, 10.0))
    assert plain == math.ceil(12.0 / BARREL_A) < short < long_ <= math.ceil(30.0 / BARREL_A)


def test_a_return_whose_barrels_find_no_room_fails_with_the_numbers(tmp_path):
    p, _ = fitted(tmp_path, SB.returning(tmp_path, walled=True))
    r, found = p["returns"][0], [f for f in p["fail"] if f["kind"] == "return_short"]
    assert r["short"] and 0 < r["vias"] < r["by_current"] == math.ceil(12.0 / BARREL_A)
    assert len(found) == 1 and (found[0]["value"], found[0]["nets"], found[0]["limit"]) == (r["vias"], ["GND"], r["need"])
    assert len(ground_vias(str(tmp_path / "fit.kicad_pcb"), ROUND_U2)) * BARREL_A < 12.0                         # the same by counting
    assert "GND@return" not in p["met"] and p["measured"]["GND@return"]["via_max"] > BARREL_A
    assert r["need"] == r["by_current"]                   # short of its current's count: no measurement asks it more
    assert any(line.startswith("FAIL return short: 12 A return through the pads of U2 on GND: 15 barrels by its current") and
               line.endswith(f"{r['vias']} find room") for line in SP.report(p))


def test_a_pin_through_the_board_counts_as_a_barrel_of_its_drill_and_a_part_without_a_pad_there_is_missing(tmp_path):
    board, c = SB.returning(tmp_path, hole=1.0)
    c["dcdrop"].append({"net": "GND", "from": "U7", "current_a": 3.0})
    p = solve(tmp_path, (board, c))[0]
    pin, none = (next(r for r in p["returns"] if r["part"] == ref) for ref in ("U2", "U7"))
    worth = barrel_a(1.0) / BARREL_A                      # the plating of a 1 mm hole against that of a via
    assert (pin["why"], pin["holes"], pin["whole"]) == ("-", 1, math.ceil(12.0 / BARREL_A)) and pin["held"] == pytest.approx(worth, abs=0.01)
    assert pin["need"] == pin["by_current"] == math.ceil(pin["whole"] - worth) > 0 and pin["vias"] == pin["need"]
    assert (pin["vias"] + worth) * BARREL_A >= 12.0 > (pin["vias"] - 1 + worth) * BARREL_A
    assert (none["why"], none["need"]) == ("no_pad", 0) and [r["part"] for r in SP._return_groups(p)["GND@return"]] == ["U2"]
    assert ("GND", "a return of 3 A is declared for U7, which has no pad on GND") in p["missing"]
    light = solve(tmp_path, SB.returning(tmp_path, amps=1.5, hole=1.0))[0]                     # the hole alone carries this one
    r = light["returns"][0]
    assert (r["need"], r["by_current"], r["holes"]) == (0, 0, 1) and not [v for v in light["vias"] if v[0] == "GND"]
    assert [q["part"] for q in SP._return_groups(light)["GND@return"]] == ["U2"]                # and it is measured all the same
    assert any(line == "return U2: 1.5 A to GND, the 1 plated hole(s) of its pads counted as 2.3 of the 2 barrels its current asks, no barrel asked beside them"
               for line in SP.report(light))


def test_lifting_a_plan_leaves_the_ground_areas_of_the_file(tmp_path):
    p, board, _ = solve(tmp_path, SB.returning(tmp_path, more=SB.ground_area("In1.Cu", size=(30, 30))))
    out = str(tmp_path / "laid.kicad_pcb")
    SP.lay(board, p, out)
    assert [a for a in p["areas"] if a[0] == "GND" and a[1] == "F.Cu"]              # the plan has ground of its own
    was, now = SP.ground(board, ["In1.Cu"])["In1.Cu"]["mm2"], SP.ground(out, ["In1.Cu"], without=p)["In1.Cu"]["mm2"]
    assert was < 1000 and abs(now - was) < 0.02 * was


def test_a_barrel_counts_only_on_a_plane_whose_ground_holds_it():
    r = {"part": "U2", "net": "GND", "amps": 3.0, "peak_a": 0.0, "peak_s": 0.0}
    earth = ["POLY GND In1.Cu 4 0 0 10 0 10 10 0 10 4 4 4 6 4 6 6 4 6",              # ground with a hole in it
             "VIA GND 2 2 0.6 0.3 F.Cu B.Cu", "VIA GND 5 5 0.6 0.3 F.Cu B.Cu", "VIA GND 20 5 0.6 0.3 F.Cu B.Cu", "VIA GND 8 8 0.6 0.3 In2.Cu B.Cu"]
    head, rows = SP._return_rows("GND@return", [r], earth, SB.EIGHT, ["In1.Cu", "In6.Cu"])
    at = lambda layer: sorted((float(w[6]), float(w[7])) for w in (row.split() for row in rows) if w[0] == "PAD" and w[2] == "PLANE" and w[4] == layer)   # noqa: E731
    assert head == ["NET GND@return 3.0000"] and rows[:2] == ["SRC GND@return PLANE", "LOAD GND@return U2 3.0000"]
    assert at("In1.Cu") == [(2.0, 2.0)]                   # not the one in the hole, the one outside, or the one that starts below
    assert at("In6.Cu") == [(2.0, 2.0), (5.0, 5.0), (8.0, 8.0), (20.0, 5.0)]         # no ground area in the file: the whole plane
    assert not [row for row in rows if row.startswith("POLY")]
    routed = SP._return_rows("GND@return", [r], earth, SB.EIGHT, ["In1.Cu", "In6.Cu"], whole=False)[1]
    assert [w.split()[4] for w in routed if w.startswith("PAD GND@return PLANE")] == ["In1.Cu"]    # a routed board: no ground there, no plane


def test_a_return_is_sized_and_measured_where_no_supply_is_heavy(tmp_path):
    board, c = SB.returning(tmp_path, amps=1.0)
    c["dcdrop"][-1]["current_a"] = 6.0                    # what several small supplies bring comes back through one pad
    p, _ = fitted(tmp_path, (board, c))
    r = p["returns"][0]
    assert not p["nets"] and r["by_current"] == math.ceil(6.0 / BARREL_A) and not r["short"]
    assert r["vias"] > r["by_current"] and p["plans"] == 2             # eight shared it unevenly, one above its limit: one more is asked
    assert p["met"] == ["GND@return"] and p["measured"]["GND@return"]["via_max"] <= BARREL_A
    assert len(ground_vias(str(tmp_path / "fit.kicad_pcb"), ROUND_U2)) == r["vias"]


@pytest.mark.parametrize("planes", [True, False])
def test_on_the_routed_board_a_return_is_met_only_where_ground_is_on_the_planes(tmp_path, planes):
    made = SB.returning(tmp_path, more="".join(SB.ground_area(n) for n in SB.PLANES) if planes else "")
    p, _ = fitted(tmp_path, made)
    assert "GND@return" in p["met"]                       # before the route a plane without ground in the file is the router's to lay
    SP.final(str(tmp_path / "fit.kicad_pcb"), made[1], str(tmp_path), p)
    assert ("GND@return" in p["met"]) == planes and "VP" in p["met"]
    assert planes or not SP.tightest(p["measured"]["GND@return"])["reached_mm"]


# ---- one return asks more: the others keep their own count ----

ROOM_U5 = (30.0, 11.7, 32.9, 13.0)                        # SB.two_returns: room for three barrels under the ground pad of U5


def of(p, ref):
    return next(r for r in p["returns"] if r["part"] == ref)


@needs_cli
def test_a_small_return_keeps_its_own_count_beside_one_the_measurement_raised(tmp_path):
    p, _ = fitted(tmp_path, SB.two_returns(tmp_path, room=ROOM_U5))
    big, small = of(p, "U2"), of(p, "U5")
    assert big["need"] > big["by_current"] == math.ceil(12.0 / BARREL_A) and big["vias"] >= big["need"]       # its barrels shared the current unevenly
    assert small["need"] == small["by_current"] == small["vias"] == math.ceil(1.9 / BARREL_A) == 3 and not small["short"]
    assert set(p["asks"]["back"]) == {("GND", "U2")} and "GND@return" not in p["asks"]["tight"]
    assert len(ground_vias(str(tmp_path / "fit.kicad_pcb"), ROOM_U5)) == 3                      # counted on the file: 3 barrels of 0.8 A for 1.9 A
    m = p["measured"]["GND@return"]
    assert m["met"] and m["via_max"] <= BARREL_A * 1.001 and "GND@return" in p["met"] and not m.get("above")
    assert not [f for f in p["fail"] if f["kind"] == "return_short"]
    assert "return U5: 1.9 A to GND, 3 barrels asked beside its pads on F.Cu, 3 stand" in SP.report(p)
    assert not kicad(str(tmp_path / "fit.kicad_pcb"))[0]


def test_a_small_return_short_of_its_own_current_fails_whatever_its_neighbour_asks(tmp_path):
    p, _ = fitted(tmp_path, SB.two_returns(tmp_path, room=(30.0, 11.7, 32.4, 13.0)))            # room for two
    small, found = of(p, "U5"), [f for f in p["fail"] if f["kind"] == "return_short"]
    assert small["vias"] == 2 < small["by_current"] == small["need"] == 3                       # short of its current: asking more gains nothing
    assert [(f["value"], f["limit"]) for f in found] == [(2, 3)] and "pads of U5" in found[0]["text"] and "GND@return" not in p["met"]
    assert len(ground_vias(str(tmp_path / "fit.kicad_pcb"), ROOM_U5)) == 2


def test_a_walled_in_return_does_not_make_its_neighbour_ask_without_end(tmp_path):
    p, _ = fitted(tmp_path, SB.two_returns(tmp_path, small=12.0, walled=True))
    walled, free = of(p, "U2"), of(p, "U5")
    assert 0 < walled["vias"] < walled["by_current"] == walled["need"] == math.ceil(12.0 / BARREL_A)
    assert free["by_current"] <= free["need"] <= SP.WIDEST * free["by_current"] and free["vias"] == free["need"]
    assert set(p["asks"]["back"]) == {("GND", "U5")} and 1.0 < p["asks"]["back"][("GND", "U5")] <= SP.WIDEST
    stand = len(ground_vias(str(tmp_path / "fit.kicad_pcb"), (0, 0, 60, 30)))
    assert stand == walled["vias"] + free["vias"] <= walled["vias"] + SP.WIDEST * free["by_current"]
    assert ["pads of U2" in f["text"] for f in p["fail"] if f["kind"] == "return_short"] == [True]


def test_no_measurement_asks_a_return_more_than_three_times_its_current(tmp_path):
    made = SB.returning(tmp_path)
    plain = solve(tmp_path, made)[0]["returns"][0]
    asked = solve(tmp_path, made, asks={"wider": {}, "tight": {}, "back": {("GND", "U2"): 9.0, ("GND", "U9"): 2.0}})[0]["returns"][0]
    assert SP.WIDEST == 3.0 and asked["need"] == 3 * plain["by_current"] == 3 * asked["by_current"]
    assert asked["via_limit"] == pytest.approx(plain["via_limit"] / 3, abs=0.002)
    other = solve(tmp_path, made, asks={"wider": {}, "tight": {}, "back": {("GND", "U9"): 2.0}})[0]["returns"][0]
    assert other["need"] == plain["need"] == plain["by_current"]                                # what another part is asked is not asked of this one


def by_hand(returns, above, asks=None):
    """A plan as fit() holds it after a measurement, written by hand: the returns of one ground and the barrels measured
    above their limit (x, y, amps, limit)."""
    rs = [dict({"net": "GND", "peak_a": 0.0, "peak_s": 0.0, "why": "-", "short": False, "held": 0.0, "holes": 0, "layer": "F.Cu", "barrels": []}, **r)
          for r in returns]
    m = {"met": not above, "why": "ok" if not above else "via", "sets": [], "via_limit": 0.8, "via_max": max([a[2] for a in above] or [0.7]),
         "via_over": len(above), "above": above}
    return {"returns": rs, "nets": {}, "edges": [], "measured": {"GND@return": m}, "asks": asks or {"wider": {}, "tight": {}, "back": {}}}


def test_the_raised_ask_of_a_return_counts_from_its_own_barrels_and_their_measured_share():
    near = {"part": "U2", "amps": 12.0, "at": (10.0, 10.0), "barrels": [(11.0, 10.0), (12.0, 10.0)], "whole": 15, "by_current": 15, "need": 15, "vias": 15}
    far = {"part": "U5", "amps": 1.9, "at": (40.0, 10.0), "barrels": [(41.0, 10.0)], "whole": 3, "by_current": 3, "need": 3, "vias": 3}
    p = by_hand([near, far], [(12.2, 10.0, 0.96, 0.8), (11.0, 10.2, 0.88, 0.8)])
    assert SP._overload(p, p["returns"][0]) == pytest.approx(1.2) and SP._overload(p, p["returns"][1]) == 1.0
    assert SP.asks(p) == {"wider": {}, "tight": {}, "back": {("GND", "U2"): round(1.2 * SP.LOST, 4)}}
    more = dict(near, need=17, vias=17)                   # asked 1.1, 17 stand, one still 5 % above: counted from the 17 that stand
    q = by_hand([more, far], [(12.2, 10.0, 0.84, 0.8)], asks={"wider": {}, "tight": {}, "back": {("GND", "U2"): 1.1}})
    assert SP.asks(q)["back"] == {("GND", "U2"): pytest.approx(17 / 15 * 1.05 * SP.LOST, abs=1e-4)}
    kept = by_hand([dict(near, need=20, vias=15), far], [(12.2, 10.0, 0.84, 0.8)], asks={"wider": {}, "tight": {}, "back": {("GND", "U2"): 1.3}})
    assert SP.asks(kept)["back"] == {("GND", "U2"): pytest.approx(1.3 * 1.05 * SP.LOST, abs=1e-4)}             # never below what it was asked before
    holed = by_hand([dict(near, whole=15, held=1.0, holes=1, by_current=14, need=14, vias=14)], [(10.0, 10.0, 1.6, 0.8)])
    assert SP.asks(holed)["back"] == {("GND", "U2"): pytest.approx(2.0 * SP.LOST, abs=1e-4)}                   # the hole of its pad is one of its barrels
    hot = by_hand([near, far], [(12.2, 10.0, 4.0, 0.8)])
    assert SP.asks(hot)["back"] == {("GND", "U2"): SP.WIDEST}
    few = by_hand([dict(near, vias=4, short=True), far], [(12.2, 10.0, 3.0, 0.8)])
    assert "back" not in SP.asks(few)                     # fewer stand than its current asks: asking more gains nothing


def test_a_return_fails_on_its_barrels_only_by_its_own_current_or_its_own_measurement():
    near = {"part": "U2", "amps": 12.0, "at": (10.0, 10.0), "barrels": [(11.0, 10.0)], "whole": 15, "by_current": 15, "need": 18, "vias": 18}
    small = {"part": "U5", "amps": 1.9, "at": (40.0, 10.0), "barrels": [(41.0, 10.0)], "whole": 3, "by_current": 3}
    kinds = lambda p: [f["text"].split(" on GND")[0] for f in SP._return_fails(p)]             # noqa: E731
    assert kinds(by_hand([near, dict(small, need=4, vias=3, short=True)], [])) == []            # its current's count stands and nothing of it measures above
    assert kinds(by_hand([near, dict(small, need=4, vias=3, short=True)], [(11.0, 10.0, 0.9, 0.8)])) == []      # the barrel above is its neighbour's
    assert kinds(by_hand([near, dict(small, need=4, vias=3, short=True)], [(41.0, 10.0, 0.9, 0.8)])) == ["1.9 A return through the pads of U5"]
    assert kinds(by_hand([near, dict(small, need=3, vias=2, short=True)], [])) == ["1.9 A return through the pads of U5"]
    unmeasured = by_hand([near, dict(small, need=4, vias=3, short=True)], [])
    unmeasured["measured"] = None
    assert kinds(unmeasured) == ["1.9 A return through the pads of U5"]                         # asked more and not measured: not said good


def test_the_rows_of_one_part_on_a_ground_add_up_and_a_row_that_is_no_return_is_named():
    rows = [{"net": "GND", "from": "U2", "current_a": 5.0}, {"net": "GND", "from": "U2", "to": ["J1", "J2"], "current_a": 7.0, "peak_a": 20.0, "peak_s": 0.5},
            {"net": "GND", "from": "U3", "current_a": -2.0}, {"net": "GND", "to": ["J1", "J2"], "current_a": 4.0}, {"net": "GND", "from": "U4"},
            {"net": "VP", "current_a": -1.0}]
    assert SP._declared_returns({"dcdrop": rows}) == {("GND", "U2"): [12.0, 25.0, 0.5]}          # 5 + 7 that last; 5 + 20 at the peak
    back, said = SP._returns({"dcdrop": rows}, {})
    assert back == ["BACK GND U2 12.0000 25.0000 0.5000"] and [t.split(":")[0] for _, t in said] == ["U2 returns 12 A through its pads, 25 A for 0.5 s"]
    assert SP._unread_returns({"dcdrop": rows}, {}) == [
        ("GND", "[[dcdrop]] row 3 on GND (-2 A) is not read as a return: current_a is negative; no barrel is sized for it"),
        ("GND", "[[dcdrop]] row 4 on GND (4 A) is not read as a return: it names no part the current leaves through (`from`, or one `to`); no barrel is sized for it")]


def test_an_unread_row_on_a_ground_is_a_warning_in_the_report(tmp_path):
    board, c = SB.returning(tmp_path)
    c["dcdrop"].append({"net": "GND", "from": "U1", "current_a": -12.0})
    p = solve(tmp_path, (board, c))[0]
    assert "WARN GND: [[dcdrop]] row 3 on GND (-12 A) is not read as a return: current_a is negative; no barrel is sized for it" in SP.report(p)


def test_a_return_that_runs_from_one_part_to_another_is_one_current_not_two():
    loop = {"net": "GND", "from": "J1", "to": "J2", "current_a": 45.0, "peak_a": 60.0, "peak_s": 0.5}
    p = {"returns": [{"part": ref, "net": "GND", "layer": "F.Cu", "amps": 45.0, "peak_a": 60.0, "peak_s": 0.5, "why": "-"} for ref in ("J1", "J2")]}
    SP._mark_outlets(p, {"dcdrop": [loop]}, {})
    groups = SP._return_groups(p)
    assert {n: [r["part"] for r in rs] for n, rs in groups.items()} == {"GND@return0.5s": ["J1"], "GND@return_out0.5s": ["J2"]}
    for name, rs in groups.items():
        head, rows = SP._return_rows(name, rs, [], SB.EIGHT, ["In1.Cu"])
        assert head == [f"NET {name} 45.0000"] and f"PEAK {name} 60.0000 0.5000" in rows      # the plane between them carries it once
    both = {"returns": [dict(r) for r in p["returns"]]}
    SP._mark_outlets(both, {"dcdrop": [loop, {"net": "GND", "from": "J2", "current_a": 1.0}]}, {})
    assert list(SP._return_groups(both)) == ["GND@return0.5s"]                                # a part that also sends current counts as a sender


@needs_cli
def test_the_width_of_a_return_between_two_parts_is_asked_for_its_current_once(tmp_path):
    board, c = SB.returning(tmp_path)
    next(d for d in c["dcdrop"] if d["net"] == "GND")["to"] = "U1"
    p = fitted(tmp_path, (board, c))[0]
    assert {r["part"]: r["amps"] for r in p["returns"]} == {"U1": 12.0, "U2": 12.0}             # each part keeps its own barrels
    sides = {n: m for n, m in p["measured"].items() if "@return" in n}
    assert {n: [(s["loads"], s["amps"]) for s in m["sets"]] for n, m in sides.items()} == {
        "GND@return": [(["U2"], 12.0)], "GND@return_out": [(["U1"], 12.0)]}
    text = SP.report(p)
    assert "returns to GND:" in text and "returns to GND, where they leave the board:" in text and not any("U1+U2" in t for t in text)


def test_the_peak_of_several_returns_is_measured_as_the_sum_of_their_peaks():
    rs = [{"part": "U2", "net": "GND", "layer": "F.Cu", "amps": 3.0, "peak_a": 9.0, "peak_s": 0.5},
          {"part": "U5", "net": "GND", "layer": "F.Cu", "amps": 2.0, "peak_a": 0.0, "peak_s": 0.5}]
    head, rows = SP._return_rows("GND@return0.5s", rs, [], SB.EIGHT, ["In1.Cu"])
    assert head == ["NET GND@return0.5s 5.0000"]
    assert rows == ["SRC GND@return0.5s PLANE", "LOAD GND@return0.5s U2 3.0000 9.0000", "LOAD GND@return0.5s U5 2.0000", "PEAK GND@return0.5s 11.0000 0.5000"]
    flat = SP._return_rows("GND@return", [dict(r, peak_a=0.0) for r in rs], [], SB.EIGHT, ["In1.Cu"])[1]
    assert not [r for r in flat if r.startswith("PEAK")]


# ---- a plated hole in a ground pad is a barrel of its own drill, counted and measured ----

def test_a_hole_in_a_pad_is_measured_as_one_barrel_and_not_as_a_pin_that_joins_its_layers_for_free():
    ring = "4 9 9 11 9 11 11 9 11"
    earth = [f"PAD GND U2 3 {n} 0.3000 10.0000 10.0000 {ring}" for n in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")]
    earth += [f"PAD GND U8 1 F.Cu 0.3000 20.0000 10.0000 {ring}", "VIA GND 12 12 0.6 0.3 F.Cu B.Cu"]
    out = [" ".join(w) for w in SP._holes_as_barrels(earth, {"U2": "F.Cu"}, SB.EIGHT)]
    assert out == [f"PAD GND U2 3 F.Cu 0.0000 10.0000 10.0000 {ring}", "VIA GND 10.0000 10.0000 0.6000 0.3000 F.Cu B.Cu",
                   f"POLY GND In1.Cu {ring}", f"POLY GND In2.Cu {ring}", f"POLY GND B.Cu {ring}"] + earth[4:]      # another part's pin is not touched
    r = {"part": "U2", "net": "GND", "layer": "F.Cu", "amps": 3.0, "peak_a": 0.0, "peak_s": 0.0}
    rows = SP._return_rows("GND@return", [r], earth, SB.EIGHT, ["In1.Cu", "In6.Cu"])[1]
    assert sorted(w.split()[4] for w in rows if w.startswith("PAD GND@return PLANE") and " 10.0000 10.0000 " in w) == ["In1.Cu", "In6.Cu"]
    assert not [w for w in rows if w.startswith(("POLY GND@return In1.Cu", "PAD GND@return U2 3 In"))]          # no free way into a plane


@needs_cli
def test_a_return_through_one_small_plated_hole_gets_barrels_for_what_the_hole_does_not_carry(tmp_path):
    p, _ = fitted(tmp_path, SB.returning(tmp_path, hole=0.3))
    r, out = p["returns"][0], str(tmp_path / "fit.kicad_pcb")
    assert (r["why"], r["holes"], r["whole"], r["by_current"]) == ("-", 1, math.ceil(12.0 / BARREL_A), math.ceil(12.0 / BARREL_A) - 1)
    assert r["held"] == pytest.approx(1.0, abs=0.01) and r["vias"] >= r["need"] >= r["by_current"] and not r["short"]
    stand = ground_vias(out, ROUND_U2)
    assert len(stand) == r["vias"] and (len(stand) + 1) * BARREL_A >= 12.0                       # counted on the file, the hole as one more
    m = p["measured"]["GND@return"]
    assert m["met"] and m["via_max"] <= BARREL_A * 1.001 and "GND@return" in p["met"] and not p["fail"]
    assert not kicad(out)[0]
    assert any(line.startswith("return U2: 12 A to GND, the 1 plated hole(s) of its pads counted as 1.0 of the 15 barrels its current asks, 14 barrels")
               for line in SP.report(p))


def test_a_return_through_one_small_plated_hole_fails_where_no_barrel_finds_room(tmp_path):
    p, _ = fitted(tmp_path, SB.returning(tmp_path, thermal=0.3, walled=True))
    r, found = p["returns"][0], [f for f in p["fail"] if f["kind"] == "return_short"]
    assert r["holes"] == 1 and r["vias"] < r["by_current"] == math.ceil(12.0 / BARREL_A) - 1
    assert [(f["value"], f["limit"]) for f in found] == [(r["vias"], r["need"])]
    m = p["measured"]["GND@return"]
    assert not m["met"] and "GND@return" not in p["met"]
    hole = [a for a in m["above"] if a[:2] == (50.0, 15.0)]                                     # the hole of the pad, measured as the barrel it is
    assert len(hole) == 1 and hole[0][2] == m["via_max"] > 3 * BARREL_A and hole[0][3] == pytest.approx(BARREL_A, abs=0.001)
    assert (len(ground_vias(str(tmp_path / "fit.kicad_pcb"), ROUND_U2)) + 1) * BARREL_A < 12.0


@needs_cli
def test_a_tab_with_one_thermal_hole_gets_barrels_beside_it(tmp_path):
    p, _ = fitted(tmp_path, SB.returning(tmp_path, amps=9.0, pad=(4.0, 4.0), thermal=0.3))
    r, out = p["returns"][0], str(tmp_path / "fit.kicad_pcb")
    assert (r["holes"], r["whole"], r["by_current"]) == (1, math.ceil(9.0 / BARREL_A), math.ceil(9.0 / BARREL_A) - 1)
    assert r["vias"] >= r["need"] >= r["by_current"] and (len(ground_vias(out, ROUND_U2)) + 1) * BARREL_A >= 9.0
    m = p["measured"]["GND@return"]
    assert m["met"] and m["via_max"] <= BARREL_A * 1.001 and not p["fail"] and not kicad(out)[0]


def test_a_return_that_was_not_measured_is_reported_as_not_checked(tmp_path):
    p = solve(tmp_path, SB.two_returns(tmp_path))[0]
    assert not [line for line in SP.report(p) if "NOT CHECKED" in line]                         # nothing measured yet: the plan says so itself
    p["measured"], p["met"] = {"VP": {"met": True, "why": "ok", "sets": []}}, ["VP"]            # a measurement that left the returns out
    assert "returns to GND: NOT CHECKED (U2, U5): their barrels and copper were not measured" in SP.report(p)
    assert "GND@return" not in p["met"]


def test_a_return_whose_ground_has_no_plane_says_so(tmp_path):
    made = SB.returning(tmp_path)
    p, _ = fitted(tmp_path, made)
    SP.final(str(tmp_path / "fit.kicad_pcb"), made[1], str(tmp_path), p)                         # a routed board: no ground on the planes of this file
    assert "GND@return" not in p["met"]
    assert "  no barrel of these returns ends on a plane of GND: no plane layer holds this ground where they stand" in SP.report(p)


def test_a_small_load_beside_a_large_one_does_not_ask_for_the_peak_of_the_whole_supply(tmp_path):
    """Every load of a supply declared its peak but one bias pin of 16 mA.  Its copper is that of the large load beside it, and it
    took the declared peak of that load away: the branch was sized for the fault current of the supply, 25 mm of copper for 0.3 A."""
    def needs(name, bias):
        (tmp_path / name).mkdir()
        board, c = SB.tree(tmp_path / name, unknown=bias)
        c["power"]["VP"].update(peak_a=25, peak_s=0.1)
        c["dcdrop"] = [r for r in c["dcdrop"] if r["to"] != "U9"] + ([dict(net="VP", to="U9", current_a=0.016)] if bias else [])
        for row, a in zip(c["dcdrop"], (12, 5, 2)):
            row["peak_a"] = a
        return [e["need"] for e in branches(solve(tmp_path / name, (board, c))[0])]

    assert needs("bias", True) == pytest.approx(needs("plain", False), abs=0.05)


@needs_cli
def test_filled_holes_may_stand_in_the_pads_of_a_supply_when_the_board_has_them(tmp_path):
    """Two tabs whose whole surroundings are taken: only the tabs themselves have room for vias.  With open holes nothing goes
    down there (the solder would run off); with filled and capped ones the supply is carried, every hole wholly inside its tab."""
    tabs = [(3.4, 11.5, 9.4, 18.5), (43.4, 11.5, 49.4, 18.5)]
    body = SB.power("U1", 10, 15, "VP") + SB.power("U2", 50, 15, "VP") + SB.keepout(29, 0.2, 31, 29.8, layers="F.Cu", vias="allowed")
    made = SB.make(tmp_path, body + "".join(SB.vias_only_in(t, far=20.0) for t in tabs), (60, 30)), SB.cons({"VP": ("U1", {"U2": 12.0})})
    assert solve(tmp_path, made)[0]["short"]
    made[1]["route"] = {"via_in_pad": True}
    p, _ = fitted(tmp_path, made)
    assert not p["short"] and not p["fail"] and p["measured"]["VP"]["met"]
    vias = [ln.split() for ln in open(tmp_path / "in.txt") if ln.startswith("INPAD")]
    assert len(vias) == 1 and not kicad(str(tmp_path / "fit.kicad_pcb"))[0]


def test_a_fault_may_heat_the_copper_more_than_a_load_does(tmp_path):
    """30 A that last until a fuse opens: at the rise of daily use they ask the copper of a 30 A load.  With `peak_rise_c` the
    peak is sized for that rise (IPC-2221 reckoned here), never below what the lasting current asks, and the text keeps both figures."""
    def need(name, **power):
        (tmp_path / name).mkdir()
        board, c = SB.two_parts(tmp_path / name)
        c["power"]["VP"].update(peak_a=30, peak_s=1e4, **power)
        p = solve(tmp_path / name, (board, c))[0]
        return branches(p)[0]["need"], SP._terminals(board, c)

    wide = lambda amps, rise: (amps / (0.024 * rise ** 0.44)) ** (1 / 0.725) / (1.378 * 2) * 0.0254                    # noqa: E731
    cool, hot, least = need("cool")[0], need("hot", peak_rise_c=40.0), need("least", peak_rise_c=4000.0)[0]
    assert cool == pytest.approx(wide(30, 10), rel=0.01) and hot[0] == pytest.approx(wide(30, 40), rel=0.01)
    assert least == pytest.approx(wide(12, 10), rel=0.02)
    assert any("peak 30 A" in text and "at peak_rise_c = 40 K it counts as 16.3 A" in text for _, text in hot[1][2]["currents"])
    assert any("peak_rise_c = 5" in text and "changes nothing" in text for _, text, _ in need("low", peak_rise_c=5.0)[1][1])


def test_a_load_with_its_own_peak_counts_it_by_the_same_rise(tmp_path):
    board, c = SB.tree(tmp_path)
    c["power"]["VP"].update(peak_a=25, peak_s=0.1, peak_rise_c=40.0)
    c["dcdrop"][0]["peak_a"], k = 30.0, (10 / 40) ** 0.44
    rows = [r.split() for r in SP.terminals(board, c)]
    assert [float(r[2]) for r in rows if r[0] == "PEAK"] == [pytest.approx(25 * k, abs=0.001)]
    assert [float(r[4]) for r in rows if r[0] == "LOAD" and len(r) > 4] == [pytest.approx(30 * k, abs=0.001)]


def test_the_copper_weight_is_read_with_a_fab_profile():
    """the profile is looked up by the number of layers; handing it their names stopped every board that names a profile."""
    from fluxplace import supplyplan as SP
    names = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    for profile in ("jlcpcb-standard", ["pcbway-standard", "jlcpcb-standard"]):
        oz, notes = SP.weights({"fab": {"profile": profile}}, names)
        assert set(oz) == set(names) and all(v > 0 for v in oz.values()) and notes


def test_the_copper_weight_of_a_named_stackup_profile_is_declared():
    from fluxplace import stackup as ST
    name, rows = next((n, [r for r in p["layers"] if r["type"] == "copper"]) for n, p in ST.PROFILES.items()
                      if all(r.get("weight_oz") for r in p["layers"] if r["type"] == "copper"))
    oz, notes = SP.weights({"stackup": {"profile": name}}, [r["name"] for r in rows])
    assert oz == {r["name"]: r["weight_oz"] for r in rows} and not notes


def test_a_load_named_by_one_pin_draws_its_current_once(monkeypatch):
    """`to = ["Q1.1"]` on a part with three pads on the supply gave every pad the whole current: 5 A became 15 A."""
    pads = [("J1", 0, 0, "", "1")] + [("Q1", 1, i, "", str(i + 1)) for i in range(3)]
    monkeypatch.setattr(PW, "_board_ctx", lambda *a: {"pads": {"VP": pads}, "b": None})
    monkeypatch.setattr(SP, "board_words", lambda *a: {})
    monkeypatch.setattr(SP, "_open_returns", lambda *a: [])
    c = {"power": {"VP": {"source": "J1", "max_current_ma": 5000, "pour": True}}, "dcdrop": [{"net": "VP", "from": "J1", "to": ["Q1.1"], "current_a": 5.0}]}
    load = lambda: [float(r.split()[3]) for r in SP._terminals("x", c)[0] if r.startswith("LOAD")]                  # noqa: E731
    assert load() == [5.0]
    c["dcdrop"][0]["to"] = ["Q1"]
    assert load() == [pytest.approx(5.0)]


def test_a_small_load_is_the_routers_before_routing_and_asked_for_after_it():
    one = lambda load, got, need=1.0: {"loads": load, "need_mm": need, "reached_mm": got, "met": got >= need}          # noqa: E731
    plan = {"edges": [{"net": "VP", "to": "U2"}]}
    got = {"VP": {"met": False, "why": "width", "via_over": 0, "sets": [one(["U2"], 2.0), one(["U3"], 0.0, 0.04), one(["U2", "U3"], 2.0)]}}
    SP._to_router(plan, got)
    assert got["VP"]["met"] and got["VP"]["router"] == ["U3"]
    short = {"VP": {"met": False, "why": "width", "via_over": 0, "sets": [one(["U2"], 0.0), one(["U3"], 0.0, 0.04)]}}
    SP._to_router(plan, short)
    assert not short["VP"]["met"] and short["VP"]["router"] == ["U3"]                 # a load the plan has a branch for is never excused
    bare = {"VP": {"met": False, "why": "width", "via_over": 0, "sets": [one(["U2"], 0.0)]}}
    SP._to_router({"edges": []}, bare)
    assert not bare["VP"]["met"] and "router" not in bare["VP"]                         # nor any load of a supply that has no plan


def test_a_load_its_own_track_carries_gets_no_branch(tmp_path):
    """0.34 A at the pin of a small regulator failed a whole supply, though the net's track carries it."""
    body = SB.power("U1", 10, 15, "VP") + SB.power("U2", 50, 15, "VP") + SB.power("U3", 30, 25, "VP")
    board, c = SB.make(tmp_path, body, (60, 30)), SB.cons({"VP": ("U1", {"U2": 12.0, "U3": 0.34})})
    txt = str(tmp_path / "in.txt")
    AR.export(board, txt, c)
    ends = lambda: {e["to"] for e in SP.plan(txt, board, c, str(tmp_path))["edges"]}                               # noqa: E731
    with open(txt) as f:
        rows = f.read().splitlines()
    for track, gets in ((0.02, {"U2", "U3"}), (0.3, {"U2"})):
        with open(txt, "w") as f:
            f.write("\n".join(" ".join(r.split()[:3] + [str(track)] + r.split()[4:]) if r.startswith("NET VP ") else r for r in rows) + "\n")
        assert ends() == gets, track


def _turns(log):
    return [ln for ln in log if ln.startswith("supplyplan: turn ")]


def test_no_order_is_tried_for_a_supply_that_falls_short_alone(tmp_path):
    """No copper gets to the load of SUP1, whichever supply is laid first: the search for a better order ends before it starts."""
    log = []
    p, _, _ = solve(tmp_path, SB.lanes(tmp_path, shut=True), log=log.append)
    assert p["short"] == ["SUP1"] and _turns(log) == [], log
    assert any("no more orders tried: 1 short, lacking 1.00, and each of them lacks as much alone" in ln for ln in log), log


def test_turns_that_gain_nothing_end_the_search(tmp_path):
    """Three supplies through one channel that holds two: alone each has room, so orders are tried, but there are only six."""
    log = []
    p, _, _ = solve(tmp_path, SB.lanes(tmp_path, amps=6.0, gap=3.0), log=log.append)
    assert len(p["short"]) == 1 and 1 <= len(_turns(log)) <= 5, log
    assert any("no more orders tried: 4 turns in a row gained nothing, 1 short" in ln for ln in log), log


def test_a_short_supply_says_what_keeps_it_from_its_width(tmp_path):
    """Per branch: its way is taken (by whom), no room even alone (how much, where), no room for its vias (how many, at which part)."""
    def why(name, made):
        d = tmp_path / name
        d.mkdir()
        p, _, _ = solve(d, made(d))
        assert [r["net"] for r in p["why"]] == p["short"] and all(ln in SP.report(p) for ln in SP.reasons(p))
        return p["why"][0]["cause"], SP.reasons(p)
    cause, (said, room) = why("taken", lambda d: SB.lanes(d, amps=6.0, gap=3.0))
    assert cause == "taken" and "room taken: alone on the board it gets its " in said and "its way is taken by SUP" in said, said
    assert "In3.Cu for supplies, " in room and "In2.Cu left to the signals" in room and "asked: about " in room, room
    cause, (said, _) = why("room", SB.neck)
    assert cause == "room" and "VP U1 -> U2: no room: alone on the board it gets " in said and "held by the board edge" in said, said
    cause, (said, _) = why("via", SB.no_vias)
    assert cause == "via" and "SUP1 U1 -> U2: no room for its vias: 0 of " in said and said.endswith(" of U2"), said
    p, _, _ = solve(tmp_path, SB.two_parts(tmp_path))
    assert p["why"] == [] and SP.reasons(p) == []
