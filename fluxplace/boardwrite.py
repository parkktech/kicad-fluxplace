"""Pure-text footprint moves: set a footprint's origin and rotation in a
.kicad_pcb without pcbnew. The footprint, its pads and its texts rotate as one
rigid body (pad and text angles in the file are absolute, so each gains the
rotation delta; relative offsets and 3D model transforms are untouched). Nothing
else in the file is read or rewritten, and no absolute path is ever written."""
import re

_TOK = re.compile(r'[()"]')
_REF = re.compile(r'\(property\s+"Reference"\s+"([^"]*)"')


def _end(text, i):
    """Index just past the node that opens at text[i] == '('."""
    depth, instr = 0, False
    for m in _TOK.finditer(text, i):
        c = m.group()
        k = m.start()
        if instr:
            if c == '"' and text[k - 1] != "\\":
                instr = False
            continue
        if c == '"':
            instr = True
        elif c == "(":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return k + 1
    raise ValueError("unbalanced parentheses")


def _children(text, start, end, tag=None):
    """Spans of the direct child nodes of the node text[start:end]."""
    out, i = [], text.index("(", start) + 1
    while True:
        j = _TOK.search(text, i)
        while j and j.group() == '"':       # skip a leading atom string, e.g. (footprint "X"
            k = j.end()
            while text[k] != '"' or text[k - 1] == "\\":
                k += 1
            j = _TOK.search(text, k + 1)
        if not j or j.start() >= end - 1 or j.group() == ")":
            return out
        s = j.start()
        e = _end(text, s)
        if tag is None or text.startswith("(" + tag, s) and not text[s + 1 + len(tag)].isalnum():
            out.append((s, e))
        i = e


def _num(v):
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _norm(a):
    a = (a + 180.0) % 360.0 - 180.0
    return 180.0 if a == -180.0 else a


_AT = re.compile(r"\(at\s+(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)(?:\s+(-?[\d.eE+-]+))?\s*\)")


def _rot_at(text, s, e, delta):
    """Add `delta` to the angle of the (at ...) child of the node text[s:e]."""
    for cs, ce in _children(text, s, e, "at"):
        m = _AT.match(text, cs)
        if m:
            ang = _norm(float(m.group(3) or 0.0) + delta)
            return cs, ce, f"(at {m.group(1)} {m.group(2)} {_num(ang)})"
    return None


_XY = re.compile(r"\(xy\s+(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)\s*\)")


def _zone_moved(zone, old, new, delta):
    """a rule area inside a footprint: the board file holds its outline in BOARD coordinates, so it has to be carried along."""
    from .boardfile import _rot

    def at(m):
        dx, dy = _rot(float(m.group(1)) - old[0], float(m.group(2)) - old[1], delta)
        return f"(xy {_num(new[0] + dx)} {_num(new[1] + dy)})"
    return _XY.sub(at, zone)


def apply_moves(text, moves):
    """`moves` = {ref: (x, y, angle_deg)} -> new board text. Unknown refs are
    ignored; returns (text, [refs moved])."""
    root_end = _end(text, text.index("("))
    edits, done = [], []
    for fs, fe in _children(text, 0, root_end, "footprint"):
        m = _REF.search(text, fs, fe)
        if not m or m.group(1) not in moves:
            continue
        ref = m.group(1)
        x, y, ang = moves[ref]
        kids = _children(text, fs, fe)
        own = next(((cs, ce) for cs, ce in kids if text.startswith("(at", cs)
                    and text[cs + 3].isspace()), None)
        old = _AT.match(text, own[0]) if own else None
        if not old:
            continue
        delta = _norm(ang - float(old.group(3) or 0.0))
        edits.append((own[0], own[1], f"(at {_num(x)} {_num(y)} {_num(_norm(ang))})"))
        p0 = (float(old.group(1)), float(old.group(2)))
        for cs, ce in kids:
            if text.startswith("(zone", cs) and text[cs + 5].isspace():
                edits.append((cs, ce, _zone_moved(text[cs:ce], p0, (x, y), delta)))
        if abs(delta) > 1e-9:
            for cs, ce in kids:
                tag = text[cs + 1:cs + 12].split()[0].rstrip(")")
                if tag in ("pad", "property", "fp_text"):
                    r = _rot_at(text, cs, ce, delta)
                    if r:
                        edits.append(r)
        done.append(ref)
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text, done


