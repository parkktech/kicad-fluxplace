"""Board audit: the questions a reviewer asks that nothing else answers.

Every function here exists because of a real miss on a real board, not because
it seemed like a nice feature:

  drc_scope()   An outside reviewer looked at a board we had signed off as
                "0 DRC violations at all severities" and pointed out that 13 of
                62 rules were set to `ignore` in the .kicad_pro — including
                solder-mask bridging and annular width, the two that bite at
                assembly on fine-pitch parts. A rule set to ignore is not
                reported at ANY severity, so the clean report was true and
                narrow at the same time, and nothing said so. This reports the
                scope of a DRC result, and can re-run with every check enabled.

  netlist()     The board that shipped for review had no schematic at all — it
                was generated from a netlist spec, so there was no .kicad_sch to
                send. The reviewer needs connectivity regardless. This reads it
                back out of the routed board.

  stackup()     That same board had no stackup defined: no dielectric, no Er,
                inner layers typed as generic signal. So its 100R differential
                and 50R microstrip intent was unverifiable from the files, even
                though the netclass geometry was right there. This reports what
                is actually defined and says plainly when impedance cannot be
                checked.
"""

import json
import os
import re
import subprocess
from fluxplace import procs as _procs
import tempfile


# --------------------------------------------------------------------------
# DRC scope
# --------------------------------------------------------------------------

# Checks that must be ACTIVE before a package goes to a fab. Each one has an
# assembly-stage failure mode that no other check catches.
FAB_CRITICAL = {
    "solder_mask_bridge":    "mask slivers between fine-pitch pads — the classic "
                             "solder-bridge source, invisible to copper clearance checks",
    "annular_width":         "thin annular rings survive DRC and die at drill breakout",
    "hole_clearance":        "drill hits copper",
    "hole_near_hole":        "drills too close to tear out the web between them",
    "copper_edge_clearance": "copper too near the routed edge",
    "courtyards_overlap":    "parts that physically collide at assembly",
    "missing_courtyard":     "a part with no courtyard is excluded from collision checks",
    "track_dangling":        "stubs that are not connected to anything",
    "via_dangling":          "vias connecting nothing",
}


def read_severities(project_path):
    """rule_severities from a .kicad_pro, or {}."""
    try:
        with open(project_path) as fh:
            d = json.load(fh)
    except Exception:
        return {}
    return (d.get("board", {}).get("design_settings", {})
             .get("rule_severities", {})) or {}


def project_for(board_path):
    """The .kicad_pro beside a .kicad_pcb."""
    return os.path.splitext(board_path)[0] + ".kicad_pro"


def drc_scope(board_path, report_path=None):
    """What a DRC result on this board did and did not examine.

    Reads the project's rule severities directly, and the `ignored_checks` array
    KiCad 10 helpfully writes into its own JSON report — which is the datum we
    were ignoring while printing 'PASS'.
    """
    pro = project_for(board_path)
    sev = read_severities(pro)
    ignored = sorted(k for k, v in sev.items() if v == "ignore")
    active = sorted(k for k, v in sev.items() if v != "ignore")

    out = {
        "board": board_path,
        "project": pro if os.path.exists(pro) else None,
        "rules_total": len(sev),
        "rules_active": len(active),
        "rules_ignored": len(ignored),
        "ignored": ignored,
        "fab_critical_ignored": [
            {"check": k, "why_it_matters": FAB_CRITICAL[k]}
            for k in ignored if k in FAB_CRITICAL
        ],
    }

    if report_path and os.path.exists(report_path):
        try:
            with open(report_path) as fh:
                rep = json.load(fh)
            out["report"] = {
                "path": report_path,
                "violations": len(rep.get("violations", [])),
                "unconnected": len(rep.get("unconnected_items", [])),
                "ignored_checks_declared": [c.get("key") for c in
                                            rep.get("ignored_checks", [])],
                "severities_included": rep.get("included_severities"),
            }
        except Exception as e:
            out["report"] = {"path": report_path, "error": str(e)}

    inc = []                                   # what this scope check could not establish (-> exit 1, not a pass)
    if report_path and not os.path.exists(report_path):
        inc.append(f"report {report_path} not found")
    if isinstance(out.get("report"), dict) and out["report"].get("error"):
        inc.append(f"report unreadable: {out['report']['error']}")
    crit = out["fab_critical_ignored"]
    if not sev:
        inc.append("no rule_severities found")
    elif crit:
        inc.append(f"{len(crit)} fab-critical check(s) ignored")
    out["incomplete"] = inc
    if not sev:
        out["verdict"] = "UNKNOWN — no rule_severities found; KiCad defaults apply"
    elif crit:
        out["verdict"] = ("NARROW — %d check(s) that matter for fabrication are "
                          "ignored. A clean report here does not mean what it "
                          "looks like." % len(crit))
    elif ignored:
        out["verdict"] = ("QUALIFIED — %d check(s) ignored, none of them "
                          "fab-critical." % len(ignored))
    else:
        out["verdict"] = "FULL — every rule is evaluated."
    return out


