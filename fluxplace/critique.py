"""Master engineer review of a finished place + route result: the request, the findings beside the board, and their answers.

Findings live in `<board stem>.critique.json`.  A finding stays open until it is answered by a code rule with a test, or by a
written reason.  A board with no review on file is "not reviewed", never clean; a changed board keeps its findings; a file that
cannot be read is an error, never an empty list."""
import datetime
import glob
import hashlib
import json
import os
import re

BRIEF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "master-review.md")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
SEVERITIES = ("STOP", "MAJOR", "MINOR")
BLOCKING = ("STOP", "MAJOR")
FIELDS = ("id", "severity", "text", "place", "rule", "status", "answer", "test", "board_sha256", "date")


class CritiqueError(ValueError):
    pass


def findings_path(board):
    return os.path.splitext(board)[0] + ".critique.json"


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _today():
    return datetime.date.today().isoformat()


def load(board):
    """{"reviews": [...], "findings": [...]}; both empty when there is no file."""
    p = findings_path(board)
    if not os.path.exists(p):
        return {"reviews": [], "findings": []}

    def bad(why):
        raise CritiqueError(f"{p}: {why}")
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        bad(f"cannot be read as JSON ({e})")
    if not (isinstance(d, dict) and isinstance(d.get("reviews"), list) and isinstance(d.get("findings"), list)):
        bad('must be {"reviews": [...], "findings": [...]}')
    if not all(isinstance(r, dict) and isinstance(r.get("board_sha256"), str) for r in d["reviews"]):
        bad("every review needs board_sha256")
    seen = set()
    for i, f in enumerate(d["findings"]):
        if not isinstance(f, dict):
            bad(f"finding {i + 1} is not an object")
        miss = [k for k in FIELDS if not isinstance(f.get(k), str)]
        if miss:
            bad(f"finding {f.get('id') or i + 1}: missing or not text: {', '.join(miss)}")
        if not f["id"].strip() or f["id"] in seen:
            bad(f"finding {i + 1}: id empty or used twice ({f['id']!r})")
        seen.add(f["id"])
        if f["severity"] not in SEVERITIES:
            bad(f"finding {f['id']}: severity {f['severity']!r} is not one of {', '.join(SEVERITIES)}")
        if f["status"] not in ("open", "rule", "reason"):
            bad(f"finding {f['id']}: status {f['status']!r} is not open, rule or reason")
        if f["status"] == "rule" and not f["test"].strip():
            bad(f"finding {f['id']}: answered by a rule but names no test")
        if f["status"] == "reason" and not f["answer"].strip():
            bad(f"finding {f['id']}: answered by a reason but the reason is empty")
    return d


def _save(board, d):
    p = findings_path(board)
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1)
        fh.write("\n")
    os.replace(p + ".tmp", p)


def _reviewed(d, board_file, sha):
    if not any(r["board_sha256"] == sha for r in d["reviews"]):
        d["reviews"].append({"board": os.path.basename(board_file), "board_sha256": sha, "date": _today()})


def mark_reviewed(board, reviewed=None):
    """Record that `reviewed` (default: the board itself) was reviewed; needed when a review has no findings."""
    d = load(board)
    _reviewed(d, reviewed or board, _sha(reviewed or board))
    _save(board, d)


def add(board, severity, text, place, rule, id=None, reviewed=None):
    """Store one finding.  The same text at the same place is the same finding: it is returned as it stands, answered or not."""
    d = load(board)
    sha = _sha(reviewed or board)
    _reviewed(d, reviewed or board, sha)
    key = lambda t, pl: (" ".join(t.split()).lower(), " ".join(pl.split()).lower())      # noqa: E731
    old = next((f for f in d["findings"] if key(f["text"], f["place"]) == key(text, place)), None)
    if old is None:
        if severity not in SEVERITIES or not str(text).strip():
            raise CritiqueError(f"a finding needs a severity ({', '.join(SEVERITIES)}) and a text")
        used = {f["id"] for f in d["findings"]}
        if not id or id in used:
            id = next(f"F{n}" for n in range(1, len(used) + 2) if f"F{n}" not in used)
        old = {"id": id, "severity": severity, "text": text, "place": place, "rule": rule, "status": "open", "answer": "",
               "test": "", "board_sha256": sha, "date": _today()}
        d["findings"].append(old)
    _save(board, d)
    return old


def has_test(test, tests_dir=TESTS):
    """`test_name` or `test_file.py::test_name` is a function defined in the tests folder."""
    parts = test.strip().split("::")
    name = parts[-1].split("[")[0]
    if not re.fullmatch(r"test_\w+", name):
        return False
    if len(parts) > 1:
        rel = parts[0][len("tests/"):] if parts[0].startswith("tests/") else parts[0]
        files = [os.path.join(tests_dir, rel)]
    else:
        files = glob.glob(os.path.join(tests_dir, "**", "test_*.py"), recursive=True)
    pat = re.compile(rf"^[ \t]*(async[ \t]+)?def[ \t]+{name}[ \t]*\(", re.M)
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                if pat.search(fh.read()):
                    return True
        except OSError:
            pass
    return False


