"""Part facts and 3D models of the board's previous versions, read before any network lookup.

    [parts]
    prior = ["spec-v1.json", {spec = "spec-v2.json", board = "v2.kicad_pcb"}, "BOM-v1.csv"]

Paths are relative to the constraints file; an earlier entry wins.  A match needs the same manufacturer part number: facts that depend on
the footprint (pin map citation, land pattern, 3D model) also need the same footprint.  Stock is never taken from here, it goes stale.
"""
import csv
import os

KEYS_PART = ("mfr", "package")
KEYS_FOOTPRINT = ("pinmap_source", "pin_alias", "landpattern")


def _entries(cons):
    for e in ((cons or {}).get("parts") or {}).get("prior") or ():
        if isinstance(e, str):
            e = {"bom" if e.lower().endswith(".csv") else "spec": e}
        yield e


def resolve(cons, path):
    """Called by constraints.load: make the paths absolute and stop on one that does not exist (the owner named it)."""
    base, out = os.path.dirname(os.path.abspath(path)), []
    for e in _entries(cons):
        e = {k: os.path.normpath(os.path.join(base, v)) for k, v in e.items()}
        for k, v in e.items():
            if k not in ("spec", "bom", "board") or not os.path.isfile(v):
                raise SystemExit(f"[parts] prior: {k} = {v} is not a spec, bom or board file on disk")
        if "board" in e and "spec" not in e:
            raise SystemExit(f"[parts] prior: board {e['board']} needs its spec beside it (the part numbers are read there)")
        out.append(e)
    if out:
        cons["parts"]["prior"] = out


def _components(e):
    from . import blockdef as BD
    if "spec" in e:
        yield from BD.load_spec(e["spec"]).get("components", [])
    if "bom" in e:
        with open(e["bom"], newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                r = {(k or "").strip().lower(): v for k, v in r.items()}
                yield {"mpn": r.get("mpn"), "mfr": r.get("manufacturer") or r.get("mfr"), "package": r.get("package")}


def facts(cons):
    """{normalised MPN: {"matched", "manufacturer", "package", "source", "by_fp": {footprint: {...}}}}, shaped like a partdata row."""
    from . import parts as P
    out = {}
    for e in _entries(cons):
        src = "prior:" + os.path.basename(e.get("spec") or e["bom"])
        for c in _components(e):
            if not c.get("mpn"):
                continue
            row = out.setdefault(P._norm(c["mpn"]), {"matched": c["mpn"], "source": src, "by_fp": {}})
            for k, name in (("mfr", "manufacturer"), ("package", "package")):
                if c.get(k) and c[k] != "-":
                    row.setdefault(name, c[k])
            fp = P.fp_name(c)
            if fp and c.get("pinmap_source"):
                row["by_fp"].setdefault(fp, {"pinmap": c.get("pinmap"), **{k: c[k] for k in KEYS_FOOTPRINT if c.get(k)}})
    return out


def footprint_fields(row, comp):
    """The citation fields of a prior part with the same footprint and the same pin map; {} otherwise."""
    from . import parts as P
    got = ((row or {}).get("by_fp") or {}).get(P.fp_name(comp)) or {}
    if not got or (got.get("pinmap") or None) != (comp.get("pinmap") or None):
        return {}
    return {k: v for k, v in got.items() if k in KEYS_FOOTPRINT and not comp.get(k)}


def models(cons):
    """{(normalised MPN, footprint name): (file, offset, rotation, board)} of real bodies on the previous boards."""
    from . import blockdef as BD, kicad_io as IO, parts as P, partsgate as PG, review as R
    out = {}
    for e in _entries(cons):
        if "board" not in e:
            continue
        mpn = {c.get("ref"): c.get("mpn") for c in BD.load_spec(e["spec"]).get("components", [])}
        for fp in IO.load(e["board"]).GetFootprints():
            m = mpn.get(fp.GetReference())
            for b in fp.Models() if m else ():
                f = R.resolve_model(b.m_Filename, e["board"])
                if os.path.isfile(f) and not PG._STANDIN.search(os.path.basename(f)) and (b.m_Scale.x, b.m_Scale.y, b.m_Scale.z) == (1, 1, 1):
                    out.setdefault((P._norm(m), str(fp.GetFPID().GetUniStringLibItemName())),
                                   (f, (b.m_Offset.x, b.m_Offset.y, b.m_Offset.z), (b.m_Rotation.x, b.m_Rotation.y, b.m_Rotation.z), e["board"]))
                    break
    return out
