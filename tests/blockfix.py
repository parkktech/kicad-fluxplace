"""A synthetic two-channel block for the replication tests.  Fictional parts, no design data: it is a fixture, not a circuit."""
import copy

from fluxplace import blockdef as BD

CH, COPIES = 2, 3                                   # channels per block, copies
DRV = {"FLAG": "1", "GND": "2", "IN": "3", "OUT": "4", "VM": "5"}
SHUNT = {"F1": "1", "S1": "2", "S2": "3", "F2": "4"}
AMP = {"OUT": "1", "GND": "2", "IN+": "3", "IN-": "4", "VS": "5"}


def bank(electrical="fixture-only"):
    comps, nets, tests = [], {"VM": [], "GND": [], "VS": []}, []
    port = lambda d, dom, shared=False: {"dir": d, "shared": shared, "domain": dom, "limits": {"v_max": 5}}
    ports = {"VM": port("power", "bank"), "GND": port("return", "gnd", True), "VS": port("power", "logic", True)}
    for n in range(1, CH + 1):
        u, r, a = f"U{n}", f"R{n}", f"U{n + CH}"
        comps += [{"ref": u, "value": "FIXTURE-SRC", "mpn": "FIXTURE-SRC", "lib": "Package_TO_SOT_SMD", "fp": "SOT-23-5", "pinmap": dict(DRV)},
                  {"ref": r, "value": "FIXTURE-SHUNT", "mpn": "FIXTURE-SHUNT", "lib": "Package_TO_SOT_SMD", "fp": "SOT-143", "pinmap": dict(SHUNT)},
                  {"ref": a, "value": "FIXTURE-AMP", "mpn": "FIXTURE-AMP", "lib": "Package_TO_SOT_SMD", "fp": "SOT-23-5", "pinmap": dict(AMP)}]
        nets["VM"].append([u, "VM"])
        nets["GND"] += [[u, "GND"], [a, "GND"]]
        nets["VS"].append([a, "VS"])
        nets.update({f"SW{n}": [[u, "OUT"], [r, "F1"]], f"KP{n}": [[r, "S1"], [a, "IN+"]], f"KN{n}": [[r, "S2"], [a, "IN-"]],
                     f"TERM{n}": [[r, "F2"]], f"IN{n}": [[u, "IN"]], f"FLAG{n}": [[u, "FLAG"]], f"ADC{n}": [[a, "OUT"]]})
        ports.update({f"TERM{n}": port("out", "bank"), f"IN{n}": port("in", "logic"), f"FLAG{n}": port("out", "logic"), f"ADC{n}": port("out", "logic")})
        tests += [{"name": f"load path {n}", "kind": "path", "pins": [[u, "VM"], [u, "OUT"], [r, "F1"], [r, "F2"]]},
                  {"name": f"force and sense {n}", "kind": "separate", "pins": [[r, "F1"], [r, "S1"], [r, "S2"], [r, "F2"]]}]
    tests.append({"name": "independent flags", "kind": "separate", "pins": [[f"U{n}", "FLAG"] for n in range(1, CH + 1)]})
    b = {"id": "fixture-two", "version": "1.0", "owner": "fluxplace tests", "source": "tests/blockfix.py", "license": "MIT",
         "reviews": {"electrical": {"status": electrical, "by": "tests", "evidence": "tests/blockfix.py"}}, "components": comps, "nets": nets, "ports": ports,
         "pinmaps": {c["ref"]: copy.deepcopy(c["pinmap"]) for c in comps}, "tests": tests,
         "layout": {"anchor": "U1", "rotations": [0, 90, 180, 270]}}
    return dict(b, sha256=BD.digest(b))


def instance(k, block="bank.block.json"):
    """Row k: refs U101.., channels CH k + 1 .."""
    ch = lambda n: f"CH{CH * k + n:02d}"
    ports = {"VM": f"BANK{k + 1}_VM", "GND": "GND", "VS": "+3V3"}
    for n in range(1, CH + 1):
        ports.update({f"TERM{n}": ch(n) + "_OUT", f"IN{n}": ch(n) + "_IN", f"FLAG{n}": ch(n) + "_FLAG", f"ADC{n}": ch(n) + "_ADC"})
    refs = {f"{p}{n}": f"{p}{(k + 1) * 100 + n}" for p, top in (("U", 2 * CH), ("R", CH)) for n in range(1, top + 1)}
    return {"block": block, "instance": "ABC"[k], "refs": refs, "ports": ports}


def spec(n=COPIES):
    return {"name": "fixture", "board": {}, "components": [], "nets": {}, "replicate": [instance(k) for k in range(n)]}
