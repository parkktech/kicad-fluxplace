"""critique.py: master-review findings stay open until answered by a rule with a test, or by a reason; no review is not a pass."""
import json

import planboards as g
import pytest

from fluxplace import critique as CQ
from fluxplace import startcard as SC


def board(tmp_path, name="b.kicad_pcb", x=20):
    return g.write(tmp_path, g.fp("R1", x, 20, [g.pad("1", -1, 0, "A"), g.pad("2", 1, 0, "B")]), name)


def rules_dir(tmp_path):
    d = tmp_path / "rules"
    d.mkdir(exist_ok=True)
    (d / "test_rule.py").write_text("def test_via_count():\n    pass\n")
    return str(d)


def test_no_review_is_not_a_pass(tmp_path):
    b = board(tmp_path)
    assert CQ.check(b)[:2] == ("UNCHECKED", "not reviewed")
    assert CQ.card_lines(b) == ["REVIEW: not reviewed"]
    with open(CQ.findings_path(b), "w") as fh:
        json.dump({"reviews": [], "findings": []}, fh)
    assert CQ.check(b)[0] == "UNCHECKED"


def test_review_with_no_findings_passes_that_version_only(tmp_path):
    b = board(tmp_path)
    CQ.mark_reviewed(b)
    assert CQ.check(b)[0] == "PASS"
    board(tmp_path, x=25)
    assert CQ.check(b) == ("UNCHECKED", "this version of the board is not reviewed", [])


def test_open_stop_blocks_and_minor_only_warns(tmp_path):
    b = board(tmp_path)
    CQ.add(b, "MINOR", "uneven row", "R1", "align rows")
    st, detail, blockers = CQ.check(b)
    assert st == "WARN" and "uneven row" in detail and blockers == []
    CQ.add(b, "STOP", "neck in the supply copper", "net A", "size necks by current")
    st, detail, blockers = CQ.check(b)
    assert st == "FAIL" and "2 open finding(s) (1 STOP, 1 MINOR)" in detail and len(blockers) == 1
    assert [f["severity"] for f in CQ.open_findings(b)] == ["STOP", "MINOR"]


def test_a_changed_board_keeps_its_findings(tmp_path):
    b = board(tmp_path)
    CQ.add(b, "MAJOR", "no return via", "net A", "return via at every layer change")
    board(tmp_path, x=25)
    assert CQ.check(b)[0] == "FAIL" and len(CQ.open_findings(b)) == 1


def test_answered_finding_does_not_come_back(tmp_path):
    b, t = board(tmp_path), rules_dir(tmp_path)
    a = CQ.add(b, "STOP", "too few vias", "net A", "via count from current")
    c = CQ.add(b, "MAJOR", "tight to the edge", "R1", "keep a margin")
    CQ.answer(b, a["id"], "rule", "", "test_rule.py::test_via_count", tests_dir=t)
    CQ.answer(b, c["id"], "reason", "the case allows it", tests_dir=t)
    board(tmp_path, x=25)
    assert CQ.add(b, "STOP", "Too few  vias", "net A", "other words")["status"] == "rule"
    assert CQ.add(b, "MAJOR", "tight to the edge", "R1", "keep a margin")["status"] == "reason"
    assert CQ.open_findings(b, tests_dir=t) == [] and len(CQ.load(b)["findings"]) == 2
    assert CQ.add(b, "STOP", "a new one", "R1", "r", id=a["id"])["id"] not in (a["id"], c["id"])


def test_an_answer_needs_a_real_test_or_a_reason(tmp_path):
    b, t = board(tmp_path), rules_dir(tmp_path)
    i = CQ.add(b, "STOP", "x", "R1", "r")["id"]
    for kind, text, test in (("rule", "", ""), ("rule", "", "test_nothing"), ("rule", "", "test_other.py::test_via_count"),
                             ("reason", "  ", ""), ("waive", "y", "")):
        with pytest.raises(CQ.CritiqueError):
            CQ.answer(b, i, kind, text, test, tests_dir=t)
    with pytest.raises(CQ.CritiqueError):
        CQ.answer(b, "F99", "reason", "y")
    assert len(CQ.open_findings(b)) == 1
    CQ.answer(b, i, "rule", "", "test_via_count", tests_dir=t)
    assert CQ.open_findings(b, tests_dir=t) == []
    (tmp_path / "rules" / "test_rule.py").write_text("")                          # the test is gone: open again
    assert [f["id"] for f in CQ.open_findings(b, tests_dir=t)] == [i]


@pytest.mark.parametrize("text", [
    "{ not json", "[]", "{}", '{"reviews": [], "findings": [{"id": "F1"}]}',
    '{"reviews": [], "findings": "none"}', '{"reviews": [{}], "findings": []}'])
def test_malformed_file_fails_and_is_never_clean(tmp_path, text):
    b = board(tmp_path)
    with open(CQ.findings_path(b), "w") as fh:
        fh.write(text)
    with pytest.raises(CQ.CritiqueError, match="critique.json"):
        CQ.open_findings(b)
    assert CQ.check(b)[0] == "FAIL" and "NOT clean" in CQ.card_lines(b)[0]


@pytest.mark.parametrize("change", [{"severity": "BAD"}, {"status": "closed"}, {"status": "rule"}, {"status": "reason"}])
def test_a_hand_edit_cannot_close_a_finding(tmp_path, change):
    b = board(tmp_path)
    CQ.add(b, "STOP", "x", "R1", "r")
    d = CQ.load(b)
    d["findings"][0].update(change)
    with open(CQ.findings_path(b), "w") as fh:
        json.dump(d, fh)
    with pytest.raises(CQ.CritiqueError):
        CQ.load(b)


def test_request_carries_brief_target_and_earlier_findings(tmp_path):
    b = board(tmp_path)
    (tmp_path / "out").mkdir()
    done = board(tmp_path / "out", "routed.kicad_pcb", x=30)
    CQ.add(b, "STOP", "open one", "R1", "r")
    i = CQ.add(b, "MINOR", "settled one", "R1", "r")["id"]
    CQ.answer(b, i, "reason", "wanted so")
    with open(CQ.request(done, str(tmp_path / "req.md"), beside=b)) as fh:
        t = fh.read()
    assert "master PCB engineer" in t and "Board: routed.kicad_pcb" in t and CQ.findings_path(b) in t
    assert "open one" in t.split("## Open findings")[1].split("## Answered")[0] and "reason: wanted so" in t.split("## Answered")[1]


def test_start_card_counts_and_lists_the_first_few(tmp_path):
    b = board(tmp_path)
    assert "REVIEW: not reviewed" in SC.card(str(tmp_path))
    for n in range(5):
        CQ.add(b, "MAJOR", f"thing {n} " + "long " * 60, "R1", "r")
    t = SC.card(str(tmp_path))
    assert "REVIEW: 5 open finding(s) (5 MAJOR)" in t and "thing 2" in t and "thing 3" not in t and len(t) < 2600
