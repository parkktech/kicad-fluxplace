"""Power stages: the parts that switch one transistor stand beside it.

A stage is read from the board alone, no names and no part list.  A power transistor is a `Q` with POWER_TAB_MM2 of pad
on one net.  On its small nets:
  gate     its gate net joins only signal-size pads: gate resistor, pull-down, clamp diode, driver (through the series resistor too)
  current  a shunt (resistor) or a power diode with CURRENT_PAD_MM2 of pad on a net of the transistor: they carry the switched current
rows(B) -> [{ref, to, pad, net, role, dist, target, limit}]; `limit` fails, `target` is reported.  A ground net or a rail makes no stage: a part that
touches the transistor only there is somebody else's."""
import math
import re

from . import netclass as NC

POWER_TAB_MM2 = 3.0      # the drain tab of a power package; an SOT-23 pad is about 1 mm2
CURRENT_PAD_MM2 = 2.0    # as netclass.POWER_PAD_MM2: 1206, SMB, a power tab
SMALL_NET = 12           # parts on a net of a stage; a supply has more
GATE_NET = 8             # parts on a gate net, and on an output wide enough to be classed as a supply
# role -> (target, limit) in mm, pad centre to pad centre
REACH = {"gate": (12.0, 25.0), "driver": (15.0, 30.0), "shunt": (12.0, 25.0), "diode": (15.0, 30.0)}
_R, _D = re.compile(r"^R\d"), re.compile(r"^D\d")
_CHIP = re.compile(r"^(U|IC)\d")


def _area(pads):
    return sum(p["w"] * p["h"] for p in pads)


def _gap(a, b):
    return min(math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for p in a for q in b)


def rows(B, cls=None):
    cls = NC.classify(B) if cls is None else cls
    nets = NC.net_pads(B)
    out = []
    for q, part in sorted(B["parts"].items()):
        tab = max((_area([p for p in part["pads"] if p["net"] == n]) for n in {p["net"] for p in part["pads"] if p["net"]}), default=0)
        if not re.match(r"^Q\d", q) or tab < POWER_TAB_MM2:
            continue
        for net in sorted({p["net"] for p in part["pads"] if p["net"]}):
            n = len({p["ref"] for p in nets.get(net, ())})
            if NC.is_ground(net) or n > (GATE_NET if (cls.get(net) or {}).get("class") == "rail" else SMALL_NET):
                continue
            mine = [p for p in nets[net] if p["ref"] == q]
            others = [p for p in nets[net] if p["ref"] != q]
            gate = 0 < len(others) <= GATE_NET and len(mine) == 1 and _area(mine) <= tab / 2 and all(_area([p]) < CURRENT_PAD_MM2 for p in others)
            for ref in sorted({p["ref"] for p in others}):
                ps = [p for p in others if p["ref"] == ref]
                if gate:
                    role = "driver" if _CHIP.match(ref) else "gate" if _R.match(ref) or _D.match(ref) else None
                else:
                    big = _area(ps) >= CURRENT_PAD_MM2
                    role = None if not big else "shunt" if _R.match(ref) else "diode" if _D.match(ref) else None
                if role:
                    out.append(_row(ref, q, mine, ps, net, role))
                if gate and _R.match(ref):                    # the chip behind the series resistor drives this gate
                    for far in {p["net"] for p in B["parts"][ref]["pads"]} - {net}:
                        if far and not NC.is_ground(far) and len(nets.get(far, ())) == 2:
                            out += [_row(p["ref"], q, mine, [p], net, "driver") for p in nets[far] if _CHIP.match(p["ref"])]
    best = {}
    for r in out:                                             # one row per pair: the shortest way they are tied
        k = (r["ref"], r["to"])
        if k not in best or r["dist"] < best[k]["dist"]:
            best[k] = r
    return [best[k] for k in sorted(best)]


def _row(ref, q, mine, ps, net, role):
    target, limit = REACH[role]
    return {"ref": ref, "to": q, "pad": mine[0]["num"], "net": net, "role": role, "dist": _gap(mine, ps), "target": target, "limit": limit}
