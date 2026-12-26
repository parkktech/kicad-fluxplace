"""LCSC / JLCPCB stock — the availability that matters for a China build.

DigiKey and Mouser stock says a part can be bought in the US. A board
assembled in Shenzhen is populated from LCSC (JLCPCB's parts library, and
what PCBWay's buyers reach for first). A part with 50k at DigiKey and 0 at
LCSC is an import, a delay and a substitution risk on the assembly line.

Data: JLCPCB's own parts endpoint (the one its SMT order page uses), fetched
with a browser TLS fingerprint — LCSC code, live stock, basic/extended tier,
price, minimum buy. LCSC's own site refuses scripts and the community
jlcsearch mirror is stale. Matching is by manufacturer part number with the
same normalisation the DigiKey/Mouser gate uses; a match on a different
package suffix is rejected (SI7155DP-T1-GE3-HXY is not SI7155DP-T1-GE3).

Grades (per part, `need` units):
  CN_OK      stock >= need
  CN_LOW     0 < stock < need
  CN_NONE    catalogued at LCSC, 0 stock   (order-in / consign)
  CN_ABSENT  not in the JLCPCB library at all  (consign, or pick another part)
"""
import os
import re
import time

from .hostlane import lane as _lane
from .sourcing import _same_part

__all__ = ["lookup", "grade", "check"]

_API = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
_MIN_INTERVAL = 0.6
_last = [0.0]
CACHE_TTL = 24 * 3600


def lookup(mpn, timeout=30, by_code=False):
    """Best exact JLCPCB/LCSC match for an MPN, or None. Uses JLCPCB's own
    parts endpoint (curl_cffi, browser fingerprint): the community jlcsearch
    mirror reported 22 units for a 10k resistor JLCPCB holds 14.6 million of
    (measured 2026-09-03). 'JLCPCB Assembly' pseudo-listings (0 stock,
    minimum-buy placeholders) are skipped when a real listing exists.
    Raises on transport error."""
    with _lane(_API):
        return _lookup(mpn, timeout, by_code)


def _lookup(mpn, timeout, by_code):
    from curl_cffi import requests as cffi
    wait = _MIN_INTERVAL - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    r = cffi.post(_API, json={"currentPage": 1, "pageSize": 10, "keyword": mpn,
                              "firstSortName": "", "secondSortName": "", "componentBrand": "",
                              "componentSpecification": "", "componentAttributes": [],
                              "searchSource": "search"},
                  impersonate="chrome", timeout=timeout,
                  headers={"Content-Type": "application/json"})
    if r.status_code != 200:
        raise RuntimeError("JLCPCB HTTP %s" % r.status_code)
    d = r.json()
    lst = ((d.get("data") or {}).get("componentPageInfo") or {}).get("list") or []
    if not isinstance((d.get("data") or {}).get("componentPageInfo", {}).get("list"), list):
        raise ValueError("Malformed JLCPCB response")
    rows = []
    for c in lst:
        ok, exact = _same_part(c.get("componentModelEn") or "", mpn)
        if by_code:
            ok = exact = c.get("componentCode") == mpn
        if not ok:
            continue
        if c.get("stockCount") is None:
            raise ValueError("Unknown JLCPCB stock")
        rows.append({"tiers": c.get("componentPrices") or [], "library": c.get("componentLibraryType"),
                     "lcsc": c.get("componentCode"), "mfr": c.get("componentModelEn"),
                     "brand": c.get("componentBrandEn"), "stock": int(c.get("stockCount") or 0),
                     "basic": c.get("componentLibraryType") == "base",
                     "preferred": bool(c.get("preferredComponentFlag")),
                     "price": ((c.get("componentPrices") or [{}])[0]).get("productPrice"),
                     "package": c.get("componentSpecificationEn"), "exact": exact,
                     "min_buy": c.get("minPurchaseNum"),
                     "datasheet": c.get("dataManualUrl") or c.get("dataManualOfficialLink") or "",
                     "pseudo": (c.get("componentBrandEn") or "").lower().startswith("jlcpcb")})
    best = _best(rows)
    # JLCPCB's keyword search is literal about hyphens: "RJHSE-5380" finds
    # only the -010-T reel listing (0 stock) while "RJHSE5380" holds 1349.
    # Re-ask without punctuation when the first answer is thin.
    bare = re.sub(r"[-_./ ]", "", mpn)
    if not by_code and bare != mpn and (best is None or not best["exact"] or best["stock"] == 0):
        alt = lookup(bare, timeout=timeout) if bare else None
        if alt and (best is None or alt["stock"] > best["stock"]):
            best = alt
    return best


