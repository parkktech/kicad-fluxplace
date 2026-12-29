"""Heavy supplies solved before any signal is routed: the copper each one needs, laid by the engine in native/supplyplan.rs.

The engine reads the router's input (autoroute.export) plus the declared sources and loads, and answers with the areas, the
vias, the numbers of every branch (needed / reached, in mm of the heaviest plane) and, where a branch is short, the parts that
have to move or the last resorts.  Nothing here asks a person: the router takes the areas, the placer takes the moves.

    fit(txt, board, cons, work, out) plan, lay on `out`, measure; plan again what measures short, as long as that gains
    plan(txt, board, cons, work)   one plan for the router input `txt`            -> dict, or None (no compiler, no heavy supply)
    terminals(board, cons)         SRC / LOAD rows from [power] and [[dcdrop]]
    weights(cons, names)           the copper weight of every layer, and which of them the constraints do not state
    router_rows(plan)              rows for the router's input: SUPPLY, SRECT, SVIA
    links(plan)                    what the placer keeps together, in current order: (from, to, net, limit_mm, weight)
    write_moves(plan, path)        links and moves as a file a placer reads without this module (read_moves reads it back)
    lay(board, plan, out)          the plan as filled areas and vias on a board (proof boards and the router's last step)
    judge(board, cons, work)       what the copper on a board carries, measured (native/supplymeasure.rs): the only source of "met"
    ground(board, layers)          pieces and area of the ground on planes, as KiCad fills it: counted before and after lay()
    under_pairs(board, cons, roles) pairs, laid or planned, that have a heavy supply under them on their reference plane

The file for the placer.  plan() and fit() write `supplymoves.txt` beside their other files in `work` (plan["moves_file"]), for
the plan that stays.  One row a line, words parted by blanks, mm in board coordinates, `#` starts a comment; the head of the
file says the same:
    LINK from to net limit_mm weight          keep the centres of the two parts within limit_mm; rows in order of weight
                                              (current times needed width), so the first pulls hardest
    MOVE ref dx dy toward limit_mm net why    the plan is short and this part has to move by dx, dy.  why = nearer_its_source
                                              (toward = the source part, limit_mm = the distance that carries the current) or
                                              stands_in_the_cut (toward = -, limit_mm = the width that is lacking)
A file without MOVE rows says that no part has to move for the supplies.  A part the placer may not move (its own list: locks,
`[lock.at]`, fixed parts, anchors, parts of an intent) is never named in a MOVE row: where the load is held and its source is
not, the source comes to the load (why = nearer_its_load); where nothing may move, the row goes to plan["held"] and report()
has a `held` line with the distance that stays.

Two cases per supply.  `current_a` of `[power.NET]` is the current that lasts.  `peak_a` with `peak_s` is a current that is over
after that many seconds: a trip limit, a start-up or a cranking peak.  The peak comes on copper that is already as warm as the
lasting current makes it: every branch and every via is sized so that this rise, plus what the peak adds in its time with no heat
leaving the copper, stays inside the temperature rise of the project (never wider than the peak asks if it lasted).  A peak
without a time is sized as a current that lasts, and said so.  `peak_rise_c` of `[power.NET]` allows more rise in that short case than
the run is sized for (a fault that ends when the fuse opens may heat the copper more than a load does): the peak then counts less.  The whole peak is counted on the way to every load, since a fault
can sit at one load; less only on the way to loads that every one declare their own `peak_a` in their single-load `[[dcdrop]]`
row: their sum, never above the supply's.  The plan sizes each branch and the measurement judges it by this one rule.

Sized by the measurement.  A plan is a proposal: fit() lays it, lets KiCad fill it and measures every supply (judge).  A set of
loads that measures narrower than it needs is planned again for the width the fill lost (`WIDER` row), a supply whose vias
measure above their limit with a lower limit (`TIGHT` row), round after round while the measured lack of all supplies gets
smaller.  In a round only the supplies whose copper changed are measured; at the end everything is measured once more on the
copper that stays.  What the room does not give is then short in the plan as well, with its moves and last resorts.

Missing facts.  What the constraints do not say, or say wrongly, is a line in plan["missing"] and in report(), never a guess that
passes: a rail whose declared loads take less than its current, a load without a current, a peak that is no number, a layer
without a copper weight (planned with the cheapest weight, so with more copper), a source without a pad, a board without a
plane.  Where the current a supply is sized for is not known, the measurement does not call it met, whatever the copper carries.

Where a current comes from.  report() has a `current` line for every figure the plan is given: the key of `[power.NET]` behind
the lasting current and the peak, and for each load the `[[dcdrop]]` row or the rule that gave its draw.  A figure above what
feeds it is a `WARN` line (plan["doubts"]): a supply above `fuse_a` of its `[power.NET]`, loads that take more together than
their supply, and a supply that gives more than its source part takes from the supply before it, in watts where both declare
`max_v` (a converter trades voltage for current), in amperes otherwise.  A doubt changes no width: the plan sizes what is
declared.

Ground.  A plane is ground, or a supply's own, by the areas the board file has on it; a file without areas is read by the
`planes` of the constraints (the first stays ground, the last may give area).  A ground plane gives area to a supply only when
`[flow.autoroute] ground_gives = ["In6.Cu"]` names it, and then only where its ground stays one piece.  lay() counts the ground
on every such plane before and after, on KiCad's own fill: a piece more (`ground_cut`), area gone from a plane that is not named
(`ground_taken`) or a supply under a pair (`supply_under_pair`) is a row in plan["fail"] and a FAIL line of report().

Returns.  What comes back through the pads of a part on a ground is declared like a load: a `[[dcdrop]]` row with `net` = that
ground, `from` = the part (and `to`, where it is one part, the part the current leaves the board through), `current_a`, and
for a short case `peak_a` with `peak_s` in the same row.  Before any supply is laid the engine stands the barrels this current
asks beside those pads, down to the planes, with ground on the pads' layer between them (plan["returns"]: asked and standing);
a plated hole in one of those pads counts as the barrel it is, by its own drill, and only the rest is asked.  Each part has its
own count: a measured overload raises the ask of the part whose barrel it was found in, never above three times what its
current asks, and a part fails on its barrels only where fewer stand than its own current asks or its own barrels measure
above their limit.  The measurement then judges each return like a supply, from the planes through the barrels
to the pads, under the name `GROUND@return` (with the seconds of its peak behind it): width and the current of every barrel.
The part a row goes `to` is measured apart, under `GROUND@return_out`: one row is one current, asked for once at each end.
Barrels that do not all find room are a row in plan["fail"]; a return that was not measured is reported as not checked.
A return is never guessed: a part that takes more from the heavy
supplies than it gives on, with pads on a ground and no such row, is named in plan["open_returns"] and in report(), and no
barrel is sized for it; `current_a = 0` in its row says that its current leaves through other pins.
A `[[dcdrop]]` row on a ground was read for its voltage drop only before; it now sizes barrels as well, and report() says so
in the `current` line of that part (`its [[dcdrop]] row on GND sizes barrels to the ground planes, less what the plated holes of its own pads carry`); a row on
a ground that is not read as a return (negative current, no part named) is a WARN line.
"""
import hashlib
import math
import os
import shutil
import subprocess

SRC = os.path.join(os.path.dirname(__file__), "native", "supplyplan.rs")
JUDGE = os.path.join(os.path.dirname(__file__), "native", "supplymeasure.rs")
HEAVY_A = 1.5


