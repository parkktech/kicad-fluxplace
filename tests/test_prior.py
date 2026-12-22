"""[parts] prior: the previous versions are read before any network lookup."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import constraints as C, parts as P, questions as QS      # noqa: E402

PM = {"IN": "1", "GND": "2", "OUT": "3"}


def comp(ref, mpn, fp="SOT-23", **kw):
    return {"ref": ref, "value": "x", "fp": fp, "mpn": mpn, **kw}


def project(tmp_path):
    (tmp_path / "old.json").write_text(json.dumps({"components": [
        comp("U9", "ACME-1", mfr="Acme", package="SOT-23", pinmap=PM, pinmap_source="ACME-1.pdf#p2"),
        comp("U8", "ACME-2", mfr="Acme")], "nets": {}}))
    (tmp_path / "bom.csv").write_text("Refs,MPN,Manufacturer\nU8,ACME-2,Other\nR1,RES-1,Resco\n")
    (tmp_path / "c.toml").write_text('[parts]\nprior = ["old.json", "bom.csv"]\n')
    return C.load(str(tmp_path / "c.toml"))


def fix(tmp_path, spec, cons, **kw):
    sess = QS.Session(str(tmp_path / "b.kicad_pcb"), {}, {}, False, "parts")
    res = P.evaluate(spec, cons, session=sess, **kw)
    return {c["ref"]: c for c in P.apply_fix(spec, res, res["data"], sess)[0]["components"]}


def test_previous_version_answers_before_the_network(tmp_path, monkeypatch):
    cons, asked = project(tmp_path), []
    monkeypatch.setattr(P, "fetch_data", lambda m, **k: asked.extend(sorted(m)) or {x: None for x in m})
    monkeypatch.setattr(P, "fetch_stock", lambda m, **k: asked.append(("stock", sorted(m))) or {})
    spec = {"components": [comp("U1", "ACME-1", pinmap=PM), comp("U2", "ACME-2"), comp("R1", "RES-1"), comp("U3", "NEW-1")], "nets": {}}
    by = fix(tmp_path, spec, cons)
    assert asked == ["ACME-2", "NEW-1", "RES-1", ("stock", ["ACME-1", "ACME-2", "NEW-1", "RES-1"])]     # stock is always live
    assert (by["U1"]["mfr"], by["U1"]["package"], by["U1"]["pinmap_source"]) == ("Acme", "SOT-23", "ACME-1.pdf#p2")
    assert by["U2"]["mfr"] == "Acme" and by["R1"]["mfr"] == "Resco" and "mfr" not in by["U3"]           # the earlier entry wins


def test_citation_needs_the_same_footprint_and_pinmap(tmp_path):
    cons = project(tmp_path)
    spec = {"components": [comp("U1", "ACME-1", fp="SOT-89", pinmap=PM), comp("U2", "ACME-1", pinmap={**PM, "IN": "3", "OUT": "1"})], "nets": {}}
    by = fix(tmp_path, spec, cons, api=False)                                                           # offline works too
    assert by["U1"]["mfr"] == "Acme" and "pinmap_source" not in by["U1"] and "pinmap_source" not in by["U2"]


def test_missing_prior_file_stops(tmp_path):
    (tmp_path / "c.toml").write_text('[parts]\nprior = ["gone.json"]\n')
    with pytest.raises(SystemExit, match="gone.json"):
        C.load(str(tmp_path / "c.toml"))
