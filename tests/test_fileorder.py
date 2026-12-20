"""The readiness gate judges the design, not the order in which KiCad saved its footprints (it sorts them by random uuid)."""
import random

import pcbgen as g

from fluxplace import preroute as PR, routediag as RD


def test_congestion_and_score_do_not_depend_on_footprint_order(tmp_path):
    # equal distances everywhere (a 4 x 4 grid) in few, small cells: every tie decides which cell fills up
    parts = [g.two(f"R{i}", 20 + 4 * (i % 4), 20 + 4 * (i // 4), f"N{i % 5}", f"M{i % 3}") for i in range(16)]
    got = set()
    for seed in range(12):
        random.Random(seed).shuffle(parts)
        f, r = PR.run(RD.load(g.board(tmp_path, "".join(parts), name=f"b{seed}.kicad_pcb", outline=(15, 15, 40, 40))), {"preroute": {"utilisation": 0.25}})[:2]
        got.add((r["score"], tuple(sorted(x["msg"] for x in f if x["code"] in ("CONGESTION", "RATSNEST_CROSSINGS")))))
    assert len(got) == 1 and "CONGESTION" not in str(got) and "over capacity" in str(got)


def test_a_kicad_process_that_dies_once_is_asked_again(monkeypatch):
    from types import SimpleNamespace as NS

    from fluxplace import opengate as OG
    runs = [NS(returncode=-11, stdout="", stderr="crash"), NS(returncode=0, stdout='{"nets": {}}\n', stderr="")]
    monkeypatch.setattr(OG._procs, "run", lambda *a, **k: runs.pop(0))
    assert OG._helper("b.kicad_pcb", True) == {"nets": {}} and runs == []
