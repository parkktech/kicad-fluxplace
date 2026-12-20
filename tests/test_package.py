"""The package says one thing about itself: one version, no link to a release that does not exist, every data file shipped."""
import json
import os
import re
import tomllib

import fluxplace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_one_version():
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as fh:
        pj = tomllib.load(fh)
    assert "version" not in pj["project"] and pj["tool"]["setuptools"]["dynamic"]["version"]["attr"] == "fluxplace.__version__"
    with open(os.path.join(ROOT, "metadata.json")) as fh:
        vs = json.load(fh)["versions"]
    assert vs[0]["version"] == fluxplace.__version__ and re.fullmatch(r"\d+\.\d+\.\d+", fluxplace.__version__)
    for v in vs:                                  # a download link comes with a release, and a release has a checksum
        assert ("download_url" in v) == ("download_sha256" in v), v["version"]


def test_python_floor_and_package_data():
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as fh:
        pj = tomllib.load(fh)
    assert tuple(map(int, re.findall(r"\d+", pj["project"]["requires-python"]))) >= (3, 11)      # tomllib
    pats = pj["tool"]["setuptools"]["package-data"]["fluxplace"]
    import fnmatch
    base = os.path.join(ROOT, "fluxplace")
    other = [os.path.relpath(os.path.join(d, f), base) for d, _s, fs in os.walk(base) if "__pycache__" not in d for f in fs if not f.endswith((".py", ".pyc"))]
    assert [f for f in other if not any(fnmatch.fnmatch(f, p) for p in pats)] == []
    subs = [d for d in os.listdir(base) if os.path.isfile(os.path.join(base, d, "__init__.py"))]
    assert all(f"fluxplace.{d}" in pj["tool"]["setuptools"]["packages"] for d in subs), subs
