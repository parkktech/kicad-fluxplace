"""Part DOCUMENTATION as a build requirement.

A component is on the board only when three things are true and can be
shown from files in the project:

  1. it has a manufacturer part number (MPN) — a value like "10k" or
     "SP0504" is a description, not a part;
  2. its datasheet is ON DISK in the project (fetched through the DigiKey /
     Mouser APIs or dropped in by hand) and recorded in a manifest with a
     hash, so the document reviewed is the document that ships with the
     package — a URL that answered once is not documentation;
  3. every pin the design uses is backed by that document: the spec's
     `pinmap` names must be found on the cited datasheet page(s)
     (`pinmap_source: "datasheets/<file>.pdf#p3"`), or the part must be a
     plain 2-terminal passive whose pins carry no names. Connectors (J*)
     need the MPN and the datasheet; their pins are positions, not names.

`review` turns each miss into a FAIL (MPN_MISSING, DATASHEET_MISSING,
PINMAP_MISSING, PINMAP_EVIDENCE_WEAK); `schematic` refuses to generate from
a spec that fails `spec_check`. Motivation: utv-comms V1.4 shipped to an
external reviewer with an ESD array whose ground was on the wrong pin — the
pinmap had been typed from memory, and nothing in the toolchain asked for
the page it came from.

pdftotext (poppler-utils) is used for page text; when it is missing, page
evidence cannot be checked and is reported as such (never silently passed).
Fetching uses curl_cffi (Chrome TLS impersonation) when installed: the
manufacturer hosts that refuse scripts accept a browser fingerprint, so no
human has to click through for a public document.
"""
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
from fluxplace import procs as _procs
import time
import urllib.request

from .hostlane import each as _each, lane as _lane
from .redact import urlopen as _redact_urlopen

from . import blockdef as _BD
__all__ = ["datasheet_temp", "fetch", "load_manifest", "page_text", "evidence", "spec_check",
           "PASSIVE_PREFIXES", "manifest_path"]

MANIFEST = "datasheets.json"
PASSIVE_PREFIXES = ("R", "C", "L", "FB", "MH", "MK", "H", "TP", "JP", "NT")
_PIN_TOKEN = re.compile(r"[A-Z0-9_+\-/#~.]+", re.I)


def manifest_path(ds_dir):
    return os.path.join(ds_dir, MANIFEST)


def load_manifest(ds_dir):
    p = manifest_path(ds_dir)
    if os.path.exists(p):
        try:
            return json.load(open(p))
        except Exception:
            return {}
    return {}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_name(mpn):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", mpn).strip("_") or "part"


def ds_file_for_mpn(ds_dir, mpn):
    """PHASE3G G5b: a `.pdf` in ds_dir named for the MPN when the manifest has no entry: the stem equals the MPN
    case-insensitively after replacing each character outside [A-Za-z0-9._-] with `_`. -> filename or None."""
    if not ds_dir or not mpn or not os.path.isdir(ds_dir):
        return None
    want = re.sub(r"[^A-Za-z0-9._-]", "_", mpn).lower()
    for name in sorted(os.listdir(ds_dir)):
        if name.lower().endswith(".pdf") and name[:-4].lower() == want:
            return name
    return None


def _get(url, timeout=60):
    """(status, content_type, bytes). Uses curl_cffi impersonating Chrome
    when installed — manufacturer CDNs (Amphenol, Littelfuse, onsemi, C&K,
    Molex, measured) answer 403 to a plain client's TLS fingerprint and 200
    to a browser's; the document is public either way. Falls back to urllib."""
    try:
        from curl_cffi import requests as cffi
        with _lane(url):
            r = cffi.get(url, impersonate="chrome", timeout=timeout, allow_redirects=True,
                         headers={"Accept": "application/pdf,*/*"})
        return r.status_code, r.headers.get("content-type", ""), r.content
    except ImportError:
        pass
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0",
        "Accept": "application/pdf,*/*"})
    with _lane(url), _redact_urlopen(req, timeout=timeout, slow=True) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()


BROWSER_FETCH = os.environ.get("FLUXPLACE_BROWSER_FETCH", "on") != "off"      # constraints [docs] browser_fetch = "on"|"off" (default on)
BROWSER_GAP_S = 2.0
_last_browser = {}