_POST_WRITE = []          # callbacks (board_path, moved_refs); the CLI registers the silkscreen hook here


def set_post_write(fn):
    """Register (or clear with None) the callback run after every board that moved footprints is written."""
    _POST_WRITE[:] = [fn] if fn else []


def run_post_write(path, refs):
    for fn in _POST_WRITE:
        fn(path, sorted(refs))


def move_file(src, dst, moves, post=True):
    text = open(src, errors="surrogateescape").read()
    out, done = apply_moves(text, moves)
    with open(dst, "w", errors="surrogateescape") as fh:
        fh.write(out)
    if post and done:
        run_post_write(dst, done)
    return done


_NETNAME = re.compile(r'\(net\s+"([^"]*)"\)')


def strip_nets(text, nets):
    """Remove the track/arc/via nodes of the named nets (KiCad 10 net-name form).
    Zones, pads and every other net's copper are untouched. -> (text, count)."""
    nets = set(nets)
    root_end = _end(text, text.index("("))
    cut = []
    for cs, ce in _children(text, 0, root_end):
        if text.startswith(("(segment", "(arc", "(via"), cs):
            m = _NETNAME.search(text, cs, ce)
            if m and m.group(1) in nets:
                cut.append((cs, ce))
    for s, e in reversed(cut):
        # swallow the line break/indent before the node so the file stays tidy
        k = s
        while k > 0 and text[k - 1] in " \t":
            k -= 1
        text = text[:k] + text[e:]
    return text, len(cut)


def strip_indexed(text, seg_idx, via_idx):
    """Remove track/arc nodes (`seg_idx`) and vias (`via_idx`) by their position in file
    order, the order routediag.load lists them in."""
    root_end = _end(text, text.index("("))
    cut, si, vi = [], 0, 0
    for cs, ce in _children(text, 0, root_end):
        if text.startswith(("(segment", "(arc"), cs):
            if si in seg_idx:
                cut.append((cs, ce))
            si += 1
        elif text.startswith("(via", cs):
            if vi in via_idx:
                cut.append((cs, ce))
            vi += 1
    for s, e in reversed(cut):
        k = s
        while k > 0 and text[k - 1] in " \t":
            k -= 1
        text = text[:k] + text[e:]
    return text


_PT_NODE = re.compile(r"\((start|end|mid|at)(\s+)(-?[\d.eE+-]+)(\s+)(-?[\d.eE+-]+)")


def carry_copper(text, moves_by_ref, pieces):
    """Carry stub copper rigidly with its part. `moves_by_ref` = {ref: (old_pose, new_pose)}, poses (x, y, angle_deg) as
    routediag reads them; `pieces` = [{"ref", "segs": [track index], "vias": [via index]}] in routediag order. Each listed
    track/arc/via moves by the part's translation and turns about the footprint origin by the angle change (KiCad
    convention, same as apply_moves). Keys and locks are untouched. -> text (same node count and order)."""
    from .boardfile import _rot
    owner_s, owner_v = {}, {}
    for pc in pieces:
        if pc["ref"] not in moves_by_ref:
            continue
        for i in pc["segs"]:
            owner_s[i] = pc["ref"]
        for j in pc["vias"]:
            owner_v[j] = pc["ref"]
    if not owner_s and not owner_v:
        return text

    def xf(x, y, ref):
        (ox, oy, oa), (nx, ny, na) = moves_by_ref[ref]
        dx, dy = _rot(x - ox, y - oy, na - oa)
        return nx + dx, ny + dy

    root_end = _end(text, text.index("("))
    edits, si, vi = [], 0, 0
    for cs, ce in _children(text, 0, root_end):
        ref = None
        if text.startswith(("(segment", "(arc"), cs):
            ref = owner_s.get(si)
            si += 1
        elif text.startswith("(via", cs):
            ref = owner_v.get(vi)
            vi += 1
        if ref is None:
            continue
        for m in _PT_NODE.finditer(text, cs, ce):
            x, y = xf(float(m.group(3)), float(m.group(5)), ref)
            new = f"({m.group(1)}{m.group(2)}{_num(x)}{m.group(4)}{_num(y)}"
            edits.append((m.start(), m.end(), new))
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text


