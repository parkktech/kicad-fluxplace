"""Six enclosure / fab cases on one netlist: rejected, unknown and ranked, the same way every time."""
import json

import pcbgen as g
import pytest

import cli
from fluxplace import casecompare as CC

GATES = ("electrical", "thermal", "cost")
POLICY = 'require = ["approval", "envelope", "enclosure_source", "process_source"]\n'
BODIES = [(130, 100, 46), (120, 95, 41), (110, 90, 36)]
NETS = {"N1": [["J1", "1"], ["R1", "1"]], "N2": [["R1", "2"], ["R2", "1"]], "GND": [["J1", "2"], ["R2", "2"]]}


def toml(v):
    return "{" + ", ".join(f"{k} = {x}" for k, x in v.items()) + "}" if isinstance(v, dict) else json.dumps(v)


def case_dir(tmp_path, cases=None, approved='approved = "fixture"', lever=20, policy=POLICY):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "spec.json").write_text(json.dumps({"components": [{"ref": r} for r in ("J1", "R1", "R2")], "nets": NETS}))
    (tmp_path / "ev.md").write_text("fixture evidence")
    txt = f'netlist = "spec.json"\nseed = 7\n{approved}\n{policy}bodies_mm = {[list(b) for b in BODIES]}\nprocesses = ["conventional", "HDI"]\n'
    for b in BODIES:
        for proc in ("conventional", "HDI"):
            k = f"{b[0]}-{proc}"
            o = dict(drop=(), status="pass", size=(b[0] - 20, b[1] - 20), lever=lever, nets=NETS)
            o.update((cases or {}).get(k, {}))
            net = {(r, p): n for n, v in o["nets"].items() for r, p in v}
            body = g.fp("J1", 20, 20, [g.pad("1", -1, 0, net[("J1", "1")]), g.pad("2", 1, 0, net[("J1", "2")])], court=(-4, -3, 4, 3))
            body += g.two("R1", 40, 20, net[("R1", "1")], net[("R1", "2")], court=(-1, -.5, 1, .5)) + g.two("R2", 60, 20, net[("R2", "1")], net[("R2", "2")], court=(-1, -.5, 1, .5))
            g.board(tmp_path, body, name=k + ".kicad_pcb", outline=(0, 0, *o["size"]))
            (tmp_path / (k + ".toml")).write_text(f"""[fab]
min_track_mm = 0.127
min_clearance_mm = 0.127
[plan]
fail_on_power_no_plane = false
[enclosure]
inner_height_mm = {b[2] - 5}
board_bottom_mm = 6.0
board_thickness_mm = 1.6
source = "fixture"
[enclosure.connector.J1]
body = {{extent = [-4, -3, 4, 3], z = [0, 10], source = "fixture"}}
mated = {{extent = [-4, -9, 4, 3], z = [0, 12], source = "fixture"}}
lever = {{extent = [-5, -9, 5, 4], z = [5, {o['lever']}], source = "fixture"}}
[placement.heights]
"R*" = 1.0
""")
            rows = {"body_mm": list(b), "process": proc, "board": k + ".kicad_pcb", "constraints": k + ".toml", "deduct_mm": {"wall": 2.5, "boss": 6.0},
                    "enclosure_source": "ev.md", "process_source": "ev.md"}
            txt += "[[case]]\n" + "".join(f"{a} = {toml(v)}\n" for a, v in rows.items() if a not in o["drop"])
            for gate in GATES:
                txt += f'[case.gate.{gate}]\nstatus = "{o["status"] if gate == "thermal" else "pass"}"\nevidence = "ev.md"\n'
    p = tmp_path / "cases.toml"
    p.write_text(txt)
    return str(p)


def by(r):
    return {c["name"]: c for c in r["cases"]}


def test_six_cases_rank_by_volume_and_reproduce(tmp_path, capsys):
    p = case_dir(tmp_path)
    cli.main(["plan-compare", p])
    a = (tmp_path / "cases.compare.json").read_bytes()
    r = json.loads(a)
    assert r["complete"] and r["provenance"]["seed"] == 7 and r["ranking"][:2] == ["110x90x36 conventional", "110x90x36 hdi"] and len(r["ranking"]) == 6
    assert "no case has been routed" in (tmp_path / "cases.compare.md").read_text()
    cli.main(["plan-compare", p])
    assert (tmp_path / "cases.compare.json").read_bytes() == a and "same inputs, same result" in capsys.readouterr().out


