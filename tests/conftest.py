import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # tests/ is a package: test helpers (pcbgen, ...) import from here under any xdist order
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard")
sys.path.insert(0, GUARD)
import fxguard  # noqa: E402
import pytest  # noqa: E402

PROJECT_TESTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "project")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """Writes outside the temp directory, model calls and network connections are refused and fail the test (tests/guard/fxguard.py)."""
    log = tmp_path.parent / (tmp_path.name + ".violations")
    monkeypatch.setenv(fxguard.ENV_LOG, str(log))
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / ".mpl"))    # matplotlib creates its config/cache dirs in HOME otherwise
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / ".cache"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(x for x in (GUARD, os.environ.get("PYTHONPATH")) if x))
    yield
    if log.exists():
        pytest.fail("test isolation violated:\n" + "\n".join(sorted(set(log.read_text().splitlines()))), pytrace=False)



@pytest.fixture(autouse=True)
def _events_isolated(monkeypatch, tmp_path, _shared_cache_isolated):
    """Keep the event stream and ETA history out of the user's home during tests."""
    from fluxplace import eta
    for k in ("FLUXPLACE_EVENTS", "FLUXPLACE_RUN", "FLUXPLACE_STAGE", "FLUXPLACE_NESTED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(eta, "TIMINGS", str(tmp_path / "_timings" / "timings.jsonl"))
    monkeypatch.setenv("FLUXPLACE_TIMINGS", str(tmp_path / "_timings" / "timings.jsonl"))       # the same for a cli.py started by a test
    yield


@pytest.fixture(autouse=True)
def _runs_log_isolated(monkeypatch, tmp_path):
    """w97: run records go to a tmp data log, never the user's ~/.local/share/fluxplace or the repo."""
    monkeypatch.setenv("FLUXPLACE_RUNS_LOG", str(tmp_path / "_runs_data" / "runs.jsonl"))
    yield


@pytest.fixture(scope="session")
def _planners(tmp_path_factory):
    """The compiled planners (nativeplan), built once per test process."""
    from fluxplace import nativeplan
    with pytest.MonkeyPatch.context() as m:
        m.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path_factory.mktemp("_planners")))
        return nativeplan.lib() and nativeplan._built()


ENGINES = ("autoroute-", "fastplace-", "supplyplan-", "supplymeasure-")


def _is_engine(path):
    """A finished program one of the builders made: named after its source, and no script a fake compiler left."""
    if not os.path.basename(path).startswith(ENGINES) or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return False
    with open(path, "rb") as f:
        return f.read(4) == b"\x7fELF"


@pytest.fixture(scope="session")
def _engines(tmp_path_factory):
    """The compiled engines, one directory for all processes of a run.  The name of an engine holds the hash of its source, so a changed
    source is built again; what one test has built the next ones find in their cache."""
    base = tmp_path_factory.getbasetemp()
    d = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "_engines"
    d.mkdir(exist_ok=True)
    return d


def _link(src, dst):
    if not os.path.exists(dst):
        try:
            os.link(src, dst)
        except FileExistsError:                         # another process was first
            pass


@pytest.fixture(autouse=True)
def _shared_cache_isolated(monkeypatch, tmp_path, _planners, _engines):
    """The shared per-user lookup cache (~/.cache/fluxplace) is a tmp dir in tests; no test calls the model (dossier.online).
    A fixture that imports fluxplace asks for this one, so that no import writes to the real cache."""
    cache = tmp_path.parent / (tmp_path.name + ".shared_cache")      # beside the test's own dir: a test may list that one
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(cache))
    monkeypatch.setenv("FLUXPLACE_AI", "0")
    if _planners:                                       # a cli.py started by a test does not compile them again
        cache.mkdir()
        for f in os.listdir(_engines):
            _link(_engines / f, cache / f)
        os.link(_planners, cache / os.path.basename(_planners))
    yield
    for f in os.listdir(cache) if cache.is_dir() else ():
        if _is_engine(cache / f):
            _link(cache / f, _engines / f)


