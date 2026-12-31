"""The DESIGN REVIEW gate — the checks an outside reviewer runs that DRC,
ERC, lint and the sourcing gate all miss.

Every rule here is a failure class that reached an external review of a
finished, DRC-clean, fully packaged board (utv-comms V1.4, 2026-09-03) without
any tool objecting. The reviewer found nine issues; the tools had found none,
because each tool checked the board against ITSELF (schematic vs copper,
netclass vs track) and none checked it against the SPEC, the DATASHEET or the
ENVIRONMENT. This module does that:

  UNROUTED / UNROUTED_SUMMARY / STALE_FILL  an open connection (FAIL each; the total row is UNROUTED_SUMMARY; pcbnew after a fresh fill, cross-checked with kicad-cli) / zone fills
                         in the saved file that no longer match the copper (opengate.py)
  NET_STRAIGHT_COPPER    a spec-protected net has a component on it
  PAIR_SKEW / PAIR_LAYER_MISMATCH / PAIR_VIA_MISMATCH
                         diff pair P and N routed differently
  PAIR_GEOMETRY / PAIR_IMPEDANCE_UNREACHABLE / PAIR_IMPEDANCE_OFF
  PAIR_NARROWED          (with --baseline) update-laid pair tracks narrower than the same pair on the baseline board; FAIL
                         pair width/gap/impedance per layer from the stackup (zgeom);
                         FAIL when unreachable or the routed copper is off target
  RF_IMPEDANCE_OFF       RF copper graded on the LAYER it is actually on
  RF_VIA_COUNT           layer transitions on an RF net
  FOOTPRINT_PACKAGE_MISMATCH / PIN_COUNT_MISMATCH
                         distributor says PowerDI5060-8, board says SOIC-8
  PINMAP_ROLE_MISMATCH / PINMAP_PIN_ABSENT / PINMAP_UNVERIFIED
                         spec pinmap vs the KiCad official symbol for the MPN
  TEMP_RATING            part rated narrower than the product environment
  MODEL_MISSING          electrical footprint without a 3D model
  MODEL_FILE_MISSING     3D model path that resolves to no file
  MODEL_OUTSIDE_LIB      3D model file outside the project's lib/3dmodels (a project that has one)
  MODEL_STANDIN          model file named as a stand-in / placeholder
  SPEC_SIZE_MISMATCH / SPEC_LAYER_MISMATCH / SPEC_COMPONENT_MISMATCH /
  SPEC_FOOTPRINT_MISMATCH
                         the spec JSON and the copper have drifted apart
  HOLDUP_SHORT           bulk capacitance cannot deliver the stated ride-through
  TVS_MARGIN             clamp voltage vs the downstream device rating
  SUPPLY_RANGE / SOURCE_OVERLOAD / CONTACT_CURRENT / FUSE_SIZING / PIN_STRAP / CAP_VOLTAGE_MARGIN   datasheet facts vs the spec netlist (elec.py)
  ENV_UNDEFINED          nobody answered the environment questions
  PAD_TWIN_UNNETTED      one of two same-numbered pads was left off its net
  VIA_TYPE               blind/buried/micro via on a through-via-only fab
                         profile ([fab] blind_vias/buried_vias/microvias)
  FAB_PROFILE_ERROR / FAB_PROFILE (info) / FAB_MIN_TRACK / FAB_MIN_DRILL / FAB_MIN_ANNULAR / FAB_MIN_VIA
                         copper geometry (track/arc width, via/PTH drill,
                         annular ring, via diameter) under what the quoted
                         fab process can build ([fab] min_track_mm etc.) —
                         DRC and lint only ever check the board's OWN
                         design-rule minimum, not the fab's real floor
  POWER_WIDTH / POWER_VIAS / POWER_CURRENT_UNKNOWN
                         rail copper vs the current it carries (power.py): track
                         narrower than IPC-2221 needs (FAIL), too few vias (FAIL),
                         a rail with no current figure (WARN)
  FAB_DESIGN_RULE_BELOW_PROFILE
                         the board's own design-settings minimums are
                         looser than the [fab] profile — the gap that let a
                         repair pass draw a 0.09 mm GND stub DRC never saw
  CN_ABSENT / CN_NONE / CN_LOW   [sourcing] china = true: LCSC/JLCPCB stock
                         per part — what a Shenzhen assembly line actually pulls
  MPN_MISSING / DATASHEET_MISSING / PINMAP_MISSING / PINMAP_EVIDENCE_WEAK
                         a part without a part number, without its datasheet
                         on disk, or with a pinmap the cited page does not
                         back (partdocs.py) — FAIL by default ([docs] strict)

  NET_SINGLE_PAD / SPEC_NET_SPLIT / SPEC_PIN_UNRESOLVED
                         the spec's nets against the copper, pad by pad — a
                         one-pad net has no ratsnest edge, so DRC reports
                         "0 unconnected" for a pin that was never wired
  KEEPOUT_COMPONENT      a part inside a [[keepout]] region (under a
                         mezzanine module, in an antenna corner) on the
                         forbidden side or above the height limit
  LOCK_MOVED / LOCK_MISSING
  PIN_RELEASED (WARN) / PIN_CONFLICT (FAIL)  a pinned part the placement step moved to resolve a collision with a higher-precedence
                     pin (`<board>.pins.json`, pins.py); make it permanent by updating the lock
                         a footprint the enclosure fixes ([lock.at] — bolt
                         pattern, panel connectors) is not where it must be
  POLICY_NOT_AEC / POLICY_DIELECTRIC / POLICY_PASSIVE_SIZE
                         [policy] part-selection rules: automotive grade,
                         allowed MLCC dielectrics, largest default chip size
  HOLE_TO_HOLE           edge-to-edge spacing of two drilled holes (vias, PTH,
                         NPTH) under the fab's minimum (holes.py)
  SWLOOP / SWLOOP_LARGE  switching regulator hot loop (input cap - IC - GND) and
                         switch-node extent; WARN past 3 x IC diagonal, FAIL past
                         [placement] hot_loop_max_mm / sw_node_max_mm (swloop.py)
  REF_PLANE_GAP          controlled net (diff pair, RF, [review] return_path_nets)
                         with no filled plane under a run longer than
                         [review] plane_gap_mm; WARN, FAIL with [review] return_path = "fail" (returnpath.py)
  RETURN_VIA_MISSING     layer change between layers with different reference
                         planes, no return via within [review] return_via_mm; WARN
  EDGE_TRACE             controlled track within [review] edge_trace_mm of the outline; WARN

Pure logic runs on a `facts` dict so it is testable without pcbnew;
`facts_from_board()` at the bottom is the only pcbnew consumer. Findings are
{"level": FAIL|WARN|INFO, "code", "msg", "refs"} — FAIL is a stop-ship, the
same contract as preflight and lint.
"""
import glob
import math
from collections import defaultdict
import os
import re

from . import bomopt as BO
from . import modelpaths as MP
from . import constraints as C
from . import dealbreaker as DB
from . import graph as G
from . import si as SI
from . import stackup as ST
from . import holes as HO
from . import swloop as SW
from . import returnpath as RP
from .comprehend import parse_value

__all__ = ["run", "summarize", "facts_from_board", "package_key",
           "packages_agree", "lib_index", "lib_pins", "pin_role",
           "check_via_types", "check_fab_capability", "check_spec_nets",
           "check_keepouts", "check_locks", "check_sheet", "check_title_block", "check_policy", "check_bom",
           "lock_toml",
           "board_backend"]

FAIL, WARN, INFO = "FAIL", "WARN", "INFO"


def _f(level, code, msg, refs=()):
    return {"level": level, "code": code, "msg": msg, "refs": sorted(set(refs))}


_MECH_FOOTPRINT = re.compile(r"MountingHole|Fiducial|TestPoint|Logo", re.I)
_MECH_REF = re.compile(r"^(MH|MK|H|FID|TP)\d", re.I)


def is_mechanical(ref, footprint, pads):
    """True for a footprint every part-level check (models, sourcing,
    package/pin-count, temperature) should exempt as mechanical — a screw,
    fiducial, test point or logo, never a component.

    `not any(pads.values())` (no pad on any net) is the base rule, but a
    mounting hole's pad is routinely tied to GND for chassis bonding
    (MH1-4/MK1-4 on utv-comms V1.5) — that tie doesn't make it an
    electrical part. So a footprint is ALSO mechanical when its footprint
    name or reference matches the common KiCad conventions for one, even
    with a net on its pad."""
    if not any(pads.values()):
        return True
    return bool(_MECH_FOOTPRINT.search(footprint or "")
               or _MECH_REF.match(ref or ""))


# ==========================================================================
# 1. Net rules from the spec/constraints
# ==========================================================================
def check_net_rules(facts, cons):
    """[nets."PTT_THRU"] straight_copper = ["J1A:1", "J2A:1"] — the net may
    touch ONLY those pads. Anything else on it is a component in a path the
    spec says must survive the board being dead. `straight_copper` resolves
    through rules.resolve, so a `[[rule]]` selector sets it too."""
    from . import rules as RU
    out = []
    try:
        rs = RU.load(cons)
    except RU.RuleError:
        return out          # reported once, by check_rule_selectors
    legacy_nets = set((cons or {}).get("nets", {}))
    for net in sorted(set(facts["net_pads"]) | legacy_nets):
        allowed_list, prov = rs.resolve({"net": net}, "straight_copper")
        if allowed_list is None:
            continue
        pads = facts["net_pads"].get(net)
        if pads is None:
            out.append(_f(WARN, "NET_RULE_UNKNOWN_NET",
                          f"{net}: straight_copper rule but no such net on the board"))
            continue
        allowed = {tuple(a.split(":", 1)) if ":" in a else (a, None)
                   for a in allowed_list}
        allowed_refs = {a[0] for a in allowed}
        bad = [(r, p) for r, p in pads
               if (r, p) not in allowed and (r, None) not in allowed]
        if bad:
            out.append(_f(FAIL, "NET_STRAIGHT_COPPER",
                          f"{net} must be straight copper between "
                          f"{', '.join(sorted(allowed_refs))} but also lands on "
                          f"{', '.join(f'{r}.{p}' for r, p in sorted(bad))} — "
                          f"a component in the fail-safe path",
                          refs=[r for r, _ in bad]))
        elif len(pads) < len(allowed):
            out.append(_f(FAIL, "NET_STRAIGHT_COPPER",
                          f"{net}: not all required pads are on the net "
                          f"({len(pads)} of {len(allowed)})"))
    return out


def check_rule_selectors(facts, cons):
    """[[rule]] validation: unknown keys / bad regex / bad values FAIL (RULE_*); a net or ref
    selector that matches nothing on this board WARNs (RULE_MATCHES_NOTHING)."""
    from . import rules as RU
    try:
        rs = RU.load(cons)
    except RU.RuleError as e:
        return [_f(FAIL, e.code, str(e))]
    return [_f(WARN, "RULE_MATCHES_NOTHING", msg)
            for _r, msg in RU.check_matches(rs, nets=list(facts["net_pads"]), refs=list(facts["parts"]))]


# ==========================================================================
# 2. Differential pairs — P and N must be the same route
# ==========================================================================
_HS_FAMILIES = {"ETH", "USB", "PCIE", "HDMI", "MIPI", "LVDS", "CSI", "DSI",
                "SATA", "SDI", "TMDS", "CLK", "DP", "SGMII", "RGMII", "MDI"}


def _real_layers(track, min_mm=2.0):
    return {l for l, mm in track.get("layers", {}).items() if mm >= min_mm}


def _net_ps_per_mm(facts, net):
    """Delay (ps/mm) of a net from the layers its copper is on, length-weighted; None when unknown."""
    from . import impedance as IM
    tr = (facts.get("net_tracks") or {}).get(net)
    stackup = facts.get("stackup") or []
    if not tr or not stackup:
        return None
    layers = {l: mm for l, mm in tr.get("layers", {}).items() if mm > 0}
    return IM.route_delay_ps_per_mm(stackup, set(facts.get("plane_layers", [])), layers)


def _ps_note(facts, master, skew_mm, limit_mm):
    """' [X ps / limit Y ps]' next to an mm pair finding, or '' when the net's delay is unknown."""
    pp = _net_ps_per_mm(facts, master)
    if not pp:
        return ""
    return f" [{skew_mm * pp:.1f} ps / limit {limit_mm * pp:.1f} ps]"


def pin_escape_blocked(board, cons=None):
    """PHASE3I F6: the "REF.pad" set of every fine-pitch pad whose escape lane is blocked on `board` (preroute's
    PIN_ESCAPE_BLOCKED check). The lock writers compare it before and after a lock."""
    from . import preroute, routediag
    out = set()
    for f in preroute.pin_escape_blocked(routediag.load(board), skip_escaped=True):     # k11: a routed pad has escaped
        if f.get("code") == "PIN_ESCAPE_BLOCKED":
            out |= set(f.get("pins") or [])
    return out


def pair_gated(cons, master):
    """A pair is gated (stop-ship on skew/asymmetry) when its master is in a [pairs.*] family or a high-speed family."""
    fams = tuple((cons or {}).get("pairs", {}))
    fam = re.sub(r"\d+$", "", master.upper().split("_")[0])      # USB3_..., PCIE2_... gate as USB, PCIE
    return master.startswith(fams) or fam in _HS_FAMILIES


TAP_STUB_INFO_MM = 10.0


def _limit_challenge(r, unit, facts, cons):
    """w110: a PAIR_SKEW FAIL is challenged against the sourced hard limit of its interface (limits registry): inside it = WARN with
    the citation, over it = FAIL with the citation.  None = no sourced limit (or the project set its own maximum): FAIL as before."""
    if unit != "mm":
        return None
    from . import limits as LM, netclass as NC
    try:
        explicit = C.skew_max_source(cons or {}, r["p"], 1.0)[1] != C.skew_limit_source(cons or {}, r["p"], 1.0)[1]
    except ValueError:
        explicit = False
    bp = facts.get("board_path") or facts.get("board")
    log_dir = facts.get("log_dir") or (os.path.dirname(os.path.abspath(bp)) if isinstance(bp, str) and bp else None)   # log_dir: an input board's folder (a previous delivery) is never written
    return LM.regrade("pair_skew", NC.pair_kind(r["p"]), f"{r['p']}/{r['n']}", float(r["skew"]), float(r["limit"]), unit,
                      r.get("target") or r["limit"], explicit, cons, log_dir, f"intra-pair skew of {r['p']}/{r['n']}")


def _stackup_er(path):
    """mean dielectric epsilon_r of the board's stackup, or None when it has none."""
    try:
        ers = [r["epsilon_r"] for r in parse_stackup_text(open(path, errors="replace").read()) if r["type"] != "copper"]
    except OSError:
        ers = []
    return sum(ers) / len(ers) if ers else None


def _via_stub_finding(vs, p, er, cons):
    """PAIR_VIA_STUB graded by physics: WARN only when the stub's quarter-wave resonance is below 5 x Nyquist of the pair's interface
    (unknown rate: WARN); INFO with the numbers otherwise."""
    from . import netclass as NC, pairaudit as PA_, budget as BG
    fam = BG.family_of((cons or {}).get("pairs"), p)
    rate = ((cons or {}).get("pairs", {}).get(fam, {}) if fam else {}).get("bit_rate_mbps") or NC.PAIR_RATE_MBPS.get(NC.pair_kind(p))
    er_note = "" if er else " (er 4.0 assumed: no stackup er)"
    f_res, lim = PA_.stub_resonance(vs["stub_mm"], er or 4.0, rate)
    tail = " (the pair never changes layer there: remove the via)" if vs["dead"] else ""
    base = f"{vs['net']}: via at ({vs['x']:.3f}, {vs['y']:.3f}) used on {'/'.join(vs['used'])} only: {vs['stub_mm']:.2f} mm barrel stub"
    if lim is None:
        return _f(WARN, "PAIR_VIA_STUB", f"{base}; interface rate unknown, stub not graded{er_note}{tail}")
    nums = f"; stub {vs['stub_mm']:.2f} mm resonates at {f_res:.1f} GHz, limit 5 x Nyquist = {lim:.2f} GHz ({rate:g} Mb/s){er_note}"
    return _f(WARN if f_res < lim else INFO, "PAIR_VIA_STUB", base + nums + tail)


def _pairs_from_audit(facts, cons):
    """PAIR_* findings from the routing audit (qualaudit / pairaudit) when the board file is readable, else None."""
    path = facts.get("board_path") or facts.get("board")
    if not isinstance(path, str) or not os.path.isfile(path):
        return None
    from . import routediag as RD, netclass as NC, qualaudit as QA, routeconn as RC
    try:
        B = RD.load(path)
        cls = NC.classify(B, cons or {})
        try:
            opn = set(RC.open_by_net(path))
        except Exception:
            opn = set(RC.text_open(B))
        rows = QA.pair_rows(B, cls, cons or {}, opn)
    except Exception as e:                                  # noqa: BLE001 - D71cx: no fallback to own length math when the file is there
        return [_f(FAIL, "PAIR_UNMEASURED", f"pair audit failed ({type(e).__name__}: {str(e)[:100]}): no pair was measured")]
    gated = lambda m: pair_gated(cons, m)
    out = []
    from . import pairaudit as PA_
    st_er = _stackup_er(path)
    for r in rows:
        if r["status"] == "unknown" and gated(r["p"]):      # D71cx: an unmeasured pair or a leg that misses KiCad's total cannot pass
            out.append(_f(FAIL, r.get("code") or "PAIR_UNMEASURED", f"{r['p']}/{r['n']}: {r['why']}"))     # also PAIR_DELAY_UNKNOWN: per pair, a FAIL
            continue
        if gated(r["p"]):                                  # a via whose barrel runs past the copper that uses it is an open stub
            for vs in r.get("via_stubs") or []:
                out.append(_via_stub_finding(vs, r["p"], st_er, cons))
        if r["status"] == "complete" and r.get("over_target") and gated(r["p"]):      # D71cv: over the target, inside the maximum: passes, said so
            out.append(_f(INFO, "PAIR_SKEW_OVER_TARGET", PA_.over_target_line(r["p"], r["n"], r["skew"], r["target"], r["limit"], r.get("unit", "mm"))))
        tap = max([x["mm"] for x in r.get("stubs") or []] + [0.0])
        if tap > TAP_STUB_INFO_MM and gated(r["p"]):          # a part hung on the trunk by a long stub (ESD / series array)
            out.append(_f(INFO, "PAIR_TAP_STUB", f"{r['p']}/{r['n']}: tap stub {tap:.1f} mm to a part hung on the trunk (limit for a note {TAP_STUB_INFO_MM:g} mm)"))
        if r["status"] != "mismatch" or not gated(r["p"]):
            continue
        if "stub" in r["causes"]:
            out.append(_f(FAIL, "PAIR_STUB", f"{r['p']}/{r['n']}: {r['why']} (longest branch of a pair with more than two terminals)"))
        if "skew" in r["causes"]:
            u = r.get("unit", "mm")
            note = _ps_note(facts, r["p"], r["skew"], r["limit"]) if u == "mm" else ""
            if r.get("basis") == "path" and None not in (r.get("net_mm") or (None,)):      # advisory: the whole-net copper sums (stubs included)
                np_, nn_ = r["net_mm"]
                note += f" [advisory, whole-net KiCad length (vias, in-pad copper, stubs included) P {np_:.2f} / N {nn_:.2f} mm: diff {np_ - nn_:+.2f}; trunk path measure is the graded one]"
            rg = _limit_challenge(r, u, facts, cons)
            if rg:
                out.append(_f(FAIL, "PAIR_SKEW", rg[1] + note) if rg[0] == "FAIL" else _f(WARN, "PAIR_SKEW_REGRADED", rg[1] + note))
            else:
                out.append(_f(FAIL, "PAIR_SKEW", f"{r['p']}/{r['n']}: skew {r['skew']:.2f} {u} > {r['limit']:g} {u} limit{note}"))
        if "layers" in r["causes"]:
            out.append(_f(WARN, "PAIR_LAYER_MISMATCH", f"{r['p']}/{r['n']}: {r['why']} — the pair does not share a reference plane"))
        if "vias" in r["causes"]:
            out.append(_f(WARN, "PAIR_VIA_MISMATCH", f"{r['p']}/{r['n']}: {r['why']}"))
    for chain, parts in QA.series_chains(B, rows):          # each section may be within its limit and the whole way past it
        master = next((r["p"] for r, _ in chain if gated(r["p"])), None)
        if master is None:
            continue
        r = QA.series_sum(chain, parts)
        if r["status"] == "unknown":
            out.append(_f(FAIL, "PAIR_UNMEASURED", f"{r['pair']}: {r['why']}"))
        elif r["skew"] > r["limit"]:
            rg = _limit_challenge(dict(r, p=master, n=next(x["n"] for x, _ in chain if x["p"] == master)), r["unit"], facts, cons)
            text = f"{r['pair']}: skew {r['skew']:.2f} {r['unit']} > {r['limit']:g} {r['unit']} limit"
            sourced = f"; {rg[1]}" if rg else ""
            out.append(_f(WARN, "PAIR_SKEW_REGRADED", f"{text}, {r['why']}{sourced}") if rg and rg[0] != "FAIL" else _f(FAIL, "PAIR_SKEW", f"{text}, {r['why']}{sourced}"))
        elif r["skew"] > r["target"]:
            out.append(_f(INFO, "PAIR_SKEW_OVER_TARGET", PA_.over_target_line(r["pair"], parts[0], r["skew"], r["target"], r["limit"], r["unit"]) + f", {r['why']}"))
    try:                                                 # connected, but the router laid the legs apart (pairs-stage state c)
        from . import pairuncoupled as PU
        for m in PU.flagged(PU.rows(B, cons or {}, None, path)):
            if gated(m["pair"][0]):
                out.append(_f(WARN, "PAIR_ROUTED_UNCOUPLED", PU.detail(m)))
    except Exception:                                    # noqa: BLE001 - the coupling numbers are advice, never a crash
        pass
    return out


