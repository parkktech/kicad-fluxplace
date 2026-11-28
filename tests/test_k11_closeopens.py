"""k11 (W16 route-9 close, 12 opens): the rung changes that closed them on the stored board, unit-tested with stubs."""
import json
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import critroute as CR, gaps as GP, handroute as HR, routediag as RD, lockpolicy as LP  # noqa: E402


def _conn(net, x0=10.0, x1=30.0):
    return {"net": net, "a": {"kind": "pad", "x": x0, "y": 20.0, "layer": "F.Cu"}, "b": {"kind": "pad", "x": x1, "y": 25.0, "layer": "F.Cu"},
            "rules": {"class": "Default", "width": 0.2, "clearance": 0.2, "via_dia": 0.6, "via_drill": 0.3}}


def _board(tmp_path, name="b.kicad_pcb"):
    p = str(tmp_path / name)
    open(p, "w").write("base")
    return p


def test_search_escalates_window_then_grid_and_a_refused_lay_takes_the_next_path(tmp_path, monkeypatch):
    """W16 BT4_RF: no path in the 2 mm window (window too small); BT_SMA: node cap hit at 0.05 mm (long). BT_SW_RFC: the first
    path was refused by the lay (escape lock): the next search step's path is laid."""
    calls, lays = [], []

    def suggest(board, net, conn=None, pitch=0.05, margin=2.0, max_nodes=0, **kw):
        calls.append((pitch, margin))
        if (pitch, margin) == (0.05, 2.0):
            return {"found": False, "reason": "no grid path (searched 400 nodes)"}
        return {"found": True, "path": f"F.Cu: 10,20 {margin},25", "length_mm": 5.0}

    def lay(board, net, path, out=None, **kw):
        lays.append(path)
        if len(lays) == 1:
            return {"accepted": False, "reason": "lock blocks the last escape of U1.4"}
        open(out, "w").write("laid")
        return {"accepted": True}

    state = {"n": 1}
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [_conn("RF1")] if state["n"] else []})
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: None)
    monkeypatch.setattr(HR, "suggest", suggest)
    monkeypatch.setattr(HR, "lay", lay)

    def measure(p, kicad_cli="kicad-cli"):
        if open(p).read() == "laid":
            state["n"] = 0
        return {"opens": state["n"], "shorts": 0}
    monkeypatch.setattr(GP, "measure", measure)
    monkeypatch.setattr(GP, "signal_layers", lambda b: ["F.Cu", "B.Cu"])
    r = CR.apply(_board(tmp_path), str(tmp_path / "o.kicad_pcb"), None, None, {}, None, crit=[{"net": "RF1", "class": "clock"}])
    assert calls[:3] == [(0.05, 2.0), (0.05, 6.0), (0.1, 3.0)]
    assert len(lays) == 2 and r["kept"] and "refused" not in r["lines"][0]


def test_rf_open_free_goes_to_rfroute_without_stripping_and_before_krt(tmp_path, monkeypatch):
    """krt refuses RF nets ("no plain net"); an RF-class open-free / open-gap is laid by rfroute, its copper kept."""
    assert GP.DISPATCH["open-free"].index("rfroute") < GP.DISPATCH["open-free"].index("krt")
    assert GP.DISPATCH["open-gap"].index("rfroute") < GP.DISPATCH["open-gap"].index("krt")
    seen = {}

    def apply(base, out, actions, cp, cons, attempts, crit=None):
        seen["base"], seen["crit"] = base, crit
        open(out, "w").write("x")
        return {"kept": [1], "open_nets": []}
    monkeypatch.setattr(CR, "apply", apply)
    b = _board(tmp_path)
    gaps = [{"kind": "open-free", "class": "rf", "nets": ["BT_SMA"]}, {"kind": "open-free", "class": "plain", "nets": ["X"]},
            {"kind": "open-gap", "class": "rf", "nets": ["BT_SW_RF1"]}]
    r = GP._r_rfroute(b, str(tmp_path / "o.kicad_pcb"), gaps, {"cons": {}, "cons_path": None})
    assert r["status"] == "ran" and seen["base"] == b                  # the board itself, not a stripped copy
    assert [c["net"] for c in seen["crit"]] == ["BT_SMA", "BT_SW_RF1"] and {c["class"] for c in seen["crit"]} == {"rf"}
    assert GP._r_rfroute(b, str(tmp_path / "p.kicad_pcb"), gaps[1:2], {"cons": {}})["status"] == "no rf net"


