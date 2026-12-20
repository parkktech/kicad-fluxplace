"""knowledge.py: the knowledge base behind the AI decision points (sources, retrieval, prompt block, audit ids, inbox)."""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import constraints as C, decider as DC, knowledge as KB, limits as LM, outputs as OUT, review as R

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "knowledge")
Q = {"id": "waive:POWER_WIDTH:U1", "topic": "waiver", "found": "POWER_WIDTH: +5V 0.2 mm < 0.6 mm", "default": "fix", "settle": "datasheet",
     "options": [{"choice": "waive", "consequence": "accept"}, {"choice": "fix", "consequence": "stays"}]}


def own(monkeypatch, tmp_path, *names):
    """the fixture files as fluxplace's own docs (the conftest already points FLUXPLACE_KNOWLEDGE_DIR at a tmp dir)."""
    d = tmp_path / "_knowledge"
    d.mkdir(exist_ok=True)
    for n in names or ("ONE-SHOT-LEDGER.md",):
        shutil.copy(os.path.join(FIX, n), d / n)
    return d


def echo_stub(answer):
    """a model command that writes the prompt it got to ./prompt.txt-like sink (argv[2]) and prints `answer`."""
    code = "import sys; open(sys.argv[2], 'w').write(sys.stdin.read()); print(sys.argv[1])"
    return lambda sink: {"ai": {"decide": "on", "decide_cmd": [sys.executable, "-c", code, json.dumps(answer), str(sink)]}}


def test_missing_sources_give_no_entries_and_no_block(tmp_path):
    assert KB.sources({"ai": {"knowledge": [str(tmp_path / "nope.md")]}}) == []
    assert KB.relevant({"code": "POWER_WIDTH"}) == [] and KB.for_prompt({"code": "POWER_WIDTH"}) == ([], [])
    assert KB.block([]) == ""


def test_parser_reads_the_project_decision_table(tmp_path):
    E = KB.parse(os.path.join(FIX, "DECISIONS.md"))
    rows = {e["id"]: e for e in E if e["kind"] == "row"}
    assert set(rows) == {"DECISIONS:D55", "DECISIONS:D71da", "DECISIONS:D71hf"}            # header and separator are not entries
    d55 = rows["DECISIONS:D55"]
    assert "SP0504BAHTG" in d55["mpns"] and {"D7", "D8"} <= set(d55["refs"]) and d55["line"] == 9
    assert rows["DECISIONS:D71da"]["date"] == "2026-11-23" and rows["DECISIONS:D55"]["date"] == "2026-08-10"   # row date, else the heading's
    assert any(e["kind"] == "section" for e in E)


def test_retrieval_ranks_the_ledger_row_with_the_same_code_first(monkeypatch, tmp_path):
    own(monkeypatch, tmp_path)
    got = KB.relevant({"code": "POWER_WIDTH", "text": "power track width pair skew open net via"}, k=3)
    assert got[0]["id"] == "ONE-SHOT-LEDGER:L7" and got[0]["rank"][0] == 1 and "POWER_WIDTH" in got[0]["codes"]
    assert "neck-down" in got[0]["snippet"] and len(got[0]["snippet"]) <= KB.SNIPPET
    # tiers: an MPN hit outranks any keyword hit; a project file comes in through [ai] knowledge
    cons = {"ai": {"knowledge": [os.path.join(FIX, "DECISIONS.md")]}}
    got = KB.relevant({"mpns": ["SP0504BAHTG"], "text": "power track width rail pour"}, k=2, cons=cons)
    assert got[0]["id"] == "DECISIONS:D55" and got[0]["rank"][:2] == (0, 1)
    assert len(KB.relevant({"code": "POWER_WIDTH", "text": "power width pair skew"}, k=3, budget=1)) == 1      # the token budget cuts the list


def test_index_is_cached_by_mtime(monkeypatch, tmp_path):
    d = own(monkeypatch, tmp_path)
    assert KB.relevant({"code": "CN_LOW"}) == []
    with open(d / "ONE-SHOT-LEDGER.md", "a") as fh:
        fh.write("| 2026-11-29 | gnss check | CN_LOW WARN | antenna feed over a split | keep the feed over solid ground | 31 -> 42 dB-Hz |\n")
    assert [e["codes"] for e in KB.relevant({"code": "CN_LOW"})] == [["CN_LOW"]]