def check_pairs(facts, cons):
    """Pair findings.  With a readable board file the audit is the only judge (KiCad's lengths, D71cx: an audit that cannot measure is a
    FAIL, never a graded-by-own-math pair).  Only facts with NO board file (a unit-level fact set, nothing to ask KiCad) use the legacy
    net-length walk below."""
    audited = _pairs_from_audit(facts, cons)
    if audited is not None:
        return audited
    tracks = facts.get("net_tracks", {})
    pairs = G.diff_pairs(list(facts["net_pads"]), exclude=C.not_pairs(cons))
    if not pairs:
        return []
    lengths = {n: t["length"] for n, t in tracks.items()}
    unknown = set()

    def lim(master):
        # a [pairs] skew_ps limit converts through the net's own layers; no delay known -> no finding, reported below
        try:
            return C.skew_limit_mm(cons or {}, master, ps_per_mm=lambda m: _net_ps_per_mm(facts, m))
        except ValueError:
            unknown.add(master)
            return float("inf")
    finds, _ = SI.pair_skew_findings(lengths, pairs, warn_mm=lim)
    out = []
    # skew is a stop-ship for high-speed pairs and for any family the
    # engineer wrote a [pairs.*] rule for; on an audio pair it is advice
    def gated(master):
        return pair_gated(cons, master)
    for level, code, msg in finds:
        master = msg.split("/")[0]
        hard = code == "PAIR_SKEW" and gated(master)
        m_ = re.search(r"(\d+\.\d+)mm intra-pair skew .*limit ([\d.]+)mm", msg)
        if m_:
            msg += _ps_note(facts, master, float(m_.group(1)), float(m_.group(2)))
        out.append(_f(FAIL if hard else WARN, code, msg))
    for master in sorted(unknown):
        out.append(_f(WARN, "PAIR_DELAY_UNKNOWN",
                      f"{master}: skew limit is in ps but the delay of its layers is unknown "
                      "(no reference-plane geometry) — no skew check on this pair"))
    for slave, master in sorted(pairs.items()):
        tm, ts = tracks.get(master), tracks.get(slave)
        if not tm or not ts or not gated(master):
            continue
        lm, ls = _real_layers(tm), _real_layers(ts)
        if lm != ls:
            out.append(_f(WARN, "PAIR_LAYER_MISMATCH",
                          f"{master}/{slave}: P on {'/'.join(sorted(lm)) or '-'}, "
                          f"N on {'/'.join(sorted(ls)) or '-'} — the pair does not "
                          f"share a reference plane"))
        if tm.get("vias", 0) != ts.get("vias", 0):
            out.append(_f(WARN, "PAIR_VIA_MISMATCH",
                          f"{master}/{slave}: {tm.get('vias', 0)} vs "
                          f"{ts.get('vias', 0)} vias"))
    return out


def check_match_groups(facts, cons):
    """[match.*] length-matching groups: MATCH_GROUP_SKEW (FAIL), MATCH_UNROUTED / MATCH_NO_NETS (WARN),
    MATCH_DELAY_UNKNOWN / MATCH_NOT_EVALUATED (WARN). Lengths come from the board through pcbnew."""
    from . import lengthmatch as LM
    try:
        groups = LM.groups(cons or {})
    except ValueError as e:
        return [_f(FAIL, "MATCH_CONFIG", str(e))]
    if not groups:
        return []
    path = facts.get("board_path") or facts.get("board")
    out = []
    names = list(facts.get("net_pads") or {})
    try:
        import pcbnew
        from . import routeconn as RC
        board = pcbnew.LoadBoard(path)
        open_nets = {n for n, k in RC.open_by_net(path).items() if k > 0}
    except Exception as e:                       # no pcbnew / unreadable board: say so, never pass silently
        return [_f(WARN, "MATCH_NOT_EVALUATED", f"length match not evaluated: {type(e).__name__}: {e}")]
    stackup, planes = facts.get("stackup") or [], facts.get("plane_layers") or []
    for g in groups:
        mem = LM.members(g, names)
        if not mem:
            out.append(_f(WARN, "MATCH_NO_NETS", f"[match.{g['name']}] matched no net: {g['nets']}"))
            continue
        unrouted = [n for n in mem if n in open_nets]
        if unrouted:
            out.append(_f(WARN, "MATCH_UNROUTED",
                          f"[match.{g['name']}] not evaluated: not fully routed: {', '.join(unrouted)}", refs=unrouted))
            continue
        need = set(mem)
        if g["reference"]:
            need.add(g["reference"])
        lens = LM.lengths_from_board(board, need, stackup, planes, g["include_vias"])
        if g["unit"] == "ps":
            bad = [n for n in need if lens[n]["ps"] is None]
            if bad:
                out.append(_f(WARN, "MATCH_DELAY_UNKNOWN",
                              f"[match.{g['name']}] tolerance is in ps but the layer delay is unknown for: "
                              f"{', '.join(sorted(bad))} — not evaluated", refs=bad))
                continue
        ref_len = None
        if g["reference"]:
            ref_len = (lens[g["reference"]]["ps"] if g["unit"] == "ps" else lens[g["reference"]]["mm"])
        res = LM.evaluate(g, {n: lens[n] for n in mem}, reference_len=ref_len)
        if res["ok"]:
            continue
        parts = []
        for n, v, d, ok in res["rows"]:
            mm = lens[n]["mm"]
            ps = lens[n]["ps"]
            pstxt = f" / {ps:.1f} ps" if ps is not None else ""
            basis = "" if lens[n].get("basis") == "pad-to-pad" else " total"
            parts.append(f"{n} {mm:.2f} mm{basis}{pstxt} (delta {d:+.2f} {res['unit']})" if d is not None
                         else f"{n} unknown")
        bad = [n for n, v, d, ok in res["rows"] if not ok]
        out.append(_f(FAIL, "MATCH_GROUP_SKEW",
                      f"[match.{g['name']}] target {res['target']:.2f} {res['unit']} +/- {res['tol']:g}: "
                      + "; ".join(parts), refs=bad))
    return out


def check_timing(facts, cons):
    """[timing.*] flight-time budgets (TIMING_SKEW, TIMING_FLYBY_ORDER: FAIL; TIMING_UNROUTED, TIMING_DELAY_UNKNOWN: WARN)."""
    from . import timing as TM
    try:
        if not TM.groups(cons or {}):
            return []
    except ValueError as e:
        return [_f(FAIL, "TIMING_CONFIG", str(e))]
    path = facts.get("board_path") or facts.get("board")
    try:
        import pcbnew
        from . import routeconn as RC
        board = pcbnew.LoadBoard(path)
        open_nets = {n for n, k in RC.open_by_net(path).items() if k > 0}
    except Exception as e:
        return [_f(WARN, "TIMING_NOT_EVALUATED", f"timing budget not evaluated: {type(e).__name__}: {e}")]
    return TM.check(board, facts, cons, open_nets)


def check_erc(facts, spec, cons, ds_dir=None):
    """Schematic-level electrical checks (ercnet): decoupling per IC rail, I2C pull-ups,
    passive values, nets with no driver. The spec's netlist when given, else the board's.
    ds_dir: the datasheet facts (a `no_supply` part wants no decoupling)."""
    from . import ercnet as EN, elec as EL
    if spec and spec.get("nets"):
        src = spec
    else:
        parts = facts.get("parts", {})
        pads = [dict(ref=ref, footprint=parts.get(ref, {}).get("footprint", ""),
                     value=parts.get(ref, {}).get("value", ""), pad=num, net=net)
                for net, rows in (facts.get("net_pads") or {}).items() for ref, num in rows]
        src = pads
    out = []
    for f in EN.run(src, cons or {}, board_facts=facts, elec=(EL.load_facts(ds_dir), facts.get("mpn_map"))):
        out.append(_f(WARN if f["severity"] == "warning" else INFO, f["code"], f["msg"], f["refs"]))
    return out


# ==========================================================================
# 3. RF impedance on the layer the copper is actually on
# ==========================================================================
def _dielectrics(stackup):
    """[(name|None, type, thickness, er)] in order; copper rows carry name."""
    return [(l.get("name"), l["type"], float(l.get("thickness", 0) or 0),
             float(l.get("epsilon_r", 4.4) or 4.4)) for l in stackup]


def layer_geometry(stackup, plane_layers, layer):
    """(h_up, er_up, h_dn, er_dn, t) — dielectric distance from `layer` to the
    nearest reference plane above and below (None when there is none), and
    the copper thickness. Thickness-weighted Er across mixed dielectrics."""
    rows = _dielectrics(stackup)
    idx = next((i for i, r in enumerate(rows) if r[0] == layer), None)
    if idx is None:
        return None
    t = rows[idx][2] or 0.035

    def walk(step):
        h, er_w = 0.0, 0.0
        i = idx + step
        while 0 <= i < len(rows):
            name, typ, th, er = rows[i]
            if typ == "copper":
                if name in plane_layers:
                    return (h, er_w / h if h else 4.4)
                i += step
                continue
            h += th
            er_w += th * er
            i += step
        return (None, None)
    hu, eu = walk(-1)
    hd, ed = walk(+1)
    return hu, eu, hd, ed, t


def z0_on_layer(w, geom):
    """Characteristic impedance of a `w` mm trace with layer_geometry `geom`.
    One plane -> microstrip; two planes -> asymmetric stripline (parallel
    combination of the two symmetric striplines, an accepted closed form).
    Returns (z, model) or (None, 'unreferenced')."""
    hu, eu, hd, ed, t = geom
    if hu is None and hd is None:
        return None, "unreferenced"
    if hu is None or hd is None:
        h, er = (hd, ed) if hu is None else (hu, eu)
        return ST.microstrip_z0(w, h, t, er), "microstrip"
    z1 = ST.stripline_z0(w, 2 * hu + t, t, eu)
    z2 = ST.stripline_z0(w, 2 * hd + t, t, ed)
    return 2 * z1 * z2 / (z1 + z2), "stripline"


def _pair_legs(facts, cons, names):
    """PHASE3G G3a: the nets that are a leg of a differential pair: pairaudit.pair_list over netclass.classify when the
    board is readable, else the name rule (_pairs) over `names`. constraints.not_pairs always removes its nets."""
    from . import constraints as C, netclass as NC, pairaudit as PA, routediag as RD
    legs = None
    path = facts.get("board_path") or facts.get("board")
    if isinstance(path, str) and os.path.isfile(path):
        try:
            cls = NC.classify(RD.load(path), cons or {})
            legs = {n for pr in PA.pair_list(cls) for n in pr}
        except Exception:                                     # noqa: BLE001 - unreadable board: the name rule
            legs = None
    if legs is None:
        legs = set(NC._pairs(set(names), cons))
    return legs - C.not_pairs(cons)


def _pair_partners(nets):
    """{net: partner net} for the differential pairs among `nets` (naming convention)."""
    from . import graph as G
    out = {}
    for sl, ma in G.diff_pairs(set(nets)).items():
        out[sl], out[ma] = ma, sl
    return out


def check_pair_geometry(facts, cons):
    """Controlled-impedance pair families graded against zgeom.pair_geometry (the geometry the pairs stage lays):
    PAIR_GEOMETRY (info: width/gap/impedance per layer), PAIR_IMPEDANCE_UNREACHABLE (FAIL: no allowed layer meets the target),
    PAIR_IMPEDANCE_OFF (FAIL: routed copper of a pair is off its target on a layer)."""
    from . import zgeom as ZG, impedance as IM
    fams = {f: v for f, v in ((cons or {}).get("pairs") or {}).items() if isinstance(v, dict) and "impedance_diff" in v}
    if not fams:
        return []
    rows = facts.get("stackup") or []
    planes = (cons.get("stackup") or {}).get("planes") if (cons.get("stackup") or {}).get("planes") is not None else facts.get("plane_layers", [])
    if not rows:
        return [_f(WARN, "PAIR_IMPEDANCE_NO_STACKUP", "controlled pair families declared but the board has no stackup: geometry cannot be computed")]
    cu = [r["name"] for r in rows if r.get("type") == "copper" and r.get("name")]
    sig = [l for l in cu if l not in set(planes)]
    board = facts.get("board_path") or facts.get("board")
    out = []
    for fam, v in sorted(fams.items()):
        tab = ZG.family_table(cons, rows, planes, sig, fam, board=board, layers=facts.get("copper_layers"))
        ok, _best = ZG.family_ok(tab)
        line = "; ".join(f"{l[:-3]} {g['w']:g}/{g['gap']:g} {g['z']:g}ohm ({g['err_pct']:+.1f}%)" for l, g in tab.items() if g.get("z"))
        if not ok:
            worst = min(tab.values(), key=lambda g: abs(g["err_pct"] or 1e9)) if tab else None
            out.append(_f(FAIL, "PAIR_IMPEDANCE_UNREACHABLE",
                          f"{fam}: {v['impedance_diff']} ohm differential is not reachable within +-{v.get('tolerance_pct', 10):g}% on any allowed "
                          f"layer; best achievable " + (f"{worst['layer']} {worst['w']:g}/{worst['gap']:g} = {worst['z']:g} ohm ({worst['err_pct']:+.1f}%)" if worst else "none")
                          + " - change the stackup, the floors ([route]) or allow the fab limit ([pairs] allow_fab_limit)", refs={fam}))
            continue
        out.append(_f(INFO, "PAIR_GEOMETRY", f"{fam} {v['impedance_diff']} ohm: {line}"))
        if v.get("width_mm") and v.get("gap_mm"):
            continue                                              # explicit geometry is kept; the table above reports its impedance
        nt = facts.get("net_tracks") or {}
        legs = _pair_legs(facts, cons, nt)
        partner, bload = _pair_partners(nt), None
        for net, tr in sorted(nt.items()):
            if not net.startswith(fam) or ZG.family_of(cons, net) != fam or net not in legs:
                continue                                      # PHASE3G G3a: a single-ended net with a family prefix is not graded
            bad = None
            for layer, w, mm in tr.get("segments", []):
                g = tab.get(layer)
                if not g or mm < 1.0 or not g.get("gap"):
                    continue
                gg = IM.geometry(rows, planes, layer)
                if not gg or not gg["model"]:
                    continue
                gap, how = g["gap"], "planned"
                if net in partner and board and os.path.isfile(str(board)):             # the gap the pair was laid at (measured), not only the planned one
                    try:
                        from . import pairbase as PB, pairfb as PF, routediag as RD_
                        bload = bload if bload is not None else RD_.load(board)
                        pr = tuple(sorted((net, partner[net])))
                        on = [x for x in bload["segs"] if x["net"] in pr and x["layer"] == layer and abs(x["w"] - w) < 1e-6]
                        run = PB.past_breakout(on, bload["pads"], PF.uncoupled_limit(cons, pr))
                        # only pad escapes on this layer: the pad pitch sets their gap, so the bounded break-out is graded on its width alone
                        mg = PB.modal_gap(on, pr) if sum(math.dist(x["a"], x["b"]) for x in run) >= 1.0 else None
                        if mg and mg >= 0.05:
                            gap, how = mg, f"measured {mg:g} mm"
                    except Exception:                                                    # noqa: BLE001 - the planned gap stands
                        pass
                z = IM.z_diff(w, gap, gg)
                err = 100.0 * (z - v["impedance_diff"]) / v["impedance_diff"]
                if abs(err) > g["tol_pct"] and (bad is None or abs(err) > abs(bad[0])):
                    bad = (err, layer, w, mm, g, how)
            if bad:
                err, layer, w, mm, g, how = bad
                out.append(_f(FAIL, "PAIR_IMPEDANCE_OFF",
                              f"{net}: {mm:.1f} mm of {w:g} mm on {layer} is {err:+.0f}% off {v['impedance_diff']} ohm at the {how} gap; "
                              f"this layer needs {g['w']:g}/{g['gap']:g} (pairs.geometry)", refs={net}))
    return out


_RF_TOKENS = {"RF", "RFIN", "RFOUT", "COAX", "UFL", "LNA", "ANTENNA"}


_RF_PORT = re.compile(r"^RF(?:C|\d{1,2})$")           # RFC, RF1 .. RF99: the ports of an RF switch / splitter (RFU, RFID are not)
_RF_PIN_TOKENS = _RF_TOKENS | {"RFIO", "ANT", "ANT1", "ANT2"}
# a token that makes a name a control, strap or supply line whatever else it says: RF_EN, RFC_CTRL, SW_RF1_SEL, RF_3V3, VCC_RF, RF_GND
_NOT_RF = {"EN", "ENA", "ENABLE", "SEL", "SELECT", "CTRL", "CTL", "DET", "DETECT", "GND", "AGND", "DGND", "VCC", "VDD", "VSS", "VBAT", "VIN",
           "VOUT", "PWR", "POWER", "SUPPLY", "BIAS"}
_VOLT = re.compile(r"^\d+V\d*$|^V\d+(?:V\d+)?$")


def _tokens(name):
    return [t for t in re.split(r"[_\-./\s]+", str(name).upper()) if t]


def _is_control(toks):
    return any(t in _NOT_RF or _VOLT.match(t) for t in toks)


def is_rf(net, pins=()):
    """A net is RF when a whole token of its name says so: RF_GNSS, RF_INT_SW, ANT1_RF, BT_SW_RFC (RF-port tokens RFC / RF1..RF99),
    a /RF/ sheet path. ANT_SEL / ANT_DET / PWRFAIL are DC lines whose NAMES merely contain the letters (stackup.looks_rf matched
    those, measured on V1.4), and a control, strap or supply token (EN SEL CTRL DET GND, a rail voltage, VCC, VDD ...) makes the
    net not RF: RF_EN, RFC_CTRL, SW_RF1_SEL, RF_3V3, VCC_RF, RF_GND. Context (optional): `pins` = the pin names on the net; the
    same token rule applied to a pin name (RF, RFC, RFIO, RF_IN, GNSS_ANT) makes the net RF whatever its own name."""
    toks = _tokens(net)
    if not _is_control(toks) and any(t in _RF_TOKENS or _RF_PORT.match(t) for t in toks):
        return True
    for p in pins or ():
        pt = _tokens(p)
        if pt and not _is_control(pt) and any(t in _RF_PIN_TOKENS or _RF_PORT.match(t) for t in pt):
            return True
    return False


def check_rf(facts, cons):
    rf = (cons or {}).get("rf", {})
    target = float(rf.get("target_z", 50.0))
    tol = float(rf.get("tolerance_pct", 10.0))
    max_vias = int(rf.get("max_vias", 1))
    min_seg = float(rf.get("min_segment_mm", 1.0))
    neck_max = float(rf.get("neck_max_mm", 1.5))   # deliberate neck-downs at pinches
    names = set(rf.get("nets", [])) or {n for n in facts["net_pads"] if is_rf(n)}
    stackup = facts.get("stackup") or []
    planes = set(facts.get("plane_layers", []))
    out = []
    if not names:
        return out
    if not stackup:
        out.append(_f(WARN, "RF_NO_STACKUP",
                      "RF nets present but the board defines no stackup — "
                      "impedance cannot be verified"))
        return out
    from . import qualaudit as QA
    fmap = None
    path = facts.get("board_path") or facts.get("board")
    if isinstance(path, str) and os.path.isfile(path):
        try:
            from . import fluxmap as FM
            fmap = FM.load(FM.default_path(path))
        except (OSError, ValueError):
            fmap = None
    for net in sorted(names):
        tr = facts["net_tracks"].get(net)
        if not tr:
            continue
        for f in QA.rf_grade(net, tr, stackup, planes, cons, fmap):
            out.append(_f(f["level"], f["code"], f["msg"]))
    return out