def drc_full(board_path, kicad_cli="kicad-cli", out_path=None, log=print):
    """Run DRC with EVERY check enabled, on a throwaway copy of the project.

    The severities live in the .kicad_pro, so enabling them means editing it.
    We copy the project rather than touch the user's, because an audit that
    mutates the thing it audits is not an audit.
    """
    pro = project_for(board_path)
    if not os.path.exists(pro):
        return {"error": "no .kicad_pro beside the board; cannot override severities"}

    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.basename(os.path.splitext(board_path)[0])
        tboard = os.path.join(tmp, base + ".kicad_pcb")
        tpro = os.path.join(tmp, base + ".kicad_pro")
        import shutil
        shutil.copy2(board_path, tboard)
        shutil.copy2(pro, tpro)

        with open(tpro) as fh:
            d = json.load(fh)
        rs = d.setdefault("board", {}).setdefault("design_settings", {}) \
              .setdefault("rule_severities", {})
        flipped = [k for k, v in rs.items() if v == "ignore"]
        for k in flipped:
            rs[k] = "error"
        with open(tpro, "w") as fh:
            json.dump(d, fh, indent=2)

        rpt = out_path or os.path.join(tmp, "drc-full.json")
        cmd = [kicad_cli, "pcb", "drc", "--format", "json", "--severity-all",
               "--output", rpt, tboard]
        log("re-running DRC with %d previously-ignored check(s) enabled" % len(flipped))
        try:
            _procs.run(cmd, capture_output=True, text=True, timeout=1800)
        except Exception as e:
            return {"error": "kicad-cli drc failed: %s" % e}

        if not os.path.exists(rpt):
            return {"error": "no DRC report produced"}
        with open(rpt) as fh:
            from . import drcfull as DF
            rep = DF.complete(tboard, json.load(fh))

        by_type = {}
        for v in rep.get("violations", []):
            by_type[v.get("type")] = by_type.get(v.get("type"), 0) + 1

        result = {
            "enabled_for_this_run": flipped,
            "violations": len(rep.get("violations", [])),
            "unconnected": len(rep.get("unconnected_items", [])),
            "by_type": by_type,
            "newly_surfaced": {k: n for k, n in by_type.items() if k in flipped},
            "report_path": rpt if out_path else None,
        }
        if out_path:
            result["report_path"] = out_path
        return result


# --------------------------------------------------------------------------
# netlist
# --------------------------------------------------------------------------

def netlist_summary(board_path):
    """The netlist at a glance: counts, and only the nets worth a second look.

    Written because the full connection list is ~21 KB on a 143-part board, and
    an agent asking "what is on this board" almost never needs all 534 pad
    references — it needs the shape, plus the outliers. Single-pad nets are
    probably a mistake; very high fan-out nets are the power rails, and knowing
    which they are is most of what the full dump was being read for.
    """
    d = netlist(board_path, fmt="json")
    sizes = sorted(((len(v), k) for k, v in d["net_table"].items()), reverse=True)
    singles = [k for n, k in sizes if n == 1]
    sides = {}
    for c in d["component_table"]:
        sides[c["side"]] = sides.get(c["side"], 0) + 1
    return {
        "board": d["board"],
        "components": d["components"],
        "nets": d["nets"],
        "connected_pads": d["connected_pads"],
        "components_by_side": sides,
        "largest_nets": [{"net": k, "pads": n} for n, k in sizes[:10]],
        "single_pad_nets": singles,
        "note": ("Summary only. Use netlist without summary=true, or with "
                 "out=<path>, for the full %d-pad connection list."
                 % d["connected_pads"]),
    }