def _browser_get(url, timeout=60):
    """-> bytes | None: LAST RESORT for a public datasheet/document PDF that a host serves to browsers only. A browser-fingerprinted
    client (curl_cffi), no cookies kept, never a login/sign-in/cookie wall (such URLs are skipped), at most one request per 2 s per host.
    None when switched off ([docs] browser_fetch = "off"), curl_cffi is missing, or the request fails."""
    import urllib.parse
    if not BROWSER_FETCH or re.search(r"log-?in|sign-?in|auth|account|consent", url, re.I):
        return None
    with _lane(url):
        return _spaced_browser_get(url, urllib.parse.urlsplit(url).netloc, timeout)


def _spaced_browser_get(url, host, timeout):
    wait = BROWSER_GAP_S - (time.time() - _last_browser.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last_browser[host] = time.time()
    try:
        from curl_cffi import requests as cffi
        r = cffi.get(url, impersonate="chrome", timeout=timeout, allow_redirects=True)
        return r.content if r.status_code == 200 else None
    except Exception:                                   # noqa: BLE001 - not installed / blocked: the plain result stands
        return None


def _download(url, dest, timeout=60, browser=True):
    """-> (ok, detail). A 200 that is not a PDF is a bot page, not a document; then (browser=True) the same URL is tried once
    through a browser-fingerprinted client before giving up."""
    ok, detail = _download_plain(url, dest, timeout)
    if ok or not browser or not url:
        return ok, detail
    data = _browser_get(url if not url.startswith("//") else "https:" + url, timeout)
    if data and data.startswith(b"%PDF"):
        with open(dest, "wb") as fh:
            fh.write(data)
        return True, "%d bytes (browser client)" % len(data)
    return False, detail


def _download_plain(url, dest, timeout=60):
    if not url:
        return False, "no URL"
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    for attempt in range(2):            # a slow or busy manufacturer host gets one retry with twice the time
        try:
            status, ctype, data = _get(url, timeout * (attempt + 1))
        except Exception as e:
            if attempt == 0 and not hasattr(e, "code") and type(e).__name__ != "HostSkipped":
                time.sleep(3)
                continue
            return False, type(e).__name__ + (" %s" % getattr(e, "code", "") if hasattr(e, "code") else "")
        if status in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(3)
            continue
        break
    if status != 200:
        return False, "HTTP %s" % status
    if not data.startswith(b"%PDF"):
        return False, "served %s, not a PDF" % (data[:15].decode("latin1", "replace").strip() or "nothing")
    with open(dest, "wb") as fh:
        fh.write(data)
    return True, "%d bytes" % len(data)


def _more_sources(mpn, dest, creds, detail, url, log):
    """The chain beyond DigiKey/Mouser: LCSC (JLCPCB part pages), element14, manufacturer templates (dsfetch.SOURCES), then the
    manufacturer's own documents by web search (dossier.doc_urls). A manufacturer-template or web-search file is kept only when its text
    carries the part (dsfetch.validate_pdf); a distributor / LCSC listing keyed on this MPN is the part's own sheet.
    -> (ok, detail, url)."""
    from . import dsfetch as DF, dossier as DS
    seen, failed = set(), None

    def cands():                                         # a source is asked (and a web search paid for) only when those before it failed
        nonlocal detail
        for name, fn in DF.SOURCES:
            try:
                for _n, u in fn(mpn, creds):
                    yield name, u
            except Exception as e:                       # noqa: BLE001 - a source failing is an outcome
                detail = type(e).__name__
        try:
            found = DS.doc_urls(mpn, ["datasheet"], media=lambda m: [])
        except Exception:                                # noqa: BLE001 - offline / no model
            found = []
        yield from (("web search", u) for u, _w in found)

    for name, u in cands():
        if u in seen:
            continue
        seen.add(u)
        ok, d = False, ""
        try:                                              # dsfetch.get follows the site's own one-hop JavaScript redirect page
            st, _ct, data = DF.get(u)
            if st == 200 and data.startswith(b"%PDF"):
                open(dest + ".part", "wb").write(data)
                ok, d = True, "%d bytes" % len(data)
        except Exception:                                 # noqa: BLE001 - the browser client below decides
            pass
        if not ok:
            ok, d = _download(u, dest + ".part")
        if not ok:
            failed, url = d, u
            continue
        level, why = DF.validate_pdf(dest + ".part", mpn) if name in ("manufacturer", "web search") else ("listed", "")
        if level:                                          # a listing keyed on this MPN (LCSC, distributors) is the part's own sheet
            os.replace(dest + ".part", dest)
            return True, "%s (%s, %s)" % (d, name, level), u
        failed, url = "rejected: " + why, u
        os.remove(dest + ".part")
    return False, failed or detail, url


def fetch(mpns, ds_dir, creds=None, refresh=False, log=print, urls=None):
    """Fetch datasheets for `mpns` into ds_dir and update the manifest; several parts at once (hostlane).
    urls: optional {mpn: url} overrides (a URL the engineer found by hand).
    Returns {mpn: {"file", "sha256", "source", "fetched"} | None}."""
    from .models import credentials
    os.makedirs(ds_dir, exist_ok=True)
    man = load_manifest(ds_dir)
    creds = creds if creds is not None else credentials()

    def one(mpn, say):
        ent = man.get(mpn)
        if ent and not refresh:
            f = os.path.join(ds_dir, ent.get("file", ""))
            if os.path.exists(f) and _sha(f) == ent.get("sha256"):
                return ent
            say(f"    {mpn}: manifest entry stale (file missing or changed) — refetching")
        return _fetch_one(mpn, ds_dir, creds, (urls or {}).get(mpn), say)

    out = _each(sorted(set(m for m in mpns if m)), one, key=_safe_name, log=log)      # same file name: one after the other
    man.update({m: ent for m, ent in out.items() if ent})
    _procs.write_json(manifest_path(ds_dir), man, indent=1, sort_keys=True)
    return out


def _offers(mpn, creds, given):
    """Yield the engineer's URL, the distributors' URLs, then the PDFs behind them: TI hides its PDF behind a distributor redirect
    page, and its own symlink host serves it plainly."""
    import urllib.parse
    from . import sourcing as S
    wrapped = []
    for u in itertools.chain([given] if given else [], S.datasheet_urls(mpn, creds)):
        yield u
        m = re.search(r"gotoUrl=([^&]+)", u or "")
        if m and "ti.com" in u:
            wrapped.append(urllib.parse.unquote(m.group(1)))
    yield from wrapped


def _fetch_one(mpn, ds_dir, creds, given, log):
    """The part's datasheet into ds_dir. -> manifest entry | None."""
    dest = os.path.join(ds_dir, _safe_name(mpn) + ".pdf")
    ok, detail, url = False, "", None
    for url in _offers(mpn, creds, given):
        ok, detail = _download(url, dest)
        if ok:
            break
    if url is None:
        log(f"    {mpn}: no datasheet URL from DigiKey or Mouser; trying LCSC, element14, the manufacturer and a web search")
        detail = "no URL"
    if not ok:
        ok, detail, url = _more_sources(mpn, dest, creds, detail, url, log)
    if not ok:
        log(f"    {mpn}: {detail} ({(url or '')[:60]}) — fetch it in a browser and drop "
            f"it in as {os.path.basename(dest)}")
        return None
    ent = {"file": os.path.basename(dest), "sha256": _sha(dest), "source": url,
           "fetched": time.strftime("%Y-%m-%d")}
    log(f"    {mpn}: {ent['file']} ({detail})")
    return ent


def adopt(ds_dir, files, log=print):
    """Register hand-dropped PDFs: files = {mpn: filename-in-ds_dir}."""
    man = load_manifest(ds_dir)
    for mpn, name in files.items():
        p = os.path.join(ds_dir, name)
        if not os.path.exists(p):
            log(f"    {mpn}: {name} not found in {ds_dir}")
            continue
        man[mpn] = {"file": name, "sha256": _sha(p), "source": "manual",
                    "fetched": time.strftime("%Y-%m-%d")}
        log(f"    {mpn}: registered {name}")
    _procs.write_json(manifest_path(ds_dir), man, indent=1, sort_keys=True)
    return man


# ----------------------------------------------------------------- evidence
def page_text(pdf, pages=None):
    """Text of the given 1-based pages (all when None) via pdftotext, or
    None when pdftotext is unavailable."""
    cmd = ["pdftotext", "-layout"]
    if pages:
        cmd += ["-f", str(min(pages)), "-l", str(max(pages))]
    cmd += [pdf, "-"]
    try:
        r = _procs.run(cmd, capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


_OCR_CACHE = {}


def ocr_text(pdf, pages):
    """OCR of the given 1-based pages (pdftoppm 300 dpi -> tesseract), or None
    when tesseract/pdftoppm is not installed or fails. Memoised."""
    key = (pdf, tuple(pages or ()))
    if key in _OCR_CACHE:
        return _OCR_CACHE[key]
    res = None
    if shutil.which("tesseract") and shutil.which("pdftoppm"):
        import tempfile
        try:
            with tempfile.TemporaryDirectory() as td:
                chunks = []
                for pg in (pages or [1]):
                    base = os.path.join(td, "p%d" % pg)
                    r = _procs.run(["pdftoppm", "-r", "300", "-f", str(pg), "-l", str(pg),
                                    "-png", "-singlefile", pdf, base],
                                   capture_output=True, text=True, timeout=180)
                    if r.returncode != 0 or not os.path.exists(base + ".png"):
                        continue
                    r = _procs.run(["tesseract", base + ".png", "-", "--psm", "11"],
                                   capture_output=True, text=True, timeout=300)
                    if r.returncode == 0:
                        chunks.append(r.stdout)
                res = "\n".join(chunks) if chunks else None
        except (OSError, subprocess.TimeoutExpired):
            res = None
    _OCR_CACHE[key] = res
    return res


def parse_source(src):
    """'datasheets/X.pdf#p3' / 'X.pdf#p3-4' / 'X.pdf' -> (file, [pages])."""
    if not src or not isinstance(src, str):
        return None, []
    m = re.match(r"^(.*?\.pdf)(?:#p(\d+)(?:-(\d+))?)?$", src.strip(), re.I)
    if not m:
        return None, []
    a, b = m.group(2), m.group(3)
    pages = list(range(int(a), int(b or a) + 1)) if a else []
    return m.group(1), pages


def vision_read(rec, ds_dir, pdf_path):
    """A text-less page read from its rendered image, recorded in the project data next to the cite (spec `landpattern.vision`,
    `pinmap_vision`): {"page": "X.pdf#p3", "image": "vision/X-p3.png" (the rendered page, relative to the datasheets dir),
    "read": {what was read}, "date": "2026-11-29", "by": reader, "sha256": of the PDF}.
    -> one line saying so when the record is complete, names a page of `pdf_path`, the image is on disk and the PDF is the
    one that was read; else None (the page stays unverified)."""
    if not isinstance(rec, dict) or not all(rec.get(k) for k in ("page", "image", "read", "date", "sha256")):
        return None
    f, pages = parse_source(rec["page"])
    if not f or not pages or os.path.basename(f) != os.path.basename(pdf_path or ""):
        return None
    if not os.path.isfile(os.path.join(ds_dir or "", rec["image"])) or not os.path.isfile(pdf_path) or _sha(pdf_path) != rec["sha256"]:
        return None
    return f"{rec['page']} read from the rendered page {rec['image']} ({rec.get('by') or 'vision'}, {rec['date']})"


def _norm(x):
    """Compare pin names the way a reader does: case, slashes, dots and
    underscores are typography ('I/O1' == 'IO1', 'N.C.' == 'NC')."""
    x = (x or "").replace("\u2013", "-").replace("\u2212", "-").replace("\u2014", "-")
    return re.sub(r"[^A-Z0-9+\-]", "", x.upper())


def _tokens(text):
    return {_norm(t) for t in _PIN_TOKEN.findall(text or "")} - {""}


def _aliases(name):
    """Pin-name spellings a datasheet may use for a spec name."""
    n = name.upper().strip()
    out = {n, n.replace("_", ""), n.replace("_", "-"), n.replace("~", ""),
           n.rstrip("0123456789") if n[-1:].isdigit() and len(n) >= 2 else n}
    if "_" in n:                      # GND_8, NC_6, IO2_2: the base name
        out.add(n.split("_")[0])
    if n.endswith("_N") or n.endswith("N"):
        out.add(n[:-2] + "-" if n.endswith("_N") else n[:-1] + "-")
    if n.endswith("_P") or n.endswith("P"):
        out.add(n[:-2] + "+" if n.endswith("_P") else n[:-1] + "+")
    if n in ("GND", "GND1", "GND2", "GND10", "GND12", "PGND", "AGND", "DGND"):
        out |= {"GND", "VSS", "V-", "GROUND"}
    if n in ("VCC", "VDD", "VIN", "VBUS", "V+"):
        out |= {"VCC", "VDD", "V+", "VIN"}
    if n == "PAD":
        out |= {"EP", "PAD", "EXPOSED", "THERMAL"}
    if n in ("NC", "N.C."):
        out |= {"NC", "N.C.", "N/C"}
    if n in ("K", "C", "CATHODE"):
        out |= {"K", "CATHODE", "C"}
    if n in ("A", "ANODE"):
        out |= {"A", "ANODE"}
    if n.startswith("COIL"):
        out |= {"COIL", "COIL+", "COIL-", "+", "-"}
    if n in ("S", "S1", "S2", "S3", "SOURCE"):
        out |= {"S", "SOURCE"}
    if n in ("D", "D1", "D2", "DRAIN"):
        out |= {"D", "DRAIN"}
    if n in ("G", "GATE"):
        out |= {"G", "GATE"}
    return {_norm(a) for a in out if _norm(a)}


def _alias_hit(term, text):
    """The printed datasheet term (alternatives split on / , ;) is on the page."""
    flat = re.sub(r"\s+", " ", (text or "").upper())
    alts = [t.strip().upper() for t in re.split(r"[/,;]", term or "") if t.strip()]
    return any(re.search(r"(?<![A-Z0-9])" + re.escape(re.sub(r"\s+", " ", a)) + r"(?![A-Z0-9])", flat)
               for a in alts)


def _match_names(pinmap, txt):
    toks = _tokens(txt)
    flat = _norm(txt)
    found, missing = [], []
    for name in pinmap:
        al = _aliases(name)
        if al & toks or any(len(a) >= 3 and a in flat for a in al):
            found.append(name)
        else:
            missing.append(name)
    return found, missing


def evidence(pinmap, pdf_path, pages, min_ratio=0.8, pin_alias=None, ds_dir=None):
    """Does the cited page carry the pinmap's names? -> (ok, found, missing,
    detail). ok is None when the text could not be read.

    pin_alias {pin name: {"datasheet": printed term, "page": "file.pdf#pN"}}
    maps a board pin name to the term the datasheet prints; the pin is found
    when that term is on its page (default: the cited page). When pdftotext
    finds no text, or too few names, the cited pages are OCRed (tesseract, if
    installed); detail then says "ocr"."""
    if not pinmap:
        return True, [], [], "no pinmap"
    if not pdf_path or not os.path.exists(pdf_path):
        return False, [], sorted(pinmap), "datasheet file missing"
    txt = page_text(pdf_path, pages or None)
    if txt is None:
        return None, [], sorted(pinmap), "pdftotext unavailable or PDF unreadable"
    pg_s = ",".join(map(str, pages)) if pages else "all"
    notes = []
    thin = len(txt.strip()) < 40
    found, missing = ([], sorted(pinmap)) if thin else _match_names(pinmap, txt)
    if len(found) / max(1, len(pinmap)) < min_ratio and pages:
        ot = ocr_text(pdf_path, pages)
        if ot and len(ot.strip()) >= 40:
            f2, m2 = _match_names(pinmap, ot)
            if len(f2) > len(found):
                found, missing = f2, m2
                notes.append("ocr")
            txt = txt + "\n" + ot
        elif ot is None and thin:
            notes.append("ocr unavailable: tesseract not installed or failed")
    if thin and not notes:
        return None, [], sorted(pinmap), ("cited page(s) carry no text (drawing/scan) — "
                                          "verify by eye and cite a text page or the family sheet")
    if thin and "ocr" not in notes:
        return None, [], sorted(pinmap), ("cited page(s) carry no text (drawing/scan; " + notes[0] +
                                          ") — verify by eye and cite a text page or the family sheet")
    for name in list(missing):
        al = (pin_alias or {}).get(name)
        if not al or not al.get("datasheet"):
            continue
        afile, apages = parse_source(al.get("page"))
        if afile:
            cand = [afile, os.path.join(ds_dir or "", os.path.basename(afile))]
            afile = next((p for p in cand if os.path.exists(p)), None)
            atxt = (page_text(afile, apages or None) or "") if afile else ""
            if afile and not _alias_hit(al["datasheet"], atxt):
                o = ocr_text(afile, apages) if apages else None
                if o and _alias_hit(al["datasheet"], o):
                    atxt = o
                    notes.append("ocr")
        else:
            atxt = txt
        if atxt and _alias_hit(al["datasheet"], atxt):
            found.append(name)
            missing.remove(name)
            notes.append("alias %s=%r" % (name, al["datasheet"]))
    ratio = len(found) / max(1, len(pinmap))
    detail = "%d/%d pin names on page(s) %s" % (len(found), len(pinmap), pg_s)
    if notes:
        detail += " (" + "; ".join(dict.fromkeys(notes)) + ")"
    return ratio >= min_ratio, sorted(found), sorted(missing), detail


# ------------------------------------------------------------------- cite
def best_page(pinmap, pdf_path, max_pages=60):
    """(page, ratio, missing) for the page whose text carries the most of the
    pinmap's names — the pin-configuration page, in practice."""
    best = None
    for pg in range(1, max_pages + 1):
        txt = page_text(pdf_path, [pg])
        if txt is None:
            break
        if not txt.strip():
            continue
        ok, found, missing, _ = evidence(pinmap, pdf_path, [pg])
        ratio = len(found) / max(1, len(pinmap))
        if best is None or ratio > best[1]:
            best = (pg, ratio, missing)
        if ratio >= 1.0:
            break
    return best


def cite(spec, ds_dir, mpn_map=None, min_ratio=0.8, only_missing=True, log=print):
    """Fill `pinmap_source` with the datasheet page that backs each pinmap.
    Returns (spec, [(ref, page, ratio, missing)]) — a page below min_ratio
    is reported and NOT written, so a wrong pinmap stays visible."""
    man = load_manifest(ds_dir)
    mpn_map = mpn_map or {}
    report = []
    for c in spec.get("components", []):
        pm = c.get("pinmap")
        if not pm:
            continue
        if only_missing and parse_source(c.get("pinmap_source"))[0]:
            continue
        mpn = c.get("mpn") or mpn_map.get(c.get("ref"))
        ent = man.get(mpn) if mpn else None
        if not ent:
            continue
        pdf = os.path.join(ds_dir, ent["file"])
        bp = best_page(pm, pdf)
        if not bp:
            continue
        pg, ratio, missing = bp
        report.append((c.get("ref"), pg, ratio, missing))
        if ratio >= min_ratio:
            c["pinmap_source"] = f"{ent['file']}#p{pg}"
            log(f"    {c.get('ref')}: {ent['file']}#p{pg} ({ratio:.0%})")
        else:
            log(f"    {c.get('ref')}: best page {pg} carries only {ratio:.0%} of the "
                f"pin names — not cited; missing {', '.join(missing[:6])}")
    return spec, report


def kicad_evidence(pinmap, src, lib_dirs=("/usr/share/kicad/symbols",)):
    """'kicad:<Library>:<Symbol>' -> (ok, why). Pin numbers must exist on the
    symbol and ground/power roles must agree (review.pin_role rules)."""
    from . import review as R
    try:
        _, lib, sym = src.split(":", 2)
    except ValueError:
        return False, f"bad kicad: source {src!r}"
    path = None
    for d in lib_dirs:
        cand = os.path.join(d, lib + ".kicad_sym")
        if os.path.exists(cand):
            path = cand
            break
    if not path:
        return False, f"library {lib} not installed"
    lp = R.lib_pins(path, sym)
    if not lp:
        return False, f"symbol {sym} not in {lib}"
    absent = [str(n) for n in pinmap.values() if str(n) not in lp]
    if absent:
        return False, f"pins {', '.join(absent)} not on {lib}:{sym}"
    for nm, num in pinmap.items():
        rs, rl = R.pin_role(nm), R.pin_role(lp[str(num)])
        if (rs == "GND" and rl not in ("GND", "COMMON")) or (rl == "GND" and rs not in ("GND", "COMMON")) \
                or (rs == "PWR" and rl in ("GND", "COMMON")) or (rl == "COMMON" and rs == "IO"):
            return False, f"pin {num}: spec {nm} vs {lib}:{sym} '{lp[str(num)]}'"
    return True, f"matches {lib}:{sym} ({len(lp)} pins)"


# ---------------------------------------------------------------- spec check
def is_passive(ref, fp="", pins=None):
    """2-terminal passives carry no pin names to verify."""
    r = re.match(r"^[A-Za-z]+", ref or "")
    pfx = r.group(0).upper() if r else ""
    if pfx in ("R", "C", "L", "FB", "D", "BT", "F", "Y") and (pins is None or pins <= 2):
        return True
    return pfx in ("MH", "MK", "H", "TP", "JP", "NT", "LOGO", "G")


def collect_mpns(mpn_map=None, board=None, spec=None):
    """MPNs to fetch datasheets for, without being handed a map: an explicit mpn_map file, else the mpn_map.json found beside the board;
    plus the MPN fields of the board's footprints and the `mpn` of every spec component. Sorted, de-duplicated, "_" keys skipped."""
    import json
    from . import sourcing as S
    found = set()
    path = mpn_map or (S.find_map(board) if board else None)
    if path and os.path.isfile(path):
        found |= {v for k, v in json.load(open(path)).items() if not k.startswith("_") and isinstance(v, str) and v}
    if board and os.path.isfile(board):
        from . import pcbway
        found |= {p["mpn"] for p in pcbway._footprints(open(board, encoding="utf-8").read()) if p.get("mpn")}
    if spec:
        sp = spec if isinstance(spec, dict) else _BD.load_spec(spec)
        found |= {c["mpn"] for c in sp.get("components", []) if isinstance(c.get("mpn"), str) and c["mpn"]}
    return sorted(found)


def spec_check(spec, ds_dir, mpn_map=None, strict=True, log=print):
    """Findings [(level, code, ref, msg)] for a netlist spec dict.
    mpn_map: {ref: mpn} (the spec may also carry 'mpn' per component).
    PINMAP_DOSSIER_MISMATCH (WARN): the part's component dossier (dossier.py) has the pinmap's name on another pad, or disagrees on which pad is ground."""
    from . import dossier as DO
    out = []
    man = load_manifest(ds_dir) if ds_dir else {}
    mpn_map = mpn_map or {}
    pins_of = {}
    for net, conns in (spec.get("nets") or {}).items():
        for ref, pin in conns:
            pins_of.setdefault(ref, set()).add(str(pin))
    for c in spec.get("components", []):
        ref = c.get("ref", "?")
        mpn = c.get("mpn") or mpn_map.get(ref)
        npins = len(pins_of.get(ref, ()))
        passive = is_passive(ref, c.get("fp", ""), npins)
        if c.get("dnp"):
            continue
        if not mpn:
            if not passive or c.get("value", "").lower() in ("", "?", "tbd"):
                out.append(("FAIL", "MPN_MISSING", ref,
                            f"{ref} ({c.get('value', '')}): no manufacturer part number"))
            continue
        ent = man.get(mpn)
        if not ent:
            fn = ds_file_for_mpn(ds_dir, mpn)
            ent = {"file": fn} if fn else None
        f = os.path.join(ds_dir, ent["file"]) if (ent and ds_dir) else None
        if not ent or not f or not os.path.exists(f):
            # a 2-terminal passive with an MPN is identified; its datasheet is
            # wanted (WARN), an active part's is required (FAIL)
            out.append(("FAIL" if (strict and not passive) else "WARN", "DATASHEET_MISSING", ref,
                        f"{ref} {mpn}: no datasheet on disk (fluxplace datasheets, "
                        f"or drop the PDF into {ds_dir or 'the datasheets dir'})"))
        pinmap = c.get("pinmap")
        is_conn = re.match(r"^J\d", ref or "") is not None
        if not pinmap and not passive and npins > 2 and not is_conn:
            out.append(("FAIL" if strict else "WARN", "PINMAP_MISSING", ref,
                        f"{ref} {mpn}: {npins} pins used and no pinmap — pin numbers "
                        f"without names cannot be checked against the datasheet"))
            continue
        if pinmap and passive and npins <= 2:
            continue                      # polarity of a 2-pin part: symbol convention
        if pinmap:
            src = c.get("pinmap_source")
            if isinstance(src, str) and src.startswith("kicad:"):
                # evidence = the KiCad official library symbol (datasheet-derived,
                # reviewed): every spec pin number must exist there with a
                # compatible role. The datasheet must still be on disk.
                okk, why = kicad_evidence(pinmap, src)
                if not okk:
                    out.append(("FAIL" if strict else "WARN", "PINMAP_EVIDENCE_WEAK", ref,
                                f"{ref} {mpn}: {why}"))
                continue
            sfile, pages = parse_source(src)
            if sfile:
                cand = [sfile, os.path.join(ds_dir or "", os.path.basename(sfile)),
                        os.path.join(os.path.dirname(ds_dir or ""), sfile)]
                sfile = next((p for p in cand if os.path.exists(p)), None)
            if not sfile and ent and f and os.path.exists(f):
                sfile, pages = f, []
                if src:
                    out.append(("INFO", "PINMAP_SOURCE_PROSE", ref,
                                f"{ref}: pinmap_source is prose, checked against the "
                                f"whole datasheet instead"))
            if not sfile:
                out.append(("FAIL" if strict else "WARN", "PINMAP_EVIDENCE_WEAK", ref,
                            f"{ref} {mpn}: pinmap has no datasheet to check against"))
                continue
            dos = DO.load(mpn, ent.get("sha256")) if ent and ent.get("sha256") and not is_conn else None
            bad = DO.pinmap_mismatches(pinmap, dos) if dos else []
            if bad:
                out.append(("WARN", "PINMAP_DOSSIER_MISMATCH", ref,
                            f"{ref} {mpn}: the component dossier ({dos['file']}) disagrees: "
                            + "; ".join(f"pad {pd}: spec {n}, {why}" for n, pd, why in bad[:6])))
            ok, found, missing, detail = evidence(pinmap, sfile, pages,
                                                  pin_alias=c.get("pin_alias"), ds_dir=ds_dir)
            seen = vision_read(c.get("pinmap_vision"), ds_dir, sfile) if ok is None else None
            if seen:
                out.append(("INFO", "PINMAP_EVIDENCE_VISION", ref, f"{ref} {mpn}: pinmap on a text-less page, {seen}"))
            elif ok is None:
                out.append(("WARN", "PINMAP_EVIDENCE_UNREADABLE", ref,
                            f"{ref} {mpn}: {detail}"))
            elif not ok:
                out.append(("FAIL" if strict else "WARN", "PINMAP_EVIDENCE_WEAK", ref,
                            f"{ref} {mpn}: {detail}; not found: {', '.join(missing[:8])}"))
    return out

# What clears each document fault; the refusal line names it, because the
# finding itself scrolls away or is cut by a caller that keeps only the last line.
_CURE = {
    "MPN_MISSING": "give the part an mpn",
    "DATASHEET_MISSING": "put its datasheet in the datasheet folder",
    "PINMAP_MISSING": "add a pinmap with its pinmap_source",
    "PINMAP_EVIDENCE_WEAK": "cite the page that prints the pin names in pinmap_source, "
                            "or map a differently printed name with pin_alias",
}


def refusal(fails):
    """The one-line reason `schematic` stops with: how many parts, which fault
    on which part, and what clears it. fails = [("FAIL", code, ref, msg)]."""
    by = {}
    for _lvl, code, ref, _msg in fails:
        refs = by.setdefault(code, [])
        if ref not in refs:
            refs.append(ref)
    n = len({ref for _lvl, _code, ref, _msg in fails})
    why = "; ".join("%s on %s%s: %s" % (
        code, ", ".join(map(str, refs[:6])),
        " and %d more" % (len(refs) - 6) if len(refs) > 6 else "",
        _CURE.get(code, "see the finding above")) for code, refs in by.items())
    return ("schematic: refusing to generate — %d part(s) fail the document check. %s. "
            "(--undocumented overrides.)" % (n, why))


_TEMP_LINE = re.compile(
    r"(?:operating|ambient|working|functional)[^\n]{0,80}?temp(?:erature|\.)?[^\n]{0,140}?"
    r"(-\s?\d{1,3}|\b0)\s*(?:°\s*C|C\b|℃)?\s*(?:to|~|\.\.\.?|…|–|-|—|/)\s*\+?\s?(\d{1,3})\s*(?:°\s*C|C\b|℃)",
    re.I)


def datasheet_temp(pdf):
    """Operating-temperature range printed in the datasheet, as
    ((lo, hi), line) or None. The distributor's parametric field is a
    transcription; the sheet is the rating. DigiKey listed Omron's G6K
    relay at -40..+85 C while Omron's own sheet says 'Ambient operating
    temperature -40 to 70 C' — the review believed DigiKey (D70x)."""
    try:
        text = page_text(pdf) or ""
    except Exception:
        return None
    text = text.replace("−", "-").replace("\u2013", "-")
    best = None
    for m in _TEMP_LINE.finditer(text):
        try:
            lo = float(m.group(1).replace(" ", ""))
            hi = float(m.group(2))
        except ValueError:
            continue
        if lo >= hi or hi > 260 or lo < -100:
            continue
        line = text[max(0, m.start() - 10):m.end()].strip().replace("\n", " ")
        if "storage" in line.lower() or "junction" in line.lower():
            continue
        cand = ((lo, hi), line)
        # keep the NARROWEST range: the product's operating rating, not a
        # test-condition or a storage range that slipped past the filter
        if best is None or (hi - lo) < (best[0][1] - best[0][0]):
            best = cand
    return best