def test_pourisland_ties_every_island_of_the_net_in_one_rung(tmp_path, monkeypatch):
    from fluxplace import pourisland as P
    n = {"k": 0}

    def repair(cur, tmp, net, constraints=None, budget=None):
        if n["k"] < 3:
            n["k"] += 1
            open(tmp, "w").write(f"tied {n['k']}")
    monkeypatch.setattr(P, "repair", repair)
    r = GP._r_pourisland(_board(tmp_path), str(tmp_path / "o.kicad_pcb"), [{"kind": "open-pour", "nets": ["GND"]}],
                         {"work": str(tmp_path), "cons_path": None})
    assert r["wrote"] and n["k"] == 3 and open(tmp_path / "o.kicad_pcb").read() == "tied 3"


def test_relay_strips_a_stub_only_net_and_lays_it_pad_to_pad(tmp_path, monkeypatch):
    """W16 BT3_DM: two pad stubs (1 mm); a via on the middle of a stub was refused (track_not_centered_on_via): strip, lay from the pads."""
    b = str(tmp_path / "b.kicad_pcb")
    open(b, "w").write("(kicad_pcb)")
    segs = [{"net": "LEG", "a": (0, 0), "b": (0.5, 0)}, {"net": "LEG", "a": (9, 0), "b": (9.5, 0)},
            {"net": "LONG", "a": (0, 0), "b": (20, 0)}]
    monkeypatch.setattr(RD, "load", lambda p: {"segs": segs, "vias": []})
    from fluxplace import boardwrite as BW
    stripped = {}
    monkeypatch.setattr(BW, "strip_nets", lambda text, nets: stripped.setdefault("nets", list(nets)) and (text, 2))
    monkeypatch.setattr(CR, "apply", lambda base, out, *a, crit=None: open(out, "w").write("x") and {"kept": [1], "open_nets": []})
    gaps = [{"kind": "open-free", "class": "pair", "nets": ["LEG"]}, {"kind": "open-free", "class": "plain", "nets": ["LONG"]}]
    r = GP._r_relay(b, str(tmp_path / "o.kicad_pcb"), gaps, {"cons": {}, "cons_path": None})
    assert r["status"] == "ran" and stripped["nets"] == ["LEG"]       # LONG (20 mm of copper) is not stripped
    assert GP._r_relay(b, str(tmp_path / "p.kicad_pcb"), gaps[1:], {"cons": {}})["status"] == "no stub net"


def test_unseal_moves_the_sealing_via_away_then_lays(tmp_path, monkeypatch):
    """W16 HPL_PRI_N (D71fm): the end sits between two foreign vias (search expands 280 nodes); the closer movable via is moved
    away from the end with its track ends, then the connection is laid. A via whose net is hard-locked is never moved."""
    b = _board(tmp_path)
    rec = {"net": "N", "a": {"x": 10.0, "y": 10.0}, "b": {"x": 40.0, "y": 40.0}}
    vias = [{"net": "HARD", "x": 10.3, "y": 10.0, "d": 0.46, "drill": 0.2}, {"net": "SOFT", "x": 10.0, "y": 10.5, "d": 0.46, "drill": 0.2}]
    monkeypatch.setattr(RD, "load", lambda p: {"segs": [], "vias": vias})
    monkeypatch.setattr(LP, "level", lambda n, cons, names=None: {"HARD": LP.HARD, "SOFT": LP.SOFT}.get(n, LP.FREE))
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: board)
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec]})
    monkeypatch.setattr(GP, "_via_probe", lambda M, v, nx, ny: True)
    monkeypatch.setattr(GP, "signal_layers", lambda board, b=None: ["F.Cu", "B.Cu"])
    monkeypatch.setattr(GP, "_krt_open", lambda board, cp: {"N"})
    monkeypatch.setattr(GP, "_escapes", lambda M, net, pt, layer, lays, **kw: M != "base")
    monkeypatch.setattr(GP, "_relay_open", lambda cur, nxt, nets, ctx: cur)
    moved = []

    def move(board, out, x, y, nx, ny):
        moved.append(((x, y), (nx, ny)))
        open(out, "w").write("moved")
        return 3
    monkeypatch.setattr(GP, "_move_via", move)

    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        if open(board).read() == "moved":
            yield {"found": True, "path": "F.Cu: 10,10 40,40"}
        else:
            yield {"found": False, "reason": "no grid path at width 0.15 (searched 280 nodes, pitch 0.05)"}
    monkeypatch.setattr(CR, "search", search)
    monkeypatch.setattr(HR, "lay", lambda board, net, path, out=None, **kw: open(out, "w").write("laid") and {"accepted": True})
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-free", "class": "plain", "nets": ["N"]}], {"cons": {"x": 1}})
    assert r["laid"] == ["N"] and r["moved"][0]["net"] == "SOFT"
    (fx, fy), (tx, ty) = moved[0]
    assert (fx, fy) == (10.0, 10.5) and (tx, ty) != (fx, fy)              # the SOFT via is moved, never the HARD via
    assert ((10.0, 10.5), (10.0, 10.8)) in list(zip([m[0] for m in moved], [m[1] for m in moved])) or len(moved) == 1
    assert open(tmp_path / "o.kicad_pcb").read() == "laid"


