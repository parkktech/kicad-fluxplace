"""Lookups side by side (fluxplace.hostlane) and the document fetches that use it. No network: hosts are functions with a delay."""
import collections
import json
import os
import sys
import threading
import time
import urllib.error

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import dossier as DS, dsfetch as DF, hostlane as HL, partdocs as PD, procs, sourcing as S  # noqa: E402
from fluxplace.redact import HostSkipped  # noqa: E402

GAPS = dict(HL.HOST_GAPS)


@pytest.fixture(autouse=True)
def _short_gap(monkeypatch):
    monkeypatch.setattr(HL, "HOST_GAP", 0.01)
    monkeypatch.setattr(HL, "HOST_GAPS", {})
    monkeypatch.setattr(HL, "_last", {})


CREDS = {"DIGIKEY_CLIENT_ID": "x", "DIGIKEY_CLIENT_SECRET": "x", "MOUSER_API_KEY": "x"}


class Hosts:
    """Counts the requests in flight, per host and in all."""

    def __init__(self, delay=0.02):
        self.delay, self.guard = delay, threading.Lock()
        self.now, self.most, self.most_any, self.asked = collections.Counter(), collections.Counter(), 0, []

    def ask(self, url):
        host = url.split("/")[2]
        with self.guard:
            self.asked.append(url)
            self.now[host] += 1
            self.most[host] = max(self.most[host], self.now[host])
            self.most_any = max(self.most_any, sum(self.now.values()))
        time.sleep(self.delay)
        with self.guard:
            self.now[host] -= 1


def test_hosts_overlap_but_each_gets_one_request_at_a_time():
    net = Hosts()

    def fetch(i, log):
        with HL.lane(f"https://h{i % 3}.example/{i}"):
            net.ask(f"https://h{i % 3}.example/{i}")
        log(f"done {i}")
        return i * i

    lines = []
    assert HL.each(range(12), fetch, key=lambda i: i, log=lines.append) == {i: i * i for i in range(12)}
    assert lines == [f"done {i}" for i in range(12)]
    assert set(net.most.values()) == {1} and net.most_any > 1


def test_parts_that_need_no_network_run_in_order():
    seen = []
    HL.each(range(200), lambda i, log: seen.append(i), key=lambda i: i)
    assert seen == list(range(200))


def test_items_with_one_key_run_one_after_the_other():
    net, ended = Hosts(0.005), []

    def fetch(name, log):
        with HL.lane(f"https://{name}.example/"):
            net.ask(f"https://{name[0]}.example/")
        ended.append(name)

    HL.each(["a1", "b1", "a2", "b2", "a3"], fetch, key=lambda n: n[0])
    assert net.most["a.example"] == 1 and [n for n in ended if n[0] == "a"] == ["a1", "a2", "a3"]


def test_the_gap_between_two_requests_is_kept_inside_a_run_only():
    last, at = [0.0], []

    def fetch(i, log):
        with HL.lane("https://api.example", 0.05, last):
            at.append(time.time())

    HL.each(range(4), fetch, key=lambda i: i)
    assert all(b - a >= 0.045 for a, b in zip(at, at[1:]))
    last[0] = time.time() + 100
    t = time.time()
    fetch(0, None)
    assert time.time() - t < 0.04


def test_every_host_gets_a_gap_between_the_starts_of_two_requests(monkeypatch):
    monkeypatch.setattr(HL, "HOST_GAP", 0.05)
    at = collections.defaultdict(list)

    def fetch(i, log):
        with HL.lane(f"https://api{i % 2}.example/{i}"):
            at[i % 2].append(time.time())

    HL.each(range(10), fetch, key=lambda i: i)
    for times in at.values():
        assert len(times) == 5 and all(b - a >= 0.045 for a, b in zip(times, times[1:]))


def test_a_host_with_its_own_gap_keeps_it(monkeypatch):
    monkeypatch.setattr(HL, "HOST_GAPS", {"slow.example": 0.05})
    at = collections.defaultdict(list)

    def fetch(i, log):
        host = ("slow", "other")[i % 2]
        with HL.lane(f"https://{host}.example/{i}"):
            at[host].append(time.time())

    HL.each(range(8), fetch, key=lambda i: i)
    assert all(b - a >= 0.045 for a, b in zip(at["slow"], at["slow"][1:]))
    assert at["other"][-1] - at["other"][0] < at["slow"][-1] - at["slow"][0]


