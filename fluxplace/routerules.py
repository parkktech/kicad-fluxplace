"""The project's copper rules, handed to the external router and re-checked after it.

The router (KiCadRoutingTools ``py_router``) only knows what it is told.  Run without them it put
vias inside pads and could descend below the fab floor.  Every place fluxplace builds a router
command calls `flags()` here, and `routeaudit.py` re-checks the result without trusting it.

Floors = the strictest of `[fab]` (min_track_mm, min_clearance_mm, min_via_dia_mm, min_drill_mm),
`[route]` (min_track_mm, min_clearance_mm, min_via_mm, min_drill_mm, hole_to_hole_mm) and the board's
`.kicad_pro` design rules (min_track_width, min_clearance, min_via_diameter, min_through_hole_diameter).

    [route]
    via_in_pad = false            # default false: vias keep `same_net_pad_clearance_mm` off every pad
    via_over_pad_edge_mm = 0.05   # with via_in_pad: how far the filled and capped hole may reach over the pad's edge (default: 0.05 inside)
    same_net_pad_clearance_mm = 0.2
    track_mm = 0.15               # PREFERRED track width / clearance (CLI > these > 0.2), lifted to the min_* floors
    clearance_mm = 0.127
    grid_mm = 0.05                # default 0.05 when any part has pitch <= 0.5 mm, else 0.1
    mode = "serial"               # "serial" | "parallel" (batchroute / routepar)
    workers = 8                   # parallel: CPU count / 2, max 16
"""
import json
import math
import os

from . import adaptive

DEFAULT_SNPC = 0.2
DEFAULT_SIZE = 0.2


HOLE_TO_HOLE_SEVERITY = "error"        # D71dz: drills that break into each other are a fab refusal, never a warning


def _fab_hole_to_hole(fab):
    """The fab's via-to-via hole figure (the `hard` limits of the manufacturer row for this layer count), 0 when the profile names none."""
    return float(((fab or {}).get("hard") or {}).get("hole_to_hole_via") or 0.0)


def project_rules(R):
    """The `.kicad_pro` entries that make the router's hole-to-hole floor binding: {"rules": {...}, "rule_severities": {...}}."""
    return {"rules": {"min_hole_to_hole": R["hole_to_hole"]} if R.get("hole_to_hole") else {},
            "rule_severities": {"hole_to_hole": R.get("hole_to_hole_severity", HOLE_TO_HOLE_SEVERITY)}}


def enforce_project(pro_path, R=None):
    """Write `project_rules(R)` into a .kicad_pro (hole_to_hole = error; min_hole_to_hole raised to the floor, never lowered).
    R=None: severity only. -> True when the file changed."""
    try:
        d = json.load(open(pro_path))
    except (OSError, ValueError):
        return False
    ds = d.setdefault("board", {}).setdefault("design_settings", {})
    want = project_rules(R or {})
    before = json.dumps(d, sort_keys=True)
    ds.setdefault("rule_severities", {}).update(want["rule_severities"])
    for k, v in want["rules"].items():
        cur = ds.setdefault("rules", {}).get(k) or 0.0
        ds["rules"][k] = max(float(cur), float(v))
    if json.dumps(d, sort_keys=True) == before:
        return False
    with open(pro_path, "w") as fh:
        json.dump(d, fh, indent=2)
    return True


def _pro_rules(board):
    if hasattr(board, "GetDesignSettings"):
        try:
            ds = board.GetDesignSettings()
            return {"min_track_width": ds.m_TrackMinWidth * 1e-6, "min_clearance": ds.m_MinClearance * 1e-6,
                    "min_via_diameter": ds.m_ViasMinSize * 1e-6, "min_through_hole_diameter": ds.m_MinThroughDrill * 1e-6,
                    "min_hole_to_hole": ds.m_HoleToHoleMin * 1e-6}
        except (AttributeError, RuntimeError):
            return {}
    try:
        pro = os.path.splitext(board)[0] + ".kicad_pro"
        return json.load(open(pro))["board"]["design_settings"]["rules"]
    except (OSError, KeyError, ValueError, TypeError):
        return {}


def fine_pitch(B, limit=0.5):
    """True when any part has two pads closer than `limit` centre to centre (B = routediag.load)."""
    for part in B["parts"].values():
        ps = part["pads"]
        for i, p in enumerate(ps):
            for q in ps[i + 1:]:
                d = math.hypot(p["x"] - q["x"], p["y"] - q["y"])
                if 0.1 < d <= limit + 1e-6 and p["num"] != q["num"]:
                    return True
    return False