def test_ai_act_gets_read_tools_and_a_whole_board_copper_file(tmp_path, monkeypatch):
    """k11 / lead finding (fix-1 ai rung: 7 of 10 gave up on a 4 mm window without full-board geometry): the model is called with
    read-only tools in the ai dir, where a JSON-lines dump of the whole board's copper sits."""
    from fluxplace import decider as DC
    b = str(tmp_path / "b.kicad_pcb")
    open(b, "w").write("(kicad_pcb)")
    monkeypatch.setattr(RD, "load", lambda p: {"segs": [{"net": "N", "layer": "F.Cu", "a": (1, 2), "b": (3, 4), "w": 0.15}],
                                               "vias": [{"net": "GND", "x": 5, "y": 6, "d": 0.46, "drill": 0.2}],
                                               "pads": [{"ref": "U1", "num": "1", "net": "N", "x": 1, "y": 2, "ex": 0.1, "ey": 0.2, "layers": {"F.Cu"}}]})
    seen = {}

    def call(text, cons, m, tools=None, cwd=None, timeout=None, **kw):
        seen.update(tools=tools, cwd=cwd, text=text)
        return '{"actions": [{"do": "give_up", "why": "x"}]}', ""
    monkeypatch.setattr(DC, "call_model", call)
    monkeypatch.setattr(DC, "_models", lambda cons: ["m"])
    d = str(tmp_path / "ai")
    env = DC.act({"board": b, "gap": "g"}, {}, d, "k")
    assert env and seen["tools"] == DC.TOOLS and seen["cwd"] == d
    files = [f for f in os.listdir(d) if f.startswith("board-")]
    assert files and files[0] in seen["text"]
    rows = [l for l in open(os.path.join(d, files[0])) if l.strip()]
    assert len(rows) == 3 and '"kind":"via"' in rows[1]
    seen.clear()
    DC.act({"board": b, "gap": "g2"}, {"ai": {"tools": False}}, d, "k2")
    assert seen["tools"] is None                                          # [ai] tools = false: the old text-only call


def test_ai_window_grows_with_the_run_and_long_paths_fit():
    rec = {"a": {"x": 0, "y": 0}, "b": {"x": 60, "y": 0}}
    assert GP.ai_margin(rec) == 9.0 and GP.ai_margin({"a": {"x": 0, "y": 0}, "b": {"x": 3, "y": 0}}) == 2.0
    assert GP.ai_margin({"straight_mm": 200, **rec}) == 10.0
    path = "F.Cu: " + " ".join(f"{10 + i * 0.5:.4f},{20 + (i % 2) * 0.5:.4f}" for i in range(100))
    assert 800 < len(path) <= GP.AI_PATH_CHARS
    v, why = GP._ai_action({"do": "path", "net": "BT_SMA", "path": path}, ["F.Cu", "B.Cu"])
    assert v is not None, why


