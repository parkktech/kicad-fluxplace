"""Part references against glob lists. A name without a wildcard is looked up, not compared with every part: a rule file
with a thousand named parts on a board with thousands of parts was millions of comparisons each time the rules were read."""
import fnmatch
import os

_WILD = frozenset("*?[")
_EXACT = os.path.normcase("A") == "A"      # names differ by case here, so a plain name matches only itself


def select(refs, globs, case=False):
    """the set of `refs` (dict, set or list of str) that match any of `globs`; same answer as fnmatch.fnmatch for each pair
    (`case`: as fnmatch.fnmatchcase)."""
    names = refs if isinstance(refs, (dict, set, frozenset)) else set(refs)
    out = set()
    for g in globs:
        if (_EXACT or case) and not (_WILD & set(g)):
            if g in names:
                out.add(g)
        elif _EXACT or not case:
            out.update(fnmatch.filter(names, g))
        else:
            out.update(r for r in names if fnmatch.fnmatchcase(r, g))
    return out
