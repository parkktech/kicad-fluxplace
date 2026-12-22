"""Phase 1c critroute: critical picks, packet keys and size, action validation, lay/keep rules, stage verdicts. Fakes only."""
import json, os, sys, types
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import critroute as CR, gaps, handroute as HR, netclass as NC, routediag as RD, density as DS


def _conn(net, i, layer="F.Cu"):
    a = {"kind": "pad", "x": 10.0 + i, "y": 20.0, "layer": layer}
    b = {"kind": "pad", "x": 30.0 + i, "y": 25.0, "layer": layer}
    return {"net": net, "a": a, "b": b, "rules": {"class": "Default", "width": 0.2, "clearance": 0.2,
                                                    "via_dia": 0.6, "via_drill": 0.3}}


def test_critical_picks_rf_clock_and_listed_open_only(monkeypatch):
    cls = {"BT1_RF": {"class": "rf", "reason": "rf budget"}, "XTAL_IN": {"class": "clock", "reason": "clk"},
           "GND": {"class": "power", "reason": ""}, "EXTRA": {"class": "plain", "reason": ""},
           "CLOSED_RF": {"class": "rf", "reason": ""}}
    monkeypatch.setattr(NC, "classify", lambda B, cons, spec: cls)
    monkeypatch.setattr(RD, "load", lambda board: {})
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None: {"connections": [
        _conn("BT1_RF", 0), _conn("XTAL_IN", 1), _conn("EXTRA", 2), _conn("GND", 3)]})
    cons = {"critroute": {"nets": ["EXTRA", "NOT_THERE"]}}
    got = CR.critical("b.kicad_pcb", cons, None)
    assert [r["net"] for r in got] == ["BT1_RF", "XTAL_IN", "EXTRA"]          # rf, clock, listed; closed rf skipped
    assert [r["class"] for r in got] == ["rf", "clock", "plain"]


def test_crystal_nets_are_tried_before_rf_and_other_clocks(monkeypatch):
    cls = {"BT1_RF": {"class": "rf", "reason": "rf budget"}, "MCLK": {"class": "clock", "reason": "active oscillator"},
           "XTAL1": {"class": "clock", "reason": "crystal/oscillator"}}
    monkeypatch.setattr(NC, "classify", lambda B, cons, spec: cls)
    monkeypatch.setattr(RD, "load", lambda board: {})
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None: {"connections": [_conn(n, i) for i, n in enumerate(cls)]})
    assert [r["net"] for r in CR.critical("b.kicad_pcb", {}, None)] == ["XTAL1", "BT1_RF", "MCLK"]


def test_packet_keys_and_size(monkeypatch):
    monkeypatch.setattr(NC, "classify", lambda B, cons, spec: {"BT1_RF": {"class": "rf", "reason": "rf budget"}})
    monkeypatch.setattr(RD, "load", lambda board: {})
    conns = [_conn("BT1_RF", i) for i in range(8)]
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None: {"connections": conns})
    monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, constraints=None, **kw: {
        "found": False, "reason": "x" * 500})
    monkeypatch.setattr(DS, "compute", lambda B, cons, spec: {"regions": [
        {"side": "F", "x": 12.0, "y": 18.0, "util": 1.2}, {"side": "B", "x": 500.0, "y": 500.0, "util": 0.9}]})
    monkeypatch.setattr(gaps, "signal_layers", lambda board: ["F.Cu", "B.Cu"])
    p = CR.packet("b.kicad_pcb", "BT1_RF", {}, None)
    assert set(p) == {"v", "net", "class", "reason", "conns", "rules", "layers", "hot", "try", "ask"}
    assert p["v"] == 1 and p["class"] == "rf" and p["ask"] == CR.ASK
    assert set(p["conns"][0]) == {"i", "a", "b", "layers_a", "layers_b"} and len(p["conns"]) == 6
    assert p["rules"] == {"width": 0.2, "clearance": 0.2, "via": [0.6, 0.3]}
    assert p["hot"] == [{"side": "F", "x": 12.0, "y": 18.0, "util": 1.2}]          # far region dropped
    assert p["try"]["found"] is False and len(p["try"]["reason"]) <= 200
    assert len(json.dumps(p).encode()) <= CR.PACKET_MAX


