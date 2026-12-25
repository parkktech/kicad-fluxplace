"""A DRC that skips KiCad's global footprint libraries reports the same board faults as one that reads them."""
import json
import os
import subprocess

import pytest

from fluxplace import drccache as DC
from fluxplace import drcguard as DG
from fluxplace import drclibs
from fluxplace import handroute as H
from tests import pcbgen as G

HEAD = '(kicad_pcb (version 20260206) (generator "pcbnew")\n(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
LIBRARY_PART = "Resistor_SMD:R_0603_1608Metric"       # a name of the global table: the library checks have something to say
FLAGS = ["pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors", "--refill-zones"]


def track(net, x0, y0, x1, y1):
    return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "F.Cu") (net "{net}"))\n'


def faulty_board(d):
    """two open connections, two tracks of different nets 0.05 mm apart, one footprint named after a library part"""
    body = (G.two("R1", 10, 10, "A", "B", name=LIBRARY_PART) + G.two("R2", 30, 10, "A", "B")
            + track("A", 10.5, 12, 20, 12) + track("C", 10.5, 12.25, 20, 12.25))
    p = os.path.join(str(d), "b.kicad_pcb")
    open(p, "w").write(HEAD + '(gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))\n' + body + ")\n")
    open(p[:-len("pcb")] + "pro", "w").write("{}")
    return p


def kicad_report(board, env):
    out = board + ".report.json"
    subprocess.run(["kicad-cli", *FLAGS, "-o", out, board], env=env, capture_output=True, check=False)
    return json.load(open(out))


def faults(report):
    """what a report says about the board itself: every line but the two library checks, in a fixed order.
    The fixture's items carry no uuid in the file: KiCad makes up new ones at each load and orders the two items of a line
    by them, so the uuid is left out and the items are sorted."""
    def line(v):
        items = sorted(json.dumps({k: w for k, w in i.items() if k != "uuid"}, sort_keys=True) for i in v.get("items", []))
        return json.dumps(dict(v, items=items), sort_keys=True)
    return (sorted(line(v) for v in report["violations"] if v["type"] not in drclibs.CHECKS),
            sorted(line(u) for u in report["unconnected_items"]))


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    board = faulty_board(tmp_path_factory.mktemp("drclibs"))
    return board, kicad_report(board, dict(os.environ))


def spy(monkeypatch, module):
    """record the environment of every kicad-cli the module starts"""
    seen, real = [], module._procs.run

    def run(cmd, **kw):
        seen.append(kw.get("env"))
        return real(cmd, **kw)
    monkeypatch.setattr(module._procs, "run", run)
    return seen


def test_the_board_has_faults_to_compare(case):
    violations, opens = faults(case[1])
    assert any('"clearance"' in v for v in violations) and len(opens) >= 2


def test_same_faults_without_the_global_libraries(case):
    board, full = case
    assert faults(kicad_report(board, drclibs.env())) == faults(full)


def test_drc_json_skips_the_libraries_and_agrees(case, monkeypatch):
    board, full = case
    seen = spy(monkeypatch, DG)
    report = DG.drc_json(board)
    assert seen and all(drclibs.skipped(e) for e in seen)
    assert not [v for v in report["violations"] if v["type"] in drclibs.CHECKS]
    assert faults(report)[1] == faults(full)[1]
    assert {v["type"] for v in report["violations"]} == {json.loads(v)["type"] for v in faults(full)[0]}


def test_open_nets_report_skips_the_libraries_and_agrees(case, monkeypatch):
    board, full = case
    seen = spy(monkeypatch, H)
    report = H._drc_raw(board)
    assert seen and all(drclibs.skipped(e) for e in seen)
    assert not [v for v in report["violations"] if v["type"] in drclibs.CHECKS]
    assert faults(report) == faults(full)


def test_cache_keeps_the_two_kinds_of_report_apart(case, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_DRC_CACHE", "1")
    cmd = ["kicad-cli", *FLAGS, "-o", case[0] + ".q.json", case[0]]
    plain, quiet = DC.question(cmd), DC.question(cmd, None, drclibs.env())
    assert plain and quiet and plain[0] != quiet[0]
    assert DC.question(cmd, None, {"PATH": os.environ["PATH"]})[0] == plain[0]


def test_env_changes_only_the_library_variables(monkeypatch):
    e = drclibs.env({"A": "1", "KICAD10_FOOTPRINT_DIR": "/somewhere"})
    assert e["A"] == "1" and e["KICAD10_FOOTPRINT_DIR"] == drclibs.nowhere() and not os.path.exists(drclibs.nowhere())
    assert drclibs.skipped(e) and not drclibs.skipped(None) and not drclibs.skipped({"KICAD10_FOOTPRINT_DIR": "/somewhere"})
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", drclibs.nowhere())          # no environment given = the child inherits this one
    assert drclibs.skipped(None)


def test_without_checks_drops_only_the_library_checks():
    report = {"violations": [{"type": "clearance"}, {"type": "lib_footprint_issues"}, {"type": "lib_footprint_mismatch"}]}
    assert drclibs.without_checks(report)["violations"] == [{"type": "clearance"}]
    assert drclibs.without_checks({}) == {}