def netlist(board_path, fmt="text"):
    """Read connectivity back out of a routed board.

    For a board with no schematic this IS the netlist. Even when a schematic
    exists, this is what the copper actually says, which is the more useful
    document when the two disagree.
    """
    import pcbnew
    board = pcbnew.LoadBoard(board_path)

    fps = {}
    for fp in board.GetFootprints():
        fps[fp.GetReference()] = fp

    def refkey(r):
        m = re.match(r"([A-Za-z_]+)(\d*)", r)
        return (m.group(1), int(m.group(2) or 0)) if m else (r, 0)

    nets = {}
    comps = []
    for ref in sorted(fps, key=refkey):
        fp = fps[ref]
        pos = fp.GetPosition()
        pins = []
        for pad in sorted(fp.Pads(), key=lambda p: p.GetNumber()):
            n = pad.GetNetname()
            pins.append({"pad": pad.GetNumber(), "net": n or None})
            if n:
                nets.setdefault(n, []).append("%s.%s" % (ref, pad.GetNumber()))
        comps.append({
            "ref": ref,
            "value": fp.GetValue(),
            "footprint": str(fp.GetFPIDAsString()),
            "side": "back" if fp.IsFlipped() else "front",
            "x": round(pcbnew.ToMM(pos.x), 3),
            "y": round(pcbnew.ToMM(pos.y), 3),
            "pins": pins,
        })

    data = {
        "board": board_path,
        "components": len(comps),
        "nets": len(nets),
        "connected_pads": sum(len(v) for v in nets.values()),
        "net_table": {k: sorted(v) for k, v in sorted(nets.items())},
        "component_table": comps,
    }
    if fmt == "json":
        return data
    return _netlist_text(data)


def _netlist_text(d):
    L = []
    L.append("Connection list read from %s" % os.path.basename(d["board"]))
    L.append("%d components, %d nets, %d connected pads"
             % (d["components"], d["nets"], d["connected_pads"]))
    L.append("=" * 74)
    L.append("")
    L.append("NETS")
    L.append("-" * 74)
    for n, pads in d["net_table"].items():
        L.append("")
        L.append("%s   (%d pads)" % (n, len(pads)))
        line = "    "
        for p in pads:
            if len(line) + len(p) + 2 > 74:
                L.append(line.rstrip().rstrip(",")); line = "    "
            line += p + ", "
        if line.strip():
            L.append(line.rstrip().rstrip(","))
    L.append("")
    L.append("")
    L.append("COMPONENTS")
    L.append("-" * 74)
    L.append("%-8s %-22s %-42s %-6s %s" % ("REF", "VALUE", "FOOTPRINT", "SIDE", "POS"))
    for c in d["component_table"]:
        L.append("%-8s %-22s %-42s %-6s (%.3f, %.3f)"
                 % (c["ref"], c["value"][:22], c["footprint"][:42], c["side"],
                    c["x"], c["y"]))
    return "\n".join(L)


# --------------------------------------------------------------------------
# stackup
# --------------------------------------------------------------------------

