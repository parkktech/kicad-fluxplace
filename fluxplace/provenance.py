"""What a result was made from: the code, KiCad, every input file's hash and the seed, in one record every report carries the same way.

    {"format": 1, "tool": {"version", "revision", "modified"}, "kicad": "10.0.5", "inputs": {"spec": {"file", "sha256"}, ...}, "seed": null}

No clock time and no absolute path: the same inputs give the same record, and two records can be compared (`changed`).  An input that was
named but cannot be read keeps its name with sha256 null; a revision or KiCad version nobody can tell is null, never a guess.
JSON reports with an object at the top hold it under "provenance"; a report that is a bare list gets it beside it (`sidecar`).
"""
import functools
import hashlib
import json
import os

FORMAT = 1


def file_sha256(path):
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@functools.lru_cache(maxsize=1)
def tool():
    from . import __version__, codefreeze as CF
    sha = CF._git("rev-parse", "HEAD")
    return {"version": __version__, "revision": sha or None,
            "modified": bool(CF._git("status", "--porcelain", "--", "cli.py", "fluxplace", "plugins")) if sha else None}


@functools.lru_cache(maxsize=4)
def kicad(cli="kicad-cli"):
    import subprocess
    try:
        r = subprocess.run([cli, "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def inputs(**paths):
    """{name: {file, sha256}} of the named inputs; a list value gives name:basename rows; None = not used, left out."""
    out = {}
    for name, p in sorted(paths.items()):
        for q in p if isinstance(p, (list, tuple)) else [p]:
            if q:
                out[f"{name}:{os.path.basename(q)}" if isinstance(p, (list, tuple)) else name] = {"file": os.path.basename(q), "sha256": file_sha256(q)}
    return out


def record(seed=None, cli="kicad-cli", **paths):
    from . import blockdef as BD
    blocks = BD.files_of(paths.get("spec"))                    # the block files a spec expands are inputs too
    return {"format": FORMAT, "tool": dict(tool()), "kicad": kicad(cli), "inputs": inputs(block=blocks, **paths), "seed": seed}


def of_args(a, **more):
    """The record of a command from its usual options."""
    g = lambda k: getattr(a, k, None)
    return record(seed=g("seed"), cli=g("kicad_cli") or "kicad-cli", **{"board": g("board"), "spec": g("spec"), "constraints": g("constraints"),
                                                                       "mpn_map": g("mpn_map"), **more})


def changed(old, new):
    """Names of what differs between two records; [] = made from the same things.  A missing record differs in everything."""
    if not old or not new:
        return ["provenance"]
    out = [k for k in ("tool", "kicad", "seed") if old.get(k) != new.get(k)]
    a, b = old.get("inputs") or {}, new.get("inputs") or {}
    return out + sorted(k for k in set(a) | set(b) if (a.get(k) or {}).get("sha256") != (b.get(k) or {}).get("sha256"))


def line(p):
    t = p["tool"]
    rev = (t["revision"] or "unknown")[:12] + ("+changes" if t["modified"] else "")
    return (f"made from: fluxplace {t['version']} ({rev}), KiCad {p['kicad'] or 'unknown'}, "
            + ", ".join(f"{k} {(v['sha256'] or 'unreadable')[:12]}" for k, v in p["inputs"].items()) + (f", seed {p['seed']}" if p["seed"] is not None else ""))


def sidecar(path, p):
    """Write the record beside a report that cannot hold it: X.json -> X.provenance.json."""
    out = (path[:-5] if path.endswith(".json") else path) + ".provenance.json"
    with open(out, "w") as fh:
        json.dump(dict(p, report=file_sha256(path)), fh, indent=1, sort_keys=True)
        fh.write("\n")
    return out


def stage(work, name, board_in, board_out, p):
    """`<work>/provenance.json`: the run's record and, per stage, the board that went in and the one that came out.  Never fatal."""
    path = os.path.join(work, "provenance.json")
    try:
        with open(path) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {"stages": {}}
    rec = {"board_in": file_sha256(board_in), "board_out": file_sha256(board_out), "from": p}
    d["stages"][name] = rec
    try:
        with open(path, "w") as fh:
            json.dump(d, fh, indent=1, sort_keys=True)
            fh.write("\n")
    except OSError:
        pass
    return rec


def breaks(work, order):
    """[(stage, why)]: stages of a run that were not made from the previous stage's result, or under different code or inputs than the last one."""
    try:
        with open(os.path.join(work, "provenance.json")) as fh:
            st = json.load(fh)["stages"]
    except (OSError, ValueError, KeyError):
        return []
    ran, out = [s for s in order if s in st], []
    for a, b in zip(ran, ran[1:]):
        if st[a]["board_out"] != st[b]["board_in"]:
            out.append((b, f"its input board is not the result of {a}"))
    for s in ran[:-1]:
        ch = changed(st[s]["from"], st[ran[-1]]["from"])
        if ch:
            out.append((s, f"made with a different {', '.join(ch)} than {ran[-1]}"))
    return out
