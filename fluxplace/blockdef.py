"""Reusable circuit blocks: one reviewed block file, replicated by a spec.

A spec asks for copies:            {"components": [...], "nets": {...}, "replicate": [
    {"block": "bank.block.json", "instance": "A", "refs": {"U1": "U101", ...}, "ports": {"VM": "BANK1_VM", ...}}]}
`expand()` returns the flat spec every other command reads.  `schematic` writes it beside the drawing; `parts` gates it.

Block file (JSON): id, version, components + nets (spec convention, local names), ports {net: {dir, shared}}, pinmaps
{ref: {name: pad}}, sha256 (digest() of the circuit: a changed block needs a new one); optional record: source, owner, license, per port
`domain` and `limits`, tests [{kind: path|separate, pins: [[ref, pin], ...]}], reviews {NAME: {status, by, evidence}}.

Refused (ValueError, nothing written), because the result would not be the circuit the block describes: no id / version, an untyped port, a
circuit that differs from its sha256, an unconnected part, a private dead-end net, a duplicate ref, a private net that meets another net of
the same name, a non-shared port tied to one parent net by two instances, a pin map override, a failed test.

What else a project demands of a block is its own policy, off by default:
    [blocks]
    require = ["source", "license", "tests", "port.limits"]     # record fields that must be there
    reviews = ["electrical"]                                    # reviews that must be `approved` with `by` and `evidence`
    level = "FAIL"                                              # or WARN
-> BLOCK_RECORD_INCOMPLETE, BLOCK_NOT_APPROVED in `parts` / `ready`; at FAIL they have no waiver.
"""
import copy
import hashlib
import json
import os
from collections import Counter

DIRS = ("in", "out", "bidir", "power", "return", "passive")


def digest(block):
    """sha256 of what makes the circuit: parts, pin maps, connectivity, ports, tests.  Never the paperwork."""
    core = {k: block.get(k) for k in ("components", "nets", "ports", "pinmaps", "tests")}
    core["components"] = sorted(core["components"] or [], key=lambda c: str(c.get("ref")))
    core["nets"] = {n: sorted([str(r), str(p)] for r, p in v) for n, v in (core["nets"] or {}).items()}
    return hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _pad(comp, pin):
    return str((comp.get("pinmap") or {}).get(str(pin), pin))


def graph(spec):
    """{net: {(ref, pad)}} with pin names resolved to pads, and {(ref, pad): net}; a pad on two nets raises."""
    comps = {c["ref"]: c for c in spec.get("components", [])}
    nets, at = {}, {}
    for n, pins in (spec.get("nets") or {}).items():
        for r, p in pins:
            if r not in comps:
                raise ValueError(f"net {n}: unknown part {r}")
            k = (r, _pad(comps[r], p))
            if at.setdefault(k, n) != n:
                raise ValueError(f"{r} pad {k[1]} is on two nets: {at[k]} and {n}")
            nets.setdefault(n, set()).add(k)
    return nets, at


def _test(t, comps, at):
    """-> None or why the test fails.  path: consecutive pins share a net or a part.  separate: every pin on its own net."""
    pins = [(str(r), str(p)) for r, p in t.get("pins", [])]
    for r, p in pins:
        if r not in comps:
            return f"unknown part {r}"
    net = [at.get((r, _pad(comps[r], p))) for r, p in pins]
    if None in net:
        r, p = pins[net.index(None)]
        return f"{r}.{p} is not connected"
    if t.get("kind") == "path":
        for i in range(len(pins) - 1):
            if net[i] != net[i + 1] and pins[i][0] != pins[i + 1][0]:
                return f"open between {'.'.join(pins[i])} and {'.'.join(pins[i + 1])}"
        return None
    if t.get("kind") == "separate":
        dup = [n for n, k in Counter(net).items() if k > 1]
        return f"pins share net {dup[0]}" if dup else None
    return f"unknown test kind {t.get('kind')!r}"


