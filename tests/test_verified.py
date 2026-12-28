import json
from pathlib import Path
from unittest.mock import Mock
import pytest
from fluxplace import verified as v, mcp_server as m, exits

BOARD = '''(kicad_pcb (gr_arc (layer "Edge.Cuts") (start 0 0))
 (footprint "L:F" (locked yes) (property "Reference" "U1") (at 3 4)
 (pad "1" smd rect (net "A"))) (zone (keepout (tracks not_allowed))))'''


def project(root):
    manifest = dict(id="sample", stage="layout", board="a.kicad_pcb", schematic="b.kicad_sch",
                    spec="spec.json", constraints="c.toml", components="parts.json", inputs=["u.pdf"],
                    allow_apply=True)
    for path in ("a.kicad_pro", "b.kicad_sch", "c.toml", "u.pdf"):
        (root / path).write_text("{}")
    (root / "a.kicad_pcb").write_text(BOARD)
    part = dict(ref="U1", mpn="X", footprint="L:F", rating_source="exempt: fixture",
                datasheet=dict(file="u.pdf", sha256=v.digest(root / "u.pdf"), pages="1",
                               pin_check_by="reviewer", land_check_by="reviewer"))
    (root / "parts.json").write_text(json.dumps(dict(parts=[part])))
    (root / "spec.json").write_text(json.dumps(dict(components=[dict(ref="U1", mpn="X")])))
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest))
    return v.Project(path)


def test_default_mcp_scope():
    for name, args in [("fab", {}), ("pipeline", {}), ("doctor", {"install": True}),
                       ("route-ready", {"board": "--force"}), ("place", {})]:
        for tool, params in [(m.tool_name(name), args), (m.RUN_TOOL, dict(command=name, args=args))]:
            assert m.call_tool(tool, params)[1]
    assert all(t["_kind"] == "read" for t in m.build_tools())


def test_double_bank():
    pads = [dict(x=x, y=y, net=str(x), ex=.2, ey=.2) for x in range(8) for y in (0, 2)]
    board = dict(parts={"J": dict(pads=pads)})
    assert [len(r["at"]) for r in exits.rows(board).values()] == [8, 8]


