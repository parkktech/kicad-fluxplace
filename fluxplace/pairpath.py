"""The two inner loops of the pair router in C: the coarse distance field and the centre-line A*.

pairlay.coarse_dist / pairlay.astar are the reference; these give the same numbers and the same path (same order of operations, no
fused multiply-add, the same total order on the heap) about 50 times faster. The source below is compiled once with the C compiler
of the machine into the cache directory. No compiler, no cache directory, or FLUXPLACE_NATIVE=0: `lib()` is None and the Python
versions run."""
import ctypes as C
import hashlib
import os
import shutil
import subprocess
import tempfile

from . import lazy
np = lazy.module("numpy", globals(), "np")

SRC = r"""
#include <stdint.h>
#include <stdlib.h>
#include <math.h>
typedef struct { double f, g; int64_t k; } Node;
typedef struct { Node *a; int64_t n, cap; } Heap;
static int less(const Node *x, const Node *y) {
  if (x->f != y->f) return x->f < y->f;
  if (x->g != y->g) return x->g < y->g;
  return x->k < y->k;
}
static int hpush(Heap *h, double f, double g, int64_t k) {
  if (h->n == h->cap) {
    int64_t c = h->cap ? h->cap * 2 : 4096; Node *q = realloc(h->a, c * sizeof(Node));
    if (!q) return 0;
    h->a = q; h->cap = c;
  }
  int64_t i = h->n++; Node v = {f, g, k};
  while (i) { int64_t p = (i - 1) / 2; if (!less(&v, &h->a[p])) break; h->a[i] = h->a[p]; i = p; }
  h->a[i] = v; return 1;
}
static Node hpop(Heap *h) {
  Node t = h->a[0], v = h->a[--h->n]; int64_t i = 0, n = h->n;
  for (;;) {
    int64_t c = 2 * i + 1; if (c >= n) break;
    if (c + 1 < n && less(&h->a[c + 1], &h->a[c])) c++;
    if (!less(&h->a[c], &v)) break;
    h->a[i] = h->a[c]; i = c;
  }
  if (n) h->a[i] = v;
  return t;
}
typedef struct { int64_t k, par; double g; int8_t via; } Slot;
typedef struct { Slot *a; int64_t n, cap; } Map;
static uint64_t mix(uint64_t x) { x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL; x ^= x >> 33; return x; }
static Slot *find(Map *m, int64_t k, int add) {
  if (add && m->n * 10 >= m->cap * 6) {
    int64_t c = m->cap ? m->cap * 2 : 8192; Slot *q = malloc(c * sizeof(Slot));
    if (!q) return 0;
    for (int64_t i = 0; i < c; i++) q[i].k = -1;
    for (int64_t i = 0; i < m->cap; i++) if (m->a[i].k >= 0) {
      uint64_t j = mix(m->a[i].k) & (c - 1); while (q[j].k >= 0) j = (j + 1) & (c - 1); q[j] = m->a[i];
    }
    free(m->a); m->a = q; m->cap = c;
  }
  if (!m->cap) return 0;
  uint64_t j = mix(k) & (m->cap - 1);
  while (m->a[j].k >= 0) { if (m->a[j].k == k) return &m->a[j]; j = (j + 1) & (m->cap - 1); }
  if (!add) return 0;
  m->a[j].k = k; m->a[j].g = 1e18; m->a[j].par = -1; m->a[j].via = 0; m->n++;
  return &m->a[j];
}
/* Dijkstra with float32 sums: the fixed point of the relaxation in pairlay.coarse_dist */
int coarse(int nl, int cj, int ci, const uint8_t *open, const uint8_t *viaok, int64_t ng, const int64_t *goal, float w1, float w2,
           float vc, float inf, float *d) {
  int64_t N = (int64_t)cj * ci, n = N * nl; Heap h = {0, 0, 0}; int ok = 1;
  for (int64_t i = 0; i < n; i++) d[i] = inf;
  for (int64_t i = 0; i < ng && ok; i++) if (d[goal[i]] != 0.0f) { d[goal[i]] = 0.0f; ok = hpush(&h, 0.0, 0.0, goal[i]); }
  while (h.n && ok) {
    Node t = hpop(&h); float v = (float)t.f; if (v > d[t.k]) continue;
    int64_t l = t.k / N, c = t.k % N; int j = c / ci, i = c % ci;
    for (int dj = -1; dj <= 1 && ok; dj++) for (int di = -1; di <= 1 && ok; di++) {
      if ((!dj && !di) || j + dj < 0 || j + dj >= cj || i + di < 0 || i + di >= ci) continue;
      int64_t k = l * N + (int64_t)(j + dj) * ci + i + di; volatile float s = v + ((dj && di) ? w2 : w1);
      if (open[k] && s < d[k]) { d[k] = s; ok = hpush(&h, s, 0.0, k); }
    }
    if (viaok && viaok[c]) for (int m = 0; m < nl && ok; m++) {
      int64_t k = m * N + c; volatile float s = v + vc;
      if (open[k] && s < d[k]) { d[k] = s; ok = hpush(&h, s, 0.0, k); }
    }
  }
  free(h.a); return ok;
}
typedef struct {
  int64_t nx, ny, nl, f, K, budget, cj, ci, nseed, ngoal;
  double step, turn, via, cunit;
  const uint8_t *allowed, *vmask, *cc; const float *H[2];
  const int32_t *dirs; const double *dlen, *lc, *seed_c; const int64_t *seed_k; const int64_t *goal_k; const double *goal_c;
} In;
typedef struct { int64_t pops, near, n, key; double cost; int64_t why; } Out;
static double hval(const In *p, int64_t j, int64_t i, int64_t li, int pol) {
  int64_t a = j / p->f, b = i / p->f; if (a > p->cj - 1) a = p->cj - 1; if (b > p->ci - 1) b = p->ci - 1;
  double v = p->H[pol][(li * p->cj + a) * p->ci + b], slack = 2.0 * p->f * p->step;
  return v > 1e8 ? 1e8 : (v > slack ? v - slack : 0.0);
}
static int run(const In *p, int64_t li, int64_t *j, int64_t *i, int d, int64_t n, double *e) {
  int di = p->dirs[2 * d], dj = p->dirs[2 * d + 1]; int64_t x = 0; const uint8_t *a = p->allowed + li * p->nx * p->ny;
  const uint8_t *c = p->cc ? p->cc + li * p->nx * p->ny : 0;
  for (int64_t k = 0; k < n; k++) {
    *i += di; *j += dj;
    if (*i < 0 || *j < 0 || *i >= p->nx || *j >= p->ny || !a[*j * p->nx + *i]) return 0;
    if (c) x += c[*j * p->nx + *i];
  }
  *e = x * p->cunit; return 1;
}
static int push(const In *p, Map *m, Heap *h, double g, int64_t li, int64_t j, int64_t i, int d, int pol, int64_t par, int via) {
  double hh = hval(p, j, i, li, pol); if (hh >= 1e8) return 1;
  int64_t k = ((((j * p->nx + i) * p->nl + li) * 8 + d) * 2) * 2 + pol; Slot *s = find(m, k, 1); if (!s) return 0;
  if (g < s->g) { s->g = g; s->par = par; s->via = (int8_t)via; return hpush(h, g + 1.2 * hh, -g, k); }
  return 1;
}
/* out: the keys of the path from goal to seed and, per key, whether it was entered by a via. why: 0 found, 1 no path, 2 budget, 3 memory */
void search(const In *p, Out *o, int64_t **path, int8_t **vias) {
  Map m = {0, 0, 0}, G = {0, 0, 0}; Heap h = {0, 0, 0}; int64_t pops = 0, seen = -1, bk = -1, near = -1; double bc = 1e18, nh = 1e18; int ok = 1;
  *path = 0; *vias = 0; o->n = 0; o->why = 1;
  for (int64_t i = 0; i < p->ngoal && ok; i++) { Slot *s = find(&G, p->goal_k[i], 1); if (s) s->g = p->goal_c[i]; else ok = 0; }
  for (int64_t n = 0; n < p->nseed && ok; n++) {
    int64_t k = p->seed_k[n], cl = (k >> 2) / 8, cell = cl / p->nl; double hh = hval(p, cell / p->nx, cell % p->nx, cl % p->nl, k & 1), c = p->seed_c[n];
    if (hh >= 1e8) continue;
    Slot *s = find(&m, k, 1); if (!s) { ok = 0; break; }
    if (c < s->g) { s->g = c; ok = hpush(&h, c + 1.2 * hh, -c, k); }
  }
  while (h.n && ok) {
    Node t = hpop(&h); double g = -t.g; Slot *s = find(&m, t.k, 0); if (g > s->g) continue;
    int pol = t.k & 1, fresh = (t.k >> 1) & 1, d = (t.k >> 2) & 7; int64_t cl = (t.k >> 2) / 8, cell = cl / p->nl, li = cl % p->nl, j = cell / p->nx, i = cell % p->nx;
    Slot *q = find(&G, cl * 16 + d * 2 + pol, 0);
    if (q && g + q->g < bc) { bc = g + q->g; bk = t.k; if (seen < 0) seen = pops; }
    if (bk >= 0 && (t.f >= bc || pops > p->budget || (double)pops > 1.5 * (double)seen + 5000)) break;
    pops++;
    if (pops > p->budget) { o->why = 2; bk = -1; break; }
    double hh = hval(p, j, i, li, pol), e; if (hh < nh) { nh = hh; near = cl; }
    int64_t a, b;
    if (fresh) {
      a = j; b = i; if (run(p, li, &a, &b, d, p->K, &e)) ok = push(p, &m, &h, g + p->K * p->dlen[d] * p->step * p->lc[li] + e, li, a, b, d, pol, t.k, 0);
      continue;
    }
    a = j; b = i; if (run(p, li, &a, &b, d, 1, &e)) ok = push(p, &m, &h, g + p->dlen[d] * p->step * p->lc[li] + e, li, a, b, d, pol, t.k, 0);
    for (int z = 0; z < 2 && ok; z++) {
      int nd = (d + (z ? 7 : 1)) & 7; a = j; b = i;
      if (run(p, li, &a, &b, nd, p->K, &e)) ok = push(p, &m, &h, g + p->K * p->dlen[nd] * p->step * p->lc[li] + p->turn + e, li, a, b, nd, pol, t.k, 0);
    }
    if (p->vmask && p->vmask[(d % 4) * p->nx * p->ny + cell]) for (int64_t l2 = 0; l2 < p->nl && ok; l2++)
      if (l2 != li && p->allowed[l2 * p->nx * p->ny + cell]) {
        a = j; b = i; if (run(p, l2, &a, &b, d, p->K, &e)) ok = push(p, &m, &h, g + p->via + p->K * p->dlen[d] * p->step * p->lc[l2] + e, l2, a, b, d, pol, t.k, 1);
      }
  }
  o->pops = pops; o->near = near; o->key = bk; o->cost = bc;
  if (!ok) o->why = 3;
  else if (bk >= 0) {
    int64_t n = 0; for (int64_t k = bk; k >= 0; k = find(&m, k, 0)->par) n++;
    *path = malloc(n * sizeof(int64_t)); *vias = malloc(n);
    if (!*path || !*vias) o->why = 3;
    else { int64_t x = 0; for (int64_t k = bk; k >= 0; x++) { Slot *s = find(&m, k, 0); (*path)[x] = k; (*vias)[x] = s->via; k = s->par; } o->n = n; o->why = 0; }
  }
  free(m.a); free(G.a); free(h.a);
}
void drop(void *p) { free(p); }
"""

