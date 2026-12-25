// negotiate: two-outer-layer negotiated-congestion (PathFinder) grid router, optionally moving unlocked parts.
// Board-agnostic: every rule, area, part and net comes from the input text written by fluxplace/negotiate.py.
// Input lines (mm):
//   RULE grid clr halfwidth via_r hole_r hole_clr edge via_cost
//   LOOP n x y ...                 board outline first, then cut-outs
//   AREA novia notrack nofp cross(-|x|y) halfwidth layers n x y ...
//   FP ref x y rot movable(0 no, 1 yes, 2 only trades places with an equal part) x0 y0 x1 y1 npads   (courtyard bbox at rot 0, origin 0; back-side courtyard: movable = -1)
//   PAD num net layers(1 F, 2 B) hole viaok n x y ...      (local to FP; net "-" = none)
//   COPPER net layers hole n x y ...                 fixed copper, board coordinates
//   KEEP refA padA refB padB free_mm weight          stay-near term
//   STITCH net pitch                               after a clean result: extra vias of net, output as STITCH net x y
//   PLACE ref x y rot | PATH net k l x y ...         resume state (also the output format)
// Usage: negotiate in.txt out.txt threads route_s move_s seed [polish_s]      exit 0 = no conflict left, 1 = conflicts, 2 = bad input
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <numeric>
#include <queue>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>
using namespace std;
struct P2 { double x, y; };
struct Pad { string num; int net, layers; double hole; int viaok; vector<P2> poly; };
struct FP { string ref; double x, y; int rot, mov; double cb[4]; vector<Pad> pads; double ox, oy; int region = -1, orot = 0; };
struct Area { int novia, notrack, nofp; char cross; double hw; int layers; vector<P2> poly; };
struct Keep { int a, b; P2 pa, pb; double free, w; };
typedef vector<vector<int>> Paths;                     // net -> list of node paths
static double G, CLR, HW, VR, HOLE, HCLR, EDGE, VC;
static int NX, NY, NN; static double X0, Y0;
static const double EPS = 0.0035;                      // node spacing on diagonals hides up to this much distance

