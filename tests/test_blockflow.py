"""End to end on a spec that replicates a block: templates, then the whole classic pipeline with the real router and kicad-cli.
What the unit tests cannot see: a command that reads the spec without expanding it, a stage that pulls one copy apart."""
import copy
import json
import os
import shutil
import subprocess
import sys

import pytest

pytest.importorskip("pcbnew")
import boardmake as M
from fluxplace import blockdef as BD, pipeline as PL, provenance as PV, routediag as RD, routerloc as RL

CLI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cli.py")
AMP = {"OUT": "1", "GND": "2", "INP": "3", "INN": "4", "VS": "5"}
TWO = {"A": "1", "B": "2"}
CONS = """[answers]
stackup = "generic-4l-1.6"
"rail-pour:+3V3" = "tree"
placement-sides = "front"
back-max-height = "none"
"power-source:+3V3" = "skip"
[blocks]
reviews = ["electrical"]
[fab]
min_track_mm = 0.15
min_clearance_mm = 0.15
[stackup]
planes = ["In1.Cu", "In2.Cu"]
profile = "generic-4l-1.6"
[power."+3V3"]
max_current_ma = 50
dcdrop_exempt = "fixture"
[placement]
fixed = ["J1", "J2"]
[placement.fixed_reason]
J1 = {reason = "enclosure", note = "fixture"}
J2 = {reason = "enclosure", note = "fixture"}
[placement.template.stage]
kind = "replicate"
source = "A"
at = {B = [48, 16, 0]}
[placement.heights]
"*" = 3.0
[route]
track_mm = 0.15
clearance_mm = 0.15
[ready.stage_off]
placetour = "fixture"
lookahead = "fixture"
trace-finish = "fixture"
"""


def block():
    """One gain stage: an amplifier, two feedback resistors, a bypass capacitor.  Fictional part numbers."""
    r = lambda ref: {"ref": ref, "value": "FIXTURE-R", "mpn": "FIXTURE-R", "lib": "Resistor_SMD", "fp": "R_0603_1608Metric", "pinmap": dict(TWO)}
    comps = [{"ref": "U1", "value": "FIXTURE-AMP", "mpn": "FIXTURE-AMP", "lib": "Package_TO_SOT_SMD", "fp": "SOT-23-5", "pinmap": dict(AMP)}, r("R1"), r("R2"),
             {"ref": "C1", "value": "100nF", "mpn": "FIXTURE-C", "lib": "Capacitor_SMD", "fp": "C_0603_1608Metric", "pinmap": dict(TWO)}]
    port = lambda d, shared=False: {"dir": d, "shared": shared, "domain": "analog", "limits": {"v_max": 5}}
    b = {"id": "fixture-gain", "version": "1.0", "owner": "fluxplace tests", "source": "tests/test_blockflow.py", "license": "MIT", "components": comps,
         "nets": {"VS": [["U1", "VS"], ["C1", "A"]], "GND": [["U1", "GND"], ["C1", "B"], ["R2", "B"]], "IN": [["U1", "INP"]],
                  "FB": [["U1", "INN"], ["R1", "A"], ["R2", "A"]], "OUT": [["U1", "OUT"], ["R1", "B"]]},
         "ports": {"VS": port("power", True), "GND": port("return", True), "IN": port("in"), "OUT": port("out")},
         "pinmaps": {c["ref"]: copy.deepcopy(c["pinmap"]) for c in comps}, "tests": [{"name": "gain", "kind": "separate", "pins": [["U1", "OUT"], ["U1", "INN"]]}],
         "reviews": {"electrical": {"status": "approved", "by": "tests", "evidence": "tests/test_blockflow.py"}}, "layout": {"anchor": "U1", "rotations": [0, 90, 180, 270]}}
    return dict(b, sha256=BD.digest(b))