def test_element14_and_jlcsearch_are_asked_once_a_second_at_most():
    """The hosts dsfetch really asks, so a changed address does not lose its gap."""
    import re
    asked = set(re.findall(r"https://([\w.-]+)", open(DF.__file__).read()))
    assert {h for h in asked if "element14" in h and h.startswith("api") or "jlcsearch" in h} == {h for h, gap in GAPS.items() if gap >= 1.0}


def test_no_host_is_asked_faster_than_twice_a_second_unless_it_has_its_own_gap():
    import re
    src = open(HL.__file__).read()
    assert float(re.search(r"^HOST_GAP = ([\d.]+)", src, re.M).group(1)) >= 0.5


def test_the_first_failure_in_order_is_raised_after_the_lines_before_it():
    def fetch(i, log):
        log(i)
        with HL.lane(f"https://h{i}.example"):
            time.sleep(0.02 if i == 1 else 0)
        if i in (1, 2):
            raise ValueError(i)
        return i

    lines = []
    with pytest.raises(ValueError, match="1"):
        HL.each(range(5), fetch, key=lambda i: i, log=lines.append)
    assert lines == [0, 1]


# ---------------------------------------------------------------- the document fetches
@pytest.fixture
def folder(tmp_path):
    """A folder of the test's own: the first import of pcbnew puts a cache in tmp_path."""
    (tmp_path / "docs").mkdir()
    return tmp_path / "docs"


@pytest.fixture
def web(monkeypatch):
    """DigiKey offers a URL for every part but P7 and P8; the host of P3 and P4 blocks; LCSC has P7; nobody has P8."""
    net = Hosts()

    def page(url):
        net.ask(url)
        return (403, "", b"") if "blocked" in url else (200, "application/pdf", b"%PDF " + url.encode())

    def distributor(name, urls):
        def ask(mpn, creds):
            with HL.lane(f"https://api.{name}.example"):
                net.ask(f"https://api.{name}.example/{mpn}")
            return urls(mpn)
        return ask

    monkeypatch.setattr(S, "_dk_datasheets", distributor("digikey", lambda m: [] if m in ("P7", "P8") else
                                                         [f"https://{'blocked' if m in ('P3', 'P4') else 'maker' + m}.example/{m}.pdf"]))
    monkeypatch.setattr(S, "_mouser_datasheets", distributor("mouser", lambda m: [f"https://second.example/{m}.pdf"] if m == "P3" else []))
    monkeypatch.setattr(S, "_lcsc_datasheets", lambda m, c: [])
    monkeypatch.setattr(PD, "_get", lambda url, timeout: _laned(page, url))
    monkeypatch.setattr(DF, "get", lambda url, timeout=30, headers=None: _laned(page, url))
    monkeypatch.setattr(PD, "_browser_get", lambda url, timeout=60: None)
    monkeypatch.setattr(DF, "SOURCES", [("lcsc", lambda m, c: [("lcsc", "https://lcsc.example/P7.pdf")] if m == "P7" else [])])
    monkeypatch.setattr(DS, "doc_urls", lambda m, *a, **k: net.asked.append(f"search {m}") or [])
    return net


def _laned(page, url):
    with HL.lane(url):
        return page(url)


PARTS = [f"P{i}" for i in range(1, 9)]


def _fetch(folder, workers, monkeypatch):
    monkeypatch.setattr(HL, "WORKERS", workers)
    lines = []
    got = PD.fetch(PARTS, str(folder), creds=CREDS, log=lines.append)
    return got, lines, sorted((p.name, p.read_bytes()) for p in folder.iterdir())


def test_datasheets_are_the_same_for_any_number_of_workers(web, tmp_path, monkeypatch):
    (tmp_path / "one").mkdir()
    (tmp_path / "six").mkdir()
    one = _fetch(tmp_path / "one", 1, monkeypatch)
    assert web.most_any == 1
    assert _fetch(tmp_path / "six", 6, monkeypatch) == one
    assert web.most_any > 1 and set(web.most.values()) == {1}
    assert [m for m, e in one[0].items() if not e] == ["P4", "P8"]


def test_the_next_source_is_asked_only_when_the_ones_before_it_failed(web, folder, monkeypatch):
    _fetch(folder, 6, monkeypatch)
    assert sorted(u[-2:] for u in web.asked if "api.mouser" in u) == ["P3", "P4", "P7", "P8"]
    assert sorted(u for u in web.asked if u.startswith("search")) == ["search P4", "search P8"]


