"""drcguard.drc_json runs on a copy without the project's library table: KiCad's library checks are no findings there."""
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as g  # noqa: E402
from fluxplace import drcguard as DG  # noqa: E402


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="needs kicad-cli")
def test_a_footprint_from_a_library_the_copy_does_not_know_is_no_violation(tmp_path):
    b = g.board(tmp_path, g.fp("U1", 20, 20, [g.pad("1", 0, 0, "A"), g.pad("2", 2, 0, "B")], name="nolib:X"))
    raw = str(tmp_path / "raw.json")
    subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--format", "json", "-o", raw, b], capture_output=True, check=True)
    kinds = lambda j: {v["type"] for v in j["violations"]}                              # noqa: E731
    assert "lib_footprint_issues" in kinds(json.load(open(raw)))
    assert not any(k.startswith("lib_footprint") for k in kinds(DG.drc_json(b)))