def project(d):
    (d / "gain.json").write_text(json.dumps(block()))
    inst = lambda name, k: {"block": "gain.json", "instance": name, "refs": {"U1": f"U{k}", "R1": f"R{k}1", "R2": f"R{k}2", "C1": f"C{k}"},
                            "ports": {"VS": "+3V3", "GND": "GND", "IN": f"IN{k}", "OUT": f"OUT{k}"}}
    conn = lambda r, names: {"ref": r, "value": "HDR", "mpn": "FIXTURE-HDR", "lib": "Connector_PinHeader_2.54mm", "fp": "PinHeader_1x04_P2.54mm_Vertical",
                             "pinmap": {n: str(i + 1) for i, n in enumerate(names)}}
    spec = {"name": "fixture", "board": {}, "components": [conn(f"J{k}", ["+3V3", "GND", f"IN{k}", f"OUT{k}"]) for k in (1, 2)], "nets": {}, "replicate": [inst("A", 1), inst("B", 2)]}
    for k in (1, 2):
        for n in ("+3V3", "GND", f"IN{k}", f"OUT{k}"):
            spec["nets"].setdefault(n, []).append([f"J{k}", n])
    (d / "spec.json").write_text(json.dumps(spec))
    (d / "c.toml").write_text(CONS)
    s = BD.load_spec(str(d / "spec.json"))
    pos = {"J1": (6, 12, 0), "J2": (36, 12, 0), "U1": (18, 16, 0), "C1": (18, 12.5, 0), "R11": (23, 14.5, 90), "R12": (23, 18.5, 90)}
    pos.update({r: (46 + 5 * i, 30, 0) for i, r in enumerate(s["block_instances"]["B"]["refs"].values())})          # copy B starts as a row at the edge
    M.make(str(d / "b.kicad_pcb"), s, pos, (66, 36))
    return s


def run(d, *argv):
    r = subprocess.run([sys.executable, CLI, *argv], cwd=d, capture_output=True, text=True, timeout=900)
    return r.returncode, r.stdout + r.stderr


def shape(board, s):
    """{block ref: offset from copy A to copy B}, one value when the copies are the same shape."""
    P, a, b = RD.load(board)["parts"], s["block_instances"]["A"]["refs"], s["block_instances"]["B"]["refs"]
    return {(round(P[b[k]]["pos"][0] - P[a[k]]["pos"][0], 2), round(P[b[k]]["pos"][1] - P[a[k]]["pos"][1], 2)) for k in a}


def test_commands_see_every_instance_and_never_write_the_copies_back(tmp_path):
    project(tmp_path)
    rc, out = run(tmp_path, "modules", "b.kicad_pcb", "--spec", "spec.json", "--constraints", "c.toml")
    assert "not in the spec" not in out and rc == 0, out[-1500:]
    before = (tmp_path / "spec.json").read_bytes()
    with pytest.raises(SystemExit, match="nothing written"):
        BD.refuse_write(str(tmp_path / "spec.json"), "spec-sync")
    assert (tmp_path / "spec.json").read_bytes() == before


def test_two_copies_go_from_spec_to_a_routed_board(tmp_path):
    try:
        RL.resolve()
    except RuntimeError:
        pytest.skip("no router installed")
    if not shutil.which("kicad-cli"):
        pytest.skip("no kicad-cli")
    s = project(tmp_path)
    rc, out = run(tmp_path, "templates", "b.kicad_pcb", "--spec", "spec.json", "--constraints", "c.toml", "--out", "p.kicad_pcb")
    assert rc == 0 and len(shape(str(tmp_path / "p.kicad_pcb"), s)) == 1, out[-1500:]
    shutil.copy(tmp_path / "b.kicad_pro", tmp_path / "p.kicad_pro")
    rc, out = run(tmp_path, "pipeline", "p.kicad_pcb", "--workdir", "W", "--spec", "spec.json", "--constraints", "c.toml", "--flow", "classic",
                  "--no-api", "--allow-undocumented", "--route-budget", "240")
    st = json.loads((tmp_path / "W" / "state.json").read_text())["stages"]
    bad = [l for f in sorted((tmp_path / "W").glob("*/stage.log")) for l in f.read_text().splitlines() if " FAIL  " in l or l.startswith("  - ")]
    assert {k: v["verdict"] for k, v in st.items() if k != "review"} == {k: "pass" for k in PL.STAGES if k != "review"}, "\n".join(bad) or out[-3000:]
    assert "opens 0->0" in st["close"]["line"] or "opens" in st["close"]["line"] and "->0" in st["close"]["line"]
    assert len(shape(str(tmp_path / "W" / f"{PL.STAGES.index('silk') + 1}-silk" / "board.kicad_pcb"), s)) == 1                                   # still the same shape after every stage
    rows = json.loads((tmp_path / "W" / f"{PL.STAGES.index('review') + 1}-review" / "review.json").read_text())
    other = {f["code"] for f in rows if f["level"] == "FAIL"} - {"MPN_MISSING", "DATASHEET_MISSING", "PART_DATASHEET_MISSING"}
    assert not {c for c in other if c.startswith(("SPEC_", "BLOCK_", "UNROUTED", "PLACEMENT_"))}, other
    assert PV.breaks(str(tmp_path / "W"), PL.STAGES) == []
    assert "block:gain.json" in json.loads((tmp_path / "W" / "provenance.json").read_text())["stages"]["review"]["from"]["inputs"]
