"""layerplan: what each copper layer is for, whether the layer count is enough, and the question when it is not.

A table of structures per layer count (STRUCTURES) says which layer carries signals, ground or supply areas, and when a structure
applies.  Rules every structure follows; one that breaks a rule names it in `gives_up`, and violations() finds exactly those:
  * every signal layer lies next to a ground layer, so every track has its return path beside it;
  * a supply layer lies next to ground;
  * planes lie in mirrored places, so the board does not warp.
Controlled pairs and RF go on layers next to a ground layer (controlled_layers), those that touch no supply layer first.

Roles written in the constraints always win: `[preroute] signal_layers / plane_layers`, `[stackup] planes` (preroute.layer_split).  Where
they leave a supply that needs an area without a layer that may carry one, conflict() says so before routing and gives the lines to
write.  "Needs an area" = `[power."NET"]` asks for a pour and its width is over the pour limit (power.POUR_OVER_MM); a narrower one is
laid as a track of its full width.  The whole-board engine lays supply areas only on plane layers BETWEEN the first and the last
plane layer, so it needs three plane layers; the net-by-net flow pours on the layers the tracks lie on.

FluxPlace never adds a layer by itself: it reports, it asks (questions.py), the person decides."""
import math

from . import netclass as NC, power as PW, preroute as PR

FAIL, WARN = "FAIL", "WARN"
ALTIUM4 = "Altium, PCB Stackup Basics (resources.altium.com/p/pcb-stackup-basics)"
ICD = "ICD application note AN2011_2, Multilayer PCB Stackup Planning (B. Olney)"
RULES = "derived from the three rules above, no published structure cited"

# one letter per copper layer from the front to the back: S signals, G ground, P supply areas.  Per count: the lightest first, the
# first one with enough P layers is taken.
STRUCTURES = {
    2: [{"stack": "SS", "when": "no controlled pair or RF net; ground is a pour on both sides, supplies are tracks or local pours",
         "gives_up": ["signal without ground"], "source": RULES}],
    4: [{"stack": "SGGS", "when": "no supply needs an area: supplies are tracks on the signal layers", "gives_up": [], "source": ALTIUM4},
        {"stack": "SGPS", "when": "supplies need areas; controlled pairs only on the front, the back refers to the supply layer",
         "gives_up": ["signal without ground"], "source": ICD + ": planes in the centre, each signal layer close to its plane"}],
    6: [{"stack": "SGSSGS", "when": "no supply needs an area; most signal layers", "gives_up": [],
         "source": ICD + ": two signal layers between the planes of a four-layer board"},
        {"stack": "SGSPGS", "when": "supplies need areas", "gives_up": ["planes not mirrored"], "source": ALTIUM4}],
    8: [{"stack": "SGSGGSGS", "when": "no supply needs an area", "gives_up": [],
         "source": ICD + ": two planes added in the centre of the six-layer board"},
        {"stack": "SGSPGSGS", "when": "supplies need one layer of areas", "gives_up": [], "source": ALTIUM4},
        {"stack": "SGPGSPGS", "when": "supplies need two layers of areas", "gives_up": ["planes not mirrored"], "source": RULES}],
    10: [{"stack": "SGSSGGSSGS", "when": "no supply needs an area; six signal layers", "gives_up": [],
          "source": ICD + ": six routing layers and four planes"},
         {"stack": "SGSSGPGSGS", "when": "supplies need one layer of areas", "gives_up": ["planes not mirrored"], "source": RULES},
         {"stack": "SGSPGGPSGS", "when": "supplies need two layers of areas", "gives_up": [], "source": RULES}],
}
COUNTS = tuple(sorted(STRUCTURES))
WORD = {"S": "Sig", "G": "GND", "P": "PWR"}


def spell(stack):
    """'SGPS' -> 'Sig/GND/PWR/Sig'"""
    return "/".join(WORD[c] for c in stack)


def violations(stack):
    """The rules a structure breaks, each once."""
    beside = lambda i: stack[max(0, i - 1):i] + stack[i + 1:i + 2]                                 # noqa: E731
    out = []
    if any(c == "S" and "G" not in beside(i) for i, c in enumerate(stack)):
        out.append("signal without ground")
    if any(c == "P" and "G" not in beside(i) for i, c in enumerate(stack)):
        out.append("supply without ground")
    if any((a == "S") != (b == "S") for a, b in zip(stack, reversed(stack))):
        out.append("planes not mirrored")
    return out


def controlled_layers(stack):
    """Indices of the signal layers a controlled pair or RF net may use: next to ground; those beside a supply layer come last."""
    beside = lambda i: stack[max(0, i - 1):i] + stack[i + 1:i + 2]                                 # noqa: E731
    ok = [i for i, c in enumerate(stack) if c == "S" and "G" in beside(i)]
    return sorted(ok, key=lambda i: ("P" in beside(i), i))


def names(n):
    return ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]


def structure(n, power_layers=0):
    """The first structure of `n` layers with at least `power_layers` supply layers, else the one with the most; None for a count
    without a table (an odd one, one or more than ten)."""
    rows = STRUCTURES.get(n)
    if not rows:
        return None
    return next((r for r in rows if r["stack"].count("P") >= power_layers), max(rows, key=lambda r: r["stack"].count("P")))


