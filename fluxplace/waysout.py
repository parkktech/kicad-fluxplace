"""`[flow.autoroute] keep_ways_out = true` (with `start`): an open pin that has a way to another layer keeps it.

The router takes over what leads from pin to pin and cuts loose ends off, and a net it gives up loses all it had.  So the via of a pin
that `free-pins` or a hand had got out of a dense place was gone before the search began, others took the ground, and the pin was shut
in again.  Here the stub and via of such a pin are fixed copper during the run, a part of the pin: the search starts from any layer.
Afterwards they are free copper again, and those that no way uses are taken out."""
import collections
import os
import types


def _nets(b):
    """{net: ([pad], [track or via])} of the nets that have no copper area."""
    import pcbnew
    poured = {str(z.GetNetname()) for z in b.Zones() if not z.GetIsRuleArea()}
    got = collections.defaultdict(lambda: ([], []))
    for p in b.GetPads():
        if p.GetNetCode() > 0 and p.IsOnCopperLayer() and str(p.GetNetname()) not in poured:
            got[str(p.GetNetname())][0].append(p)
    for t in b.GetTracks():
        if str(t.GetNetname()) in got and t.Type() != pcbnew.PCB_ARC_T:
            got[str(t.GetNetname())][1].append(t)
    return got


def _pieces(b, pads, tracks):
    """[(indices of pads, indices of tracks)] of what hangs together."""
    from .freepins import _joined
    sc = types.SimpleNamespace(ids=list(b.GetEnabledLayers().CuStack()))
    n = len(pads)
    return [([i for i in g if i < n], [i - n for i in g if i >= n]) for g, _ in _joined(sc, list(pads) + list(tracks))]


def _key(t):
    import pcbnew
    if t.Type() == pcbnew.PCB_VIA_T:
        return ("via", str(t.GetNetname()), t.GetPosition().x, t.GetPosition().y)
    a, c = sorted([(t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)])
    return ("seg", str(t.GetNetname()), int(t.GetLayer()), *a, *c)


def _spot(p):
    return p.GetParentFootprint().GetReference(), str(p.GetNumber()), str(p.GetNetname()), p.GetPosition().x, p.GetPosition().y


def _near(t, o, box):
    """Is the track or via `t` too near to the copper `o` of another net, or its hole to that of any other?"""
    import pcbnew
    d = t.GetBoard().GetDesignSettings()
    far = max(d.m_HoleToHoleMin, d.m_HoleClearance, *(max(t.GetOwnClearance(i), o.GetOwnClearance(i)) for i in t.GetLayerSet().CuStack()))
    if not box.Intersects(t.GetBoundingBox().GetInflated(far)):
        return False
    if t.HasHole() and o.HasHole() and t.GetEffectiveHoleShape().Collide(o.GetEffectiveHoleShape(), d.m_HoleToHoleMin - 1):
        return True
    if t.GetNetCode() and str(t.GetNetname()) == str(o.GetNetname()):
        return False
    for i in t.GetLayerSet().CuStack():
        gap = max(t.GetOwnClearance(i), o.GetOwnClearance(i))
        if o.IsOnLayer(i) and t.GetEffectiveShape(i).Collide(o.GetEffectiveShape(i), gap - 1):
            return True
    return any(a.HasHole() and c.GetEffectiveShape(i).Collide(a.GetEffectiveHoleShape(), d.m_HoleClearance - 1)
               for a, c in ((t, o), (o, t)) for i in c.GetLayerSet().CuStack())


def hold(base, start, out):
    """`base` (the board that is routed) with the ways out of single open pins of `start`, locked -> `out`.  A way out is the
    shortest way of a pad to a through via, on a piece of an open net that has no other pad; what goes on from there only leads.  Left out: pins that lie elsewhere in `base`, and what would come too near to
    copper that only `base` has (laid before the first run and dropped by it, a part moved since). -> [key of the copper added]"""
    import pcbnew
    from . import gaps as GP
    from .firmways import outlets
    s, b = pcbnew.LoadBoard(start), pcbnew.LoadBoard(base)
    stand = {_spot(p) for p in b.GetPads()}
    had = {_key(t) for t in b.GetTracks() if t.Type() != pcbnew.PCB_ARC_T}
    where = {str(s.GetStandardLayerName(i)): i for i in s.GetEnabledLayers().CuStack()}
    same = where == {str(b.GetStandardLayerName(i)): i for i in b.GetEnabledLayers().CuStack()}
    been = {_key(t) for t in s.GetTracks() if t.Type() != pcbnew.PCB_ARC_T}
    stood = {_spot(p) for p in s.GetPads()}
    new = [t for t in b.GetTracks() if t.Type() == pcbnew.PCB_ARC_T or _key(t) not in been] + [p for p in b.GetPads() if _spot(p) not in stood]
    new = [(t, t.GetBoundingBox()) for t in new]
    keys, cu = [], list(s.GetEnabledLayers().CuStack())
    for net, (pads, tracks) in sorted(_nets(s).items()) if same else ():
        if len(pads) < 2 or not tracks:
            continue
        pieces = _pieces(s, pads, tracks)
        if sum(bool(ps) for ps, _ in pieces) < 2:
            continue
        for ps, ts in pieces:
            if len(ps) != 1:
                continue
            own = [tracks[i] for i in ts]
            own = [own[k] for k in outlets(pcbnew, cu, [pads[ps[0]]], own).get(0, ())]
            if not own:
                continue
            if _spot(pads[ps[0]]) not in stand:
                continue
            if any(_near(t, o, box) for t in own for o, box in new):
                continue
            code = b.GetNetcodeFromNetname(net)
            for t in own:
                if t.IsLocked() or _key(t) in had:
                    continue
                n = t.Duplicate().Cast()
                n.SetParent(b)
                n.SetNetCode(code)
                n.SetLocked(True)
                b.Add(n)
                keys.append(_key(t))
    b.BuildConnectivity()
    GP._sidecars(base, out)
    b.Save(out)
    return keys


def free(board, keys):
    """The copper of hold() is free again; what no way uses on a net that is whole is taken out: all of it, or its vias alone.
    -> number of tracks and vias taken out."""
    import pcbnew
    b, keys, out = pcbnew.LoadBoard(board), set(keys), []
    for net, (pads, tracks) in _nets(b).items():
        mine = [t for t in tracks if _key(t) in keys]
        if not mine:
            continue
        for t in mine:
            t.SetLocked(False)
        whole = lambda ts: sum(bool(ps) for ps, _ in _pieces(b, pads, ts)) == 1                    # noqa: E731
        if not whole(tracks):
            continue
        for ps, ts in _pieces(b, pads, mine):
            piece = [mine[i] for i in ts]
            for gone in (piece, [t for t in piece if t.Type() == pcbnew.PCB_VIA_T]):
                rest = [t for t in tracks if not any(t is g for g in gone)]
                if gone and whole(rest) and all(ps for ps, _ in _pieces(b, pads, rest)):
                    tracks, out = rest, out + gone
                    break
    n = len(out)
    for t in out:
        b.Delete(t)
    b.BuildConnectivity()
    b.Save(board)
    return n


def used(cfg):
    return bool(cfg.get("keep_ways_out")) and bool(cfg.get("start")) and os.path.exists(cfg["start"])
