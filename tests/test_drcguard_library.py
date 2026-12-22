"""drcguard.drc_json runs on a copy without the project's library table: KiCad's library checks are no findings there."""
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbnew  # noqa: E402
from fluxplace import drcguard as DG  # noqa: E402
from test_pourtie_durable import board  # noqa: E402


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="needs kicad-cli")
def test_a_footprint_from_a_library_the_copy_does_not_know_is_no_violation(tmp_path):
    b = board(str(tmp_path / "b.kicad_pcb"))
    m = pcbnew.LoadBoard(b)
    for f in m.GetFootprints():
        f.SetFPID(pcbnew.LIB_ID("nolib", "X"))
    m.Save(b)
    raw = str(tmp_path / "raw.json")
    subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--format", "json", "-o", raw, b], capture_output=True, check=True)
    kinds = lambda j: {v["type"] for v in j["violations"]}                              # noqa: E731
    assert "lib_footprint_issues" in kinds(json.load(open(raw)))
    assert not any(k.startswith("lib_footprint") for k in kinds(DG.drc_json(b)))
