"""Facts with their evidence, for a decision that cites them: a rating from a datasheet on file, a size from the footprint itself.

`ratings` returns what the datasheet manifest holds for a part number, each with the page it came from, and only while the file on disk is the
one that was read.  `courtyard` measures the footprint's own courtyard.  Nothing is looked up online and nothing is estimated.
"""
import glob
import os
import re


def ratings(mpn, ds_dir):
    """-> ({fact: {"value", "source"}}, why the part has none or None)."""
    from . import elec as EL, partdocs as PD, provenance as PV
    if not mpn:
        return {}, "no part number"
    ent = (PD.load_manifest(ds_dir) if ds_dir else {}).get(mpn)
    if not isinstance(ent, dict) or not ent.get("file"):
        return {}, f"no datasheet on file for {mpn}"
    if not ent.get("sha256") or PV.file_sha256(os.path.join(ds_dir, ent["file"])) != ent["sha256"]:
        return {}, f"{ent['file']} is missing or is not the file the facts of {mpn} were read from"
    fx = EL.load_facts(ds_dir).get(mpn) or {}
    src = fx.get("_src") or {}
    return {k: {"value": v, "source": f"{ent['file']} {src[k]}".strip()} for k, v in fx.items() if k in src}, None if src else f"no sourced fact of {mpn}"


def footprint_file(fp, cons=None, ds_dir=None):
    """Path of `Lib:Name` in the project's libraries, then in KiCad's; None when neither has it."""
    from . import review as R, schblocks as SB
    lib, _, name = str(fp or "").rpartition(":")
    docs = (cons or {}).get("docs") or {}
    drawn = R.project_drawn(docs.get("project_libs", ()), ds_dir or docs.get("datasheets"))
    if name in drawn:
        return os.path.join(drawn[name], name + ".kicad_mod")
    return next((f for d in SB._kicad_dirs("footprints") for f in sorted(glob.glob(os.path.join(
        d, (glob.escape(lib) if lib else "*") + ".pretty", glob.escape(name) + ".kicad_mod")))), None) if name else None


_XY = re.compile(r"\((start|end|mid|center|xy)\s+(-?[\d.]+)\s+(-?[\d.]+)\)")
_LAYER = re.compile(r'\(layer\s+"?([^")]+)"?\)')


def _items(txt):
    """Every fp_* drawing of a footprint file as text."""
    for m in re.finditer(r"\((fp_line|fp_rect|fp_poly|fp_circle|fp_arc)\b", txt):
        depth, i = 0, m.start()
        for i in range(m.start(), len(txt)):
            depth += (txt[i] == "(") - (txt[i] == ")")
            if not depth:
                break
        yield m.group(1), txt[m.start():i + 1]


def courtyard(path):
    """(width, height) mm of the front or back courtyard drawn in a .kicad_mod, or None when it draws none."""
    with open(path) as fh:
        txt = fh.read()
    xs, ys = [], []
    for kind, t in _items(txt):
        ly = _LAYER.search(t)
        if not ly or not ly.group(1).endswith(".CrtYd"):
            continue
        p = {k: (float(x), float(y)) for k, x, y in _XY.findall(t)}
        if kind == "fp_circle":
            (cx, cy), (ex, ey) = p["center"], p["end"]
            r = ((cx - ex) ** 2 + (cy - ey) ** 2) ** 0.5
            xs += [cx - r, cx + r]
            ys += [cy - r, cy + r]
        else:
            for _k, x, y in _XY.findall(t):
                xs.append(float(x))
                ys.append(float(y))
    return (round(max(xs) - min(xs), 4), round(max(ys) - min(ys), 4)) if xs else None