def stackup(board_path):
    """What the board says about its own layer stack — and whether that is
    enough to verify controlled impedance.

    A netclass can specify a 0.19 mm differential pair all it likes; without
    dielectric thickness and Er, nobody can say whether that is 100 ohms.
    Saying so is more useful than reporting the geometry as if it were settled.
    """
    import pcbnew
    board = pcbnew.LoadBoard(board_path)

    with open(board_path) as fh:
        raw = fh.read()
    has_stackup = "(stackup" in raw
    has_dielectric = "dielectric" in raw or "epsilon" in raw

    layers = []
    for lid in board.GetEnabledLayers().CuStack():
        layers.append({"id": lid, "name": board.GetLayerName(lid)})

    zones = {}
    for z in board.Zones():
        seq = z.GetLayerSet().Seq()
        for i in range(len(seq)):
            nm = board.GetLayerName(seq[i])
            zones.setdefault(nm, set()).add(z.GetNetname() or "<none>")

    pro = project_for(board_path)
    classes, patterns = [], []
    try:
        with open(pro) as fh:
            d = json.load(fh)
        ns = d.get("net_settings", {})
        for c in ns.get("classes", []):
            classes.append({
                "name": c.get("name"),
                "track_width": c.get("track_width"),
                "clearance": c.get("clearance"),
                "via_diameter": c.get("via_diameter"),
                "via_drill": c.get("via_drill"),
                "diff_pair_width": c.get("diff_pair_width"),
                "diff_pair_gap": c.get("diff_pair_gap"),
            })
        patterns = ns.get("netclass_patterns", [])
    except Exception:
        pass

    out = {
        "board": board_path,
        "copper_layers": len(layers),
        "layers": layers,
        "board_thickness_mm": round(
            pcbnew.ToMM(board.GetDesignSettings().GetBoardThickness()), 3),
        "stackup_defined": has_stackup,
        "dielectric_defined": has_dielectric,
        "plane_layers": {k: sorted(v) for k, v in sorted(zones.items())},
        "netclasses": classes,
        "netclass_patterns": patterns,
    }

    diff = [c for c in classes if c.get("diff_pair_width")]
    if not has_stackup or not has_dielectric:
        out["impedance_verifiable"] = False
        msg = ("NO — the board carries no stackup definition (no dielectric "
               "thickness, no Er), so controlled impedance cannot be checked "
               "from these files. KiCad defaults are in force.")
        if diff:
            msg += (" %d netclass(es) specify differential geometry "
                    "(%s), but whether that geometry lands on the intended "
                    "impedance depends entirely on the undefined stackup."
                    % (len(diff), ", ".join(c["name"] for c in diff)))
        out["impedance_note"] = msg
    else:
        out["impedance_verifiable"] = True
        out["impedance_note"] = ("Stackup and dielectric are defined; impedance "
                                 "can be computed from these files.")
    return out


# --------------------------------------------------------------------------
# Connectivity invariant + stage ledger
# --------------------------------------------------------------------------
# A placement / routing / repair step that silently re-nets a pad, drops a footprint or swaps a value
# produces a board that still opens, still passes most gates, and is wrong. Every command that writes a
# board (cli.main) and every pipeline stage snapshots pad -> net membership and footprint identity before
# and after, and FAILS on any change it did not declare (sync-nets declares net changes,
# replace-footprint declares footprint changes).

EXPECT = {"sync-nets": ("nets",), "replace-footprint": ("footprints", "nets"), "marks": ("marks",)}   # declared, legitimate changes


def snapshot(board_path, checks=True, project=None):
    """Pad -> net membership, footprint identity and pose, per-net copper signature, and two cheap checks.
    Pins with several copper pieces sharing a number (a QFN's split pad) keep every piece: their nets are
    compared as a multiset, so the pieces may be listed in any order."""
    from collections import defaultdict
    from . import routediag as RD
    B = RD.load(board_path, project=project)
    pads = defaultdict(list)
    for q in B["pads"]:
        pads[f"{q['ref']}.{q['num']}"].append(q["net"] or "")
    fps, pos, seen = {}, {}, defaultdict(int)
    for ref, p in B["parts"].items():
        fps[ref] = [p["value"], p["fp"], p["side"]]
        pos[ref] = [round(p["pos"][0], 4), round(p["pos"][1], 4), round(p["angle"] % 360, 3)]
    cu = defaultdict(lambda: [0, 0, 0.0])
    for s in B["segs"]:
        c = cu[s["net"]]
        c[0] += 1
        c[2] += ((s["a"][0] - s["b"][0]) ** 2 + (s["a"][1] - s["b"][1]) ** 2) ** 0.5
    for v in B["vias"]:
        cu[v["net"]][1] += 1
    snap = {"board": board_path, "pads": {k: sorted(v) for k, v in pads.items()}, "fps": fps, "pos": pos,
            "copper": {n: [c[0], c[1], round(c[2], 3)] for n, c in cu.items()}, "checks": {}}
    if checks:
        from . import routeconn as RC, legality as LGL
        snap["checks"]["open"] = sum(RC.text_open(B).values())
        snap["checks"]["collision_fail"] = sum(1 for x in LGL.collisions(B) if x["level"] == "FAIL")
    return snap


