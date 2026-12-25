"""Headless "Update PCB from Schematic" including footprints: `sync-nets --parts`.

The netlist is the truth for which parts exist, their footprint, value, DNP mark, MPN fields and schematic link. A part keeps its
place when its footprint is unchanged or replaced; a part the schematic dropped is removed; a new part is put in a row beside the
board (right edge), where the placer picks it up. Mounting hardware that is not in the schematic stays. Nets are set by the caller
(kicad_io.sync_pad_nets) from the same netlist.
"""
import os
import re
import xml.etree.ElementTree as ET

from . import lazy
pcbnew = lazy.module("pcbnew", globals())

KEEP = re.compile(r"^(MH|MK|FID|H|TP|LOGO|REF\*\*)\d*$")


def libraries(project_dir):
    """{nickname: directory}: the project's fp-lib-table, then KiCad's own footprint folders."""
    out = {}
    tbl = os.path.join(project_dir, "fp-lib-table")
    if os.path.exists(tbl):
        for name, uri in re.findall(r'\(name\s+"?([^")]+)"?\)\s*\(type[^)]*\)\s*\(uri\s+"?([^")]+)"?\)', open(tbl, encoding="utf-8").read()):
            out[name] = uri.replace("${KIPRJMOD}", project_dir)
    for base in (os.environ.get("KICAD10_FOOTPRINT_DIR"), os.environ.get("KICAD9_FOOTPRINT_DIR"), "/usr/share/kicad/footprints"):
        if base and os.path.isdir(base):
            for d in sorted(os.listdir(base)):
                if d.endswith(".pretty"):
                    out.setdefault(d[:-7], os.path.join(base, d))
    return out


def bare_names(board, names):
    """{netlist name: board name}. A board that carries the sheet-local nets by their last path element (as fluxplace constraints do)
    keeps that style, as long as the short names stay unique; else the netlist names are used as they are."""
    have = {str(n) for n in board.GetNetsByName().keys()}
    local = [n for n in names if n.startswith("/")]
    short = {n: n.rsplit("/", 1)[-1] for n in local}
    old = sum(s in have for s in short.values())
    full = sum(n in have for n in local)
    if not local or full >= old or len(set(short.values()) | (set(names) - set(local))) != len(names):
        return {n: n for n in names}
    return {n: short.get(n, n) for n in names}


def update_parts(board, netlist_xml, project_dir):
    """-> {"added", "removed", "replaced"}: refs. Every removed item is kept alive in "_gone" (KiCad crashes when Python frees it)."""
    libs = libraries(project_dir)
    by = {f.GetReference(): f for f in board.GetFootprints()}
    comps = {c.get("ref"): c for c in ET.parse(netlist_xml).getroot().findall(".//components/comp")}
    rep = {"added": [], "removed": [], "replaced": [], "_gone": []}
    load = {}
    for ref, c in comps.items():                           # everything must load before anything changes
        lib, _, name = (c.findtext("footprint") or "").partition(":")
        old = by.get(ref)
        if old is not None and str(old.GetFPID().GetLibItemName()) == name:
            continue
        fp = pcbnew.FootprintLoad(libs[lib], name) if lib in libs else None
        if fp is None:
            raise KeyError(f"{ref}: footprint {lib}:{name} not found")
        load[ref] = (fp, lib, name)
    for ref in sorted(set(by) - set(comps)):
        if not KEEP.match(ref):
            f = by.pop(ref); board.RemoveNative(f); rep["_gone"].append(f); rep["removed"].append(ref)
    box = board.GetBoardEdgesBoundingBox()
    x, y, col = box.GetRight() + pcbnew.FromMM(5), box.GetTop(), 0
    for ref, (fp, lib, name) in sorted(load.items()):
        fp.SetFPID(pcbnew.LIB_ID(lib, name)); fp.SetReference(ref)
        old = by.get(ref)
        board.Add(fp)
        if old is not None:
            fp.SetPosition(old.GetPosition())
            if old.IsFlipped():
                fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
            fp.SetOrientation(old.GetOrientation())
            board.RemoveNative(old); rep["_gone"].append(old); rep["replaced"].append(ref)
        else:
            b = fp.GetBoundingBox(False)
            if y + b.GetHeight() > box.GetBottom():
                x, y, col = x + col + pcbnew.FromMM(2), box.GetTop(), 0
            fp.Move(pcbnew.VECTOR2I(x - b.GetLeft(), y - b.GetTop()))
            y, col = y + b.GetHeight() + pcbnew.FromMM(1), max(col, b.GetWidth())
            rep["added"].append(ref)
        by[ref] = fp
    for ref, c in comps.items():
        fp, props = by[ref], {p.get("name"): p.get("value") for p in c.findall("property")}
        lib, _, name = c.findtext("footprint").partition(":")
        fp.SetFPID(pcbnew.LIB_ID(lib, name)); fp.SetValue(c.findtext("value") or "")
        fp.SetDNP("dnp" in props)
        sheet, stamp = c.find("sheetpath"), (c.findtext("tstamps") or "").split()
        if sheet is not None and stamp:
            fp.SetPath(pcbnew.KIID_PATH(sheet.get("tstamps") + stamp[0]))
            fp.SetSheetname(props.get("Sheetname") or ""); fp.SetSheetfile(props.get("Sheetfile") or "")
        for k in ("MPN", "Manufacturer"):
            if props.get(k):
                fp.SetField(k, props[k]); fp.GetField(k).SetVisible(False)
    return rep
