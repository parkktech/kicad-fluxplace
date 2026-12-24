"""Keep the compiled form of KiCad's pcbnew.py in the fluxplace cache.

The package installs pcbnew.py (1 MB) in a folder only root can write, often without its __pycache__ file. Python then
compiles it again in every process that imports it: about 0.2 s each time. install() makes that one import use a
bytecode file in the fluxplace cache. The source file stays the authority: Python compares its time and size as always.
"""
import importlib.machinery as machinery
import importlib.util
import os
import sys

MODULE = "pcbnew"


def cache_dir():
    base = os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    return os.path.join(base, "pycache")


class _CachedLoader(machinery.SourceFileLoader):
    def get_code(self, fullname):
        before, sys.pycache_prefix = sys.pycache_prefix, cache_dir()
        try:
            return super().get_code(fullname)
        finally:
            sys.pycache_prefix = before


def _python_cannot_cache(source):
    """Python has no bytecode for this source and cannot write one."""
    if sys.pycache_prefix or sys.dont_write_bytecode:
        return False
    return not os.path.exists(importlib.util.cache_from_source(source)) and not os.access(os.path.dirname(source), os.W_OK)


class _Finder:
    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != MODULE:
            return None
        spec = machinery.PathFinder.find_spec(name, path)
        if spec and type(spec.loader) is machinery.SourceFileLoader and _python_cannot_cache(spec.origin):
            spec.loader = _CachedLoader(name, spec.origin)
        return spec


def install():
    if _Finder not in sys.meta_path:
        sys.meta_path.insert(0, _Finder)