# ---------------------------------------------------------------------------------------------- A3: the one commit point
# A board that left a stage carries a manifest `<board>.done.json`: {board_sha, nets: {net: {why, items: [item hashes], fp}}}.  An item hash
# covers one piece of copper (class, layer, ends rounded to 1 um, width, locked flag; vias: position, size, drill, layer pair, type;
# no UUIDs).  `why` = "locked" (the LOCKED items of the net are protected: they may not move or vanish, copper may be ADDED to the net) or
# "pair P/N" (both legs of a pair the audit calls complete: the whole copper of the net is protected, nothing added or removed).
# commit()/verify() refuse a candidate that changes protected copper (PROTECTED_CHANGED), adds duplicate copper or colliding item ids; a
# legitimate re-lay names the nets in `release` (logged to attempts.jsonl).  The manifest stores the sha of the board it describes: a
# board edited outside the flow is MANIFEST_STALE (refused with the per-net item diff, old manifest kept; re-seeded only when `versions accept` recorded this file's sha).
import collections
import hashlib
import json
import os
import shutil

DONE_EXT = ".done.json"


def done_path(board):
    return board + DONE_EXT


def file_sha(path):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def item_row(b, t):
    """The comparable row of one track / via (1 um rounding, no UUID) of an open pcbnew board."""
    import pcbnew
    mm = lambda v: round(v / 1e6, 3)                                            # noqa: E731
    xy = lambda p: (mm(p.x), mm(p.y))                                           # noqa: E731
    cls = t.GetClass()
    if cls == "PCB_VIA":
        return ("via", xy(t.GetPosition()), mm(t.GetWidth(pcbnew.F_Cu)), mm(t.GetDrillValue()), b.GetLayerName(t.TopLayer()),
                b.GetLayerName(t.BottomLayer()), int(t.GetViaType()), bool(t.IsLocked()))
    ends = sorted([xy(t.GetStart()), xy(t.GetEnd())])
    return (cls, b.GetLayerName(t.GetLayer()), tuple(ends), mm(t.GetWidth()), xy(t.GetMid()) if cls == "PCB_ARC" else None, bool(t.IsLocked()))


def row_hash(row):
    return hashlib.sha1(repr(row).encode()).hexdigest()[:16]


def net_rows(path):
    """{net: [(hash, row)]} of every item of every net (the readable twin of net_items)."""
    import pcbnew
    b = pcbnew.LoadBoard(path)
    out = {}
    for t in (b.GetTracks() if b is not None else ()):
        if t.GetNetname():
            r = item_row(b, t)
            out.setdefault(t.GetNetname(), []).append((row_hash(r), r))
    return out


def net_items(path, nets=None, locked_only=False):
    """{net: sorted list of item hashes} of that net's copper (all items, or only the locked ones); pcbnew, 1 um rounding, no UUIDs."""
    import pcbnew
    b = pcbnew.LoadBoard(path)
    rows = {}
    for t in b.GetTracks():
        net = t.GetNetname()
        if not net or (nets is not None and net not in nets) or (locked_only and not t.IsLocked()):
            continue
        rows.setdefault(net, []).append(row_hash(item_row(b, t)))
    return {n: sorted(r) for n, r in rows.items()}


