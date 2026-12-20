"""[sourcing] distributors: a source the project does not name is never asked, and its cached rows are not used."""
import time

from fluxplace import dsfetch, models, redact, sourcing as S

KEYS = {"DIGIKEY_CLIENT_ID": "a", "DIGIKEY_CLIENT_SECRET": "b", "MOUSER_API_KEY": "c", "NEXAR_CLIENT_ID": "d", "NEXAR_CLIENT_SECRET": "e", "ELEMENT14_API_KEY": "f"}


def test_only_the_named_distributors_have_keys(monkeypatch):
    monkeypatch.delenv("FLUXPLACE_DISTRIBUTORS", raising=False)
    monkeypatch.setattr(models, "_credentials", lambda: dict(KEYS))
    redact.configure({})
    assert models.credentials() == KEYS
    redact.configure({"sourcing": {"distributors": ["Mouser", "element14"]}})
    try:
        assert set(models.credentials()) == {"MOUSER_API_KEY", "ELEMENT14_API_KEY"} and not redact.asks("lcsc")
        monkeypatch.setattr(dsfetch, "_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
        assert dsfetch._lcsc_codes("ABC12345") == []
        monkeypatch.setenv("FLUXPLACE_DISTRIBUTORS", "digikey")
        assert set(models.credentials()) == {"DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET"}
        monkeypatch.setenv("FLUXPLACE_DISTRIBUTORS", "")
        assert models.credentials() == {}
    finally:
        redact.configure({})


def test_a_cached_row_of_another_distributor_is_not_used(monkeypatch, tmp_path):
    monkeypatch.setenv("FLUXPLACE_DISTRIBUTORS", "mouser")
    monkeypatch.setattr(models, "_credentials", lambda: dict(KEYS))
    row = [900, "Active", 0.1, "Maker", "desc", None]
    S.cache_save(S.CACHE_NAME, str(tmp_path), {"P1": {"_t": time.time(), "dk": row, "mo": None}})
    rep, _n = S._check({"P1": ["U1"]}, cache_dir=str(tmp_path), log=lambda m: None)
    assert rep["P1"]["digikey"] is None and rep["P1"]["verdict"] != "OK"
