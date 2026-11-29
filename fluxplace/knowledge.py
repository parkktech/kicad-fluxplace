"""Knowledge base for the AI decision points: the lessons already written down are shown to whoever decides next.

Sources (markdown, read-only; a missing file is skipped):
    fluxplace's own docs: KNOWLEDGE.md, SOURCING-KNOWLEDGE.md, ONE-SHOT-LEDGER.md, LIMITS.md, ROUTING-PLAYBOOK.md
    the project's:        [ai] knowledge = ["docs/DECISIONS.md", ...]   (constraints.load resolves them beside the project)
    extra:                FLUXPLACE_KNOWLEDGE = path[:path...]
    [ai] knowledge_k = 3 (entries per prompt; 0 = off)   [ai] knowledge_tokens = 300   [ai] learn = "off" (no inbox rows)

Entry = one table row (ledger row, decision row), one bullet or one paragraph: {id, src, line, kind, title, text, date,
codes, mpns, refs, nets}.  id = "<FILE STEM>:<row id>" when the row's first cell is an id (D71hf, B15), else
"<FILE STEM>:L<line>" (the ledgers are append-only, so a line number stays put).

relevant(query) ranks by tiers, never by a blended score: shared finding codes > shared MPNs > shared refs / nets > stage
word > keyword overlap (BM25) > newer date.  No network, no embeddings.  The parsed index is cached per file (mtime, size).

learn() appends a candidate row to docs/KNOWLEDGE-INBOX.md (FLUXPLACE_KNOWLEDGE_DIR moves the own docs and the inbox);
KNOWLEDGE.md is never written here: a reviewer promotes inbox rows by hand (docs/ARCHITECTURE.md).  Nothing here raises."""
import hashlib
import math
import os
import re
import time

OWN = ("KNOWLEDGE.md", "SOURCING-KNOWLEDGE.md", "ONE-SHOT-LEDGER.md", "LIMITS.md", "ROUTING-PLAYBOOK.md")
INBOX = "KNOWLEDGE-INBOX.md"
K, TOKENS, SNIPPET = 3, 300, 240
BM25_MIN = 4.0                                   # a keyword-only hit below this is noise, not a lesson

