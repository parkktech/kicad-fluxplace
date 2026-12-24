"""Heavy supplies are solved before any signal is routed: width per branch from its own current, layers in parallel with the vias
that make them share, area from the plane that may give it with the ground left whole, parts to move when a placement cannot
carry the current, and a last resort only when no layout can."""
import filecmp
import json
import os
import shutil
import subprocess

import pytest

import supplyboards as SB
from fluxplace import autoroute as AR, supplyplan as SP

pytestmark = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")


@pytest.fixture(scope="session")
def engine(tmp_path_factory):
    return SP.binary(cache=str(tmp_path_factory.mktemp("engine")))


@pytest.fixture(autouse=True)
def _built_once(monkeypatch, engine):
    """The tests' cache is a new folder per test: the engine is built once per session instead."""
    monkeypatch.setattr(SP, "binary", lambda cache=None: engine)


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


def test_the_large_board_meets_every_supply_when_the_parts_stand_together(tmp_path):
    p, _, _ = solve(tmp_path, SB.big(tmp_path, near=True))
    loaded = {n: d for n, d in p["nets"].items() if d["amps"] > 0}
    assert len(loaded) == 6 and not p["short"] and not p["moves"] and not p["last_resort"]
    assert p["nets"]["VBAT"]["carried"] == pytest.approx(48.0, abs=0.01)
    assert all(g["pieces"] == 1 for g in p["ground"])
    assert [n for n, _ in p["missing"]] == ["VD"]
    assert p["secs"] < 60