# ------------------------------------------------------------------ what the board asks for
def engine_on(cons):
    from . import autoroute as AR
    return bool(AR.config(cons).get("enable"))


def supplies(cons, layers):
    """{net: power.rail()} of the declared supplies that are no ground."""
    return {n: r for n, r in PW.plan(cons, layers=layers).items() if r and not NC.is_ground(n)}


def needs_area(rail):
    """A pour whose width no reasonable track has."""
    return bool(rail["pour"]) and (rail.get("track_mm") or 0) > rail["pour_over_mm"]


def area_layers(copper, planes):
    """The plane layers the whole-board engine lays supply areas on (see the head of this file)."""
    return [l for l in copper if l in planes][1:-1]


def written(cons):
    """The constraint that fixes the roles, or None."""
    pc, st = (cons or {}).get("preroute") or {}, (cons or {}).get("stackup") or {}
    for key in ("signal_layers", "plane_layers"):
        if isinstance(pc.get(key), list):
            return f"[preroute] {key}"
    return "[stackup] planes" if st.get("planes") else None


def roles(B, cons, rails=None):
    """The role of every copper layer.  -> {stack, roles {layer: S|G|P}, source, structure (row of the table | None)}.
    Written roles win, then what the board shows (preroute.layer_split); a board that shows no plane at all gets the structure for its
    count and its supplies as a proposal."""
    cu = list(B["copper"])
    rails = supplies(cons, len(cu)) if rails is None else rails
    sig, planes = PR.layer_split(B, cons)
    src = written(cons) or ("planes of the board" if planes else None)
    if src is None:
        row = structure(len(cu), int(any(needs_area(r) for r in rails.values())))
        stack, src = (row["stack"], "structure table") if row else ("S" * len(cu), "no structure for this count")
    else:
        mid = set(area_layers(cu, planes)) if any(r["pour"] for r in rails.values()) else set()
        held = {l: {z["net"] for z in B["zones"] if z["net"] and not z["keepout"] and l in z["layers"]} for l in planes}
        mid |= {l for l, on in held.items() if on and not any(NC.is_ground(n) for n in on)}      # a plane that carries only supplies
        stack = "".join("S" if l in sig else "P" if l in mid else "G" for l in cu)
        row = next((r for r in STRUCTURES.get(len(cu), ()) if r["stack"] == stack), None)
    return {"stack": stack, "roles": dict(zip(cu, stack)), "source": src, "structure": row}


def lines_for(copper, stack):
    """The constraint lines that write a structure down."""
    q = lambda want: ", ".join(f'"{l}"' for l, c in zip(copper, stack) if (c == "S") == want)        # noqa: E731
    return ["[preroute]", f"signal_layers = [{q(True)}]", f"plane_layers = [{q(False)}]"]


def conflict(B, cons, rails=None):
    """The written or shown roles against the supplies.  -> [(level, code, text, {"nets", "propose"})].
    `propose`: a structure of the same count that has a layer for them; None when only another count has one."""
    cu = list(B["copper"])
    rails = supplies(cons, len(cu)) if rails is None else rails
    wide = sorted(n for n, r in rails.items() if needs_area(r))
    out = []
    engine = engine_on(cons)
    sig, planes = PR.layer_split(B, cons)
    stack = roles(B, cons, rails)["stack"]
    if wide and not (area_layers(cu, planes) if engine else "P" in stack):
        row = structure(len(cu), 1)
        may = row and "P" in row["stack"] and (not engine or area_layers(cu, [l for l, c in zip(cu, row["stack"]) if c != "S"]))
        propose = row["stack"] if may else None
        big = max(wide, key=lambda n: rails[n]["track_mm"])
        text = (f"{len(wide)} supply(ies) need an area and no layer may carry one ({', '.join(wide[:6])}{' ...' if len(wide) > 6 else ''}; "
                f"{big} needs {rails[big]['track_mm']:g} mm): plane layers {', '.join(planes) or 'none'}"
                + (", supply areas go only between the first and the last of at least three" if engine else "")
                + "; they would be laid as tracks over the signal layers. ")
        text += (f"Write {spell(propose)}: " + " ".join(lines_for(cu, propose)[1:]) if propose else
                 f"No structure of {len(cu)} layers has such a layer" + (" for the whole-board engine" if engine else ""))
        out.append((FAIL if engine else WARN, "LAYER_ROLES_NO_AREA", text, {"nets": wide, "propose": propose}))
    ok = {cu[i] for i in controlled_layers(stack)}
    if planes:                                                       # a board without planes has its ground in pours
        for fam, p in sorted(((cons or {}).get("pairs") or {}).items()):
            on = p.get("layers") if isinstance(p, dict) else None
            bad = [l for l in on or () if l in sig and l not in ok] if isinstance(on, list) else []
            if bad:
                out.append((WARN, "LAYER_PAIR_NO_GROUND", f"pairs {fam} may run on {', '.join(bad)}: no ground layer beside it; "
                            f"layers with one: {', '.join(cu[i] for i in controlled_layers(stack)) or 'none'}", {"nets": [], "propose": None}))
    return out