def net_fingerprints(path, nets=None):
    """{net: sha1 of all of that net's copper}."""
    return {n: hashlib.sha1("".join(r).encode()).hexdigest() for n, r in net_items(path, nets).items()}


def locked_nets(path):
    """Nets that have at least one locked item."""
    return set(net_items(path, locked_only=True))


def load_manifest(board):
    try:
        with open(done_path(board)) as fh:
            d = json.load(fh)
        return d if isinstance(d.get("nets"), dict) else {"nets": {}}
    except (OSError, ValueError):
        return {"nets": {}}


def _save_manifest(board, man):
    man["board_sha"] = file_sha(board)
    tmp = done_path(board) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(man, fh, sort_keys=True)
    os.replace(tmp, done_path(board))


def is_stale(board, man=None):
    """True when the manifest of `board` describes another file (the board was edited after it was sealed)."""
    man = man if man is not None else load_manifest(board)
    return bool(man["nets"]) and man.get("board_sha") != file_sha(board)


def seed(board, why_by_net=None, keep=None, locked=True):
    """Write `<board>.done.json` from the board's copper.  `keep` = a manifest whose entries stay (re-read from this board: a "locked"
    entry keeps its locked items, a "pair" entry all items), `why_by_net` = {net: why} protected whole (a completed pair), and with
    `locked` every net's locked items are protected too.  -> the manifest."""
    why = {n: e.get("why", "kept") for n, e in ((keep or {}).get("nets") or {}).items()}
    why.update(why_by_net or {})
    whole = {n for n, w in why.items() if w != "locked"}
    items = net_items(board)                                                                      # one read of the board
    lk = net_items(board, locked_only=True) if (locked or any(w == "locked" for w in why.values())) else {}
    nets = {}
    for n, w in why.items():
        src = items.get(n) if n in whole else lk.get(n)
        if src:
            nets[n] = {"why": w, "items": src}
    if locked:
        for n, src in lk.items():
            nets.setdefault(n, {"why": "locked", "items": src})
    for e in nets.values():
        e["fp"] = hashlib.sha1("".join(e["items"]).encode()).hexdigest()
    man = {"nets": nets}
    _save_manifest(board, man)
    return man


class ManifestStale(Exception):
    """The board changed after its manifest was sealed and no `versions step/accept` recorded the edit (MANIFEST_STALE).  `.diff` =
    per-net item diff lines (old manifest -> board); the old manifest is kept."""

    def __init__(self, board, diff):
        self.diff = diff
        super().__init__(f"MANIFEST_STALE {os.path.basename(board)} was edited after it was sealed and no accepted version records it: "
                         f"{len(diff)} protected net(s) differ; the old manifest is kept")


def registry_explains(board):
    """True when the versions registry recorded this exact file: a history entry of `versions accept` (key `sha`, the file's sha1).
    Registry entries written before 2026-11-26 carry no sha: they never explain an edit (open item: re-accept the board)."""
    sha = file_sha(board)
    d = os.path.dirname(os.path.abspath(board))
    while True:
        reg = os.path.join(d, os.environ.get("FLUXPLACE_VERSIONS") or os.path.join("docs", "resume", "boards.json"))
        if os.path.isfile(reg):
            try:
                with open(reg) as fh:
                    r = json.load(fh)
            except (OSError, ValueError):
                return False
            return any(h.get("sha") == sha for v in (r.get("versions") or {}).values() for h in (v.get("history") or []))
        if os.path.dirname(d) == d:
            return False
        d = os.path.dirname(d)