def binary(cache=None, src=SRC):
    """Path of a compiled program of this module (the planner, or the judge with src=JUDGE), built when its source changed;
    None without a Rust compiler.  Built by the builder all engines share where the tree has one (its key knows the compiler
    and the processor too), else here."""
    shared = _shared_build()
    if shared:
        return shared(os.path.basename(src)[:-3], src, cache=cache)
    rc = shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)
    if not rc:
        return None
    with open(src, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, os.path.basename(src)[:-3] + "-" + key)
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        tmp = f"{exe}-{os.getpid()}.tmp"                # rustc names its object files by the stem: two builds at once must differ in it
        r = subprocess.run([rc, "--edition", "2021", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort", "-o", tmp, src],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(os.path.basename(src) + " does not compile: " + r.stderr[-2000:])
        os.replace(tmp, exe)
    return exe


def _shared_build():
    """nativecore.build, or None in a tree without it."""
    try:
        from . import nativecore
    except ImportError:
        return None
    return getattr(nativecore, "build", None)


def net_words(names):
    """{net name: the one word the engines read it by}.  The router's own table where it has one (a blank becomes `_`; a name that
    would then read like another net is told apart), from the same names it takes: every net of the board.  The plan's rows are
    added to the router's input and have to name the net that input names."""
    from . import autoroute as AR
    names = sorted({str(n) for n in names if str(n)})
    table = getattr(AR, "words", None)
    return table(names) if table else {n: n.replace(" ", "_") for n in names}


_WORDS = {}


def board_words(board, also=()):
    """net_words of a board file, read once for each state of the file; of the names `also` where there is no file."""
    import pcbnew
    if not (isinstance(board, str) and os.path.exists(board)):
        return net_words(also)
    key = (board, os.stat(board).st_mtime_ns)
    if key not in _WORDS:
        _WORDS.clear()
        _WORDS[key] = net_words(pcbnew.LoadBoard(board).GetNetsByName().keys())
    return _WORDS[key]


def least(cons):
    """The current from which on a pour supply is planned here: `[flow.autoroute] supply_from_a`, else HEAVY_A."""
    a = _number((((cons or {}).get("flow") or {}).get("autoroute") or {}).get("supply_from_a"))
    return HEAVY_A if a is None or a <= 0 else a


def heavy(cons, layers=None):
    """{net: rail} of the pour supplies of `[power]` the engine plans."""
    from . import power as PW
    rails = {n: PW.rail(cons, n, layers=layers) or {} for n in (cons or {}).get("power") or {}}
    return {n: r for n, r in rails.items() if r.get("pour") and max(r.get("current_a") or 0, peak(cons, n, share=False)[0]) >= least(cons)}


def _number(v):
    """A declared figure as a float; None when it is no finite number."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def peak_share(cons, net):
    """What an ampere of a peak counts in a run that sizes every copper for one rise: 1, or less where `[power.NET]` lets the copper
    get hotter in that short case (`peak_rise_c`).  IPC-2221: the current a width carries goes with rise^0.44; for a peak
    too short to lose heat it goes with rise^0.5, so the share errs to more copper there.  Never above 1."""
    from . import power as PW
    top = _number((((cons or {}).get("power") or {}).get(net) or {}).get("peak_rise_c"))
    if not top or top <= 0:
        return 1.0
    rises = [float(((cons.get("flow") or {}).get("autoroute") or {}).get("rise_c", PW.DEFAULT_RISE_C))]
    rises += [r["rise_c"] for r in heavy(cons).values()]
    return min(1.0, (min(rises) / top) ** 0.44)


def peak(cons, net, share=True):
    """(amps, seconds) of the declared peak of a supply, the amperes times its peak_share() unless `share` is off; (0, 0) without one or when `peak_a` is no current, seconds 0 when no
    usable time is declared (the peak is then sized as a current that lasts)."""
    t = ((cons or {}).get("power") or {}).get(net) or {}
    a, s = _number(t.get("peak_a") or 0.0), _number(t.get("peak_s") or 0.0)
    return (0.0, 0.0) if a is None or a <= 0 else (a * (peak_share(cons, net) if share else 1.0), s if s is not None and s > 0 else 0.0)


def _peak_notes(cons, net, lasting):
    """What is wrong with the declared peak of a supply: [(net, text, reason the supply cannot be met or None)]."""
    t = ((cons or {}).get("power") or {}).get(net) or {}
    if t.get("peak_a") is None and t.get("peak_s") is None:
        return []
    a, s, out = _number(t.get("peak_a")), _number(t.get("peak_s")), []
    if a is None or a < 0:
        return [(net, f"peak_a = {t.get('peak_a')} is not a current: the peak case is not sized", "peak_unknown")]
    hot, k = t.get("peak_rise_c"), peak_share(cons, net)
    if hot is not None and k == 1.0:
        out.append((net, f"peak_rise_c = {hot} is not above the rise the copper is sized for: it changes nothing", None))
    if 0 < a <= lasting:
        out.append((net, f"peak_a of {a:g} A is not above the {lasting:g} A that last: it changes nothing", None))
    if t.get("peak_s") is not None and (s is None or s < 0):
        out.append((net, f"peak_s = {t.get('peak_s')} is not a time: the peak is sized as a current that lasts", None))
    return out


def terminals(board, cons, layers=None):
    """SRC and LOAD rows: the source parts of every heavy supply and what each other part draws (`?` = not declared)."""
    return _terminals(board, cons, layers)[0]


def _names_a_pin(rows, ref):
    """Whether the current of load `ref` stands in a [[dcdrop]] row that names one pin of it (the row power._pad_amps reads)."""
    to = [d["to"] if isinstance(d.get("to"), list) else [d.get("to")] for d in rows if d.get("current_a")]
    return next(("." in str(x[0]) for x in to if len(x) == 1 and str(x[0]).split(".")[0] == ref), False)


def _terminals(board, cons, layers=None):
    """-> (the rows of terminals, notes, what is told about the currents).  A note is (net, text, reason): a fact that is missing
    or wrong in the constraints; with a reason the supply is not met whatever its copper measures, because the current it was
    sized for is not known.  The third is {"currents": [(net, text)], "doubts": [(net, text)]}: each current the plan is given
    with the place of the constraints it stands in, and each one that is above what feeds or fuses it."""
    from . import power as PW
    rails = heavy(cons, layers)
    ctx = PW._board_ctx(board, set(rails)) if rails else None
    rows, notes, named, doubts, drawn, feeds = [], [], [], [], {}, {}
    word = board_words(board, rails) if rails else {}
    for net, r in sorted(rails.items()):
        pads = (ctx or {}).get("pads", {}).get(net) or []
        name = word.get(net, net)
        sources, main, drows = PW._rail_sources(cons, net, r["current_a"])
        pins = {}
        for p in pads:
            pins[p[0]] = pins.get(p[0], 0) + 1
        feeds[net] = sorted(sources & set(pins))
        rows += [f"SRC {name} {ref.replace(' ', '_')}" for ref in feeds[net]]
        notes += [(name, f"source {ref} has no pad on the net", None) for ref in sorted(sources - set(pins))]
        notes += [(name, text, why) for _, text, why in _peak_notes(cons, net, r["current_a"] or 0.0)]
        if peak(cons, net)[0] > 0:
            rows.append("PEAK {} {:.4f} {:.4f}".format(name, *peak(cons, net)))
        draws, how = {}, {}
        for p in pads:
            if p[0] in sources:
                continue
            a, said = PW._pad_amps(p, pins, drows, main, r["current_a"], r.get("max_v") or 0.0)
            draws[p[0]] = None if a is None or draws.get(p[0], 0) is None else draws.get(p[0], 0) + a
            if a and _names_a_pin(drows, p[0]):                # `to = ["Q1.1"]`: the part draws it once, not once a pad
                draws[p[0]] = a
            if a:
                how.setdefault(p[0], said)
        named.append((name, _stated(cons, net, r)))
        for ref, a in sorted(draws.items()):
            if a is None or a > 0:
                own = _load_peak(drows, ref)
                own = own and max(own * peak_share(cons, net), a or 0.0)
                if own is None and a and a < SMALL_A and any(_load_peak(drows, r) for r in draws):
                    own = a             # a bias pin beside loads that declare their peaks: no way to it is sized for the peak of the supply
                rows.append(f"LOAD {name} {ref.replace(' ', '_')} {'?' if a is None else format(a, '.4f')}" + (f" {own:.4f}" if own else ""))
                named.append((name, f"{ref} no current declared" if a is None else f"{ref} {a:g} A ({how.get(ref, '?')})"
                              + (f", its own peak {own:g} A from peak_a of its [[dcdrop]] row" if own else "")))
                if own and peak(cons, net)[1] <= 0:
                    notes.append((name, f"peak_a of {own:g} A at load {ref} without a peak_s of the supply: sized as a current that lasts", None))
        given, total = sum(a for a in draws.values() if a), r["current_a"] or 0.0
        if draws and None not in draws.values() and given < total * 0.99 - 0.05:
            notes.append((name, f"{total - given:.2f} A of the {total:.2f} A of the supply go to no declared load: only {given:.2f} A are planned",
                          "current_unassigned"))
        if total and given > total * 1.01 + 0.05:
            doubts.append((name, f"the declared loads take {given:.2f} A together, above the {total:.2f} A of the supply: one of the figures is wrong"))
        drawn[net] = draws
    back, said = _returns(cons, word)
    return rows + back, notes, {"currents": named + said, "doubts": doubts + _overfed(cons, rails, feeds, drawn, word) + _unread_returns(cons, word),
                                "open_returns": _open_returns(cons, (ctx or {}).get("b"), rails, feeds, drawn)}


SMALL_A = 0.3                                             # a load below this is fed by the copper of its neighbour, as in native/supplyplan.rs
RETURN = "@return"                                        # in the name a ground's returns are measured under
OUTLET = "_out"                                           # behind it: the parts the same currents leave the board through


def _declared_returns(cons):
    """{(ground, part): [amps, peak, seconds]} of the [[dcdrop]] rows on a ground: what returns through the pads of the part
    a row comes `from`, and of the one part it goes `to`."""
    from .autoroute import is_ground
    back = {}
    for d in (cons or {}).get("dcdrop") or []:
        amps = _number(d.get("current_a")) if isinstance(d, dict) else None
        if amps is None or amps < 0 or not is_ground(str(d.get("net") or "")):
            continue
        to = d["to"] if isinstance(d.get("to"), list) else [d.get("to")]
        for ref in sorted({str(t).split(".")[0] for t in [d.get("from")] + (to if len(to) == 1 else []) if t}):
            k = back.setdefault((d["net"], ref), [0.0, 0.0, 0.0])
            k[0], k[1], k[2] = k[0] + amps, k[1] + max(amps, _number(d.get("peak_a")) or 0.0), max(k[2], _number(d.get("peak_s")) or 0.0)
    return back


def _mark_outlets(p, cons, word):
    """Mark the returns of the plan `p` whose part no [[dcdrop]] row on that ground comes `from`: a current that leaves the
    board there is the one that came in at the other end of its row, not another one.  The two ends are measured apart, so
    the copper common to the senders, or to the outlets, is asked for each current once."""
    senders = {(word.get(d["net"], d["net"]), str(d["from"]).split(".")[0].replace(" ", "_"))
               for d in (cons or {}).get("dcdrop") or [] if isinstance(d, dict) and d.get("net") and d.get("from")
               and (_number(d.get("current_a")) or 0) > 0}
    for r in p["returns"]:
        r["outlet"] = (r["net"], r["part"]) not in senders


def _returns(cons, word):
    """-> (BACK rows: ground, part, the current that lasts, its peak and the seconds of it; a `current` line for each)."""
    rows, said = [], []
    for (net, ref), (amps, top, secs) in sorted(_declared_returns(cons).items()):
        short = top > amps * 1.001
        if amps > 0:
            rows.append(f"BACK {word.get(net, net)} {ref.replace(' ', '_')} {amps:.4f} {top if short else 0:.4f} {secs if short else 0:.4f}")
        said.append((word.get(net, net), f"{ref} returns {amps:g} A through its pads"
                     + (f", {top:g} A for {secs:g} s" if short and secs > 0 else ", its peak without peak_s: sized as a current that lasts" if short else "")
                     + f": its [[dcdrop]] row on {net} " + ("sizes barrels to the ground planes, less what the plated holes of its own pads carry" if amps > 0 else "asks no barrel")))
    return rows, said


def _unread_returns(cons, word):
    """[(ground, text)] for every [[dcdrop]] row on a ground that gives a current and is still no return: a negative
    current, or no one part it leaves through."""
    from .autoroute import is_ground
    out = []
    for i, d in enumerate((cons or {}).get("dcdrop") or []):
        amps = _number(d.get("current_a")) if isinstance(d, dict) else None
        if amps is None or not is_ground(str(d.get("net") or "")):
            continue
        to = d["to"] if isinstance(d.get("to"), list) else [d.get("to")]
        why = ("current_a is negative" if amps < 0 else
               "" if d.get("from") or len(to) == 1 and to[0] else "it names no part the current leaves through (`from`, or one `to`)")
        if why:
            out.append((word.get(d["net"], d["net"]), f"[[dcdrop]] row {i + 1} on {d['net']} ({amps:g} A) is not read as a return: {why}; no barrel is sized for it"))
    return out


def _open_returns(cons, b, rails, feeds, drawn):
    """[(ground, text)]: the parts that take HEAVY_A or more from the heavy supplies beyond what they give on (or give more than
    they take), have pads on a ground, none of them through the board, and no declared return."""
    from .autoroute import is_ground
    if b is None:
        return []
    flow = {}
    for net, draws in drawn.items():
        for ref, a in draws.items():
            flow.setdefault(ref, [0.0, 0.0])[0] += a or 0.0
        for ref in feeds.get(net) or []:
            flow.setdefault(ref, [0.0, 0.0])[1] += (rails[net]["current_a"] or 0.0) / len(feeds[net])
    told = {ref for _, ref in _declared_returns(cons)}
    odd = {ref: io for ref, io in flow.items() if abs(io[0] - io[1]) >= HEAVY_A and ref not in told}
    on, holed = {}, set()
    for p in b.GetPads():
        ref = p.GetParentFootprint().GetReference()
        if ref in odd and is_ground(p.GetNetname()):
            on.setdefault(ref, p.GetNetname())
            holed |= {ref} if p.HasHole() else set()
    words, out = net_words(b.GetNetsByName().keys()), []
    for ground in sorted(set(on.values())):
        parts = [f"{ref} (takes {odd[ref][0]:g} A, gives {odd[ref][1]:g} A)" for ref in sorted(on) if on[ref] == ground and ref not in holed]
        if parts:
            out.append((words[ground], f"what returns through the pads of {', '.join(parts)} is not declared: no barrel is sized for it; "
                        f"a [[dcdrop]] row on {ground} with from = the part and current_a says it (0: it leaves through other pins)"))
    return out


def _stated(cons, net, r):
    """Where the current of a supply is written: the key of `[power.NET]` that gave it, and its peak."""
    t = ((cons or {}).get("power") or {}).get(net) or {}
    amps = {k: _number(t.get(k)) for k in ("current_a", "load_a") if _number(t.get(k)) is not None}
    if _number(t.get("max_current_ma")) is not None:
        amps["max_current_ma"] = _number(t["max_current_ma"]) / 1000.0
    key = max(amps, key=amps.get) if amps else None
    (a, s), k = peak(cons, net, share=False), peak_share(cons, net)
    return ((f"{r['current_a']:g} A that last from [power.{net}] {key}" if key else f"no lasting current in [power.{net}]")
            + (f", peak {a:g} A" + (f" for {s:g} s" if s else "") + " from peak_a" + (", peak_s" if s else "")
               + (f"; at peak_rise_c = {t['peak_rise_c']:g} K it counts as {a * k:.1f} A" if k < 1 else "") if a else ""))


def _overfed(cons, rails, feeds, drawn, word):
    """[(net, text)] for a supply that is declared to give more than reaches it: more than its fuse or breaker lets through for good
    (`fuse_a` of `[power.NET]`), or more than its source parts take from the supplies that feed them (in watts where both
    voltages are declared, since a converter trades voltage for current; in amperes otherwise)."""
    out = []
    for net, r in sorted(rails.items()):
        name, amps = word.get(net, net), r["current_a"] or 0.0
        fuse = _number((((cons or {}).get("power") or {}).get(net) or {}).get("fuse_a"))
        if fuse and amps > fuse * 1.001:
            out.append((name, f"{amps:g} A that last are above the {fuse:g} A its fuse lets through (fuse_a): one of the two figures is wrong"))
        into = [[(up, a) for up, draws in sorted(drawn.items()) if up != net and (a := draws.get(ref))] for ref in feeds.get(net) or []]
        if not amps or not into or not all(into):
            continue
        taken = [(up, a) for ways in into for up, a in ways]
        volts = [rails[up].get("max_v") for up, _ in taken] + [r.get("max_v")]
        frm = " + ".join(f"{a:g} A from {up}" for up, a in taken)
        if all(volts):
            watts, has = amps * r["max_v"], sum(a * rails[up]["max_v"] for up, a in taken)
            if watts > has * 1.001:
                out.append((name, f"{amps:g} A at {r['max_v']:g} V are {watts:.0f} W, above the {has:.0f} W its source takes ({frm}): one of the "
                                  "declared currents is wrong"))
        elif amps > sum(a for _, a in taken) * 1.001:
            out.append((name, f"{amps:g} A declared, above what its source takes ({frm}): one of the figures is wrong, unless the source turns a "
                              "higher voltage into this current (declare max_v on both supplies and it is reckoned in watts)"))
    return out


def _load_peak(drows, ref):
    """The peak one load declares for itself: `peak_a` of its single-load [[dcdrop]] rows, summed; None unless every such row
    of the part carries one.  Without it the load is sized and measured for the whole peak of its supply: a fault can sit at one load."""
    one = [d for d in drows if [str(t).split(".")[0] for t in (d["to"] if isinstance(d.get("to"), list) else [d.get("to")])] == [ref]]
    own = [_number(d.get("peak_a")) for d in one if d.get("current_a")]
    return sum(own) if own and all(a and a > 0 for a in own) else None


def _with_profile(cons):
    """The constraints with the layers of a named [stackup] profile written out as [[stackup.layers]], where they state none."""
    from . import stackup as ST
    sc = (cons or {}).get("stackup") or {}
    return dict(cons or {}, stackup=dict(sc, layers=sc.get("layers") or (ST.PROFILES.get(sc.get("profile")) or {}).get("layers") or []))


def _copper_rows(cons):
    """The copper layers the constraints state: [[stackup.layers]], else those of the named [stackup] profile."""
    return [r for r in _with_profile(cons)["stackup"]["layers"] if isinstance(r, dict) and r.get("type", "copper") == "copper"]


def weights(cons, names):
    """The copper weight of every layer in `names` -> ({layer: oz}, [text of a note]).  A layer the stackup of the constraints
    does not state by its exact name is planned with the cheapest weight (power.py's rule) and said: thinner copper asks more
    width, so the plan errs to more copper, and the measurement calls no supply met on a weight that is not declared."""
    from . import power as PW
    cons = _with_profile(cons)
    rows = _copper_rows(cons)
    said, unused = PW.stated_oz(cons, names)
    outer, inner, how = PW._ozs(dict(cons, stackup={}), len(names))
    oz = {n: said.get(n) for n in names}
    blank = [n for n in names if oz[n] is None]
    oz.update({n: outer if n in (names[0], names[-1]) else inner for n in blank})
    notes = [f"copper weight of {', '.join(blank)} is not declared in [[stackup.layers]]: planned as {outer:g} oz outside and "
             f"{inner:g} oz inside ({how})"] if blank else []
    strays = sorted({str(r.get("name")) for r in rows if r.get("name") not in names})
    if strays:
        notes.append(f"[[stackup.layers]] names no copper layer of the board: {', '.join(strays)}")
    return oz, notes + [why for n, why in unused if n not in strays]


def _pairs(b, cons):
    """The nets of the board's pairs, as the router finds them, laid or not."""
    from . import autoroute as AR, constraints as C, graph as G
    count = {}
    for f in b.GetFootprints():
        for pad in f.Pads():
            count[pad.GetNetname()] = count.get(pad.GetNetname(), 0) + 1
    found = G.diff_pairs(sorted(n for n in count if n and count[n] > 1), exclude=C.not_pairs(cons))
    plus = AR.nets_plus(count, set((cons or {}).get("power") or {}), C.not_pairs(cons))
    return sorted(set(found) | set(found.values()) | set(plus) | {n[:-1] + "-" for n in plus})


def _ways(b, nets):
    """Where the nets run: their track segments, or, for a net not laid yet, the straight lines from pad to pad.
    -> [(net, layer id, (x0, y0), (x1, y1), width)] in mm."""
    import pcbnew
    mm, out = pcbnew.ToMM, []
    xy = lambda v: (mm(v.x), mm(v.y))                     # noqa: E731
    laid = set()
    for t in b.GetTracks():
        if t.GetNetname() in nets and t.Type() != pcbnew.PCB_VIA_T:
            laid.add(t.GetNetname())
            out.append((t.GetNetname(), t.GetLayer(), xy(t.GetStart()), xy(t.GetEnd()), mm(t.GetWidth())))
    pads = {}
    for f in b.GetFootprints():
        for pad in f.Pads():
            if pad.GetNetname() in nets and pad.GetNetname() not in laid:
                pads.setdefault(pad.GetNetname(), []).append(pad)
    for net, ps in sorted(pads.items()):
        ps.sort(key=lambda q: xy(q.GetPosition()))
        for a, c in zip(ps, ps[1:]):
            both = [i for i in (pcbnew.F_Cu, pcbnew.B_Cu) if a.IsOnLayer(i) and c.IsOnLayer(i)] or [pcbnew.F_Cu, pcbnew.B_Cu]
            out += [(net, i, xy(a.GetPosition()), xy(c.GetPosition()), 0.0) for i in both]
    return out


def ground_rows(board, cons):
    """What the planner is told about the ground: PLANE rows (the planes on which the board file has an area, G with ground on
    it and the name of that ground, P without), a GNET row (the ground a plane without an area gets), GIVES rows (ground planes
    the constraints name in `[flow.autoroute] ground_gives`: only these give area to a supply) and KEPT rows (the tracks of
    pairs that are laid: the ground under them stays)."""
    import pcbnew
    from .autoroute import is_ground
    b = pcbnew.LoadBoard(board)
    ids = list(b.GetEnabledLayers().CuStack())
    zones = [z for z in b.Zones() if not z.GetIsRuleArea()]
    rows, word = [], net_words(b.GetNetsByName().keys())
    for i in ids:
        on = [z for z in zones if z.IsOnLayer(i)]
        if on:
            ground = sorted(word[z.GetNetname()] for z in on if is_ground(z.GetNetname()))
            rows.append(f"PLANE {b.GetLayerName(i)} {'G ' + ground[0] if ground else 'P'}")
    main = _main_ground(b)
    rows += [f"GNET {word[main]}"] if main else []
    rows += [f"GIVES {n}" for n in ((cons.get("flow") or {}).get("autoroute") or {}).get("ground_gives") or []]
    return rows + [f"KEPT {a[0]:.4f} {a[1]:.4f} {c[0]:.4f} {c[1]:.4f} {w:.4f}" for _, _, a, c, w in _ways(b, set(_pairs(b, cons))) if w > 0]


def _fields(words):
    return {k: v for k, _, v in (w.partition("=") for w in words)}


def _cause(d):
    """The words for a WHY row of the engine: what keeps one branch of a supply from its width."""
    if d["cause"] == "carry":
        return f"every branch is wide enough, the places where they join carry {float(d['got']):.1f} of {float(d['need']):.1f} A"
    got, alone, need = (float(d[k]) for k in ("got", "alone", "need"))
    others = f"with the others {got:.1f} mm" + (f", its way is taken by {d['takers'].replace(',', ', ')}" if d["takers"] != "-" else "") if got < alone - 0.1 else ""
    if d["cause"] == "taken":
        return f"room taken: alone on the board it gets its {need:.1f} mm, " + (others or f"in the order kept {got:.1f} mm")
    if d["cause"] == "via":
        said = f"no room for its vias: {d['places']} of {d['vias']} places within {d['within']} mm of {d['part']}"
    else:
        x, y, layer = d["at"].split(",")
        held = " and ".join([w for w in ("the board edge" if d["edge"] == "1" else "", d["by"].replace(",", ", ") if d["by"] != "-" else "") if w])
        said = "no room: alone on the board it gets" + (f" {alone:.1f} of {need:.1f} mm, narrowest at {float(x):.1f}, {float(y):.1f} on {layer}" + (f", held by {held}" if held else "")
                                                        if alone > 0 else f" nothing of {need:.1f} mm")
    return said + (f"; {others}" if others else "")


ROLES = {"P": "for supplies", "R": "ground that gives area", "O": "outer, beside the parts", "G": "ground that stays whole", "-": "left to the signals"}


def reasons(p):
    """Why the supplies of the plan are short, one line per branch, and what the layers have to give against what is asked."""
    lines = [f"short {d['net']}{'' if d['from'] == '-' else ' ' + d['from'] + ' -> ' + d['to']}: {d['text']}" for d in p.get("why") or []]
    room = p.get("room") or {}
    if lines and room.get("layers"):
        lines.append("room for supplies: " + "; ".join(f"{n} {ROLES[d['role']]}" + (f", {d['used_mm2']:.0f} of {d['free_mm2']:.0f} mm2 used" if d["role"] in "PRO" else "")
                                                       for n, d in room["layers"].items())
                     + f"; asked: about {room['mm2']:.0f} mm2 of {room['oz']:g} oz inner copper (width times way), spacing not counted")
    return lines


def read(path):
    """The engine's answer as a dict."""
    p = {"areas": [], "rows": [], "vias": [], "edges": [], "nets": {}, "moves": [], "last_resort": [], "missing": [], "walled": [], "ground": [], "secs": 0.0,
         "roles": {}, "ground_measured": [], "fail": [], "returns": [], "why": [], "room": {}}
    num = lambda d, keys: {k: (float(v) if k in keys else v) for k, v in d.items()}      # noqa: E731
    with open(path) as f:
        for line in f:
            w = line.split()
            if not w:
                continue
            if w[0] == "SGRID":
                p["grid"] = {"cell": float(w[1]), "x0": float(w[2]), "y0": float(w[3]), "nx": int(w[4]), "ny": int(w[5])}
            elif w[0] == "SROW":
                p["rows"].append((w[1], w[2], int(w[3]), int(w[4]), int(w[5])))
            elif w[0] == "SUPPLY":
                v = [float(x) for x in w[4:]]
                p["areas"].append((w[1], w[2], list(zip(v[0::2], v[1::2]))))
            elif w[0] == "SVIA":
                p["vias"].append((w[1], float(w[2]), float(w[3])))
            elif w[0] == "EDGE":
                e = num(_fields(w[1:]), ("amps", "need", "got", "asked", "rise"))
                p["edges"].append(dict(e, short=e["short"] == "1", vias=int(e["vias"])))
            elif w[0] == "SUPPLYNET":
                d = _fields(w[1:])
                p["nets"][d["net"]] = dict(num(d, ("amps", "carried", "drop_mv", "dense", "dense_mm2", "via_max", "via_limit", "mm2", "peak_a", "peak_s", "rise_c")),
                                           vias=int(d["vias"]), via_over=int(d.get("via_over", 0)))
                p["nets"][d["net"]]["short"] = d["short"] == "1"
            elif w[0] == "MOVE":
                p["moves"].append(num(_fields(w[1:]), ("dx", "dy", "limit")))
            elif w[0] == "RESORT":
                d = _fields(w[1:])
                p["last_resort"].append(dict(d, text=d.get("text", "").replace("_", " ")))
            elif w[0] == "WALLED":
                d = _fields(w[1:])
                p["walled"].append((d["part"], d["net"], *map(float, d["at"].split(","))))
            elif w[0] == "MISSING":
                d = _fields(w[1:])
                p["missing"].append((d["net"], d["text"].replace("_", " ")))
            elif w[0] == "ROLE":
                d = _fields(w[1:])
                p["roles"][d["layer"]] = d["role"]
            elif w[0] == "WHY":
                d = _fields(w[1:])
                p["why"].append({"net": d["net"], "from": d["from"], "to": d["to"], "cause": d["cause"], "text": _cause(d)})
            elif w[0] == "LAYERROOM":
                d = _fields(w[1:])
                p["room"].setdefault("layers", {})[d["layer"]] = {"role": d["role"], "free_mm2": float(d["free_mm2"]), "used_mm2": float(d["used_mm2"])}
            elif w[0] == "ASKED":
                p["room"].update({k: float(v) for k, v in _fields(w[1:]).items()})
            elif w[0] == "GROUND":
                d = _fields(w[1:])
                p["ground"].append({"layer": d["layer"], "taken_mm2": float(d["taken_mm2"]), "pieces": int(d["pieces"]), "loose": int(d.get("loose", 0))})
            elif w[0] == "RETURN":
                d = num(_fields(w[1:]), ("amps", "peak_a", "peak_s", "via_limit", "held"))
                p["returns"].append(dict(d, need=int(d["need"]), by_current=int(d["by_current"]), vias=int(d["vias"]), short=d["short"] == "1",
                                         whole=int(d["whole"]), holes=int(d["holes"]),
                                         at=tuple(float(v) for v in d["at"].split(",")), barrels=[]))
            elif w[0] == "RVIA":
                next(r for r in p["returns"] if (r["net"], r["part"]) == (w[1], w[2]))["barrels"].append((float(w[3]), float(w[4])))
            elif w[0] == "TIME":
                p["secs"] = float(_fields(w[1:])["secs"])
    p["short"] = sorted(n for n, d in p["nets"].items() if d["short"])
    p["via_over"] = sorted(n for n, d in p["nets"].items() if d["via_over"])
    p["measured"], p["met"] = None, []                  # the plan's own figures are a plan: "met" is said by judge() alone
    return p


def plan(txt, board, cons, work, log=None, hints=(), asks=None, **opts):
    """Plan the heavy supplies of the router input `txt` (made from `board`).  `hints`: (net, x, y) places where a check found the
    copper too hot or too narrow; the branch there gets more.  `asks`: what a measurement found short (see asks()).  -> the plan (see read); None when there is nothing to plan (no
    heavy supply and no declared return, no compiler).  A heavy supply that could not be planned is in the plan's "missing" with the reason."""
    exe = binary()
    if not exe or not (heavy(cons) or any(k[0] > 0 for k in _declared_returns(cons).values())):
        return None
    rows, notes, told = _terminals(board, cons)
    word = board_words(board)
    with open(txt) as f:
        oz, thin = weights(cons, [line.split()[1] for line in f if line.startswith("LAYER ")])
    rows += [f"OZ {n} {v}" for n, v in oz.items()] + ground_rows(board, cons)
    inp, out = os.path.join(work, "supplyplan.txt"), os.path.join(work, "supplyplan.out")
    with open(txt) as f, open(inp, "w") as g:
        g.write(f.read().rstrip("\n") + "\n" + "\n".join(rows + [f"HINT {word.get(n, n)} {x:.3f} {y:.3f}" for n, x, y in hints] + _ask_rows(asks)) + "\n")
    if least(cons) != HEAVY_A:
        opts = dict(opts, heavy=least(cons))
    r = subprocess.run(["nice", exe, inp, out] + [f"{k}={v}" for k, v in sorted(opts.items())], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if log:
            log(line)
    if r.returncode or not os.path.exists(out):
        raise RuntimeError("supplyplan failed: " + (r.stderr or r.stdout)[-800:])
    p = read(out)
    p["asks"] = asks or {"wider": {}, "tight": {}}
    p.update(told)
    _mark_outlets(p, cons, word)
    said = set(p["missing"])
    p["missing"] += [m for m in [(n, text) for n, text, _ in notes] + [(word.get(n, n), text) for n in sorted(heavy(cons)) for text in thin]
                     if m not in said]
    p["missing"] += [(r["net"], f"a return of {r['amps']:g} A is declared for {r['part']}, which has no pad on {r['net']}")
                     for r in p["returns"] if r["why"] == "no_pad"]
    p["moves"], p["held"] = free_moves(p["moves"], held_parts(board, cons) if p["moves"] else ())
    write_moves(p, os.path.join(work, "supplymoves.txt"))
    return p if p["nets"] or p["missing"] or p["returns"] else None


def router_rows(p):
    """Rows the router's engine reads after its own input: the copper that is laid before any signal, and its vias."""
    rows = [f"SUPPLY {net} {layer} {len(pts)} " + " ".join(f"{x:.3f} {y:.3f}" for x, y in pts) for net, layer, pts in p["areas"]]
    rows += [f"SRECT {net} {layer} {x0:.4f} {y0:.4f} {x1:.4f} {y1:.4f}" for net, layer, x0, y0, x1, y1 in rects(p)]
    return rows + [f"SVIA {net} {x:.4f} {y:.4f}" for net, x, y in p["vias"]]


def rects(p):
    """The plan's copper as rectangles in mm, (net, layer, x0, y0, x1, y1): exactly its cells, each run of equal rows one rectangle."""
    g = p.get("grid")
    out, open_ = [], {}
    for net, layer, y, x0, x1 in sorted(p["rows"], key=lambda r: (r[0], r[1], r[3], r[4], r[2])):
        k = (net, layer, x0, x1)
        if k in open_ and open_[k][1] == y - 1:
            open_[k][1] = y
        else:
            open_[k] = [y, y]
            out.append((k, open_[k]))
    h = g["cell"] if g else 0.0
    return [(net, layer, g["x0"] + (x0 - 0.5) * h, g["y0"] + (ya - 0.5) * h, g["x0"] + (x1 + 0.5) * h, g["y0"] + (yb + 0.5) * h)
            for (net, layer, x0, x1), (ya, yb) in out]


def links(p):
    """What the placer keeps together: every branch as (from part, to part, net, limit_mm, weight).  The weight is the current times
    the width it needs, so the heaviest branch pulls hardest; the limit is the length the branch may have at the width it reached."""
    out = []
    for e in p["edges"]:
        out.append((e["from"], e["to"], e["net"], round(max(2.0, 0.5 * e["need"]), 2), round(e["amps"] * e["need"], 2)))
    return sorted(out, key=lambda r: -r[4])


MOVES_HEAD = """# supplymoves 1: what a placer does for the heavy supplies.  mm, board coordinates, one row a line.
# LINK from to net limit_mm weight        keep the centres of the two parts within limit_mm; heaviest first
# MOVE ref dx dy toward limit_mm net why  move the part by dx, dy; toward = the part it goes to, or -
#      why = nearer_its_source (limit_mm: the distance that carries the current) | stands_in_the_cut (limit_mm: the width lacking)
"""


def held_parts(board, cons):
    """The parts no move may name: exactly what the placer itself may not move."""
    from . import fastplace as FP, routediag as RD
    return FP.held_parts(RD.load(board), cons or {})


def free_moves(moves, held):
    """-> (the moves a placer can follow, the ones nothing can follow).  A load that is held sends its source instead."""
    free, stuck = [], []
    for m in moves:
        if m["ref"] not in held:
            free.append(m)
        elif m["why"] == "nearer_its_source" and m["toward"] not in held:
            free.append(dict(m, ref=m["toward"], toward=m["ref"], dx=-m["dx"], dy=-m["dy"], why="nearer_its_load"))
        else:
            stuck.append(m)
    return free, stuck


def write_moves(p, path):
    """The links and moves of the plan as the file a placer reads (format: MOVES_HEAD and the module's head).  -> path"""
    rows = ["LINK {} {} {} {:.2f} {:.2f}".format(*link) for link in links(p)]
    rows += [f"MOVE {m['ref']} {m['dx']:.2f} {m['dy']:.2f} {m['toward']} {m['limit']:.2f} {m['net']} {m['why']}" for m in p["moves"]]
    with open(path, "w") as f:
        f.write(MOVES_HEAD + "".join(row + "\n" for row in rows))
    p["moves_file"] = path
    return path


def read_moves(path):
    """-> (links as links() gives them, moves as plan["moves"] holds them) of a file written by write_moves."""
    found, moves = [], []
    with open(path) as f:
        for w in (line.split("#")[0].split() for line in f):
            if w[:1] == ["LINK"]:
                found.append((w[1], w[2], w[3], float(w[4]), float(w[5])))
            elif w[:1] == ["MOVE"]:
                moves.append({"ref": w[1], "dx": float(w[2]), "dy": float(w[3]), "toward": w[4], "limit": float(w[5]), "net": w[6], "why": w[7]})
    return found, moves


def _behind(plan):
    """[(branch of the plan, the loads behind it)]: what one cut through that branch has to feed together."""
    below = {}
    for e in plan["edges"]:
        below.setdefault((e["net"], e["from"]), []).append(e["to"])
    def behind(net, part, seen):                          # noqa: E306
        if part in seen:
            return seen
        seen.add(part)
        for nxt in below.get((net, part), []):
            behind(net, nxt, seen)
        return seen
    return [(e, behind(e["net"], e["to"], set())) for e in plan["edges"]]


def _sets(plan):
    """SET rows of the measurement's input: the loads behind every branch of the plan."""
    return sorted({f"SET {e['net']} {','.join(sorted(loads))}" for e, loads in _behind(plan)})


def _rings(poly, mm):
    """Every outline of a KiCad polygon set with its holes -> [[ring, ..]]; a ring is [(x, y) mm]."""
    ring = lambda c: [(mm(c.CPoint(k).x), mm(c.CPoint(k).y)) for k in range(c.PointCount())]      # noqa: E731
    return [[ring(poly.Outline(i))] + [ring(poly.Hole(i, j)) for j in range(poly.HoleCount(i))] for i in range(poly.OutlineCount())]


def _flat(rings):
    return " ".join(f"{len(r)} " + " ".join(f"{x:.4f} {y:.4f}" for x, y in r) for r in rings)


def copper(board, nets):
    """The copper of `nets` as it is on the board file, fills as KiCad filled them: POLY / SEG / VIA / PAD rows, the copper
    layer names in stack order, and "thickness smallest-gap" of the board.  Nets by their word (net_words), part names with `_` for a blank."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    mm, ids = pcbnew.ToMM, list(b.GetEnabledLayers().CuStack())
    name = {i: b.GetLayerName(i) for i in ids}
    safe = lambda t: str(t).replace(" ", "_")             # noqa: E731
    word = net_words(b.GetNetsByName().keys())
    want = {b.FindNet(n).GetNetCode(): word[n] for n in nets if b.FindNet(n)}
    rows = []
    for z in b.Zones():
        if z.GetNetCode() in want and not z.GetIsRuleArea():
            for i in (i for i in ids if z.IsOnLayer(i)):
                rows += [f"POLY {want[z.GetNetCode()]} {name[i]} {_flat(r)}" for r in _rings(z.GetFilledPolysList(i), mm)]
    for t in b.GetTracks():
        if t.GetNetCode() not in want:
            continue
        net, at = want[t.GetNetCode()], t.GetPosition()
        if t.GetClass() == "PCB_VIA":
            on = [i for i in ids if t.IsOnLayer(i)]
            rows.append(f"VIA {net} {mm(at.x):.4f} {mm(at.y):.4f} {mm(t.GetWidth(on[0])):.4f} {mm(t.GetDrillValue()):.4f} {name[on[0]]} {name[on[-1]]}")
        elif t.GetClass() == "PCB_ARC":
            poly = pcbnew.SHAPE_POLY_SET()
            t.TransformShapeToPolygon(poly, t.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
            rows += [f"POLY {net} {name[t.GetLayer()]} {_flat(r)}" for r in _rings(poly, mm)]
        else:
            s, e = t.GetStart(), t.GetEnd()
            rows.append(f"SEG {net} {name[t.GetLayer()]} {mm(s.x):.4f} {mm(s.y):.4f} {mm(e.x):.4f} {mm(e.y):.4f} {mm(t.GetWidth()):.4f}")
    for f in b.GetFootprints():
        for k, pad in enumerate(f.Pads()):
            if pad.GetNetCode() not in want:
                continue
            plated = pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
            head = f"PAD {want[pad.GetNetCode()]} {safe(f.GetReference())} {safe(pad.GetNumber()) or '-'}.{k}"
            at = pad.GetPosition()
            for i in (i for i in ids if pad.IsOnLayer(i)):
                for r in _rings(pad.GetEffectivePolygon(i, pcbnew.ERROR_INSIDE), mm):
                    rows.append(f"{head} {name[i]} {mm(pad.GetDrillSize().x) if plated else 0:.4f} {mm(at.x):.4f} {mm(at.y):.4f} {_flat(r)}")
    ds = b.GetDesignSettings()
    gap = min(c for c in [ds.m_MinClearance, ds.m_NetSettings.GetDefaultNetclass().GetClearance()] if c > 0)
    return rows, [name[i] for i in ids], f"{mm(ds.GetBoardThickness())} {mm(gap)}"


def judge_rows(board, cons, plan=None, nets=None):
    """The measurement's input for `board`: the rule, the layers, the heavy supplies (only `nets` when given, by their word: net_words) with their ends, and their copper.
    -> (rows, {net: reason} of supplies that cannot be measured, {net: reason} of supplies that are not met whatever their
    copper measures: a fact of the constraints is missing or wrong)."""
    from . import power as PW
    word = board_words(board)
    rails = {n: r for n, r in heavy(cons).items() if nets is None or word.get(n, n) in nets}
    back = _return_groups(plan, nets)
    grounds = {r["net"] for rs in back.values() for r in rs}
    shapes, names, board_rule = copper(board, list(rails) + [n for n, w in word.items() if w in grounds])
    shapes, earth = [r for r in shapes if r.split()[1] not in grounds], [r for r in shapes if r.split()[1] in grounds]
    oz, _ = PW.stated_oz(_with_profile(cons), names)
    blank = [n for n in names if n not in oz]
    if blank:
        return [], {word.get(n, n): "copper_weight_unknown:" + ",".join(blank) for n in rails}, {}
    flow = ((cons.get("flow") or {}).get("autoroute") or {}).get("rise_c", PW.DEFAULT_RISE_C)
    rise = min([float(flow)] + [r["rise_c"] for r in rails.values()])              # one rise for the run: the strictest declared
    rows = [f"RULE {rise} {PW._plating_um() / 1000.0} {board_rule}"]
    rows += [f"LAYER {n} {oz[n]} {int(n not in ('F.Cu', 'B.Cu'))}" for n in names]
    rows += [f"NET {word.get(n, n)} {r['current_a'] or 0:.4f}" for n, r in sorted(rails.items())]
    ends, notes, _ = _terminals(board, cons)
    mine = {word.get(n, n) for n in rails}
    ends = [r for r in ends + (_sets(plan) if plan else []) if r.split()[1] in mine]
    planes = [n for n in names if plan and plan["roles"].get(n) in ("G", "R")]
    for name, rs in sorted(back.items()):
        head, body = _return_rows(name, rs, [r for r in earth if r.split()[1] == rs[0]["net"]], names, planes, not plan.get("routed"))
        rows, ends = rows + head, ends + body
    return rows + ends + shapes, {}, {n: why for n, _, why in reversed(notes) if why and n in mine}


def _return_name(r):
    """The name the return `r` of a plan is measured under: one for each ground, each end of the currents (see
    _mark_outlets) and each length of a peak."""
    return r["net"] + RETURN + (OUTLET if r.get("outlet") else "") + (f"{r['peak_s']:g}s" if r["peak_a"] > r["amps"] and r["peak_s"] > 0 else "")


def _return_groups(plan, nets=None):
    """{name: the returns of the plan measured under it}; only the names in `nets` when given."""
    groups = {}
    for r in (plan or {}).get("returns") or []:
        if r["why"] != "no_pad" and (nets is None or _return_name(r) in nets):
            groups.setdefault(_return_name(r), []).append(r)
    return groups


def _return_rows(name, rs, earth, names, planes, whole=True):
    """The measurement's rows for the returns `rs` of one ground, as a supply turned round: the ground planes are its source
    (one part PLANE with a pad at every barrel on every ground plane it meets: the planes carry what the barrels bring), the
    parts are its loads, its copper is the ground outside the planes, every barrel of the ground and the parts' pads on it.
    A barrel meets a plane where the ground filled there holds its centre.  `whole`: a plane without a ground area in the file
    is the one the router lays whole; on a routed board it is no plane.  `earth`: the rows of that ground's copper.
    -> (the NET row, the others)."""
    parts, tops = {r["part"] for r in rs}, [max(r["peak_a"], r["amps"]) for r in rs]
    ends = [f"SRC {name} PLANE"] + [f"LOAD {name} {r['part']} {r['amps']:.4f}" + (f" {top:.4f}" if top > r["amps"] else "") for r, top in zip(rs, tops)]
    if sum(tops) > sum(r["amps"] for r in rs):
        ends.append(f"PEAK {name} {sum(tops):.4f} {rs[0]['peak_s']:.4f}")
    body, filled = [], {}
    for w in (r.split() for r in earth):
        if w[0] == "POLY" and w[2] in planes:
            filled.setdefault(w[2], []).append(_unflat(w[3:]))
    meets = lambda n, x, y: whole and n not in filled or any(_within(f[0], x, y) and not any(_within(h, x, y) for h in f[1:]) for f in filled.get(n, ()))    # noqa: E731
    for i, w in enumerate(_holes_as_barrels(earth, {r["part"]: r.get("layer") for r in rs}, names)):
        if w[0] in ("POLY", "SEG") and w[2] not in planes or w[0] == "PAD" and w[2] in parts:
            body.append(" ".join([w[0], name] + w[2:]))
        elif w[0] == "VIA":
            body.append(" ".join([w[0], name] + w[2:]))
            x, y, h = float(w[2]), float(w[3]), float(w[4]) / 2
            ring = _flat([[(x - h, y - h), (x + h, y - h), (x + h, y + h), (x - h, y + h)]])
            body += [f"PAD {name} PLANE v{i}.{i} {n} 0.0000 {x:.4f} {y:.4f} {ring}"
                     for n in names[names.index(w[6]):names.index(w[7]) + 1] if n in planes and meets(n, x, y)]
    return [f"NET {name} {sum(r['amps'] for r in rs):.4f}"], ends + body


HOLE_LAND = 0.3                                           # the copper round a pad's hole that counts as its barrel's land, mm


def _holes_as_barrels(earth, sides, names):
    """The words of the ground rows `earth` with every pad that has a plated hole, of a part in `sides` ({part: the layer
    its return leaves it on}), turned into what it is for that current: a pad without hole on that layer, its copper on the
    other layers, and one barrel of the hole's own drill between them.  Otherwise a pin would join all its layers for free."""
    out, seen = [], set()
    rows = [r.split() for r in earth]
    for w in rows:
        if w[0] != "PAD" or w[2] not in sides or float(w[5]) <= 0:
            out.append(w)
            continue
        out.append(w[:5] + ["0.0000"] + w[6:] if w[4] == sides[w[2]] else ["POLY", w[1], w[4]] + w[8:])
        if (w[2], w[6], w[7]) not in seen:
            seen.add((w[2], w[6], w[7]))
            on = {v[4] for v in rows if v[0] == "PAD" and v[2:4] == w[2:4] and v[6:8] == w[6:8]}
            through = [n for n in names if n in on]
            out.append(["VIA", w[1], w[6], w[7], f"{float(w[5]) + HOLE_LAND:.4f}", w[5], through[0], through[-1]])
    return out


def _unflat(words):
    """The rings of a POLY row (see _flat): the outline, then its holes."""
    rings, i = [], 0
    while i < len(words):
        n = int(words[i])
        v = [float(t) for t in words[i + 1:i + 1 + 2 * n]]
        rings.append(list(zip(v[0::2], v[1::2])))
        i += 1 + 2 * n
    return rings


def judge(board, cons, work, plan=None, nets=None):
    """What the copper ON the board carries, measured from the source pads to the load pads of every heavy supply by
    native/supplymeasure.rs: the narrowest cross-section for every load and group of loads, and the current of every via barrel.
    -> {net: {met, why, amps, carried, via_max, via_limit, via_over, sets: [{loads, amps, need_mm, reached_mm, at, layer, ..}]}},
    or None without a compiler (then nothing is met).  With `plan`, the answer is also stored in it; with `nets`, only these
    supplies are measured and the plan keeps what it had of the others."""
    exe = binary(src=JUDGE)
    if not exe:
        return None
    rows, blank, wrong = judge_rows(board, cons, plan, nets)
    out = {n: {"met": False, "why": why, "sets": []} for n, why in blank.items()}
    if rows:
        src, dst = os.path.join(work, "supplymeasure.in"), os.path.join(work, "supplymeasure.out")
        with open(src, "w") as f:
            f.write("\n".join(rows) + "\n")
        subprocess.run([exe, src, dst], check=True)
        out.update(_measured(dst))
    for n, why in wrong.items():
        out[n] = dict(out.get(n) or {"sets": []}, met=False, why=why)
    if plan is not None and not plan.get("routed"):
        _to_router(plan, out)
    if plan is not None:
        plan["measured"] = dict(plan.get("measured") or {}, **out) if nets is not None else out
        plan["met"] = sorted(n for n, d in plan["measured"].items() if d["met"])
    return out


def _to_router(plan, measured):
    """Before the signals are routed: a load without a branch of its own in the plan (small enough for a plain track) and without
    copper yet is the router's to join.  It is named under "router" and does not fail its supply here; after routing (final) every
    load is asked for again."""
    ends = {(e["net"], e["to"]) for e in plan.get("edges") or []}
    for net, d in measured.items():
        bare = {s["loads"][0] for s in d["sets"] if len(s["loads"]) == 1 and s["reached_mm"] == 0 and (net, s["loads"][0]) not in ends}
        if not bare or d.get("why") != "width" or not any(n == net for n, _ in ends):      # a supply without any branch was not planned
            continue
        d["router"] = sorted(bare)
        if not d.get("via_over") and all(s["met"] for s in d["sets"] if not set(s["loads"]) <= bare):
            d.update(met=True, why="-")


def _measured(path):
    text = ("net", "loads", "why", "layer", "at", "via_at", "above")
    out = {}
    with open(path) as f:
        for w in (line.split() for line in f):
            if w and w[0] in ("MSET", "MNET"):
                d = {k: (v if k in text else float(v)) for k, v in _fields(w[1:]).items()}
                d["met"] = d["met"] == 1
                if w[0] == "MNET":
                    d["above"] = [tuple(float(v) for v in a.split(",")) for a in d.get("above", "").split(";") if a]
                    out.setdefault(d["net"], {"sets": []}).update(d)
                else:
                    d["loads"] = d["loads"].split(",")
                    out.setdefault(d["net"], {"sets": []})["sets"].append(d)
    return out


def _main_ground(b):
    """The ground net with the most pads (the first by name of several): what a plane without an area of its own is filled with."""
    from .autoroute import is_ground
    count = {}
    for f in b.GetFootprints():
        for pad in f.Pads():
            if is_ground(pad.GetNetname()):
                count[pad.GetNetname()] = count.get(pad.GetNetname(), 0) + 1
    return max(sorted(count), key=count.get, default=None)


def _barrels(b, net, layer):
    """(x, y, radius) in nm of what joins the copper of `net` on `layer` to the other layers: its vias and its pads with a hole."""
    import pcbnew
    items = [t for t in b.GetTracks() if t.Type() == pcbnew.PCB_VIA_T]
    items += [p for f in b.GetFootprints() for p in f.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
    out = []
    for it in (it for it in items if it.GetNetname() == net and it.IsOnLayer(layer)):
        box = it.GetBoundingBox()
        out.append((it.GetPosition().x, it.GetPosition().y, min(box.GetWidth(), box.GetHeight()) // 2))
    return out


def _pads_at(b, net, layer):
    """(place, half its smaller side) of every pad of `net` on `layer`."""
    return [(p.GetPosition(), min(p.GetBoundingBox().GetWidth(), p.GetBoundingBox().GetHeight()) // 2)
            for f in b.GetFootprints() for p in f.Pads() if p.GetNetname() == net and p.IsOnLayer(layer)]


def _pieces(fill, barrels):
    """Every piece of a fill: {"mm2", "at" (the middle of its box), "box", "joined": a barrel touches it}."""
    import pcbnew
    out = []
    for i in range(fill.OutlineCount()):
        ring = fill.Outline(i)
        box = ring.BBox()
        x0, y0, x1, y1 = box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom()
        near = [(x, y, r) for x, y, r in barrels if x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r]
        out.append({"mm2": round((ring.Area() - sum(fill.Hole(i, j).Area() for j in range(fill.HoleCount(i)))) / 1e12, 3),
                    "at": (round((x0 + x1) / 2e6, 2), round((y0 + y1) / 2e6, 2)), "box": [round(v / 1e6, 2) for v in (x0, y0, x1, y1)],
                    "joined": any(fill.Contains(pcbnew.VECTOR2I(x, y), i, r) for x, y, r in near)})
    return out


def _lift(b, p):
    """Take the areas and vias of the plan `p` off the loaded board `b`."""
    import pcbnew
    nets = {net for net, _, _ in p["areas"]} & set(p["nets"])
    laid = {(net, layer, len(pts)) + tuple(round(v, 2) for v in pts[0]) for net, layer, pts in p["areas"]}     # a ground has areas of its own
    at = {(net, round(x, 3), round(y, 3)) for net, x, y in p["vias"]}
    words = net_words(b.GetNetsByName().keys())
    word = lambda item: words.get(item.GetNetname())                                              # noqa: E731
    def first(z):                                         # noqa: E306
        o = z.Outline().Outline(0)
        return (word(z), z.GetLayerName(), o.PointCount(), round(pcbnew.ToMM(o.CPoint(0).x), 2), round(pcbnew.ToMM(o.CPoint(0).y), 2))
    gone = [z for z in b.Zones() if not z.GetIsRuleArea() and (word(z) in nets or z.Outline().OutlineCount() and first(z) in laid)]
    gone += [t for t in b.GetTracks() if t.Type() == pcbnew.PCB_VIA_T and
             (word(t), round(pcbnew.ToMM(t.GetPosition().x), 3), round(pcbnew.ToMM(t.GetPosition().y), 3)) in at]
    for item in gone:
        b.Delete(item)


CRUMB_MM2 = 2.0                                           # a loose piece of ground smaller than this is dropped by the fill, not a cut


def _drops(z, mm2):
    """Whether the area `z` loses a loose piece of `mm2` when KiCad fills it, by the area's own setting."""
    import pcbnew
    mode = z.GetIslandRemovalMode()
    return mode == pcbnew.ISLAND_REMOVAL_MODE_ALWAYS or mode == pcbnew.ISLAND_REMOVAL_MODE_AREA and mm2 < z.GetMinIslandArea() / 1e12


def ground(board, layers, clearance=0.2, without=None):
    """The ground on `layers` as KiCad fills it: {layer: {"pieces": every piece, however small, "mm2": all of it, "parts": [mm2
    of each piece, largest first], "loose": [the pieces that hang on nothing: not the largest, and no ground via or pad with
    a hole touches them], "dropped": [the loose pieces under CRUMB_MM2 that hold no pad and that the area's own setting drops:
    the finished board has no copper there, so they are in none of the other figures]}}.  A layer without a ground area in the file gets one over the whole board, below every other
    area: what the router lays there after the supplies.  `without`: a plan whose areas and vias are taken off first, so the
    same board says what the ground was without them.  Nothing is written."""
    import pcbnew
    from .autoroute import is_ground
    b = pcbnew.LoadBoard(board)
    if without:
        _lift(b, without)
    ids = {b.GetLayerName(i): i for i in b.GetEnabledLayers().CuStack()}
    zones = [z for z in b.Zones() if not z.GetIsRuleArea() and is_ground(z.GetNetname())]
    main = _main_ground(b)
    speck = math.pi / 4 * (b.GetDesignSettings().m_ViasMinSize / 1e6) ** 2          # a loose piece no via land fits on cuts nothing
    box = b.GetBoardEdgesBoundingBox()
    for name in layers:
        if main and not any(z.IsOnLayer(ids[name]) for z in zones):
            z = pcbnew.ZONE(b)
            z.SetLayer(ids[name])
            z.SetNet(b.FindNet(main))
            z.SetLocalClearance(pcbnew.FromMM(clearance))
            z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
            z.SetMinThickness(pcbnew.FromMM(0.2))
            o = z.Outline()
            o.NewOutline()
            for x, y in ((box.GetLeft(), box.GetTop()), (box.GetRight(), box.GetTop()), (box.GetRight(), box.GetBottom()), (box.GetLeft(), box.GetBottom())):
                o.Append(x, y)
            b.Add(z)
            zones.append(z)
    drops = [_drops(z, CRUMB_MM2) for z in zones]
    for z in zones:
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_NEVER)          # a piece cut off is counted, not dropped
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    out = {}
    for name in layers:
        parts = []
        for z, drop in ((z, drop) for z, drop in zip(zones, drops) if z.IsOnLayer(ids[name])):
            fill = z.GetFilledPolysList(ids[name])
            found, on = _pieces(fill, _barrels(b, z.GetNetname(), ids[name])), _pads_at(b, z.GetNetname(), ids[name]) if drop else ()
            for i, d in enumerate(found):
                d["drop"] = drop and d["mm2"] < CRUMB_MM2 and not d["joined"] and not any(fill.Contains(at, i, r) for at, r in on)
            parts += [d for d in found if d["joined"] or d["drop"] or d["mm2"] >= speck]
        parts.sort(key=lambda d: (-d["mm2"], d["at"]))
        crumbs = [d for d in parts[1:] if d["drop"]]
        parts = parts[:1] + [d for d in parts[1:] if not d["drop"]]
        out[name] = {"pieces": len(parts), "mm2": round(sum(d["mm2"] for d in parts), 1), "parts": [d["mm2"] for d in parts],
                     "loose": [d for d in parts[1:] if not d["joined"]], "dropped": crumbs}
    return out


def _ground_verdict(p, before, after):
    """Ground counted by KiCad before and after the plan -> (one row per ground plane, the FAIL findings).  More pieces than
    before is a FAIL on a ground plane that gives nothing; on one that gives area a piece may be cut off where a via or a pad
    with a hole joins it to the ground, and every further piece that hangs on nothing is a FAIL.  The
    crumbs the fill drops (see ground) are no pieces: they are named in the row under "dropped".  Area of a supply on a
    ground plane that does not give is a FAIL."""
    rows, fail = [], []
    for layer in sorted(before):
        was, now, role = before[layer], after[layer], p["roles"].get(layer, "G")
        took = sorted({net for net, on, _ in p["areas"] if on == layer})
        rows.append({"layer": layer, "gives": role == "R", "pieces_before": was["pieces"], "pieces_after": now["pieces"],
                     "mm2_before": was["mm2"], "mm2_after": now["mm2"], "parts_after": now["parts"],
                     "loose_before": len(was["loose"]), "loose_after": len(now["loose"]), "loose": now["loose"], "dropped": now["dropped"]})
        if len(now["loose"]) > len(was["loose"]) if role == "R" else now["pieces"] > was["pieces"]:
            hang = "; ".join(f"{d['mm2']:.2f} mm2 at {d['at'][0]:.1f}, {d['at'][1]:.1f}" for d in now["loose"][:4])
            first = now["loose"][0] if now["loose"] else {}
            fail.append({"kind": "ground_cut", "layer": layer, "nets": took, "limit": was["pieces"], "value": now["pieces"],
                         "at": first.get("at"), "box": first.get("box"),
                         "text": f"ground on {layer} is in {now['pieces']} pieces ({', '.join(f'{a:.0f}' if a >= 10 else f'{a:.2f}' for a in now['parts'][:4])} mm2), {was['pieces']} before"
                                 + (f"; {len(now['loose'])} hang on no via ({hang}), {len(was['loose'])} before" if now["loose"] else "")})
        if took and role != "R" and now["mm2"] < was["mm2"]:
            fail.append({"kind": "ground_taken", "layer": layer, "nets": took, "limit": was["mm2"], "value": now["mm2"],
                         "text": f"{', '.join(took)} took {was['mm2'] - now['mm2']:.0f} of {was['mm2']:.0f} mm2 of the ground on {layer}, "
                                 "which [flow.autoroute] ground_gives does not name"})
    return rows, fail + _return_fails(p)


def _held(r):
    """What the plated holes of a return's own pads are counted for, in words."""
    return f", the {r['holes']} plated hole(s) of its pads counted as {r['held']:.1f} of the {r['whole']} barrels its current asks" if r["holes"] else ""


def _asked(r, said=False):
    """The barrels a return asks, in words: by its current (named where `said`, or where there is a second number), and where
    the measurement found them sharing it unevenly, by that."""
    more = r["need"] > r["by_current"]
    return f"{r['by_current']} barrels" + (" by its current" if said or more else "") + (f", {r['need']} as they measured to share it," if more else "")


def _overload(p, r):
    """The most a barrel of the return `r` measured above its limit, as a factor (1.0: none above); None where the return was
    not measured.  A barrel above its limit counts for the return whose barrels or pads it stands nearest to."""
    m = (p.get("measured") or {}).get(_return_name(r))
    if not m or "via_limit" not in m:
        return None
    rs = _return_groups(p)[_return_name(r)]
    far = lambda q, x, y: min(math.hypot(x - a, y - b) for a, b in [q["at"]] + q["barrels"])      # noqa: E731
    mine = [i / limit for x, y, i, limit in m.get("above") or [] if min(rs, key=lambda q: (far(q, x, y), q["part"])) is r]
    return max([1.0] + mine)


def _return_short(p, r):
    """Whether the return `r` fails on its barrels: fewer stand than its current asks, or fewer than a measurement asked on
    top while its barrels still measure above their limit (or were not measured)."""
    return r["vias"] < r["by_current"] or r["short"] and (_overload(p, r) or 2.0) > 1.0


def _return_fails(p):
    """A FAIL finding for every return whose barrels did not all find room beside its pads (see _return_short)."""
    return [{"kind": "return_short", "layer": r["layer"], "nets": [r["net"]], "limit": r["need"], "value": r["vias"], "at": r["at"],
             "text": f"{r['amps']:g} A return through the pads of {r['part']} on {r['net']}"
                     + (f" ({r['peak_a']:g} A for {r['peak_s']:g} s)" if r["peak_a"] > r["amps"] else "")
                     + f": {_asked(r, True)} to the planes are asked beside them on {r['layer']}, {r['vias']} find room"}
            for r in p.get("returns") or [] if _return_short(p, r)]


STEP_MM = 0.25                                            # a pair's way is looked at every so far


def under_pairs(board, cons, roles):
    """FAIL findings for every pair, laid or planned, that has copper of a heavy supply under it on the plane next to its
    layer (on both, where two planes are as near): measured on the fill of `board`, in mm of the pair's way."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    ids = list(b.GetEnabledLayers().CuStack())
    planes = [k for k, i in enumerate(ids) if roles.get(b.GetLayerName(i)) in ("G", "R", "P")]
    ways = _ways(b, set(_pairs(b, cons)))
    rails = heavy(cons)
    if not ways or not planes or not rails:
        return []
    fills = {}
    for z in b.Zones():
        if z.GetNetname() in rails and not z.GetIsRuleArea():
            for k in (k for k in planes if z.IsOnLayer(ids[k])):
                fills.setdefault(k, []).append((z.GetNetname(), pcbnew.SHAPE_POLY_SET(z.GetFilledPolysList(ids[k]))))
    found = {}
    for net, layer, a, c, _w in ways:
        at = ids.index(layer)
        near = min(abs(k - at) for k in planes)
        refs = [k for k in planes if abs(k - at) == near]
        n = max(1, round(math.hypot(c[0] - a[0], c[1] - a[1]) / STEP_MM))
        d = found.setdefault(net, {"under": 0.0, "of": 0.0, "layers": set(), "nets": set(), "at": None})
        for i in range(n):
            x, y = (a[0] + (c[0] - a[0]) * (i + 0.5) / n, a[1] + (c[1] - a[1]) * (i + 0.5) / n)
            pt = pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
            over = [[s for s, poly in fills.get(k, []) if poly.Contains(pt)] for k in refs]
            d["of"] += math.hypot(c[0] - a[0], c[1] - a[1]) / n
            if all(over):
                d["under"] += math.hypot(c[0] - a[0], c[1] - a[1]) / n
                d["layers"] |= {b.GetLayerName(ids[k]) for k in refs}
                d["nets"] |= {s for o in over for s in o}
                d["at"] = d["at"] or (round(x, 2), round(y, 2))
    return [{"kind": "supply_under_pair", "layer": ",".join(sorted(d["layers"])), "nets": sorted(d["nets"]), "limit": 0.0, "value": round(d["under"], 2),
             "at": d["at"], "text": f"pair net {net} has {', '.join(sorted(d['nets']))} under it on {', '.join(sorted(d['layers']))} for "
                                    f"{d['under']:.1f} of {d['of']:.1f} mm, first at {d['at'][0]}, {d['at'][1]}"}
            for net, d in sorted(found.items()) if d["under"] > 0]


def tightest(m):
    """The set of loads of one measured supply that its copper carries least of; None when no set was measured."""
    return min(m["sets"], key=lambda d: (d["carried"] / d["amps"] if d["amps"] else 1.0, -d["amps"]), default=None)


def _verdict(m):
    if m is None:
        return "NOT MEASURED (planned only)"
    t, why = tightest(m), m["why"].replace("_", " ")
    cut = (f": {'+'.join(t['loads'])} {t['amps']:.1f} A needs {t['need_mm']:.1f} mm for {m.get('rule_c', 0):g} K, {'at least ' if t.get('more') else ''}"
           f"{t['reached_mm']:.1f} mm measured ({'at most ' if t.get('more') else ''}{t['rise_c']:.1f} K) at {t['at']} on {t['layer']}" + (f" with {t['cut_vias']:.0f} vias in the cut" if t["cut_vias"] else "")) if t else ""
    vias = f", via {m['via_max']:.2f} of {m['via_limit']:.2f} A" + (f", {m['via_over']:.0f} above the limit" if m["via_over"] else "") if m.get("via_limit") else ""
    return ("met" if m["met"] else f"NOT MET ({why})") + cut + vias


def verdicts(p):
    """{supply: what its copper measured, in words with the numbers}; "met" only where the measurement says so."""
    return {net: _verdict(m) for net, m in sorted((p.get("measured") or {}).items())}


def report(p):
    """One line per supply and per branch, for a log.  "met" comes from the measurement of the laid copper (judge), never from
    the plan's own figures."""
    lines = []
    for net, d in sorted(p["nets"].items(), key=lambda kv: -kv[1]["amps"]):
        lines.append(f"supply {net}: {d['amps']:.1f} A, plan carries {d['carried']:.1f} A, drop {d['drop_mv']:.1f} mV, densest place {d['dense']:.2f} of the "
                     f"rule, via {d['via_max']:.2f} of {d['via_limit']:.2f} A, {d['vias']} vias, {d['mm2']:.0f} mm2"
                     + (f", peak {d['peak_a']:.1f} A for {d['peak_s']:g} s" if d.get("peak_a") else "") + (", plan SHORT" if d["short"] else "")
                     + (f", {d['via_over']} vias above their limit" if d["via_over"] else ""))
        lines.append(f"  measured on the copper: {_verdict((p.get('measured') or {}).get(net))}")
        for e in (e for e in p["edges"] if e["net"] == net):
            lines.append(f"  {e['from']} -> {e['to']}: {e['amps']:.1f} A needs {e['need']:.1f} mm for {d['rise_c']:g} K, plan reaches {e['got']:.1f} mm ({e['rise']:.1f} K) on {e['layers']}"
                         + (f" of the {e['asked']:.1f} mm the measurement asks" if e.get("asked", 0) > e["need"] + 0.01 else "") + (" SHORT" if e["short"] else ""))
    lines += reasons(p)
    for g in p.get("ground_measured") or []:
        lines.append(f"ground {g['layer']}{' (gives area)' if g['gives'] else ''}: {g['pieces_before']} piece(s) {g['mm2_before']:.0f} mm2 before, "
                     f"{g['pieces_after']} piece(s) {g['mm2_after']:.0f} mm2 after"
                     + (f" ({g['pieces_after'] - 1 - g['loose_after']} cut off and held by a via or a pad, {g['loose_after']} hanging on nothing)"
                        if g["pieces_after"] > 1 else "") + ", as KiCad fills it"
                     + (f"; {len(g['dropped'])} loose piece(s) under {CRUMB_MM2:g} mm2 dropped by the fill ("
                        + ", ".join(f"{d['mm2']:.2f} mm2 at {d['at'][0]:.1f}, {d['at'][1]:.1f}" for d in g["dropped"][:4])
                        + (" ..." if len(g["dropped"]) > 4 else "") + ")" if g.get("dropped") else ""))
    lines += [f"FAIL {f['kind'].replace('_', ' ')}: {f['text']}" for f in p.get("fail") or []]
    for r in p.get("returns") or []:
        lines.append(f"return {r['part']}: {r['amps']:g} A to {r['net']}" + (f", peak {r['peak_a']:g} A for {r['peak_s']:g} s" if r["peak_a"] > r["amps"] else "")
                     + (_held(r) + (f", {_asked(r)} asked beside its pads on {r['layer']}, {r['vias']} stand" if r["need"] else ", no barrel asked beside them")
                        + (" SHORT" if _return_short(p, r) else "") if r["why"] == "-" else ", no pad there"))
    for name, rs in sorted(_return_groups(p).items()):
        if p.get("measured") is not None and name not in p["measured"]:
            lines.append(f"returns to {rs[0]['net']}: NOT CHECKED ({', '.join(sorted(r['part'] for r in rs))}): their barrels and copper were not measured")
    for net in sorted(set(p.get("measured") or {}) - set(p["nets"])):
        ground, turned, secs = net.partition(RETURN)
        out, secs = secs.startswith(OUTLET), secs.removeprefix(OUTLET)
        lines += [f"returns to {ground}{', where they leave the board' if out else ''}{' with a peak of ' + secs[:-1] + ' s' if secs else ''}:" if turned else f"supply {net}: nothing planned",
                  f"  measured on the copper: {_verdict(p['measured'][net])}"]
        if turned and not p["measured"][net]["met"] and not p["measured"][net].get("via_limit"):
            lines.append(f"  no barrel of these returns ends on a plane of {ground}: no plane layer holds this ground where they stand")
    lines += [f"open return {net}: {text}" for net, text in p.get("open_returns") or []]
    lines += [f"current {net}: {text}" for net, text in p.get("currents") or []]
    lines += [f"WARN {net}: {text}" for net, text in p.get("doubts") or []]
    lines += [f"missing {net}: {text}" for net, text in p["missing"]]
    if p.get("walled"):
        lines.append(f"WARN {len(p['walled'])} small pad(s) have no way out of the supplies' copper: "
                     + ", ".join(f"{part} {net} at {x:.1f}, {y:.1f}" for part, net, x, y in p["walled"][:12]) + (" ..." if len(p["walled"]) > 12 else ""))
    lines += [f"move {m['ref']} by {m['dx']:.1f}, {m['dy']:.1f} mm ({m['why'].replace('_', ' ')}, {m['net']})" for m in p["moves"]]
    lines += [f"held {m['ref']}: may not move ({m['why'].replace('_', ' ')}, {m['net']}), " + (f"{math.hypot(m['dx'], m['dy']):.1f} mm too far from {m['toward']}"
              if m["toward"] != "-" else f"{m['limit']:.1f} mm of width stay lacking") for m in p.get("held") or []]
    lines += [f"last resort {r['kind']} for {r['net']} {r['from']} -> {r['to']}: {r['text']}" for r in p["last_resort"]]
    return lines


def lay(board, p, out, clearance=0.2, cons=None):
    """Write `board` with the plan on it as filled areas and vias.  Areas of the plan come before every other area.  With the
    constraints, the copper KiCad filled is measured afterwards (judge): only that says which supplies are met; and the ground
    of every ground plane is counted before and after, and every pair looked under: p["ground_measured"], p["fail"]."""
    judged = sorted(n for n, r in p.get("roles", {}).items() if r in ("G", "R"))
    before = ground(board, judged, clearance) if cons is not None else None
    done = _put(board, p, out, clearance)
    if cons is not None:
        judge(out, cons, os.path.dirname(os.path.abspath(out)), p)
        p["ground_measured"], p["fail"] = _ground_verdict(p, before, ground(out, judged, clearance))
        p["fail"] += under_pairs(out, cons, p["roles"])
    return done


def _within(ring, x, y):
    """Whether (x, y) lies inside the ring [(x, y), ..]."""
    odd = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            odd = not odd
    return odd


def ranks(areas):
    """The order in which KiCad has to fill the planned areas, one number each.  An area is written as its outer ring only,
    so one that stands in the hole of another supply's area lies under that ring: it comes later in the order (a higher
    priority), or both would lose the copper where they overlap.  No two areas share a number: two of one supply that
    touch at a corner are then no "zones intersect" of the KiCad check."""
    boxes = [(min(x for x, _ in pts), min(y for _, y in pts), max(x for x, _ in pts), max(y for _, y in pts)) for _, _, pts in areas]

    def depth(i):
        layer, (x, y), box = areas[i][1], areas[i][2][0], boxes[i]
        around = (k for k, (_, other, _) in enumerate(areas) if k != i and other == layer and
                  boxes[k][0] <= box[0] and boxes[k][1] <= box[1] and boxes[k][2] >= box[2] and boxes[k][3] >= box[3])
        return sum(_within(areas[k][2], x, y) for k in around)
    order = sorted(range(len(areas)), key=lambda i: (depth(i), i))
    return {i: n for n, i in enumerate(order)}


def final(board, cons, work, p, clearance=0.2):
    """The verdict on a board that is routed to the end with the plan `p` on it: every supply measured on the copper as it
    is now, the ground counted with and without the plan's copper, every pair looked under.  -> p, with "measured", "met",
    "ground_measured" and "fail" of this board."""
    judged = sorted(n for n, r in p["roles"].items() if r in ("G", "R"))
    p["routed"] = True                                    # a return reaches a plane only where this board has ground
    judge(board, cons, work, p)
    p["ground_measured"], p["fail"] = _ground_verdict(p, ground(board, judged, clearance, without=p), ground(board, judged, clearance))
    p["fail"] += under_pairs(board, cons, p["roles"])
    return p


def _put(board, p, out, clearance=0.2):
    """`board` with the areas and vias of the plan, filled by KiCad, written to `out`."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    names = {w: n for n, w in net_words(b.GetNetsByName().keys()).items()}
    ds = b.GetDesignSettings()
    dc = ds.m_NetSettings.GetDefaultNetclass()
    vd, vh = max(dc.GetViaDiameter(), ds.m_ViasMinSize), max(dc.GetViaDrill(), ds.m_MinThroughDrill)
    top = max([z.GetAssignedPriority() for z in b.Zones()] or [0]) + 1
    rank = ranks(p["areas"])
    for i, (net, layer, pts) in enumerate(p["areas"]):
        z = pcbnew.ZONE(b)
        z.SetLayer(b.GetLayerID(layer))
        z.SetNet(b.FindNet(names[net]))
        z.SetAssignedPriority(top + rank[i])
        z.SetLocalClearance(pcbnew.FromMM(clearance))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        z.SetMinThickness(pcbnew.FromMM(0.2))
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
        o = z.Outline()
        o.NewOutline()
        for x, y in pts:
            o.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        b.Add(z)
    for net, x, y in p["vias"]:
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
        v.SetWidth(vd)
        v.SetDrill(vh)
        v.SetNet(b.FindNet(names[net]))
        b.Add(v)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    pcbnew.SaveBoard(out, b)
    return {"areas": len(p["areas"]), "vias": len(p["vias"])}


ROUNDS = 6                                                # plans after the first, at most
LOST = 1.03                                               # a width that measured short is asked for with this much on top
WIDEST = 3.0                                              # and never for more than this many times the need


def _ask_rows(asks):
    wider, tight, back = ((asks or {}).get(k) or {} for k in ("wider", "tight", "back"))
    return ([f"WIDER {n} {part} {f:.4f}" for (n, part), f in sorted(wider.items())] + [f"TIGHT {n} {f:.4f}" for n, f in sorted(tight.items())]
            + [f"TIGHT {n}{RETURN} {part} {f:.4f}" for (n, part), f in sorted(back.items())])


def asks(p):
    """What the measurement of the laid plan `p` asks of the next plan, on top of what `p` was asked:
    {"wider": {(net, part): factor}, "tight": {net: factor}, and where a return is asked more, "back": {(ground, part): factor}}.  wider: the branch that ends at
    `part` has to reach its need times the factor, because the fill kept only so much of what the plan reached; tight: the vias
    of the supply are counted for a limit that many times lower, because the barrels measured share the current worse than
    planned; back: the same for the return of one part, counted from the barrels that stand for it and the holes of its pads
    (a return is asked in whole barrels, so each ask is at least one more) and never above WIDEST times what its current asks.  A load that measures
    short alone while other loads hang behind it has no branch of its own: the branch that ends at it is asked."""
    wider, tight, back = dict(p["asks"]["wider"]), dict(p["asks"]["tight"]), dict(p["asks"].get("back") or {})
    for r in (r for rs in _return_groups(p).values() for r in rs):
        over, key = _overload(p, r) or 1.0, (r["net"], r["part"])
        if over > 1.0 and r["vias"] >= r["by_current"]:               # fewer than its current asks stand: asking more gains nothing
            back[key] = round(min(WIDEST, max(back.get(key, 1.0), (r["vias"] + r["held"]) / r["whole"]) * over * LOST), 4)
    ends = {(e["net"],) + tuple(sorted(loads)): e for e, loads in _behind(p)}
    into = {(e["net"], e["to"]): e for e, _ in _behind(p)}
    for net, m in (p.get("measured") or {}).items():
        if m.get("via_over") and m.get("via_limit") and RETURN not in net:
            tight[net] = round(tight.get(net, 1.0) * m["via_max"] / m["via_limit"] * LOST, 4)
        for s in (s for s in m["sets"] if s["reached_mm"] < s["need_mm"]):
            e, had = ends.get((net,) + tuple(sorted(s["loads"]))), None
            if e:
                had = e["got"]
            elif len(s["loads"]) == 1:
                e, had = into.get((net, s["loads"][0])), s["need_mm"]
            if e and had:                                 # a branch the plan itself could not lay lost nothing: asking more changes nothing
                lost = had / max(s["reached_mm"], had / WIDEST)
                wider[(net, e["to"])] = round(min(WIDEST, max(wider.get((net, e["to"]), 1.0), lost * LOST)), 4)
    return {"wider": wider, "tight": tight, **({"back": back} if back else {})}


def lack(p):
    """How far the laid plan is from met, by the measurement alone: (supplies not met, the sum of what their narrowest set and
    their most loaded via lack, as shares).  Smaller is better."""
    total = 0.0
    for m in (p.get("measured") or {}).values():
        total += max([0.0] + [1.0 - s["reached_mm"] / s["need_mm"] for s in m["sets"] if s["need_mm"] > 0])
        total += max(0.0, m["via_max"] / m["via_limit"] - 1.0) if m.get("via_limit") else 0.0
    return len(p.get("measured") or {}) - len(p["met"]), round(total, 4)


def _changed(p, q):
    """The supplies whose areas or vias differ between two plans."""
    def shape(x, net):                                    # noqa: E306
        return sorted(a for a in x["areas"] if a[0] == net), sorted(v for v in x["vias"] if v[0] == net)
    back = {n: rs[0]["net"] for x in (p, q) for n, rs in _return_groups(x).items()}
    return sorted([n for n in set(p["nets"]) | set(q["nets"]) if shape(p, n) != shape(q, n)]
                  + [n for n, ground in back.items() if shape(p, ground) != shape(q, ground)])


def _again(p, n, txt, board, cons, work, out, log, clearance, opts):
    """One more plan from what the measurement of `p` asks.  -> that plan, laid on `out` and measured where its copper differs,
    when it lacks less than `p`; None when nothing is left to ask or it gains nothing."""
    want = asks(p)
    if want in (p["asks"], p.get("refused")):
        return None
    q = plan(txt, board, cons, work, log, asks=want, **opts)
    changed = _changed(p, q) if q else []
    if not changed:
        p["refused"] = want
        return None
    trial = os.path.join(work, f"supplies-{n}.kicad_pcb")
    _put(board, q, trial, clearance)
    q["measured"] = dict(p["measured"])
    judge(trial, cons, work, q, nets=changed)
    if log:
        log(f"supplies, plan {n + 1}: {', '.join(changed)} measured again, {lack(q)[0]} not met (before {lack(p)[0]})")
    if lack(q) >= lack(p):
        p["refused"] = want
        return None
    shutil.copyfile(trial, out)
    return q


def fit(txt, board, cons, work, out, log=None, clearance=0.2, **opts):
    """The heavy supplies of `board` planned, laid on `out` and measured; what measures short is planned again with what it
    lacks, for as many rounds as the measured lack still gets smaller (at most ROUNDS).  In a round only the supplies whose
    copper changed are measured; everything is measured once on the copper that stays.  -> the plan that is on `out`, with
    "measured", "met", "ground_measured", "fail" and "plans" (how many were laid); None when there is nothing to plan."""
    p = plan(txt, board, cons, work, log, **opts)
    if p is None:
        return None
    judged = sorted(n for n, r in p["roles"].items() if r in ("G", "R"))
    before = ground(board, judged, clearance)
    _put(board, p, out, clearance)
    judge(out, cons, work, p)
    whole, plans = True, 1                                # whole: every supply was measured on the copper as it is on `out`
    for n in range(1, ROUNDS + 1):
        q = _again(p, n, txt, board, cons, work, out, log, clearance, opts)
        if q is not None:
            p, whole, plans = q, False, plans + 1
        elif whole:
            break
        else:
            judge(out, cons, work, p)
            whole = True
    if not whole:
        judge(out, cons, work, p)
    p["plans"] = plans
    p["ground_measured"], p["fail"] = _ground_verdict(p, before, ground(out, judged, clearance))
    p["fail"] += under_pairs(out, cons, p["roles"])
    write_moves(p, os.path.join(work, "supplymoves.txt"))            # of the plan that stays, not of the last one tried
    for line in reasons(p) if log else ():
        log("supplies, " + line)
    return p