_CODE = re.compile(r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b")
_REF = re.compile(r"\b[A-Z]{1,4}\d{1,4}\b")
_MPN = re.compile(r"\b[A-Z0-9][A-Z0-9\-+./]{4,}[A-Z0-9]\b")
_NET = re.compile(r"(?<![\w/])(?:/[\w/+\-.]+|\+\d[\w.]*|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*(?:_[PN]\b|[+\-](?![\w])))")
_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
_ROWID = re.compile(r"^[A-Za-z]{1,3}\d+[a-z]{0,3}$")
_WORD = re.compile(r"[a-z][a-z0-9]{2,}")
_STOP = frozenset("the and for with that this from was were are not but has had have its into than then when which "
                  "one two all any each every per via can could must may did does done only also still same more most".split())
_CACHE = {}


def docs_dir():
    return os.environ.get("FLUXPLACE_KNOWLEDGE_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs")


def _ai(cons):
    return (cons or {}).get("ai") or {}


def sources(cons=None):
    """the knowledge files that exist, own docs first, each once."""
    cand = [os.path.join(docs_dir(), n) for n in OWN]
    cand += [str(p) for p in _ai(cons).get("knowledge") or []]
    cand += [p for p in os.environ.get("FLUXPLACE_KNOWLEDGE", "").split(os.pathsep) if p]
    out = []
    for p in cand:
        p = os.path.abspath(p)
        if p not in out and os.path.isfile(p):
            out.append(p)
    return out


def _mpns(text):
    return {t for t in _MPN.findall(text) if "_" not in t and sum(c.isdigit() for c in t) >= 2 and sum(c.isalpha() for c in t) >= 2
            and not _DATE.fullmatch(t)}


def features(text):
    """-> {codes, mpns, refs, nets} found in free text (upper-case tokens; a finding code needs an underscore)."""
    codes = {c for c in _CODE.findall(text) if not c.startswith("FLUXPLACE_")}
    return {"codes": sorted(codes), "mpns": sorted(_mpns(text)), "refs": sorted(set(_REF.findall(text))),
            "nets": sorted(set(_NET.findall(text)) - codes)}


def _words(text):
    return [w for w in _WORD.findall(text.lower().replace("_", " ")) if w not in _STOP]


def _entry(path, stem, line, kind, title, text, key=None, date=None):
    m = _DATE.search(text)
    e = {"id": f"{stem}:{key or 'L%d' % line}", "src": path, "line": line, "kind": kind, "title": " ".join(title.split())[:100],
         "text": " ".join(text.split()), "date": m.group(1) if m else date}
    e.update(features(e["text"]))
    raw = re.findall(r"[\w+\-./]+", e["text"])
    e["_tok"] = set(raw) | {t.strip(".-/+") for t in raw}
    e["_w"] = _words(e["title"] + " " + e["text"])
    return e


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse(path):
    """One markdown file -> entries: table data rows, top-level bullets, paragraphs (headings give title and date)."""
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return []
    stem = os.path.splitext(os.path.basename(path))[0].upper()
    out, head, hdate, block, start, seen = [], "", None, [], 0, set()

    def flush():
        if block:
            text = " ".join(block)
            if len(text) >= 40:
                out.append(_entry(path, stem, start, "bullet" if block[0].startswith(("- ", "* ")) else "section", head, text, date=hdate))
            block.clear()

    for i, raw in enumerate(lines + [""], 1):
        s = raw.strip()
        if s.startswith("|"):
            flush()
            nxt = lines[i].strip() if i < len(lines) else ""
            if set(s) <= set("|-: ") or (nxt.startswith("|") and set(nxt) <= set("|-: ")):
                continue                                   # the separator and the header row above it
            c = _cells(s)
            first = c[0].strip("*`~ ")
            key = first if _ROWID.match(first) and first not in seen else None
            seen.add(first)
            title = next((x for x in c if x and x.strip("*`~ ") != first and not _DATE.fullmatch(x)), head)
            out.append(_entry(path, stem, i, "row", title.strip("*"), " | ".join(c), key=key, date=hdate))
        elif s.startswith("#"):
            flush()
            head = s.lstrip("# ").strip()
            m = _DATE.search(head)
            hdate = m.group(1) if m else hdate
        elif not s or (raw.startswith(("- ", "* ")) and block):
            flush()
            if s:
                block.append(s)
                start = i
        else:
            if not block:
                start = i
            block.append(s)
    return out


def load(cons=None):
    """every entry of every source (cached per file by mtime and size)."""
    out = []
    for p in sources(cons):
        try:
            st = os.stat(p)
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        if _CACHE.get(p, (None,))[0] != sig:
            _CACHE[p] = (sig, parse(p))
        out += _CACHE[p][1]
    return out


def query_of(*texts, **kw):
    """a query from free text (question, finding message, evidence lines); explicit keys (code, refs, mpns, nets, stage) win."""
    text = " ".join(str(t) for t in texts if t)
    f = features(text)
    q = {"codes": f["codes"], "refs": f["refs"], "mpns": f["mpns"], "nets": f["nets"], "text": text}
    for k, v in kw.items():
        if v:
            q["codes" if k == "code" else k] = v
    return q


def _set(v):
    return {str(x) for x in ([v] if isinstance(v, str) else v or []) if x}


def _bm25(entries, words):
    """{entry index: score} over the entries' words (k1 1.2, b 0.75)."""
    if not words or not entries:
        return {}
    n, avg = len(entries), sum(len(e["_w"]) for e in entries) / len(entries) or 1.0
    df = {w: sum(1 for e in entries if w in e["_tok_w"]) for w in set(words)}
    out = {}
    for i, e in enumerate(entries):
        s = 0.0
        for w in set(words) & e["_tok_w"]:
            tf = e["_w"].count(w)
            s += math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(e["_w"]) / avg))
        if s:
            out[i] = s
    return out


def relevant(query, k=K, cons=None, budget=TOKENS, entries=None):
    """The k best entries for `query` {code | codes, refs, mpns, nets, stage, text} inside `budget` tokens (4 chars each),
    best first.  Each returned entry carries `rank` (codes, mpns, refs+nets, stage, bm25) and `snippet`."""
    try:
        E = load(cons) if entries is None else entries
        q = dict(query or {})
        codes = _set(q.get("codes")) | _set(q.get("code"))
        mpns, ids = {m.upper() for m in _set(q.get("mpns"))}, _set(q.get("refs")) | _set(q.get("nets"))
        stage = str(q.get("stage") or "").lower()
        words = _words(" ".join([str(q.get("text") or "")] + sorted(codes)))
        for e in E:
            e.setdefault("_tok_w", set(e["_w"]))
        bm = _bm25(E, words)
        rows = []
        for i, e in enumerate(E):
            r = (len(codes & set(e["codes"])), len(mpns & {t.upper() for t in e["_tok"]}), len(ids & e["_tok"]),
                 int(bool(stage) and stage in e["_tok_w"]), round(bm.get(i, 0.0), 3))
            if any(r[:3]) or r[4] >= BM25_MIN:
                rows.append((r, e.get("date") or "", -i, e))
        rows.sort(key=lambda x: x[:3], reverse=True)
        out, used, want = [], 0, codes | mpns | ids | set(words)
        for r, _d, _i, e in rows:
            if len(out) >= int(k):
                break
            snip = snippet(e, want)
            cost = (len(snip) + len(e["id"]) + 40) // 4
            if out and used + cost > budget:
                break
            used += cost
            out.append(dict({a: b for a, b in e.items() if not a.startswith("_")}, rank=r, snippet=snip))
        return out
    except Exception:                                    # noqa: BLE001 - knowledge is advice: a broken file never stops a decision
        return []