def test_smallest_case_is_not_ranked_past_a_failed_gate(tmp_path):
    other = {"N1": NETS["N2"], "N2": NETS["N1"], "GND": NETS["GND"]}
    r = CC.run(case_dir(tmp_path, {"110-conventional": {"status": "fail"}, "110-HDI": {"lever": 27}, "120-conventional": {"size": (120, 70)},
                                   "120-HDI": {"nets": other}}))
    c = by(r)
    why = {k: [n for n, v in c[k]["checks"].items() if v[0] == "fail"] for k in c}
    assert why["110x90x36 conventional"] == ["thermal"] and why["110x90x36 hdi"] == ["envelope"]
    assert why["120x95x41 conventional"] == ["outline"] and why["120x95x41 hdi"] == ["netlist"]
    assert r["ranking"] == ["130x100x46 conventional", "130x100x46 hdi"]


def test_missing_evidence_is_unknown_and_unranked(tmp_path):
    r = CC.run(case_dir(tmp_path, {"110-conventional": {"drop": ("deduct_mm",)}, "110-HDI": {"drop": ("process_source",)}, "120-HDI": {"status": "unknown"}}))
    assert [n for n, c in by(r).items() if c["status"] == "unknown"] == ["120x95x41 hdi", "110x90x36 conventional", "110x90x36 hdi"]
    assert not r["complete"] and len(r["ranking"]) == 3
    r = CC.run(case_dir(tmp_path / "b", approved=""))
    assert r["ranking"] == [] and "approval" in by(r)["120x95x41 hdi"]["checks"]["inputs"][1]


def test_absent_cases_are_named(tmp_path):
    p = tmp_path / "cases.toml"
    p.write_text('bodies_mm = [[120, 95, 41]]\nprocesses = ["conventional", "HDI"]\n')
    with pytest.raises(SystemExit) as e:
        cli.main(["plan-compare", str(p)])
    r = json.load(open(tmp_path / "cases.compare.json"))
    assert e.value.code == 1 and r["not_supplied"] == ["120x95x41 conventional", "120x95x41 hdi"] and not r["complete"]


def test_a_part_or_net_change_reopens_its_checks_only(tmp_path):
    p = case_dir(tmp_path)
    a = CC.run(p)
    assert CC.reopened(a, CC.run(p)) == []
    s = json.loads((tmp_path / "spec.json").read_text())
    s["components"][1]["mpn"] = "OTHER"
    (tmp_path / "spec.json").write_text(json.dumps(s))
    hit = {x["check"] for x in CC.reopened(a, CC.run(p)) if x["case"] == "120x95x41 hdi"}
    assert hit == {"netlist", "floorplan", "escape and routing plan", "electrical", "thermal", "cost"}
    (tmp_path / "spec.json").write_text(json.dumps(dict(s, components=[{"ref": r} for r in ("J1", "R1", "R2")])))
    (tmp_path / "120-HDI.toml").write_text((tmp_path / "120-HDI.toml").read_text() + "# note\n")
    hit = {(x["case"], x["check"]) for x in CC.reopened(a, CC.run(p))}
    assert {c for c, _ in hit} == {"120x95x41 hdi"} and ("120x95x41 hdi", "netlist") not in hit and ("120x95x41 hdi", "envelope") in hit


def test_nothing_is_demanded_that_the_file_does_not_ask(tmp_path):
    """No gates, no approval, no drawings, no body: an ordinary board compares on its placement and the project's own measure."""
    p = case_dir(tmp_path)
    (tmp_path / "bare.toml").write_text((tmp_path / "120-HDI.toml").read_text().split("[enclosure]")[0])
    case = '[[case]]\nname = "{n}"\nboard = "120-HDI.kicad_pcb"\nconstraints = "bare.toml"\n[case.measure]\nunit_cost = {c}\n'
    (tmp_path / "cases.toml").write_text('netlist = "spec.json"\nrank = ["unit_cost"]\n' + case.format(n="a", c=9.5) + case.format(n="b", c=4))
    r = CC.run(p)
    c = by(r)["a"]["checks"]
    assert r["complete"] and r["ranking"] == ["b", "a"] and c["outline"][0] == c["envelope"][0] == "n/a" and not set(GATES) & set(c)
    (tmp_path / "cases.toml").write_text((tmp_path / "cases.toml").read_text().replace('"unit_cost"]', '"weight"]'))
    with pytest.raises(SystemExit, match="weight"):
        CC.run(p)


def test_a_review_reopens_on_the_inputs_it_declares(tmp_path):
    p = case_dir(tmp_path, policy=POLICY + 'gates = {electrical = ["nets"], thermal = ["board"], cost = ["parts"]}\n')
    a = CC.run(p)
    s = json.loads((tmp_path / "spec.json").read_text())
    s["components"][1]["mpn"] = "OTHER"
    (tmp_path / "spec.json").write_text(json.dumps(s))
    hit = {x["check"] for x in CC.reopened(a, CC.run(p))}
    assert "cost" in hit and not {"electrical", "thermal"} & hit