def problems(block):
    """Every reason the block cannot be reused, [] when none."""
    out = [f"no {k}" for k in ("id", "version") if not block.get(k)]
    comps = {}
    for c in block.get("components") or []:
        if c.get("ref") in comps:
            out.append(f"duplicate ref {c.get('ref')}")
        comps[c.get("ref")] = c
    if not comps:
        return out + ["no components"]
    try:
        nets, at = graph(block)
    except ValueError as e:
        return out + [str(e)]
    ports = block.get("ports") or {}
    if not ports:
        out.append("no typed ports")
    for n, p in sorted(ports.items()):
        if n not in nets:
            out.append(f"port {n} is not a net of the block")
        if not isinstance(p, dict) or p.get("dir") not in DIRS or not isinstance(p.get("shared"), bool):
            out.append(f"port {n} needs dir ({'|'.join(DIRS)}) and shared (true|false)")
    used = {r for r, _ in at}
    for r in sorted(set(comps) - used):
        out.append(f"{r} is connected to nothing")
    for n, k in sorted(nets.items()):
        if len(k) < 2 and n not in ports:
            out.append(f"private net {n} has one endpoint")
    maps = block.get("pinmaps") or {}
    for r, c in sorted(comps.items()):
        if (c.get("pinmap") or None) != (maps.get(r) or None):
            out.append(f"{r}: pin map differs from the reviewed pinmaps entry")
    for t in block.get("tests") or []:
        why = _test(t, comps, at)
        if why:
            out.append(f"test {t.get('name') or t.get('kind')}: {why}")
    if block.get("sha256") != digest(block):
        out.append("circuit does not match its sha256 (changed without a new version)")
    return out


def record(block):
    """What the block says about itself, carried into the expanded spec for the policy check: {field: present}, {review: status}."""
    ports = list((block.get("ports") or {}).values())
    have = {k: bool(block.get(k)) for k in ("source", "owner", "license", "tests")}
    have.update({f"port.{k}": all(p.get(k) for p in ports) for k in ("domain", "limits")})
    rv = {n: (r.get("status") or "open") if r.get("status") != "approved" or (r.get("by") and r.get("evidence")) else "approved without reviewer or evidence"
          for n, r in (block.get("reviews") or {}).items()}
    return {"have": sorted(k for k, v in have.items() if v), "reviews": rv}


def expand(spec, base="."):
    """-> a flat copy of `spec` with every `replicate` entry instantiated; the input is returned as is when it has none."""
    if not spec.get("replicate"):
        return spec
    out = copy.deepcopy(spec)
    rows = out.pop("replicate")
    comps, nets = out.setdefault("components", []), out.setdefault("nets", {})
    refs = {c["ref"] for c in comps}
    parent = set(nets)
    private, tied, inst, records, seen = {}, {}, {}, {}, {}
    err = []
    for row in rows:
        name, path = row.get("instance"), os.path.join(base, row.get("block", ""))
        if not name or name in inst:
            raise ValueError(f"replicate: instance name {name!r} is missing or used twice")
        if path not in seen:
            with open(path) as fh:
                seen[path] = json.load(fh)
            bad = problems(seen[path])
            if bad:
                raise ValueError(f"block {os.path.basename(path)} cannot be reused: " + "; ".join(bad))
        blk = seen[path]
        ports, rmap, pmap = blk["ports"], row.get("refs") or {}, row.get("ports") or {}
        if row.get("pinmaps") or row.get("components"):
            err.append(f"{name}: an instance cannot change the pin map or parts of a reviewed block")
        local = [c["ref"] for c in blk["components"]]
        if set(rmap) != set(local):
            err.append(f"{name}: refs must name every part of the block once (missing {sorted(set(local) - set(rmap))}, "
                       f"unknown {sorted(set(rmap) - set(local))})")
            continue
        if set(pmap) != set(ports):
            err.append(f"{name}: ports must connect every port (missing {sorted(set(ports) - set(pmap))}, unknown {sorted(set(pmap) - set(ports))})")
            continue
        dup = sorted(r for r, n in Counter(rmap.values()).items() if n > 1 or r in refs)
        if dup:
            err.append(f"{name}: duplicate ref(s) {', '.join(dup)}")
            continue
        refs |= set(rmap.values())
        for c in blk["components"]:
            comps.append(dict(copy.deepcopy(c), ref=rmap[c["ref"]], block_instance=name))
        for port, n in sorted(pmap.items()):
            who = tied.setdefault(n, [])
            if who and not (ports[port]["shared"] and all(s for _i, _p, s in who)):
                err.append(f"{name}.{port}: net {n} also serves {who[0][0]}.{who[0][1]}, and the port is not shared")
            who.append((name, port, ports[port]["shared"]))
        for n, pins in blk["nets"].items():
            g = pmap[n] if n in ports else f"{name}_{n}"
            if n not in ports:
                private[g] = name
            nets.setdefault(g, []).extend([[rmap[r], p] for r, p in pins])
        inst[name] = {"block": blk["id"], "version": blk["version"], "sha256": blk["sha256"], "refs": rmap,
                      "anchor": (blk.get("layout") or {}).get("anchor"), "rotations": (blk.get("layout") or {}).get("rotations") or []}
        records[blk["id"]] = record(blk)
    for g, name in sorted(private.items()):
        if g in parent or g in tied:
            err.append(f"{name}: private net {g} is also used outside the block")
    if err:
        raise ValueError("replicate: " + "; ".join(err))
    graph(out)                                            # every pad on one net, every ref known
    out["block_instances"] = inst
    out["block_records"] = records
    return out