def test_a_source_failure_does_not_replace_the_reason_a_document_was_refused(web, tmp_path, monkeypatch):
    def broken(mpn, creds):
        raise RuntimeError("down")
    monkeypatch.setattr(PD, "_offers", lambda mpn, creds, given: iter(["https://blocked.example/x.pdf"]))
    monkeypatch.setattr(DF, "SOURCES", [("lcsc", lambda m, c: [("lcsc", "https://blocked.example/y.pdf")]), ("broken", broken)])
    lines = []
    PD.fetch(["P9"], str(tmp_path), creds={}, log=lines.append)
    assert "HTTP 403" in lines[-1] and "y.pdf" in lines[-1]


def test_parts_fetch_records_every_part_when_they_run_side_by_side(web, tmp_path, monkeypatch):
    monkeypatch.setattr(DF, "validate_pdf", lambda path, mpn, min_bytes=0: ("part", "ok"))
    monkeypatch.setattr(DF, "local_match", lambda *a, **k: None)
    monkeypatch.setattr(DF, "SOURCES", [("distributor", DF.src_distributors), *DF.SOURCES])
    monkeypatch.setattr(DF, "packaging_variants", lambda m: [m])
    monkeypatch.setattr("fluxplace.models.credentials", lambda: CREDS)
    parts = [f"{c}BC{m}" for c, m in zip("ABCDEFGH", PARTS)]
    monkeypatch.setattr(S, "_dk_datasheets", lambda m, c: [] if m.endswith("P8") else [f"https://maker{m}.example/{m}.pdf"])
    monkeypatch.setattr(S, "_mouser_datasheets", lambda m, c: [])
    res = DF.fetch_all(parts, str(tmp_path))
    assert [r["mpn"] for r in res] == parts and [r["ok"] for r in res] == [True] * 7 + [False]
    assert web.most_any > 1
    assert sorted(json.load(open(tmp_path / "datasheets.json"))) == parts[:7]
    assert list(json.load(open(tmp_path / DF.ATTEMPTS))) == parts[7:]
    assert [t["source"] for t in res[-1]["tried"]] == ["distributor", "lcsc"]


def test_a_metered_source_is_left_alone_when_an_earlier_one_served_the_part(web, tmp_path, monkeypatch):
    monkeypatch.setattr(DF, "validate_pdf", lambda path, mpn, min_bytes=0: ("part", "ok"))
    asked = []
    r = DF.fetch_datasheet("ABC1", str(tmp_path), creds={}, sources=[("a", lambda m, c: [("a", "https://a.example/x.pdf")]),
                                                                     ("metered", lambda m, c: asked.append(m) or [])])
    assert r["ok"] and asked == []


# ---------------------------------------------------------------- what is remembered as "nobody has it"
def _http(code):
    return urllib.error.HTTPError("https://api.example/x", code, "refused", {}, None)


def _refusing(error):
    def ask(req, timeout=30, **k):
        raise error
    return ask


def _twice(tmp_path, **kw):
    """How often the source is asked when the same part is fetched twice."""
    asked = []
    inner = kw.pop("source")

    def source(mpn, creds):
        asked.append(mpn)
        return inner(mpn, creds)
    got = [DF.fetch_datasheet("ABC12345", str(tmp_path), creds={}, sources=[("s", source)], **kw) for _ in range(2)]
    assert not got[0]["ok"] and set(got[0]["tried"][0]) == {"source", "url", "outcome"}
    return len(asked), got[0]["tried"]


@pytest.mark.parametrize("status,times", [(404, 1), (410, 1), (401, 2), (403, 2), (408, 2), (429, 2), (500, 2), (503, 2)])
def test_a_refusal_that_may_pass_is_not_remembered(tmp_path, monkeypatch, status, times):
    monkeypatch.setattr(DF, "get", lambda url, timeout=30, headers=None: (status, "", b""))
    n, tried = _twice(tmp_path, source=lambda m, c: [("s", "https://maker.example/a.pdf")])
    assert n == times and tried == [{"source": "s", "url": "https://maker.example/a.pdf", "outcome": f"HTTP {status}"}]


