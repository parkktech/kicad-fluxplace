"""Reusable blocks: one reviewed block replicated three times, and everything that must refuse."""
import copy
import json

import blockfix as X
import pcbgen as g
import pytest

import cli
from fluxplace import blockdef as BD, legality as LGL, parts as P, routediag as RD, templates as TP


def write(tmp_path, block=None, spec=None):
    (tmp_path / "bank.block.json").write_text(json.dumps(block or X.bank()))
    p = tmp_path / "s.json"
    p.write_text(json.dumps(spec or X.spec()))
    return str(p)


def refuse(tmp_path, match, block=None, spec=None):
    with pytest.raises(SystemExit, match=match):
        BD.load_spec(write(tmp_path, block, spec))


def resign(b):
    return dict(b, sha256=BD.digest(b))


def hand_drawn():
    """The six-channel circuit written out independently of expand()."""
    comps, nets = [], {"GND": [], "+3V3": []}
    for ch in range(6):
        bank, n = divmod(ch, 2)
        u, r, a = f"U{(bank + 1) * 100 + n + 1}", f"R{(bank + 1) * 100 + n + 1}", f"U{(bank + 1) * 100 + n + 3}"
        comps += [{"ref": u, "mpn": "FIXTURE-SRC"}, {"ref": r, "mpn": "FIXTURE-SHUNT"}, {"ref": a, "mpn": "FIXTURE-AMP"}]
        c = f"CH{ch + 1:02d}_"
        nets.setdefault(f"BANK{bank + 1}_VM", []).append([u, "5"])
        nets["GND"] += [[u, "2"], [a, "2"]]
        nets["+3V3"].append([a, "5"])
        nets.update({c + "SW": [[u, "4"], [r, "1"]], c + "KP": [[r, "2"], [a, "3"]], c + "KN": [[r, "3"], [a, "4"]], c + "OUT": [[r, "4"]],
                     c + "IN": [[u, "3"]], c + "FLAG": [[u, "1"]], c + "ADC": [[a, "1"]]})
    return {"components": comps, "nets": nets}


def test_three_copies_equal_the_design_drawn_by_hand(tmp_path):
    p = write(tmp_path)
    before = open(p).read()
    s = BD.load_spec(p)
    assert len(s["components"]) == 18 and BD.compare(s, hand_drawn()) == []
    assert open(p).read() == before
    nets = BD.graph(s)[0]
    assert len({r for r, _ in nets["BANK1_VM"]} & {r for r, _ in nets["BANK2_VM"]}) == 0
    wrong = hand_drawn()
    wrong["nets"]["CH04_KP"], wrong["nets"]["CH04_KN"] = wrong["nets"]["CH04_KN"], wrong["nets"]["CH04_KP"]
    wrong["nets"]["CH04_OUT"] = [["R202", "1"]]
    wrong["nets"]["CH04_SW"] = [["U202", "4"], ["R202", "4"]]
    assert len(BD.compare(s, wrong)) == 4


def test_duplicate_ref_is_refused(tmp_path):
    s = X.spec()
    s["replicate"][1]["refs"]["U1"] = "U101"
    refuse(tmp_path, r"B: duplicate ref\(s\) U101", spec=s)


def test_shared_private_net_is_refused(tmp_path):
    s = X.spec()
    s["nets"] = {"A_SW1": [["U101", "OUT"]]}
    refuse(tmp_path, "private net A_SW1 is also used outside", spec=s)


def test_port_that_is_not_shared_cannot_cross_banks(tmp_path):
    s = X.spec()
    s["replicate"][1]["ports"]["VM"] = "BANK1_VM"
    refuse(tmp_path, "B.VM: net BANK1_VM also serves A.VM, and the port is not shared", spec=s)
    s = X.spec()
    s["replicate"][2]["ports"]["FLAG1"] = "CH05_OUT"
    refuse(tmp_path, "the port is not shared", spec=s)


def test_changed_pin_map_is_refused(tmp_path):
    b = X.bank()
    pm = b["components"][1]["pinmap"]
    pm["F1"], pm["S1"] = pm["S1"], pm["F1"]
    refuse(tmp_path, "R1: pin map differs from the reviewed", block=resign(b))
    b["pinmaps"]["R1"] = copy.deepcopy(pm)
    refuse(tmp_path, "does not match its sha256", block=b)
    s = X.spec()
    s["replicate"][0]["pinmaps"] = {"U1": {"OUT": "5"}}
    refuse(tmp_path, "cannot change the pin map", spec=s)


@pytest.mark.parametrize("key, why", [("version", "no version"), ("ports", "no typed ports")])
def test_a_block_without_identity_or_interface_is_refused(tmp_path, key, why):
    b = X.bank()
    b.pop(key)
    refuse(tmp_path, "cannot be reused: .*" + why, block=resign(b))


def policy(spec, **kw):
    return [(f["level"], f["code"]) for f in P.run(spec, {"blocks": kw})["findings"] if f["code"].startswith("BLOCK_")]


def test_record_and_review_demands_are_the_projects_own(tmp_path):
    b = X.bank()
    for k in ("license", "tests", "reviews"):
        b.pop(k)
    s = BD.load_spec(write(tmp_path, resign(b)))
    assert policy(s) == []                                                       # no policy: a simple project just reuses its block
    assert policy(s, require=["source"]) == []
    assert policy(s, require=["license", "tests"]) == [("FAIL", "BLOCK_RECORD_INCOMPLETE")]
    assert policy(s, reviews=["electrical"], level="warn") == [("WARN", "BLOCK_NOT_APPROVED")]