def test_rip_locked_of_a_soft_protected_net_is_kept_rf_and_gated_are_refused(tmp_path):
    """k11: HPL_PRI_N is walled by locked HPL_OUT / SENSE_ADC_N (audio, SOFT): the AI may rip them (re-routed in the same
    transaction, guard re-checks); an RF or gated-pair net (HARD) stays refused."""
    import json
    act = str(tmp_path / "a.json")
    ids = ["0123abcd"]
    json.dump({"actions": [{"do": "rip_locked", "net": "AUD", "ids": ids}]}, open(act, "w"))
    b = str(tmp_path / "missing.kicad_pcb")
    a = GP.load_ai_action(act, b, protect={"AUD", "RF1"}, soft={"AUD"})
    assert not a["refused"] and a["actions"][0]["net"] == "AUD"
    json.dump({"actions": [{"do": "rip_locked", "net": "RF1", "ids": ids}]}, open(act, "w"))
    a = GP.load_ai_action(act, b, protect={"AUD", "RF1"}, soft={"AUD"})
    assert a["refused"] and "rf or gated pair" in str(a["dropped"])


def _unseal_world(tmp_path, monkeypatch, search_fn):
    b = _board(tmp_path)
    rec = {"net": "N", "a": {"x": 10.0, "y": 10.0}, "b": {"x": 40.0, "y": 40.0}}
    vias = [{"net": "SOFT", "x": 10.0, "y": 10.5, "d": 0.46, "drill": 0.2}]
    monkeypatch.setattr(RD, "load", lambda p: {"segs": [], "vias": vias})
    monkeypatch.setattr(LP, "level", lambda n, cons, names=None: LP.SOFT)
    monkeypatch.setattr(HR, "_model", lambda board, cons=None, **kw: board)
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec]})
    monkeypatch.setattr(GP, "_via_probe", lambda M, v, nx, ny: True)
    monkeypatch.setattr(GP, "signal_layers", lambda board, b=None: ["F.Cu", "B.Cu"])
    monkeypatch.setattr(GP, "_krt_open", lambda board, cp: {"N"})
    monkeypatch.setattr(GP, "_escapes", lambda M, net, pt, layer, lays, **kw: M != "base")
    monkeypatch.setattr(GP, "_relay_open", lambda cur, nxt, nets, ctx: cur)
    monkeypatch.setattr(GP, "_move_via", lambda board, out, x, y, nx, ny: open(out, "w").write("moved") and 1)
    monkeypatch.setattr(CR, "search", search_fn)
    return b


def test_unseal_stops_after_moves_that_unseal_but_find_no_path(tmp_path, monkeypatch):
    """k16 (HPL_PRI_N took 33 min over 10 legal moves): two moves that open the pocket yet find no path end the net's tries."""
    n = {"moves": 0}

    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        if open(board).read() == "moved":
            n["moves"] += 1
            yield {"found": False, "reason": "no grid path (searched 90000 nodes)"}
        else:
            yield {"found": False, "reason": "no grid path (searched 280 nodes)"}
    b = _unseal_world(tmp_path, monkeypatch, search)
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-free", "class": "plain", "nets": ["N"]}], {"cons": {"x": 1}})
    assert n["moves"] == GP.UNSEAL_OPEN_FAILS and r["status"] == "no change" and r["stopped"] == ["N"]


def test_unseal_net_time_cap(tmp_path, monkeypatch):
    """k16: past the per-net wall-clock cap no further move is tried."""
    n = {"moves": 0}

    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        n["moves"] += open(board).read() == "moved"
        yield {"found": False, "reason": "no grid path (searched 280 nodes)"}
    b = _unseal_world(tmp_path, monkeypatch, search)
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-free", "class": "plain", "nets": ["N"]}],
                     {"cons": {"x": 1}, "unseal_net_s": -1})
    assert n["moves"] == 0 and r["stopped"] == ["N"]