def snippet(e, want=()):
    """<= SNIPPET chars of the entry: the pieces (table cells / sentences) that share most terms with the query, in order."""
    pieces = [p.strip() for p in re.split(r" \| |(?<=[.;]) ", e["text"]) if p.strip()]
    pieces = [p for p in pieces if not _DATE.fullmatch(p) and p != e["id"].split(":", 1)[1]] or pieces      # the line already shows id and date
    low = {str(w).lower() for w in want}
    score = [sum(1 for w in set(re.findall(r"[\w+\-./]+", p.lower().replace("_", " ")) + re.findall(r"[\w+\-./]+", p.lower())) if w in low)
             for p in pieces]
    keep, size = set(), 0
    for i in sorted(range(len(pieces)), key=lambda i: (-score[i], i)):
        if size and size + len(pieces[i]) > SNIPPET:
            continue
        keep.add(i)
        size += len(pieces[i]) + 3
        if size >= SNIPPET:
            break
    return " | ".join(pieces[i] for i in sorted(keep))[:SNIPPET]


def where(e):
    return f"{os.path.basename(e['src'])}:{e['line']}"


def lines(entries):
    """one prompt / terminal line per entry: [id] file:line (date) snippet."""
    return [f"[{e['id']}] {where(e)}{' ' + e['date'] if e.get('date') else ''}: {e['snippet']}" for e in entries]


def for_prompt(query, cons=None):
    """-> (ids, lines) for a decision prompt, sized by [ai] knowledge_k / knowledge_tokens; ([], []) when off or empty."""
    a = _ai(cons)
    try:
        k, budget = int(a.get("knowledge_k", K)), int(a.get("knowledge_tokens", TOKENS))
    except (TypeError, ValueError):
        k, budget = K, TOKENS
    got = relevant(query, k=k, cons=cons, budget=budget) if k > 0 else []
    return [e["id"] for e in got], lines(got)


HEAD = "Knowledge (lessons recorded on earlier runs; name the [id] in your reasoning when one drives the choice):"


def block(lines_):
    """the prompt block for `lines_` ("" when there are none)."""
    return "\n".join([HEAD] + [f"- {l}" for l in lines_]) if lines_ else ""


_INBOX_HEAD = """# Knowledge inbox: candidate lessons written by the flow

Each row is a decision or fix that changed an outcome (decider choice off the default, an applied AI waiver, a committed AI
repair, a limit re-grade, a board accept / reject note). Rows are CANDIDATES: nothing reads this file as knowledge.
Promotion (lead / Fable): check the evidence, rewrite the row as a general, board-agnostic rule in `KNOWLEDGE.md` (or as a
row of `ONE-SHOT-LEDGER.md` when it is a tool gap), then delete the row here. Drop rows that are board-specific or wrong.

| date | kind | candidate rule | evidence | source run | key |
|---|---|---|---|---|---|
"""


def _cell(s, n):
    return " ".join(str(s).replace("|", "/").split())[:n]


def learn(kind, rule, evidence="", source="", cons=None):
    """Append one candidate row to the inbox (once per kind+rule+evidence).  -> the key, or None (off / not written)."""
    if str(_ai(cons).get("learn", "on")).lower() in ("off", "false", "0", "no") or not rule:
        return None
    try:
        key = hashlib.sha1(f"{kind}|{rule}|{evidence}".encode()).hexdigest()[:10]
        path = os.path.join(docs_dir(), INBOX)
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        if f"| {key} |" in old:
            return key
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(("" if old else _INBOX_HEAD)
                     + f"| {time.strftime('%Y-%m-%d')} | {_cell(kind, 24)} | {_cell(rule, 300)} | {_cell(evidence, 300)} | {_cell(source, 200)} | {key} |\n")
        return key
    except OSError:
        return None