_LIB = None


class In(C.Structure):
    _fields_ = ([(n, C.c_int64) for n in ("nx", "ny", "nl", "f", "K", "budget", "cj", "ci", "nseed", "ngoal")]
                + [(n, C.c_double) for n in ("step", "turn", "via", "cunit")]
                + [(n, C.c_void_p) for n in ("allowed", "vmask", "cc")] + [("H", C.c_void_p * 2)]
                + [(n, C.c_void_p) for n in ("dirs", "dlen", "lc", "seed_c", "seed_k", "goal_k", "goal_c")])


class Out(C.Structure):
    _fields_ = [("pops", C.c_int64), ("near", C.c_int64), ("n", C.c_int64), ("key", C.c_int64), ("cost", C.c_double), ("why", C.c_int64)]


def _build():
    cc = next((p for p in map(shutil.which, ("cc", "gcc", "clang")) if p), None)
    base = os.environ.get("FLUXPLACE_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    so = os.path.join(base, "pairpath-" + hashlib.sha256(SRC.encode()).hexdigest()[:16] + ".so")
    if not os.path.exists(so):
        if cc is None:
            return None
        os.makedirs(base, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as d:
            src, out = os.path.join(d, "p.c"), os.path.join(d, "p.so")
            with open(src, "w") as f:
                f.write(SRC)
            subprocess.run([cc, "-O2", "-ffp-contract=off", "-fPIC", "-shared", "-o", out, src, "-lm"], check=True, capture_output=True, timeout=60)
            os.replace(out, so)                                     # whole or not at all: two runs may build at once
    L = C.CDLL(so)
    L.coarse.restype = C.c_int
    L.coarse.argtypes = [C.c_int] * 3 + [C.c_void_p] * 2 + [C.c_int64, C.c_void_p] + [C.c_float] * 4 + [C.c_void_p]
    L.search.argtypes = [C.POINTER(In), C.POINTER(Out), C.POINTER(C.POINTER(C.c_int64)), C.POINTER(C.POINTER(C.c_int8))]
    L.drop.argtypes = [C.c_void_p]
    return L


def lib():
    """the compiled library, or None (the Python versions run then)."""
    global _LIB
    if os.environ.get("FLUXPLACE_NATIVE") == "0":
        return None
    if _LIB is None:
        try:
            _LIB = _build() or False
        except (OSError, RuntimeError, subprocess.SubprocessError):      # RuntimeError: a test sandbox refuses the cache directory
            _LIB = False
    return _LIB or None


def _ptr(a):
    return a.ctypes.data_as(C.c_void_p)


def coarse(L, opened, viaok, goals, w1, w2, via_cost, inf):
    """opened [nl, cj, ci] bool, viaok [cj, ci] bool or None, goals [(li, cj, ci)] -> float32 [nl, cj, ci], or None (out of memory)."""
    nl, cj, ci = opened.shape
    o = np.ascontiguousarray(opened, np.uint8)
    v = None if viaok is None else np.ascontiguousarray(viaok, np.uint8)
    g = np.array([(li * cj + j) * ci + i for li, j, i in goals], np.int64)
    d = np.empty((nl, cj, ci), np.float32)
    return d if L.coarse(nl, cj, ci, _ptr(o), None if v is None else _ptr(v), len(g), _ptr(g), w1, w2, via_cost, inf, _ptr(d)) else None


def search(L, nx, ny, allowed, vmask, seeds, goals, H, f, K, step, turn_cost, via_cost, budget, lc, ccost, cunit, dirs, dlen):
    """the arguments of pairlay.astar, `allowed` as a list of arrays -> (why, pops, near cell, cost, [(key, entered by a via)] goal to seed)."""
    nl = len(allowed)
    A = np.ascontiguousarray(np.stack(allowed), np.uint8)
    V = np.ascontiguousarray(np.stack([vmask[ax] for ax in range(4)]), np.uint8) if vmask and nl > 1 else None
    cc = np.frombuffer(b"".join(bytes(x) for x in ccost), np.uint8) if ccost else None
    h = {p: np.ascontiguousarray(a, np.float32) for p, a in H.items()}
    sc = np.array([s[0] for s in seeds], float)
    sk = np.array([((((j * nx + i) * nl + li) * 8 + d) * 2 + 1) * 2 + pol for _c, li, j, i, d, pol in seeds], np.int64)
    gk = np.array([cl * 16 + s for cl, m in goals.items() for s in m], np.int64)
    gc = np.array([c for m in goals.values() for c in m.values()], float)
    di, dl, l_ = np.array(dirs, np.int32), np.array(dlen, float), np.array(lc, float)
    cj, ci = next(iter(h.values())).shape[1:]
    p = In(nx=nx, ny=ny, nl=nl, f=f, K=K, budget=int(budget), cj=cj, ci=ci, nseed=len(sk), ngoal=len(gk), step=step, turn=turn_cost, via=via_cost,
           cunit=cunit, allowed=_ptr(A), vmask=None if V is None else _ptr(V), cc=None if cc is None else _ptr(cc), dirs=_ptr(di), dlen=_ptr(dl),
           lc=_ptr(l_), seed_c=_ptr(sc), seed_k=_ptr(sk), goal_k=_ptr(gk), goal_c=_ptr(gc))
    for pol, a in h.items():
        p.H[pol] = _ptr(a)
    o, path, via = Out(), C.POINTER(C.c_int64)(), C.POINTER(C.c_int8)()
    L.search(C.byref(p), C.byref(o), C.byref(path), C.byref(via))
    out = [(path[k], bool(via[k])) for k in range(o.n)]
    for q in (path, via):
        L.drop(C.cast(q, C.c_void_p))
    return o.why, o.pops, o.near, o.cost, out
