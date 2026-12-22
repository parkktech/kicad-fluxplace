"""Read-only comparison of recorded project inputs with a new revision."""
import json


def changes(project, work, current, index):
    from .verified import board_facts, digest
    if type(index) is not int or index < 0:
        raise ValueError("Expected a nonnegative offset")
    original = json.loads(project.file(work / "job.json").read_text())["inputs"]
    events = []
    checks = set()
    for path in sorted(original.keys() | current.keys()):
        if original.get(path) != current.get(path):
            events.append(dict(file=path))
            checks.update(("review", "build"))
            if path.endswith(".kicad_sch"):
                checks.update(("erc", "parity"))
            else:
                checks.update(("components", "placement", "routing", "drc"))
    for key in ("board", "components", "spec"):
        source = project.file(project.config[key])
        path = str(source.relative_to(project.root))
        if original.get(path) == current[path]:
            continue
        old = project.file(work / "inputs" / path)
        if digest(old) != original.get(path):
            raise ValueError("Snapshot changed")
        if key == "board":
            a, b = map(board_facts, (old, source))
            for ref in sorted(a["parts"].keys() | b["parts"].keys()):
                for field in ("parts", "moves"):
                    if a[field].get(ref) != b[field].get(ref):
                        events.append(dict(ref=ref, field=field))
            continue
        for field in (("parts",) if key == "components" else ("components", "requirements")):
            def rows(file):
                data = json.loads(file.read_text()).get(field, [])
                if isinstance(data, dict):
                    return data
                return {r.get("ref" if field != "requirements" else "id", str(i)): r
                        for i, r in enumerate(data)}
            left, right = rows(old), rows(source)
            for name in sorted(left.keys() | right.keys()):
                if left.get(name) != right.get(name):
                    row = right.get(name) or left.get(name)
                    events.append({"requirement" if field == "requirements" else "ref": name,
                                   "sheet": row.get("sheet") if isinstance(row, dict) else None,
                                   "field": field})
                    checks.add("parity")
    return dict(board=project.config["board"], affected=sorted(checks), total=len(events),
                changes=events[index:index+10], next=index+10 if index+10 < len(events) else None)