def test_constraints_resolve_ai_knowledge_beside_the_project_root(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "DECISIONS.md").write_text("x")
    (tmp_path / "W1" / "inputs").mkdir(parents=True)
    p = tmp_path / "W1" / "inputs" / "c.toml"
    p.write_text('[ai]\nknowledge = ["docs/DECISIONS.md", "docs/absent.md"]\n')
    assert C.load(str(p))["ai"]["knowledge"] == [str(tmp_path / "docs" / "DECISIONS.md"), "docs/absent.md"]


def test_decider_prompt_has_the_knowledge_block_and_the_record_carries_the_ids(monkeypatch, tmp_path):
    monkeypatch.delenv("FLUXPLACE_AI_OFFLINE", raising=False)
    monkeypatch.setenv("FLUXPLACE_AI", "1")                              # the model command below is a fake one
    own(monkeypatch, tmp_path)
    log = tmp_path / "log"
    cons = echo_stub({"choice": "waive", "rationale": "inside the drop budget", "evidence": ["finding"]})(tmp_path / "prompt.txt")
    d = DC.decide(Q, ["finding POWER_WIDTH: +5V"], cons, str(log))
    text = (tmp_path / "prompt.txt").read_text()
    assert KB.HEAD in text and "[ONE-SHOT-LEDGER:L7] ONE-SHOT-LEDGER.md:7" in text
    assert d["knowledge"][0] == "ONE-SHOT-LEDGER:L7"
    assert json.loads(open(log / DC.LOG).read().splitlines()[-1])["knowledge"] == d["knowledge"]
    # the knowledge is advice, not part of the question: a later ledger row does not invalidate the cached decision
    with open(tmp_path / "_knowledge" / "ONE-SHOT-LEDGER.md", "a") as fh:
        fh.write("| 2026-11-29 | x | POWER_WIDTH again | y | z | 1 -> 0 |\n")
    d2 = DC.decide(Q, ["finding POWER_WIDTH: +5V"], {"ai": {"decide": "on", "decide_cmd": ["/nonexistent"]}}, str(log))
    assert d2["by"] == "cache" and d2["knowledge"] == d["knowledge"]
    # learn hook: the choice left the default -> one candidate row in the inbox (once), KNOWLEDGE.md untouched
    inbox = (tmp_path / "_knowledge" / KB.INBOX).read_text()
    assert inbox.count("| decision |") == 1 and "chose waive over the default fix" in inbox
    assert not (tmp_path / "_knowledge" / "KNOWLEDGE.md").exists()


def test_default_choice_and_learn_off_write_no_inbox_row(monkeypatch, tmp_path):
    monkeypatch.delenv("FLUXPLACE_AI_OFFLINE", raising=False)
    monkeypatch.setenv("FLUXPLACE_AI", "1")                              # the model command below is a fake one
    cons = echo_stub({"choice": "fix", "rationale": "r", "evidence": ["e"]})(tmp_path / "p.txt")
    assert DC.decide(Q, [], cons, str(tmp_path / "log"))["knowledge"] == []
    assert not (tmp_path / "_knowledge" / KB.INBOX).exists()
    assert KB.learn("decision", "rule", "ev", "run", {"ai": {"learn": "off"}}) is None
    k = KB.learn("decision", "rule | with a pipe", "ev", "run")
    assert KB.learn("decision", "rule | with a pipe", "ev", "run") == k
    assert (tmp_path / "_knowledge" / KB.INBOX).read_text().count(f"| {k} |") == 1