def _best(rows):
    if not rows:
        return None
    real = [x for x in rows if not x["pseudo"]] or rows
    exact = [x for x in real if x["exact"]] or real
    return max(exact, key=lambda x: x["stock"])


def grade(row, need):
    if row is None:
        return "CN_ABSENT"
    if row["stock"] >= need:
        return "CN_OK"
    if row["stock"] > 0:
        return "CN_LOW"
    return "CN_NONE"


NEG_TTL = 3600           # a failed lookup is remembered this long (s): an outage costs one try per hour, not one per part per run
CACHE_NAME = ".lcsc_cache.json"


def _why(e):
    """The reason a lookup could not run, in words the finding can carry."""
    if isinstance(e, ImportError):
        return "curl_cffi is not installed (pip install curl_cffi)"
    return f"{type(e).__name__}: {str(e)[:80]}"


def check(mpns, need=100, cache_path=None, refresh=False, log=print, budget=None, by_code=False):
    """{mpn: {"grade", "row", "why"?}} with a 24 h cache shared across boards and runs (sourcing.cache_load/save, per-MPN `_t`).
    Grade "ERR" = not looked up: `why` says the reason ("lookup budget spent" is retried first on the next run, never cached;
    a transport failure is remembered NEG_TTL; a missing curl_cffi stops the pass at once, one reason for every part).
    budget = total seconds for live lookups (default `[parts] lookup_budget_s`; 0 = none). need defaults to 100: a China
    assembly run wants a margin, not the 10 units a prototype needs."""
    from . import sourcing as S
    cache_dir = os.path.dirname(cache_path) if cache_path else None
    cache = S.cache_load(CACHE_NAME, cache_dir)
    if budget is None:
        budget = float(S._redact_setting("lookup_budget_s"))
    t0, out, fatal, done = time.time(), {}, None, 0

    def err(why):
        return {"grade": "ERR", "row": None, "why": why}

    for mpn in sorted(set(m for m in mpns if m)):
        key = "code:" + mpn if by_code else mpn
        hit = None if refresh else cache.get(key)
        age = time.time() - (hit or {}).get("_t", 0)
        if hit and hit.get("_neg") and 0 <= age < NEG_TTL:
            out[mpn] = err(hit.get("why") or "cached failure")
            continue
        if hit and not hit.get("_neg") and 0 <= age < CACHE_TTL and (not by_code or "tiers" in (hit.get("row") or {})):
            out[mpn] = {"grade": grade(hit.get("row"), need), "row": hit.get("row")}
            continue
        if fatal:
            out[mpn] = err(fatal)
            continue
        if budget and time.time() - t0 > budget:
            out[mpn] = err("lookup budget spent")   # not cached: the next run starts here
            continue
        done += 1
        if done % 10 == 0 and cache_path:
            S.cache_save(CACHE_NAME, cache_dir, cache)
        try:
            row = lookup(mpn, by_code=True) if by_code else lookup(mpn)
        except ImportError as e:
            fatal = _why(e)
            log(f"    ! LCSC lookups stopped: {fatal}")
            out[mpn] = err(fatal)
            continue
        except Exception as e:
            log(f"    ! LCSC {mpn}: {e}")
            why = _why(e)
            cache[key] = {"_t": time.time(), "_neg": True, "why": why, "row": None}
            out[mpn] = err(why)
            continue
        cache[key] = {"_t": time.time(), "row": row}
        out[mpn] = {"grade": grade(row, need), "row": row}
    left = sum(1 for r in out.values() if r.get("why") == "lookup budget spent")
    if left:
        log(f"    lcsc: lookup budget {budget:g} s spent, {left} part(s) UNCHECKED (rerun continues from the cache)")
    S.cache_save(CACHE_NAME, cache_dir, cache)
    for part, result in out.items():
        saved = cache.get("code:" + part if by_code else part, {})
        if not result.get("why") or saved.get("why") == result["why"]:
            result["checked"] = saved.get("_t")
    return out


def price(row, need):
    """Price the purchasable quantity. Gaps and old single-price caches are unknown."""
    import math
    tiers = sorted(row.get("tiers") or [], key=lambda t: int(t["startNumber"]))
    minimum = max(int(row.get("min_buy") or 1), int(tiers[0]["startNumber"]) if tiers else 1)
    buy = max(need, minimum)
    unit = None
    for tier in tiers:
        end = int(tier.get("endNumber") or 0)
        if int(tier["startNumber"]) <= buy and (end <= 0 or buy <= end):
            value = float(tier.get("productPrice") or 0)
            if math.isfinite(value) and value > 0:
                unit = value
    return dict(stock=row.get("stock"), moq=minimum, buy=buy, unit=unit,
                ext=round(unit * buy, 8) if unit else None, note="" if unit else "unpriced")


