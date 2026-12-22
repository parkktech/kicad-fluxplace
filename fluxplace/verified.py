"""Project-bound candidate jobs. Only the operator supplies paths and stage authority."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

from . import __version__, boardlock, jobrunner
from .boardfile import parse, _kids, _first, _atoms


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def board_facts(path):
    tree = parse(path.read_text())
    if not tree or tree[0] != "kicad_pcb":
        raise ValueError("Expected a KiCad PCB")
    fixed, parts, moves = [], {}, {}
    for item in tree[1:]:
        if not isinstance(item, list):
            continue
        layer = _atoms(_first(item, "layer"))
        if (layer == ["Edge.Cuts"] or _first(item, "locked") == ["locked", "yes"]
                or "locked" in item or _first(item, "keepout")):
            fixed.append(fingerprint(item))
        if item[0] == "footprint":
            fields = {p[1]: p[2] for p in _kids(item, "property")}
            ref = fields["Reference"]
            if not ref or ref in parts:
                raise ValueError(f"Missing or duplicate reference {ref}")
            parts[ref] = [item[1], fields.get("Value"), fields.get("MPN"),
                          sorted((p[1], _atoms(_first(p, "net"))) for p in _kids(item, "pad"))]
            moves[ref] = [layer, _first(item, "at")]
    if not parts:
        raise ValueError("No footprints")
    return {"fixed": sorted(fixed), "parts": parts, "moves": moves,
            "counts": {t: len(_kids(tree, t)) for t in ("via", "segment", "arc", "zone")}}


def compare(before, after):
    a, b = board_facts(before), board_facts(after)
    return {"preserved": all(a[k] == b[k] for k in ("fixed", "parts")),
            "moved": sorted(r for r in a["moves"] if a["moves"][r] != b["moves"].get(r)),
            "before": a["counts"], "after": b["counts"]}


def drc_summary(report):
    sections = ("violations", "unconnected_items", "schematic_parity", "ignored_checks")
    if not isinstance(report, dict):
        raise ValueError("Malformed DRC report")
    for key in sections:
        rows = report.get(key)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"Missing or malformed DRC section {key}")
    return {k: len(report[k]) for k in sections}


def evidence(data):
    issues = []
    for sheet in data.get("sheets_without_spec", []):
        issues.append({"sheet": sheet, "reason": "no specification"})
    if not data.get("parts"):
        raise ValueError("Empty component map")
    for part in data["parts"]:
        ds = part.get("datasheet") or {}
        reasons = [k for k in ("file", "sha256", "pages", "pin_check_by", "land_check_by") if not ds.get(k)]
        reasons.extend(k for k in ("mpn", "footprint", "rating_source") if not part.get(k))
        if not part.get("checks") and not str(part.get("rating_source")).startswith("exempt:"):
            reasons.append("no limits")
        for check in part.get("checks", []):
            if check.get("verdict") not in ("within", "within (alternative row)") or not check.get("page"):
                reasons.append(check)
        if reasons:
            issues.append({"ref": part["ref"], "sheet": part.get("sheet"), "reason": reasons})
    return issues


TOOLS = {
    "session_usage": ("Prior calls, milliseconds, JSON bytes and cache hits for this session.", ()),
    "recent_jobs": ("List eight saved project jobs starting at offset index.", ("index",)),
    "component_batch": ("Read up to 25 comma-separated references in one revision.", ("refs",)),
    "project_changes": ("Compare job inputs to current design, ten changes from offset index.", ("job", "index")),
    "project_status": ("Report the design revision, stage and unresolved evidence.", ()),
    "component_options": ("Rank qualified distributor offers for one populated MPN.", ("ref",)),
    "component_evidence": ("Read the selected component and its recorded limits.", ("ref",)),
    "explain_finding": ("Read a component evidence issue by zero-based index.", ("index",)),
    "propose_change": ("Preview the fixed pipeline recipe and its input hashes.", ()),
    "run_candidate": ("Start the approved pipeline on an isolated copy.", ("revision",)),
    "job_status": ("Read the pipeline handoff and exit code.", ("job",)),
    "cancel_job": ("Stop the active job and its router process group.", ("job",)),
    "compare_artifacts": ("Compare part moves, fixed features and copper counts.", ("job",)),
    "verify_candidate": ("Check evidence, mechanics, DRC and schematic parity.", ("job",)),
    "apply_candidate": ("Promote the verified board with an operator approval file.", ("job",)),
}


class Project:
    def __init__(self, manifest):
        self.path = Path(manifest).resolve(strict=True)
        self.root = self.path.parent
        self.config = json.loads(self.path.read_text())
        self.manifest_hash = digest(self.path)
        self.jobs = {}
        self.views = {}
        self.stats = dict(operations={}, block_hits=0, expanded=0, cache_hits=0, parsed=0, calls=0, errors=0, output_bytes=0, milliseconds=0)

    def lease(self):
        import fcntl
        lock = self.file(self.config["board"]).with_suffix(".candidate.lock").open("a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise ValueError("A job is already active") from None
        return lock

    def recover(self, key):
        if not isinstance(key, str) or not key.startswith("candidate-") or Path(key).name != key:
            raise ValueError("Invalid candidate ID")
        work = self.root / key
        if work.is_symlink():
            raise ValueError("Invalid candidate directory")
        record = json.loads(self.file(work / "job.json").read_text())
        if record["manifest"] != self.path.name or record["job"] != key:
            raise ValueError("Candidate belongs to another project")
        return dict(work=work, revision=record["revision"], process=None)

    def outcome(self, job):
        work = job["work"]
        proc = job["process"]
        if proc is not None:
            code = proc.poll()
            return code, "running" if code is None else "finished"
        result = work / "exit.json"
        if result.exists():
            code = json.loads(self.file(result).read_text())["exit"]
            if type(code) is not int:
                raise ValueError("Invalid exit record")
            return code, "finished"
        try:
            with self.lease():
                return None, "interrupted"
        except ValueError:
            return None, "unconfirmed"

    def file(self, name):
        path = (self.root / name).resolve(strict=True)
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError("Input outside project")
        return path

    def inputs(self):
        return self.snapshot()[0]

    def snapshot(self):
        """Keep the expanded specification with its own source revision."""
        if digest(self.path) != self.manifest_hash:
            raise ValueError("Manifest changed. Restart the project session.")
        names = [self.config[k] for k in ("board", "schematic", "spec", "constraints", "components")]
        names.extend(self.config["inputs"])
        board = self.file(self.config["board"])
        names.append(board.with_suffix(".kicad_pro"))
        for path in (board.with_suffix(".kicad_dru"), board.parent / "fp-lib-table"):
            if path.exists():
                names.append(path)
        hashes = {str(p.relative_to(self.root)): digest(p) for p in sorted({self.file(n) for n in names})}
        spec = self._specification(hashes)
        return hashes, spec

    def _specification(self, hashes):
        """Track every replicated template in the candidate revision and input copy."""
        from .blockdef import expand
        spec = self.cached("spec", hashes, lambda p: json.loads(p.read_text()))
        if not spec.get("replicate"):
            return spec
        source = self.file(self.config["spec"])
        dependencies = {source}
        for row in spec["replicate"]:
            rel = Path(row["block"])
            if rel.is_absolute():
                raise ValueError("Use a project-relative block path")
            path = self.file(source.parent / rel)
            if path != Path(os.path.abspath(source.parent / rel)):
                raise ValueError("Use the actual block path for isolated copies")
            dependencies.add(path)
        keys = {}
        for path in sorted(dependencies):
            key = str(path.relative_to(self.root))
            if key not in hashes:
                hashes[key] = digest(path)
            keys[key] = hashes[key]
        entry = self.views.get("expanded")
        if entry and entry[0] == keys:
            self.stats["block_hits"] += 1
            return entry[1]
        value = expand(spec, str(source.parent))
        if any(digest(self.file(k)) != sha for k, sha in keys.items()):
            raise ValueError("Block inputs changed during expansion")
        self.views["expanded"] = (keys, value)
        self.stats["expanded"] += 1
        return value

    def tools(self):
        return [{"name": name, "description": desc, "inputSchema": {
            "type": "object", "additionalProperties": False, "required": list(keys),
            "properties": {k: {"type": "integer" if k == "index" else "string"} for k in keys}}}
                for name, (desc, keys) in TOOLS.items()]

    def cached(self, key, hashes, parse):
        """Read-only views. Always rehash inputs, never cache approval or check verdicts."""
        path = self.file(self.config[key])
        sha = hashes[str(path.relative_to(self.root))]
        entry = self.views.get(key)
        if entry and entry[0] == sha:
            self.stats["cache_hits"] += 1
            return entry[1]
        value = parse(path)
        if digest(path) != sha:
            raise ValueError("Input changed while parsing")
        self.views[key] = (sha, value)
        self.stats["parsed"] += 1
        return value

    def recent(self, revision, index):
        if type(index) is not int or index < 0:
            raise ValueError("Expected nonnegative index")
        records = []
        for file in self.root.glob("candidate-*/job.json"):
            try:
                if file.is_symlink() or file.parent.is_symlink():
                    continue
                job = self.recover(file.parent.name)
                records.append((file.stat().st_mtime_ns, file.parent.name, job))
            except (OSError, KeyError, ValueError, TypeError):
                continue
        page = []
        for _, key, job in sorted(records, reverse=True)[index:index+8]:
            code, phase = self.outcome(job)
            if (job["work"] / "cancelled").exists():
                phase = "cancelled"
            page.append(dict(job=key, phase=phase, exit=code, stale=revision != job["revision"]))
        return dict(jobs=page, total=len(records), next=index+8 if index+8 < len(records) else None)

    def call(self, name, args):
        import time
        from copy import deepcopy
        start = time.monotonic()
        size = 0
        failed = True
        try:
            result = self._call(name, args)
            size = len(json.dumps(result, separators=(",", ":")).encode())
            copy = deepcopy(result)
            failed = False
            return copy
        finally:
            elapsed = round((time.monotonic()-start)*1000)
            key = name if isinstance(name, str) and name in TOOLS else "invalid"
            record = self.stats["operations"].setdefault(key, dict(calls=0, errors=0, output_bytes=0, milliseconds=0))
            for stats in (record, self.stats):
                stats["calls"] += 1
                stats["errors"] += int(failed)
                stats["output_bytes"] += size
                stats["milliseconds"] += elapsed

    def _call(self, name, args):
        if name not in TOOLS or set(args) != set(TOOLS[name][1]):
            raise ValueError("Unknown operation or parameters")
        if name == "session_usage":
            return dict(self.stats)
        c = self.config
        board = self.file(c["board"])
        if "job" in args:
            key = args["job"]
            job = self.jobs.get(key) or self.recover(key)
            self.jobs[key] = job
            proc, work = job["process"], job["work"]
            code, phase = self.outcome(job)
            cancelled = work / "cancelled"
            if name in ("cancel_job", "job_status"):
                if name == "cancel_job" and code is None and not cancelled.exists():
                    if proc is None:
                        raise ValueError("Cannot signal a job owned by a previous session")
                    cancelled.touch()
                    os.killpg(proc.pid, signal.SIGTERM)
                state = work / "state.json"
                phase = "cancelled" if cancelled.exists() else phase
                try:
                    checkpoint = json.loads(self.file(state).read_text()) if state.exists() else {}
                    if not isinstance(checkpoint, dict):
                        raise ValueError("invalid checkpoint")
                except (OSError, ValueError):
                    checkpoint = {"error": "Unreadable checkpoint"}
                if phase in ("running", "unconfirmed"):
                    action = "job_status"
                elif (code == 0 and phase == "finished" and checkpoint.get("stage") == "review"
                      and checkpoint.get("verdict") == "pass" and not checkpoint.get("not_ready")
                      and fingerprint([self.manifest_hash, self.inputs(), __version__]) == job["revision"]):
                    action = "verify_candidate"
                else:
                    action = "propose_change"
                return {"job": work.name, "exit": code, "cancelled": cancelled.exists(),
                        "phase": phase, "state": checkpoint, "next_operation": action,
                        "log": str(work / "job.log")}
        hashes, spec = self.snapshot()
        if name == "project_changes":
            from .impact import changes
            return changes(self, work, hashes, args["index"])
        revision = fingerprint([self.manifest_hash, hashes, __version__])
        if name == "recent_jobs":
            return self.recent(revision, args["index"])
        data = self.cached("components", hashes, lambda p: json.loads(p.read_text()))
        issues = evidence(data)
        mapped = {p["ref"]: p for p in data["parts"]}
        if len(mapped) != len(data["parts"]):
            raise ValueError("Duplicate evidence references")
        if len({s["ref"] for s in spec.get("components", [])}) != len(spec.get("components", [])):
            raise ValueError("Duplicate specification references")
        if not spec.get("components"):
            raise ValueError("Empty component specification")
        policy = c.get("selection_review")
        if policy is not None:
            if any(type(policy[k]) is not int or policy[k] < minimum
                   for k, minimum in (("quantity", 1), ("max_age_days", 0))):
                raise ValueError("Invalid stock policy")
            import tomllib
            from .qualification import demand, purchasing_policy
            policy = purchasing_policy(policy, self.cached("constraints", hashes, lambda p: tomllib.loads(p.read_text())))
            facts = self.cached("board", hashes, board_facts)
        from collections import Counter
        populated = Counter(s.get("mpn") for s in spec["components"] if not s.get("dnp"))
        for part in spec["components"]:
            ref = part["ref"]
            if part.get("dnp"):
                continue
            row = mapped.get(ref)
            if not row or row.get("mpn") != part.get("mpn"):
                issues.append({"ref": ref, "reason": "missing or mismatched MPN"})
            elif part.get("fp") and row["footprint"] != f"{part['lib']}:{part['fp']}":
                issues.append({"ref": ref, "reason": "footprint changed"})
            if row:
                from .qualification import qualify
                failures, margins = qualify(part, row)
                if failures:
                    issues.append(dict(ref=ref, reason=failures, margins=margins))
            if policy is not None and row:
                from .project_review import selection
                reasons = selection(row, part, dict(policy, quantity=demand(populated[part["mpn"]], policy)), facts)
                if reasons:
                    issues.append(dict(ref=ref, reason=reasons))
        for row in mapped.values():
            ds = row.get("datasheet") or {}
            if ds.get("file") and hashes.get(ds["file"]) != ds.get("sha256"):
                issues.append({"ref": row["ref"], "reason": "datasheet absent or changed"})
        status = {"design": c["id"], "revision": revision, "stage": c["stage"],
                  "version": __version__, "issues": len(issues), "first": issues[:3]}
        if name == "project_status":
            if policy and any(p.get("offers") for p in mapped.values()):
                from .qualification import basket
                status["basket"] = basket(spec["components"], mapped, policy, hashes)
                if issues:
                    status["basket"]["components_usd"] = None
            return status
        if name == "component_batch":
            refs = list(dict.fromkeys(r.strip() for r in args["refs"].split(",")))
            if "" in refs or len(refs) > 25:
                raise ValueError("Expected 1 to 25 references")
            problems = Counter(i.get("ref") for i in issues)
            return dict(revision=revision, project_issues=len(issues), components=[
                dict(ref=r, mpn=mapped[r].get("mpn"), footprint=mapped[r].get("footprint"),
                     issues=problems[r]) if r in mapped else dict(ref=r, missing=True)
                for r in refs])
        if name == "component_options":
            from .qualification import shortlist
            if policy is None or args["ref"] not in mapped:
                raise ValueError("Need selection_review and a known component")
            return shortlist(spec["components"], mapped, args["ref"], policy, hashes)
        if name == "component_evidence":
            return [mapped[args["ref"]]] if args["ref"] in mapped else []
        if name == "explain_finding":
            index = args["index"]
            if type(index) is not int or not 0 <= index < len(issues):
                raise ValueError("Finding index out of range")
            return issues[index]
        if name == "propose_change":
            from .project_review import launch_budget
            return dict(status, inputs=hashes, flow="constructive", through="review",
                        budget=launch_budget(self, revision, hashes))
        if name == "run_candidate":
            if args["revision"] != revision or c["stage"] != "layout" or issues:
                raise ValueError("Stale revision, stage restriction or unresolved evidence")
            if any(j["process"] is not None and j["process"].poll() is None for j in self.jobs.values()):
                raise ValueError("A job is already active")
            boardlock.guard(board)
            with self.lease() as lease:
                from .project_review import launch_budget
                budget = launch_budget(self, revision, hashes)
                if budget["blockers"]:
                    raise ValueError(", ".join(budget["blockers"]))
                work = Path(tempfile.mkdtemp(prefix="candidate-", dir=self.root))
                for rel, expected in hashes.items():
                    target = work / "inputs" / rel
                    target.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(self.file(rel), target)
                    if digest(target) != expected:
                        raise ValueError("Source changed during copy")
                def copied(key):
                    return str(work / "inputs" / self.file(c[key]).relative_to(self.root))
                cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "cli.py"),
                       "pipeline", copied("board"), "--workdir", str(work),
                       "--spec", copied("spec"), "--constraints", copied("constraints"),
                       "--flow", "constructive", "--to", "review"]
                with (work / "job.log").open("wb") as log:
                    jobrunner.publish(work / "job.json", {"revision": revision, "manifest": self.path.name,
                                                        "job": work.name, "inputs": hashes,
                                                        "budget": budget, "flow": "constructive", "through": "review"})
                    wrapper = [sys.executable, jobrunner.__file__, str(lease.fileno())]
                    proc = subprocess.Popen(wrapper + cmd, cwd=work, start_new_session=True,
                                            pass_fds=(lease.fileno(),), stdin=subprocess.DEVNULL,
                                            stdout=log, stderr=subprocess.STDOUT,
                                            env=dict(os.environ, FLUXPLACE_AI_OFFLINE="1", FLUXPLACE_REPORT_DIR=str(work)))
            self.jobs[work.name] = dict(process=proc, revision=revision, work=work)
            return dict(status, job=work.name)
        if job["revision"] != revision or cancelled.exists() or code != 0:
            raise ValueError("Candidate stale, cancelled, incomplete or failed")
        state = json.loads(self.file(work / "state.json").read_text())
        candidate = Path(state["board"]).resolve(strict=True)
        if not candidate.is_relative_to(work) or candidate.suffix != ".kicad_pcb":
            raise ValueError("Unexpected output path")
        if name == "compare_artifacts":
            return compare(board, candidate)
        stages = state["stages"]
        if (issues or c["stage"] != "layout" or state["stage"] != "review" or state["verdict"] != "pass"
                or state.get("not_ready") or any(stages.get(k, {}).get("verdict") != "pass"
                                                 for k in ("ready", "route", "review"))):
            raise ValueError("Review or component evidence incomplete")
        if name == "verify_candidate":
            job.pop("verified", None)
            return self.verify(job, board, candidate, revision, hashes)
        with self.lease():
            return self.apply(job, board, candidate, revision)

    def verify(self, job, board, candidate, revision, hashes):
        work = job["work"]
        sch = self.file(self.config["schematic"])
        copy = Path(tempfile.mkdtemp(dir=work)) / "check"
        for rel in hashes:
            target = copy / rel
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(self.file(rel), target)
        target = copy / sch.relative_to(self.root).with_suffix(".kicad_pcb")
        shutil.copyfile(candidate, target)
        for ext in (".kicad_pro", ".kicad_dru"):
            if board.with_suffix(ext).exists():
                shutil.copyfile(board.with_suffix(ext), target.with_suffix(ext))
            else:
                target.with_suffix(ext).unlink(missing_ok=True)
        table = board.parent / "fp-lib-table"
        if table.exists():
            shutil.copyfile(table, target.parent / table.name)
        report = copy.parent / "drc.json"
        subprocess.run(["kicad-cli", "pcb", "drc", "--refill-zones", "--all-track-errors",
                        "--schematic-parity", "--severity-all", "--format", "json", "-o", str(report),
                        str(target)], cwd=copy, check=True, capture_output=True)
        counts = drc_summary(json.loads(report.read_text()))
        diff = compare(board, target)
        if self.config.get("placement_review"):
            from .project_review import placement
            violations = placement(self, board_facts(board), board_facts(target))
            diff.update(placement_issues=violations[:10], placement_count=len(violations))
            if violations:
                diff["preserved"] = False
        result = dict(revision=revision, candidate=digest(target), drc=counts, report=str(report),
                      changes=diff, eligible=diff["preserved"] and not any(counts.values()))
        if fingerprint([self.manifest_hash, self.inputs(), __version__]) != revision:
            raise ValueError("Inputs changed during verification")
        if "build_review" in self.config:
            from .project_review import regression, measure_routes
            measured = measure_routes(self, work, board, target, counts)
            if fingerprint([self.manifest_hash, self.inputs(), __version__]) != revision:
                raise ValueError("Inputs changed during measurement")
            result["routing"] = measured
            job["measured"] = measured
            review = regression(self, work, board, target, revision, measured)
            result["build_review"] = review
            result["eligible"] &= not review["issues"]
            job["review"] = review.get("review")
        if result["eligible"]:
            job["verified"] = result["candidate"]
        return result

    def apply(self, job, board, candidate, revision):
        work = job["work"]
        expected = job.get("verified")
        if not expected or self.config.get("allow_apply") is not True:
            raise ValueError("Verified candidate and promotion authority required")
        approval = json.loads(self.file(work / "approval.json").read_text())
        if (approval.get("revision") != revision or approval.get("candidate") != expected
                or not isinstance(approval.get("approved_by"), str) or not approval["approved_by"].strip()):
            raise ValueError("Approval does not match candidate")
        if "build_review" in self.config:
            from .project_review import regression
            review = regression(self, work, board, candidate, revision, job["measured"])
            if (review["issues"] or review["review"] != job["review"]
                    or approval.get("review") != job["review"]):
                raise ValueError("Build review changed or not approved")
        lock = board.with_name(board.name + ".apply.lock")
        with lock.open("x"):
            try:
                boardlock.guard(board)
                backup = work / "original.kicad_pcb"
                with backup.open("xb") as stream, board.open("rb") as source:
                    shutil.copyfileobj(source, stream)
                with tempfile.NamedTemporaryFile(dir=board.parent, delete=False) as stream:
                    tmp = Path(stream.name)
                    with candidate.open("rb") as source:
                        shutil.copyfileobj(source, stream)
                try:
                    if digest(tmp) != expected or fingerprint([self.manifest_hash, self.inputs(), __version__]) != revision:
                        raise ValueError("Inputs changed during promotion")
                    boardlock.guard(board)
                    os.replace(tmp, board)
                finally:
                    tmp.unlink(missing_ok=True)
            finally:
                lock.unlink(missing_ok=True)
        return {"board": str(board), "backup": str(backup), "digest": expected}
