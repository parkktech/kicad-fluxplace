"""Evaluate sourced part records against operator-defined component requirements."""
from datetime import date
import math


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def qualify(spec, part):
    req = spec.get("qualification")
    issues, margins = [], {}
    lifecycle = str(part.get("lifecycle", "")).lower()
    if lifecycle in ("obsolete", "eol", "discontinued", "nrnd", "end of life"):
        issues.append("lifecycle " + lifecycle)
    if req is None:
        return issues, margins
    if lifecycle != "active" or not part.get("manufacturer") or not part.get("source"):
        issues.append("missing active manufacturer record")
    for key in ("pinout", "polarity", "footprint", "package"):
        if key in req and (not req[key] or part.get(key) != req[key]):
            issues.append(key + " mismatch")
    for axis, maximum in req.get("max_mm", {}).items():
        value = part.get("dimensions_mm", {}).get(axis)
        if not number(value) or not number(maximum) or not 0 < value <= maximum:
            issues.append("envelope " + axis)
    for name, demand in req.get("limits", {}).items():
        limit = part.get("ratings", {}).get(name, {})
        lo, hi = limit.get("min"), limit.get("max")
        low, high = demand.get("min"), demand.get("max")
        factor = demand.get("factor", 1)
        if (not limit.get("page") or not demand.get("unit") or limit.get("unit") != demand["unit"]
                or not all(number(x) for x in (lo, hi, low, high, factor))
                or not 0 < factor <= 1 or lo > hi or low > high or (factor != 1 and hi <= 0)):
            issues.append("unresolved " + name)
            continue
        margins[name] = min(low-lo, hi*factor-high)
        if margins[name] < 0:
            issues.append("outside derated " + name)
    return issues, margins


def shortlist(specs, parts, ref, policy, hashes=None):
    from .sourcing import unit_price_at
    selected = parts[ref]
    group = [s for s in specs if not s.get("dnp") and s.get("mpn") == selected["mpn"]]
    if not group or not any(s["ref"] == ref for s in group):
        raise ValueError("Reference is not populated")
    need = len(group) * policy["quantity"]
    rows = []
    for candidate in [selected, *selected.get("alternatives", [])]:
        failures = set()
        ds = candidate.get("datasheet") or {}
        if hashes is not None and (not ds.get("file") or not ds.get("sha256") or
                                   hashes.get(ds["file"]) != ds["sha256"] or
                                   not ds.get("pin_check_by") or not ds.get("land_check_by")):
            failures.add("unverified datasheet or land pattern")
        for spec in group:
            if not spec.get("qualification"):
                failures.add("no qualification contract")
            if candidate is not selected and not all((spec.get("qualification") or {}).get(k)
                                                    for k in ("pinout", "polarity", "limits")):
                failures.add("incomplete substitution contract")
            failures.update(qualify(spec, candidate)[0])
            for key in ("package", "footprint"):
                if not candidate.get(key) or candidate[key] != parts.get(spec["ref"], {}).get(key):
                    failures.add(key + " mismatch")
        for offer in candidate.get("offers") or [{}]:
            reasons = set(failures)
            try:
                age = (date.today()-date.fromisoformat(offer.get("as_of", ""))).days
            except (TypeError, ValueError):
                age = -1
            if (not offer.get("source") or not candidate.get("mpn") or offer.get("mpn") != candidate["mpn"]
                    or not 0 <= age <= policy["max_age_days"]):
                reasons.add("stale or unbound offer")
            cost = None
            buy = need
            tiers = offer.get("usd", [])
            fee = offer.get("assembly_usd")
            if (not isinstance(tiers, list) or not tiers or not all(isinstance(t, list) and len(t) == 2 for t in tiers) or not number(fee) or fee < 0 or not all(
                    type(q) is int and q > 0 and number(u) and u > 0 for q, u in tiers)):
                reasons.add("unpriced")
            else:
                unit, minimum = unit_price_at(tiers, need)
                buy = max(need, minimum)
                cost = round(buy * unit + fee, 6)
            if type(offer.get("stock")) is not int or offer["stock"] < buy:
                reasons.add("insufficient stock")
            rows.append(dict(mpn=candidate.get("mpn"), source=offer.get("source"), buy=buy,
                             usd=cost, issues=sorted(reasons)))
    rows.sort(key=lambda r: (bool(r["issues"]), r["usd"] is None, r["usd"]))
    return dict(required=need, offers=rows[:10], total=len(rows), suggestions_only=True)