def test_load_actions_drops_bad_entries(tmp_path):
    f = tmp_path / "actions.json"
    f.write_text(json.dumps({
        "order": ["BT1_RF", "NOPE"],
        "nets": {"BT1_RF": {"layers": ["B.Cu", "Bad.Cu"], "avoid": [[1, 2, 3], [1, 2], [1, 2, 0], [5, 5, 1, 9]],
                            "why": "keep pocket"}},
        "tokens": 42}), encoding="utf-8")
    a = CR.load_actions(str(f), nets=["BT1_RF", "XTAL_IN"], layers=["F.Cu", "B.Cu"])
    assert a["order"] == ["BT1_RF"]
    assert a["nets"]["BT1_RF"]["layers"] == ["B.Cu"]
    assert a["nets"]["BT1_RF"]["avoid"] == [[1.0, 2.0, 3.0]]
    assert a["tokens"] == 42
    f.write_text(json.dumps({"nets": {"GHOST": {"layers": ["F.Cu"]}}}))
    assert CR.load_actions(str(f), nets=["BT1_RF"], layers=["F.Cu"])["nets"] == {}
    assert CR.load_actions(str(tmp_path / "missing.json")) is None
    many = {"nets": {"BT1_RF": {"avoid": [[i, i, 1] for i in range(9)]}}}
    f.write_text(json.dumps(many))
    assert len(CR.load_actions(str(f), nets=["BT1_RF"])["nets"]["BT1_RF"]["avoid"]) == CR.MAX_AVOID


def _fake_board(monkeypatch, opens_good, shorts_bad=()):
    """open_nets reports one BT1_RF connection until a board is laid that closes it; measure reads the fake state."""
    closed = set()
    lays = []

    def open_nets(board, constraints=None, **kw):
        conns = [] if board in closed else [_conn("BT1_RF", 0)]
        return {"connections": conns}

    def suggest(board, net, conn=None, constraints=None, layers=None, avoid=None, **kw):
        return {"found": True, "path": "P", "length_mm": 4.0, "reason": ""}

    def lay(board, net, path, out=None, constraints=None, lock=False, **kw):
        lays.append({"lock": lock, "out": out, "board": board})
        with open(out, "w") as fh:
            fh.write("x")
        if opens_good:
            closed.add(out)
        return {"accepted": True}

    def measure(path, kicad_cli="kicad-cli"):
        if path in closed:
            return {"opens": 0, "shorts": 1 if path in shorts_bad else 0}
        return {"opens": 1, "shorts": 0}

    monkeypatch.setattr(HR, "open_nets", open_nets)
    monkeypatch.setattr(HR, "suggest", suggest)
    monkeypatch.setattr(HR, "lay", lay)
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: None)
    monkeypatch.setattr(gaps, "measure", measure)
    monkeypatch.setattr(gaps, "signal_layers", lambda board: ["F.Cu", "B.Cu"])
    return lays