@pytest.mark.parametrize("error", [TimeoutError("timed out"), HostSkipped("host skipped"), _http(429), _http(403)])
def test_a_download_that_timed_out_or_was_blocked_is_not_remembered(tmp_path, monkeypatch, error):
    monkeypatch.setattr(DF, "_urlopen", _refusing(error))
    assert _twice(tmp_path, source=lambda m, c: [("s", "https://maker.example/a.pdf")])[0] == 2


@pytest.mark.parametrize("error,times", [(_http(429), 2), (_http(403), 2), (TimeoutError("timed out"), 2), (_http(404), 1)])
@pytest.mark.parametrize("ask", ["digikey", "lcsc"])
def test_a_distributor_error_its_caller_swallowed_is_not_remembered(tmp_path, monkeypatch, ask, error, times):
    monkeypatch.setattr(DF, "_urlopen", _refusing(error))
    monkeypatch.setattr(S, "_urlopen", _refusing(error))
    monkeypatch.setattr(S, "_dk_token", lambda creds: "t")
    monkeypatch.setattr(S, "_nexar_datasheets", lambda m, c: [])
    monkeypatch.setattr(S, "_lcsc_datasheets", lambda m, c: [])
    monkeypatch.setattr(DF, "packaging_variants", lambda m: [m])
    source = {"digikey": lambda m, c: DF.src_distributors(m, {"DIGIKEY_CLIENT_ID": "x"}), "lcsc": DF.src_lcsc}[ask]
    n, tried = _twice(tmp_path, source=source)
    assert n == times and tried[0]["outcome"].startswith("no datasheet URL offered")
    assert ("HTTP Error" in tried[0]["outcome"] or "TimeoutError" in tried[0]["outcome"]) == (times == 2)


def test_a_part_nobody_has_is_remembered(tmp_path):
    assert _twice(tmp_path, source=lambda m, c: [])[0] == 1


def test_a_source_that_is_not_set_up_does_not_keep_a_part_open(tmp_path):
    n, tried = _twice(tmp_path, source=DF.src_element14)
    assert n == 1 and tried[0]["outcome"].startswith("skipped: no ELEMENT14_API_KEY")


# ---------------------------------------------------------------- what a metered source answered
def _metered_runs(tmp_path, monkeypatch, status, offers, hours, source="nexar", error=None, **kw):
    """-> (lookups of the metered source, `tried` of the last run) when the same part is fetched at each of `hours`; its maker answers `status`."""
    asked = []
    monkeypatch.setattr(DF, "get", lambda url, timeout=30, headers=None: (status, "", b""))

    def metered(mpn, creds):
        asked.append(mpn)
        with HL.lane("https://metered.example"):
            if error:
                raise error
        return offers
    sources = [("maker", lambda m, c: [("maker", "https://maker.example/a.pdf")]), (source, metered)]
    for h in hours:
        r = DF.fetch_datasheet("ABC12345", str(tmp_path), creds={}, sources=sources, now=lambda: 1e9 + h * 3600, **kw)
        assert not r["ok"]
    return len(asked), r["tried"]


@pytest.mark.parametrize("offers", [[], [("nexar", "https://mirror.example/a.pdf")]])
def test_a_metered_source_is_asked_once_a_day_when_the_maker_always_blocks(tmp_path, monkeypatch, offers):
    n, tried = _metered_runs(tmp_path, monkeypatch, 403, offers, [0, 1, 2, 3, 23])
    assert n == 1
    assert {"source": "maker", "url": "https://maker.example/a.pdf", "outcome": "HTTP 403"} in tried            # the others are asked again
    if offers:
        assert {"source": "nexar", "url": offers[0][1], "outcome": "HTTP 403"} in tried
    else:
        assert "not asked again" in next(t["outcome"] for t in tried if t["source"] == "nexar")


def test_a_kept_answer_ends_24_h_after_the_lookup_not_after_the_last_run(tmp_path, monkeypatch):
    assert _metered_runs(tmp_path, monkeypatch, 403, [], [0, 20, 25, 40])[0] == 2


def test_refresh_and_a_failed_lookup_ask_a_metered_source_again(tmp_path, monkeypatch):
    assert _metered_runs(tmp_path / "a", monkeypatch, 403, [], [0, 1, 2], refresh=True)[0] == 3
    assert _metered_runs(tmp_path / "b", monkeypatch, 403, [], [0, 1, 2], error=TimeoutError("timed out"))[0] == 3
    assert _metered_runs(tmp_path / "c", monkeypatch, 403, [], [0, 1, 2], source="free")[0] == 3


