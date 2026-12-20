"""Via structures from the project's fab document, and microvia escape per layer; no fab's numbers are built in."""
import pcbgen as g
import pytest

from fluxplace import escapeplan as EP, hdi as H, planopts as PO, review as R, routediag as RD

HEAD6 = ('(kicad_pcb (version 20260206) (generator "t")\n(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (8 "In3.Cu" signal)'
         ' (10 "In4.Cu" signal) (2 "B.Cu" signal))\n')
U12 = {"name": "u12", "kind": "micro", "layers": ["F.Cu", "In1.Cu"], "pad_mm": 0.25, "drill_mm": 0.1, "in_pad": True, "source": "fixture p1"}
U23 = {"name": "u23", "kind": "micro", "layers": ["In1.Cu", "In2.Cu"], "pad_mm": 0.25, "drill_mm": 0.1, "source": "fixture p1"}
STACK = {"layers": [{"name": "F.Cu", "thickness": 0.035}, {"name": "d1", "thickness": 0.07}, {"name": "In1.Cu", "thickness": 0.018},
                    {"name": "d2", "thickness": 0.07}, {"name": "In2.Cu", "thickness": 0.018}]}


def bga(tmp_path, n=8, pitch=0.5, pad=0.28, gnd=()):
    pads = [g.pad(f"{chr(65 + j)}{i + 1}", (i - (n - 1) / 2) * pitch, (j - (n - 1) / 2) * pitch, "GND" if (i, j) in gnd else f"N{j}_{i}", pad, pad)
            for j in range(n) for i in range(n)]
    h = n * pitch / 2
    p = g.board(tmp_path, g.fp("U1", 50, 40, pads, court=(-h, -h, h, h)))
    with open(p) as fh:
        txt = fh.read().replace(g.HEAD, HEAD6)
    with open(p, "w") as fh:
        fh.write(txt)
    return RD.load(p)


def cons(*vias, track=0.075, **kw):
    return {"fab": {"min_track_mm": 0.06, "min_clearance_mm": 0.06, "via": list(vias)}, "plan": {"track_mm": track, "clearance_mm": 0.075}, "preroute": {"plane_layers": ["In3.Cu"]}, **kw}


def kinds(P):
    out = {}
    for r in P.pins.values():
        k = r.get("escape_layer") or r["kind"]
        out[k] = out.get(k, 0) + 1
    return out


def test_nothing_declared_changes_nothing(tmp_path):
    B = bga(tmp_path)
    P = EP.plan_escapes(B, {"plan": {"track_mm": 0.075}})
    assert "microvia" not in P.stats and P.stats and kinds(P)["sealed"] > 0
    assert EP.plan_params({"plan": {"track_mm": 0.075}})["track_mm"] == 0.127 and H.check({}, [{"type": "micro"}]) == []       # the old floor without a finer process


def test_rows_leave_on_the_layers_the_structures_reach(tmp_path):
    B = bga(tmp_path, n=12)
    one, two = (EP.plan_escapes(B, cons(*v)) for v in ((U12,), (U12, U23)))
    a, b = one.stats["microvia"]["U1"], two.stats["microvia"]["U1"]
    assert a["rows"] == {"In1.Cu": 2} and b["rows"] == {"In1.Cu": 2, "In2.Cu": 2}          # 0.5 - 0.25 leaves one 0.075 track at 0.075 gaps
    assert kinds(one).get("In2.Cu") is None and b["left"] < a["left"] and kinds(two)["In2.Cu"] == b["layers"]["In2.Cu"] > 0
    left = [f for f in one.findings if f["code"] == "PLAN_PIN_SEALED"]
    assert len(left) == a["left"] and "microvia layers full (In1.Cu 2 row(s))" in left[0]["msg"]
    thick = EP.plan_escapes(B, cons(U12, track=0.12)).stats["microvia"]["U1"]
    assert thick["rows"] == {"In1.Cu": 1} and thick["left"] > a["left"]


def test_tracks_between_lands():
    assert [H.tracks_between(p, 0.25, 0.075, 0.075) for p in (0.3, 0.4, 0.475, 0.65)] == [-1, 0, 1, 2]