def selected(cons):
    profiles = (cons or {}).get("fab", {}).get("profile", [])
    src = (cons or {}).get("sourcing", {})
    return bool(src.get("consign") or src.get("china") or src.get("buy") == "lcsc" or src.get("lcsc")
                or any(str(p).lower().startswith("jlcpcb") for p in
                       (profiles if isinstance(profiles, list) else [profiles])))


def need_for(count, boards, src):
    from decimal import Decimal, ROUND_CEILING
    spare = Decimal(str(src.get("cn_spare_percent", 20)))
    loss = src.get("cn_loss", 5)
    minimum = src.get("cn_need", 0)
    if (not spare.is_finite() or spare < 0 or type(boards) is not int or boards < 1
            or any(type(v) is not int or v < 0 for v in (minimum, loss))):
        raise ValueError("Invalid build quantity or sourcing allowance")
    return max(minimum, int((count * boards * (1 + spare / 100)).to_integral_value(rounding=ROUND_CEILING)) + loss)


def evaluate(mpn, code, hit, need, src):
    row = hit.get("row") or {}
    result = dict(mpn=mpn, code=code, need=need, checked=hit.get("checked"), stock=row.get("stock"),
                  unit=None, ext=None, kind="unknown", result="unknown", why=hit.get("why", "not checked"))
    if not code and not mpn:
        result.update(result="missing", why="no MPN")
        return result
    if hit.get("grade") == "ERR":
        return result
    if hit.get("grade") == "CN_ABSENT":
        result.update(result="missing", why="not catalogued")
        return result
    if not row or row.get("lcsc") != code or not re.fullmatch(r"C[0-9]+", code or "") or row.get("pseudo"):
        return result

    def norm(s):
        return re.sub(r"\s+", "", s or "").casefold()

    model = norm(row.get("mfr"))
    if not mpn or not model or model not in {norm(mpn), norm(src.get("cn_alias", {}).get(mpn))}:
        result.update(result="wrong model", why="listed as " + str(row.get("mfr")))
        return result
    kind = ("basic" if row.get("basic") else "preferred" if row.get("preferred") else
            "extended" if row.get("library") == "expand" else "unknown")
    try:
        offer = price(row, need)
    except (TypeError, KeyError, ValueError, OverflowError):
        result["why"] = "invalid price tiers"
        return result
    result.update(offer, need=offer["buy"], kind=kind)
    if type(row.get("stock")) is not int or row["stock"] < 0:
        result["why"] = "stock unknown"
    elif row["stock"] < result["need"]:
        result.update(result="short", why="insufficient stock")
    elif not result["checked"]:
        result["why"] = "no lookup time"
    elif not offer["unit"] or kind == "unknown":
        result["why"] = "price or class unavailable"
    else:
        result.update(result="OK", why="")
    return result


class Batch:
    """Share a request budget across discovery and exact-code confirmation."""
    def __init__(self, log=print, refresh=False, cache_path=None):
        from . import sourcing
        seconds = float(sourcing._redact_setting("lookup_budget_s"))
        self.deadline = time.time() + seconds if seconds else None
        self.options = dict(log=log, refresh=refresh, cache_path=cache_path)
        self.found = {}

    def __call__(self, terms, need, by_code=False):
        left = max(1e-9, self.deadline - time.time()) if self.deadline else 0
        hits = check(terms, need=need, by_code=by_code, budget=left, **self.options)
        if not by_code:
            self.found.update(hits)
        return hits