# ==========================================================================
# 4. Package / pin count / pinmap / temperature — against the manufacturer
# ==========================================================================
_CHIP = ("01005", "0201", "0402", "0504", "0603", "0805", "1008", "1206",
         "1210", "1806", "1812", "2010", "2220", "2512", "2920")

# (regex, family, pins-from-group-or-fixed)
_PKG_RULES = [
    (r"\bSOT-?23-?(\d)\b", "SOT23", "g"), (r"\bTSOT-?23-?(\d)\b", "SOT23", "g"),
    (r"\bSOT-?23\b(?!-)", "SOT23", 3), (r"\bSOT-?25\b", "SOT23", 5),
    (r"\bSOT-?26\b", "SOT23", 6), (r"\bSOT-?753\b", "SOT23", 5),
    (r"\bSOT-?457\b", "SOT23", 6), (r"\bTSOP-?6\b", "SOT23", 6),
    (r"\bSC-?59\b", "SOT23", 3), (r"\bTO-?236(?:AA|AB)?\b", "SOT23", 3), (r"\bSOT-?583(?:-(\d+))?\b", "SOT583", "g"),
    (r"\bSOT-?353\b", "SC70", 5), (r"\bSC-?70-?(\d)\b", "SC70", "g"),
    (r"\bSOT-?363\b", "SC70", 6), (r"\bSC-?88A?\b", "SC70", None),
    (r"\bSOT-?89-?(\d)?", "SOT89", "g"), (r"\bSOT-?223-?(\d)?", "SOT223", "g"),
    (r"\bPOWERDI-?(\d{4})-?(\d+)?", "POWERDI", "g2"),
    (r"\b(\d+)-?POWERDI-?(\d{4})", "POWERDI", "g1"),
    (r"\b(\d+)-(?:SOIC|SO|SOP|POWERSOIC|HSOP|SO-POWERPAD|EXPOSED)\b", "SOIC", "g1"),
    (r"\b(?:SOIC|HSOP|POWERSOIC)-?(\d+)", "SOIC", "g"),
    (r"\bSO-?(\d+)\b(?![.\d])", "SOIC", "g"), (r"\bSOP-?(\d+)\b", "SOIC", "g"),
    (r"\b(\d+)-(?:TSSOP|HTSSOP)\b", "TSSOP", "g1"), (r"\b(?:H)?TSSOP-?(\d+)", "TSSOP", "g"),
    (r"\b(\d+)-(?:MSOP|VSSOP|HVSSOP)\b", "MSOP", "g1"), (r"\b(?:MSOP|VSSOP|HVSSOP)-?(\d+)", "MSOP", "g"),
    (r"\b(\d+)-(?:SSOP)\b", "SSOP", "g1"), (r"\bSSOP-?(\d+)", "SSOP", "g"),
    (r"\b(\d+)-(?:W|V|U|T|X2)?(?:QFN|VQFN|WQFN|UQFN|TQFN|MLF|MLPQ|MLPD|LFCSP)\b", "QFN", "g1"),
    (r"\b(?:W|V|U|T|X2)?(?:QFN|MLF|MLPQ|MLPD|LFCSP)-?(\d+)", "QFN", "g"),
    (r"\b(\d+)-(?:S|V)QFN\b", "QFN", "g1"), (r"\b(?:V|W)?QFN-HR-?(\d+)", "QFN", "g"),
    (r"\b(\d+)-(?:W|V|U|T|X2)?(?:DFN|SON|WSON|VSON|USON|WDFN|UDFN|TDFN|VDFN|X2SON)\b", "DFN", "g1"),
    (r"\b(?:W|V|U|T|X2)?(?:DFN|SON|WSON|VSON|USON|WDFN|UDFN|TDFN|VDFN|X2SON)-?(\d+)", "DFN", "g"),
    (r"\b(\d+)-(?:LGA|VFLGA|WLGA|HLGA)\b", "LGA", "g1"), (r"\b(?:VF|W|H)?LGA-?(\d+)", "LGA", "g"),
    (r"\bTO-?252(?:-(\d))?", "TO252", "g"), (r"\bD-?PAK\b", "TO252", None),
    (r"\bTO-?263(?:-(\d))?", "TO263", "g"), (r"\bD2-?PAK\b", "TO263", None),
    (r"\bTO-?220(?:-(\d))?", "TO220", "g"), (r"\bTO-?92(?:-(\d))?", "TO92", "g"),
    (r"\bTO-?247(?:-(\d))?", "TO247", "g"),
    (r"\bDO-?214AB\b", "SMC", 2), (r"\bSMC\b", "SMC", 2),
    (r"\bDO-?214AA\b", "SMB", 2), (r"\bSMB\b", "SMB", 2),
    (r"\bDO-?214AC\b", "SMA", 2), (r"\bSMA(?:F|J)?\b(?!\s*(?:JACK|CONN|EDGE|BULK))", "SMA", 2),
    (r"\bSOD-?123(?:F|FL|W)?\b", "SOD123", 2), (r"\bSOD-?323(?:F)?\b", "SOD323", 2),
    (r"\bSOD-?523\b", "SOD523", 2), (r"\bSOD-?882\b", "SOD882", 2),
    (r"\bSOD-?80\b", "SOD80", 2), (r"\bMINIMELF\b", "SOD80", 2),
    (r"\b(\d+)-(?:BGA|LFBGA|TFBGA|FBGA)\b", "BGA", "g1"), (r"\bBGA-?(\d+)", "BGA", "g"),
    (r"\b(\d+)-(?:LQFP|TQFP|QFP)\b", "QFP", "g1"), (r"\b(?:LQFP|TQFP|QFP)-?(\d+)", "QFP", "g"),
    (r"\b(\d+)-(?:DIP|PDIP)\b", "DIP", "g1"), (r"\b(?:P)?DIP-?(\d+)", "DIP", "g"),
]


# PowerPAK SO-8 / SO-8L / 1212-8 / SC70-6: the number names the body outline, not the leads (a single FET has 3 or 5 pads, a dual 6),
# and the land is not the SOIC / SC-70 one
_POWERPAK = re.compile(r"\bPOWERPAK\W*(SO|1212|SC-?7\d)-?\d+\w*")

# LFPAK56 = SOT-669 = Power-SO8: the 8 names the outline it replaces; a single FET has 4 leads and a tab. The dual LFPAK56D is another land.
_LFPAK = re.compile(r"\bLFPAK-?56(D?)\w*|\b(?:SOT-?669|POWER[ -]SO-?8)\b")


def package_key(text):
    """Every (family, pins) reading of a package string. Distributors list
    aliases ('SC-74A, SOT-753'); footprints carry one name plus decoration
    ('SOT-23-5', 'SOIC-8_3.9x4.9mm_P1.27mm'). pins is None when the string
    does not say."""
    if not text:
        return set()
    u = text.upper().replace("_", " ").replace("−", "-")
    u = u.replace("(", " ").replace(")", " ").replace(",", " ")
    keys = {("POWERPAK-" + m.group(1).replace("-", ""), None) for m in _POWERPAK.finditer(u)}
    keys |= {("LFPAK56" + (m.group(1) or ""), None) for m in _LFPAK.finditer(u)}
    u = _LFPAK.sub(" ", _POWERPAK.sub(" ", u))
    m = re.search(r"\b(" + "|".join(_CHIP) + r")\b", u)
    if m and not re.search(r"\b(SOT|SOIC|QFN|DFN|SOD|TO-?\d)", u):
        keys.add(("CHIP", m.group(1)))
    for pat, fam, pins in _PKG_RULES:
        for mm in re.finditer(pat, u):
            p = None
            if pins == "g":
                p = int(mm.group(1)) if mm.lastindex and mm.group(1) else None
            elif pins == "g1":
                p = int(mm.group(1))
            elif pins == "g2":
                p = int(mm.group(2)) if mm.lastindex and mm.lastindex >= 2 and mm.group(2) else None
            elif isinstance(pins, int):
                p = pins
            keys.add((fam, p))
    return keys


def _pins_from_pkg(text):
    """Pin count implied by a package string when every reading agrees."""
    pins = {p for _, p in package_key(text) if isinstance(p, int)}
    return pins.pop() if len(pins) == 1 else None


def _body_codes(text):
    """Body-size codes in a package string ('3.2x2.5', '2520 Metric', 'EIA-7343', '3225-4Pin') as 4-digit LxW codes in 0.1 mm, e.g. {'3225'}."""
    u = (text or "").upper()
    out = set()
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)", u):
        a, b = (round(float(g) * 10) for g in m.groups())
        out.add(f"{a:02d}{b:02d}")
    out |= set(re.findall(r"(?<![\d.])(\d{4})(?=\s*METRIC|-\d+PIN|\))", u)) | set(re.findall(r"EIA-(\d{4})", u))
    if re.fullmatch(r"\s*\d{4}\s*", u):
        out.add(u.strip())
    return out


def packages_agree(distributor, footprint):
    """-> (verdict, detail): 'ok' | 'family' | 'pins' | 'unknown'. A string with no known family (a crystal 4-SMD (3.2x2.5), 2520 Metric)
    agrees when both carry the same body-size code."""
    a, b = package_key(distributor), package_key(footprint)
    if not a or not b:
        if _body_codes(distributor) & _body_codes(footprint):
            return "ok", "body size"
        return "unknown", f"{distributor!r} vs {footprint!r}"
    fam_a, fam_b = {f for f, _ in a}, {f for f, _ in b}
    shared = fam_a & fam_b
    if not shared:
        return "family", f"{'/'.join(sorted(fam_a))} vs {'/'.join(sorted(fam_b))}"
    if shared == {"CHIP"}:
        ca = {p for f, p in a if f == "CHIP"}
        cb = {p for f, p in b if f == "CHIP"}
        if ca & cb:
            return "ok", "CHIP"
        return "family", f"chip {'/'.join(sorted(ca))} vs {'/'.join(sorted(cb))}"
    for fam in shared:
        pa = {p for f, p in a if f == fam}
        pb = {p for f, p in b if f == fam}
        if None in pa or None in pb or pa & pb:
            return "ok", fam
    pa = sorted(p for f, p in a if f in shared and p)
    pb = sorted(p for f, p in b if f in shared and p)
    return "pins", f"{'/'.join(sorted(shared))} {pa} vs {pb}"


# ---- pinmap vs the KiCad official symbol ----------------------------------
_GND_RE = re.compile(r"^(?:[ADP]?GND\d*|VSS\d*|GND_?\w*|VEE\d*|V-|V−|VNEG|0V)$", re.I)
_PWR_RE = re.compile(r"^(?:V(?:CC|DD|IN|BUS|BAT|BATT|\+|S|DDA|DDD|IO)\w*|\+?\d+V\d*|AV(?:CC|DD)\w*|DV(?:CC|DD)\w*|VCC\w*)$", re.I)
_COMMON = {"A", "ANODE", "COM", "COMMON", "C", "K_COM", "A_COM"}
_NC_RE = re.compile(r"^(?:NC|N/C|DNC)\d*$", re.I)


def pin_role(name):
    n = (name or "").strip().strip("~")
    if _GND_RE.match(n):
        return "GND"
    if _PWR_RE.match(n):
        return "PWR"
    if _NC_RE.match(n):
        return "NC"
    if n.upper() in _COMMON:
        return "COMMON"
    return "IO"


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def lib_index(lib_dirs=("/usr/share/kicad/symbols",)):
    """{normalized symbol name: (path, raw name)} over the official libraries.
    Only top-level symbols (unit symbols carry a _N_M suffix)."""
    idx = {}
    for d in lib_dirs:
        for path in glob.glob(os.path.join(d, "*.kicad_sym")):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    txt = fh.read()
            except OSError:
                continue
            for m in re.finditer(r'^\t\(symbol "([^"]+)"', txt, re.M):
                name = m.group(1)
                if re.search(r"_\d+_\d+$", name):
                    continue
                idx.setdefault(_norm(name), (path, name))
    return idx


def lib_pins(path, name):
    """{number: pin name} of one symbol (all units), following 'extends'."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        txt = fh.read()
    m = re.search(r'^\t\(symbol "' + re.escape(name) + r'"(.*?)(?=^\t\(symbol "|\Z)',
                  txt, re.M | re.S)
    if not m:
        return {}
    block = m.group(1)
    ext = re.search(r'\(extends "([^"]+)"\)', block)
    if ext:
        return lib_pins(path, ext.group(1))
    names = re.findall(r'\(name\s+"([^"]*)"', block)
    nums = re.findall(r'\(number\s+"([^"]*)"', block)
    return {n: nm for nm, n in zip(names, nums)}


def lib_symbol_for(mpn, value, idx):
    """Longest official symbol whose name is a prefix of the MPN (or equals
    the value): SP0504BAHTG -> SP0504BAHT. Minimum 5 characters — 'LM' is
    not evidence."""
    best = None
    for cand in (_norm(mpn), _norm(value)):
        if not cand:
            continue
        for key, (path, name) in idx.items():
            if len(key) >= 5 and cand.startswith(key):
                if best is None or len(key) > len(best[0]):
                    best = (key, path, name)
    return (best[1], best[2]) if best else None


def mpn_map_missing(facts, spec):
    """W16: review, fab and deliver passed "0 FAIL" on run-folder copies of a board whose MPNs live in the project map: no map was
    found, so the distributor, stock, temperature and package checks ran on nothing. A board with parts and no MPN at all, whose
    spec names MPNs, is a FAIL that says how to give the map. -> [finding]."""
    if facts.get("mpn_map"):
        return []
    n = sum(1 for c in (spec or {}).get("components", []) if c.get("mpn"))
    if not n:
        return []
    return [_f(FAIL, "MPN_MAP_MISSING", f"no MPN for any part of this board (the spec names {n}): the distributor, stock, temperature and "
               "package checks did not run. Pass --mpn-map, or set [project] mpn_map = \"<path>\" in the constraints")]


def _package_cited(ref, mpn, pkg, fp, sp):
    """A distributor package string that cannot be classified is settled from the datasheet, cited in the spec component:
    `landpattern` with a `source` page (check_landpattern holds the footprint against it), or
    `package_cite = {value, source}`: the value is classified like a distributor string (a different family or pin count FAILs);
    a value with no table family (a module, a card) stands as cited. Neither -> PACKAGE_UNCHECKED."""
    if (sp.get("landpattern") or {}).get("source"):
        return []
    cite = sp.get("package_cite") or {}
    if cite.get("value") and cite.get("source"):
        verdict, detail = packages_agree(str(cite["value"]), fp)
        if verdict == "family":
            return [_f(FAIL, "FOOTPRINT_PACKAGE_MISMATCH", f"{ref} {mpn}: datasheet package '{cite['value']}' ({cite['source']}) "
                       f"but footprint '{fp}' ({detail})", refs=[ref])]
        if verdict == "pins":
            return [_f(FAIL, "PIN_COUNT_MISMATCH", f"{ref} {mpn}: datasheet package '{cite['value']}' ({cite['source']}) vs footprint "
                       f"'{fp}' disagree on pin count ({detail})", refs=[ref])]
        return [_f(INFO, "PACKAGE_CITED", f"{ref} {mpn}: package '{cite['value']}' cited from {cite['source']} for footprint '{fp}' "
                   f"(distributor: '{pkg}')", refs=[ref])]
    miss = ("the distributor lists no package" if pkg.strip() in ("-", "")
            else "the package family is not in the package table, and no body size matches")
    return [_f(INFO, "PACKAGE_UNCHECKED", f"{ref} {mpn}: cannot classify '{pkg}' vs '{fp}': {miss} (settle it in the spec component: "
               "`landpattern` with a `source` page, or `package_cite = {value, source}` from the datasheet)", refs=[ref])]


def check_parts(facts, spec, partdata, cons, idx=None, ds_dir=None):
    """Footprint vs distributor package, pin count vs pads, pinmap vs the
    official symbol, operating temperature vs the environment."""
    out = []
    env = C.env_profile(cons or {})
    parts = facts["parts"]
    spec_parts = {c["ref"]: c for c in (spec or {}).get("components", [])}
    mpn_of = facts.get("mpn_map", {})
    fetched = partdata is not None          # None = no lookup was attempted
    partdata = partdata or {}
    unchecked = []
    for ref in sorted(parts):
        p = parts[ref]
        fp = p.get("footprint", "")
        mpn = mpn_of.get(ref)
        data = partdata.get(mpn) if mpn else None
        sp = spec_parts.get(ref)

        if sp and sp.get("fp") and sp["fp"] != fp.split(":")[-1]:
            out.append(_f(FAIL, "SPEC_FOOTPRINT_MISMATCH",
                          f"{ref}: spec footprint {sp['fp']} but the board has "
                          f"{fp.split(':')[-1]}", refs=[ref]))

        if mpn and data is None and fetched:
            unchecked.append(ref)
        if data:
            pkg = data.get("package")
            if pkg:
                verdict, detail = packages_agree(pkg, fp.split(":")[-1])
                if verdict == "family":
                    out.append(_f(FAIL, "FOOTPRINT_PACKAGE_MISMATCH",
                                  f"{ref} {mpn}: distributor package '{pkg}' "
                                  f"but footprint '{fp.split(':')[-1]}' ({detail}) — "
                                  f"a land-pattern that fits is not the part",
                                  refs=[ref]))
                elif verdict == "pins":
                    out.append(_f(FAIL, "PIN_COUNT_MISMATCH",
                                  f"{ref} {mpn}: package '{pkg}' vs footprint "
                                  f"'{fp.split(':')[-1]}' disagree on pin count "
                                  f"({detail})", refs=[ref]))
                elif verdict == "unknown":
                    out += _package_cited(ref, mpn, pkg, fp.split(":")[-1], sp or {})
            npins = data.get("pins") or _pins_from_pkg(pkg)
            npads = p.get("connectable_pads")
            total = p.get("pads_total", npads)
            if npins and npads and npins != npads and not p.get("tht_mech"):
                # distributors count leads; footprints may add an EP pad, or
                # merge several leads into one tab pad number (PowerPAK: five
                # pads numbered 5 for leads 5-8)
                if not (npads == npins + 1 and "EP" in fp.upper()) and not (
                        total and total >= npins and npads < npins):
                    out.append(_f(FAIL, "PIN_COUNT_MISMATCH",
                                  f"{ref} {mpn}: {npins} pins per distributor, "
                                  f"{npads} connectable pads on the footprint",
                                  refs=[ref]))
            tmin, tmax = data.get("temp_min"), data.get("temp_max")
            src = "per distributor"
            dst = _ds_temp(ds_dir, mpn)
            if dst:
                (dlo, dhi), line = dst
                if tmin is None or tmax is None or dlo > tmin or dhi < tmax:
                    # the sheet is the rating; the distributor field is a copy
                    tmin, tmax, src = dlo, dhi, f"per datasheet ('{line[:60]}')"
            if env and tmin is not None and tmax is not None:
                if tmin > env["temp_min_c"] or tmax < env["temp_max_c"]:
                    out.append(_f(FAIL, "TEMP_RATING",
                                  f"{ref} {mpn}: rated {tmin:+.0f}..{tmax:+.0f} C {src}, "
                                  f"product environment needs "
                                  f"{env['temp_min_c']:+.0f}..{env['temp_max_c']:+.0f} C",
                                  refs=[ref]))
            elif env and (tmin is None or tmax is None) and ref[0] in "UQDTKJL":
                out.append(_f(INFO, "TEMP_UNRATED",
                              f"{ref} {mpn}: no operating-temperature data from "
                              f"the distributors or the datasheet text — confirm by eye",
                              refs=[ref]))
            lc = (data.get("lifecycle") or "").lower()
            if any(b in lc for b in ("obsolete", "discontinued", "nrnd",
                                     "not recommended", "last time")):
                out.append(_f(FAIL, "LIFECYCLE",
                              f"{ref} {mpn}: lifecycle '{data.get('lifecycle')}'",
                              refs=[ref]))

        # pinmap vs the official KiCad symbol for the same part
        pinmap = (sp or {}).get("pinmap")
        cited = str((sp or {}).get("pinmap_source") or "")
        if pinmap and (cited.lower().rstrip("0123456789#p").endswith(".pdf") or "#p" in cited):
            pinmap = None      # datasheet page cited: partdocs checks it; the
                               # prefix-matched library symbol is weaker evidence
        if pinmap:
            sym = lib_symbol_for(mpn, (sp or {}).get("value") or p.get("value"),
                                 idx) if idx else None
            if sym:
                lp = lib_pins(*sym)
                if lp:
                    absent = sorted(str(n) for n in pinmap.values()
                                    if str(n) not in lp)
                    if absent:
                        out.append(_f(FAIL, "PINMAP_PIN_ABSENT",
                                      f"{ref} {mpn}: spec pinmap uses pin(s) "
                                      f"{', '.join(absent)} that {sym[1]} "
                                      f"({os.path.basename(sym[0])}) does not have "
                                      f"— it has {len(lp)} pins", refs=[ref]))
                    for nm, num in sorted(pinmap.items()):
                        ln = lp.get(str(num))
                        if ln is None:
                            continue
                        rs, rl = pin_role(nm), pin_role(ln)
                        bad = ((rs == "GND" and rl not in ("GND", "COMMON")) or
                               (rl == "GND" and rs not in ("GND", "COMMON")) or
                               (rs == "PWR" and rl in ("GND", "COMMON")) or
                               (rl == "PWR" and rs == "GND") or
                               (rl == "COMMON" and rs == "IO"))
                        if bad:
                            out.append(_f(FAIL, "PINMAP_ROLE_MISMATCH",
                                          f"{ref} {mpn}: spec puts {nm} on pin "
                                          f"{num}, but {sym[1]} has '{ln}' there "
                                          f"— the pinmap does not match the part",
                                          refs=[ref]))
                    if len(lp) != p.get("connectable_pads", len(lp)):
                        out.append(_f(FAIL, "PIN_COUNT_MISMATCH",
                                      f"{ref} {mpn}: {sym[1]} has {len(lp)} pins, "
                                      f"footprint has {p.get('connectable_pads')} "
                                      f"connectable pads", refs=[ref]))
            elif not (sp or {}).get("pinmap_source"):
                out.append(_f(WARN, "PINMAP_UNVERIFIED",
                              f"{ref} {mpn or p.get('value')}: pinmap has no "
                              f"library match and no pinmap_source (datasheet "
                              f"page/URL) — verify against the pin table",
                              refs=[ref]))
    if unchecked:
        out.append(_f(FAIL if (cons or {}).get("docs", {}).get("strict", True) else WARN,
                      "PART_DATA_UNAVAILABLE",
                      f"{len(unchecked)} part(s) with an MPN but no distributor "
                      f"data: {', '.join(unchecked[:12])}"
                      f"{'...' if len(unchecked) > 12 else ''}", refs=unchecked))
    return out


# ==========================================================================
# 4b. Documentation — no part without its datasheet on disk and pin evidence
# ==========================================================================
def landpattern_geometry(pad_geom):
    """Measured land pattern of a footprint from its pad list (footprint
    coordinates, mm): pitch = smallest centre spacing between pads that
    share a row or a column; rows = extent of the pattern across the
    pitch axis; pad = size of the numbered pads; pins = distinct pad
    numbers (a paddle split into strips counts once)."""
    pads = [g for g in pad_geom if str(g[0]).isdigit()]
    if len(pads) < 2:
        return None
    best = None
    lines = {}
    for axis in (1, 2):
        lines[axis] = {}
        for g in pads:
            lines[axis].setdefault(round(g[3 - axis], 2), []).append(round(g[axis], 3))
    # two rows of three or more pins are two rows even when they stand closer together than the pins do (a 0603-size 6-pin diplexer)
    rowed = [a for a in (1, 2) if len(lines[a]) == 2 and min(len(set(v)) for v in lines[a].values()) > 2]
    for axis in rowed if len(rowed) == 1 else (1, 2):
        for coords in lines[axis].values():
            cs = sorted(set(coords))
            for i in range(len(cs) - 1):
                gap = round(cs[i + 1] - cs[i], 3)
                if gap > 0 and (best is None or gap < best[0]):
                    best = (gap, axis)
    if best is None:
        return None
    pitch, axis = best
    other = 2 if axis == 1 else 1
    cross = sorted({round(g[other], 3) for g in pads})
    rows = round(cross[-1] - cross[0], 3) if len(cross) > 1 else 0.0
    # the pad size is the one most pins use (a split paddle strip is not it)
    count = {}
    for g in pads:
        k = (round(g[3], 3), round(g[4], 3))
        count[k] = count.get(k, 0) + 1
    pad = max(count, key=lambda k: (count[k], k[0] * k[1]))
    return {"pitch": pitch, "rows": rows, "pad": pad, "pins": len({str(g[0]) for g in pads})}


_NUM_TOK = re.compile(r"(?<![\d.])(\d*\.\d+)(?!\d)")


def _text_numbers(text):
    """Decimal numbers printed on a page, as (value, decimals): 0.50, 0.5,
    (0.5), .5, 0,5 (decimal comma) all read the same."""
    t = re.sub(r"(?<![\d,.])(0),(\d{1,3})(?![\d,])", r"\1.\2", text or "")
    t = re.sub(r"(?<![\d,.])(\d),(\d{1,2})(?![\d,])", r"\1.\2", t)
    out = []
    for m in _NUM_TOK.finditer(t):
        tok = m.group(1)
        out.append((float(tok), len(tok.split(".")[1])))
    return out


def _num_in_text(text, value_mm):
    """True if value_mm is printed on the page in mm or inches, in any common
    form (0.5, 0.50, (0.5), .5, 0,5), to the printed precision (two decimals,
    or as many as printed up to four)."""
    vals = (value_mm, value_mm / 25.4)
    for tok, dec in _text_numbers(text):
        nd = 2 if dec <= 2 else min(dec, 4)
        if any(abs(round(v, nd) - tok) < 1e-9 for v in vals):
            return True
    return False


def _derived_pitch(text, pitch, pad):
    """Pitch not printed itself but pad width + gap (printed) sum to it:
    -> "1.45 + 2.55" or None. One of the two numbers must be a cited pad
    dimension and both must be printed on the page. Or the pads are dimensioned
    by their outer and inner span (both printed): the spans differ by twice a
    cited pad dimension and their mean is the pitch -> "(2.5 + 1.34) / 2 ..."."""
    if not pad:
        return None
    nums = sorted({round(t, 3) for t, _ in _text_numbers(text)})
    on_page = lambda v: any(abs(v - n) < 0.006 for n in nums)      # noqa: E731
    pads = sorted({round(float(x), 3) for x in pad})
    for w in pads:
        if not on_page(w):
            continue
        for g in nums:
            if g > 0 and abs(w + g - pitch) < 0.006:
                return "%g + %g" % (w, g)
    for w in pads:
        outer, inner = pitch + w, pitch - w
        if inner > 0 and on_page(outer) and on_page(inner):
            return "(%g + %g) / 2 (outer and inner span of the %g pads)" % (round(outer, 3), round(inner, 3), w)
    return None


def project_drawn(project_libs, ds_dir=None):
    """{footprint name: .pretty dir} for the project-drawn footprints ([docs] project_libs, resolved as is or from
    the datasheets dir up two levels). Shared by the landpattern citation check and the parts gate's FP_* checks."""
    out = {}
    for d in project_libs or ():
        for cand in (d, os.path.join(ds_dir or "", "..", "..", d)):
            for f in glob.glob(os.path.join(cand, "*.kicad_mod")):
                out.setdefault(os.path.splitext(os.path.basename(f))[0], cand)
    return out


