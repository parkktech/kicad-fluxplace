"""Keep the compiled form of KiCad's pcbnew.py in the fluxplace cache.

The package installs pcbnew.py (1 MB) in a folder only root can write, often without its __pycache__ file. Python then
compiles it again in every process that imports it: about 0.2 s each time. install() makes that one import use a
bytecode file in the user's own fluxplace cache. Every KiCad build has its own folder there, named by the time and size of
the module and of the compiled library beside it, and Python compares the source's time and size as always. A cache file that
is missing, out of date or does not load is passed over and the module compiled. There is no checksum, as in Python's own
cache: a file that is damaged but still loads is not noticed.
"""
import hashlib
import importlib.machinery as machinery
import importlib.util
import os
import sys

MODULE = "pcbnew"


def cache_dir():
    base = os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    return os.path.join(base, "pycache")


def _build(source):
    """Names the installed KiCad build without starting it."""
    library = os.path.join(os.path.dirname(source), "_" + MODULE)
    stamps = []
    for p in [source] + [library + suffix for suffix in machinery.EXTENSION_SUFFIXES]:
        if os.path.exists(p):
            st = os.stat(p)
            stamps.append((p, st.st_mtime_ns, st.st_size))
    return hashlib.sha1(repr(stamps).encode()).hexdigest()[:12]


class _CachedLoader(machinery.SourceFileLoader):
    def get_code(self, fullname):
        before = sys.pycache_prefix
        try:
            sys.pycache_prefix = os.path.join(cache_dir(), _build(self.path))
            return super().get_code(fullname)
        except Exception:                               # noqa: BLE001 - a damaged cache file must not stop the import
            return self.source_to_code(self.get_data(self.path), self.path)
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