def test_a_kept_offer_is_used_when_its_host_works_again(tmp_path, monkeypatch):
    _metered_runs(tmp_path, monkeypatch, 403, [("nexar", "https://mirror.example/a.pdf")], [0])
    monkeypatch.setattr(DF, "get", lambda url, timeout=30, headers=None: (200, "", b"%PDF") if "mirror" in url else (403, "", b""))
    monkeypatch.setattr(DF, "validate_pdf", lambda path, mpn: ("part", "ok"))
    r = DF.fetch_datasheet("ABC12345", str(tmp_path), creds={}, now=lambda: 1e9 + 60,
                           sources=[("nexar", lambda m, c: pytest.fail("asked again"))])
    assert r["ok"] and r["url"] == "https://mirror.example/a.pdf"
    assert json.load(open(tmp_path / DF.ATTEMPTS)) == {}


# ---------------------------------------------------------------- files that one part writes and another reads
@pytest.fixture
def slow_disk(monkeypatch):
    """json.dump stops for a moment in the middle of the file."""
    def dump(obj, fh, **kw):
        text = json.dumps(obj, **kw)
        fh.write(text[:len(text) // 2])
        fh.flush()
        time.sleep(0.01)
        fh.write(text[len(text) // 2:])
    monkeypatch.setattr(json, "dump", dump)


def test_a_part_on_disk_is_known_while_other_parts_are_recorded(tmp_path, monkeypatch, slow_disk):
    here, new = [f"K{i:02d}HERE" for i in range(60)], [f"N{i:02d}NEW" for i in range(20)]
    man = {}
    for m in here:
        (tmp_path / f"{m}.pdf").write_bytes(b"%PDF " + m.encode())
        man[m] = {"file": f"{m}.pdf", "sha256": DF._sha(tmp_path / f"{m}.pdf"), "level": "part", "source": "x"}
    (tmp_path / "datasheets.json").write_text(json.dumps(man))
    asked = []

    def source(mpn, creds):
        asked.append(mpn)
        with HL.lane(f"https://{mpn}.example"):
            time.sleep(0.01)
        return [("s", f"https://{mpn}.example/a.pdf")]
    monkeypatch.setattr(DF, "SOURCES", [("s", source)])
    monkeypatch.setattr(DF, "get", lambda url, timeout=30, headers=None: (200, "", b"%PDF"))
    monkeypatch.setattr(DF, "validate_pdf", lambda path, mpn: ("part", "ok"))
    monkeypatch.setattr("fluxplace.models.credentials", dict)
    mixed = [m for i in range(20) for m in (new[i], *here[3 * i:3 * i + 3])]
    res = {r["mpn"]: r for r in DF.fetch_all(mixed, str(tmp_path))}
    assert sorted(asked) == new
    assert all(res[m]["cached"] for m in here) and all(res[m]["ok"] for m in new)
    assert sorted(json.load(open(tmp_path / "datasheets.json"))) == here + new


@pytest.mark.parametrize("write", [DF._write, S.write_json, procs.write_json])
def test_a_reader_never_sees_half_a_file(folder, slow_disk, write):
    """Also with several writers in one process."""
    path, stop, bad = str(folder / "x.json"), threading.Event(), []
    write(path, {"n": [0] * 500})

    def read():
        while not stop.is_set():
            try:
                bad.extend([] if len(set(json.load(open(path))["n"])) == 1 else ["mixed"])
            except ValueError as e:
                bad.append(str(e))
    reader = threading.Thread(target=read)
    reader.start()
    writers = [threading.Thread(target=lambda k=k: [write(path, {"n": [k] * 500 * k}) for _ in range(10)]) for k in range(1, 5)]
    for t in writers:
        t.start()
    for t in writers:
        t.join()
    stop.set()
    reader.join()
    assert bad == [] and os.listdir(folder) == ["x.json"]


def test_a_failed_write_leaves_the_old_file_and_a_link_stays_a_link(folder):
    real, link = folder / "real.json", folder / "link.json"
    link.symlink_to(real)
    procs.write_json(link, {"a": 1})
    with pytest.raises(TypeError):
        procs.write_json(link, {"a": object()})
    assert link.is_symlink() and json.loads(real.read_text()) == {"a": 1}
    assert sorted(os.listdir(folder)) == ["link.json", "real.json"]