def test_apply_keeps_locked_path_that_lowers_opens(tmp_path, monkeypatch):
    lays = _fake_board(monkeypatch, opens_good=True)
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    out = str(tmp_path / "out" / "board.kicad_pcb")
    os.makedirs(os.path.dirname(out))
    acts = {"order": [], "nets": {"BT1_RF": {"layers": ["B.Cu"], "avoid": [(1.0, 2.0, 3.0)]}}, "tokens": 0}
    res = CR.apply(board, out, acts, None, {}, str(tmp_path / "attempts.jsonl"),
                   crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert lays and lays[0]["lock"] is True
    assert res["board"] == out and os.path.exists(out) and res["open_nets"] == []
    assert res["kept"][0]["net"] == "BT1_RF"
    lines = [json.loads(l) for l in open(tmp_path / "attempts.jsonl")]
    assert lines[0]["stage"] == "critroute" and lines[0]["method"] == "suggest+lay" and lines[0]["result"] == "kept"


def test_apply_drops_path_that_raises_shorts(tmp_path, monkeypatch):
    _fake_board(monkeypatch, opens_good=True)
    seen = {}
    monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, constraints=None, layers=None, avoid=None, **kw:
                        seen.update(layers=layers, avoid=avoid) or {"found": True, "path": "P", "length_mm": 1.0})
    monkeypatch.setattr(gaps, "measure", lambda path, kicad_cli="kicad-cli": (
        {"opens": 0, "shorts": 2} if "critroute" in os.path.basename(path) else {"opens": 1, "shorts": 0}))
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    out = str(tmp_path / "board.kicad_pcb")
    acts = {"order": ["BT1_RF"], "nets": {"BT1_RF": {"layers": ["B.Cu"], "avoid": [(1.0, 2.0, 3.0)]}}}
    res = CR.apply(board, out, acts, None, {}, str(tmp_path / "attempts.jsonl"),
                   crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert res["kept"] == [] and res["board"] == board and not os.path.exists(out)
    assert seen["layers"] == ["B.Cu"] and seen["avoid"] == [(1.0, 2.0, 3.0)]
    assert not [f for f in os.listdir(tmp_path) if "critroute" in f]          # scratch board removed
    assert json.loads(open(tmp_path / "attempts.jsonl").readline())["result"] == "dropped"


class _Ctx:
    def __init__(self, d, cons=None):
        self.d, self.cons, self.spec, self.cons_path = d, cons or {}, None, None

    def dir(self, n, name):
        p = os.path.join(self.d, f"{n}-{name}")
        os.makedirs(p, exist_ok=True)
        return p


def test_stage_packets_without_actions_and_defaults_in_off_mode(tmp_path, monkeypatch):
    crit = [{"net": "BT1_RF", "class": "rf", "reason": ""}]
    monkeypatch.setattr(CR, "critical", lambda board, cons, spec, cons_path=None: crit)
    monkeypatch.setattr(CR, "packet", lambda board, net, cons, spec, cons_path=None, **kw: {"v": 1, "net": net})
    monkeypatch.setattr(NC, "classify", lambda B, cons, spec: {})
    monkeypatch.setattr(RD, "load", lambda board: {})
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None: {"connections": []})
    monkeypatch.setattr(gaps, "copper_layers", lambda board: ["F.Cu", "B.Cu"])
    seen = {}

    def fake_apply(board, out, acts, cons_path, cons, attempts, log=None, crit=None):
        seen["acts"] = acts
        return {"board": board, "kept": [], "tried": 0, "open_nets": [], "lines": []}
    monkeypatch.setattr(CR, "apply", fake_apply)
    c = _Ctx(str(tmp_path / "w"), {"ai": {"answer": "required"}})
    res = CR.stage(c, 3, "b.kicad_pcb")
    assert res["verdict"] == "packets" and "acts" not in seen
    assert os.path.exists(os.path.join(c.dir(3, "critroute"), "ai", "BT1_RF.packet.json"))
    c2 = _Ctx(str(tmp_path / "w2"), {"ai": {"mode": "off"}})
    res = CR.stage(c2, 3, "b.kicad_pcb")
    assert seen["acts"] is None and res["verdict"] == "pass"