def check_landpattern(facts, spec, ds_dir, project_libs=(), strict=True):
    """A footprint drawn for the project must cite the drawing it was
    transcribed from, and the drawing must agree with the pads.

    utv-comms V1.5 shipped a 24-pin transformer land at 1.27 mm pitch for a
    part whose sheet says 0.99 mm; the footprint's own description said
    1.27 too, so nothing checked it against the datasheet (D70x). The rule:
    `landpattern` in the spec component names the page and the numbers
    read from it — {"source": "X.pdf#p3", "pitch": 0.99, "pad": [0.64,
    1.78], "rows": 8.99, "pins": 24} — the numbers are measured on the
    footprint (FAIL on any 0.03 mm disagreement) and, where the page has
    text, the pitch must be printed on it (WARN when the page is a
    text-less drawing: verify it by eye, and say so; INFO once
    `landpattern.vision` records that reading, partdocs.vision_read).
    Footprints whose name is in a project .pretty ([docs] project_libs, a
    list of directories) with no `landpattern` are a FAIL under strict
    docs; KiCad-library footprints are not asked — their land patterns
    are the library's responsibility."""
    from . import partdocs as PD
    out = []
    spec_parts = {c["ref"]: c for c in (spec or {}).get("components", [])}
    # project_libs are .pretty directories (generated boards carry no lib
    # nickname on their footprints, so the name is matched against the files)
    drawn = set(project_drawn(project_libs, ds_dir))
    for ref, p in sorted(facts["parts"].items()):
        fp = p.get("footprint", "")
        name = fp.split(":")[-1]
        sp = spec_parts.get(ref, {})
        lp = sp.get("landpattern")
        if not lp:
            if name in drawn and not p.get("mech"):
                out.append(_f(FAIL if strict else WARN, "LANDPATTERN_UNCITED",
                              f"{ref}: {fp} is a project-drawn footprint with no "
                              f"`landpattern` citation in the spec (source page + "
                              f"pitch/pad/rows/pins read from it)", refs=[ref]))
            continue
        meas = landpattern_geometry(p.get("pad_geom", []))
        if not meas:
            continue
        bad = []
        for key in ("pitch", "rows"):
            if lp.get(key) is not None and meas.get(key) is not None and \
                    abs(float(lp[key]) - float(meas[key])) > 0.03:
                bad.append(f"{key} cited {lp[key]} vs drawn {meas[key]}")
        if lp.get("pad"):
            cw, ch = [float(v) for v in lp["pad"]]
            mw, mh = meas["pad"]
            if not ((abs(cw - mw) <= 0.03 and abs(ch - mh) <= 0.03) or
                    (abs(cw - mh) <= 0.03 and abs(ch - mw) <= 0.03)):
                bad.append(f"pad cited {cw}x{ch} vs drawn {mw}x{mh}")
        if lp.get("pins") and int(lp["pins"]) != meas["pins"]:
            bad.append(f"pins cited {lp['pins']} vs drawn {meas['pins']}")
        if bad:
            out.append(_f(FAIL, "LANDPATTERN_MISMATCH",
                          f"{ref}: footprint {fp} disagrees with its cited drawing "
                          f"{lp.get('source')}: " + "; ".join(bad), refs=[ref]))
        src = lp.get("source") or ""
        fname, pages = PD.parse_source(src)
        if not fname:
            out.append(_f(FAIL if strict else WARN, "LANDPATTERN_UNCITED",
                          f"{ref}: landpattern.source {src!r} is not file.pdf#pN", refs=[ref]))
            continue
        path = os.path.join(ds_dir or "", fname)
        if not os.path.exists(path):
            out.append(_f(FAIL if strict else WARN, "LANDPATTERN_SOURCE_MISSING",
                          f"{ref}: cited drawing {fname} is not in {ds_dir}", refs=[ref]))
            continue
        text = ""
        try:
            text = PD.page_text(path, pages or [1]) or ""
        except Exception:
            text = ""
        # a drawing whose only text is the title block (Amphenol 10164227:
        # part-number structure and a print date, every dimension is line
        # art) is unreadable for this purpose, not a page that lacks the number
        pitch = float(lp["pitch"]) if lp.get("pitch") is not None else None
        readable = len(re.findall(r"\d+\.\d+", text)) >= 5
        how = None
        if readable and (pitch is None or _num_in_text(text, pitch)):
            continue
        if readable:
            how = _derived_pitch(text, pitch, lp.get("pad"))
            if how:
                out.append(_f(INFO, "LANDPATTERN_PITCH_DERIVED",
                              f"{ref}: pitch {pitch} mm is not printed on {src}; derived: {how}",
                              refs=[ref]))
                continue
        ocr = PD.ocr_text(path, pages or [1])
        if ocr and len(re.findall(r"\d+\.\d+", ocr)) >= 5 and pitch is not None:
            if _num_in_text(ocr, pitch):
                out.append(_f(INFO, "LANDPATTERN_PITCH_OCR",
                              f"{ref}: pitch {pitch} mm read from {src} by ocr", refs=[ref]))
                continue
            how = _derived_pitch(ocr, pitch, lp.get("pad"))
            if how:
                out.append(_f(INFO, "LANDPATTERN_PITCH_DERIVED",
                              f"{ref}: pitch {pitch} mm is not printed on {src}; derived (ocr): {how}",
                              refs=[ref]))
                continue
        seen = None if readable else PD.vision_read(lp.get("vision"), ds_dir, path)
        if seen:
            out.append(_f(INFO, "LANDPATTERN_PAGE_VISION", f"{ref}: land pattern on a text-less drawing, {seen}", refs=[ref]))
        elif not readable:
            # an OCR read that does not find the number proves nothing (misread digits, a dimension it skipped): only a page
            # with a text layer that lacks the number is a FAIL
            why = (" (ocr read the page and did not find it)" if ocr and pitch is not None else
                   "" if ocr else " (ocr unavailable: tesseract not installed or failed)")
            out.append(_f(WARN, "LANDPATTERN_PAGE_UNREADABLE",
                          f"{ref}: {src} is a text-less drawing — the cited pitch "
                          f"{lp.get('pitch')} mm was read by eye; verify it once more "
                          f"before ordering{why}", refs=[ref]))
        else:
            out.append(_f(FAIL, "LANDPATTERN_NOT_ON_PAGE",
                          f"{ref}: pitch {lp['pitch']} mm is not printed on {src}",
                          refs=[ref]))
    from . import fpcheck as FC
    out += FC.table_findings(facts, spec, ds_dir)     # landpattern.pads / vendor_footprint (LANDPATTERN_PAD_*)
    return out


_DS_TEMP_CACHE = {}


def _ds_temp(ds_dir, mpn):
    """partdocs.datasheet_temp for the MPN's manifest file, memoised."""
    if not ds_dir or not mpn:
        return None
    key = (ds_dir, mpn)
    if key not in _DS_TEMP_CACHE:
        from . import partdocs as PD
        res = None
        try:
            man = PD.load_manifest(ds_dir)
            ent = man.get(mpn) or {}
            f = ent.get("file")
            if f and os.path.exists(os.path.join(ds_dir, f)):
                res = PD.datasheet_temp(os.path.join(ds_dir, f))
        except Exception:
            res = None
        _DS_TEMP_CACHE[key] = res
    return _DS_TEMP_CACHE[key]


_MODEL_ENV = {"KICAD10_3DMODEL_DIR": "/usr/share/kicad/3dmodels",
              "KICAD9_3DMODEL_DIR": "/usr/share/kicad/3dmodels",
              "KICAD8_3DMODEL_DIR": "/usr/share/kicad/3dmodels"}


def resolve_model(path, board_path):
    """Expand ${KIPRJMOD} / ${KICADn_3DMODEL_DIR} (environment first, then the
    Linux defaults) and return the absolute file path."""
    prj = os.path.dirname(os.path.abspath(board_path)) if board_path else ""
    out = path.replace("${KIPRJMOD}", prj)
    for k, dflt in _MODEL_ENV.items():
        out = out.replace("${%s}" % k, os.environ.get(k, dflt))
    return out


def check_models(facts, board_path=None, bundled=False):
    """Every electrical footprint carries a 3D model whose file exists.
    A board that renders with holes is a board nobody has looked at: the
    V1.5 RJ45 pointed at RJHSE5380.step (library file: RJHSE538X) and the
    swapped transformer had no body at all, and both shipped through DRC,
    review and packaging (2026-09-04). Mechanical footprints (no nets) are
    exempt. FAIL, because the user's rule is real vendor models on every
    part, not a stand-in and not a hole.

    Message format is "{ref} rest..." (ref, then a SPACE — never a colon
    directly after it), matching every other check in this module: a
    waiver like "MODEL_STANDIN:^ANT1 " matches against `msg` (and each
    entry in `refs`) with `re.search`, and "^ANT1 " needs that space to
    land right after the ref, not swallowed by a colon."""
    out = []
    via = {}                                          # model path -> ancestor folder it resolves from (G5a)
    bp = board_path or facts.get("board_path", "")
    for ref, p in sorted(facts["parts"].items()):
        if p.get("mech") or "models" not in p:   # hand-built facts carry no model list
            continue
        models = p.get("models") or []
        if not models:
            out.append(_f(FAIL, "MODEL_MISSING",
                          f"{ref} footprint {p.get('footprint', '')} has no 3D model "
                          f"(fluxplace models --fetch, or a vendor STEP in the project lib)",
                          refs=[ref]))
            continue
        for m in models:
            if re.search(r"stand-?in|placeholder|dummy|generic", os.path.basename(m), re.I):
                out.append(_f(FAIL, "MODEL_STANDIN",
                              f"{ref} 3D model {os.path.basename(m)} is a hand-made stand-in; "
                              f"the rule is a real vendor/EasyEDA body (fluxplace models --fetch)",
                              refs=[ref]))
                continue
            full = resolve_model(m, bp)
            if not os.path.exists(full) and bp:
                # PHASE3G G5a: a run-folder copy one level below the folder its lib/ paths were written for
                hit = MP.ancestor_hit(m, os.path.dirname(os.path.abspath(bp)),
                                      resolve=lambda q, d: resolve_model(q, os.path.join(d, "_")))
                if hit:
                    via[m] = hit[1]
                    full = hit[0]
            if not os.path.exists(full):
                base, ext = os.path.splitext(full)
                alt = [e for e in (".step", ".stp", ".wrl") if os.path.exists(base + e)]
                out.append(_f(FAIL, "MODEL_FILE_MISSING",
                              f"{ref} 3D model {m} does not resolve to a file"
                              + (f" (same name exists as {alt[0]})" if alt else ""),
                              refs=[ref]))
                continue
            if bp and not bundled and MP.outside_lib(m, full, os.path.dirname(os.path.abspath(bp))):
                out.append(_f(FAIL, "MODEL_OUTSIDE_LIB",
                              f"{ref} 3D model {m} resolves outside the project model library "
                              f"(copy the vendor STEP into the project lib/3dmodels and bind it there)",
                              refs=[ref]))
                continue
            # a file that EXISTS is not the same as a file that RENDERS —
            # J12 (RJ45 magjack, 2026-09-04-ish): an EasyEDA-fetched
            # STEP/WRL resolved fine (this far) but never loaded a body in
            # the 3D viewer. FAIL, not WARN: an unreadable model is
            # functionally the same defect check_models exists to catch
            # (a board that renders with a hole nobody looked at) as
            # MODEL_MISSING, just discovered one step later.
            from . import model_verify as MV
            if not MV.model_file_readable(full):
                out.append(_f(FAIL, "MODEL_FILE_UNREADABLE",
                              f"{ref} 3D model {os.path.basename(m)} exists but doesn't "
                              f"parse into geometry (STEP with <50 points, or a WRL with "
                              f"no Shape/IndexedFaceSet) — renders as a missing body",
                              refs=[ref]))
    if via:
        dirs = sorted(set(via.values()))
        out.append(_f(INFO, "MODEL_PATH_VIA_ANCESTOR",
                      f"{len(via)} model paths resolve from {', '.join(dirs)}; a board opened here shows no bodies"))
    return out


def check_docs(facts, spec, ds_dir, strict=True):
    """MPN_MISSING / DATASHEET_MISSING / PINMAP_MISSING / PINMAP_EVIDENCE_WEAK
    from partdocs.spec_check, plus the same MPN rule for board parts that are
    not in the spec."""
    from . import partdocs as PD2
    out = []
    mpn_map = facts.get("mpn_map", {})
    if spec:
        for level, code, ref, msg in PD2.spec_check(spec, ds_dir, mpn_map=mpn_map,
                                                    strict=strict, log=lambda m: None):
            out.append(_f(level, code, msg, refs=[ref]))
    spec_refs = {c.get("ref") for c in (spec or {}).get("components", [])}
    for ref, p in facts["parts"].items():
        if ref in spec_refs or p.get("mech") or ref.startswith("__"):
            continue
        if not mpn_map.get(ref) and not PD2.is_passive(ref, p.get("footprint", ""),
                                                        p.get("connectable_pads")):
            out.append(_f(FAIL if strict else WARN, "MPN_MISSING",
                          f"{ref} ({p.get('value', '')}): on the board with no "
                          f"manufacturer part number", refs=[ref]))
    return out


# ==========================================================================
# 4c. China-build availability — LCSC / JLCPCB stock
# ==========================================================================
def _turnkey_buy(cons):
    """True when the fab in use buys parts by MPN from DigiKey/Mouser (PCBWay turnkey); False when it fills from LCSC (JLCPCB).
    `[sourcing] buy = "mpn" | "lcsc"` says it; unset, the first `[fab] profile` row (the fab in use) decides."""
    c = cons or {}
    buy = (c.get("sourcing") or {}).get("buy")
    if buy:
        return buy != "lcsc"
    prof = (c.get("fab") or {}).get("profile") or ""
    first = prof[0] if isinstance(prof, list) and prof else prof
    return bool(first) and not str(first).startswith("jlcpcb")


def _dk_mouser_best(by, qty, cache_path):
    """{mpn: best DigiKey/Mouser stock} for the MPNs the lookup answered (a part neither carries is absent)."""
    from . import sourcing as S
    rep, _ = S.check(by, need=qty, cache_dir=os.path.dirname(cache_path) if cache_path else None, both=True, log=lambda m: None)
    return {m: max((x[0] for x in (r.get("digikey"), r.get("mouser")) if x), default=0) for m, r in rep.items()}