def order(parts, picks, cons, batch, distributors=None):
    """One procurement line per MPN and assigned source. No automatic substitution."""
    from . import sourcing
    src = cons.get("sourcing", {})
    boards = cons.get("bom", {}).get("quantity_target", 1)
    groups = {}
    for ref, p in parts.items():
        if p["dnp"] or p["excl_bom"] or p.get("excl_pos"):
            continue
        code, why = picks[ref]
        groups.setdefault((p["mpn"], code, why.startswith("consigned by constraints")), []).append(ref)
    codes = {code for _, code, _ in groups if re.fullmatch(r"C[0-9]+", code or "")}
    hits = batch(sorted(codes), 1, by_code=True) if batch and codes else {}
    rows = []
    for (mpn, code, consign), refs in groups.items():
        need = need_for(len(refs), boards, src)
        line = evaluate(mpn, code, hits.get(code, {}), need, src)
        line["refs"] = sorted(refs)
        if consign:
            if distributors is None:
                saved = sourcing.cache_load(sourcing.CACHE_NAME).get(mpn, {})
                other = {} if saved.get("_neg") else dict(digikey=saved.get("dk"), mouser=saved.get("mo"),
                                                            checked=saved.get("_t"))
            else:
                other = distributors.get(mpn, {})
            line.update(consignment(mpn, need, other))
        elif not code and batch:
            term = src.get("cn_alias", {}).get(mpn, mpn)
            hit = getattr(batch, "found", {}).get(term, {})
            line.update(checked=hit.get("checked"), why=picks[refs[0]][1])
            if not mpn or hit.get("grade") == "CN_ABSENT":
                line["result"] = "missing"
        elif code:
            line["why"] = hits.get(code, {}).get("why", line["why"])
        rows.append(line)
    # Two MPNs mapped to one C-number must not spend the same stock twice.
    for code in codes:
        same = [r for r in rows if r["code"] == code]
        if len(same) > 1:
            for r in same:
                if r["result"] == "OK":
                    r.update(result="unknown", why="conflicting MPNs share one C-number")
    return sorted(rows, key=lambda r: -(r["ext"] or 0)), hits


def describe(rows, boards, src):
    from collections import Counter
    counts = Counter(r["result"] for r in rows)
    extended = len({r["code"] for r in rows if r["kind"] == "extended"})
    fee = src.get("cn_extended_fee")
    if fee is not None and not 0 <= fee < float("inf"):
        raise ValueError("Invalid extended fee")
    total = sum(r["ext"] or 0 for r in rows) + extended * (fee or 0)
    lines = ["Refs | MPN | Code | Class | Need | Stock | Unit USD | Line USD | Result | Checked UTC | Detail"]
    for r in rows:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["checked"])) if r["checked"] else "unknown"
        fields = [r[k] for k in ("mpn", "code", "kind", "need", "stock", "unit", "ext", "result")]
        lines.append(" | ".join([",".join(r["refs"]), *["?" if x is None else str(x) for x in fields], when, r["why"]]))
    lines.append(f"Extended {extended}, fees " + ("not included" if fee is None else f"USD {extended*fee:.2f}"))
    lines.append("  ".join(f"{k} {counts[k]}" for k in ("short", "missing", "wrong model", "unknown")))
    if rows and all(r["ext"] is not None for r in rows):
        lines.append(f"Components USD {total:.4f} build, {total/boards:.4f} per board")
    else:
        lines.append("Components build and per-board price unknown")
    if counts["OK"] != len(rows):
        lines.append("Owner options: buy at DigiKey or Mouser and consign, wait, or approve a different part.")
    return lines


def _plain(mpn):
    """An MPN without case, spaces and hyphens: distributors list RJHSE-5384 as RJHSE5384."""
    return re.sub(r"[\s-]", "", mpn).casefold()


def consignment(mpn, need, evidence):
    """Require a fresh distributor row including the actual catalog MPN and quantity breaks."""
    import math
    from . import sourcing
    checked = evidence.get("checked")
    result = dict(kind="consigned", result="unknown", why="missing or stale distributor timestamp")
    if (type(checked) not in (float, int) or not math.isfinite(checked)
            or not 0 <= time.time() - checked < sourcing.CACHE_TTL):
        return result
    result.update(checked=checked, why="no exact distributor listing with price breaks")
    available, short = [], []
    for name in ("digikey", "mouser"):
        data = evidence.get(name)
        if not isinstance(data, (tuple, list)) or len(data) < 7 or not data[5]:
            continue
        stock, lifecycle, _, _, variant, tiers, listed = data[:7]
        if not mpn or not isinstance(listed, str) or _plain(listed) != _plain(mpn) or variant:
            continue
        if type(stock) is not int or stock < 0 or not lifecycle or lifecycle == "?":
            continue
        if any(b in str(lifecycle).lower() for b in sourcing.BAD):
            continue
        try:
            if not all(type(q) is int and q > 0 and type(u) in (float, int)
                       and math.isfinite(u) and u > 0 for q, u in tiers):
                continue
            unit, minimum = sourcing.unit_price_at(tiers, need)
        except (ValueError, TypeError, OverflowError):
            continue
        buy = max(need, minimum)
        option = dict(source=name, stock=stock, need=buy, unit=unit, ext=round(unit * buy, 8))
        (available if stock >= buy else short).append(option)
    if available or short:
        best = min(available or short, key=lambda r: r["ext"])
        result.update(best, result="OK" if available else "short", why=best["source"] + " " + mpn)
    return result