static P2 xf(const FP& f, P2 p) { double a = f.rot * M_PI / 180, c = cos(a), s = sin(a); return {f.x + p.x * c + p.y * s, f.y - p.x * s + p.y * c}; }
static double segd(P2 p, P2 a, P2 b) { double dx = b.x - a.x, dy = b.y - a.y, l = dx * dx + dy * dy, t = l > 0 ? ((p.x - a.x) * dx + (p.y - a.y) * dy) / l : 0; t = max(0.0, min(1.0, t)); return hypot(p.x - a.x - t * dx, p.y - a.y - t * dy); }
static double sdist(P2 p, const vector<P2>& v) {      // negative inside
    double d = 1e9; bool in = false; size_t n = v.size();
    for (size_t i = 0, j = n - 1; i < n; j = i++) { d = min(d, segd(p, v[j], v[i])); if ((v[i].y > p.y) != (v[j].y > p.y) && p.x < (v[j].x - v[i].x) * (p.y - v[i].y) / (v[j].y - v[i].y) + v[i].x) in = !in; }
    return in ? -d : d;
}
struct Board {
    vector<vector<P2>> loops; vector<Area> areas; vector<FP> fps; vector<Pad> copper; vector<Keep> keep;
    vector<string> nets; map<string, int> nid; map<string, int> fid; vector<vector<array<double, 3>>> path0; vector<int> pathnet; vector<pair<string, double>> stitch;
    vector<int16_t> eT, eV; vector<float> hwn; vector<char> cross, soft; vector<int> region;   // static per-node maps
    int net(const string& s) { if (s == "-") return -1; auto it = nid.find(s); if (it != nid.end()) return it->second; int i = nets.size(); nid[s] = i; nets.push_back(s); return i; }
    int fp(const string& s) { auto it = fid.find(s); return it == fid.end() ? -1 : it->second; }
    bool load(const char* fn) {
        ifstream f(fn); string line, t; struct K { string a, pa, b, pb; double f, w; }; vector<K> ks; int n;
        auto poly = [&](stringstream& s) { s >> n; vector<P2> v(n); for (auto& p : v) s >> p.x >> p.y; return v; };
        while (getline(f, line)) { stringstream s(line); if (!(s >> t)) continue;
            if (t == "RULE") s >> G >> CLR >> HW >> VR >> HOLE >> HCLR >> EDGE >> VC;
            else if (t == "LOOP") loops.push_back(poly(s));
            else if (t == "AREA") { Area a; s >> a.novia >> a.notrack >> a.nofp >> a.cross >> a.hw >> a.layers; a.poly = poly(s); areas.push_back(a); }
            else if (t == "FP") { FP p; double r; s >> p.ref >> p.x >> p.y >> r >> p.mov; for (double& c : p.cb) s >> c; p.rot = ((int)lround(r) % 360 + 360) % 360; p.ox = p.x; p.oy = p.y; p.orot = p.rot; fid[p.ref] = fps.size(); fps.push_back(p); }
            else if (t == "PAD") { Pad p; string a; s >> p.num >> a >> p.layers >> p.hole >> p.viaok; p.net = net(a); p.poly = poly(s); if (fps.empty()) return false; fps.back().pads.push_back(p); }
            else if (t == "COPPER") { Pad p; string a; s >> a >> p.layers >> p.hole; p.net = net(a); p.viaok = p.hole <= 0; p.poly = poly(s); copper.push_back(p); }   // no second via beside the hole of a fixed one
            else if (t == "STITCH") { string a; double d; s >> a >> d; stitch.push_back({a, d}); }
            else if (t == "KEEP") { K k; s >> k.a >> k.pa >> k.b >> k.pb >> k.f >> k.w; ks.push_back(k); }
            else if (t == "PLACE") { string r; double x, y; int o; s >> r >> x >> y >> o; int i = fp(r); if (i >= 0) fps[i].x = x, fps[i].y = y, fps[i].rot = o; }
            else if (t == "PATH") { string a; s >> a >> n; vector<array<double, 3>> v(n); for (auto& q : v) s >> q[0] >> q[1] >> q[2]; pathnet.push_back(net(a)); path0.push_back(v); }
        }
        if (loops.empty() || fps.empty() || nets.empty() || !(G > 0)) return false;
        auto ctr = [&](int i, const string& n, P2& o) { if (i < 0) return false; for (auto& p : fps[i].pads) if (p.num == n) { o = {0, 0}; for (auto& q : p.poly) o.x += q.x / p.poly.size(), o.y += q.y / p.poly.size(); return true; } return false; };
        for (auto& k : ks) { Keep q; q.a = fp(k.a); q.b = fp(k.b); q.free = k.f; q.w = k.w; if (ctr(q.a, k.pa, q.pa) && ctr(q.b, k.pb, q.pb)) keep.push_back(q); else fprintf(stderr, "KEEP ignored: %s.%s %s.%s\n", k.a.c_str(), k.pa.c_str(), k.b.c_str(), k.pb.c_str()); }
        double x1 = -1e9, y1 = -1e9; X0 = Y0 = 1e9; for (auto& p : loops[0]) X0 = min(X0, p.x), Y0 = min(Y0, p.y), x1 = max(x1, p.x), y1 = max(y1, p.y);
        X0 = floor(X0 / G + 1e-6) * G; Y0 = floor(Y0 / G + 1e-6) * G; NX = lround(ceil((x1 - X0) / G)) + 1; NY = lround(ceil((y1 - Y0) / G)) + 1; NN = NX * NY; return true;
    }
    static bool bbox(const vector<P2>& v, double m, int& a, int& b, int& c, int& d) {
        double x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9; for (auto& p : v) x0 = min(x0, p.x), x1 = max(x1, p.x), y0 = min(y0, p.y), y1 = max(y1, p.y);
        a = max(0, (int)floor((x0 - m - X0) / G)); b = min(NX - 1, (int)ceil((x1 + m - X0) / G)); c = max(0, (int)floor((y0 - m - Y0) / G)); d = min(NY - 1, (int)ceil((y1 + m - Y0) / G)); return a <= b && c <= d;
    }
    void statics() {
        eT.assign(2 * NN, -1); eV.assign(NN, -1); hwn.assign(NN, HW); cross.assign(NN, 0); soft.assign(NN, 0); region.assign(NN, -1); vector<char> nofp(NN, 0); vector<float> ed(NN);
        for (int i = 0; i < NN; i++) { P2 p{X0 + (i % NX) * G, Y0 + (i / NX) * G}; double d = -sdist(p, loops[0]); for (size_t k = 1; k < loops.size(); k++) d = min(d, sdist(p, loops[k])); ed[i] = d; if (d < 0) nofp[i] = 1; }
        int a, b, c, d; double pad = 2 * G + HW;
        for (auto& r : areas) if (bbox(r.poly, VR + 3 * G + .1, a, b, c, d)) for (int y = c; y <= d; y++) for (int x = a; x <= b; x++) {
            int i = y * NX + x; double s = sdist({X0 + x * G, Y0 + y * G}, r.poly);
            if (r.hw > 0 && s < r.hw + 2 * G) hwn[i] = max(hwn[i], (float)r.hw);
            if (r.cross != '-' && s < G * .4) cross[i] = r.cross;
            if (r.nofp && s < 1e-6) nofp[i] = 1;
            if (r.novia && s < VR + .01) eV[i] = -2;
        }
        for (auto& r : areas) if (r.notrack && bbox(r.poly, pad + .2, a, b, c, d)) for (int y = c; y <= d; y++) for (int x = a; x <= b; x++) { int i = y * NX + x; if (sdist({X0 + x * G, Y0 + y * G}, r.poly) < hwn[i] + .005) for (int l = 0; l < 2; l++) if (r.layers >> l & 1) eT[l * NN + i] = -2; }
        for (int i = 0; i < NN; i++) { if (ed[i] < EDGE + hwn[i] + .002) eT[i] = eT[NN + i] = -2; if (ed[i] < EDGE + VR + .002) eV[i] = -2; }
        int rc = 0; for (int s = 0; s < NN; s++) if (!nofp[s] && region[s] < 0) { vector<int> q{s}; region[s] = rc; for (size_t k = 0; k < q.size(); k++) { int i = q[k], x = i % NX, y = i / NX; const int dx[4] = {1, -1, 0, 0}, dy[4] = {0, 0, 1, -1}; for (int e = 0; e < 4; e++) { int X = x + dx[e], Y = y + dy[e]; if (X < 0 || Y < 0 || X >= NX || Y >= NY) continue; int j = Y * NX + X; if (!nofp[j] && region[j] < 0) region[j] = rc, q.push_back(j); } } rc++; }
        for (auto& f : fps) f.region = regionOf(f);
    }
    array<double, 4> crt(const FP& f) const { P2 a = xf(f, {f.cb[0], f.cb[1]}), b = xf(f, {f.cb[2], f.cb[3]}); return {min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)}; }
    int regionOf(const FP& f) const {                  // region id when the whole courtyard lies in one, else -1
        auto c = crt(f); int r = -2; for (double y = c[1];; y = min(c[3], y + .2)) { for (double x = c[0];; x = min(c[2], x + .2)) { int X = lround((x - X0) / G), Y = lround((y - Y0) / G); if (X < 0 || Y < 0 || X >= NX || Y >= NY) return -1; int q = region[Y * NX + X]; if (q < 0 || (r != -2 && q != r)) return -1; r = q; if (x >= c[2]) break; } if (y >= c[3]) break; }
        return r;
    }
    static bool closer(const vector<P2>& a, const vector<P2>& b, double m) {     // two shapes nearer than m, or crossing
        for (auto& p : a) if (sdist(p, b) < m) return true; for (auto& p : b) if (sdist(p, a) < m) return true;
        auto cr = [](P2 o, P2 p, P2 q) { return (p.x - o.x) * (q.y - o.y) - (p.y - o.y) * (q.x - o.x); };
        for (size_t i = 0; i < a.size(); i++) for (size_t j = 0; j < b.size(); j++) { P2 p = a[i], q = a[(i + 1) % a.size()], u = b[j], v = b[(j + 1) % b.size()]; if (cr(p, q, u) * cr(p, q, v) < 0 && cr(u, v, p) * cr(u, v, q) < 0) return true; }
        return false;
    }
    bool onCopper(const FP& f) const {                 // a part that left its place stands on fixed copper of another net
        if (copper.empty() || (f.x == f.ox && f.y == f.oy && f.rot == f.orot)) return false;
        for (auto& p : f.pads) { vector<P2> q; double x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9; for (auto& v : p.poly) { P2 w = xf(f, v); q.push_back(w); x0 = min(x0, w.x); y0 = min(y0, w.y); x1 = max(x1, w.x); y1 = max(y1, w.y); }
            for (auto& k : copper) if ((k.net != p.net || p.net < 0) && (k.layers & p.layers || p.hole > 0 || k.hole > 0)) { double m = max(CLR, k.hole > 0 || p.hole > 0 ? HCLR : 0.), a = 1e9, b = 1e9, c = -1e9, d = -1e9; for (auto& v : k.poly) a = min(a, v.x), b = min(b, v.y), c = max(c, v.x), d = max(d, v.y);
                if (a < x1 + m && c > x0 - m && b < y1 + m && d > y0 - m && closer(q, k.poly, m)) return true; } }
        return false;
    }
    bool legal(int i) const {
        const FP& f = fps[i]; auto c = crt(f); if (regionOf(f) != f.region || f.region < 0) return false;
        for (size_t j = 0; j < fps.size(); j++) if ((int)j != i && fps[j].mov >= 0) { auto d = crt(fps[j]); if (c[0] < d[2] + .004 && d[0] < c[2] + .004 && c[1] < d[3] + .004 && d[1] < c[3] + .004) return false; }
        for (auto& p : f.pads) for (auto& q : p.poly) { P2 w = xf(f, q); if (sdist(w, loops[0]) > -(EDGE + .002)) return false; for (size_t k = 1; k < loops.size(); k++) if (sdist(w, loops[k]) < EDGE + .002) return false; for (auto& r : areas) if (r.notrack && sdist(w, r.poly) < 0) return false; }
        return !onCopper(f);
    }
    double near() const { double s = 0; for (auto& k : keep) { P2 a = xf(fps[k.a], k.pa), b = xf(fps[k.b], k.pb); s += k.w * max(0.0, hypot(a.x - b.x, a.y - b.y) - k.free); } return s; }
};
struct Router {
    Board b; int nn; mt19937 rng; vector<int16_t> oT, oV, oD; vector<uint8_t> uT, uV; vector<float> hT, hV;
    struct Cell { int i; uint8_t t, v; }; struct Ras { vector<vector<Cell>> pc; vector<vector<int>> pin; double x = 1e9, y = 0; int rot = 0; }; vector<Ras> ras; Ras cras;
    vector<vector<vector<int>>> pins; Paths dummy; vector<Paths> sol; vector<vector<int>> cT, cV; vector<int> failed;
    vector<float> gc; vector<int> from, ver, closed, mk, cid, cver; int cur = 0, mkc = 0, ccur = 0;
    struct Off { int dx, dy; float d; }; vector<Off> offs; float RVV, RVT; int wx0 = 0, wx1 = 1 << 30, wy0 = 0, wy1 = 1 << 30; bool local = false;   // search window (nodes)
    Router(const Board& b_, int seed) : b(b_), nn(b_.nets.size()), rng(seed) {
        gc.resize(2 * NN); from.resize(2 * NN); ver.assign(2 * NN, 0); closed.assign(2 * NN, 0); mk.assign(3 * NN, 0); cid.resize(2 * NN); cver.assign(2 * NN, 0); ras.resize(b.fps.size());
        RVT = max(CLR + VR, HOLE + HCLR) + EPS; RVV = max(2 * VR + CLR, HOLE + HCLR + VR) + .0005; float mh = *max_element(b.hwn.begin(), b.hwn.end()), rm = max({RVV, RVT + mh, 2 * mh + (float)CLR + (float)EPS}); int R = ceil(rm / G);
        for (int y = -R; y <= R; y++) for (int x = -R; x <= R; x++) { float d = G * hypot(x, y); if (d < rm) offs.push_back({x, y, d}); } sort(offs.begin(), offs.end(), [](const Off& a, const Off& c) { return a.d < c.d; });
        hT.assign(2 * NN, 0); hV.assign(NN, 0);
    }
    static void merge(int16_t& o, int net) { if (net < 0) o = -2; else if (o == -1) o = net; else if (o != net) o = -2; }
    void raster(const Pad& p, const vector<P2>& q, vector<Cell>& out, vector<int>& pin) {
        int a, c, d, e; double m = max((double)RVT, CLR + .2) + .15, best = 1e9; int bi = -1, pl = (p.layers & 1) ? 0 : 1; bool npth = p.net < 0 && p.hole > 0; if (!Board::bbox(q, m, a, c, d, e)) return;
        double ring = 1e9; if (p.hole > 0 && q.size()) { P2 o{0, 0}; for (auto& v : q) o.x += v.x / q.size(), o.y += v.y / q.size(); ring = max(0., -sdist(o, q) - p.hole / 2); }   // copper round the hole: a thin ring leaves the hole distance to keep
        for (int y = d; y <= e; y++) for (int x = a; x <= c; x++) { int i = y * NX + x; double s = sdist({X0 + x * G, Y0 + y * G}, q); Cell k{i, 0, 0}; double cl = npth ? max(CLR, HCLR) : max(CLR, HCLR - ring);
            for (int l = 0; l < 2; l++) if ((p.layers >> l & 1 || p.hole > 0) && s < cl + b.hwn[i] + EPS) k.t |= (s < cl + b.hwn[i] + .0002 ? 5 : 4) << l;   // bit 0/1 blocked, bit 2/3 too near for a diagonal step (nodes hide the closest point)
            if (s < RVT) k.v = 1; if (!p.viaok && s < VR + .055) k.v = 2;
            if (k.t || k.v) out.push_back(k); for (int l = 0; l < 2; l++) if ((p.layers >> l & 1) && s < -G * .9) pin.push_back(l * NN + i); if (s < best) best = s, bi = pl * NN + i; }
        if (pin.empty() && bi >= 0) pin.push_back(bi);
    }
    void place() {
        oT = b.eT; oD = b.eT; oV = b.eV; pins.assign(nn, {}); auto put = [&](const Pad& p, const vector<Cell>& c, const vector<int>& pn) { for (auto& k : c) { for (int l = 0; l < 2; l++) { if (k.t >> l & 1) merge(oT[l * NN + k.i], p.net); if (k.t >> l & 4) merge(oD[l * NN + k.i], p.net); } if (k.v == 2) oV[k.i] = -2; else if (k.v) merge(oV[k.i], p.net); } if (p.net >= 0 && pn.size()) pins[p.net].push_back(pn); };
        for (size_t f = 0; f < b.fps.size(); f++) { FP& F = b.fps[f]; Ras& r = ras[f]; if (r.x != F.x || r.y != F.y || r.rot != F.rot) { r.pc.assign(F.pads.size(), {}); r.pin.assign(F.pads.size(), {}); for (size_t k = 0; k < F.pads.size(); k++) { vector<P2> q; for (auto& a : F.pads[k].poly) q.push_back(xf(F, a)); raster(F.pads[k], q, r.pc[k], r.pin[k]); } r.x = F.x; r.y = F.y; r.rot = F.rot; }
            for (size_t k = 0; k < F.pads.size(); k++) put(F.pads[k], r.pc[k], r.pin[k]); }
        if (cras.x > 1e8) { cras.x = 0; cras.pc.resize(b.copper.size()); cras.pin.resize(b.copper.size()); for (size_t k = 0; k < b.copper.size(); k++) raster(b.copper[k], b.copper[k].poly, cras.pc[k], cras.pin[k]); }
        for (size_t k = 0; k < b.copper.size(); k++) put(b.copper[k], cras.pc[k], cras.pin[k]);
        uT.assign(2 * NN, 0); uV.assign(NN, 0); sol.assign(nn, {}); cT.assign(nn, {}); cV.assign(nn, {}); failed.assign(nn, 0);
    }
    bool isVia(const vector<int>& p, size_t k) const { return k + 1 < p.size() && p[k + 1] / NN != p[k] / NN; }
    void stamp(int net) {
        mkc++; auto aT = [&](int n) { if (mk[n] != mkc) mk[n] = mkc, cT[net].push_back(n); }; auto aV = [&](int n) { if (mk[2 * NN + n] != mkc) mk[2 * NN + n] = mkc, cV[net].push_back(n); }; cT[net].clear(); cV[net].clear();
        for (auto& p : sol[net]) for (size_t k = 0; k < p.size(); k++) { int l = p[k] / NN, i = p[k] % NN, x = i % NX, y = i / NX; float h = b.hwn[i]; bool via = isVia(p, k);
            for (auto& o : offs) { if (!via && o.d >= RVT + h) break; int X = x + o.dx, Y = y + o.dy; if (X < 0 || Y < 0 || X >= NX || Y >= NY) continue; int j = Y * NX + X; float hb = b.hwn[j];
                if (o.d < h + hb + CLR + EPS) aT(l * NN + j); if (o.d < RVT + h) aV(j); if (via) { if (o.d < RVT + hb) aT(j), aT(NN + j); if (o.d < RVV) aV(j); } } }
        for (int n : cT[net]) uT[n]++; for (int n : cV[net]) uV[n]++;
    }
    void rip(int net) { for (int n : cT[net]) uT[n]--; for (int n : cV[net]) uV[n]--; cT[net].clear(); cV[net].clear(); sol[net].clear(); }
    void window(double x0, double y0, double x1, double y1) { local = true; wx0 = max(0.0, (x0 - X0) / G); wx1 = min(NX - 1.0, (x1 - X0) / G); wy0 = max(0.0, (y0 - Y0) / G); wy1 = min(NY - 1.0, (y1 - Y0) / G); }
    void whole() { local = false; wx0 = wy0 = 0; wx1 = NX - 1; wy1 = NY - 1; }
    bool inw(int n, int m = 0) const { int i = n % NN, x = i % NX, y = i / NX; return x >= wx0 - m && x <= wx1 + m && y >= wy0 - m && y <= wy1 + m; }
    void cut(const vector<int>& p, Paths& k) const {  // what remains of a removed path: its parts outside the window
        if (!local) return; vector<int> r; for (int n : p) if (inw(n)) { if (r.size() > 1) k.push_back(r); r.clear(); } else r.push_back(n); if (r.size() > 1) k.push_back(r);
    }
    void ripBad(int net, bool all = false) { Paths k; for (auto& p : sol[net]) { bool bad = all; for (size_t i = 0; i < p.size() && !bad; i++) bad = uT[p[i]] > 1 || (isVia(p, i) && uV[p[i] % NN] > 1); if (bad) cut(p, k); else k.push_back(p); } rip(net); sol[net] = k; }
    int over(int net, float hist) { int c = 0; for (auto& p : sol[net]) for (size_t k = 0; k < p.size(); k++) { int n = p[k]; if (uT[n] > 1) c++, hT[n] += hist * (uT[n] - 1); if (isVia(p, k) && uV[n % NN] > 1) c += 5, hV[n % NN] += hist * (uV[n % NN] - 1); } return c + failed[net] * 200; }
    bool ok(int net, const Paths& s) const { for (auto& p : s) for (size_t k = 0; k < p.size(); k++) { int o = oT[p[k]]; if (o != -1 && o != net) return false; if (k + 1 < p.size() && p[k] % NN % NX != p[k + 1] % NN % NX && p[k] % NN / NX != p[k + 1] % NN / NX) for (int q : {p[k], p[k + 1]}) if (oD[q] != -1 && oD[q] != net) return false; if (isVia(p, k)) { o = oV[p[k] % NN]; if (o != -1 && o != net) return false; } } return true; }
    void prune(int net) {                              // drop path ends that reach no pad and no other path
        map<int, int> cnt; auto& S = sol[net]; ccur++; for (auto& q : pins[net]) for (int n : q) cver[n] = ccur; for (auto& p : S) for (int n : p) cnt[n]++;
        for (bool ch = true; ch;) { ch = false; for (auto& p : S) { while (!p.empty() && cver[p.back()] != ccur && cnt[p.back()] == 1) cnt[p.back()]--, p.pop_back(), ch = true; size_t e = 0; while (e < p.size() && cver[p[e]] != ccur && cnt[p[e]] == 1) cnt[p[e]]--, e++; if (e) p.erase(p.begin(), p.begin() + e), ch = true; if (p.size() == 1) cnt[p[0]]--, p.clear(), ch = true; } }
        S.erase(remove_if(S.begin(), S.end(), [](const vector<int>& p) { return p.empty(); }), S.end());
    }
    bool route(int net, float pres) {                  // joins the components formed by pads, fixed copper and kept paths
        failed[net] = 0; if (pins[net].size() < 2) return true; ccur++; vector<int> par, tv; vector<vector<int>> cn; vector<vector<array<int, 5>>> cb;
        function<int(int)> fd = [&](int a) { while (par[a] != a) a = par[a] = par[par[a]]; return a; };
        auto uni = [&](int a, int c) { a = fd(a); c = fd(c); if (a == c) return a; if (cn[a].size() < cn[c].size()) swap(a, c); par[c] = a; cn[a].insert(cn[a].end(), cn[c].begin(), cn[c].end()); cb[a].insert(cb[a].end(), cb[c].begin(), cb[c].end()); cn[c].clear(); cb[c].clear(); return a; };
        auto add = [&](const vector<int>& v, bool pin) { int c = par.size(), x0 = NX, x1 = 0, y0 = NY, y1 = 0; par.push_back(c); cn.push_back({}); cb.push_back({}); for (int n : v) { int i = n % NN; x0 = min(x0, i % NX); x1 = max(x1, i % NX); y0 = min(y0, i / NX); y1 = max(y1, i / NX); } if (pin) cb[c].push_back({x0, x1, y0, y1, v[0] / NN}); for (int n : v) { if (cver[n] == ccur) c = uni(c, cid[n]); else cver[n] = ccur, cid[n] = c, cn[fd(c)].push_back(n); } };
        for (auto& p : pins[net]) add(p, true); for (auto& p : sol[net]) { add(p, false); for (size_t k = 0; k < p.size(); k++) if (isVia(p, k)) tv.push_back(p[k] % NN); }
        static const int DX[8] = {1, -1, 0, 0, 1, 1, -1, -1}, DY[8] = {0, 0, 1, -1, 1, -1, 1, -1}; set<int> dead;
        while (true) {
            vector<int> cs; for (int i = 0; i < (int)par.size(); i++) if (par[i] == i && !cb[i].empty() && !dead.count(i)) cs.push_back(i); if (cs.size() < 2) break;
            int S = cs[rng() % cs.size()]; vector<array<int, 5>> tb; for (int c : cs) if (c != S) tb.insert(tb.end(), cb[c].begin(), cb[c].end()); bool far = tb.size() > 10;
            auto H = [&](int n) { if (far) return 0.f; int i = n % NN, x = i % NX, y = i / NX, l = n / NN; float m = 1e9; for (auto& t : tb) { int dx = max({0, t[0] - x, x - t[1]}), dy = max({0, t[2] - y, y - t[3]}); m = min(m, float(G * (max(dx, dy) + .41421 * min(dx, dy)) + (l != t[4] ? VC * .9 : 0))); } return m * 1.2f; };
            typedef pair<float, int> Q; priority_queue<Q, vector<Q>, greater<Q>> q; cur++; for (int n : cn[S]) if (inw(n, 1)) ver[n] = cur, gc[n] = 0, from[n] = -1, q.push({H(n), n}); int end = -1;
            while (!q.empty()) {
                int n = q.top().second; q.pop(); if (closed[n] == cur) continue; closed[n] = cur; if (cver[n] == ccur) { int c = fd(cid[n]); if (c != S && !dead.count(c)) { end = n; break; } }
                int l = n / NN, i = n % NN, x = i % NX, y = i / NX; char cr = b.cross[i];
                for (int d = 0; d < 8; d++) { int X = x + DX[d], Y = y + DY[d]; if (X < 0 || Y < 0 || X >= NX || Y >= NY || X < wx0 - 1 || X > wx1 + 1 || Y < wy0 - 1 || Y > wy1 + 1) continue; int j = Y * NX + X; char c2 = b.cross[j]; if (DY[d] && (cr == 'x' || c2 == 'x')) continue; if (DX[d] && (cr == 'y' || c2 == 'y')) continue;
                    int m = l * NN + j; int16_t o = oT[m]; if (o != -1 && o != net) continue; if (d > 3 && ((oD[m] != -1 && oD[m] != net) || (oD[n] != -1 && oD[n] != net))) continue; float c = gc[n] + (d < 4 ? G : G * 1.41421f) * (1 + hT[m]) * (1 + pres * uT[m]); if (ver[m] != cur || (closed[m] != cur && c < gc[m] - 1e-6)) ver[m] = cur, gc[m] = c, from[m] = n, q.push({c + H(m), m}); }
                int16_t o = oV[i]; if (o == -1 || o == net) { int m = (1 - l) * NN + i; int16_t oo = oT[m]; if (oo == -1 || oo == net) { bool k = true; for (int v : tv) { double dd = G * hypot(v % NX - x, v / NX - y); if (dd > 0 && dd < 2 * HOLE + HCLR + .01) k = false; }
                    float c = gc[n] + VC * (1 + hV[i]) * (1 + pres * uV[i]); if (k && (ver[m] != cur || (closed[m] != cur && c < gc[m] - 1e-6))) ver[m] = cur, gc[m] = c, from[m] = n, q.push({c + H(m), m}); } }
            }
            if (end < 0) { failed[net]++; dead.insert(S); continue; }
            vector<int> p; for (int n = end; n >= 0; n = from[n]) p.push_back(n); for (size_t k = 0; k < p.size(); k++) if (isVia(p, k)) tv.push_back(p[k] % NN); sol[net].push_back(p); add(p, false);
        }
        prune(net); return !failed[net];
    }
    bool sealed(int net) const {                       // no way at all, whatever the other nets do: fixed copper, pads and edges part its pads (the steps of `route` without costs)
        auto& P = pins[net]; if (P.size() < 2) return false; map<int, vector<int>> at; for (size_t g = 0; g < P.size(); g++) for (int n : P[g]) at[n].push_back(g);
        vector<char> seen(2 * NN, 0), got(P.size(), 0); vector<int> st; size_t left = P.size(); auto put = [&](int n) { if (!seen[n]) seen[n] = 1, st.push_back(n); }; auto may = [&](int o) { return o == -1 || o == net; };
        auto grp = [&](int g) { if (!got[g]) { got[g] = 1; left--; for (int n : P[g]) put(n); } }; grp(0);
        while (st.size() && left) { int n = st.back(); st.pop_back(); auto f = at.find(n); if (f != at.end()) for (int g : f->second) grp(g); int l = n / NN, i = n % NN, x = i % NX, y = i / NX;
            for (int dy = -1; dy <= 1; dy++) for (int dx = -1; dx <= 1; dx++) { int X = x + dx, Y = y + dy; if ((!dx && !dy) || X < 0 || Y < 0 || X >= NX || Y >= NY) continue; int j = Y * NX + X, m = l * NN + j;
                if ((dy && (b.cross[i] == 'x' || b.cross[j] == 'x')) || (dx && (b.cross[i] == 'y' || b.cross[j] == 'y')) || !may(oT[m]) || (dx && dy && !(may(oD[m]) && may(oD[n])))) continue; put(m); }
            if (may(oV[i]) && may(oT[(1 - l) * NN + i])) put((1 - l) * NN + i); }
        return left > 0;
    }
    bool hopeless() { if (hope < 0) { hope = 0; for (int n : order()) if (failed[n] && !sealed(n)) hope = 1; } return !hope; }     // only asked when no part can move: the answer stays
    int hope = -1;
    int loose(int net) {                               // connections still missing: groups of pads and copper that the kept paths do not join
        if (pins[net].size() < 2) return 0; ccur++; vector<int> par; function<int(int)> fd = [&](int a) { while (par[a] != a) a = par[a] = par[par[a]]; return a; };
        auto add = [&](const vector<int>& v) { int c = par.size(); par.push_back(c); for (int n : v) if (cver[n] == ccur) par[fd(c)] = fd(cid[n]); else cver[n] = ccur, cid[n] = c; };
        for (auto& p : pins[net]) add(p); for (auto& p : sol[net]) add(p); set<int> g; for (size_t i = 0; i < pins[net].size(); i++) g.insert(fd(i)); return (int)g.size() - 1;
    }
    bool again(float pres) { vector<int> rr; for (int n : order()) if (failed[n]) rip(n), rr.push_back(n); relay(rr, pres); return rr.size(); }     // an unfinished net starts over: its own copper may stand in its way
    vector<int> order() { vector<int> o; for (int n = 0; n < nn; n++) if (pins[n].size() > 1) o.push_back(n); return o; }
    int total(float h = 0) { int t = 0; for (int n : order()) t += over(n, h); return t; }
    int vias() { int v = 0; for (auto& s : sol) for (auto& p : s) for (size_t k = 0; k < p.size(); k++) v += isVia(p, k); return v; }
    // negotiate until conflict-free or a limit; sol ends as the best seen
    int run(int iters, float pres, float mul, float pmax, int limit, const function<bool()>& stop, int late = 1 << 30) {
        int best = 1 << 30; vector<Paths> bs; auto ord = order(); int seen = 0;
        for (int it = 0; it <= iters; it++) { int t = total(.4f); if (t < best) best = t, bs = sol, seen = it; if (!t || it == iters || stop() || (it >= 3 && best > limit) || (it >= 7 && best > late) || it - seen > 60) break;
            shuffle(ord.begin(), ord.end(), rng); for (int n : ord) if (over(n, 0)) { if (rng() % max<size_t>(3, pins[n].size())) ripBad(n); else ripBad(n, true);   // a big net is rarely re-laid whole: it costs a search per pin
             route(n, pres); stamp(n); } pres = min(pmax, pres * mul); }
        for (int n : ord) if (sol[n] != bs[n]) { rip(n); sol[n] = bs[n]; stamp(n); failed[n] = loose(n); } return best;
    }
    // re-lay the window: random extra cost there finds another way through a knot
    void noise(float amp) { uniform_real_distribution<float> u(0, 1); for (int y = wy0; y <= wy1; y++) for (int x = wx0; x <= wx1; x++) { float c = amp * exp(-3 * u(rng)); int i = y * NX + x; hT[i] = c * u(rng); hT[NN + i] = c * u(rng); hV[i] = amp * u(rng); } }
    void relay(vector<int>& nets, float pres) { shuffle(nets.begin(), nets.end(), rng); for (int n : nets) route(n, pres), stamp(n); }
    void knot(float pres) { vector<int> rr; for (int n : order()) { bool hit = false; for (auto& p : sol[n]) { for (int q : p) if (inw(q)) { hit = true; break; } if (hit) break; } if (hit && rng() % 8) ripBad(n, true), rr.push_back(n); } relay(rr, pres); }
    void start(const vector<Paths>& s, const set<int>& dirty, float pres) {   // new part positions: keep what is still legal, re-lay the rest
        place(); vector<int> rr; for (int n : order()) { if (s[n].size() && !dirty.count(n) && ok(n, s[n])) { sol[n] = s[n]; stamp(n); failed[n] = loose(n); } else { Paths k; for (auto& p : s[n]) cut(p, k); if (!ok(n, k)) k.clear(); sol[n] = k; rr.push_back(n); } } relay(rr, pres);
    }
    void load(const vector<Paths>& s) { for (int n = 0; n < nn; n++) if (sol[n] != s[n]) { rip(n); sol[n] = s[n]; stamp(n); failed[n] = loose(n); } }     // same part positions
};
struct State { vector<array<double, 3>> pos; vector<Paths> sol; double score = 1e18; int over = 1 << 30, bad = 0; bool clean() const { return !over && !bad; } double key() const { return score + (clean() ? 0 : 1e6); } };
struct Worker {
    Router r; State s, cur; vector<int> mv; vector<P2> hot; mt19937& rng; int tries = 0;   // tries: fresh starts for a lost net, over all rounds
    Worker(const Board& b, int seed) : r(b, seed), rng(r.rng) { for (size_t i = 0; i < b.fps.size(); i++) if (b.fps[i].mov > 0 && b.fps[i].region >= 0) mv.push_back(i); }
    void get(State& t) { t.pos.clear(); for (auto& f : r.b.fps) t.pos.push_back({f.x, f.y, (double)f.rot}); t.sol = r.sol; }
    void pos(const State& t) { for (size_t i = 0; i < t.pos.size(); i++) r.b.fps[i].x = t.pos[i][0], r.b.fps[i].y = t.pos[i][1], r.b.fps[i].rot = t.pos[i][2]; }
    vector<int> illegal() const { vector<int> q; for (int m : mv) if (!r.b.legal(m)) q.push_back(m); return q; }     // parts that stand against a rule (the input may hold some)
    double score(int o, int bad) { return o + r.b.near() + .15 * r.vias() + 10 * bad; }
    void heat() { hot.clear(); for (int n = 0; n < r.nn; n++) for (auto& p : r.sol[n]) for (int k : p) if (r.uT[k] > 1) hot.push_back({X0 + (k % NN % NX) * G, Y0 + (k % NN / NX) * G}); }
    bool propose(set<int>& dirty, vector<P2>& at) {
        auto& F = r.b.fps; auto dn = [&](int i) { at.push_back({F[i].x, F[i].y}); for (auto& p : F[i].pads) if (p.net >= 0) dirty.insert(p.net); }; auto un = [&](double a, double c) { return uniform_real_distribution<>(a, c)(rng); }; auto sn = [&](double v, double o) { return o + round((v - o) / G) * G; };
        if (mv.empty()) return false; int i = mv[rng() % mv.size()]; if (hot.size() && rng() % 10 < 7) { P2 h = hot[rng() % hot.size()]; vector<int> q; for (int m : mv) if (hypot(F[m].x - h.x, F[m].y - h.y) < 2.6) q.push_back(m); if (q.size()) i = q[rng() % q.size()]; }
        if (rng() % 2) { auto q = illegal(); if (q.size()) i = q[rng() % q.size()]; } FP old = F[i]; double u = un(0, 1);
        if (F[i].mov == 2) { vector<int> q; for (int m : mv) if (m != i && F[m].mov == 2 && F[m].region == F[i].region && equal(F[m].cb, F[m].cb + 4, F[i].cb)) q.push_back(m); if (q.empty()) return false; int j = q[rng() % q.size()]; swap(F[i].x, F[j].x); swap(F[i].y, F[j].y); swap(F[i].rot, F[j].rot); dn(i); dn(j); return true; }
        if (u < .35) { vector<int> q; for (int m : mv) if (m != i && F[m].mov == 1 && F[m].region == F[i].region) q.push_back(m); if (q.empty()) return false; int j = q[rng() % q.size()]; FP oj = F[j]; swap(F[i].x, F[j].x); swap(F[i].y, F[j].y); swap(F[i].rot, F[j].rot); if (rng() % 2) F[i].rot = (F[i].rot + 180) % 360; if (rng() % 2) F[j].rot = (F[j].rot + 180) % 360; if (r.b.legal(i) && r.b.legal(j)) { dn(i); dn(j); return true; } F[i] = old; F[j] = oj; return false; }
        for (int t = 0; t < 60; t++) { FP& f = F[i]; f = old; double R = u < .6 ? .6 : 5; if (u < .72 && u >= .6) f.rot = (f.rot + 180) % 360, R = .1; f.x = sn(old.x + un(-R, R), old.x); f.y = sn(old.y + un(-R, R), old.y); if (u >= .72 || (u < .6 && rng() % 4 == 0)) f.rot = (rng() % 4) * 90;
            if ((f.x != old.x || f.y != old.y || f.rot != old.rot) && r.b.legal(i)) { dn(i); at.push_back({old.x, old.y}); return true; } }
        F[i] = old; return false;
    }
};
int main(int c, char** v) {
    Board b; if (c < 7 || !b.load(v[1])) { fprintf(stderr, "negotiate: bad input or usage\n"); return 2; }
    int T = atoi(v[3]), seed = atoi(v[6]); double rs = atof(v[4]), ms = atof(v[5]), ps = c > 7 ? atof(v[7]) : 0; b.statics(); int nn = b.nets.size(); vector<Paths> s0(nn);
    for (size_t k = 0; k < b.path0.size(); k++) { vector<int> p; for (auto& q : b.path0[k]) { int X = lround((q[1] - X0) / G), Y = lround((q[2] - Y0) / G); if (X >= 0 && Y >= 0 && X < NX && Y < NY) p.push_back((int)q[0] * NN + Y * NX + X); } if (p.size() > 1) s0[b.pathnet[k]].push_back(p); }
    auto t0 = chrono::steady_clock::now(); auto el = [&] { return chrono::duration<double>(chrono::steady_clock::now() - t0).count(); };
    vector<unique_ptr<Worker>> w(T); atomic<bool> done{false}; atomic<long> ev{0}; atomic<int> idle{0}; State best; bool resume = !b.path0.empty();
    auto par = [&](const function<void(int)>& f) { vector<thread> th; for (int i = 0; i < T; i++) th.emplace_back(f, i); for (auto& t : th) t.join(); };
    auto take = [&] { int k = 0; for (int i = 1; i < T; i++) if (w[i]->s.key() < w[k]->s.key()) k = i; if (w[k]->s.key() < best.key()) best = w[k]->s; };
    // 1 routing only, one seed per thread
    par([&](int i) { w[i] = make_unique<Worker>(b, seed * 1000 + i); Worker& k = *w[i]; k.r.whole(); k.r.start(s0, {}, .5); int o = k.r.run(100000, resume ? 6 : .5, 1.15, 60, 1 << 30, [&] { return el() > rs || done; }); k.get(k.s); k.s.over = o; k.s.bad = k.illegal().size(); if (!o && !k.s.bad) done = true; k.s.score = k.score(o, k.s.bad); }); take();
    int parts = w[0]->mv.size(); printf("route t %.0f conflicts %d misplaced %d parts_free %d\n", el(), best.over, best.bad, parts); fflush(stdout);
    // 2 move parts: annealing per thread, best states shared between rounds
    double t1 = el(), tend = t1 + ms;
    bool polish = false; int stale = 0;                    // rounds without a better state: search wider and hotter, let the threads drift apart
    while (true) {
        if (best.clean() && !polish) { if (ps < 2) break; polish = true; done = false; t1 = el(); ms = ps; tend = t1 + ps; stale = 0; for (auto& k : w) k->s = best; }   // 3 legal: shorten the near terms, drop vias
        if (el() >= tend - 1 || (!best.over && !parts && !polish)) break;
        idle = 0; double rend = min(tend, el() + 15), temp = max(.7, min(14.0, best.over * .12) * (1 - (el() - t1) / ms)); temp = min(14.0, temp * (1 + .6 * stale)); double wide = 3 + min(4.0, .7 * stale), kept = best.key(); if (polish) temp = .05 + .6 * (1 - (el() - t1) / ms);
        par([&](int i) { Worker& k = *w[i]; State cu = stale % 4 && k.cur.pos.size() ? k.cur : k.s; Router& r = k.r; r.whole(); k.pos(cu); r.start(cu.sol, {}, 6); k.heat(); auto un = [&](double a, double d) { return uniform_real_distribution<>(a, d)(k.rng); }; bool same = true;
            while (el() < rend && !done) {
                bool lo = cu.over < 80; if (polish) { k.hot.clear(); for (int n = 0; n < nn; n++) for (auto& p : r.sol[n]) for (size_t a = 0; a < p.size(); a++) if (r.isVia(p, a)) k.hot.push_back({X0 + (p[a] % NN % NX) * G, Y0 + (p[a] % NN / NX) * G}); }
                bool lost = !parts && k.hot.empty(); if (lost && (polish || r.hopeless() || ++k.tries > 40)) { idle++; break; }   // nothing to move and no crossing to undo: a net without any way is given up at once, one that stays unreachable after 40 fresh tries
                bool kn = k.hot.size() && (!parts || un(0, 1) < (lo ? .75 : .4)); float pr = lo ? 12 : 6;
                if (lost) { r.whole(); r.noise(3 * un(0, 1)); r.again(un(1, pr)); }
                else if (kn) { if (!same) { r.whole(); k.pos(cu); r.start(cu.sol, {}, 6); same = true; } P2 h = k.hot[k.rng() % k.hot.size()]; double a = un(.6, wide), d = un(.6, wide); h.x += un(-.7, .7); h.y += un(-.7, .7); r.window(h.x - a, h.y - d, h.x + a, h.y + d); r.noise(3 * un(0, 1)); r.knot(un(1, pr)); }
                else { set<int> d; vector<P2> at; k.pos(cu); bool any = k.propose(d, at); if (k.rng() % 5 == 0) any |= k.propose(d, at); if (!any) { k.pos(cu); continue; } double x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9; for (auto& p : at) x0 = min(x0, p.x), y0 = min(y0, p.y), x1 = max(x1, p.x), y1 = max(y1, p.y);
                    double m = un(2, 4); r.window(x0 - m, y0 - m, x1 + m, y1 + m); r.noise(un(0, 1)); r.start(cu.sol, d, pr); same = false; }
                int o = r.run(lo ? 16 : 10, pr, 1.1, 60, polish ? 40 : int(cu.over * 1.3 + 25), [&] { return el() > rend + 2; }, polish ? 0 : int(cu.over * 1.1 + 8)); int bad = k.illegal().size(); double sc = k.score(o, bad); ev++;
                if ((!polish || (!o && !bad)) && (sc < cu.score || un(0, 1) < exp((cu.score - sc) / temp))) { k.get(cu); cu.score = sc; cu.over = o; cu.bad = bad; same = true; k.heat(); if (cu.key() < k.s.key()) k.s = cu; if (!o && !bad && !polish) done = true; }
                else if (kn || lost) r.load(cu.sol); }
            k.cur = cu; });
        take(); stale = best.key() < kept - .5 ? 0 : stale + 1; vector<int> o(T); iota(o.begin(), o.end(), 0); sort(o.begin(), o.end(), [&](int a, int d) { return w[a]->s.key() < w[d]->s.key(); }); for (int i = stale % 4 ? T - T / 8 : T / 2; i < T; i++) w[o[i]]->s = w[o[(i - T / 2) % max(1, T / 4)]]->s;
        printf(polish ? "polish t %.0f evals %ld conflicts %d misplaced %d score %.1f\n" : "move t %.0f evals %ld conflicts %d misplaced %d score %.1f\n", el(), ev.load(), best.over, best.bad, best.score); fflush(stdout); if (idle == T) break;
    }
    // re-measure the kept state from scratch, then write it
    Worker& k = *w[0]; k.pos(best); k.r.whole(); k.r.place(); for (int n = 0; n < nn; n++) k.r.sol[n] = best.sol[n], k.r.stamp(n); int tot = 0; string who; for (int n : k.r.order()) { set<int> q; k.r.failed[n] = k.r.loose(n); if (k.r.failed[n]) printf("unfinished %s %d\n", k.r.b.nets[n].c_str(), k.r.failed[n]); int x = k.r.over(n, 0); if (x) who += k.r.b.nets[n] + ":" + to_string(x) + " "; tot += x; }
    if (!best.over && tot) best.over = tot; if (best.over && !tot) tot = best.over;
    FILE* f = fopen(v[2], "w"); if (!f) return 2; for (auto& p : k.r.b.fps) if (p.mov > 0) fprintf(f, "PLACE %s %.4f %.4f %d\n", p.ref.c_str(), p.x, p.y, p.rot);
    for (int n = 0; n < nn; n++) for (auto& p : k.r.sol[n]) { fprintf(f, "PATH %s %zu", b.nets[n].c_str(), p.size()); for (int q : p) fprintf(f, " %d %.4f %.4f", q / NN, X0 + (q % NN % NX) * G, Y0 + (q % NN / NX) * G); fprintf(f, "\n"); }
    for (int n = 0; n < nn; n++) for (auto& p : k.r.sol[n]) for (size_t a = 0; a + 1 < p.size();) { int i = p[a] % NN, j = p[a + 1] % NN, l = p[a] / NN; if (k.r.isVia(p, a)) { fprintf(f, "VIA %s %.4f %.4f\n", b.nets[n].c_str(), X0 + (i % NX) * G, Y0 + (i / NX) * G); a++; continue; }
        int dx = j % NX - i % NX, dy = j / NX - i / NX; float h = min(k.r.b.hwn[i], k.r.b.hwn[j]); size_t e = a + 1; while (e + 1 < p.size() && p[e + 1] / NN == l) { int m = p[e] % NN, q = p[e + 1] % NN; if (q % NX - m % NX != dx || q / NX - m / NX != dy || min(k.r.b.hwn[m], k.r.b.hwn[q]) != h) break; e++; } int z = p[e] % NN;
        fprintf(f, "SEG %s %d %.4f %.4f %.4f %.4f %.4f\n", b.nets[n].c_str(), l, X0 + (i % NX) * G, Y0 + (i / NX) * G, X0 + (z % NX) * G, Y0 + (z / NX) * G, 2 * h); a = e; }
    if (!tot && !best.bad) for (auto& sp : b.stitch) {   // farthest free site first, until none is `pitch` from the vias of the net
        auto it = b.nid.find(sp.first); if (it == b.nid.end()) continue; int n = it->second; vector<int> site; vector<float> d; vector<P2> all, own;
        for (int m = 0; m < nn; m++) for (auto& p : k.r.sol[m]) for (size_t a = 0; a < p.size(); a++) if (k.r.isVia(p, a)) { P2 q{X0 + (p[a] % NN % NX) * G, Y0 + (p[a] % NN / NX) * G}; all.push_back(q); if (m == n) own.push_back(q); }
        for (auto& c : b.copper) if (c.hole > 0 && c.net == n && c.poly.size()) { P2 q{0, 0}; for (auto& v : c.poly) q.x += v.x / c.poly.size(), q.y += v.y / c.poly.size(); own.push_back(q); }   // fixed vias tie the pours too
        auto may = [&](int o) { return o == -1 || o == n; }; vector<char> mine(NN, 0); for (int q : k.r.cV[n]) mine[q] = 1;
        for (int i = 0; i < NN; i++) if (may(k.r.oV[i]) && may(k.r.oT[i]) && may(k.r.oT[NN + i]) && k.r.uV[i] == mine[i]) { P2 q{X0 + (i % NX) * G, Y0 + (i / NX) * G}; float e = 1e9; bool h = true; for (auto& v : all) if (hypot(v.x - q.x, v.y - q.y) < 2 * HOLE + HCLR + .01) h = false; for (auto& v : own) e = min(e, (float)hypot(v.x - q.x, v.y - q.y)); if (h) site.push_back(i), d.push_back(e); }
        while (site.size()) { size_t j = max_element(d.begin(), d.end()) - d.begin(); if (d[j] < sp.second) break; P2 q{X0 + (site[j] % NX) * G, Y0 + (site[j] / NX) * G}; fprintf(f, "STITCH %s %.4f %.4f\n", sp.first.c_str(), q.x, q.y); for (size_t a = 0; a < site.size(); a++) d[a] = min(d[a], (float)hypot(X0 + (site[a] % NX) * G - q.x, Y0 + (site[a] / NX) * G - q.y)); }
    }
    fclose(f); printf("result conflicts %d misplaced %d vias %d near %.1f evals %ld t %.0f %s\n", tot, best.bad, k.r.vias(), k.r.b.near(), ev.load(), el(), who.c_str()); return tot || best.bad ? 1 : 0;
}