def check_china(facts, cons, cache_path=None, log=lambda m: None):
    """[sourcing] china = true -> every MPN must be in the JLCPCB/LCSC
    library with stock covering the build and the configured floor. A part DigiKey has and LCSC
    does not is an import on the assembly line. CN_ABSENT/CN_NONE FAIL,
    CN_LOW WARN; waive per part with a consign note.
    A fab that buys by MPN (PCBWay turnkey, see _turnkey_buy) does not draw from LCSC: CN_LOW is then graded on the
    best DigiKey/Mouser stock at refs x [bom] quantity_target, an LCSC-low line is INFO, and CN_LOW WARN stays only
    when DigiKey/Mouser are low too."""
    src = (cons or {}).get("sourcing", {})
    if not src.get("china"):
        return []
    from . import lcsc as L
    need = int(src.get("cn_need", 1))
    alias = src.get("cn_alias", {}) or {}      # our MPN -> the string LCSC lists it under
    mpn_map = facts.get("mpn_map", {})
    by = {}
    for ref, mpn in mpn_map.items():
        by.setdefault(mpn, []).append(ref)
    res0 = L.check([alias.get(m, m) for m in by], need=need, cache_path=cache_path, log=log)
    res = {m: dict(res0[alias.get(m, m)]) for m in by}
    needs = {}
    for m, item in res.items():
        needs[m] = L.need_for(len(by[m]), (cons.get("bom") or {}).get("quantity_target", 1), src)
        if item.get("row"):
            item["grade"] = L.grade(item["row"], needs[m])
    low = {m: by[m] for m, r in res.items() if r["grade"] == "CN_LOW"}
    turnkey = bool(low) and _turnkey_buy(cons)
    if turnkey:
        from .parts import build_quantity
        qty = build_quantity(cons) or 1
        dm = _dk_mouser_best(low, qty, cache_path)
    out = []
    for mpn, r in sorted(res.items()):
        refs = sorted(by[mpn])
        row = r["row"] or {}
        if r["grade"] == "CN_ABSENT":
            out.append(_f(FAIL, "CN_ABSENT", f"{' '.join(refs)} {mpn}: not in the JLCPCB/LCSC "
                          f"library — consign it or choose a stocked part", refs=refs))
        elif r["grade"] == "CN_NONE":
            out.append(_f(FAIL, "CN_NONE", f"{' '.join(refs)} {mpn}: LCSC {row.get('lcsc')} "
                          f"has 0 stock", refs=refs))
        elif r["grade"] == "CN_LOW":
            lcsc = f"LCSC {row.get('lcsc')} stock {row.get('stock')} < {needs[mpn]}"
            if turnkey and mpn in dm:
                want = len(refs) * qty
                ok = dm[mpn] >= want
                out.append(_f(INFO if ok else WARN, "CN_LOW",
                              f"{' '.join(refs)} {mpn}: " + ("LCSC low (alternate JLCPCB profile only): " if ok else "") + lcsc
                              + f"; DigiKey/Mouser best {dm[mpn]} {'>=' if ok else '<'} {want} at {qty} boards", refs=refs))
            else:
                out.append(_f(WARN, "CN_LOW", f"{' '.join(refs)} {mpn}: {lcsc}", refs=refs))
        elif r["grade"] == "ERR":
            out.append(_f(WARN, "CN_UNCHECKED", f"{' '.join(refs)} {mpn}: LCSC stock not checked: {r.get('why') or 'lookup failed'}",
                          refs=refs))
        # (JLCPCB's basic/extended tier is not reliably exposed by this endpoint
        #  — a known basic 10k resistor comes back "expand" — so no tier INFO)
    return out


# ==========================================================================
# 5. Spec <-> board sync
# ==========================================================================
def check_acid_traps(facts, cons):
    """ACID_TRAP: same-net track junctions acuter than [fab] acid_trap_deg (default
    60). Reads facts["track_segs"]. Junctions of 3+ tracks and track-into-pad
    wedges are not graded (see acidtrap.py)."""
    from fluxplace import acidtrap as AT
    segs = facts.get("track_segs")
    if not segs:
        return []
    deg = C.fab_profile(cons)["acid_trap_deg"]
    juncs = AT.acute_junctions(segs, min_deg=deg)
    if not juncs:
        return []
    worst = min(j["deg"] for j in juncs)
    return [_f(WARN, "ACID_TRAP",
               f"{len(juncs)} acute same-net junction(s) < {deg:g} deg, worst {worst:g} deg; "
               f"first {juncs[0]['net']} {juncs[0]['layer']} at ({juncs[0]['x']:.3f},"
               f"{juncs[0]['y']:.3f}). `drc-fix --acid-traps` chamfers the bare ones",
               refs=[j["net"] for j in juncs[:10]])]


def check_slivers(facts, cons):
    """SLIVER: filled-zone copper narrower than [fab] min_track_mm (a neck the etch
    cannot hold). Off unless [review] slivers = true. Reads facts["zone_polys"]
    (pcbnew backend); the file backend reports INFO "not evaluated"."""
    from fluxplace import acidtrap as AT
    if not ((cons or {}).get("review") or {}).get("slivers"):
        return []                     # off by default: ~17 s per review on a 6-layer board
    if "zone_polys" not in facts:
        return [_f(INFO, "SLIVER",
                   "not evaluated: this fact backend carries no zone outlines "
                   "(the file backend); use the pcbnew backend to grade slivers")]
    polys = facts["zone_polys"]
    if not polys:
        return []
    mn = C.fab_profile(cons)["min_track_mm"]
    sl = AT.slivers(polys, mn)
    if not sl:
        return []
    return [_f(WARN, "SLIVER",
               f"{len(sl)} copper sliver/neck(s) in zone fill narrower than {mn:g} mm; "
               f"first {sl[0]['net']} {sl[0]['layer']} at ({sl[0]['x']:.3f},{sl[0]['y']:.3f})",
               refs=[x["net"] for x in sl[:10]])]


def check_pads(facts):
    """Twin pads (two pads, one number) where only one twin got a net: the
    generator netted the first and left the other floating. SW1 on V1.4 had
    half its pads on nothing and read as a mechanical part."""
    dups = facts.get("dup_bare_pads") or []
    if not dups:
        return []
    return [_f(WARN, "PAD_TWIN_UNNETTED",
               f"{len(dups)} twin pad(s) with no net beside a netted twin: "
               f"{', '.join(f'{r}.{n}' for r, n in dups[:10])} — "
               f"`fluxplace repair --fix-pads`", refs=[r for r, _ in dups])]


def check_via_types(facts, cons):
    """Blind/buried/micro vias on a profile that only quotes through vias:
    a repair/patch/finish pass can pick these up unnoticed (freerouting's
    session import in particular carries whatever via type the router
    chose) and DRC/fab never look at via TYPE, only geometry. FAIL unless
    the constraints explicitly say the fab process supports them
    ([fab] blind_vias / buried_vias / microvias = true)."""
    vias = facts.get("vias") or []
    if not vias:
        from . import hdi as HD
        return HD.check(cons)
    fab = (cons or {}).get("fab", {})
    allowed = {k for k, key in (("blind", "blind_vias"), ("buried", "buried_vias"),
                                ("micro", "microvias")) if fab.get(key)}
    from . import hdi as HD
    own = HD.check(cons, vias)
    allowed |= {s["kind"] for s in HD.structures(cons)[0]}           # a declared structure says the process has it; HD.check compares the sizes
    bad = [v for v in vias if v["type"] != "through" and v["type"] not in allowed]
    if not bad:
        return own
    bad.sort(key=lambda v: (v["net"], v["x"], v["y"]))
    detail = "; ".join(f"{v['net']} ({v['x']:g},{v['y']:g}) {v['layers']}"
                        for v in bad[:10])
    if len(bad) > 10:
        detail += f"; ... {len(bad) - 10} more"
    return own + [_f(FAIL, "VIA_TYPE",
               f"{len(bad)} blind/buried/micro via(s) on a through-via-only "
               f"profile: {detail} — set [fab] blind_vias / buried_vias / "
               f"microvias = true if the quoted fab process supports them, "
               f"else re-route to through vias",
               refs=sorted({v["net"] for v in bad}))]


def _fab_list(items, fmt, limit=10):
    detail = "; ".join(fmt(it) for it in items[:limit])
    if len(items) > limit:
        detail += f"; ... {len(items) - limit} more"
    return detail


def check_fab_capability(facts, cons):
    """Trace/via/drill geometry graded against what the quoted fab process
    can actually build ([fab] in constraints), not against the board's own
    (editable, sometimes wrong) design-rule minimum. Born from PCBWay's
    upload audit rejecting the UTV V1.5 gerbers ("The minimum trace width
    should be no less than 0.1mm") over two 0.09 mm GND stubs: the board's
    own design-rule minimum was 0.088 mm, so DRC, lint and `review`'s
    VIA_TYPE check all judged the copper against a floor looser than the
    fab that would actually build it. Only grades when [fab] is present —
    with no constraints loaded this has no opinion on manufacturability."""
    fab = (cons or {}).get("fab")
    if fab is None:
        return []
    from . import fabcaps as FC
    try:
        fab = C.fab_profile(cons, layers=facts.get("copper_layers"))
    except FC.FabProfileError as e:
        return [_f(FAIL, "FAB_PROFILE_ERROR", str(e))]
    out = []
    hard = fab.get("hard") or {}
    multi = len(fab.get("profiles") or []) > 1

    def _pv(key):
        """' [0.15 mm from pcbway-standard]' when the board targets several fabs, else ''."""
        src = (fab.get("provenance") or {}).get(key)
        return f" [{fab[key]:g} mm from {src}]" if (multi and src) else ""

    if fab.get("vendor") or multi:
        unv = f" (unverified: {'; '.join(fab['unverified'])})" if fab.get("unverified") else ""
        prov = ("; strictest of " + ", ".join(fab["profiles"]) + ": " + "; ".join(
            f"{lbl} {fab[k]:g} mm from {(fab['provenance'] or {}).get(k, '?')}" for lbl, k in (
                ("track", "min_track_mm"), ("space", "min_clearance_mm"), ("drill", "min_drill_mm"),
                ("via ring", "min_annular_mm"), ("via pad", "min_via_dia_mm")) if k in (fab.get("provenance") or {}))) if multi else ""
        out.append(_f(INFO, "FAB_PROFILE", f"{fab['profile']} @ {fab['layers']} copper layers: hard limits track "
                      f"{fab['min_track_mm']:g} / space {fab['min_clearance_mm']:g} / drill {fab['min_drill_mm']:g} / via ring "
                      f"{fab['min_annular_mm']:g} mm{prov}{unv}"))

    for w in fab.get("floor_warns") or []:
        out.append(_f(WARN, "FAB_FLOOR_BELOW_RECOMMENDED", w))

    narrow = sorted(
        (s for s in (facts.get("track_geom") or []) if s["width"] < fab["min_track_mm"]),
        key=lambda s: (s["net"], s["layer"], s["x"], s["y"]))
    if narrow:
        out.append(_f(FAIL, "FAB_MIN_TRACK",
                      f"{len(narrow)} track/arc segment(s) narrower than "
                      f"[fab] min_track_mm={fab['min_track_mm']:g}{_pv('min_track_mm')}: " +
                      _fab_list(narrow, lambda s: f"{s['net']} {s['layer']} "
                                f"{s['width']:g}mm ({s['x']:g},{s['y']:g})"),
                      refs={s["net"] for s in narrow}))

    # vias/PTH are FAILed only below the houses' HARD (reject) values, never the recommended design floors fab[...] carries (k10 rule)
    gr = fab.get("grade") or {}
    g_drill, g_dia, g_ring = (gr.get(k, fab[k]) for k in ("min_drill_mm", "min_via_dia_mm", "min_annular_mm"))
    vias = facts.get("vias") or []
    bad_drill = [v for v in vias if v.get("drill_mm") is not None
                and v["drill_mm"] < g_drill]
    bad_via = [v for v in vias if v.get("dia_mm") is not None
              and v["dia_mm"] < g_dia]
    bad_ann = [v for v in vias if v.get("dia_mm") is not None and v.get("drill_mm") is not None
              and (v["dia_mm"] - v["drill_mm"]) / 2.0 < g_ring - FC.HOUSE_TOL_MM]
    for p in facts.get("pth_pads") or []:
        if p.get("drill_mm") is not None and p["drill_mm"] < g_drill:
            bad_drill.append(p)
        if p.get("dia_mm") is not None and p.get("drill_mm") is not None and \
                (p["dia_mm"] - p["drill_mm"]) / 2.0 < max(g_ring, hard.get("pth_annular_min", 0.0)) - FC.HOUSE_TOL_MM:
            bad_ann.append(p)

    def _via_ref(it):
        return it.get("net") or f"{it.get('ref')}.{it.get('pad')}"

    if bad_drill:
        bad_drill.sort(key=lambda it: (_via_ref(it), it.get("x", 0), it.get("y", 0)))
        out.append(_f(FAIL, "FAB_MIN_DRILL",
                      f"{len(bad_drill)} via/PTH drill(s) narrower than "
                      f"[fab] min_drill_mm={fab['min_drill_mm']:g}{_pv('min_drill_mm')}: " +
                      _fab_list(bad_drill, lambda it: f"{_via_ref(it)} "
                                f"{it['drill_mm']:g}mm ({it.get('x', 0):g},{it.get('y', 0):g})"),
                      refs={_via_ref(it) for it in bad_drill}))
    if bad_via:
        bad_via.sort(key=lambda it: (_via_ref(it), it.get("x", 0), it.get("y", 0)))
        out.append(_f(FAIL, "FAB_MIN_VIA",
                      f"{len(bad_via)} via(s) narrower than "
                      f"[fab] min_via_dia_mm={fab['min_via_dia_mm']:g}{_pv('min_via_dia_mm')}: " +
                      _fab_list(bad_via, lambda it: f"{_via_ref(it)} "
                                f"{it['dia_mm']:g}mm ({it.get('x', 0):g},{it.get('y', 0):g})"),
                      refs={_via_ref(it) for it in bad_via}))
    if bad_ann:
        bad_ann.sort(key=lambda it: (_via_ref(it), it.get("x", 0), it.get("y", 0)))
        out.append(_f(FAIL, "FAB_MIN_ANNULAR",
                      f"{len(bad_ann)} via/PTH annular ring(s) narrower than "
                      f"[fab] min_annular_mm={fab['min_annular_mm']:g}{_pv('min_annular_mm')}: " +
                      _fab_list(bad_ann, lambda it: f"{_via_ref(it)} "
                                f"{(it['dia_mm'] - it['drill_mm']) / 2.0:g}mm "
                                f"({it.get('x', 0):g},{it.get('y', 0):g})"),
                      refs={_via_ref(it) for it in bad_ann}))

    dm = facts.get("design_min") or {}
    pairs = (("track_mm", "min_track_mm"), ("via_mm", "min_via_dia_mm"),
             ("drill_mm", "min_drill_mm"), ("clearance_mm", "min_clearance_mm"))
    below = {k: (dm[k], fab[fk]) for k, fk in pairs
             if dm.get(k) is not None and dm[k] < fab[fk]}
    profile = fab.get("profile") or "quoted fab"
    if below:
        detail = "; ".join(f"{k} {have:g} < {need:g}" for k, (have, need) in sorted(below.items()))
        out.append(_f(WARN, "FAB_DESIGN_RULE_BELOW_PROFILE",
                      f"board design-rule minimum(s) looser than the {profile} "
                      f"profile: {detail} — this is what lets a repair/patch "
                      f"pass draw copper the fab will then reject; tighten "
                      f"Board Setup > Design Rules or raise [fab] min_*"))
    elif dm:
        out.append(_f(INFO, "FAB_DESIGN_RULE_OK",
                      f"board design-rule minimums meet the {profile} profile"))
    return out


def check_spec_sync(facts, spec, size_tol_mm=2.0):
    out = []
    if not spec:
        return out
    b = spec.get("board", {})
    w, h = facts.get("size_mm", (None, None))
    if w and b.get("width_mm") and b.get("height_mm"):
        sw, sh = float(b["width_mm"]), float(b["height_mm"])
        same = (abs(sw - w) <= size_tol_mm and abs(sh - h) <= size_tol_mm)
        swapped = (abs(sh - w) <= size_tol_mm and abs(sw - h) <= size_tol_mm)
        if not (same or swapped):
            out.append(_f(FAIL, "SPEC_SIZE_MISMATCH",
                          f"spec says {sw:g} x {sh:g} mm, Edge.Cuts is "
                          f"{w:.1f} x {h:.1f} mm — update the spec or the outline"))
    if b.get("layer_count") and facts.get("copper_layers"):
        if int(b["layer_count"]) != int(facts["copper_layers"]):
            out.append(_f(FAIL, "SPEC_LAYER_MISMATCH",
                          f"spec says {b['layer_count']} layers, board has "
                          f"{facts['copper_layers']}"))
    srefs = {c["ref"] for c in spec.get("components", [])}
    # Deliberately NOT `not p.get("mech")`: is_mechanical() also exempts a
    # mounting hole/fiducial/test point whose pad carries a net (MH1-4/MK1-4
    # tied to GND for chassis bonding) from the models/sourcing/temperature
    # checks — but the spec documents those refs as components too, so
    # spec-sync compares against "has any net at all", the pre-2026-09-06
    # rule, not the broader mechanical exemption.
    brefs = {r for r, p in facts["parts"].items()
             if any((p.get("pads") or {}).values()) and not r.startswith("__")}
    # a spec component without copper (a plugged-in module, a screw) is on the board as a pad-less footprint: present, not "only in spec"
    only_spec, only_board = sorted(srefs - brefs - set(facts["parts"])), sorted(brefs - srefs)
    if only_spec or only_board:
        out.append(_f(FAIL, "SPEC_COMPONENT_MISMATCH",
                      f"components differ: only in spec {only_spec[:8]}, "
                      f"only on board {only_board[:8]}",
                      refs=only_spec + only_board))
    return out


# ==========================================================================
# 6. Electrical margins the schematic cannot show
# ==========================================================================
def _bulk_uF(facts, rail):
    total = 0.0
    refs = []
    for ref, p in facts["parts"].items():
        if not ref.startswith("C"):
            continue
        nets = set(p.get("pads", {}).values())
        if nets == {rail, "GND"}:
            v = parse_value(p.get("value", ""), "F")
            if v:
                total += v * 1e6
                refs.append(ref)
    return total, refs


def check_power(facts, cons):
    out = []
    for rail, rule in (cons or {}).get("power", {}).items():
        need_ms = rule.get("holdup_ms")
        if need_ms is None:
            continue
        v0 = float(rule.get("nominal_v", 0) or 0)
        vmin = float(rule.get("min_v", 0) or 0)
        load = float(rule.get("load_a", 0) or 0)
        if not (v0 and vmin and load) or vmin >= v0:
            out.append(_f(WARN, "HOLDUP_UNDERSPECIFIED",
                          f"{rail}: holdup_ms needs nominal_v, min_v and load_a"))
            continue
        uF, refs = _bulk_uF(facts, rail)
        t_ms = (uF * 1e-6) * (v0 - vmin) / load * 1e3
        if t_ms < float(need_ms):
            need_uF = float(need_ms) * 1e-3 * load / (v0 - vmin) * 1e6
            out.append(_f(FAIL, "HOLDUP_SHORT",
                          f"{rail}: {uF:.0f} uF ({', '.join(refs) or 'no bulk'}) "
                          f"holds {v0:g}->{vmin:g} V at {load:g} A for "
                          f"{t_ms:.2f} ms; spec asks {need_ms:g} ms "
                          f"(needs ~{need_uF:.0f} uF, or a different requirement)",
                          refs=refs))
    prot = (cons or {}).get("protection", {})
    if prot:
        clamp = prot.get("clamp_v")
        tvs = prot.get("tvs_ref")
        if clamp is None and tvs:
            mpn = facts.get("mpn_map", {}).get(tvs)
            clamp = ((facts.get("partdata") or {}).get(mpn) or {}).get("clamp_v")
        down = prot.get("downstream_max_v")
        if clamp and down:
            margin = 100.0 * (float(down) - float(clamp)) / float(down)
            if margin < 0:
                out.append(_f(FAIL, "TVS_MARGIN",
                              f"{tvs or 'TVS'} clamps at {clamp:g} V above the "
                              f"{down:g} V downstream rating", refs=[tvs] if tvs else []))
            elif margin < float(prot.get("min_margin_pct", 15)):
                out.append(_f(WARN, "TVS_MARGIN",
                              f"{tvs or 'TVS'} clamps at {clamp:g} V vs {down:g} V "
                              f"downstream — {margin:.0f}% margin (want "
                              f">= {prot.get('min_margin_pct', 15)}%)",
                              refs=[tvs] if tvs else []))
        elif tvs and not clamp:
            out.append(_f(WARN, "TVS_UNCHECKED",
                          f"{tvs}: no clamp voltage (set protection.clamp_v or "
                          f"let the distributor data supply it)", refs=[tvs]))
    return out


