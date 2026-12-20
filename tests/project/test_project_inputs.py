"""Integration tests on a project's own files.  They run only when FLUXPLACE_PROJECT_TESTS names a manifest, which stays outside this
repository together with the files; paths in it are relative to it.  Every file is copied first; the originals are never opened for writing.

    [[spec]]                              # a netlist and the blocking findings it must give ({} = none)
    path = "draft/spec.json"
    findings = {PART_UNCONNECTED = 4}
    ignore = "regex of messages to leave out"
    ready_exit = 1                        # optional: exit code of `ready --no-api --allow-undocumented`
    [[net_contract]]                      # the net contract and the tables that read it agree on every net
    board = "x.kicad_pcb"
    constraints = "x.toml"
    [[registry]]                          # a `versions` registry is readable without its boards
    path = "docs/resume/boards.json"
    [[gate]]                              # placement gate lists every FAIL of these kinds in a saved review
    board = "x.kicad_pcb"
    constraints = "x.toml"
    spec = "spec.json"
    review = "review.json"
    kinds = ["support-far"]

Run: FLUXPLACE_PROJECT_TESTS=/path/manifest.toml tools/test-isolated.sh -q tests/project
"""
import collections
import json
import os
import re
import shutil
import tomllib

import pytest

import cli
from fluxplace import constraints as C, parts as P

MANIFEST = os.environ.get("FLUXPLACE_PROJECT_TESTS", "")
with open(MANIFEST, "rb") as _fh:
    ROWS = tomllib.load(_fh)
BASE = os.path.dirname(os.path.abspath(MANIFEST))


def rows(kind):
    r = ROWS.get(kind) or []
    return pytest.mark.parametrize("row", r, ids=[os.path.basename(x.get("path") or x.get("board")) for x in r])


def take(tmp_path, rel):
    d = tmp_path / "in"
    (d / "docs" / "datasheets").mkdir(parents=True, exist_ok=True)      # constraints may name that folder; its contents are not read here
    return shutil.copy(os.path.join(BASE, rel), d)


@rows("spec")
def test_blocking_findings(tmp_path, row):
    p = take(tmp_path, row["path"])
    with open(p) as fh:
        spec = json.load(fh)
    skip = re.compile(row["ignore"]) if row.get("ignore") else None
    got = collections.Counter(f["code"] for f in P.run(spec)["findings"] if f["code"] in P.NO_WAIVER and not (skip and skip.search(f["msg"])))
    assert dict(got) == row.get("findings", {})
    if "ready_exit" in row:
        with pytest.raises(SystemExit) as e:
            cli.main(["ready", p, "--no-api", "--allow-undocumented", "--report-dir", str(tmp_path)])
        assert e.value.code == row["ready_exit"]


@rows("net_contract")
def test_net_contract_tables_agree(tmp_path, row):
    from test_netcontract import tables_agree
    tables_agree(take(tmp_path, row["board"]), C.load(take(tmp_path, row["constraints"])))


@rows("registry")
def test_registry_reads(tmp_path, row, capsys):
    from fluxplace import versions as VS
    d = tmp_path / "docs" / "resume"
    d.mkdir(parents=True)
    shutil.copy(take(tmp_path, row["path"]), d / "boards.json")
    VS.main(["status", "--root", str(tmp_path)])
    with open(d / "boards.json") as fh:
        assert "ACTIVE BOARD VERSION: %s" % json.load(fh)["active"] in capsys.readouterr().out


@rows("gate")
def test_placement_gate_lists_the_review_findings(tmp_path, row):
    from fluxplace import gapmap as GM, placegaps as PG
    cons = C.load(take(tmp_path, row["constraints"]))
    cons["ai"] = {"decide": "off"}
    with open(take(tmp_path, row["review"])) as fh:
        fs = [f for f in json.load(fh) if f["level"] == "FAIL" and GM.kind(f["code"]) in row["kinds"]]
    with open(take(tmp_path, row["spec"])) as fh:
        ctx = PG.Ctx(stage="floorplan", board=take(tmp_path, row["board"]), cons=cons, spec=json.load(fh), ds_dir=None)
    res = PG.detect(ctx, row["kinds"])
    assert fs and res["errors"] == {} and GM.uncovered(fs, res["gaps"]) == []
