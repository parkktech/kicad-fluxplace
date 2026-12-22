from datetime import date

from fluxplace import qualification as Q


def test_derating_and_compatibility():
    spec = dict(qualification=dict(pinout={"1": "A"}, polarity="positive", max_mm=dict(z=1),
                limits=dict(voltage=dict(min=0, max=9, unit="V", factor=.8))))
    part = dict(manufacturer="M", source="sheet", lifecycle="active", ratings=dict(
                voltage=dict(min=0, max=10, unit="V", page=3)))
    issues, margins = Q.qualify(spec, part)
    assert len(issues) == 4 and margins["voltage"] == -1
    assert Q.qualify({}, dict(lifecycle="Obsolete"))[0]


def test_aggregate_before_price_and_exclude_stale():
    offer = dict(source="vendor", as_of=date.today().isoformat(), mpn="X", stock=10,
                 usd=[[1, 2], [10, 1]], assembly_usd=2)
    part = dict(mpn="X", source="sheet", manufacturer="M", lifecycle="active", package="A",
                footprint="B", offers=[dict(offer, stock=9), offer])
    specs = [dict(ref=r, mpn="X", qualification=dict(package="A")) for r in ("U1", "U2")]
    result = Q.shortlist(specs, dict(U1=part, U2=part), "U1", dict(quantity=5, max_age_days=1))
    assert result["required"] == 10
    assert result["offers"][0]["usd"] == 12 and not result["offers"][0]["issues"]
    assert result["offers"][1]["issues"] == ["insufficient stock"]


def test_unverified_alternative_is_never_clean():
    spec = dict(ref="U1", mpn="X", qualification=dict(package="P"))
    alt = dict(mpn="Y", offers=[dict(usd=[[1]])])
    rows = Q.shortlist([spec], {"U1": dict(mpn="X", alternatives=[alt])}, "U1",
                       dict(quantity=1, max_age_days=2), {})["offers"]
    reasons = next(r["issues"] for r in rows if r["mpn"] == "Y")
    assert {"unpriced", "unverified datasheet or land pattern", "incomplete substitution contract"} <= set(reasons)