@pytest.fixture(autouse=True)
def _knowledge_isolated(monkeypatch, tmp_path):
    """knowledge.py reads and writes (inbox) a tmp docs dir in tests, never the repo's docs/; a test adds its own sources."""
    monkeypatch.setenv("FLUXPLACE_KNOWLEDGE_DIR", str(tmp_path / "_knowledge"))
    monkeypatch.delenv("FLUXPLACE_KNOWLEDGE", raising=False)
    yield


@pytest.fixture(autouse=True)
def _pair_rows_cache_reset(_shared_cache_isolated):
    """gaps._PAIR_ROWS is keyed by copper content: a test that mocks a failing measure must not see a row cached by another test."""
    from fluxplace import gaps
    gaps._PAIR_ROWS.clear()
    yield


@pytest.fixture(autouse=True)
def _http_breaker_reset(_shared_cache_isolated):
    """redact.urlopen remembers a dead host per process; a test that fails a host must not poison the next one."""
    from fluxplace import redact
    redact._DOWN.clear()
    redact._CFG.clear()
    yield
    redact._DOWN.clear()
    redact._CFG.clear()


@pytest.fixture(autouse=True)
def _drc_gate_off_for_synthetic_boards(monkeypatch, request, _shared_cache_isolated):
    """The floorplan's KiCad DRC gate fails closed; the synthetic fixtures are not boards kicad-cli loads. Only test_legalgate runs it for real."""
    if request.module.__name__.endswith("test_legalgate"):
        yield
        return
    from fluxplace import legalgate as LG
    monkeypatch.setattr(LG, "gate", lambda *a, **k: {"n": {}, "items": [], "pairs": [], "reverted": {}})
    yield


# B9 (merge gate speed): the gate runs `pytest -n N --dist loadgroup`. Tests that share a fixed path/port or
# process-global state must run in ONE worker, one after another: list them here (node-id prefix) and they get
# xdist_group("serial"). Everything else is free to spread. Plain `pytest` (no xdist) ignores the mark.
SERIAL_NODEID_PREFIXES = (
    "tests/test_core.py::test_adaptive_fanout_priority",   # default arg tmpdir=/tmp/fluxtest_ff
    "tests/test_core.py::test_constraints_ingest",         # default arg path=/tmp/fluxtest_cons.toml
    "tests/test_routefr.py::",
    "tests/test_handroute_ends.py::test_via_min_budget_writes_verified_prefix_and_marks_remainder",   # time budget, fails under load (85), 1.4 s alone
    "tests/test_lookahead.py::test_stage_runs_each_ghost_and_drops_a_failed_one",
    "tests/test_gate_script.py::",
    "tests/test_renet_scope.py::test_renet_run_routes_only_the_released_pair_and_commit_is_accepted",   # real route, 25 s alone, fails under -n 8 load (batch6 gate)                        # timing-sensitive queue tests (cause of the batch5b/6 failures was GATE_PRIORITY leaking from the outer gate, fixed in the test)   # load flake (ledger row 219), fails under -n 8                             # stall/timing assertions fail under -n 8 load (2026-11-26 main-all run), pass serially
)


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.nodeid.startswith(SERIAL_NODEID_PREFIXES):
            item.add_marker(pytest.mark.xdist_group("serial"))


def pytest_ignore_collect(collection_path, config):
    """tests/project reads the project files FLUXPLACE_PROJECT_TESTS names: never part of the generic suite."""
    if str(collection_path).startswith(PROJECT_TESTS) and not os.environ.get("FLUXPLACE_PROJECT_TESTS"):
        return True
    return None


def pytest_configure(config):
    fxguard.install()
    config.addinivalue_line("markers", "replay: slow-tier real-board replay (tests/replay); skipped unless GATE_REPLAY=1")