# ==========================================================================
# 7. Environment
# ==========================================================================
def check_env(facts, cons):
    env = C.env_profile(cons or {})
    if not env:
        return [_f(WARN, "ENV_UNDEFINED",
                   "no [env] profile — temperature, vibration, moisture and "
                   "transient class are unknown, so nothing can be derated. "
                   "Run `fluxplace intake` or add [env] to the constraints")]
    out = []
    if env.get("vibration") == "high":
        for ref, p in facts["parts"].items():
            fp = p.get("footprint", "").upper()
            if "PINHEADER" in fp or "PIN_HEADER" in fp:
                out.append(_f(WARN, "ENV_VIBRATION_HEADER",
                              f"{ref}: friction-fit header on a high-vibration "
                              f"product", refs=[ref]))
    if env.get("moisture") in ("condensing", "wet", "outdoor"):
        out.append(_f(INFO, "ENV_MOISTURE",
                      "moisture exposure declared — conformal coat, sealed "
                      "connectors and no exposed test points on the fab brief"))
    return out


# ==========================================================================
# 9. The spec's nets against the copper, pad by pad
# ==========================================================================
def _spec_pads(comp, pin, pads):
    """Pad numbers a spec pin names: through the component's pinmap when it
    has one, else the pin taken as a pad number. [] when neither resolves."""
    pm = (comp or {}).get("pinmap") or {}
    v = pm.get(pin, pin)
    cand = [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])]
    return [c for c in cand if c in pads]


def _spec_wiring(parts, net_pads, nets, comps):
    """Declared-but-unwired: a pad the spec puts on net N whose board net is not N. Wired-but-undeclared: a pad on board
    net N that spec net N does not list (only nets the spec declares; a part the board lacks is SPEC_COMPONENT_MISMATCH)."""
    def listed(items):
        return ", ".join(items[:8]) + (f" (+{len(items) - 8})" if len(items) > 8 else "")

    out = []
    for name, pins in sorted(nets.items()):
        declared, complete = set(), True
        for ref, pin in pins:
            p = parts.get(ref)
            got = _spec_pads(comps.get(ref), str(pin), p["pads"]) if p else []
            complete &= bool(got)               # an unresolved pin is SPEC_PIN_UNRESOLVED's; the net is not fully known
            declared.update((ref, pad) for pad in got)
        bad = sorted(f"{r}.{pd} ({parts[r]['pads'][pd] or 'NO NET'})" for r, pd in declared if parts[r]["pads"][pd] != name)
        if bad:
            out.append(_f(FAIL, "SPEC_DECLARED_UNWIRED", f"{name}: spec pins not on this net on the board: {listed(bad)}",
                          refs=sorted({b.split(".")[0] for b in bad})))
        if not complete:
            continue
        extra = sorted(f"{r}.{pd}" for r, pd in map(tuple, net_pads.get(name, ())) if (r, pd) not in declared and r in comps)
        if extra:
            out.append(_f(FAIL, "SPEC_WIRED_UNDECLARED", f"{name}: board pads on this net that the spec does not list: {listed(extra)}",
                          refs=sorted({e.split(".")[0] for e in extra})))
    return out


def check_spec_nets(facts, spec):
    """DRC proves the copper matches the board's OWN netlist. It cannot see a
    pad that was never put on its net: a one-pad net has no ratsnest edge
    (utv-comms V1.5 IMU_INT1 — J10.24 carried no net, DRC read 0 unconnected,
    the interrupt line reached nothing). This compares every spec net to the
    pads, and flags any named board net that lands on a single pad."""
    out = []
    parts = facts["parts"]
    for net, pads in sorted((facts.get("net_pads") or {}).items()):
        uniq = sorted(set(map(tuple, pads)))
        if len(uniq) == 1 and not net.lower().startswith("unconnected-"):
            ref, num = uniq[0]
            out.append(_f(FAIL, "NET_SINGLE_PAD",
                          f"{net}: only {ref}.{num} is on it — a one-pad net has "
                          f"no ratsnest edge, DRC will not report it open",
                          refs=[ref]))
    if not spec:
        return out
    comps = {c["ref"]: c for c in spec.get("components", [])}
    nets = spec.get("nets") or {}
    if isinstance(nets, list):
        nets = {n.get("name"): n.get("pins", []) for n in nets}
    unresolved = []
    for name, pins in sorted(nets.items()):
        groups = {}
        for ref, pin in pins:
            p = parts.get(ref)
            if not p:
                continue                    # SPEC_COMPONENT_MISMATCH owns this
            got = _spec_pads(comps.get(ref), str(pin), p["pads"])
            if not got:
                unresolved.append(f"{ref}.{pin}")
                continue
            for pad in got:
                groups.setdefault(p["pads"][pad] or "", []).append(f"{ref}.{pad}")
        if len(groups) > 1 or "" in groups:
            desc = "; ".join(
                f"{'NO NET' if not n else n}: {', '.join(sorted(v)[:6])}"
                for n, v in sorted(groups.items(), key=lambda kv: -len(kv[1])))
            out.append(_f(FAIL, "SPEC_NET_SPLIT",
                          f"{name}: the spec ties these pads together, the board "
                          f"has them on different nets — {desc}",
                          refs=sorted({x.split('.')[0] for v in groups.values() for x in v})))
    out += _spec_wiring(parts, facts.get("net_pads") or {}, nets, comps)
    if unresolved:
        out.append(_f(WARN, "SPEC_PIN_UNRESOLVED",
                      f"{len(unresolved)} spec pin(s) match no pad and no pinmap "
                      f"entry, so their nets were not checked: "
                      f"{', '.join(unresolved[:10])}",
                      refs=sorted({u.split('.')[0] for u in unresolved})))
    return out


def check_part_entry(facts, spec, cons, partdata, ds_dir):
    """The part-entry gate (parts.py): MPN in value text, manufacturer, pinmap_source, package vs footprint, generic passives."""
    if not spec:
        return []
    from . import parts as P
    ds_dir = P.resolve_dir(ds_dir, [facts.get("board_path")])
    return [_f(x["level"], x["code"], x["msg"], refs=x["refs"]) for x in P.review_findings(spec, cons, facts, ds_dir, partdata)]


def check_magnetics(facts, spec, cons=None):
    """LAN magnetics channels against the datasheet pin table (magnetics.py)."""
    from . import pingroups as PG
    return PG.check(facts["parts"], facts.get("net_pads") or {}, spec, cons)     # magnetics profile + generic pin_groups


# ==========================================================================
# 10. Mechanical contracts: keep-outs and locked positions
# ==========================================================================
def _glob_any(ref, patterns):
    import fnmatch
    return any(fnmatch.fnmatchcase(ref, p) for p in patterns or ())


def _height_mm(data):
    """Seated height from distributor parameters, mm, or None."""
    raw = (data or {}).get("raw_params") or {}
    for k in ("Height - Seated (Max)", "Height (Max)", "Thickness (Max)", "Height"):
        m = re.search(r"([0-9.]+)\s*mm", str(raw.get(k, "")))
        if m:
            return float(m.group(1))
    return None


def check_preroute(facts, spec, cons):
    """The pre-route gate (preroute.py) as review FAILs: NET_OVER_BUDGET,
    SUPPORT_PART_FAR, ANCHOR_MISORIENTED, PIN_ESCAPE_BLOCKED, KEEPOUT_TRAPPED,
    CONGESTION (+ RATSNEST_CROSSINGS WARN). Waivable with `[review] waive`.
    Off with `[preroute] enabled = false`; skipped when the board file is
    not readable (synthetic facts)."""
    path = facts.get("board_path") or facts.get("board")
    if not isinstance(path, str) or not os.path.isfile(path) or (
            (cons or {}).get("preroute", {}) or {}).get("enabled", True) is False:
        return []
    from . import routediag as RD
    from . import preroute as PR
    try:
        found, _ = PR.run(RD.load(path), cons, spec, waivers=(), collide=True, surface=PR.surface_pins(path))
    except Exception as e:           # a gate that cannot run must say so, not crash the review
        return [_f(WARN, "PREROUTE_UNAVAILABLE", f"pre-route checks could not run: {e}")]
    out = [dict(_f(x["level"], x["code"], x["msg"], refs=x["refs"]), **{k: x[k] for k in ("relevance", "pair_nets", "not_run") if x.get(k)})
           for x in found]
    codes = {f["code"] for f in out}
    try:                                                 # the coarse-route estimate predicts routing: on a routed board it is information
        B = RD.load(path)
        from . import routeconn as RC
        info, escaped = set(), set()
        if "CONGESTION" in codes and PR.is_routed(B):
            info.add("CONGESTION")
        if "RATSNEST_CROSSINGS" in codes and not any(v > 0 for v in RC.open_by_net(path).values()):      # a placement metric: meaningless once nothing is open
            info.add("RATSNEST_CROSSINGS")
        blocked = [f for f in out if f.get("pair_nets")]
        if blocked and PR.is_routed(B):                  # the apron is room to route in: a pair that has its copper did leave its pins
            opens = RC.open_by_net(path)
            escaped = {id(f) for f in blocked if not any(opens.get(n, 0) for n in f["pair_nets"])}
    except Exception:                                    # noqa: BLE001
        info, escaped = set(), set()
    for f in out:
        if f["code"] in info or id(f) in escaped:
            f["level"], f["msg"] = INFO, "(routed board: information) " + f["msg"]
    return out


def check_elec(spec, cons, ds_dir, mpn_map=None):
    """SUPPLY_RANGE / SOURCE_OVERLOAD / CONTACT_CURRENT / FUSE_SIZING / PIN_STRAP / CAP_VOLTAGE_MARGIN (elec.py): datasheet facts against
    the spec netlist and [power.*]; ELEC_NOT_EVALUATED (INFO) names every part or rail that had no data."""
    from . import elec as EL
    return [_f(x["level"], x["code"], x["msg"], refs=x["refs"]) for x in EL.check_spec(spec, cons, ds_dir, mpn_map)]


def check_control_pins(spec, cons, ds_dir=None, mpn_map=None):
    """CONTROL_PIN_* / OPEN_DRAIN_NO_PULLUP / INPUT_UNDRIVEN (WARN; defaults and datasheet-settled nets INFO): lint.control_pins
    on the spec netlist with the parts' `pin_io` datasheet facts, relevance electrical. Off with `[review] control_pins = false`."""
    if not spec or not spec.get("nets") or ((cons or {}).get("review") or {}).get("control_pins", True) is False:
        return []
    from . import lint as L, elec as EL
    lv = {"error": FAIL, "warning": WARN, "info": INFO}
    facts = EL.load_facts(ds_dir) if ds_dir else {}
    pin_facts = {}
    for c in spec.get("components", []):
        fx = facts.get(c.get("mpn") or (mpn_map or {}).get(c["ref"])) or {}
        if fx.get("pin_io"):
            pin_facts[c["ref"]] = {"value": fx["pin_io"], "source": fx["_src"]["pin_io"]}
    return [dict(_f(lv[x["severity"]], x["code"].upper().replace("-", "_"), x["msg"], refs=x["refs"]), relevance=["electrical"])
            for x in L.control_pins(spec, cons, pin_facts=pin_facts)]


def check_open(facts, cons):
    """UNROUTED (FAIL per open connection) and STALE_FILL (FAIL): opengate.py. Off with `[review] open_gate = false`;
    skipped when the board file is not readable (synthetic facts)."""
    path = facts.get("board_path") or facts.get("board")
    if not isinstance(path, str) or not os.path.isfile(path) or ((cons or {}).get("review", {}) or {}).get("open_gate", True) is False:
        return []
    from . import opengate as OG
    try:
        return [_f(x["level"], x["code"], x["msg"], refs=x["refs"]) for x in OG.findings(OG.measure(path))]
    except Exception as e:
        return [_f(WARN, "UNROUTED_UNAVAILABLE", f"open-connection check could not run: {e}")]


def check_keepouts(facts, cons):
    """[[keepout]] regions: no component body on the named side, or none
    taller than max_height_mm. Born from utv-comms V1.5, where 25 parts sat
    under the CM5 inside a 1.5 mm mezzanine gap and every gate was green —
    courtyard DRC cannot see a module that is a second model on a connector.

        [[keepout]]
        name = "under CM5"
        side = "B"                     # F | B | both
        rect = [5.0, 2.0, 60.0, 42.0]  # x0, y0, x1, y1 mm — or:
        around = ["MK1", "MK2", "MK3", "MK4"]   # bbox of these refs' origins
        margin_mm = 0.5
        allow = ["J10", "J11", "MK*"]
        max_height_mm = 0.6            # optional: shorter parts may stay
    """
    out = []
    parts = facts["parts"]
    mpn_of = facts.get("mpn_map", {})
    partdata = facts.get("partdata") or {}
    for i, k in enumerate((cons or {}).get("keepout", []) or []):
        name = k.get("name", f"keepout {i + 1}")
        rect = k.get("rect")
        if not rect and k.get("around"):
            pts = [parts[r]["pos"] for r in parts
                   if _glob_any(r, k["around"]) and parts[r].get("pos")]
            if len(pts) >= 2:
                rect = [min(p[0] for p in pts), min(p[1] for p in pts),
                        max(p[0] for p in pts), max(p[1] for p in pts)]
        if not rect:
            out.append(_f(WARN, "KEEPOUT_UNDEFINED",
                          f"{name}: no rect and `around` resolved to fewer than "
                          f"two footprints — the keep-out checks nothing"))
            continue
        m = float(k.get("margin_mm", 0.0))
        x0, y0, x1, y1 = rect[0] - m, rect[1] - m, rect[2] + m, rect[3] + m
        side = str(k.get("side", "both")).upper()[:1]
        hmax = k.get("max_height_mm")
        for ref in sorted(parts):
            p = parts[ref]
            bb = p.get("bbox")
            if not bb or _glob_any(ref, k.get("allow")):
                continue
            if side in ("F", "B") and p.get("side") != side:
                continue
            if bb[2] <= x0 or bb[0] >= x1 or bb[3] <= y0 or bb[1] >= y1:
                continue
            if hmax is not None:
                h = _height_mm(partdata.get(mpn_of.get(ref)))
                if h is not None and h <= float(hmax):
                    continue
                why = (f"{h:g} mm tall, limit {float(hmax):g} mm" if h is not None
                       else f"height unknown, limit {float(hmax):g} mm")
            else:
                why = "no components allowed"
            out.append(_f(FAIL, "KEEPOUT_COMPONENT",
                          f"{ref} ({p.get('value', '')}) is inside '{name}' on "
                          f"{p.get('side', '?')}.Cu — {why}", refs=[ref]))
    return out


def check_locks(facts, cons):
    """[lock.at] REF = [x, y] (optionally [x, y, "F"|"B"]): footprints the
    enclosure fixes — bolt pattern, panel connectors, light pipe — must be
    exactly there. A layout pass that nudges a mounting hole passes DRC."""
    out = []
    lock = (cons or {}).get("lock") or {}
    tol = float(lock.get("tol_mm", 0.01))
    for ref, want in sorted((lock.get("at") or {}).items()):
        p = facts["parts"].get(ref)
        if not p or not p.get("pos"):
            out.append(_f(FAIL, "LOCK_MISSING",
                          f"{ref}: locked at ({want[0]:g}, {want[1]:g}) but not on "
                          f"the board", refs=[ref]))
            continue
        x, y = p["pos"]
        if abs(x - want[0]) > tol or abs(y - want[1]) > tol or (
                len(want) > 2 and p.get("side") != str(want[2]).upper()[:1]):
            out.append(_f(FAIL, "LOCK_MOVED",
                          f"{ref}: locked at ({want[0]:g}, {want[1]:g}), found at "
                          f"({x:g}, {y:g}) on {p.get('side', '?')}.Cu "
                          f"(tolerance {tol:g} mm)", refs=[ref]))
    return out


def check_pins(facts, cons=None):
    """PIN_RELEASED (WARN) per pinned unit the placement step released and moved (decision list in `<board>.pins.json`, written
    by `floorplan`; pins.py), PIN_CONFLICT (FAIL) per collision between two explicit pins it could not resolve."""
    import json
    path = facts.get("board_path") or facts.get("board")
    if not path:
        return []
    f = os.path.splitext(path)[0] + ".pins.json"
    if not os.path.exists(f):
        return []
    try:
        rec = json.load(open(f))
    except (OSError, ValueError):
        return []
    out = []
    for d in rec.get("decisions", []):
        a, b = d["from"], d["to"]
        out.append(_f(WARN, "PIN_RELEASED",
                      f"{d['anchor']}{' (+' + ', '.join(r for r in d['unit'] if r != d['anchor']) + ')' if len(d['unit']) > 1 else ''} "
                      f"released from its pin and moved ({a[0]:g}, {a[1]:g}) -> ({b[0]:g}, {b[1]:g}) = {d['distance']:g} mm: {d['why']}; "
                      f"update the lock / fixed list to make it permanent", refs=d["unit"]))
    for u in rec.get("unresolved", []):
        out.append(_f(FAIL, "PIN_CONFLICT", f"{', '.join(u['a'])} x {', '.join(u['b'])}: two pins collide and cannot be ranked",
                      refs=list(u["a"]) + list(u["b"])))
    return out


def check_sheet(facts, cons):
    """SHEET_OFF_PAGE: the board outline must sit inside the drawing sheet's
    usable area (10 mm frame + 5 mm) and clear of the title block — otherwise
    the board opens half outside the page frame. WARN; FAIL with
    `[sheet] enforce = true`. Silent when fitted or when the facts carry no
    page. No Edge.Cuts: the footprint extents stand in (and the message says
    so). Fix: `fluxplace fit-sheet`."""
    from . import sheet as SH
    pg = facts.get("page")
    if not pg:
        return []
    bb, src = facts.get("outline_bbox"), "outline"
    if not bb:
        boxes = [p["bbox"] for p in facts.get("parts", {}).values() if p.get("bbox")]
        if not boxes:
            return []
        bb = [min(b[0] for b in boxes), min(b[1] for b in boxes),
              max(b[2] for b in boxes), max(b[3] for b in boxes)]
        src = "footprint extents (no Edge.Cuts)"
    w, h = pg["w_mm"], pg["h_mm"]
    if not SH.off_sheet(bb, w, h):
        return []
    area, tb = SH.usable(w, h)
    why = ("overlaps the title block" if SH.overlaps_title_block(bb, w, h) and
           bb[0] >= area[0] and bb[1] >= area[1] and bb[2] <= area[2] and bb[3] <= area[3]
           else "is outside the usable area")
    enforce = bool(((cons or {}).get("sheet") or {}).get("enforce", False))
    return [_f(FAIL if enforce else WARN, "SHEET_OFF_PAGE",
               f"board {src} x {bb[0]:.1f}..{bb[2]:.1f}, y {bb[1]:.1f}..{bb[3]:.1f} mm "
               f"{why} on {pg['paper']} {w:g} x {h:g} mm (usable x {area[0]:g}..{area[2]:g}, "
               f"y {area[1]:g}..{area[3]:g}; title block from x {tb[0]:g}, y {tb[1]:g}) "
               f"— run `fluxplace fit-sheet`")]


def check_title_block(facts, cons, spec=None, stage="review"):
    """TITLEBLOCK_EMPTY (title or revision missing; WARN, FAIL at fab/deliver/pcbway) and
    TITLEBLOCK_REV_STALE (revision disagrees with the resolved board version; FAIL). Silent
    without a title block in the facts. Fix: `fluxplace title-block`. See titleblock.py."""
    from . import titleblock as TB
    tb = facts.get("title_block")
    if tb is None:
        return []
    return [_f(f["level"], f["code"], f["msg"]) for f in
            TB.findings(tb, facts.get("board_path"), cons, spec, stage)]


def lock_toml(facts, patterns):
    """A [lock.at] block for the footprints matching `patterns`, from the
    board as it stands — the baseline a later revision must keep."""
    rows = ["[lock]", "tol_mm = 0.01", "", "[lock.at]"]
    for ref in sorted(facts["parts"]):
        p = facts["parts"][ref]
        if _glob_any(ref, patterns) and p.get("pos"):
            rows.append(f'{ref} = [{p["pos"][0]:g}, {p["pos"][1]:g}, "{p.get("side", "F")}"]')
    return "\n".join(rows) + "\n"


# ==========================================================================
# 11. Part-selection policy
# ==========================================================================
_CHIP_SIZES = ["01005", "0201", "0402", "0603", "0805", "1206", "1210",
               "1812", "2010", "2512"]
