"""SUPPORT_PART_FAR grades by the source of its limit, and bulk is not handed to an IC whose datasheet asks for none (can1046: C406/C407,
the removed ISOW1044's 10 uF, were re-attributed to the new TCAN1046 at 48-50 mm and FAILed against the unverified 15 mm default)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import preroute as PR, clusters as CL, powerbudget as PB  # noqa: E402

UNV = "default 10/15 mm, unverified: path inductance at pour width below the ESL of a bulk part (a datasheet bulk_mm replaces it)"


def _row(ref, source, klass, role="bulk"):
    return {"ref": ref, "net": "+5V", "pad": "3", "cls": "rail", "role": role, "dist": 48.0, "limit": 15.0, "target": 10.0, "source": source,
            "klass": klass, "sure": True, "how": "bulk"}


def test_unverified_default_limit_warns_and_a_sourced_limit_fails(monkeypatch):
    cl = [{"ic": "U1", "supports": [_row("C1", UNV, "INF"), _row("C2", "datasheet fact bulk_mm of X (x.pdf#p9)", "REQ")]}]
    monkeypatch.setattr(CL, "build", lambda B, cons, spec: (cl, None))
    f = {x["refs"][0]: x for x in PR.support_far({}, None, None)}
    assert f["C1"]["level"] == "WARN" and "unverified" in f["C1"]["msg"]
    assert f["C2"]["level"] == "FAIL"


def test_ic_whose_facts_say_no_bulk_is_not_a_bulk_owner():
    spec = {"components": [{"ref": "U1", "mpn": "TCAN"}, {"ref": "U2", "mpn": "BUCK"}]}
    facts = {"TCAN": {"no_bulk": True}, "BUCK": {"bulk_mm": {"VIN": 4}}}
    assert PB.asks_no_bulk(spec, "U1", facts, {}) is True
    assert PB.asks_no_bulk(spec, "U2", facts, {}) is False
    assert PB.asks_no_bulk(spec, "U9", facts, {}) is False          # no facts: nothing is known, the default grading stands


def test_no_bulk_is_a_recordable_fact():
    from fluxplace import elec as EL
    assert "no_bulk" in EL.FACT_KEYS