def manifest_diff(board, man):
    """[line] per protected net whose items differ between the manifest and `board`: `NET: -removed +added (items old -> new)`."""
    now = net_items(board, set(man["nets"]))
    out = []
    for n, e in sorted(man["nets"].items()):
        old, new = {}, {}
        for x in e["items"]:
            old[x] = old.get(x, 0) + 1
        for x in now.get(n, []):
            new[x] = new.get(x, 0) + 1
        rem = sum(max(0, c - new.get(x, 0)) for x, c in old.items())
        add = sum(max(0, c - old.get(x, 0)) for x, c in new.items())
        if rem or add:
            out.append(f"{n}: -{rem} +{add} items ({len(e['items'])} -> {len(now.get(n, []))}, {e['why']})")
    return out


def fresh_manifest(board, log=None):
    """The manifest of `board`.  Stale (the board changed after it was sealed): refused with ManifestStale (old manifest kept, the per-net item
    diff printed) unless the versions registry recorded this file (`versions accept`); then re-seeded, the diff logged to attempts.jsonl and
    returned as man["reseeded"] (the caller sets aside the evidence downstream of the change)."""
    man = load_manifest(board)
    if not is_stale(board, man):
        return man
    diff = manifest_diff(board, man)
    if not registry_explains(board):
        if log:
            log(f"MANIFEST_STALE {os.path.basename(board)}: edited after it was sealed, no accepted version records it; old manifest kept")
            for ln in diff or ["(no protected item differs: only the file changed; accept the board to seal it)"]:
                log("  " + ln)
        raise ManifestStale(board, diff)
    if log:
        log(f"manifest of {os.path.basename(board)} is stale but the versions registry recorded this board: re-seeded; {len(diff)} net(s) differ")
        for ln in diff:
            log("  " + ln)
    new = seed(board, keep=man)
    _log_reseed(board, diff)
    return dict(new, reseeded=diff)


def _log_reseed(board, diff):
    try:
        from . import calllog
        if calllog.enabled():
            calllog.append({"ts": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"), "event": "manifest_reseed", "board": os.path.basename(board),
                            "diff": diff}, calllog.attempts_path(board))
    except Exception:                                                       # noqa: BLE001 - the log is advice
        pass


def new_copper(prev, cand, nets):
    """{net: [{kind, layer, w, len}]} of the copper `cand` has on `nets` that `prev` does not (multiset difference by item hash;
    pcbnew, 1 um): the copper a stage ADDED.  Vias are listed with kind "via" (no layer/width contract)."""
    import pcbnew

    def rows(path):
        b = pcbnew.LoadBoard(path)
        mm = lambda v: round(v / 1e6, 3)                                    # noqa: E731
        out = {}
        for t in b.GetTracks():
            n = t.GetNetname()
            if n not in nets:
                continue
            if t.GetClass() == "PCB_VIA":
                r = (("via", mm(t.GetPosition().x), mm(t.GetPosition().y), mm(t.GetWidth(pcbnew.F_Cu))), {"kind": "via", "layer": "", "w": mm(t.GetWidth(pcbnew.F_Cu)), "len": 0.0})
            else:
                r = (("track", b.GetLayerName(t.GetLayer()), tuple(sorted([(mm(t.GetStart().x), mm(t.GetStart().y)), (mm(t.GetEnd().x), mm(t.GetEnd().y))])), mm(t.GetWidth())),
                     {"kind": "track", "layer": b.GetLayerName(t.GetLayer()), "w": mm(t.GetWidth()), "len": round(t.GetLength() / 1e6, 3)})
            out.setdefault(n, {}).setdefault(r[0], []).append(r[1])
        return out
    a, b = rows(prev), rows(cand)
    res = {}
    for n, d in b.items():
        for k, items in d.items():
            extra = len(items) - len(a.get(n, {}).get(k, []))
            if extra > 0:
                res.setdefault(n, []).extend(items[:extra])
    return res