_CHIP_RE = re.compile(r"_(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)_\d{4}Metric")


SOURCING_CODES = ("SOURCING_NOT_AVAILABLE", "SOURCING_WAIVED", "PART_NRND", "BOM_COST", "BOM_COST_OVER_TARGET")


def check_sourcing(facts, cons, spec, cache_path=None, stock=None):
    """`[sourcing] require_stock` / `[bom] cost_target_usd`: the parts gate's availability, lifecycle and cost findings (parts.run),
    graded on the distributors' stock at refs x [bom] quantity_target.  Silent unless one of the keys is set (it asks the distributors,
    from the cache when fresh).  `stock` injects the lookup (tests)."""
    from . import parts as P
    if not spec or not (((cons or {}).get("sourcing") or {}).get("require_stock") or ((cons or {}).get("bom") or {}).get("cost_target_usd")):
        return []
    mm = facts.get("mpn_map") or {}
    if stock is None:
        refs = {}
        for c in spec.get("components", []):
            m = c.get("mpn") or mm.get(c.get("ref"))
            if m and not c.get("dnp"):
                refs.setdefault(m, []).append(c["ref"])
        alts = {a: r for m, al in P.settings(cons)["alternates"].items() for a in al for r in [refs.get(m)] if r}
        stock = P.fetch_stock(set(refs) | set(alts), need=P.settings(cons)["need"], cache_dir=os.path.dirname(cache_path) if cache_path else None,
                              refs={**alts, **refs}, qty=P.build_quantity(cons))
        for a in set(alts) - set(refs):
            (stock or {}).get(a, {})["alt"] = True
    if stock is None:
        return [_f(WARN, "SOURCING_UNCHECKED", "require_stock / cost_target_usd set but the distributors could not be asked (offline or no credentials)")]
    res = P.run(spec, cons, facts=facts, mpn_map=mm, data={}, stock=stock)
    return [_f(f["level"], f["code"], f["msg"], refs=f["refs"]) for f in res["findings"] if f["code"] in SOURCING_CODES or f["code"] == "PART_NO_STOCK"]


def check_bom(facts, cons, spec=None):
    """[bom] — part-count budgets. Silent unless the constraints have a `[bom]`
    table and the review was given --spec. Returns only the budget findings
    plus one INFO line; the candidate list is `fluxplace bom-opt`."""
    if (cons or {}).get("bom") is None or not spec:
        return []
    res = BO.analyze(spec.get("components", []), spec.get("nets", {}),
                     facts.get("mpn_map"), cons)
    s = res["summary"]
    out = [f for f in res["findings"] if f["level"] in (FAIL, WARN)]
    k = sum(f["code"] in BO.SAVINGS_CODES for f in res["findings"])
    out.append(_f(INFO, "BOM_SUMMARY",
                  f"{s['fitted_parts']} fitted parts, {s['unique_parts']} part numbers; "
                  f"run `fluxplace bom-opt` for {k} reduction candidates"))
    return out


def _is_aec(data):
    raw = (data or {}).get("raw_params") or {}
    blob = " ".join(f"{k} {v}" for k, v in raw.items()) + " " + str(
        (data or {}).get("description", ""))
    if re.search(r"AEC-?Q\d{3}", blob, re.I):
        return True
    return str(raw.get("Grade", "")).strip().lower() == "automotive"


def check_policy(facts, cons):
    """[policy] — house rules for part selection, checked on every part:

        [policy]
        grade = "automotive"                       # WARN on a non-AEC part
        mlcc_dielectrics = ["X7R", "X7S", "C0G"]   # FAIL on anything else
        passive_max = "0402"                       # WARN on a larger R/C/L/FB chip
        exempt = ["M1", "J*"]                      # refs the policy skips

    A deliberate exception is a `[review] waive` entry with its reason."""
    pol = (cons or {}).get("policy") or {}
    if not pol:
        return []
    out = []
    parts = facts["parts"]
    mpn_of = facts.get("mpn_map", {})
    partdata = facts.get("partdata") or {}
    allowed = [d.upper() for d in pol.get("mlcc_dielectrics", [])]
    pmax = str(pol.get("passive_max", ""))
    want_aec = str(pol.get("grade", "")).lower() == "automotive"
    nodata = []
    for ref in sorted(parts):
        p = parts[ref]
        if p.get("mech") or _glob_any(ref, pol.get("exempt")):
            continue
        mpn = mpn_of.get(ref)
        data = partdata.get(mpn) if mpn else None
        m = _CHIP_RE.search(p.get("footprint", ""))
        if pmax in _CHIP_SIZES and m and re.match(r"(R|C|L|FB)\d", ref):
            if _CHIP_SIZES.index(m.group(1)) > _CHIP_SIZES.index(pmax):
                out.append(_f(WARN, "POLICY_PASSIVE_SIZE",
                              f"{ref} ({p.get('value', '')}) is {m.group(1)}, policy "
                              f"default is {pmax} or smaller — shrink it or waive "
                              f"with the reason (voltage, power, pulse rating)",
                              refs=[ref]))
        if not (want_aec or allowed):
            continue
        if not data:
            nodata.append(ref)
            continue
        raw = data.get("raw_params") or {}
        tc = str(raw.get("Temperature Coefficient") or raw.get("Dielectric") or "").upper()
        if allowed and ref.startswith("C") and re.match(r"[A-Z]\d[A-Z]|C0G|NP0", tc):
            if not any(a in tc for a in allowed):
                out.append(_f(FAIL, "POLICY_DIELECTRIC",
                              f"{ref} {mpn}: {tc} dielectric, policy allows "
                              f"{', '.join(allowed)}", refs=[ref]))
        if want_aec and not _is_aec(data):
            out.append(_f(WARN, "POLICY_NOT_AEC",
                          f"{ref} {mpn}: no AEC-Q qualification in the distributor "
                          f"data — pick the automotive part or waive with the reason",
                          refs=[ref]))
    if nodata:
        out.append(_f(INFO, "POLICY_UNCHECKED",
                      f"{len(nodata)} part(s) have no distributor data, so grade "
                      f"and dielectric were not checked: {', '.join(nodata[:12])}",
                      refs=nodata))
    return out


# ==========================================================================
# run / summarize
# ==========================================================================
def check_silk(facts, cons, spec=None):
    """SILK_* findings (see fluxplace/silk.py). Skipped without a board path, with `[silk] enabled = false`,
    or when pcbnew is unavailable (one INFO). Waive with `[review] waive`."""
    path = facts.get("board_path") or facts.get("board")
    if not path or not isinstance(path, str) or not os.path.isfile(path):
        return []
    from . import silk as SK
    cfg = SK.settings(cons)
    if not cfg["enabled"]:
        return []
    try:
        sc, cfg = SK.prepare(path, cons, spec)
    except (RuntimeError, OSError, ValueError) as e:
        return [_f(INFO, "SILK_SKIPPED", f"silkscreen check not run: {e}")]
    return [_f(f["level"], f["code"], f["msg"], f["refs"]) for f in SK.check(sc, cfg)]


def _waived(fnd, waivers):
    """A waiver never applies to a footprint defect (FP_* / LANDPATTERN_*): fpcheck.REFUSED says why. Nor to a check that could not
    run ("not_run"): nobody has seen what it would have found."""
    from . import fpcheck as FC
    if FC.is_geometry(fnd["code"]) or fnd.get("not_run"):
        return False
    for w in waivers or ():
        code, _, rx = w.partition(":")
        if fnd["code"] != code:
            continue
        if not rx or re.search(rx, fnd["msg"]) or any(
                re.search(rx, r) for r in fnd.get("refs", [])):
            return True
    return False


def check_blocks(facts, spec, cons):
    """BLOCK_SCATTERED (fluxplace/blocks.py): a functional block split across regions with another block between.
    INFO; WARN when `[placement] use_blocks` is on."""
    from . import blocks as BK, routediag as RD
    from .preroute import _f
    path = facts.get("board_path") or facts.get("board")
    if not isinstance(path, str) or not os.path.isfile(path):
        return []
    try:
        B = RD.load(path)
        # the same membership as the `blocks` command: a spec path is passed through
        inv = BK.of_board(B, cons, spec if isinstance(spec, str) else None)
    except BK.BlockError as e:
        return [_f("WARN", "BLOCK_CONFIG", f"[blocks] clash, block membership unresolved: {e}")]
    except (OSError, ValueError):
        return []
    level = "WARN" if ((cons or {}).get("placement") or {}).get("use_blocks") else "INFO"
    return BK.check(B, inv, level)


def apply_constraint_stackup(facts, cons):
    """When the constraints name the stackup ([stackup] profile = "template" or [[stackup.layers]]), THAT is the stack every
    impedance / delay / copper-weight check uses (zgeom.resolve_stack order). -> (facts, [findings]); the findings say when
    the stackup stored in the board file differs from it (the board must then be re-stamped: `fluxplace stackup-define`)."""
    sc = (cons or {}).get("stackup") or {}
    if not (sc.get("profile") or sc.get("layers")):
        return facts, []
    from . import zgeom as ZG
    rows, planes, src = ZG.resolve_stack(cons)
    if not rows:
        return facts, []
    facts = dict(facts)
    board_rows = list(facts.get("stackup") or [])
    facts["stackup"] = rows
    if planes:
        facts["plane_layers"] = planes
    facts["stackup_source"] = src
    out = []

    def sig(rr):
        return [(round(float(r.get("thickness") or 0), 3), "cu" if r.get("type") == "copper" else "d") for r in rr]
    if board_rows and len(sig(board_rows)) == len(sig(rows)):
        diff = [i for i, (a, b) in enumerate(zip(sig(board_rows), sig(rows)))
                if a[1] != b[1] or abs(a[0] - b[0]) > max(0.005, 0.05 * b[0])]
    else:
        diff = list(range(max(len(board_rows), len(rows)))) if board_rows else []
    if diff:
        out.append(_f(WARN, "STACKUP_BOARD_MISMATCH",
                      f"the stackup stored in the board file differs from the constraints' {src} in {len(diff)} of {len(rows)} "
                      "layers (copper weight or dielectric thickness): impedance, delay and copper weights are computed from the "
                      "constraints; the board's own stackup (what KiCad exports to the fab) must be re-stamped to match "
                      "(fluxplace stackup-define)"))
    return facts, out


def run(facts, spec=None, cons=None, partdata=None, idx=None, waivers=(),
        ds_dir=None, stage="review"):
    facts = dict(facts)
    facts, _stk = apply_constraint_stackup(facts, cons)
    facts["partdata"] = partdata or {}
    docs = (cons or {}).get("docs", {})
    strict = bool(docs.get("strict", True))
    ds_dir = ds_dir or docs.get("datasheets")
    out = list(_stk)
    out += check_env(facts, cons)
    if ds_dir or spec:
        out += check_docs(facts, spec, ds_dir or "", strict=strict)
        out += check_landpattern(facts, spec, ds_dir or "",
                                 project_libs=docs.get("project_libs", ()), strict=strict)
    bp = facts.get("board_path") or facts.get("board")
    if isinstance(bp, str) and bp.endswith(".kicad_pcb") and os.path.exists(bp):
        try:                                   # footprint internal geometry, on every review (never waived)
            from . import fpcheck as FC
            out += [_f(f["level"], f["code"], f["msg"], f.get("refs", [])) for f in FC.check_board(bp, cons)]
        except Exception as e:                 # noqa: BLE001 - a check that cannot run is reported, never a pass
            out.append(_f(WARN, "FP_UNCHECKED", f"footprint geometry NOT CHECKED: {type(e).__name__}: {e}"))
        if (cons or {}).get("channel") or (cons or {}).get("dcdrop"):      # channel budget (loss / skew / length / stub / DC drop)
            try:
                from . import channel as CHN
                out += [_f(lv, code, msg, refs) for lv, code, msg, refs in CHN.check(bp, cons)]
            except Exception as e:             # noqa: BLE001 - a check that cannot run is reported, never a pass
                out.append(_f(WARN, "CHANNEL_UNCHECKED", f"channel budget NOT CHECKED: {type(e).__name__}: {e}"))
    out += check_net_rules(facts, cons)
    out += check_rule_selectors(facts, cons)
    out += check_pairs(facts, cons)
    out += check_pair_geometry(facts, cons)
    out += check_match_groups(facts, cons)
    out += check_timing(facts, cons)
    out += check_blocks(facts, spec, cons)
    out += check_erc(facts, spec, cons, ds_dir)
    out += check_rf(facts, cons)
    out += check_parts(facts, spec, partdata, cons, idx=idx, ds_dir=ds_dir)
    out += check_spec_sync(facts, spec)
    out += check_sourcing(facts, cons, spec, cache_path=facts.get("mpn_map_path"))
    out += check_china(facts, cons, cache_path=(os.path.join(os.path.dirname(
        facts.get("mpn_map_path") or "."), ".lcsc_cache.json") if facts.get("mpn_map_path") else None))
    out += check_pads(facts)
    out += check_via_types(facts, cons)
    out += check_fab_capability(facts, cons)
    out += DB.check_via_in_pad(facts, cons)
    out += check_acid_traps(facts, cons)
    out += check_slivers(facts, cons)
    out += check_models(facts, bundled=(stage == "deliver"))   # deliver bundles every model into the delivery's lib/3dmodels
    out += check_power(facts, cons)
    from . import power as PWR, raildrop as RD
    out += [_f(x['level'], x['code'], x['msg'], refs=x['refs'])
            for x in RD.settle(PWR.check(facts, cons, PWR.dcdrop_status(bp, cons), board=bp), bp, cons)]
    out += check_spec_nets(facts, spec)
    out += check_magnetics(facts, spec, cons)
    out += check_part_entry(facts, spec, cons, partdata, ds_dir)
    out += check_keepouts(facts, cons)
    out += check_preroute(facts, spec, cons)
    out += check_control_pins(spec, cons, ds_dir, facts.get("mpn_map"))
    out += check_elec(spec, cons, ds_dir, facts.get("mpn_map"))
    out += check_open(facts, cons)
    out += check_locks(facts, cons)
    out += check_pins(facts, cons)
    out += check_sheet(facts, cons)
    out += check_title_block(facts, cons, spec, stage)
    out += check_policy(facts, cons)
    out += check_bom(facts, cons, spec)
    out += check_silk(facts, cons, spec)
    out += HO.check_hole_spacing(facts, cons)
    out += SW.check_switch_loops(facts, cons, spec)
    out += RP.check_return_path(facts, cons)
    from . import engineering
    out += engineering.check(facts, cons)
    from . import happy as HP                   # B15: kicad-happy EMC pre-compliance (opt-in by a [happy] table; warn-only unless promoted)
    out += HP.check_emc(facts, cons)
    order = {FAIL: 0, WARN: 1, INFO: 2}
    out = _escaped(out, facts) if ((cons or {}).get("review") or {}).get("open_gate", True) else out
    out = [f for f in out if not _waived(f, waivers)]
    from . import secondlook as SL               # what is a matter of degree is said, with what to watch for; past its hard limit it stays a FAIL
    out = SL.grade(out)
    out = ai_waive(out, facts, cons, ds_dir)
    from . import fpcheck as FC
    out += FC.refused_waivers(waivers)
    out.sort(key=lambda f: (order[f["level"]], f["code"], f["msg"]))
    return out


def _escaped(out, facts):
    """Room for a way out of a pin is asked for while there is none: on a routed board without an open connection the codes that ask
    for it are INFO.  A board whose open connections could not be counted, or were not asked for (`open_gate = false`), keeps its FAILs."""
    if not facts.get("net_tracks") or any(f["code"] in ("UNROUTED", "UNROUTED_SUMMARY", "UNROUTED_UNAVAILABLE") for f in out):
        return out
    return [dict(f, level=INFO, msg=f["msg"] + " (every connection is made: no longer asked)")
            if f["level"] == FAIL and f["code"] in ("PIN_ESCAPE_BLOCKED", "PLACE_ESCAPE_UNRESERVED", "PAIR_ESCAPE_BLOCKED") else f for f in out]


AI_WAIVE_MAX = 8                              # w94: FAIL findings the decider is asked about per review ([ai] waive_max)


def _ds_lines(ds_dir, mpn, words, n=4):
    """'file.pdf#pN: line' rows of the part's datasheet whose text holds one of `words`."""
    from . import partdocs as PD
    name = PD.ds_file_for_mpn(ds_dir, mpn) if ds_dir and mpn else None
    text = PD.page_text(os.path.join(ds_dir, name)) if name else None
    rows = []
    for i, page in enumerate((text or "").split("\f")):
        for l in page.splitlines():
            if len(rows) < n and any(w in l.lower() for w in words):
                rows.append(f"{name}#p{i + 1}: {' '.join(l.split())[:160]}")
    return rows


def ai_waive(out, facts, cons, ds_dir):
    """w94: with `[ai] decide`, each FAIL (never a footprint defect) goes to the decider as waive/fix.  A waiver is applied only
    when the decision cites a datasheet line it was given (-> INFO AI_WAIVED with the reason and the cite); uncited, the
    FAIL stays and says so, so fab still refuses the board.  Every decision is in the decision log beside the board."""
    from . import decider as DC, fpcheck as FC, knowledge as KB
    if not DC.enabled(cons):
        return out
    bp = facts.get("board_path") or facts.get("board")
    log_dir = facts.get("log_dir") or (os.path.dirname(os.path.abspath(bp)) if isinstance(bp, str) and bp else None)   # log_dir: an input board's folder (a previous delivery) is never written
    mpns = facts.get("mpn_map", {})
    left = int(((cons or {}).get("ai") or {}).get("waive_max", AI_WAIVE_MAX))
    res = []
    for f in out:
        if f["level"] != FAIL or FC.is_geometry(f["code"]) or left <= 0:
            res.append(f)
            continue
        left -= 1
        refs = f.get("refs", [])
        words = [w for w in f["code"].lower().split("_") if len(w) >= 4]
        src = [r for ref in refs[:2] for r in _ds_lines(ds_dir, mpns.get(ref), words)]
        ev = [f"finding {f['code']}: {f['msg']}"] + [f"{ref} MPN {mpns.get(ref) or 'none'}" for ref in refs[:2]] + src
        d = DC.ask(f"waive:{f['code']}:{','.join(refs[:3]) or f['msg'][:40]}", "waiver", f"{f['code']}: {f['msg']}",
                   {"waive": "accept the finding as a deliberate exception (needs a cited datasheet line)", "fix": "the FAIL stands until fixed"},
                   "fix", "a datasheet line showing the finding does not apply or is within the part's rating", ev, cons, log_dir,
                   query=KB.query_of(f["msg"], code=f["code"], refs=refs, mpns=[mpns[r] for r in refs if mpns.get(r)], stage="review"), learn=False)
        cites = [r.split(": ", 1)[0] for r in src]
        if d["choice"] == "waive" and DC.cited(d, cites):
            hit = [c for c in cites if c in " ".join(d["evidence"])]
            res.append(_f(INFO, "AI_WAIVED", f"{f['code']} {f['msg'][:160]} - waived by the AI decider: {d['rationale'][:200]} ({', '.join(hit)})", refs=refs))
            KB.learn("ai-waiver", f"{f['code']} waived: {d['rationale']}", f"{', '.join(hit)}; {f['msg'][:160]}", f"{d['id']} in {log_dir or '-'}", cons)
        elif d["choice"] == "waive":
            res.append(dict(f, msg=f["msg"] + " (AI waiver refused: no cited datasheet line)"))
        else:
            res.append(f)
    return res


# findings that say a check did not (fully) run: the review then reads INCOMPLETE, never a bare pass
INCOMPLETE_CODES = frozenset({
    "PREROUTE_UNAVAILABLE", "UNROUTED_UNAVAILABLE", "MATCH_NOT_EVALUATED", "TIMING_NOT_EVALUATED", "SILK_SKIPPED",
    "ELEC_NOT_EVALUATED", "PAIR_DELAY_UNKNOWN", "MATCH_DELAY_UNKNOWN", "TIMING_DELAY_UNKNOWN", "POWER_CURRENT_UNKNOWN",
    "POLICY_UNCHECKED", "PACKAGE_UNCHECKED", "CN_UNCHECKED", "TVS_UNCHECKED", "PINMAP_UNVERIFIED",
    "PART_DATA_UNAVAILABLE", "RF_NO_STACKUP", "RF_NO_REFERENCE"})


def incomplete(findings):
    """[(code, count, first message)] for the findings that say part of the design was not checked."""
    by = {}
    for f in findings:
        if f["code"] in INCOMPLETE_CODES:
            by.setdefault(f["code"], []).append(f["msg"])
    return [(c, len(m), m[0]) for c, m in sorted(by.items())]