def test_ai_act_escalates_a_give_up_to_the_next_model(tmp_path, monkeypatch):
    """k16 (live BT2 pair run: haiku answered give_up, sonnet was never asked): a give_up-only answer goes to the next model; if
    every model gives up the give_up is kept."""
    from fluxplace import decider as DC
    asked = []

    def call(text, cons, m, **kw):
        asked.append(m)
        return ('{"actions": [{"do": "give_up", "why": "x"}]}' if m.startswith("cheap")
                else '{"actions": [{"do": "route", "nets": ["N"], "layers": ["F.Cu"]}]}'), ""
    monkeypatch.setattr(DC, "call_model", call)
    monkeypatch.setattr(DC, "_models", lambda cons: ["cheap", "good"])
    env = DC.act({"gap": "g"}, {}, str(tmp_path / "ai"), "k")
    assert asked == ["cheap", "good"] and env["actions"][0]["do"] == "route"
    asked.clear()
    monkeypatch.setattr(DC, "_models", lambda cons: ["cheap", "cheap2"])
    env = DC.act({"gap": "g2"}, {}, str(tmp_path / "ai"), "k2")
    assert asked == ["cheap", "cheap2"] and env["actions"][0]["do"] == "give_up"


def test_board_lines_rows_carry_item_ids(tmp_path):
    """k16 (live BT2 run: sonnet gave up because every segment had id null, rip needs ids): the copper dump carries the 8-hex
    id the packet and rip use."""
    from fluxplace import decider as DC
    b = str(tmp_path / "b.kicad_pcb")
    open(b, "w").write('(kicad_pcb (version 20240108) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) (net 0 "") (net 1 "N")'
                       ' (segment (start 1 1) (end 2 2) (width 0.15) (layer "F.Cu") (net 1) (uuid "abcdef12-0000-0000-0000-000000000000"))'
                       ' (via (at 3 3) (size 0.46) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1) (uuid "12345678-0000-0000-0000-000000000000")))')
    rows = [json.loads(l) for l in open(DC.board_lines(b, str(tmp_path / "d")))]
    assert {r["kind"]: r["id"] for r in rows if r["kind"] in ("seg", "via")} == {"seg": "abcdef12", "via": "12345678"}


def test_ai_rung_names_a_pair_leg_open_not_a_budget(tmp_path):
    """k16 (live run: open-free BT2_DP came back 'ai budget' with budget unused): an open on a live pair's leg is skipped for the pair."""
    gap = {"id": "g", "kind": "open-free", "class": "plain", "nets": ["P"]}
    ctx = {"ai_used": {}, "ai_dir": str(tmp_path), "cons": {}, "pair_gap_legs": ["P"]}
    assert GP._r_ai("b", "o", [gap], ctx)["status"] == "ai pair leg"


def test_via_slides_follow_the_vias_own_track_and_never_pass_its_far_end():
    """fable-opens (W16 HUB_RBIAS: a +3V3 fan-out via 0.14 mm from a crystal via closed the pad stub's only way out): the via
    slides along the track that ends on it; a step longer than the track is cut to the track less UNSEAL_SLIDE_KEEP."""
    v = {"net": "P", "x": 1.0, "y": 0.0}
    segs = [{"net": "P", "a": [1.357, 0.0], "b": [1.0, 0.0]}, {"net": "Q", "a": [1.0, 0.0], "b": [1.0, 2.0]},
            {"net": "P", "a": [5.0, 5.0], "b": [6.0, 5.0]}]
    assert GP.via_slides(v, segs) == [(1.3, 0.0), (1.2, 0.0), (1.15, 0.0)]
    short = GP.via_slides(v, [{"net": "P", "a": [1.0, 0.0], "b": [1.0, 0.25]}])
    assert short[0] == (1.0, 0.2) and all(y <= 0.2 for _, y in short)
    assert GP.via_slides(v, [{"net": "P", "a": [1.0, 0.0], "b": [1.0, 0.04]}]) == []