def offstack_copper(path):
    """Copper on a copper layer the board does not enable: [(kind, net, layer)] for tracks, arcs, via ends and zones.  Such an item
    is in the file but in no fab output; pcbnew's connectivity still counts it, so an open hides behind it (ledger 2026-11-27)."""
    import pcbnew
    b = pcbnew.LoadBoard(path)
    on = b.GetEnabledLayers()
    name = b.GetLayerName
    out = []
    for t in b.GetTracks():
        if t.Type() == pcbnew.PCB_VIA_T:
            out += [("via", t.GetNetname(), name(l)) for l in (t.TopLayer(), t.BottomLayer()) if not on.Contains(l)]
        elif not on.Contains(t.GetLayer()):
            out.append(("track", t.GetNetname(), name(t.GetLayer())))
    for z in b.Zones():
        if not z.GetIsRuleArea():
            out += [("zone", z.GetNetname(), name(l)) for l in z.GetLayerSet().CuStack() if not on.Contains(l)]
    return sorted(out)


def contract_check(prev, cand, cons, spec=None):
    """CONTRACT_CHANGED: new copper of `cand` (against `prev`) on a net with a width / layer contract (netclass.contract: RF, rails with a
    current figure, pair legs with an explicit width), protected or not, that is off its contract.
    -> {"ok", "why", "changed": [nets], "detail": {net: [reason]}}."""
    from . import netclass as NC, routediag as RD
    B = RD.load(cand)
    con = NC.contract(B, cons, spec, board=cand, lock=False)
    watch = {n for n, e in con.items() if e["layers"] or e["width"] or e["width_min"]}
    if not watch:
        return {"ok": True, "why": "", "changed": [], "detail": {}}
    bad = NC.contract_violations(con, new_copper(prev, cand, watch))
    names = sorted(bad)
    why = ""
    if names:
        why = "CONTRACT_CHANGED " + ", ".join(names[:6]) + (f" (+{len(names) - 6})" if len(names) > 6 else "")
        why += " [" + "; ".join(f"{n}: {bad[n][0]}" + (f" +{len(bad[n]) - 1}" if len(bad[n]) > 1 else "") for n in names[:3]) + "]"
    return {"ok": not names, "why": why, "changed": names, "detail": bad}


def strip_contract(prev, cand, cons, spec=None):
    """w84: remove from `cand` (in place) the tracks it ADDED over `prev` that are off their net contract (layer not allowed, width off),
    so a few rail items never cost the whole stage its commit: the net is left with a gap (open), never off its contract.
    -> {"removed": n, "nets": {net: n}}.  Text edit (no pcbnew write); items present in `prev` are never touched."""
    import math
    from . import netclass as NC, routediag as RD, boardtext as BT
    con = NC.contract(RD.load(cand), cons, spec, board=cand, lock=False)
    watch = {n for n, e in con.items() if e["layers"] or e["width"] or e["width_min"]}
    if not watch:
        return {"removed": 0, "nets": {}}
    text = open(cand, errors="surrogateescape").read()
    old = set(BT.blocks(open(prev, errors="surrogateescape").read()))
    drop, per = [], {}
    for _i, _j, key, blk in BT.scan(text):
        if key[0] != "s" or key in old:
            continue
        n = BT.net_name(blk)
        if n not in watch:
            continue
        (ax, ay), (bx, by) = key[1], key[2]
        why = NC.contract_reason(con[n], key[4], float(key[3] or 0), math.hypot(ax - bx, ay - by))
        if why:
            drop.append(key)
            per[n] = per.get(n, 0) + 1
    if drop:
        open(cand, "w", errors="surrogateescape").write(BT.remove_blocks(text, drop))
    return {"removed": len(drop), "nets": per}


