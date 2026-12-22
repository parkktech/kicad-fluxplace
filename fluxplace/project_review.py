"""Optional operator policies for verified projects."""
from datetime import date, datetime, timezone
import math


def selection(part, spec, policy, facts, today=None):
    today = today or datetime.now(timezone.utc).date()
    reasons = []
    ref = part["ref"]
    actual = facts["parts"].get(ref)
    if (not actual or actual[0] != part.get("footprint") or actual[2] != part.get("mpn")
            or not spec.get("package") or part.get("package") != spec["package"]):
        reasons.append("board MPN, footprint or specified package mismatch")
    checks = part.get("checks", [])
    for limit in set(policy["limits"]) | {"temperature"}:
        if not any(c.get("parameter") == limit and c.get("page") and c.get("verdict") == "within"
                   for c in checks):
            reasons.append("missing within-limit evidence for " + limit)
    stock = part.get("stock") or {}
    try:
        age = (today - date.fromisoformat(stock.get("as_of", ""))).days
    except (TypeError, ValueError):
        age = -1
    if (not stock.get("source") or stock.get("mpn") != part.get("mpn")
            or type(stock.get("quantity")) is not int or stock["quantity"] < policy["quantity"]
            or not 0 <= age <= policy["max_age_days"]):
        reasons.append("missing, stale or insufficient exact-part stock")
    if not part.get("no_alternative_reason") and not any(
            a.get("mpn") and a["mpn"] != part.get("mpn") and a.get("source")
            and a.get("package") == spec.get("package") for a in part.get("alternatives", [])):
        reasons.append("missing sourced package alternative or reason")
    return reasons


def pose(facts, ref):
    layer, at = facts["moves"][ref]
    x, y, *angle = map(float, at[1:])
    return layer[0], x, y, (angle or [0])[0] % 360


def placement(project, original, candidate):
    from .verified import board_facts
    policy = project.config.get("placement_review", {})
    issues = []
    editable = policy.get("editable")
    if editable is not None:
        for ref, old in original["moves"].items():
            if ref not in editable and candidate["moves"].get(ref) != old:
                issues.append("outside editable region: " + ref)
    for group in policy.get("repeat_groups", []):
        template = None
        for refs in group:
            positions = [pose(candidate, r) for r in refs]
            _, x, y, _ = positions[0]
            shape = [(candidate["parts"][r][:3], side, round(a-x, 6), round(b-y, 6), angle)
                     for r, (side, a, b, angle) in zip(refs, positions)]
            if template is not None and shape != template:
                issues.append("repeated placement differs: " + refs[0])
            template = shape
    for mate in policy.get("mates", []):
        if mate["board"] not in project.config["inputs"]:
            raise ValueError("Mate board must be a tracked input")
        peer = board_facts(project.file(mate["board"]))
        for board, end in ((candidate, mate["local"]), (peer, mate["peer"])):
            ref = end["ref"]
            side, *coords = pose(board, ref)
            if side != end["side"] or len(end["at"]) != 3 or not all(
                    math.isclose(a, b, rel_tol=0, abs_tol=1e-6) for a, b in zip(coords, end["at"])):
                issues.append("mating position differs: " + ref)
            pads = board["parts"][ref][3]
            if not pads or any(not nets or not nets[-1] or end["pins"].get(pin) != nets[-1]
                               for pin, nets in pads) or set(end["pins"]) != {p for p, _ in pads}:
                issues.append("mating pin contract differs: " + ref)
    return issues


def launch_budget(project, revision, hashes):
    """Preflight only. Running board routes are never stopped on a timer."""
    import json
    import shutil
    config = project.config
    for key in ("max_attempts", "max_input_bytes", "min_free_bytes"):
        if key in config and (type(config[key]) is not int or config[key] < 1):
            raise ValueError("Invalid " + key)
    size = sum(project.file(rel).stat().st_size for rel in hashes)
    remaining = shutil.disk_usage(project.root).free - size
    count = 0
    for path in project.root.glob("candidate-*/job.json"):
        if path.parent.is_symlink() or path.is_symlink():
            continue
        record = json.loads(project.file(path).read_text())
        if record["manifest"] == project.path.name and record["revision"] == revision:
            count += 1
    blockers = []
    if count >= config.get("max_attempts", math.inf):
        blockers.append("Candidate attempt limit reached for this revision")
    if size > config.get("max_input_bytes", math.inf):
        blockers.append("Project exceeds max_input_bytes")
    if remaining < config.get("min_free_bytes", 0):
        blockers.append("Insufficient workspace for isolated copy")
    return dict(attempts=count, input_bytes=size, free_after_copy=remaining, blockers=blockers)