def test_kelvin_short_and_loose_parts_are_refused(tmp_path):
    b = X.bank()
    b["nets"]["SW1"] += b["nets"].pop("KP1")
    refuse(tmp_path, "force and sense 1: pins share net SW1", block=resign(b))
    b = X.bank()
    b["components"].append({"ref": "R9"})
    b["nets"]["LOOSE"] = [["U1", "9"]]
    refuse(tmp_path, "R9 is connected to nothing; private net LOOSE has one endpoint", block=resign(b))


def test_a_demanded_review_blocks_layout_and_no_waiver_lifts_it(tmp_path):
    s = BD.load_spec(write(tmp_path))
    cons = {"parts": {"waive": ["BLOCK_NOT_APPROVED:.*"]}, "blocks": {"reviews": ["electrical"]}}
    assert [f["level"] for f in P.run(s, cons)["findings"] if f["code"] == "BLOCK_NOT_APPROVED"] == ["FAIL"]
    ok = BD.load_spec(write(tmp_path, X.bank("approved")))
    assert policy(ok, reviews=["electrical"]) == []
    b = X.bank("approved")
    b["reviews"]["electrical"]["by"] = ""
    assert policy(BD.load_spec(write(tmp_path, b)), reviews=["electrical"]) == [("FAIL", "BLOCK_NOT_APPROVED")]


def test_schematic_writes_and_verifies_the_expanded_spec(tmp_path, capsys):
    p = write(tmp_path)
    cli.main(["schematic", "--spec", p, "--out", str(tmp_path / "d" / "bank.kicad_sch"), "--no-render"])
    out = capsys.readouterr().out
    assert "3 instance(s) expanded" in out and "netlist: drawing matches spec netlist" in out
    assert len(json.load(open(tmp_path / "d" / "bank.spec.json"))["components"]) == 18
    (tmp_path / "bank.spec.json").write_text(json.dumps(X.spec()))
    with pytest.raises(SystemExit, match="would overwrite the input"):
        cli.main(["schematic", "--spec", str(tmp_path / "bank.spec.json"), "--out", str(tmp_path / "bank.kicad_sch")])


def placed(tmp_path, second=(60, 60)):
    """Instance A laid out, instance B in a heap at `second`."""
    s = BD.load_spec(write(tmp_path, spec=X.spec(2)))
    nets = BD.graph(s)[1]
    body = ""
    for name, i in s["block_instances"].items():
        for k, (loc, ref) in enumerate(sorted(i["refs"].items())):
            x, y, ang = (12 + 7 * (k % 4), 12 + 7 * (k // 4), 90 * (k % 2)) if name == "A" else (second[0] + 4 * (k % 4), second[1] + 4 * (k // 4), 0)
            body += g.fp(ref, x, y, [g.pad(str(n), n * 0.6 - 1.8, 0, nets.get((ref, str(n)), ""), 0.3, 0.5) for n in range(1, 6)], angle=ang,
                         court=(-1.7, -0.7, 1.7, 0.7))
    return s, RD.load(g.board(tmp_path, body))


def cons(pose):
    return {"placement": {"template": {"bank": {"kind": "replicate", "source": "A", "at": {"B": pose}}}}}


def test_layout_copy_is_rigid(tmp_path):
    s, B = placed(tmp_path)
    t, = TP.load(B, cons([70, 35, 90]), s)
    mv, rep = TP.place_replica(B, {}, t)
    assert rep["placed"] == 1 and len(mv) == 6
    a, b, P_ = s["block_instances"]["A"]["refs"], s["block_instances"]["B"]["refs"], B["parts"]
    d = lambda m, i, j: round(((P_[m[i]]["pos"][0] - P_[m[j]]["pos"][0]) ** 2 + (P_[m[i]]["pos"][1] - P_[m[j]]["pos"][1]) ** 2) ** 0.5, 2)
    cross = lambda m: round((P_[m["R1"]]["pos"][0] - P_[m["U1"]]["pos"][0]) * (P_[m["U4"]]["pos"][1] - P_[m["U1"]]["pos"][1])
                            - (P_[m["R1"]]["pos"][1] - P_[m["U1"]]["pos"][1]) * (P_[m["U4"]]["pos"][0] - P_[m["U1"]]["pos"][0]), 1)
    assert all(d(a, i, j) == d(b, i, j) for i in a for j in a) and cross(a) == cross(b)      # same shape, not mirrored
    assert all((P_[b[k]]["angle"] - P_[a[k]]["angle"]) % 360 == 90 for k in a)
    assert not any(LGL.Legal(B, {}, ()).issues().values())


def test_illegal_or_disallowed_copy_is_refused(tmp_path):
    s, B = placed(tmp_path)
    t, = TP.load(B, cons([98, 20, 0]), s)
    start = {r: tuple(p["pos"]) for r, p in B["parts"].items()}
    mv, rep = TP.place_replica(B, {}, t)
    assert not mv and rep["refused"] and {r: tuple(p["pos"]) for r, p in B["parts"].items()} == start
    with pytest.raises(ValueError, match="rotation must be one of"):
        TP.load(B, cons([70, 20, 45]), s)
    with pytest.raises(ValueError, match="no block instance"):
        TP.load(B, cons([70, 20, 0]), {})