def files_of(path):
    """Paths of the block files the spec at `path` replicates; [] when it has none or cannot be read."""
    import json
    try:
        with open(path) as fh:
            rows = json.load(fh).get("replicate") or []
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    base = os.path.dirname(os.path.abspath(path))
    return sorted({os.path.normpath(os.path.join(base, r["block"])) for r in rows if isinstance(r, dict) and r.get("block")})


def load_spec(path):
    """json.load + expand, block files beside the spec.  A refusal is a one-line SystemExit."""
    with open(path) as fh:
        spec = json.load(fh)
    try:
        return expand(spec, os.path.dirname(os.path.abspath(path)))
    except (OSError, ValueError, KeyError) as e:
        raise SystemExit(f"{os.path.basename(path)}: {e}")


def refuse_write(path, what):
    """A command that would write an expanded spec over one that replicates blocks stops here: the copies would lose their block."""
    if files_of(path):
        raise SystemExit(f"{what}: {os.path.basename(path)} replicates block files; nothing written. Change the block file (new version, new sha256) "
                         "or the instance, not the expanded copy")


def policy_findings(spec, cons=None):
    """[(level, code, msg)] of the replicated blocks against the project's [blocks] policy; [] without one."""
    p = (cons or {}).get("blocks") or {}
    lvl, out = "WARN" if str(p.get("level", "FAIL")).upper() == "WARN" else "FAIL", []
    for b, r in sorted((spec.get("block_records") or {}).items()):
        miss = [k for k in p.get("require") or [] if k not in r["have"]]
        if miss:
            out.append((lvl, "BLOCK_RECORD_INCOMPLETE", f"block {b}: the project requires {', '.join(miss)}"))
        for n in p.get("reviews") or []:
            st = r["reviews"].get(n, "missing")
            if st != "approved":
                out.append((lvl, "BLOCK_NOT_APPROVED", f"block {b}: {n} review is {st} - not for layout"))
    return out


def compare(spec, want):
    """Logical difference of two specs as [str], [] when every ref, MPN, net and pad agrees."""
    a, b = ({c["ref"]: c for c in s.get("components", [])} for s in (spec, want))
    out = [f"part only in {w}: {r}" for w, rs in (("result", set(a) - set(b)), ("design", set(b) - set(a))) for r in sorted(rs)]
    out += [f"{r}: MPN {a[r].get('mpn')} vs {b[r].get('mpn')}" for r in sorted(set(a) & set(b)) if a[r].get("mpn") != b[r].get("mpn")]
    (na, _), (nb, _) = graph(spec), graph(want)
    ga, gb = ({frozenset(v): n for n, v in x.items()} for x in (na, nb))
    out += [f"connection only in {w}: {g[k]} {sorted(k)[:4]}" for w, g, d in
            (("result", ga, set(ga) - set(gb)), ("design", gb, set(gb) - set(ga))) for k in sorted(d, key=sorted)]
    return out