def knowledge_lines(findings, cons=None, facts=None, per_code=3):
    """Up to `per_code` knowledge lines (knowledge.py) under each new FAIL code: what earlier runs learned about it.
    -> ["  knowledge CODE: [id] file:line ..."]; [] with [ai] knowledge_k = 0.  (--quiet prints the verdict line only.)"""
    from . import knowledge as KB
    if str(((cons or {}).get("ai") or {}).get("knowledge_k", "")) == "0":
        return []
    mpns, out, by = (facts or {}).get("mpn_map") or {}, [], {}
    for f in findings:
        if f["level"] == FAIL and f.get("baseline") != "inherited":
            by.setdefault(f["code"], []).append(f)
    for code, fs in sorted(by.items()):
        refs = sorted({r for f in fs for r in f.get("refs", [])})[:8]
        q = KB.query_of(fs[0]["msg"], code=code, refs=refs, mpns=[mpns[r] for r in refs if isinstance(mpns.get(r), str)], stage="review")
        out += [f"  knowledge {code}: {l}" for l in KB.lines(KB.relevant(q, k=per_code, cons=cons))]
    return out


def summarize(findings, log=print, cons=None):
    n = {FAIL: 0, WARN: 0, INFO: 0}
    inh = {FAIL: 0, WARN: 0, INFO: 0}
    for f in findings:
        old = f.get("baseline") == "inherited"
        (inh if old else n)[f["level"]] += 1
        log(f"  {f['level']:4s} {'INHERITED ' if old else ''}{f['code']:28s} {f['msg']}")
    from . import secondlook as SL
    for line in SL.section(findings):
        log(line)
    for line in DB.lines(findings, cons):
        log(line)
    log(f"review: {n[FAIL]} FAIL, {n[WARN]} WARN, {n[INFO]} INFO")
    if any(f.get("baseline") for f in findings):
        log(f"review: vs baseline: {n[FAIL]} FAIL / {n[WARN]} WARN new; INHERITED (listed, not gating) "
            f"{inh[FAIL]} FAIL, {inh[WARN]} WARN, {inh[INFO]} INFO")
    inc = incomplete(findings)
    if inc:
        log("review: INCOMPLETE - not covered: " + ", ".join(f"{c} x{k}" for c, k, _m in inc)
            + " (waive the code with a reason, or --allow-incomplete)")
    return {"fail": n[FAIL], "warning": n[WARN], "info": n[INFO], "incomplete": sum(k for _c, k, _m in inc)}


_NUM = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])")
_NAME_SPLIT = re.compile(r"[\s,;:()\[\]=<>]+")


_IMP_RUN = re.compile(r"mm of ([\d.]+) mm on (\S+)")
_SKEW_MAG = re.compile(r"skew ([\d.]+)")
_RESEG_TOL = (0.25, 0.05)       # a run's length may grow 0.25 mm + 5 % (re-segmentation / endpoint nudge) and still be the same copper


def baseline_key(f, nets=()):
    """Identity of a finding across two boards: (code, refs), or (code, nets named in the msg) when it has no refs.
    Never the message text: counts and measured values in it change between versions."""
    if f.get("refs"):
        g = _IMP_RUN.search(f.get("msg", "")) if f["code"] == "PAIR_IMPEDANCE_OFF" else None
        return (f["code"], tuple(sorted(f["refs"])), g.groups() if g else ())    # per net AND per copper geometry (layer, width)
    toks = {t for w in _NAME_SPLIT.split(f.get("msg", "")) for t in [w, *w.split("/")] if t}
    hit = {n for n in nets if n in toks or ("/" in n and n in f.get("msg", ""))}
    return (f["code"], (), tuple(sorted(hit)))


def finding_mag(f):
    """Numeric severity: the finding's own `mag`, else the first standalone number of its msg (the measured value)."""
    if f.get("mag") is not None:
        return float(f["mag"])
    if f["code"].startswith("PAIR_") and (s := _SKEW_MAG.search(f.get("msg", ""))):
        return float(s.group(1))                  # a pair finding's measured value is its skew, not the first count (vias 4 vs 2)
    m = _NUM.search(f.get("msg", ""))
    return float(m.group()) if m else None


UNGRADED_CODES = frozenset({"MEASURE_DISAGREE", "PAIR_UNMEASURED", "PAIR_DELAY_UNKNOWN"})


def copper_equal(facts, base_facts, nets):
    """True when every net in `nets` has the same copper on both boards within the re-segmentation tolerance:
    same via count and, per (layer, width), run length within _RESEG_TOL. Facts from boardfile.facts_from_file."""
    a_tol, r_tol = _RESEG_TOL
    for n in nets:
        a, b = (facts.get("net_tracks") or {}).get(n), (base_facts.get("net_tracks") or {}).get(n)
        if not a or not b or a.get("vias") != b.get("vias"):
            return False
        sa, sb = {(l, w): mm for l, w, mm in a["segments"]}, {(l, w): mm for l, w, mm in b["segments"]}
        if set(sa) != set(sb) or any(abs(sa[k] - sb[k]) > a_tol + r_tol * sb[k] for k in sa):
            return False
    return True


def mark_baseline(findings, base_findings, nets=(), equal=None):
    """Tag each finding f["baseline"] = "new" | "inherited" against the previous version's findings.
    Multiset match on baseline_key (a second instance of a key is new); a matched finding whose magnitude
    grew (> 0.5 % + 1e-3) is new. A PAIR_* finding with no match whose pair the baseline could not grade (UNGRADED_CODES)
    is inherited ("baseline ungraded, copper equal") when equal(nets) says the pair's copper is unchanged. Returns the findings (mutated)."""
    ungraded = {tuple(sorted(n for n in nets if n in b.get("msg", ""))) for b in base_findings if b["code"] in UNGRADED_CODES} if equal else set()
    pool = defaultdict(list)
    for b in base_findings:
        pool[baseline_key(b, nets)].append(finding_mag(b))
    for f in findings:
        mags = pool.get(baseline_key(f, nets))
        if not mags:
            pn = tuple(sorted(n for n in nets if n in f.get("msg", ""))) if f["code"].startswith("PAIR_") else ()
            if pn and pn in ungraded and equal(pn):
                f["baseline"] = "inherited"
                f["msg"] += " [baseline ungraded, copper equal]"
            else:
                f["baseline"] = "new"
            continue
        old, new = mags.pop(0), finding_mag(f)
        a, r = _RESEG_TOL if f["code"] == "PAIR_IMPEDANCE_OFF" else (1e-3, 0.005)
        worse = old is not None and new is not None and new > old * (1 + r) + a
        f["baseline"] = "new" if worse else "inherited"
    return findings


def interface_pair_check(board, cons):
    """P1 (packrules): the graded pair findings of the routing audit on `board`. -> {"fail": [str], "warn": [str]}.
    FAIL: PAIR_SKEW over the registry/project hard limit and every other FAIL pair finding (unmeasured, stub, ...).
    WARN: PAIR_SKEW_REGRADED (inside the sourced hard limit, citation in the text) and PAIR_SKEW_OVER_TARGET."""
    fs = _pairs_from_audit({"board_path": board}, cons or {})
    if fs is None:
        return {"fail": ["pair audit could not run: board file not readable"], "warn": []}
    line = lambda f: f"{f['code']}: {f['msg']}"
    return {"fail": [line(f) for f in fs if f["level"] == FAIL],
            "warn": [line(f) for f in fs if f["code"] in ("PAIR_SKEW_REGRADED", "PAIR_SKEW_OVER_TARGET")]}


def baseline_check(board, prev_board, findings, cons, base_findings=None):
    """P2 (packrules): review vs the previous version's board. -> {"fail": [str], "warn": [str]}.
    Findings new vs prev (mark_baseline) that are FAIL -> fail; inherited FAIL -> warn, listed. base_findings defaults to a
    review of prev_board with the same constraints (no distributor data)."""
    if base_findings is None:
        facts = facts_from_board(prev_board)
        facts.setdefault("board_path", prev_board)
        cons = cons or {}
        base_findings = run(facts, spec=None, cons=cons, partdata={}, idx=lib_index(),
                            waivers=list((cons.get("review") or {}).get("waive", [])), ds_dir=None, stage="deliver")
    marked = mark_baseline([dict(f) for f in findings], base_findings)
    line = lambda f: "%s %s" % (f["code"], " ".join(f.get("refs") or ()) or f["msg"][:60])
    return {"fail": [line(f) for f in marked if f["level"] == FAIL and f.get("baseline") == "new"],
            "warn": ["inherited " + line(f) for f in marked if f["level"] == FAIL and f.get("baseline") == "inherited"]}


def file_sha(path, n=12):
    import hashlib
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:n]


# ==========================================================================
# pcbnew adapter
# ==========================================================================
def parse_stackup_text(raw):
    """[{type, name, thickness, epsilon_r}] from the (stackup ...) block."""
    m = re.search(r"\(stackup\b(.*)", raw, re.S)
    if not m:
        return []
    body = m.group(1)
    end = re.search(r"\n\t\t\)\n", body)
    if end:
        body = body[:end.start()]
    rows = []
    blocks = re.split(r'(?=\(layer\s+")', body)
    for blk in blocks:
        hm = re.match(r'\(layer\s+"([^"]+)"', blk)
        if not hm:
            continue
        tm = re.search(r'\(type\s+"([^"]+)"\)', blk)
        typ = tm.group(1) if tm else ""
        if typ not in ("copper", "core", "prepreg"):
            continue
        th = re.search(r"\(thickness\s+([\d.]+)", blk)
        er = re.search(r"\(epsilon_r\s+([\d.]+)\)", blk)
        rows.append({"name": hm.group(1) if typ == "copper" else None,
                     "type": typ,
                     "thickness": float(th.group(1)) if th else 0.0,
                     "epsilon_r": float(er.group(1)) if er else 4.4})
    return rows


def board_backend(prefer=None):
    """"swig" when the pcbnew python module is importable (KiCad <= 10),
    else "file" (boardfile.py — S-expression reader, no KiCad python at all;
    the only option on KiCad 11, which drops SWIG). FLUXPLACE_BACKEND or
    `prefer` forces one."""
    want = (prefer or os.environ.get("FLUXPLACE_BACKEND") or "").lower()
    if want in ("swig", "file"):
        return want
    import importlib.util
    try:
        return "swig" if importlib.util.find_spec("pcbnew") else "file"
    except (ImportError, ValueError):
        return "file"


def facts_from_board(board_path, mpn_map=None, plane_track_max_mm=200.0,
                     backend=None):
    """Everything the checks need, measured once — through pcbnew when it
    exists, straight from the file when it does not (same dict either way;
    tests/test_boardfile.py holds the two to field-by-field agreement)."""
    if board_backend(backend) == "file":
        from . import boardfile as BF
        return BF.facts_from_file(board_path, mpn_map=mpn_map,
                                  plane_track_max_mm=plane_track_max_mm)
    return _facts_swig(board_path, mpn_map=mpn_map,
                       plane_track_max_mm=plane_track_max_mm)


def _zone_polys(board, pcbnew):
    """Filled zone outlines (mm) per layer and net, for check_slivers."""
    out = []
    for z in board.Zones():
        for layer in z.GetLayerSet().Seq():
            polys = z.GetFilledPolysList(layer)
            for i in range(polys.OutlineCount()):
                ol = polys.Outline(i)
                outline = [(round(pcbnew.ToMM(ol.CPoint(k).x), 4),
                            round(pcbnew.ToMM(ol.CPoint(k).y), 4)) for k in range(ol.PointCount())]
                holes = []
                for h in range(polys.HoleCount(i)):
                    hl = polys.Hole(i, h)
                    holes.append([(round(pcbnew.ToMM(hl.CPoint(k).x), 4),
                                   round(pcbnew.ToMM(hl.CPoint(k).y), 4)) for k in range(hl.PointCount())])
                out.append({"layer": board.GetLayerName(layer), "net": z.GetNetname(),
                            "outline": outline, "holes": holes})
    return out


def _facts_swig(board_path, mpn_map=None, plane_track_max_mm=200.0):
    import pcbnew
    from collections import defaultdict
    from . import sourcing as S
    board = pcbnew.LoadBoard(board_path)
    bb = board.GetBoardEdgesBoundingBox()
    from . import sheet as SH
    ob, _ = SH.outline_bbox_swig(board, fallback=False)
    parts, net_pads = {}, defaultdict(list)
    dup_bare = set()
    pth_pads = []
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        pads, conn = {}, 0
        for pad in fp.Pads():
            num = pad.GetNumber()
            if not num:
                continue
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and pad.GetDrillSize().x > 0:
                p = pad.GetPosition()
                pth_pads.append({
                    "ref": ref, "pad": num,
                    "drill_mm": round(pcbnew.ToMM(pad.GetDrillSize().x), 4),
                    "dia_mm": round(pcbnew.ToMM(min(pad.GetSize().x, pad.GetSize().y)), 4),
                    "x": round(pcbnew.ToMM(p.x), 4), "y": round(pcbnew.ToMM(p.y), 4),
                })
            if num not in pads and num.isdigit():
                conn += 1
            nn = pad.GetNetname()
            if num in pads and pads[num] and not nn:
                dup_bare.add((ref, num))
                continue
            if num in pads and nn and not pads[num]:
                dup_bare.add((ref, num))
            pads[num] = nn or pads.get(num, "")
            if pad.GetNetname():
                net_pads[pad.GetNetname()].append((ref, num))
        footprint_name = fp.GetFPID().GetUniStringLibId()
        fpos, fbb = fp.GetPosition(), fp.GetBoundingBox(False)
        parts[ref] = {
            "pos": (round(pcbnew.ToMM(fpos.x), 4), round(pcbnew.ToMM(fpos.y), 4)),
            "side": "B" if fp.IsFlipped() else "F",
            "bbox": tuple(round(pcbnew.ToMM(v), 4) for v in (
                fbb.GetLeft(), fbb.GetTop(), fbb.GetRight(), fbb.GetBottom())),
            "value": fp.GetValue(),
            "footprint": footprint_name,
            "pads": pads, "connectable_pads": conn,
            "pads_total": sum(1 for pad in fp.Pads() if pad.GetNumber().isdigit()),
            "models": [m.m_Filename for m in fp.Models()],
            "pad_geom": [(pad.GetNumber(), pad.GetFPRelativePosition().x / 1e6, pad.GetFPRelativePosition().y / 1e6,
                          pad.GetSize().x / 1e6, pad.GetSize().y / 1e6) for pad in fp.Pads()],
            "pad_abs": {pad.GetNumber(): (round(pcbnew.ToMM(pad.GetPosition().x), 4),
                                          round(pcbnew.ToMM(pad.GetPosition().y), 4))
                        for pad in fp.Pads() if pad.GetNumber()},
            "mech": is_mechanical(ref, footprint_name, pads),
            "tht": any(p.GetDrillSize().x > 0 for p in fp.Pads()),
        }
    tracks = {}
    layer_len = defaultdict(float)
    vias = []
    via_type_counts = defaultdict(int)
    track_geom, track_segs = [], []
    for t in board.GetTracks():
        n = t.GetNetname()
        if not n:
            continue
        d = tracks.setdefault(n, {"length": 0.0, "layers": defaultdict(float),
                                  "vias": 0, "segments": defaultdict(float)})
        if t.GetClass() == "PCB_VIA":
            d["vias"] += 1
            top, bot = t.TopLayer(), t.BottomLayer()
            vt = t.GetViaType()
            if vt == pcbnew.VIATYPE_THROUGH:
                kind = "through"
            elif vt == pcbnew.VIATYPE_MICROVIA:
                kind = "micro"
            elif vt == pcbnew.VIATYPE_BLIND:
                kind = "blind"
            elif vt == pcbnew.VIATYPE_BURIED:
                kind = "buried"
            else:
                # VIATYPE_NOT_DEFINED or a future enum value: fall back to
                # geometry rather than silently pass it as through — blind
                # touches an outer layer (F.Cu/B.Cu), buried does not.
                outer = (pcbnew.F_Cu, pcbnew.B_Cu)
                kind = "blind" if (top in outer or bot in outer) else "buried"
            via_type_counts[kind] += 1
            pos = t.GetPosition()
            try:
                dia_mm = round(pcbnew.ToMM(t.GetWidth(top)), 4)
            except TypeError:
                dia_mm = round(pcbnew.ToMM(t.GetWidth()), 4)
            vias.append({
                "net": n, "type": kind,
                "x": round(pcbnew.ToMM(pos.x), 4), "y": round(pcbnew.ToMM(pos.y), 4),
                "layers": f"{board.GetLayerName(top)}-{board.GetLayerName(bot)}",
                "dia_mm": dia_mm,
                "drill_mm": round(pcbnew.ToMM(t.GetDrillValue()), 4),
            })
            continue
        cls = t.GetClass()
        if cls not in ("PCB_TRACK", "PCB_ARC"):
            continue
        lname = board.GetLayerName(t.GetLayer())
        w = round(pcbnew.ToMM(t.GetWidth()), 4)
        s, e = t.GetStart(), t.GetEnd()
        # fab-capability geometry (review.check_fab_capability): every
        # track AND arc segment, position included so a narrow one can be
        # pointed at directly — unlike `segments` below this is not
        # aggregated by (layer, width), and arcs (excluded from `length`/
        # `segments` historically) are included here on purpose.
        track_geom.append({
            "net": n, "layer": lname, "width": w,
            "x": round(pcbnew.ToMM((s.x + e.x) / 2), 4),
            "y": round(pcbnew.ToMM((s.y + e.y) / 2), 4),
            "kind": "arc" if cls == "PCB_ARC" else "track",
            "x1": round(pcbnew.ToMM(s.x), 4), "y1": round(pcbnew.ToMM(s.y), 4),
            "x2": round(pcbnew.ToMM(e.x), 4), "y2": round(pcbnew.ToMM(e.y), 4),
            "len": round(pcbnew.ToMM(t.GetLength()), 4),
        })
        if cls == "PCB_TRACK":
            track_segs.append({"net": n, "layer": lname, "kind": "track", "w": w,
                               "x1": round(pcbnew.ToMM(s.x), 4), "y1": round(pcbnew.ToMM(s.y), 4),
                               "x2": round(pcbnew.ToMM(e.x), 4), "y2": round(pcbnew.ToMM(e.y), 4)})
        if cls != "PCB_TRACK":
            continue
        ln = pcbnew.ToMM(t.GetLength())
        d["length"] += ln
        d["layers"][lname] += ln
        d["segments"][(lname, w)] += ln
        layer_len[lname] += ln
    for n, d in tracks.items():
        d["layers"] = dict(d["layers"])
        d["segments"] = [(l, w, mm) for (l, w), mm in d["segments"].items()]
    zones = defaultdict(set)
    for z in board.Zones():
        seq = z.GetLayerSet().Seq()
        for i in range(len(seq)):
            zones[board.GetLayerName(seq[i])].add(z.GetNetname())
    planes = [l for l, nets in zones.items()
              if nets and layer_len.get(l, 0.0) <= plane_track_max_mm]
    with open(board_path) as fh:
        raw = fh.read()
    mp = {}
    path = mpn_map or S.find_map(board_path)
    if path and os.path.exists(path):
        import json
        for ref, mpn in json.load(open(path)).items():
            if not ref.startswith("_") and isinstance(mpn, str) and mpn:
                mp[ref] = mpn
    ds = board.GetDesignSettings()
    design_min = {
        "track_mm": round(pcbnew.ToMM(ds.m_TrackMinWidth), 4),
        "via_mm": round(pcbnew.ToMM(ds.m_ViasMinSize), 4),
        "drill_mm": round(pcbnew.ToMM(ds.m_MinThroughDrill), 4),
        "clearance_mm": round(pcbnew.ToMM(ds.m_MinClearance), 4),
    }
    return {
        "board_path": board_path,
        "board": board_path, "backend": "swig",
        "size_mm": (pcbnew.ToMM(bb.GetWidth()), pcbnew.ToMM(bb.GetHeight())),
        "outline_bbox": [round(v, 4) for v in ob] if ob else None,
        "page": SH.read_paper(board_path),
        "title_block": __import__("fluxplace.titleblock", fromlist=["x"]).read(board_path),
        "copper_layers": board.GetCopperLayerCount(),
        "parts": parts,
        "net_pads": dict(net_pads),
        "net_tracks": tracks,
        "stackup": parse_stackup_text(raw),
        "plane_layers": sorted(planes),
        "layer_track_mm": dict(layer_len),
        "mpn_map": mp,
        "mpn_map_path": path,
        "dup_bare_pads": sorted(dup_bare),
        "vias": vias,
        "via_in_pad": [{k: x for k, x in v.items() if k != "via"} for v in DB.vias_in_pads(board)],
        "via_type_counts": dict(via_type_counts),
        "track_geom": track_geom,
        "track_segs": track_segs,
        "zone_polys": _zone_polys(board, pcbnew),
        "zone_nets": sorted({z.GetNetname() for z in board.Zones() if z.GetNetname()}),
        "pth_pads": pth_pads,
        "design_min": design_min,
    }
