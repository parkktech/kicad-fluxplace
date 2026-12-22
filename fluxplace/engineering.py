"""Optional engineering screens using routed geometry and explicit project limits."""
import math
from . import power, impedance


def positive(x):
    if type(x) not in (int, float) or not math.isfinite(x) or x <= 0:
        raise ValueError("expected a positive finite value")
    return x


def estimate(facts, rule):
    kind = rule["kind"]
    if kind == "bend":
        return 100 * positive(rule["neutral_offset_mm"]) / positive(rule["radius_mm"]), "percent"
    if kind == "bend_via_clearance":
        left, top, right, bottom = rule["rect"]
        if not all(math.isfinite(v) for v in rule["rect"]) or not (left < right and top < bottom):
            raise ValueError("invalid bend rectangle")
        if not facts["vias"]:
            raise ValueError("no vias to measure")
        return min(math.hypot(max(left-v["x"], 0, v["x"]-right),
                              max(top-v["y"], 0, v["y"]-bottom)) - positive(v["dia_mm"])/2
                   for v in facts["vias"]), "mm to via copper"
    net = rule["net"]
    if kind == "thermal_vias":
        x, y, u, v = rule["rect"]
        if not (x < u and y < v):
            raise ValueError("invalid thermal rectangle")
        bore = positive(rule["min_drill_mm"])
        return sum(t["net"] == net and x <= t["x"] <= u and y <= t["y"] <= v
                   and t["drill_mm"] >= bore and t["layers"] == rule["span"] for t in facts["vias"]), "vias"
    tracks = [t for t in facts["track_geom"] if t["net"] == net and
              ("layer" not in rule or rule["layer"] == t["layer"])]
    if not tracks:
        raise ValueError("no matching copper")
    if kind == "impedance":
        target = positive(rule["target_ohm"])
        errors = []
        for t in tracks:
            g = impedance.geometry(facts["stackup"], facts["plane_layers"], t["layer"])
            if not g or not g["model"]:
                raise ValueError("missing reference geometry")
            z = positive(impedance.z_single(positive(t["width"]), g))
            errors.append(abs(z-target))
        return max(errors), "ohm deviation"
    amps = positive(rule["amps"])
    widths = [positive(t["width"]) for t in tracks]
    if isinstance(rule["oz"], dict):
        weights = [positive(rule["oz"][t["layer"]]) for t in tracks]
    else:
        weights = [positive(rule["oz"])] * len(tracks)
    section = min(w * oz for w, oz in zip(widths, weights))
    if kind == "density":
        return amps / (section * power.CU_UM_PER_OZ / 1000), "A/mm2"
    lengths = [positive(t["len"]) for t in tracks]
    if kind in ("drop", "loss"):
        drop = sum(power.neck_drop_mv(amps, length, w, oz)
                   for length, w, oz in zip(lengths, widths, weights))
        return (drop, "mV") if kind == "drop" else (amps * drop, "mW")
    if kind == "rise":
        return power.neck_heat_c(amps, sum(lengths), section, 1), "C rise"
    raise ValueError("unknown screen")


def check(facts, cons):
    from .review import _f, FAIL, INFO
    result = []
    for rule in (cons or {}).get("engineering", {}).get("screen", []):
        label = f"{rule.get('kind')} {rule.get('net', rule.get('name', ''))}"
        try:
            minimum = rule["kind"] in ("thermal_vias", "bend_via_clearance")
            bound = positive(rule["min" if minimum else "max"])
            value, unit = estimate(facts, rule)
            if not math.isfinite(value):
                raise ValueError("nonfinite estimate")
            failed = value < bound if minimum else value > bound
            result.append(_f(FAIL if failed else INFO, "ENGINEERING_LIMIT",
                             f"{label} screen {value:.5g} {unit}, limit {bound:g}, "
                             f"margin {(value-bound if minimum else bound-value):.5g}"))
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            result.append(_f(FAIL, "ENGINEERING_UNRESOLVED", f"{label} unresolved ({exc})"))
    return result
