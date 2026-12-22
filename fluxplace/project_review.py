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