def changed(board, manifest, release=(), allow=None):
    """Protected nets whose protected copper is not intact in `board`: a "locked" net lost or moved one of its locked items (additions are
    fine); a "pair" net differs at all.  `allow` = {net: {"remove": [hash], "add": [hash]}}: the exact items an authorized pass removed
    or added on that net (an item may be missing / extra only when named there, once per name); any other difference is still a change."""
    rel = set(release)
    allow = allow or {}
    names = [n for n in manifest["nets"] if n not in rel]
    if not names:
        return []
    now = net_items(board, set(names))
    bad = []
    for n in names:
        e = manifest["nets"][n]
        hv, need = collections.Counter(now.get(n, [])), collections.Counter(e["items"])
        ok = allow.get(n) or {}
        ok_rm, ok_add = collections.Counter(ok.get("remove", [])), collections.Counter(ok.get("add", []))
        missing, extra = need - hv, hv - need
        if any(c > ok_rm[x] for x, c in missing.items()):
            bad.append(n)
        elif e["why"] != "locked" and any(c > ok_add[x] for x, c in extra.items()):
            bad.append(n)
    return sorted(bad)


def uuid_collisions(path):
    """Number of item-id groups that share a full id (KiCad keys items by the whole uuid, so only an identical id collides)."""
    import collections
    import re
    text = open(path, errors="surrogateescape").read()
    ids = re.findall(r'\(uuid "([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"\)', text)
    return sum(1 for v in collections.Counter(u.lower() for u in ids).values() if v > 1)


def _dups(path):
    from . import dedupe
    return len(dedupe.duplicates(open(path, errors="surrogateescape").read()))


def drop_new_duplicates(base, cand):
    """`cand` loses the exact copies (net, layer, geometry) it has beyond those of `base`: twin pads of one net (USB-C) get the same
    escape laid twice. The copies `base` already has are counted in its manifest and stay. -> copies dropped"""
    import collections
    from . import boardtext as BT, dedupe
    read = lambda p: open(p, errors="surrogateescape").read()
    text = read(cand)
    spans = dedupe.duplicates(text)
    if not spans:
        return 0
    had = collections.Counter(k for _i, _j, k, _b in BT.scan(read(base))) if os.path.isfile(base) else {}
    key = {(i, j): k for i, j, k, _b in BT.scan(text)}
    spare = {k: max(0, had.get(k, 0) - 1) for k in {key[s] for s in spans}}
    kill = []
    for s in spans:
        if spare[key[s]]:
            spare[key[s]] -= 1
        else:
            kill.append(s)
    if kill:
        with open(cand + ".tmp", "w", errors="surrogateescape") as fh:
            fh.write(dedupe.remove_spans(text, kill))
        os.replace(cand + ".tmp", cand)
    return len(kill)


def verify(base, cand, release=(), manifest=None, cons=None, spec=None, allow=None):
    """Read-only check of `cand` against the manifest of `base` (or `manifest`).
    -> {"ok", "why", "changed": [nets], "duplicates": n, "uuid_collisions": n}.  A duplicate or id collision already in `base` does not
    block a candidate that does not add more (a repair that removes them must pass).  `cand` may be `base` itself (a stage that edited
    its input in place): the recorded manifest is then the baseline.  A stale manifest of `base` is refused (MANIFEST_STALE)."""
    man = manifest if manifest is not None else load_manifest(base)
    if manifest is None and is_stale(base, man):
        return {"ok": False, "why": f"MANIFEST_STALE {os.path.basename(base)} was edited after it was sealed", "changed": [],
                "duplicates": 0, "uuid_collisions": 0}
    bad = changed(cand, man, release, allow)
    d1 = _dups(cand)
    u1 = uuid_collisions(cand)
    same = os.path.abspath(base) == os.path.abspath(cand)
    d0, u0 = (d1, u1) if same else ((_dups(base), uuid_collisions(base)) if os.path.isfile(base) else (0, 0))
    why = []
    if bad:
        why.append("PROTECTED_CHANGED " + ", ".join(bad[:6]) + (f" (+{len(bad) - 6})" if len(bad) > 6 else ""))
    if cons is not None and not os.path.samefile(base, cand):
        ct = contract_check(base, cand, cons, spec)
        if ct["why"]:
            why.append(ct["why"])
    if d1 > d0:
        why.append(f"DUPLICATE_COPPER {d1 - d0} new")
    if u1 > u0:
        why.append(f"UUID_COLLISION {u1 - u0} new")
    return {"ok": not why, "why": "; ".join(why), "changed": bad, "duplicates": d1, "uuid_collisions": u1}


