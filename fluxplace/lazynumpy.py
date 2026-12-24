"""numpy, imported at its first use: `from .lazynumpy import np`.

For modules the command-line parser imports. Loading numpy costs about 60 ms, and most commands never touch it.
"""


class _Numpy:
    def __getattr__(self, name):              # called only for a name not seen before; after that it is a plain attribute
        import numpy
        value = getattr(numpy, name)
        setattr(self, name, value)
        return value


np = _Numpy()