def test_act_prompt_and_record_carry_the_packet_knowledge(monkeypatch, tmp_path):
    monkeypatch.delenv("FLUXPLACE_AI_OFFLINE", raising=False)
    monkeypatch.setenv("FLUXPLACE_AI", "1")                              # the model command below is a fake one
    own(monkeypatch, tmp_path)
    ids, lines = KB.for_prompt(KB.query_of("open", nets=["N1"], stage="close", text="open net fine-pitch pad via sealed pocket"))
    assert ids == ["ONE-SHOT-LEDGER:L9"]
    pk = {"gap": {"id": "g1", "kind": "open", "net": "N1"}, "actions": "give_up {why}", "knowledge": lines}
    cons = echo_stub({"actions": [{"do": "rip", "net": "N2", "ids": ["aaaaaaaa"]}], "why": "frees the pocket"})(tmp_path / "prompt.txt")
    cons["ai"]["tools"] = False
    env = DC.act(pk, cons, str(tmp_path / "ai"), "open:N1")
    assert env["actions"][0]["do"] == "rip" and KB.HEAD in (tmp_path / "prompt.txt").read_text()
    row = json.loads(open(tmp_path / "ai" / DC.LOG).read().splitlines()[-1])
    assert row["knowledge"] == ids
    assert DC.act(dict(pk, knowledge=[]), {"ai": {"decide": "on", "decide_cmd": ["/nonexistent"]}}, str(tmp_path / "ai"), "open:N1")   # same packet, other lessons: cached


def test_ai_waiver_query_uses_the_finding_code_and_logs_the_ids(monkeypatch, tmp_path):
    monkeypatch.delenv("FLUXPLACE_AI_OFFLINE", raising=False)
    monkeypatch.setenv("FLUXPLACE_AI", "1")                              # the model command below is a fake one
    own(monkeypatch, tmp_path)
    cons = echo_stub({"choice": "fix", "rationale": "no datasheet line", "evidence": ["finding"]})(tmp_path / "prompt.txt")
    f = R._f(R.FAIL, "POWER_WIDTH", "+5V: 0.2 mm < 0.6 mm", refs=["U1"])
    out = R.ai_waive([f], {"log_dir": str(tmp_path / "log"), "mpn_map": {"U1": "TPS54360BDDAR"}}, cons, None)
    assert out == [f] and "[ONE-SHOT-LEDGER:L7]" in (tmp_path / "prompt.txt").read_text()
    assert json.loads(open(tmp_path / "log" / DC.LOG).read().splitlines()[-1])["knowledge"][0] == "ONE-SHOT-LEDGER:L7"


def test_review_prints_relevant_knowledge_for_a_fail_only(monkeypatch, tmp_path):
    own(monkeypatch, tmp_path)
    fs = [R._f(R.FAIL, "POWER_WIDTH", "+5V: 0.2 mm < 0.6 mm", refs=["U1"]), R._f(R.WARN, "PAIR_SKEW", "ETH skew 0.4 mm")]
    L = R.knowledge_lines(fs, {}, {})
    assert L and len(L) <= 3 and L[0].startswith("  knowledge POWER_WIDTH: [ONE-SHOT-LEDGER:L7] ONE-SHOT-LEDGER.md:7")
    assert not any("knowledge PAIR_SKEW" in l for l in L)
    assert R.knowledge_lines(fs, {"ai": {"knowledge_k": 0}}, {}) == []
    # the compact report (default output) keeps the lines; a long raw report is where they would be cut
    raw = "REVIEW (review) - b\n" + "\n".join(f"  FAIL POWER_WIDTH                  net{i}: 0.2 mm < 0.6 mm" for i in range(400)) \
        + "\nreview: 400 FAIL, 0 WARN, 0 INFO\n" + "\n".join(L)
    assert L[0][:150] in OUT.compact_text("review", raw, 1)[0]


def test_limit_research_prompt_gets_knowledge_and_logs_the_ids(monkeypatch, tmp_path):
    own(monkeypatch, tmp_path)
    monkeypatch.setenv("FLUXPLACE_LIMITS_DIR", str(tmp_path / "limits"))
    seen = {}

    def fake(text, *a, **k):
        seen["text"] = text
        return None, "stub"
    monkeypatch.setattr(DC, "call_model", fake)
    assert LM.research("pair_skew", "testbus", 0.9, 0.1, "mm", {}, str(tmp_path / "log"), ctx="short pair", force=True) is None
    assert "[ONE-SHOT-LEDGER:L8]" in seen["text"]
    assert json.loads(open(tmp_path / "log" / DC.LOG).read().splitlines()[-1])["knowledge"] == ["ONE-SHOT-LEDGER:L8"]