def same_net_via_spacing(cons, router=None):
    """"freerouting": two vias of one net keep via + clearance centre to centre (Freerouting counts less as a clearance violation, KiCad does
    not); "hole": only hole-to-hole (always kept).  [route] same_net_via_spacing wins; else the router in use (arg, then [route] router)."""
    r = dict((cons or {}).get("route") or {})
    v = str(r.get("same_net_via_spacing") or "").lower()
    if v in ("freerouting", "hole"):
        return v
    return "freerouting" if str(router or r.get("router") or "").lower() == "freerouting" else "hole"


def rules(cons, board=None, track=None, clearance=None, via=0.45, drill=0.2, B=None, default=None):
    """-> the rule dict (floors, requested sizes, via_in_pad, grid, mode, workers, audit_drc).
    Sizes: explicit track/clearance > [route] track_mm/clearance_mm (preferred) > `default`; then lifted to the floor."""
    from . import constraints as C
    fab = C.fab_profile(cons, layers=board.GetCopperLayerCount() if hasattr(board, "GetCopperLayerCount") else None,
                        board=board if isinstance(board, (str, os.PathLike)) else None) if (cons or {}).get("fab") is not None else {}
    r = dict((cons or {}).get("route") or {})
    pro = _pro_rules(board) if board else {}

    def floor(*vals, default=0.0):
        v = [float(x) for x in vals if x]
        return max(v) if v else default

    house, house_src = {}, ""
    if (cons or {}).get("fab") is None:             # no [fab] table: never the .kicad_pro minimum alone (owner 2026-11-27)
        from . import limits as LM
        house, house_src = LM.house_floors(cons, LM.board_layers(board))
    R = {"min_track": floor(fab.get("min_track_mm"), house.get("track_min"), r.get("min_track_mm"), pro.get("min_track_width")),
         "min_clearance": floor(fab.get("min_clearance_mm"), house.get("space_min"), r.get("min_clearance_mm"), pro.get("min_clearance")),
         "min_via": floor(fab.get("min_via_dia_mm"), r.get("min_via_mm"), pro.get("min_via_diameter")),
         "min_drill": floor(fab.get("min_drill_mm"), r.get("min_drill_mm"), pro.get("min_through_hole_diameter")),
         "hole_to_hole": floor(_fab_hole_to_hole(fab), r.get("hole_to_hole_mm"), pro.get("min_hole_to_hole"), default=0.0)}
    R["min_ring"] = max(house.get("via_annular_min", 0.0), house.get("pth_annular_min", 0.0))
    R["floor_source"] = {"min_track": "house" if house.get("track_min", 0) >= (pro.get("min_track_width") or 0) else ".kicad_pro",
                         "min_clearance": "house" if house.get("space_min", 0) >= (pro.get("min_clearance") or 0) else ".kicad_pro"} if house else {}
    if house:
        print(f"INFO floors: track {R['min_track']:g} ({R['floor_source']['min_track']}), clearance {R['min_clearance']:g} "
              f"({R['floor_source']['min_clearance']}), ring >= {R['min_ring']:g}: {house_src}; .kicad_pro track {pro.get('min_track_width') or 0:g} clearance {pro.get('min_clearance') or 0:g}")
    R["hole_to_hole_fab"] = _fab_hole_to_hole(fab)
    R["hole_to_hole_severity"] = HOLE_TO_HOLE_SEVERITY
    # HARD fab limits (manufacturer row for this board's layer count): the router may never go below them, and a
    # rule that cannot be met at the preferred floor above is judged against these (pairs, fabcaps.judge)
    R["fab_min_track"] = float(fab.get("min_track_mm") or 0.0)
    R["fab_min_clearance"] = float(fab.get("min_clearance_mm") or 0.0)
    R["fab_profile"] = fab.get("profile")
    track = next((x for x in (track, r.get("track_mm"), default) if x), 0.0)
    clearance = next((x for x in (clearance, r.get("clearance_mm"), default) if x), 0.0)
    R["track"] = max(float(track), R["min_track"]) or 0.2
    R["clearance"] = max(float(clearance), R["min_clearance"]) or 0.2
    R["via"] = max(float(via), R["min_via"])
    R["drill"] = max(float(drill), R["min_drill"])
    R["via_in_pad"] = bool(r.get("via_in_pad", False))
    R["pad_web"] = -float(r["via_over_pad_edge_mm"]) if r.get("via_over_pad_edge_mm") is not None else 0.05
    R["snpc"] = float(r.get("same_net_pad_clearance_mm", DEFAULT_SNPC))
    if r.get("grid_mm") is not None:
        R["grid"] = float(r["grid_mm"])
    else:
        try:
            from . import routediag as RD
            B = B or RD.load(board)
            R["grid"] = 0.05 if fine_pitch(B) else 0.1
        except Exception:
            R["grid"] = 0.1
    R["clearance_margin"] = float(r.get("clearance_margin_mm", R["grid"])) if R["min_clearance"] else 0.0   # informational only
    R["clearance_class"] = _pro_class_clearance(board)            # the board's Default net class clearance (0 = none)
    R["escalation"] = str(r.get("escalation", "off"))
    R["strict_sizes"] = bool(r.get("strict_sizes", True))
    R["mode"] = str(r.get("mode", "serial")).lower()
    cpu = os.cpu_count() or 2
    R["workers"] = max(1, min(16, int(r.get("workers", max(1, cpu // 2)))))
    R["audit_drc"] = bool(r.get("audit_drc", False))
    R["audit"] = bool(r.get("audit", True))
    return R


def rules_for(cons, board, a, **kw):
    """`rules` for the pipeline namespace: CLI --track/--clearance (None = not given) > [route] preferred > 0.2."""
    return rules(cons, board, a.track, a.clearance, default=DEFAULT_SIZE, **kw)


def write_overrides(path, R):
    """The `--fab-overrides` file (`key = value`): the exact floors the router must not descend below."""
    # the router's floor is what it may DESCEND to: the project floor, not the requested size
    lines = {}
    lines["clearance"] = R["min_clearance"] or None
    lines["track_width"] = R["min_track"] or None
    lines["via_diameter"] = R["min_via"] or None
    lines["via_drill"] = R["min_drill"] or None
    lines["hole_to_hole"] = R.get("hole_to_hole") or None
    lines = {k: v for k, v in lines.items() if v}
    if not lines:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as fh:
        for k, v in lines.items():
            fh.write(f"{k} = {v:g}\n")
    return path


def flags(R, krt_dir, workdir, script="route.py"):
    """Router arguments carrying the project's rules (only those this checkout accepts)."""
    have = adaptive.krt_flags(krt_dir, script)
    out = []
    if "--fab-overrides" in have:
        fo = write_overrides(os.path.join(workdir, "router-fab.txt"), R)
        if fo:
            out += ["--fab-overrides", fo]
    if "--same-net-pad-clearance" in have:
        out += [f"--same-net-pad-clearance={-1 if R['via_in_pad'] else R['snpc']:g}"]
    if "--grid-step" in have:
        out += ["--grid-step", f"{R['grid']:g}"]
    if "--escalation" in have and R.get("escalation") in ("off", "board", "fab"):
        out += ["--escalation", R["escalation"]]
    if "--strict-sizes" in have and R.get("strict_sizes", True):
        out += ["--strict-sizes"]
    return out


KICAD_DEFAULT_CLASS_CLEARANCE = 0.2   # mm: what KiCad's DRC applies to the Default net class when the project file names none


def _pro_class_clearance(board):
    """The Default net class clearance KiCad will check this board against.  A project file that exists but lists no Default class
    (a minimal .kicad_pro) still has one inside KiCad, at its built-in 0.2 mm; pcbnew writes it into the file the first time it saves
    the project.  Reading 0 there made the routed clearance depend on whether such a save had already happened (ledger 2026-11-27:
    the same board routed at 0.1 or at 0.2, and the 0.1 copper then failed DRC at 0.2).  No project file at all: 0 (no class known)."""
    try:
        pro = json.load(open(os.path.splitext(board)[0] + ".kicad_pro"))
    except (OSError, ValueError, TypeError):
        return 0.0
    try:
        for c in pro["net_settings"]["classes"]:
            if c.get("name") == "Default" and c.get("clearance") is not None:
                return float(c["clearance"])
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    return KICAD_DEFAULT_CLASS_CLEARANCE


def request_clearance(R):
    """THE clearance the router, fan-out and pair stages all use: exactly the floor, max(class clearance, [route] floor).
    No margin is added: the floor already is the owner's margin over the fab minimum.  The router applies it to the
    untyped rule and every typed rule; class clearances above the floor are kept (net_classes)."""
    floor = R.get("min_clearance") or 0.0
    return max(floor, R.get("clearance_class") or 0.0) if floor else R["clearance"]


def size_args(R):
    return ["--track-width", f"{R['track']:g}", "--clearance", f"{request_clearance(R):g}",
            "--via-size", f"{R['via']:g}", "--via-drill", f"{R['drill']:g}"]
