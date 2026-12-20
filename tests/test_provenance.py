"""One record of what a result was made from, the same shape in parts, review, bom-opt, pipeline and plan-compare."""
import json

import planboards as PB

import cli
from fluxplace import provenance as PV

SPEC = {"components": [{"ref": "R1", "value": "10k", "lib": "Resistor_SMD", "fp": "R_0402_1005Metric", "mpn": "X1"},
                       {"ref": "R2", "value": "10k", "lib": "Resistor_SMD", "fp": "R_0402_1005Metric", "mpn": "X1"}],
        "nets": {"N1": [["R1", "1"], ["R2", "1"]], "N2": [["R1", "2"], ["R2", "2"]]}}


def spec(tmp_path, d=SPEC):
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(d))
    return str(p)


def test_record_holds_code_kicad_inputs_and_no_clock_or_folder(tmp_path):
    p = spec(tmp_path)
    a = PV.record(seed=3, spec=p, board=str(tmp_path / "gone.kicad_pcb"), constraints=None)
    assert a == PV.record(seed=3, spec=p, board=str(tmp_path / "gone.kicad_pcb"), constraints=None)
    assert set(a) == {"format", "tool", "kicad", "inputs", "seed"} and set(a["inputs"]) == {"spec", "board"}
    assert a["inputs"]["spec"]["sha256"] == PV.file_sha256(p) and a["inputs"]["board"]["sha256"] is None        # named, not readable: said
    assert str(tmp_path) not in json.dumps(a) and "unreadable" in PV.line(a)


def test_changed_names_what_changed(tmp_path):
    p = spec(tmp_path)
    a = PV.record(spec=p)
    assert PV.changed(a, PV.record(spec=p)) == [] and PV.changed(None, a) == ["provenance"]
    spec(tmp_path, dict(SPEC, note="x"))
    assert PV.changed(a, PV.record(spec=p, seed=1)) == ["seed", "spec"]
    assert PV.changed(a, dict(a, tool={}, kicad="11")) == ["tool", "kicad"]


def test_a_block_file_is_an_input_of_the_spec(tmp_path):
    (tmp_path / "b.json").write_text("{}")
    p = spec(tmp_path, {"replicate": [{"instance": "A", "block": "b.json"}, {"instance": "B", "block": "b.json"}]})
    a = PV.record(spec=p)
    assert set(a["inputs"]) == {"spec", "block:b.json"}
    (tmp_path / "b.json").write_text('{"x": 1}')
    assert PV.changed(a, PV.record(spec=p)) == ["block:b.json"]


def test_parts_review_and_bom_opt_carry_it(tmp_path, capsys):
    p = spec(tmp_path)
    two = lambda r, x: PB.fp(r, x, 20, [PB.pad("1", -0.5, 0, "N1"), PB.pad("2", 0.5, 0, "N2")])
    b = PB.write(tmp_path, two("R1", 20) + two("R2", 30))
    for argv in (["parts", p, "--no-api", "--json"], ["bom-opt", "--spec", p, "--json", str(tmp_path / "bom.json")],
                 ["review", "--board", b, "--spec", p, "--no-api", "--json", str(tmp_path / "r.json"), "--fail-on", "never"]):
        try:
            cli.main(argv)
        except SystemExit:
            pass
        out = capsys.readouterr().out
        if argv[0] == "parts":
            assert json.loads(out[out.index("{"):])["provenance"]["inputs"]["spec"]["sha256"] == PV.file_sha256(p)
    assert json.load(open(tmp_path / "bom.json"))["provenance"]["inputs"]["spec"]["sha256"] == PV.file_sha256(p)
    assert isinstance(json.load(open(tmp_path / "r.json")), list)                                              # the shape other tools read is kept
    s = json.load(open(tmp_path / "r.provenance.json"))
    assert s["inputs"]["board"]["sha256"] == PV.file_sha256(b) and s["report"] == PV.file_sha256(str(tmp_path / "r.json"))


def test_a_run_shows_where_its_chain_breaks(tmp_path):
    f = lambda n, t: (tmp_path / n).write_text(t) and str(tmp_path / n)
    a, b, c = f("a", "1"), f("b", "2"), f("c", "3")
    p = PV.record()
    PV.stage(str(tmp_path), "place", a, b, p)
    PV.stage(str(tmp_path), "route", b, c, p)
    assert PV.breaks(str(tmp_path), ["place", "route", "review"]) == []
    PV.stage(str(tmp_path), "review", a, a, dict(p, kicad="other"))
    assert PV.breaks(str(tmp_path), ["place", "route", "review"]) == [("review", "its input board is not the result of route"),
                                                                      ("place", "made with a different kicad than review"), ("route", "made with a different kicad than review")]