def connectivity_diff(before, after, expect=()):
    """-> {ok, violations [text], expected [text], moved {ref: [dx, dy, dangle]}, nets_touched [..]}.
    `expect` = the changes this step declared: "nets" (pad net assignments), "footprints" (added / removed /
    changed value or footprint, with their pads), "marks" (added footprints without any net, as alignment marks are)."""
    viol, exp = [], []
    fa, fb = before["fps"], after["fps"]

    def put(kind, text):
        (exp if kind in expect else viol).append(text)

    for r in sorted(fa.keys() - fb.keys()):
        put("footprints", f"footprint removed: {r} ({fa[r][0]}, {fa[r][1]})")
    for r in sorted(fb.keys() - fa.keys()):
        bare = not any(any(n) for k, n in after["pads"].items() if k.rsplit(".", 1)[0] == r)
        put("marks" if bare and "marks" in expect else "footprints", f"footprint added: {r} ({fb[r][0]}, {fb[r][1]})")
    for r in sorted(fa.keys() & fb.keys()):
        for i, what in ((0, "value"), (1, "footprint")):
            if fa[r][i] != fb[r][i]:
                put("footprints", f"{what} changed: {r} {fa[r][i]!r} -> {fb[r][i]!r}")
    pa, pb = before["pads"], after["pads"]
    gone = set(fa) - set(fb)
    new = set(fb) - set(fa)
    touched = set()
    for k in sorted(pa.keys() | pb.keys()):
        x, y = pa.get(k), pb.get(k)
        if x == y:
            continue
        ref = k.rsplit(".", 1)[0]
        touched |= set(x or ()) | set(y or ())
        if ref in new or ref in gone:                    # the footprint line above says it
            continue
        kind = "footprints" if fa[ref][1] != fb[ref][1] else "pads"      # another footprint has other pads: part of the same change
        if x is None:
            put(kind, f"pad added: {k} [{','.join(y)}]")
        elif y is None:
            put(kind, f"pad removed: {k} [{','.join(x)}]")
        elif len(x) != len(y):
            put(kind, f"pad pieces changed: {k} {len(x)} -> {len(y)} ({','.join(x)} -> {','.join(y)})")
        else:
            put("nets", f"net changed: {k} {','.join(n or '(none)' for n in x)} -> {','.join(n or '(none)' for n in y)}")
    ca, cb = before.get("copper", {}), after.get("copper", {})
    touched |= {n for n in ca.keys() | cb.keys() if ca.get(n) != cb.get(n)}
    moved = {}
    for r in sorted(set(before["pos"]) & set(after["pos"])):
        a, b = before["pos"][r], after["pos"][r]
        d = [round(b[0] - a[0], 4), round(b[1] - a[1], 4), round((b[2] - a[2] + 180) % 360 - 180, 3)]
        if any(abs(v) > 1e-4 for v in d) or fa[r][2] != fb.get(r, fa[r])[2]:
            moved[r] = d + ([fa[r][2] + "->" + fb[r][2]] if fa[r][2] != fb.get(r, fa[r])[2] else [])
    return {"ok": not viol, "violations": viol, "expected": exp, "moved": moved,
            "nets_touched": sorted(n for n in touched if n)}


def ledger(step, before, after, diff, extra=None):
    """-> (record dict, one-line text) for one board-writing step."""
    mv = diff["moved"]
    far = max((abs(complex(d[0], d[1])) for d in mv.values()), default=0.0)
    cb, ca = before.get("checks", {}), after.get("checks", {})
    chk = {k: [cb.get(k), ca.get(k)] for k in sorted(set(cb) | set(ca))}
    rec = {"step": step, "ok": diff["ok"], "board_in": before["board"], "board_out": after["board"],
           "violations": diff["violations"], "expected_changes": diff["expected"],
           "moved": mv, "moved_count": len(mv), "max_move_mm": round(far, 3),
           "nets_touched": diff["nets_touched"], "checks": chk}
    rec.update(extra or {})
    head = ("OK" if (extra or {}).get("verdict") not in ("fail", "blocked") else "connectivity OK, stage FAILED") if diff["ok"] else f"FAIL connectivity ({len(diff['violations'])}: {'; '.join(diff['violations'][:3])})"
    line = (f"{step}: {head}  moved {len(mv)}" + (f" (max {far:.2f} mm)" if mv else "") +
            f"  nets touched {len(diff['nets_touched'])}" +
            (f"  declared {len(diff['expected'])}" if diff["expected"] else "") +
            "".join(f"  {k} {v[0]}->{v[1]}" for k, v in chk.items()))
    return rec, line