def test_refused_lay_is_a_dropped_try_not_a_measure_of_the_empty_slot(tmp_path, monkeypatch):
    """W30 root cause: a refused lay writes nothing, so `tmp` stayed the empty mkstemp slot and measure() of it read
    "Unexpected end of input" (6 of 12 tries). A refusal is its own result and the slot is never measured."""
    _fake_board(monkeypatch, opens_good=True)
    monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, constraints=None, layers=None, avoid=None, **kw:
                        {"found": True, "path": "P", "length_mm": 1.0})
    monkeypatch.setattr(HR, "lay", lambda *a, **kw: {"accepted": False, "reason": "new DRC violation(s): 1"})
    measured = []
    monkeypatch.setattr(gaps, "measure", lambda path, kicad_cli="kicad-cli": measured.append(path) or
                        ({"opens": 1, "shorts": 0} if "critroute" not in path else (_ for _ in ()).throw(
                            RuntimeError("Unexpected end of input"))))
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    out = str(tmp_path / "board.kicad_pcb")
    res = CR.apply(board, out, {"order": ["BT1_RF"], "nets": {}}, None, {}, str(tmp_path / "attempts.jsonl"),
                   crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert not [p for p in measured if "critroute" in p]
    rec = json.loads(open(tmp_path / "attempts.jsonl").readline())
    assert rec["result"] == "refused" and "new DRC violation" in rec["why"]
    assert res["kept"] == [] and not [f for f in os.listdir(tmp_path) if "critroute" in f]


def test_rf_net_is_laid_at_its_impedance_width_on_an_outer_layer(tmp_path, monkeypatch):
    from fluxplace import rfroute as RFR
    seen = {}
    lays = _fake_board(monkeypatch, opens_good=True)
    monkeypatch.setattr(gaps, "signal_layers", lambda board: ["F.Cu", "In2.Cu", "In3.Cu", "B.Cu"])
    monkeypatch.setattr(RFR, "widths", lambda board, cons, nets, layers: {n: {"w": 0.368, "layers": {}} for n in nets})
    monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, constraints=None, layers=None, avoid=None, width=None, **kw:
                        seen.update(layers=layers, width=width) or {"found": True, "path": "P", "length_mm": 4.0})
    monkeypatch.setattr(HR, "lay", lambda board, net, path, out=None, constraints=None, lock=False, width=None, **kw:
                        seen.update(lay_width=width) or {"accepted": False, "reason": "x"})
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    CR.apply(board, str(tmp_path / "o.kicad_pcb"), {"order": [], "nets": {"BT1_RF": {"layers": ["In2.Cu", "F.Cu"]}}, "tokens": 0},
             None, {}, str(tmp_path / "a.jsonl"), crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert seen["layers"] == ["F.Cu"] and seen["width"] == 0.368 and seen["lay_width"] == 0.368     # an AI-suggested inner layer is dropped for RF


def test_suggest_gets_the_connection_record_critroute_chose(tmp_path, monkeypatch):
    """kicad-cli lists the unconnected items in a different order on each call: an index into a second listing solved a connection of
    ANOTHER net (W43), so the try carries the record itself."""
    lays = _fake_board(monkeypatch, opens_good=True)
    seen = {}
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: "M")
    monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, constraints=None, rec=None, M=None, via_cost=2.0, **kw:
                        seen.update(rec=rec, M=M, via_cost=via_cost) or {"found": False, "reason": "x"})
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    CR.apply(board, str(tmp_path / "o.kicad_pcb"), None, None, {}, str(tmp_path / "a.jsonl"), crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert seen["rec"]["net"] == "BT1_RF" and seen["M"] == "M" and seen["via_cost"] == CR.RF_VIA_COST


def test_scratch_names_do_not_grow_with_every_kept_path(tmp_path, monkeypatch):
    """W43: the scratch board was named from the last kept board, one tag longer per kept path: ENAMETOOLONG after ~14 paths."""
    state = {"n": 0}
    names = []
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: None)
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [_conn("BT1_RF", state["n"])] if state["n"] < 30 else []})
    monkeypatch.setattr(HR, "suggest", lambda *a, **kw: {"found": True, "path": "P", "length_mm": 1.0})

    def lay(board, net, path, out=None, **kw):
        names.append(len(os.path.basename(out)))
        open(out, "w").write("x")
        state["n"] += 1
        return {"accepted": True}
    monkeypatch.setattr(HR, "lay", lay)
    monkeypatch.setattr(gaps, "measure", lambda p, kicad_cli="kicad-cli": {"opens": 100 - state["n"], "shorts": 0})
    monkeypatch.setattr(gaps, "signal_layers", lambda b: ["F.Cu", "B.Cu"])
    board = str(tmp_path / "in.kicad_pcb")
    open(board, "w").write("b")
    CR.apply(board, str(tmp_path / "o.kicad_pcb"), None, None, {}, str(tmp_path / "a.jsonl"), crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    assert len(names) == 30 and max(names) < 60


def test_try_order_is_canonical_across_runs(tmp_path, monkeypatch):
    """B11 / ledger 2026-11-25: kicad-cli lists the open connections in a different order per call; the tried-path list is the same."""
    import random

    def run(seed):
        conns = [_conn("BT1_RF", i) for i in range(6)] + [_conn("XTAL_IN", 100 + i) for i in range(3)]
        rnd, tried = random.Random(seed), []
        monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": rnd.sample(conns, len(conns))})
        monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: None)
        monkeypatch.setattr(HR, "suggest", lambda board, net, conn=None, rec=None, **kw:
                            tried.append((net, rec["a"]["x"], rec["b"]["x"])) or {"found": False, "reason": "no path"})
        monkeypatch.setattr(gaps, "measure", lambda path, kicad_cli="kicad-cli": {"opens": 9, "shorts": 0})
        monkeypatch.setattr(gaps, "signal_layers", lambda board: ["F.Cu", "B.Cu"])
        board = str(tmp_path / f"b{seed}.kicad_pcb")
        open(board, "w").write("base")
        CR.apply(board, str(tmp_path / f"o{seed}.kicad_pcb"), None, None, {}, str(tmp_path / f"a{seed}.jsonl"),
                 crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}, {"net": "XTAL_IN", "class": "clock", "reason": ""}])
        return tried
    r1, r2, r3 = run(1), run(2), run(3)
    # k11: every search step per connection; an RF net on each outer layer alone, then on both
    assert len(r1) == (6 * 3 + 3) * len(CR.SEARCH) and r1 == r2 == r3
    r1 = r1[::3 * len(CR.SEARCH)]
    assert r1[:6] == sorted(r1[:6], key=lambda t: t[1])                              # by endpoint coordinates within a net