def test_unseal_slides_first_searches_signal_layers_and_hands_an_unsealed_long_net_to_krt(tmp_path, monkeypatch):
    """fable-opens (W16 HPL_PRI_N, 64 mm): the slide is the first move; the search gets the signal layers (None searched the
    GND planes); a move that opens the pocket without a grid path gives the board to KRT once, and its closed net is kept."""
    seen = {"layers": set(), "boards": []}

    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        seen["layers"].add(tuple(layers or ()))
        seen["boards"].append(open(board).read())
        yield {"found": False, "reason": "no grid path (searched %d nodes)" % (90000 if open(board).read() == "moved" else 280)}
    b = _unseal_world(tmp_path, monkeypatch, search)
    monkeypatch.setattr(RD, "load", lambda p: {"segs": [{"net": "SOFT", "a": [10.0, 10.5], "b": [10.0, 11.0]}],
                                               "vias": [{"net": "SOFT", "x": 10.0, "y": 10.5, "d": 0.46, "drill": 0.2}]})
    moves, calls = [], []
    monkeypatch.setattr(GP, "_move_via", lambda board, out, x, y, nx, ny: moves.append((nx, ny)) or open(out, "w").write("moved"))

    def relay(cur, nxt, nets, ctx):
        calls.append(nets)
        open(nxt, "w").write("krt")
        return nxt
    monkeypatch.setattr(GP, "_relay_open", relay)
    monkeypatch.setattr(GP, "_krt_open", lambda board, cp: set() if open(board).read() == "krt" else {"N"})
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-gap", "class": "plain", "nets": ["N"]}], {"cons": {"x": 1}})
    assert moves[0] == (10.0, 10.8) and calls == [["N"]] and r["laid"] == ["N"]
    assert seen["layers"] == {("F.Cu", "B.Cu")} and open(tmp_path / "o.kicad_pcb").read() == "krt"
    assert "unseal" in GP.DISPATCH["open-gap"]


def test_krt_rung_lays_an_open_branch_of_a_routed_rail_alone_and_never_gives_the_rail_to_krt(tmp_path, monkeypatch):
    """fable-opens (W16 VBATT_PROT, C113 branch): KRT re-laid the whole 25-pad rail for one open branch (power-width 0 -> 1, the
    guard refused); the rung now lays the open connection of a routed rail by itself and KRT gets only the other targets."""
    b = _board(tmp_path)
    monkeypatch.setattr(GP, "_krt_cmd", lambda *a, **k: (_ for _ in ()).throw(AssertionError("KRT called")) if a[2] != ["x"] else ["krt"])
    monkeypatch.setattr(GP, "_rail_widths", lambda base, cons, layers, track: {"RAIL": 2.8})
    monkeypatch.setattr(GP, "signal_layers", lambda board, b=None: ["F.Cu", "B.Cu"])
    monkeypatch.setattr(GP, "_zone_nets", lambda board: set())
    monkeypatch.setattr(GP, "_rows_count", lambda board, net: 40)
    monkeypatch.setattr(GP, "_krt_open", lambda board, cp: set() if open(board).read() == "linked" else {"RAIL"})

    def link(cur, out, net, ctx):
        open(out + ".rail0.kicad_pcb", "w").write("linked")
        return out + ".rail0.kicad_pcb", [{"pads": [["C1", "1"]], "width": 0.6}]
    monkeypatch.setattr(GP, "_rail_link", link)
    out = str(tmp_path / "o.kicad_pcb")
    r = GP._r_krt(b, out, [{"kind": "open-free", "class": "plain", "nets": ["RAIL"]}], {"cons": {"x": 1}, "budget_s": 60, "work": str(tmp_path)})
    assert r["closed"] == 1 and r["calls"] == 0 and r["rail_links"]["RAIL"][0]["width"] == 0.6
    assert open(out).read() == "linked"


def test_lay_takes_a_proven_branch_width_for_a_power_net():
    """fable-opens: handroute.lay refused every rail piece under the trunk width beyond a pad neck; `power_need` is the caller's
    proven width for this one connection (railbranch.conn_ladder)."""
    import inspect
    src = inspect.getsource(HR.lay)
    assert "power_need=None" in src and "need = min(need, float(power_need))" in src


