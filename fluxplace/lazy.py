"""A heavy module that is imported at its first use, not when the module naming it is imported.

    pcbnew = lazy.module("pcbnew", globals())
    np = lazy.module("numpy", globals(), "np")

A command that never touches the name never pays for the import (pcbnew: 0.3 s, numpy: 0.1 s)."""
import importlib


class Later:
    """Stands in for module `name` under `alias` in `scope` and puts the real module there at the first use."""

    def __init__(self, name, scope, alias):
        self.__dict__.update(_name=name, _scope=scope, _alias=alias)

    def _load(self):
        mod = importlib.import_module(self._name)
        if self._scope.get(self._alias) is self:
            self._scope[self._alias] = mod
        return mod

    def __getattr__(self, key):
        return getattr(self._load(), key)

    def __setattr__(self, key, value):
        setattr(self._load(), key, value)

    def __delattr__(self, key):
        delattr(self._load(), key)

    def __repr__(self):
        return f"<module {self._name!r}, not imported yet>"


def module(name, scope, alias=None):
    return Later(name, scope, alias or name)