METRICS = ("opens", "drc", "return_path_breaks", "peak_temp_c", "drop_mv",
           "pair_skew_ps", "stub_mm", "vias", "length_mm", "runtime_s")


def regression(project, work, board, candidate, revision, measured=None):
    """Compare operator-supplied, fixed-seed measurements. Never infer simulation results."""
    import json
    from .verified import digest, fingerprint
    policy = project.config["build_review"]
    path = work / "review.json"
    if not path.exists():
        return {"issues": ["missing review.json"]}
    report = json.loads(project.file(path).read_text())
    issues = []
    if (report.get("revision") != revision or type(policy["seed"]) is not int
            or not report.get("toolchain") or not report.get("recipe")):
        issues.append("unbound revision, seed or recipe")
    rows = [report.get(k, {}) for k in ("baseline", "candidate")]
    for row, pcb in zip(rows, (board, candidate)):
        if (row.get("board") != digest(pcb) or type(row.get("seed")) is not int
                or row["seed"] != policy["seed"]):
            issues.append("board or seed mismatch")
        for artifact in ("bom", "positions", "measurements"):
            entry = row.get(artifact, {})
            if not entry.get("file"):
                issues.append("missing " + artifact)
                continue
            source = project.file(work / entry["file"])
            if not source.is_relative_to(work) or digest(source) != entry.get("sha256"):
                issues.append("unbound " + artifact)
    if measured:
        if measured["boards"] != [digest(board), digest(candidate)]:
            issues.append("measured boards changed")
        for index, side in enumerate(("baseline", "candidate")):
            supplied = rows[index].get("metrics", {})
            for key, value in measured[side].items():
                if key in supplied and supplied[key] != value:
                    issues.append(f"{side} disagrees with measured {key}")
            rows[index] = dict(rows[index], metrics={**supplied, **measured[side]})
    deltas = {}
    for key in METRICS:
        values = [row.get("metrics", {}).get(key) for row in rows]
        if any(type(v) not in (int, float) or not math.isfinite(v)
               or (v < 0 and key != "peak_temp_c") for v in values):
            issues.append("unresolved " + key)
            continue
        old, new = values
        deltas[key] = new - old
        if new > old or (key in ("opens", "drc") and new != 0):
            issues.append("regression or open finding: " + key)
    changed = [k for k in ("bom", "positions")
               if rows[0].get(k, {}).get("sha256") != rows[1].get(k, {}).get("sha256")]
    if changed and not str(report.get("assembly_explanation") or "").strip():
        issues.append("unexplained assembly change")
    return dict(issues=issues, changed=changed, deltas=deltas, review=fingerprint([report, measured]) if measured else fingerprint(report))


def routing_geometry(path):
    """Planar copper length including arcs. Via barrels are counted separately."""
    import pcbnew
    board = pcbnew.LoadBoard(str(path))
    if board is None:
        raise ValueError("Cannot read routing geometry")
    vias = length = 0
    for item in board.GetTracks():
        if isinstance(item, pcbnew.PCB_VIA):
            vias += 1
        else:
            length += item.GetLength()
    return dict(vias=vias, length_mm=round(length / 1e6, 6))


def measure_routes(project, work, board, target, counts):
    """Reuse verification DRC. Only claim measurements available from this run."""
    import json
    from . import drcguard
    from .verified import digest
    baseline = drcguard.drc_json(str(board))
    before = dict(routing_geometry(board), opens=len(baseline["unconnected_items"]),
                  drc=len(baseline["violations"]))
    after = dict(routing_geometry(target), opens=counts["unconnected_items"], drc=counts["violations"])
    record = work / "exit.json"
    if record.exists():
        seconds = json.loads(project.file(record).read_text()).get("runtime_s")
        if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0:
            after["runtime_s"] = seconds
    return {"baseline": before, "candidate": after, "boards": [digest(board), digest(target)]}