def test_apply_emits_a_progress_event_per_connection():
    """route-10 critroute 2026-11-27: 11+ min with no event fired the stall alarm; each connection try is a progress event."""
    import inspect
    from fluxplace import critroute as CR
    src = inspect.getsource(CR._route)
    assert 'EV.emit("progress", "critroute"' in src and src.index('EV.emit("progress", "critroute"') < src.index("for r in search(")


def test_length_findings_warn_over_budget_fail_only_when_listed_hard(monkeypatch):
    from fluxplace import budget as BG
    monkeypatch.setattr(BG, "routed_length", lambda B, net: {"A": 45.2, "B": 30.0, "C": None, "D": 45.2}[net])
    cls = {n: {"budget": 38.0, "drops": 2, "pads": 2, "override_reason": "link budget"} for n in "ABCD"}
    cls["D"]["budget"] = None
    f = CR.length_findings({}, cls, ["A", "B", "C", "D"])
    assert [(x["net"], x["level"], x["value"], x["limit"]) for x in f] == [("A", "WARN", 45.2, 38.0)]
    f = CR.length_findings({}, cls, ["A"], {"critroute": {"hard": ["A"]}})
    assert f[0]["level"] == "FAIL"


_XT = """(kicad_pcb
	(segment (start 1 1) (end 2 1) (width 0.127) (locked yes) (layer "F.Cu") (net "XT1") (uuid "00000000-0000-0000-0000-000000000001"))
	(via (at 3 1) (size 0.46) (drill 0.2) (locked yes) (layers "F.Cu" "B.Cu") (net "XT2") (uuid "00000000-0000-0000-0000-000000000002"))
	(segment (start 5 5) (end 6 5) (width 0.15) (layer "F.Cu") (net "SIG") (uuid "00000000-0000-0000-0000-000000000003"))
)
"""


def test_clean_start_removes_all_copper_of_the_named_nets_only(tmp_path):
    """W16 route-11 resume-3: HUB_XTAL2 routed 20.6 mm for 5.7 mm of pad distance, because the locked fan-out lane of HUB_XTAL1
    crossed its direct path and its own lane led inward to a via. A crystal net starts from its pads."""
    board = str(tmp_path / "board.kicad_pcb")
    open(board, "w").write(_XT)
    open(str(tmp_path / "board.kicad_pro"), "w").write("{}")
    tmp, n = CR.clean_start(board, ["XT1", "XT2"])
    text = open(tmp).read()
    assert n == 2 and '"XT1"' not in text and '"XT2"' not in text and '(net "SIG")' in text
    assert "critroute" in os.path.basename(tmp) and os.path.exists(os.path.splitext(tmp)[0] + ".kicad_pro")
    assert CR.clean_start(board, ["ABSENT"]) == (None, 0)