def _log_release(board, nets, reason, attempts=None):
    try:
        from . import calllog
        if calllog.enabled():
            calllog.append({"ts": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"), "event": "release", "board": os.path.basename(board),
                            "nets": sorted(nets), "reason": reason}, attempts or calllog.attempts_path(board))
    except Exception:                                                       # noqa: BLE001 - the log is advice
        pass


def release(board, names, reason, attempts=None):
    """Drop `names` from the manifest of `board` (an explicit, logged act); they come back through commit(complete=...) or seed()."""
    man = load_manifest(board)
    gone = [n for n in names if man["nets"].pop(n, None) is not None]
    if gone:
        _save_manifest(board, man)
        _log_release(board, gone, reason, attempts)
    return gone


def commit(base, cand, dst, release=(), complete=None, reason="", log=None, locked=True, manifest=None, cons=None, spec=None, allow=None):
    """THE write of a candidate over a stage board: verify(base, cand), then copy cand -> dst (and its project sidecars; no copy when
    cand is dst) and write dst's manifest = base's entries minus `release` (re-read from the new copper) + `complete` {net: why} + the
    locked items.  -> verify's dict plus "written".  Refused: nothing is written."""
    man = manifest if manifest is not None else load_manifest(base)
    kw = {} if cons is None else {"cons": cons, "spec": spec}
    if allow:
        kw["allow"] = allow
    if os.path.abspath(base) != os.path.abspath(cand):
        n = drop_new_duplicates(base, cand)
        if n and log:
            log(f"commit: {n} exact duplicate(s) of new copper dropped")
    r = verify(base, cand, release, manifest=man if manifest is not None else None, **kw)
    r["written"] = False
    if not r["ok"]:
        if log:
            log(f"commit refused ({reason or os.path.basename(cand)}): {r['why']}")
        return r
    if os.path.abspath(cand) != os.path.abspath(dst):
        shutil.copy2(cand, dst + ".tmp")
        os.replace(dst + ".tmp", dst)
        for ext in (".kicad_pro", ".kicad_dru"):
            s = os.path.splitext(cand)[0] + ext
            if os.path.exists(s) and os.path.abspath(s) != os.path.abspath(os.path.splitext(dst)[0] + ext):
                shutil.copy2(s, os.path.splitext(dst)[0] + ext)
    rel = set(release)
    keep = {"nets": {n: e for n, e in man["nets"].items() if n not in rel}}        # `allow`ed nets stay protected, re-read from the new copper
    seed(dst, complete, keep=keep, locked=locked)
    gone = sorted(n for n in rel if n in man["nets"])
    if gone:
        _log_release(dst, gone, reason or "commit")                         # an explicit, logged release (attempts.jsonl)
    r["written"] = True
    return r


def seed_from_board(board, cons=None, log=None):
    """Seed the manifest of a board that has none (a `--from` run, a hand-made board): its locked items plus the pairs the audit calls
    complete (whole copper).  The audit failing seeds the locked items only (said loudly)."""
    why = {}
    try:
        from . import routediag as RD, netclass as NC, qualaudit as QA, routeconn as RC
        B = RD.load(board)
        cls = NC.classify(B, cons or {})
        for r in QA.pair_rows(B, cls, cons or {}, set(RC.open_by_net(board))):
            if r["status"] == "complete":
                why[r["p"]] = why[r["n"]] = f"pair {r['p']}/{r['n']}"
    except Exception as e:                                                  # noqa: BLE001
        if log:
            log(f"manifest seed: pair audit failed ({type(e).__name__}: {str(e)[:80]}); locked items only")
    return seed(board, why)
