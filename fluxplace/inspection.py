"""Local quote comparison, stencil screens and release inventory."""
import csv
import hashlib
import json
import math
from pathlib import Path


def quotes(rows):
    """Compare landed USD offers only within one quantity."""
    results = []
    for row in rows:
        quantity = row["boards"]
        if type(quantity) is not int or quantity < 1 or not row.get("source"):
            raise ValueError("Quote requires board count and source")
        fields = [row.get(k) for k in ("fabrication", "assembly", "parts", "fees", "shipping", "tax")]
        if not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in fields):
            raise ValueError("Incomplete USD quote for " + row["source"])
        results.append((quantity, sum(fields), row["source"]))
    return [f"{qty} boards | {vendor} | USD {cost:.2f} total | {cost/qty:.4f} per board"
            for qty, cost, vendor in sorted(results)]


def stencil(board, refs, policy):
    import pcbnew as pcb
    b = pcb.LoadBoard(str(board))
    failures = []
    checked = 0
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        if ref not in refs:
            continue
        for pad in fp.Pads():
            if pad.GetAttribute() != pcb.PAD_ATTRIB_SMD:
                continue
            for cu, paste, mask in ((pcb.F_Cu, pcb.F_Paste, pcb.F_Mask), (pcb.B_Cu, pcb.B_Paste, pcb.B_Mask)):
                if not pad.IsOnLayer(cu):
                    continue
                checked += 1
                name = f"{ref}.{pad.GetNumber()} {b.GetLayerName(cu)}"
                size = pad.GetSize(cu)
                margin = pad.GetSolderPasteMargin(paste)
                opening = min(size.x + 2*margin.x, size.y + 2*margin.y)
                if not pad.IsOnLayer(paste) or opening <= 0 or pcb.ToMM(opening) < policy["min_paste_mm"]:
                    failures.append("paste aperture " + name)
                expansion = pad.GetSolderMaskExpansion(mask)
                if (not pad.IsOnLayer(mask) or min(size.x, size.y)+2*expansion <= 0
                        or pcb.ToMM(expansion) < policy["min_mask_expansion_mm"]):
                    failures.append("mask opening " + name)
    return checked, failures


def review(board, root, policy, inventory, delivering, save=True):
    root = Path(root)
    snapshot = root / "inspection.json"
    with (root / "jlcpcb" / "CPL-JLCPCB.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    positions = {r["Designator"]: r for r in rows}
    lines = ["Assembly inspection"]
    issues = []
    if len(rows) != len(positions):
        issues.append("Duplicate CPL references")
    for ref, row in sorted(positions.items()):
        lines.append(f"[ ] {ref} {row['Layer']} {row['Rotation']} deg at {row['Mid X']}, {row['Mid Y']}")
    for ref, expected in policy.get("orientation", {}).items():
        row = positions.get(ref)
        if (not row or not expected.get("source") or row["Layer"] != expected["side"]
                or not abs(math.remainder(float(row["Rotation"])-expected["degrees"], 360)) <= .0001):
            issues.append("Check orientation " + ref)
    if "stencil" in policy:
        count, failures = stencil(board, positions, policy["stencil"])
        lines.append(f"Screened {count} SMD pad faces")
        issues.extend(failures)
    def digest(path):
        with Path(path).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    files = {section+"/"+name: digest(root/section/name)
             for section in ("gerbers", "drill", "place", "jlcpcb")
             for name in inventory.get(section, []) if not name.endswith(".zip")}
    files["board"] = digest(board)
    files["policy"] = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    def changes(previous):
        return sorted(k for k in files.keys() | previous.keys() if files.get(k) != previous.get(k))
    if policy.get("previous"):
        prior = Path(policy["previous"])
        if not prior.is_absolute():
            prior = Path(board).parent / prior
        diff = changes(json.loads(prior.read_text()))
        lines.append(f"Prior release changed files ({len(diff)}): " + ", ".join(diff))
    if delivering:
        diff = changes(json.loads(snapshot.read_text()))
        issues.extend("Changed since fabrication export " + name for name in diff)
    elif save and not issues:
        from .jobrunner import publish
        publish(snapshot, files)
    return lines, issues


def export_record(board, root, inventory):
    """Bind source and immutable CAM inputs. Sourcing documents refresh on delivery."""
    root = Path(root)
    paths = {"board": Path(board), "DRC": root/"drc.json", "manifest": root/"MANIFEST.txt"}
    for ext in (".kicad_pro", ".kicad_dru"):
        sibling = Path(board).with_suffix(ext)
        if sibling.exists():
            paths[ext] = sibling
    for section, names in inventory.items():
        if section == "jlcpcb":
            continue
        for name in names:
            paths[f"{section}/{name}"] = root/section/name
    result = {}
    for key, path in paths.items():
        with path.open("rb") as stream:
            result[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def archive_issues(archive, root, inventory, drawings):
    """Require a one-to-one match between upload entries and original CAM files."""
    from . import jlcset
    root = Path(root)
    expected = {target: root/"gerbers"/name for target, name in drawings.items()}
    for section, rx in (("gerbers", jlcset.GERBER_EXT), ("drill", jlcset.DRILL_EXT)):
        for name in inventory.get(section, []):
            if rx.search(name):
                expected[name] = root/section/name
    issues = []
    names = archive.namelist()
    if len(names) != len(set(names)):
        issues.append("Duplicate JLCPCB archive entry")
    for name in sorted(set(names) ^ expected.keys()):
        issues.append(("Missing" if name in expected else "Unexpected") + " JLCPCB file " + name)
    for name in sorted(expected.keys() & set(names)):
        path = expected[name]
        if archive.getinfo(name).file_size != path.stat().st_size:
            issues.append("JLCPCB size mismatch " + name)
            continue
        with path.open("rb") as original, archive.open(name) as packed:
            if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(packed, "sha256").digest():
                issues.append("JLCPCB content mismatch " + name)
    return issues