def _lineage_board(monkeypatch, tmp_path, clean_lays_ok):
    """Fake board state per path: open nets + whether the path descends from the clean-start copy. A lay closes its net; on a
    clean-start descendant it is refused unless `clean_lays_ok`."""
    st, lays = {}, []
    board = str(tmp_path / "board.kicad_pcb")
    open(board, "w").write("base")
    st[board] = {"open": {"XT1", "BT1_RF"}, "clean": False}

    def clean_start(b, nets):
        p = str(tmp_path / "board.critroute0.x.kicad_pcb")
        open(p, "w").write("clean")
        st[p] = {"open": set(st[b]["open"]), "clean": True}
        return p, 3

    def open_nets(b, constraints=None, **kw):
        return {"connections": [_conn(n, i) for i, n in enumerate(sorted(st[b]["open"]))]}

    def lay(b, net, path, out=None, **kw):
        lays.append((net, st[b]["clean"]))
        if st[b]["clean"] and not clean_lays_ok:
            return {"accepted": False, "reason": "blocked"}
        open(out, "w").write("x")
        st[out] = {"open": st[b]["open"] - {net}, "clean": st[b]["clean"]}
        return {"accepted": True}

    monkeypatch.setattr(CR, "clean_start", clean_start)
    monkeypatch.setattr(HR, "open_nets", open_nets)
    monkeypatch.setattr(HR, "suggest", lambda b, net, **kw: {"found": True, "path": f"P{kw.get('pitch')}{kw.get('margin')}", "length_mm": 4.0})
    monkeypatch.setattr(HR, "lay", lay)
    monkeypatch.setattr(HR, "_model", lambda b, cons=None, **kw: None)
    monkeypatch.setattr(gaps, "measure", lambda p, **kw: {"opens": len(st[p]["open"]), "shorts": 0})
    monkeypatch.setattr(gaps, "signal_layers", lambda b: ["F.Cu", "B.Cu"])
    monkeypatch.setattr("fluxplace.rfroute.widths", lambda *a, **k: {})
    crit = [{"net": "XT1", "class": "clock", "reason": NC.TOTAL_COPPER[0]}, {"net": "BT1_RF", "class": "rf", "reason": ""}]
    out = str(tmp_path / "out" / "board.kicad_pcb")
    os.makedirs(os.path.dirname(out))
    return board, out, crit, lays


def test_crystal_nets_are_routed_from_a_clean_start_and_released(tmp_path, monkeypatch):
    board, out, crit, lays = _lineage_board(monkeypatch, tmp_path, clean_lays_ok=True)
    res = CR.apply(board, out, None, None, {}, None, crit=crit)
    assert lays == [("XT1", True), ("BT1_RF", True)]            # the other nets continue on the adopted board
    assert res["released"] == ["XT1"] and res["open_nets"] == [] and res["board"] == out
    assert res["lines"][0].startswith("crystal clean start: 3 earlier copper item(s) of XT1 removed")
    assert not [f for f in os.listdir(tmp_path) if "critroute" in f]


def test_clean_start_that_does_not_close_every_crystal_net_is_not_adopted(tmp_path, monkeypatch):
    board, out, crit, lays = _lineage_board(monkeypatch, tmp_path, clean_lays_ok=False)
    res = CR.apply(board, out, None, None, {}, None, crit=crit)
    assert ("XT1", False) in lays and ("BT1_RF", False) in lays  # the same nets on the board as it came
    assert res["released"] == [] and res["open_nets"] == []
    assert any(l.startswith("crystal clean start not adopted (open: XT1") for l in res["lines"])
    assert not [f for f in os.listdir(tmp_path) if "critroute" in f]


def test_critroute_may_release_the_nets_it_re_laid():
    from fluxplace import pipeline as PL
    assert "critroute" in PL.RELEASING_STAGES


def _rf_apply(tmp_path, monkeypatch, suggest, cons=None):
    lays = _fake_board(monkeypatch, opens_good=True)
    monkeypatch.setattr(HR, "suggest", suggest)
    paths = []
    lay0 = HR.lay
    monkeypatch.setattr(HR, "lay", lambda board, net, path, **kw: paths.append(path) or lay0(board, net, path, **kw))
    board = str(tmp_path / "b.kicad_pcb")
    open(board, "w").write("base")
    res = CR.apply(board, str(tmp_path / "o.kicad_pcb"), None, None, cons or {}, str(tmp_path / "a.jsonl"),
                   crit=[{"net": "BT1_RF", "class": "rf", "reason": ""}])
    return paths, res


