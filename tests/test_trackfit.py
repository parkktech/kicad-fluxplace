"""The fit pass after the router: what KiCad's report asks for, and that a board never comes out worse."""
import json
import os
import re
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcbgen as PG                                                     # noqa: E402
from test_autoroute import make                                         # noqa: E402
from fluxplace import drcguard as DG, trackfit as TF                    # noqa: E402

needs_cli = pytest.mark.skipif(not shutil.which("kicad-cli"), reason="no kicad-cli")


def seg(x1, y1, x2, y2, w, net):
    return f'(segment (start {x1} {y1}) (end {x2} {y2}) (width {w}) (layer "F.Cu") (net "{net}"))\n'


def board(tmp_path, wall=()):
    """Net A on a track of 0.15 mm where its class asks for 0.3; `wall`: tracks of B beside it."""
    body = PG.two("R1", 10, 10, "A", "B") + PG.two("R2", 30, 10, "C", "A")
    b = make(tmp_path, body, (40, 20), layers=2)
    import pcbnew
    P = {(f.GetReference(), p.GetNetname()): (p.GetPosition().x / 1e6, p.GetPosition().y / 1e6) for f in pcbnew.LoadBoard(b).GetFootprints() for p in f.Pads()}
    (ax, ay), (bx, by) = P["R1", "A"], P["R2", "A"]
    t = open(b).read().rstrip()
    t = t[:-1] + seg(ax, ay, ax, 15, 0.15, "A") + seg(ax, 15, bx, 15, 0.15, "A") + seg(bx, 15, bx, by, 0.15, "A") + "".join(wall) + ")\n"
    open(b, "w").write(t)
    cls = {"name": "Default", "clearance": 0.15, "track_width": 0.3, "via_diameter": 0.5, "via_drill": 0.25}
    json.dump({"board": {"design_settings": {"rules": {"min_clearance": 0.15, "min_track_width": 0.15}}}, "net_settings": {"classes": [cls]}},
              open(b[:-len("kicad_pcb")] + "kicad_pro", "w"))
    open(b[:-len("kicad_pcb")] + "kicad_dru", "w").write('(version 1)\n(rule "wide" (constraint track_width (min 0.25mm)))\n')
    return b


def widths(path):
    return [float(w) for w, n in re.findall(r'\(segment.*?\(width ([\d.]+)\).*?\(net "([^"]+)"\)', open(path).read(), re.S) if n == "A"]


def test_what_the_report_asks_for():
    v = lambda t, text, *items: {"type": t, "description": text, "items": [{"description": i, "uuid": str(k)} for k, i in enumerate(items)]}   # noqa: E731
    d = {"violations": [v("track_width", "Track width (rule 'w' min width 0.2000 mm; actual 0.1800 mm)", "Track [P] on F.Cu"),
                        v("skew_out_of_range", "(max skew 0.5 mm; actual -0.7 mm; target 10 mm)", "Track [Q] on F.Cu"),
                        v("starved_thermal", "", "Zone [GND] on In1.Cu", "PTH pad 5 [GND] of J7"), v("clearance", "", "Track [R] on F.Cu")]}
    w = TF.wants(d)
    assert w["width"] == {"P": 0.2} and w["length"] == {"Q": pytest.approx(0.75)} and w["solid"] == ["1"]


@needs_cli
def test_a_thin_track_gets_the_width_of_its_net(tmp_path):
    b, out = board(tmp_path), str(tmp_path / "fit.kicad_pcb")
    assert any(v["type"] == "track_width" for v in DG.drc_json(b)["violations"])
    r = TF.fit(b, out, {}, {})
    assert r["kept"] and min(widths(out)) >= 0.3 - 1e-6
    assert os.path.exists(str(tmp_path / "fit.kicad_dru"))               # judged by the same rules
    assert not any(v["type"] in ("track_width", "clearance") for v in DG.drc_json(out)["violations"])


@needs_cli
def test_no_track_is_widened_into_its_neighbour(tmp_path):
    b, out = board(tmp_path, [seg(12, 15.35, 28, 15.35, 0.15, "B"), seg(12, 14.65, 28, 14.65, 0.15, "B")]), str(tmp_path / "fit.kicad_pcb")
    TF.fit(b, out, {}, {})
    had, got = (DG.keys_from_report(DG.drc_json(x), unconnected=False)[0] for x in (b, out))
    assert not any("clearance" in str(k) for k in DG.new_keys(had, got)), DG.new_keys(had, got)


@needs_cli
def test_loose_ends_are_left_on_a_board_with_many_connections_open(tmp_path, monkeypatch):
    """Every step of taking loose ends away costs a full check. On a large board with thousands of connections open that took half an hour,
    for tracks that the next run lays again. With few open they are still taken away."""
    from fluxplace import tracefinish as TX
    b, out, said = board(tmp_path, [seg(5, 5, 8, 5, 0.3, "B")]), str(tmp_path / "fit.kicad_pcb"), []
    was = TX.clean
    monkeypatch.setattr(TX, "clean", lambda *a, **k: (said.append(1), was(*a, **k))[1])
    TF.fit(b, out, {}, {})
    assert said == [1]
    monkeypatch.setattr(TF, "MANY_OPEN", 0)                               # B and C are open on this board
    TF.fit(b, out, {}, {})
    assert said == [1]