def test_a_plane_pin_needs_a_way_to_its_plane(tmp_path):
    B = bga(tmp_path, gnd={(3, 3), (4, 4)})
    B["zones"].append({"net": "GND", "layers": {"In2.Cu"}, "keepout": False, "no_tracks": False, "pts": [(0, 0), (100, 0), (100, 80), (0, 80)]})
    pl = {"preroute": {"plane_layers": ["In2.Cu"]}}
    get = lambda P: [r for r in P.pins.values() if r["net"] == "GND"]
    assert all(r["kind"] == "no_site" and "reaches its plane" in r["blocker"] for r in get(EP.plan_escapes(B, cons(U12, **pl))))
    assert all(r["escape_layer"] == "In2.Cu" and r["struct"] == ["u12", "u23"] for r in get(EP.plan_escapes(B, cons(U12, U23, **pl))))


def test_not_filled_means_beside_the_pad(tmp_path):
    P = EP.plan_escapes(bga(tmp_path, n=4, pitch=0.8, pad=0.3), cons(dict(U12, in_pad=False), plan={"track_mm": 0.15, "clearance_mm": 0.15, "lane_len_mm": 3.0}))
    v = [r for r in P.pins.values() if r.get("struct")]
    assert v and not any(r["in_pad"] for r in v) and all(r["stub"] > 0 for r in v)


def test_a_structure_without_numbers_or_source_is_not_used(tmp_path):
    c = cons({k: v for k, v in U12.items() if k != "source"})
    assert "microvia" not in EP.plan_escapes(bga(tmp_path), c).stats
    f = H.check(c)
    assert [(x["level"], x["code"]) for x in f] == [("WARN", "VIA_STRUCT_INCOMPLETE")] and "source missing" in f[0]["msg"]
    assert H.check(c, [via()])[0]["level"] == "FAIL"


def via(x=1.0, kind="micro", layers="F.Cu-In1.Cu", d=0.25, h=0.1, net="A"):
    return {"net": net, "type": kind, "x": x, "y": 1.0, "layers": layers, "dia_mm": d, "drill_mm": h}


def test_aspect_ratio_from_the_stackup_or_unknown():
    s = dict(U12, aspect_max=0.8)
    assert H.depth(s, {"stackup": STACK}) == 0.07 and H.check(cons(s, stackup=STACK)) == []
    f = H.check(cons(dict(s, drill_mm=0.08), stackup=STACK))
    assert [x["code"] for x in f] == ["VIA_ASPECT"] and f[0]["value"] == 0.875
    assert [(x["level"], x["code"]) for x in H.check(cons(s))] == [("WARN", "VIA_STRUCT_INCOMPLETE")]


def test_board_vias_against_the_structures():
    c = cons(U12, U23)
    facts = lambda *v: {"vias": list(v)}
    assert R.check_via_types(facts(via(), via(2.0, layers="In1.Cu-In2.Cu")), c) == []                                # staggered
    assert [x["code"] for x in R.check_via_types(facts(via(), via(layers="In1.Cu-In2.Cu")), c)] == ["VIA_STACKED"]
    assert R.check_via_types(facts(via(), via(layers="In1.Cu-In2.Cu")), cons(dict(U12, stack_on=["u23"]), U23)) == []
    assert [x["code"] for x in R.check_via_types(facts(via(d=0.2)), c)] == ["VIA_STRUCT_UNDECLARED"]                  # smaller than the fab makes
    assert {x["code"] for x in R.check_via_types(facts(via(kind="blind")), c)} == {"VIA_STRUCT_UNDECLARED", "VIA_TYPE"}
    assert [x["code"] for x in R.check_via_types(facts(via()), {})] == ["VIA_TYPE"]                                    # as before without a declaration


def test_floor_follows_the_process_only_with_microvias():
    assert H.default_floor(cons(U12)) == 0.06 and H.default_floor(cons()) == 0.127 and H.default_floor({"fab": {"via": [U12]}}) == 0.127
    assert EP.plan_params(dict(cons(U12), plan={"track_mm": 0.05, "floor_mm": 0.1}))["track_mm"] == 0.1                 # the project's own floor wins
    assert not PO.subfloor({"track_mm": 0.075}, H.default_floor(cons(U12)))


def test_the_route_plan_starts_a_microvia_pin_on_its_layer_only(tmp_path):
    from fluxplace import planroute as PL
    B = bga(tmp_path, n=8)
    r = PL.run(B, cons(U12, U23), None, ignore_routing=True)
    assert PL.verdict(r)["counts"].get("PLAN_PIN_SEALED", 0) < PL.verdict(PL.run(B, cons(), None, ignore_routing=True))["counts"]["PLAN_PIN_SEALED"]