def test_rf_single_layer_path_in_a_wider_window_comes_before_a_via(tmp_path, monkeypatch):
    """W16 BT_SW_RFC: both outer layers were searched at once, so the 3 mm window gave a 2-via path and the 6 mm window, where the
    net runs on one layer, was never searched (RF_VIA_COUNT 3, limit 1)."""
    def suggest(board, net, layers=None, margin=None, **kw):
        if len(layers) == 1:
            return {"found": True, "path": "ONE-LAYER", "vias": 0} if layers == ["B.Cu"] and margin == 6.0 else {"found": False, "reason": "no grid path"}
        return {"found": True, "path": "TWO-VIAS", "vias": 2}
    paths, res = _rf_apply(tmp_path, monkeypatch, suggest)
    assert paths == ["ONE-LAYER"] and res["rf_over"] == []


def test_rf_net_over_its_via_limit_takes_the_fewest_vias_and_is_reported(tmp_path, monkeypatch):
    """W16 BT1_RF: 6 vias from the first (2 mm) window. With no single-layer path every window is searched and the path with the fewest
    vias is laid; the result names the limit and what sealed the layer."""
    def suggest(board, net, layers=None, margin=None, pitch=None, **kw):
        if len(layers) == 1:
            return {"found": False, "reason": "no grid path", "sealed_by": {"limiting_obstacles": [{"item": "track PAIR_P"}]}}
        return {"found": True, "path": f"V{margin}", "vias": 2 if (pitch, margin) == (0.1, 3.0) else 6}
    paths, res = _rf_apply(tmp_path, monkeypatch, suggest, cons={"rf": {"max_vias": 1}})
    assert paths == ["V3.0"]
    assert res["rf_over"] == [{"net": "BT1_RF", "vias": 2, "limit": 1, "sealed_by": ["track PAIR_P"]}]
    assert "over the limit 1: single layer sealed by track PAIR_P" in res["lines"][0]


def test_rf_path_inside_the_via_limit_is_laid_from_the_first_window(tmp_path, monkeypatch):
    paths, res = _rf_apply(tmp_path, monkeypatch, lambda board, net, layers=None, **kw:
                           {"found": True, "path": "V", "vias": 2} if len(layers) > 1 else {"found": False, "reason": "no free grid cell"},
                           cons={"rf": {"max_vias": 2}})
    assert paths == ["V"] and res["rf_over"] == []


def test_search_takes_a_plain_layer_list_as_its_other_callers_pass_it():
    """gaps.py calls search(..., lays, ...) with one list of layers: it is one layer set, never one set per character."""
    seen = []
    HRf = types.SimpleNamespace(suggest=lambda board, net, layers=None, **kw: seen.append(layers) or {"found": False, "reason": "no grid path"})
    list(CR.search(HRf, "b", "N", None, None, ["F.Cu", "B.Cu"], None, None, {}, None, 2.0))
    assert seen == [["F.Cu", "B.Cu"]] * len(CR.SEARCH)



def test_rf_first_takes_the_one_outer_layer_every_pad_of_the_net_shares():
    from fluxplace.critroute import rf_first_nets
    pad = lambda net, *layers: {"net": net, "layers": set(layers)}
    th = ("F.Cu", "In1.Cu", "B.Cu")
    B = {"pads": [pad("A", "F.Cu"), pad("A", "F.Cu"),                  # SMD both on top: F.Cu
                  pad("B", "F.Cu"), pad("B", *th),                     # an SMD pad and a through feed: F.Cu
                  pad("C", "F.Cu"), pad("C", "B.Cu"),                  # opposite sides: needs a via, left to critroute
                  pad("D", *th), pad("D", *th),                        # through pads only: no layer is fixed
                  pad("E", "B.Cu"), pad("E", "B.Cu"), pad("F", "F.Cu"), pad("G", "F.Cu"), pad("G", "F.Cu")]}
    crit = [{"net": n, "class": "rf"} for n in "ABCDEF"] + [{"net": "G", "class": "clock"}]
    assert rf_first_nets(B, crit, ["F.Cu", "B.Cu"]) == {"A": "F.Cu", "B": "F.Cu", "E": "B.Cu"}