def test_changes(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(BOARD)
    for old, new in [('0 0', '1 1'), ('3 4', '4 3'), ('not_allowed', 'allowed'), ('"A"', '"B"')]:
        b.write_text(BOARD.replace(old, new))
        assert not v.compare(a, b)["preserved"]


def test_missing_or_open():
    with pytest.raises(ValueError):
        v.drc_summary({"violations": []})
    for key in ("violations", "unconnected_items", "schematic_parity", "ignored_checks"):
        report = dict(violations=[], unconnected_items=[], schematic_parity=[], ignored_checks=[])
        report[key] = [{}]
        assert v.drc_summary(report)[key] == 1


def test_stale_and_evidence(tmp_path):
    p = project(tmp_path)
    info = p.call("project_status", {})
    assert info["issues"] == 0
    (tmp_path / "u.pdf").write_text("edited")
    assert p.call("project_status", {})["issues"] == 1
    with pytest.raises(ValueError):
        p.call("run_candidate", dict(revision=info["revision"]))
    with pytest.raises(ValueError):
        p.file("../")
    with pytest.raises(ValueError):
        p.call("fab", {})
    assert m.Server(project=p).on_tools_call({"name": "fluxplace_run", "arguments": {}})["isError"]


def test_candidate(tmp_path, monkeypatch):
    p = project(tmp_path)
    revision = p.call("project_status", {})["revision"]
    proc = Mock()
    proc.poll.return_value = 0
    monkeypatch.setattr(v.subprocess, "Popen", lambda *a, **kw: proc)
    job = p.call("run_candidate", dict(revision=revision))["job"]
    work = tmp_path / job
    candidate = work / "result.kicad_pcb"
    candidate.write_text(BOARD + "\n")
    stages = {k: {"verdict": "pass"} for k in ("ready", "route", "review")}
    (work / "state.json").write_text(json.dumps(dict(board=str(candidate), stage="review",
                                                   verdict="pass", stages=stages)))
    def check(cmd, **kw):
        assert "--schematic-parity" in cmd and "--refill-zones" in cmd
        Path(cmd[-2]).write_text(json.dumps(dict(violations=[], unconnected_items=[],
                                               schematic_parity=[], ignored_checks=[])))
    monkeypatch.setattr(v.subprocess, "run", check)
    assert p.call("verify_candidate", dict(job=job))["eligible"]
    with pytest.raises(FileNotFoundError):
        p.call("apply_candidate", dict(job=job))
    (work / "approval.json").write_text(json.dumps(dict(revision=revision, candidate=v.digest(candidate),
                                                      approved_by="reviewer")))
    result = p.call("apply_candidate", dict(job=job))
    assert Path(result["backup"]).read_text() == BOARD
    assert Path(result["board"]).read_text() == BOARD + "\n"


def test_cancel_invalidates_job(tmp_path, monkeypatch):
    project_session = project(tmp_path)
    proc = Mock(pid=42)
    proc.poll.return_value = None
    monkeypatch.setattr(v.subprocess, "Popen", lambda *a, **kw: proc)
    stop = Mock()
    monkeypatch.setattr(v.os, "killpg", stop)
    rev = project_session.call("project_status", {})["revision"]
    job = project_session.call("run_candidate", {"revision": rev})["job"]
    assert project_session.call("cancel_job", {"job": job})["cancelled"]
    stop.assert_called_once_with(42, v.signal.SIGTERM)
    proc.poll.return_value = 0
    with pytest.raises(ValueError):
        project_session.call("verify_candidate", {"job": job})


def test_recovery_does_not_trust_state_or_prior_approval(tmp_path, monkeypatch):
    p = project(tmp_path)
    proc = Mock()
    proc.poll.return_value = None
    monkeypatch.setattr(v.subprocess, "Popen", lambda *a, **kw: proc)
    rev = p.call("project_status", {})["revision"]
    key = p.call("run_candidate", {"revision": rev})["job"]
    work = tmp_path / key
    candidate = work / "result.kicad_pcb"
    candidate.write_text(BOARD)
    (work / "state.json").write_text(json.dumps(dict(board=str(candidate), stage="review",
        verdict="pass", stages={k: {"verdict": "pass"} for k in ("ready", "route", "review")})))
    args = dict(job=key)
    restarted = v.Project(p.path)
    assert restarted.call("job_status", args)["phase"] == "interrupted"
    with pytest.raises(ValueError):
        restarted.call("cancel_job", args)
    with pytest.raises(ValueError):
        restarted.call("verify_candidate", args)
    v.jobrunner.publish(work / "exit.json", {"exit": 0})
    assert restarted.call("compare_artifacts", args)["preserved"]
    with pytest.raises(ValueError, match="Verified candidate"):
        restarted.call("apply_candidate", args)
    (tmp_path / "c.toml").write_text("# changed")
    with pytest.raises(ValueError, match="stale"):
        restarted.call("compare_artifacts", args)


def test_worker_records_exit_and_excludes_second_writer(tmp_path):
    p = project(tmp_path)
    with p.lease() as lease:
        with pytest.raises(ValueError, match="active"):
            v.Project(p.path).lease()
        proc = v.subprocess.Popen([v.sys.executable, v.jobrunner.__file__, str(lease.fileno()),
                                   v.sys.executable, "-c", "raise SystemExit(7)"],
                                  pass_fds=(lease.fileno(),), cwd=tmp_path)
    assert proc.wait(timeout=10) == 7
    outcome = json.loads((tmp_path / "exit.json").read_text())
    assert outcome["exit"] == 7 and outcome["runtime_s"] >= 0


def test_input_changes(tmp_path, monkeypatch):
    p = project(tmp_path)
    rev = p.call("project_status", {})["revision"]
    monkeypatch.setattr(v.subprocess, "Popen", lambda *a, **kw: Mock())
    job = p.call("run_candidate", dict(revision=rev))["job"]
    spec = dict(components=[dict(ref="U1", mpn="Y", sheet="power")],
                requirements=[dict(id=str(i)) for i in range(12)])
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    result = p.call("project_changes", dict(job=job, index=0))
    assert result["changes"][1]["sheet"] == "power"
    assert result["next"] == 10 and "routing" in result["affected"]
    assert len(p.call("project_changes", dict(job=job, index=10))["changes"]) == 4
    with pytest.raises(ValueError, match="stale"):
        p.call("verify_candidate", dict(job=job))


def test_selection_policy(tmp_path):
    from datetime import datetime, timezone
    p = project(tmp_path)
    board = tmp_path / "a.kicad_pcb"
    board.write_text(BOARD.replace('(at', '(property "MPN" "X") (at'))
    (tmp_path / "c.toml").write_text("")
    p.config["selection_review"] = dict(quantity=2, max_age_days=7, limits=["voltage"])
    (tmp_path / "spec.json").write_text(json.dumps(dict(components=[dict(ref="U1", mpn="X", package="Q")])) )
    file = tmp_path / "parts.json"
    data = json.loads(file.read_text())
    part = data["parts"][0]
    part.update(package="Q", stock=dict(mpn="X", quantity=2, source="vendor",
                as_of=datetime.now(timezone.utc).date().isoformat()), no_alternative_reason="sole source",
                checks=[dict(parameter=k, page=2, verdict="within") for k in ("temperature", "voltage")])
    file.write_text(json.dumps(data))
    assert not p.call("project_status", {})["issues"]
    (tmp_path / "c.toml").write_text('[fab]\nprofile="jlcpcb"')
    assert p.call("component_options", {"ref": "U1"})["required"] == 8
    assert p.call("project_status", {})["issues"]
    (tmp_path / "c.toml").write_text("")
    part["stock"]["as_of"] = "2001-01-01"
    part["checks"].pop(0)
    file.write_text(json.dumps(data))
    assert len(p.call("project_status", {})["first"][0]["reason"]) == 2


def test_mating_and_edit_scope(tmp_path):
    from fluxplace.project_review import placement
    p = project(tmp_path)
    peer = tmp_path / "other.kicad_pcb"
    peer.write_text(BOARD.replace('(at', '(layer "F.Cu") (at'))
    p.config["inputs"].append(peer.name)
    end = dict(ref="U1", at=[3, 4, 0], side="F.Cu", pins={"1": "A"})
    p.config["placement_review"] = dict(editable=[], mates=[dict(board=peer.name, local=end, peer=end)])
    original = v.board_facts(peer)
    assert not placement(p, original, original)
    peer.write_text(peer.read_text().replace("3 4", "5 4").replace('"A"', '"B"'))
    assert len(placement(p, original, v.board_facts(peer))) == 5


def test_attempt_budget(tmp_path, monkeypatch):
    p = project(tmp_path)
    p.config["max_attempts"] = 1
    proc = Mock()
    proc.poll.return_value = 1
    monkeypatch.setattr(v.subprocess, "Popen", lambda *a, **kw: proc)
    args = dict(revision=p.call("project_status", {})["revision"])
    p.call("run_candidate", args)
    with pytest.raises(ValueError, match="attempt limit"):
        p.call("run_candidate", args)


def test_build_metrics(tmp_path):
    from fluxplace.project_review import regression, METRICS
    p = project(tmp_path)
    p.config["build_review"] = dict(seed=9)
    board = tmp_path / "a.kicad_pcb"
    work = tmp_path / "candidate-x"
    work.mkdir()
    def check():
        return regression(p, work, board, board, "rev")["issues"]
    assert check()
    row = dict(seed=9, board=v.digest(board), metrics=dict.fromkeys(METRICS, 0))
    for name in ("bom", "positions", "measurements"):
        (work / name).write_text(name)
        row[name] = dict(file=name, sha256=v.digest(work / name))
    candidate = dict(row, metrics=row["metrics"].copy())
    def save():
        (work / "review.json").write_text(json.dumps(dict(baseline=row, candidate=candidate,
            revision="rev", recipe="recipe", toolchain="tools")))
    save()
    assert not check()
    measured = dict(boards=[v.digest(board)] * 2, baseline=dict(vias=0), candidate=dict(vias=1))
    result = regression(p, work, board, board, "rev", measured)
    assert "candidate disagrees with measured vias" in result["issues"]
    assert result["deltas"]["vias"] == 1
    candidate["metrics"].update(drop_mv=None, vias=1)
    candidate["seed"] = 4
    save()
    assert len(check()) == 3
    (work / "positions").write_text("tamper")
    assert "unbound positions" in check()


def test_auto_routes(tmp_path, monkeypatch):
    from fluxplace import project_review as review, drcguard
    import pcbnew
    p = project(tmp_path)
    board = tmp_path / "test.kicad_pcb"
    b = pcbnew.BOARD()
    track = pcbnew.PCB_TRACK(b)
    track.SetStart(pcbnew.VECTOR2I(0, 0))
    track.SetEnd(pcbnew.VECTOR2I(3000000, 4000000))
    b.Add(track)
    b.Add(pcbnew.PCB_VIA(b))
    pcbnew.SaveBoard(str(board), b)
    monkeypatch.setattr(drcguard, "drc_json", lambda path: dict(violations=[], unconnected_items=[{}]))
    (tmp_path / "exit.json").write_text('{"exit":0, "runtime_s":2.1}')
    measured = review.measure_routes(p, tmp_path, board, board, dict(unconnected_items=0, violations=0))
    assert measured["baseline"] == dict(opens=1, drc=0, length_mm=5, vias=1)
    assert measured["candidate"] == dict(opens=0, drc=0, length_mm=5, vias=1, runtime_s=2.1)


def test_project_cache_and_batch(tmp_path):
    p = project(tmp_path)
    original = p.call("component_batch", dict(refs="U1,U2,U1"))
    assert len(original["components"]) == 2 and original["components"][1]["missing"]
    p.call("component_evidence", dict(ref="U1"))[0]["mpn"] = "mutated"
    assert p.call("component_batch", dict(refs="U1"))["components"][0]["mpn"] == "X"
    file = tmp_path / "parts.json"
    file.write_text(file.read_text().replace('"X"', '"Y"'))
    changed = p.call("component_batch", dict(refs="U1"))
    assert changed["revision"] != original["revision"] and changed["components"][0]["issues"]
    stats = p.call("session_usage", {})
    assert stats["calls"] == 4 and stats["parsed"] == 3 and stats["cache_hits"] == 5
    assert stats["output_bytes"] > 0
    with pytest.raises(ValueError):
        p.call("component_batch", dict(refs=",".join(map(str,range(26)))))


def test_saved_job_history(tmp_path):
    p = project(tmp_path)
    work = tmp_path / "candidate-example"
    work.mkdir()
    v.jobrunner.publish(work / "job.json", dict(job=work.name, manifest=p.path.name, revision="old"))
    v.jobrunner.publish(work / "exit.json", dict(exit=1))
    result = v.Project(p.path).call("recent_jobs", dict(index=0))
    assert result["jobs"] == [dict(job=work.name, phase="finished", exit=1, stale=True)]


def test_block_changes_invalidate_only_expansion(tmp_path):
    import blockfix as fixture
    p = project(tmp_path)
    block = tmp_path / "bank.block.json"
    block.write_text(json.dumps(fixture.bank()))
    (tmp_path / "spec.json").write_text(json.dumps(fixture.spec()))
    first = p.call("project_status", {})
    assert first["issues"] >= 18
    assert p.call("project_status", {}) == first
    assert p.stats["expanded"] == p.stats["block_hits"] == 1
    assert block.name in p.inputs()
    block.write_text(json.dumps(dict(fixture.bank(), owner="other")))
    assert p.call("project_status", {})["revision"] != first["revision"]
    assert p.stats["expanded"] == 2
    block.unlink()
    with pytest.raises(FileNotFoundError):
        p.call("project_status", {})


def test_candidate_preflight_and_restart(tmp_path):
    p = project(tmp_path)
    p.config.update(max_input_bytes=1, min_free_bytes=2**60)
    preview = p.call("propose_change", {})
    assert len(preview["budget"]["blockers"]) == 2
    with pytest.raises(ValueError, match="max_input_bytes"):
        p.call("run_candidate", dict(revision=preview["revision"]))
    assert not list(tmp_path.glob("candidate-*"))
    work = tmp_path / "candidate-stopped"
    work.mkdir()
    v.jobrunner.publish(work/"job.json", dict(job=work.name, manifest=p.path.name, revision=preview["revision"]))
    (work/"state.json").write_text("{")
    result = v.Project(p.path).call("job_status", dict(job=work.name))
    assert result["phase"] == "interrupted"
    assert result["state"]["error"] and result["next_operation"] == "propose_change"


def test_usage_attribution_is_bounded(tmp_path):
    p = project(tmp_path)
    p.call("project_status", {})
    for name in ("missing", "other"):
        with pytest.raises(ValueError):
            p.call(name, {})
    stats = p.call("session_usage", {})
    assert stats["operations"]["invalid"]["errors"] == 2
    assert stats["operations"]["project_status"]["output_bytes"] == stats["output_bytes"]
    assert sum(x["calls"] for x in stats["operations"].values()) == 3