def answer(board, fid, kind, text, test="", tests_dir=TESTS):
    """kind "rule": a code rule, proved by `test`.  kind "reason": why the board stays as it is."""
    d = load(board)
    f = next((f for f in d["findings"] if f["id"] == fid), None)
    if f is None:
        raise CritiqueError(f"{findings_path(board)}: no finding {fid!r}")
    if kind == "rule":
        if not has_test(test, tests_dir):
            raise CritiqueError(f"finding {fid}: test {test!r} is not in {tests_dir}; write the test first")
    elif kind == "reason":
        if not text.strip():
            raise CritiqueError(f"finding {fid}: a reason needs text")
        test = ""
    else:
        raise CritiqueError(f"finding {fid}: answer kind {kind!r} is not rule or reason")
    f.update(status=kind, answer=text.strip(), test=test.strip())
    _save(board, d)
    return f


def _open(d, tests_dir):
    """A rule answer whose test is gone is open again (checked only where the tests folder is there to look in)."""
    look = os.path.isdir(tests_dir) and (tests_dir != TESTS or os.path.exists(os.path.join(ROOT, "pyproject.toml")))
    out = [f for f in d["findings"] if f["status"] == "open" or (f["status"] == "rule" and look and not has_test(f["test"], tests_dir))]
    return sorted(out, key=lambda f: SEVERITIES.index(f["severity"]))


def open_findings(board, tests_dir=TESTS):
    """Open findings, worst first."""
    return _open(load(board), tests_dir)


def request(board, out, beside=None):
    """Write the review request for `board` to `out`.  `beside`: the board whose findings file the next run reads (default: `board`)."""
    keep = beside or board
    d = load(keep)
    with open(BRIEF, encoding="utf-8") as fh:
        brief = fh.read()
    sha = _sha(board)
    row = lambda f: f"- {f['id']} {f['severity']} {f['place']}: {f['text']}"      # noqa: E731
    still = _open(d, TESTS)
    done = [f for f in d["findings"] if f not in still]
    example = {"reviews": [{"board": os.path.basename(board), "board_sha256": sha, "date": _today()}],
               "findings": [{"id": "F1", "severity": "STOP|MAJOR|MINOR", "text": "...", "place": "...", "rule": "...", "status": "open",
                             "answer": "", "test": "", "board_sha256": sha, "date": _today()}]}
    L = [brief.rstrip(), "", "## This review", f"Board: {os.path.basename(board)} (sha256 {sha})",
         f"Write the findings to: {os.path.abspath(findings_path(keep))}",
         "Add to that file; never remove or change what is in it. Add the `reviews` entry even when you find nothing.",
         "", "```json", json.dumps(example, indent=1), "```", "", "## Open findings (do not repeat them)"]
    L += [row(f) for f in still] or ["none"]
    L += ["", "## Answered findings (do not repeat them; if a rule answer did not work on this board, report it as a new finding)"]
    L += [f"{row(f)} -> {f['status']}: {f['answer'] or f['test']}" for f in done] or ["none"]
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return out


def _short(f, width):
    return " ".join(f"{f['id']} {f['severity']} {f['place']}: {f['text']}".split())[:width]


def _state(board):
    """(open findings, "" or why this board version is not covered by a review)"""
    d = load(board)
    still = _open(d, TESTS)
    if not d["reviews"] and not d["findings"]:
        return still, "not reviewed"
    sha = _sha(board)
    seen = any(r["board_sha256"] == sha for r in d["reviews"]) or any(f["board_sha256"] == sha for f in d["findings"])
    return still, "" if seen else "this version of the board is not reviewed"


def _counts(still):
    return ", ".join(f"{n} {s}" for s in SEVERITIES for n in [sum(f["severity"] == s for f in still)] if n)


def check(board):
    """(PASS | WARN | FAIL | UNCHECKED, detail, blockers) for `ready`."""
    try:
        still, note = _state(board)
    except (CritiqueError, OSError) as e:
        return "FAIL", f"findings file unreadable: {e}"[:400], [f"master review: {e}"[:400]]
    if still:
        hard = [f for f in still if f["severity"] in BLOCKING]
        detail = f"{len(still)} open finding(s) ({_counts(still)})" + (f"; {note}" if note else "") + ": " + "; ".join(_short(f, 100) for f in still)
        return "FAIL" if hard else "WARN", detail, [_short(f, 200) for f in hard]
    if note:
        return "UNCHECKED", note, []
    return "PASS", "reviewed, no open finding", []


def card_lines(board, first=3):
    """The start card's lines."""
    try:
        still, note = _state(board)
    except (CritiqueError, OSError) as e:
        return [f"REVIEW: findings file unreadable, board NOT clean: {e}"[:300]]
    if not still:
        return ["REVIEW: " + (note or "reviewed, no open finding")]
    head = f"REVIEW: {len(still)} open finding(s) ({_counts(still)}) in {os.path.basename(findings_path(board))}" + (f"; {note}" if note else "")
    return [head] + ["  " + _short(f, 120) for f in still[:first]]