def test_unseal_long_net_skips_the_grid_search_and_asks_krt_only_through_a_roomy_way_out(tmp_path, monkeypatch):
    """fable-opens (W16 HPL_PRI_N, 64 mm): the coarse long-net grid read every move as sealed; the fine way-out test judges the
    move (with the router's grid step of room), no grid search runs after it, and KRT lays the net."""
    n = {"search": 0}

    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        n["search"] += 1
        yield {"found": False, "reason": "no grid path (searched 280 nodes)"}
    b = _unseal_world(tmp_path, monkeypatch, search)
    rec = {"net": "N", "a": {"x": 10.0, "y": 10.0, "layer": "F.Cu"}, "b": {"x": 70.0, "y": 40.0, "layer": "F.Cu"}, "straight_mm": 67.0}
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec]})
    moves, rooms = [], []
    monkeypatch.setattr(GP, "_move_via", lambda board, out, x, y, nx, ny: moves.append((nx, ny)) or open(out, "w").write("m%d" % len(moves)))

    def escapes(M, net, pt, layer, lays, extra=0.0, moved=(), **kw):
        rooms.append(extra)
        if pt != (10.0, 10.0):
            return True                                                # end b is free
        if moved:                                                      # judged on the base model: only one move opens end a
            return [(nx, ny) for _v, nx, ny in moved] == [(9.7, 10.5)]
        return open(M).read() == "m1"                                  # sealed on the base, open on the moved board
    monkeypatch.setattr(GP, "_escapes", escapes)
    monkeypatch.setattr(GP, "_relay_open", lambda cur, nxt, nets, ctx: open(nxt, "w").write("krt") and nxt)
    monkeypatch.setattr(GP, "_krt_open", lambda board, cp: set() if open(board).read() == "krt" else {"N"})
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-free", "class": "plain", "nets": ["N"]}], {"cons": {"x": 1}})
    assert n["search"] == 1 and moves == [(9.7, 10.5)] and r["laid"] == ["N"] and r["krt"] == {"N": 1}
    assert set(rooms) == {GP.UNSEAL_KRT_ROOM} and GP.UNSEAL_GRID_ROOM < GP.UNSEAL_KRT_ROOM


def test_unseal_tries_two_vias_together_when_no_single_move_opens_the_pocket(tmp_path, monkeypatch):
    """fable-opens (W16 HUB_RBIAS): the pad stub's way out lies between two vias and neither can go far enough alone (a pair on
    B.Cu under one, a GND via beside the other's track); one move of each opens it."""
    def search(HRm, board, net, i, cp, layers, avoid, width, r, M, vc):
        yield {"found": open(board).read() == "m2", "path": "F.Cu: 10,10 12,12", "reason": "no grid path (searched 280 nodes)"}
    b = _unseal_world(tmp_path, monkeypatch, search)
    rec = {"net": "N", "a": {"x": 10.0, "y": 10.0, "layer": "F.Cu"}, "b": {"x": 12.0, "y": 12.0, "layer": "F.Cu"}, "straight_mm": 2.8}
    vias = [{"net": "SOFT", "x": 10.0, "y": 10.5, "d": 0.46, "drill": 0.2}, {"net": "S2", "x": 10.5, "y": 10.0, "d": 0.46, "drill": 0.2}]
    monkeypatch.setattr(RD, "load", lambda p: {"segs": [], "vias": vias})
    monkeypatch.setattr(HR, "open_nets", lambda board, constraints=None, **kw: {"connections": [rec]})
    moves = []
    monkeypatch.setattr(GP, "_move_via", lambda board, out, x, y, nx, ny: moves.append(((x, y), (nx, ny))) or open(out, "w").write("m%d" % len(moves)))
    monkeypatch.setattr(GP, "_escapes", lambda M, net, pt, layer, lays, extra=0.0, moved=(), **kw:
                        pt != (10.0, 10.0) or len(moved) == 2 or (not moved and open(M).read() == "m2"))
    monkeypatch.setattr(HR, "lay", lambda board, net, path, out=None, **kw: open(out, "w").write("laid") and {"accepted": True})
    r = GP._r_unseal(b, str(tmp_path / "o.kicad_pcb"), [{"kind": "open-gap", "class": "plain", "nets": ["N"]}], {"cons": {"x": 1}})
    assert r["laid"] == ["N"] and len(moves) == 2 and {m[0] for m in moves} == {(10.0, 10.5), (10.5, 10.0)}
    assert [m["net"] for m in r["moved"]] == [v["net"] for v in vias if v["net"] in {x["net"] for x in r["moved"]}] or len(r["moved"]) == 2
