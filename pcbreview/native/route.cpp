// Grid router for a few nets on a finished board. router.py writes its input and reads its answer; native/__init__.py compiles it.
//
//   route seed via_cost bend parallel keep seconds tidy all < in.bin   (via_cost and bend in grid steps; all = 1: every net or none)
//
// It answers on its output, one line of JSON each time: as soon as there is a legal answer, and again when that is tidied up. The last line
// counts, and one that was stopped while tidying has still answered. Through pipes, because files were left behind by every run that was killed.
//
// Method: negotiated congestion (PathFinder), as FPGA routers use. Every net takes its cheapest path by A*, and at first nets may overlap.
// Overlaps then cost more each round, and spots that stay contested get a growing "history" cost, until every net has its own way.
// Those rounds only need to know roughly where a net goes, so they search one state per cell, a little greedily. The tidying at the end
// searches exactly: one state per cell and direction of arrival, because a bend costs something and so does a sharp corner. On half a million
// cells that is 0.1 s for a search against 0.01.
//
// Last, groups. One net at a time, two neighbours never move over together to join a third. So two to four nets that run near each other are
// lifted at once and laid again in some order, and that is kept when the sum over all nets came down. It goes on until nothing has helped for
// a while, or the time is up. This is where bundles come from.
//
// Two grids per layer. Tracks run through grid points; a diagonal step also passes the point halfway between four of them.
// Checking only the grid points let two diagonals cross without sharing one, so the halfway points are stored and checked too ("mid").
//
// Cell values in the obstacle grids: 0 free, -1 blocked, k > 0 usable by net k only (its own copper).
//
// Two more things decide between routes that are all legal:
//   Ground. A track in a ground layer costs double, and may not run where a fast trace of the layer beside it has its return. That is an
//   overlap like any other, between two layers, so it is negotiated like one. Where the pour already has a gap, a fast trace pays double.
//   Tidiness. A step beside another net's track that goes the same way is cheaper by a share `parallel`: all of it at the chosen spacing,
//   nearly all at any other, a little when the other track is on a layer behind a ground plane. Corners count for next to nothing: just
//   enough that of two equal ways the straight one is taken.
//   Habit. A step where this net runs on the board today is cheaper by a share `keep`, unless that is in a ground layer.
// It can go on from an earlier answer: only what is contested then is laid again, and for a legal one only the weights have changed.
// How much a via, company and ground count can be set for each net, and the layers it may use: that is how autoroute.py turns a requirement
// that was missed into another try.

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <set>
#include <vector>
#ifndef _WIN32
#include <unistd.h>
static int asker() { return int(getppid()); }                 // another one once the program that asked is gone
#else
static int asker() { return 0; }
#endif
using namespace std;

using Cell = array<int, 3>;                                   // layer, x, y
int NX, NY, NL, COUNT, PLANE;                                 // grid size, layers, nets, cells per layer
float R_TRACK, R_VIA, R_VIAS;                                 // centre distances in cells: track-track, track-via, via-via
float VIA_COST = 18, BEND = 2, PARALLEL = 0, WISH = 0, KEEP = 0, GROUND = 1, GAP = 1;       // WISH: how much of PARALLEL counts just now
float R_RETURN, SPACING, BAND, R_HOLES;                       // cells: fast trace to a cut in its ground; the chosen spacing; how far is beside;
                                                              // and the middles of two holes, which one net has to keep as well
vector<int> is_ground, is_fast, under, behind;                // per layer; per net; layer pairs: g is next to s; a ground layer lies between
vector<int> allowed; vector<float> weigh;                     // per net: layers it may have tracks on; how dear a via, how dear lost ground, how much company counts
vector<int> plane;                                            // per net: the layer that is all its own copper, where any place will do, or -1

struct Grid { vector<short> track, mid, via, near, gap, own, own_via; } G;  // near: a track fits, but close to other copper. gap: no ground above
                                                              // or below. own: which net runs here on the board today
struct Use { vector<int> track, mid, via, fast, cut; } used;  // how many other nets need this cell clear; fast: a return runs here; cut: so does a slot
bool company = false;                                         // whether `rows` is kept up to date just now
struct Rows { vector<short> even, beside, across; } rows;     // per direction and cell: tracks of other nets this step would run along
struct Past { vector<float> track, via; } history;

int at(int l, int x, int y) { return l * PLANE + x * NY + y; }
bool on_board(int x, int y) { return x >= 0 && y >= 0 && x < NX && y < NY; }
bool open_to(short value, int net) { return value == 0 || value == net; }

struct Net {
    vector<vector<Cell>> pieces;                              // copper that is already joined, one group per piece
    vector<vector<Cell>> paths;
    vector<int> on_track, on_mid, on_via, on_fast, on_cut;    // cells this net keeps other nets out of
    double length = 0; int vias = 0;
};

struct Cells {                                                // a set of cells that remembers its order; asking is one look, not a search
    vector<int> seen, list; int turn = 0;
    void clear(size_t size) { if (seen.size() != size) { seen.assign(size, 0); turn = 0; } turn++; list.clear(); }
    void insert(int c) { if (seen[c] != turn) { seen[c] = turn; list.push_back(c); } }
};

// Every cell of a grid closer than r to the point x, y. shift = 0.5 for the grid of halfway points.
void disc(Cells& out, int layer, double x, double y, double r, double shift) {
    int reach = int(ceil(r)) + 1;
    for (int u = int(x) - reach; u <= int(x) + reach + 1; u++)
        for (int v = int(y) - reach; v <= int(y) + reach + 1; v++) {
            double dx = u + shift - x, dy = v + shift - y;
            if (on_board(u, v) && dx * dx + dy * dy < r * r - 1e-6) out.insert(at(layer, u, v));
        }
}

const int DX[8] = {1, 1, 0, -1, -1, -1, 0, 1}, DY[8] = {0, 1, 1, 1, 0, -1, -1, -1};
int heading(int dx, int dy) { for (int d = 0; d < 8; d++) if (DX[d] == dx && DY[d] == dy) return d; return -1; }

// Everything that runs beside the point x, y of a track going in direction d. On a diagonal the offset is taken along x, so the distance is /sqrt 2.
void align(int l, int x, int y, int d, int by) {
    int q = d & 3; float unit = (d & 1) ? .70710678f : 1.f; int chosen = int(ceil(SPACING / unit - 1e-3f));
    for (int o = 0; o * unit <= BAND + 1e-3f; o++)
        for (int side = -1; side <= 1; side += 2) {
            if (!o && side > 0) continue;
            int u = x + (q == 0 ? 0 : side * o), v = y + (q == 0 ? side * o : 0); if (!on_board(u, v)) continue;
            for (int m = 0; m < NL; m++) {
                size_t c = size_t(q) * NL * PLANE + at(m, u, v);
                if (m != l) { if (behind[l * NL + m]) rows.across[c] += short(by); continue; }
                if (o == chosen) rows.even[c] += short(by); else if (o * unit >= R_TRACK - 1e-3f) rows.beside[c] += short(by);
            }
        }
}

void claim(Net& n, int net) {                                 // from the paths, the cells other nets must avoid
    static Cells t, m, v, fast, cut; size_t all = size_t(NL) * PLANE; t.clear(all); m.clear(all); v.clear(PLANE); fast.clear(all); cut.clear(all);
    auto point = [&](int l, double x, double y) { disc(t, l, x, y, R_TRACK, 0); disc(m, l, x, y, R_TRACK, .5); disc(v, 0, x, y, R_VIA, 0); };
    for (auto& p : n.paths)
        for (size_t i = 0; i < p.size(); i++) {
            point(p[i][0], p[i][1], p[i][2]);
            if (!i) continue;
            if (p[i][0] == p[i - 1][0]) for (int l = 0; l < NL; l++) {
                if (is_fast[net] && under[p[i][0] * NL + l]) disc(fast, l, p[i][1], p[i][2], R_RETURN, 0);
                if (is_ground[p[i][0]] && under[l * NL + p[i][0]]) disc(cut, l, p[i][1], p[i][2], R_RETURN, 0);
            }
            if (p[i][0] == p[i - 1][0]) { if (p[i][1] != p[i - 1][1] && p[i][2] != p[i - 1][2]) point(p[i][0], (p[i][1] + p[i - 1][1]) / 2., (p[i][2] + p[i - 1][2]) / 2.); continue; }
            for (int l = 0; l < NL; l++) { disc(t, l, p[i][1], p[i][2], R_VIA, 0); disc(m, l, p[i][1], p[i][2], R_VIA, .5); }
            disc(v, 0, p[i][1], p[i][2], R_VIAS, 0);
        }
    n.on_track = t.list; n.on_mid = m.list; n.on_via = v.list; n.on_fast = fast.list; n.on_cut = cut.list;
}

void neighbours(const Net& n, int by) {
    for (auto& p : n.paths) for (size_t i = 1; i < p.size(); i++) if (p[i][0] == p[i - 1][0]) align(p[i][0], p[i][1], p[i][2], heading(p[i][1] - p[i - 1][1], p[i][2] - p[i - 1][2]), by);
}

void count(const Net& n, int by) {
    for (int c : n.on_track) used.track[c] += by;
    for (int c : n.on_mid) used.mid[c] += by;
    for (int c : n.on_via) used.via[c] += by;
    for (int c : n.on_fast) used.fast[c] += by;
    for (int c : n.on_cut) used.cut[c] += by;
    if (!company) return;
    neighbours(n, by);
}

// Open states by estimated cost, in buckets an eighth of a step wide. A heap spent half of all the time keeping an order finer than that,
// which changes nothing: the newest state of a bucket goes first, and that is the one nearest the goal.
struct Queue {
    vector<vector<pair<float, int>>> bins; size_t low = 0, count = 0;
    void clear() { if (count) for (size_t i = low; i < bins.size(); i++) bins[i].clear(); low = bins.size(); count = 0; }
    void push(float f, int s) { size_t b = size_t(f * 8); if (b >= bins.size()) bins.resize(b + b / 2 + 64); bins[b].push_back({f, s}); low = min(low, b); count++; }
    pair<float, int> pop() { while (bins[low].empty()) low++; auto top = bins[low].back(); bins[low].pop_back(); count--; return top; }
};

const float AWAY = 12;                                        // a step on a layer this net was not given costs as much as this many more
const float FLOOR = .1f;                                      // a step always costs this much, or the search would wander for nothing
float via_cost(int r, int net) { return VIA_COST * weigh[3 * net] * (KEEP > 0 && G.own_via[r] == net ? 1 - KEEP : 1); }

// What one step onto cell k costs before overlaps are counted, bends included.
float step_cost(int k, int l, int d, int way, int net) {
    int turn = way == 8 ? 0 : min((d - way + 8) % 8, (way - d + 8) % 8); float each = 1 + history.track[k] + (G.near[k] ? .5f : 0.f);
    if (is_ground[l]) each += GROUND * weigh[3 * net + 1]; else if (is_fast[net] && G.gap[k]) each += GAP * weigh[3 * net + 1];
    if (!allowed[net * NL + l]) each += AWAY;                 // not forbidden: a pad on that layer has to be left somehow
    float less = KEEP > 0 && G.own[k] == net && !is_ground[l] ? KEEP : 0.f;
    if (WISH > 0) { size_t c = size_t(d & 3) * NL * PLANE + k; less += WISH * weigh[3 * net + 2] * (rows.even[c] > 0 ? 1.f : rows.beside[c] > 0 ? .95f : rows.across[c] > 0 ? .15f : 0.f); }
    each -= min(less, 1 - FLOOR);
    return ((d & 1) ? 1.41421f : 1.f) * each + (turn == 1 ? BEND : turn == 2 ? 4 * BEND : 0);
}

// How many other nets want what a step onto cell k takes away: the room, or the ground under a fast trace.
int overlaps(int k, int l, int net) { return max(used.track[k], is_ground[l] ? used.fast[k] : is_fast[net] ? used.cut[k] : 0); }

double price(const Net& n, int net) {                         // what the paths of a net would cost today
    double sum = 0;
    for (auto& p : n.paths) { int way = 8; for (size_t i = 1; i < p.size(); i++) {
        if (p[i][0] != p[i - 1][0]) { sum += via_cost(p[i][1] * NY + p[i][2], net); way = 8; continue; }
        int d = heading(p[i][1] - p[i - 1][1], p[i][2] - p[i - 1][2]); sum += step_cost(at(p[i][0], p[i][1], p[i][2]), p[i][0], d, way, net); way = d; } }
    return sum;
}

// Joins all pieces of one net. pressure: what an overlap costs; strict: overlaps are not allowed at all; exact: one state per direction too.
bool route(Net& n, int net, float pressure, bool strict, bool exact) {
    n.paths.clear(); n.length = 0; n.vias = 0; claim(n, net);
    const int own = plane[net]; bool to_plane = own >= 0;
    if (n.pieces.size() < 2 && !to_plane) return true;
    static vector<int> piece_of; static vector<array<float, 4>> boxes; if (piece_of.empty()) piece_of.assign(size_t(NL) * PLANE, -1);
    boxes.assign(n.pieces.size(), {1e9f, -1e9f, 1e9f, -1e9f}); vector<char> joined(n.pieces.size(), 0); joined[0] = 1; vector<Cell> start = n.pieces[0];
    struct Wipe { Net& n; vector<int>& of; ~Wipe() { for (auto& g : n.pieces) for (auto& c : g) of[at(c[0], c[1], c[2])] = -1; } } wipe{n, piece_of};
    for (size_t g = 0; g < n.pieces.size(); g++) for (auto& c : n.pieces[g]) {
        piece_of[at(c[0], c[1], c[2])] = int(g); auto& q = boxes[g]; q = {min(q[0], float(c[1])), max(q[1], float(c[1])), min(q[2], float(c[2])), max(q[3], float(c[2]))}; }
    const int WAYS = exact ? 9 : 1;                           // 8 directions of arrival, 8 = just started or just changed layer
    const float eager = exact ? 1.f : 1.5f;             // of 1.2, 1.5 and 2.0, on one crowded board, 1.5 settled most orders
    static vector<float> costs[2]; static vector<int> froms[2], touched; static vector<char> came; came.resize(size_t(NL) * PLANE);
    auto& cost = costs[exact]; auto& from = froms[exact]; if (cost.empty()) { cost.assign(size_t(NL) * PLANE * WAYS, 1e30f); from.assign(cost.size(), -1); }
    auto set_cost = [&](int s, float value) { if (cost[s] == 1e30f) touched.push_back(s); cost[s] = value; };
    auto state = [&](int cell, int way) { if (WAYS > 1) return cell * WAYS + way; came[cell] = char(way); return cell; };
    vector<Cell> holes;
    for (size_t left = n.pieces.size() - 1 + to_plane; left; left--) {
        // The A* estimate: steps to the nearest piece still to reach. One box around all of them said nothing to a net with pads everywhere,
        // and such a net then flooded the board.
        static vector<array<float, 4>> goals; goals.clear(); const float scale = max(FLOOR, 1 - WISH * weigh[3 * net + 2] - KEEP) * eager;
        for (size_t g = 0; g < n.pieces.size(); g++) if (!joined[g]) goals.push_back(boxes[g]);
        auto estimate = [&](int x, int y) {
            if (to_plane) return 0.f;
            float least = 1e9f;
            for (auto& q : goals) { float a = max(0.f, max(q[0] - x, x - q[1])), b = max(0.f, max(q[2] - y, y - q[3])); least = min(least, max(a, b) + .41421f * min(a, b)); }
            return least * scale; };
        for (int s : touched) cost[s] = 1e30f;                // only what the last search looked at, and not millions of cells
        touched.clear(); static Queue open; open.clear(); int end = -1;
        for (auto& c : start) { int s = state(at(c[0], c[1], c[2]), 8); set_cost(s, 0); from[s] = -1; open.push(estimate(c[1], c[2]), s); }
        while (open.count) {
            auto [f, s] = open.pop(); int c = s / WAYS, way = WAYS > 1 ? s % WAYS : came[s], l = c / PLANE, r = c % PLANE, x = r / NY, y = r % NY; float g = cost[s];
            if (f > g + estimate(x, y) + 1e-3f) continue;
            if ((piece_of[c] >= 0 && !joined[piece_of[c]]) || (to_plane && l == own)) { end = s; break; }
            for (int d = 0; d < 8; d++) {
                int turn = way == 8 ? 0 : min((d - way + 8) % 8, (way - d + 8) % 8), u = x + DX[d], v = y + DY[d];
                if (turn > 2 || !on_board(u, v)) continue;
                if (is_ground[l] && is_fast[net]) break;      // a fast trace in a ground layer has no ground of its own
                int k = at(l, u, v), over = overlaps(k, l, net); if (!open_to(G.track[k], net)) continue;
                if (d & 1) { int m = at(l, min(x, u), min(y, v)); if (!open_to(G.mid[m], net)) continue; over = max(over, used.mid[m]); }
                if (strict && over) continue;
                float step = step_cost(k, l, d, way, net) + ((d & 1) ? 1.41421f : 1.f) * (1 + history.track[k]) * pressure * over;
                int t = WAYS > 1 ? k * WAYS + d : k; if (g + step < cost[t] - 1e-5f) { state(k, d); set_cost(t, g + step); from[t] = s; open.push(cost[t] + estimate(u, v), t); }
            }
            if (!open_to(G.via[r], net) || (strict && used.via[r])) continue;
            bool crowded = false;                             // a hole of this very net too near: further back on this way, or on one already laid
            for (auto& h : holes) if (pow(h[1] - x, 2) + pow(h[2] - y, 2) < R_HOLES * R_HOLES - 1e-3 && (h[1] != x || h[2] != y)) crowded = true;
            for (int q = s, k = 0; !crowded && k <= int(R_HOLES) + 1 && from[q] >= 0; q = from[q], k++) { int a = q / WAYS, b = from[q] / WAYS; if (a / PLANE != b / PLANE && a % PLANE != r && pow(a % PLANE / NY - x, 2) + pow(a % PLANE % NY - y, 2) < R_HOLES * R_HOLES - 1e-3) crowded = true; }
            if (crowded) continue;
            for (int m = 0; m < NL; m++) {
                int k = at(m, x, y); if (m == l || (m != own && (!open_to(G.track[k], net) || (strict && used.track[k])))) continue;
                float step = via_cost(r, net) * (1 + history.via[r]) * (1 + pressure * used.via[r]); int t = WAYS > 1 ? k * WAYS + 8 : k;
                if (g + step < cost[t] - 1e-5f) { state(k, 8); set_cost(t, g + step); from[t] = s; open.push(cost[t] + estimate(x, y), t); }
            }
        }
        if (end < 0) { for (int s : touched) cost[s] = 1e30f; touched.clear(); return false; }
        vector<Cell> p; for (int s = end; s >= 0; s = from[s]) { int c = s / WAYS; p.push_back({c / PLANE, c % PLANE / NY, c % PLANE % NY}); }
        reverse(p.begin(), p.end());
        for (size_t i = 1; i < p.size(); i++) if (p[i][0] != p[i - 1][0]) { n.vias++; holes.push_back(p[i]); } else n.length += hypot(p[i][1] - p[i - 1][1], p[i][2] - p[i - 1][2]);
        int g = piece_of[end / WAYS]; start.insert(start.end(), p.begin(), p.end()); n.paths.push_back(p);
        if (to_plane && end / WAYS / PLANE == own) { to_plane = false; continue; }
        joined[g] = 1; start.insert(start.end(), n.pieces[g].begin(), n.pieces[g].end());
    }
    for (int s : touched) cost[s] = 1e30f;
    touched.clear(); claim(n, net); return true;
}

// Cells of this net's path that lie in another net's keep-out. Each one gets more expensive for the next round. The net itself is counted in
// `used`, once on every cell of its own path: lifting all nets in turn only to look took as long as laying them.
int clashes(Net& n, int net, float raise, vector<Cell>* where = nullptr) {
    int bad = 0;
    for (auto& p : n.paths)
        for (size_t i = 0; i < p.size(); i++) {
            int c = at(p[i][0], p[i][1], p[i][2]); bool hit = used.track[c] > 1 || (i && p[i][0] == p[i - 1][0] && (is_ground[p[i][0]] ? used.fast[c] : is_fast[net] ? used.cut[c] : 0) > 0);
            if (i && p[i][0] == p[i - 1][0] && p[i][1] != p[i - 1][1] && p[i][2] != p[i - 1][2]) hit |= used.mid[at(p[i][0], min(p[i][1], p[i - 1][1]), min(p[i][2], p[i - 1][2]))] > 1;
            if (i && p[i][0] != p[i - 1][0] && used.via[c % PLANE] > 1) { history.via[c % PLANE] += raise; bad++; }
            if (hit) { history.track[c] += raise; bad++; if (where) where->push_back(p[i]); }
        }
    return bad;
}

template <class T> void read(FILE* f, vector<T>& v, size_t n) { v.resize(n); if (fread(v.data(), sizeof(T), n, f) != n) { fprintf(stderr, "short input\n"); exit(2); } }

int main(int argc, char** argv) {
    if (argc < 7) { fprintf(stderr, "usage: route seed via_cost bend parallel keep seconds [tidy_seconds [all]] < in.bin\n"); return 2; }
    double limit = atof(argv[6]), tidy = argc > 7 ? atof(argv[7]) : limit; const bool all_or_none = argc > 8 && atoi(argv[8]); static const int asked_by = asker();
    auto spent = [] { if (asker() != asked_by) exit(2); return double(clock()) / CLOCKS_PER_SEC; };    // processor time: a busy computer does not change the answer. And nobody left to answer: stop
    srand(atoi(argv[1])); VIA_COST = float(atof(argv[2])); BEND = float(atof(argv[3])); PARALLEL = float(atof(argv[4])); KEEP = float(atof(argv[5])); FILE* f = stdin;
    vector<int> head; read(f, head, 4); NX = head[0]; NY = head[1]; NL = head[2]; COUNT = head[3]; PLANE = NX * NY;
    vector<float> radius; read(f, radius, 7); R_HOLES = radius[6]; R_TRACK = radius[0]; R_VIA = radius[1]; R_VIAS = radius[2]; R_RETURN = radius[3]; SPACING = radius[4]; BAND = radius[5];
    read(f, is_ground, NL); read(f, under, NL * NL); read(f, behind, NL * NL); read(f, is_fast, COUNT + 1); read(f, plane, COUNT + 1); read(f, allowed, size_t(COUNT + 1) * NL); read(f, weigh, size_t(COUNT + 1) * 3); size_t all = size_t(NL) * PLANE;
    read(f, G.track, all); read(f, G.mid, all); read(f, G.via, PLANE); read(f, G.near, all); read(f, G.gap, all); read(f, G.own, all); read(f, G.own_via, PLANE); vector<Net> nets(COUNT);
    if (PARALLEL > 0) { rows.even.assign(4 * all, 0); rows.beside.assign(4 * all, 0); rows.across.assign(4 * all, 0); }
    for (auto& n : nets) { vector<int> k; read(f, k, 1); n.pieces.resize(k[0]); for (auto& g : n.pieces) { read(f, k, 1); vector<int> raw; read(f, raw, size_t(k[0]) * 3); for (int i = 0; i < k[0]; i++) g.push_back({raw[3 * i], raw[3 * i + 1], raw[3 * i + 2]}); } }
    { vector<int> k; read(f, k, 1); vector<int> raw; read(f, raw, size_t(k[0]) * 5);      // tracks that stay: layer, x, y, direction, steps
      if (PARALLEL > 0) for (int i = 0; i < k[0]; i++) for (int s = 0; s <= raw[5 * i + 4]; s++) align(raw[5 * i], raw[5 * i + 1] + s * DX[raw[5 * i + 3]], raw[5 * i + 2] + s * DY[raw[5 * i + 3]], raw[5 * i + 3], 1); }
    used.fast.assign(all, 0); used.cut.assign(all, 0); used.track.assign(all, 0); used.mid.assign(all, 0); used.via.assign(PLANE, 0); history.track.assign(all, 0); history.via.assign(PLANE, 0);
    vector<int> order(COUNT); for (int i = 0; i < COUNT; i++) order[i] = i;
    bool warm = false;                                        // an earlier answer to go on from: per net, paths of cells
    for (auto& n : nets) { vector<int> k; read(f, k, 1); n.paths.resize(k[0]); for (auto& p : n.paths) { read(f, k, 1); vector<int> raw; read(f, raw, size_t(k[0]) * 3); for (int i = 0; i < k[0]; i++) p.push_back({raw[3 * i], raw[3 * i + 1], raw[3 * i + 2]}); warm = true; } }
    if (warm) for (int i = 0; i < COUNT; i++) {
        bool open = true;                                     // through what is fixed by now, it is no answer for that net any more
        for (auto& p : nets[i].paths) for (size_t k = 0; k < p.size(); k++) open &= k && p[k][0] != p[k - 1][0] ? open_to(G.via[p[k][1] * NY + p[k][2]], i + 1) : open_to(G.track[at(p[k][0], p[k][1], p[k][2])], i + 1);
        if (!open) nets[i].paths.clear();
        claim(nets[i], i + 1); count(nets[i], 1);
    }
    auto shuffle = [&] { for (int i = COUNT - 1; i > 0; i--) swap(order[i], order[rand() % (i + 1)]); };
    auto keep_company = [&](bool on) { if (on == company || PARALLEL <= 0) return; if (on) { company = true; for (auto& n : nets) neighbours(n, 1); } else { for (auto& n : nets) neighbours(n, -1); company = false; } };
    const bool early = atoi(argv[1]) % 2 && COUNT <= 40;      // lying side by side counts from the start: an even seed starts without it, and so does a whole board
    keep_company(early);
    set<int> stuck, impossible; vector<Cell> where; float pressure = .3f; bool clean = false; int since = 0;
    size_t fewest = size_t(COUNT) + 1; int least = 1 << 30; vector<vector<vector<Cell>>> best;        // the state with the fewest clashing nets so far
    auto judge = [&](float raise) {
        stuck.clear(); where.clear(); int bad = 0;
        for (int i = 0; i < COUNT; i++) { int b = clashes(nets[i], i + 1, raise, &where); if (b) stuck.insert(i); bad += b; }
        clean = !bad; since++; if (stuck.size() < fewest) since = 0;
        if (stuck.size() < fewest || (stuck.size() == fewest && bad < least)) { fewest = stuck.size(); least = bad; best.clear(); for (auto& n : nets) best.push_back(n.paths); }
        return bad;
    };
    auto back = [&] { for (int i = 0; i < COUNT; i++) if (nets[i].paths != best[i]) { count(nets[i], -1); nets[i].paths = best[i]; claim(nets[i], i + 1); count(nets[i], 1); } };
    auto lay = [&](int i) { if (!route(nets[i], i + 1, pressure, false, false)) impossible.insert(i); count(nets[i], 1); };
    if (warm) {                                               // a net it has no way for yet is laid first, over whatever is there
        pressure = 8; for (int i = 0; i < COUNT; i++) if (nets[i].paths.empty()) { count(nets[i], -1); lay(i); }
        judge(2.f);
    }
    // A net with no way past what is fixed will not get one later, so with `all` it ends there.
    auto going = [&](double until) { return !clean && spent() < until && !(all_or_none && !impossible.empty()); };
    // Half as long again for the last few: most of the time went into getting here. Going on, only what is contested moves, and who is near it.
    const int reach = warm ? 15 + 13 * atoi(argv[1]) % 50 : 25; int round = 0; set<int> around;
    for (; going((fewest <= 8 ? 1.5 : 1.) * limit) && since < 150; round++) {
        // Wanting to lie side by side draws nets into one channel. It may choose between ways that work, and never be why there is none.
        shuffle(); if (spent() > .3 * limit) keep_company(false);
        WISH = company ? PARALLEL : 0;
        for (int i : order) {                                 // later rounds move only the nets that still clash, and all of them now and then
            if (impossible.count(i) || ((warm || round > 6) && (warm || round % (COUNT > 40 ? 12 : 3)) && !stuck.count(i) && !around.count(i))) continue;
            count(nets[i], -1); lay(i);
        }
        int bad = judge(2.f); around.clear();
        // The last two nets fight over one spot while the one that could make room for both is not asked: everybody near it moves as well.
        if (stuck.size() <= 12 && round % 2) for (int i = 0; i < COUNT; i++) for (auto& p : nets[i].paths) for (size_t c = 0; c < p.size() && !around.count(i); c += 4)
            for (size_t w = 0; w < where.size(); w += 3) if (abs(where[w][1] - p[c][1]) < reach && abs(where[w][2] - p[c][2]) < reach) { around.insert(i); break; }
        pressure = min(pressure * 1.25f, 8.f);               // measured: a high ceiling and a slow history left nets stuck for good
        if (clean || round % 25 == 0) fprintf(stderr, "round %d: %d clashes in %zu nets, %.0f s\n", round, bad, stuck.size(), spent());
    }
    if (!clean && !best.empty()) { back(); judge(0); }        // the nearest it came, and not where it happened to stop
    fprintf(stderr, "%s after %d rounds: %zu nets clash, %.0f s\n", clean ? "settled" : "gave up", round, stuck.size(), spent());
    auto save = [&] {
        FILE* f = stdout; fprintf(f, "{\"clean\":%s,\"nets\":[", clean ? "true" : "false");
        for (int i = 0; i < COUNT; i++) {
            vector<Cell> where; if (!clean) clashes(nets[i], i + 1, 0, &where);
            fprintf(f, "%s{\"routed\":%s,\"clashes\":[", i ? "," : "", impossible.count(i) ? "false" : "true");
            for (size_t k = 0; k < where.size(); k++) fprintf(f, "%s[%d,%d,%d]", k ? "," : "", where[k][0], where[k][1], where[k][2]);
            fprintf(f, "],\"paths\":[");
            for (size_t p = 0; p < nets[i].paths.size(); p++) { fprintf(f, "%s[", p ? "," : ""); for (size_t k = 0; k < nets[i].paths[p].size(); k++) { auto& c = nets[i].paths[p][k]; fprintf(f, "%s[%d,%d,%d]", k ? "," : "", c[0], c[1], c[2]); } fprintf(f, "]"); }
            fprintf(f, "]}");
        }
        fprintf(f, "]}\n"); if (fflush(f)) exit(2);              // nobody is listening any more
    };
    if (clean) {                                              // tidy up: route each net again with the others fixed, keep what is better
        save();                                               // a legal answer is kept from the moment there is one, whatever happens next
        keep_company(true); WISH = PARALLEL; fill(history.track.begin(), history.track.end(), 0.f); fill(history.via.begin(), history.via.end(), 0.f);
        const double until = spent() + tidy; bool better = true;                                   // until a whole round changes nothing worth a tenth of a millimetre
        for (int round = 0; round < 14 && better && spent() < until; round++) {
            shuffle(); better = false;
            for (int i : order) {
                count(nets[i], -1); Net old = nets[i]; double was = price(old, i + 1);
                if (!impossible.count(i) && (!route(nets[i], i + 1, 0, true, true) || price(nets[i], i + 1) > was + 1e-3)) nets[i] = old;
                better |= price(nets[i], i + 1) < was - 1; count(nets[i], 1);
            }
        }
        auto total = [&](const vector<int>& some) { double sum = 0; for (int i : some) { count(nets[i], -1); sum += price(nets[i], i + 1); count(nets[i], 1); } return sum; };
        auto near = [&](int a, int b) {                       // a rough distance: between the middles of two nets and between their ends
            auto box = [&](int i) { array<double, 4> q{1e9, 1e9, -1e9, -1e9}; for (auto& g : nets[i].pieces) for (auto& c : g) { q[0] = min(q[0], double(c[1])); q[1] = min(q[1], double(c[2])); q[2] = max(q[2], double(c[1])); q[3] = max(q[3], double(c[2])); } return q; };
            auto p = box(a), q = box(b); double d = 0; for (int k = 0; k < 4; k++) d += fabs(p[k] - q[k]); return d; };
        vector<vector<int>> mates(COUNT); vector<int> movable;
        for (int i = 0; i < COUNT; i++) if (!impossible.count(i) && nets[i].pieces.size() > 1) movable.push_back(i);
        for (int i : movable) { vector<pair<double, int>> by; for (int j : movable) if (j != i) by.push_back({near(i, j), j}); sort(by.begin(), by.end()); for (size_t k = 0; k < by.size() && k < 7; k++) mates[i].push_back(by[k].second); }
        int idle = 0, tried = 0, kept = 0;
        while (PARALLEL > 0 && movable.size() > 1 && spent() < until && idle < 40 * int(movable.size())) {
            vector<int> group{movable[rand() % movable.size()]}; size_t want = 2 + rand() % 3;
            for (int guard = 0; group.size() < want && guard < 20; guard++) { auto& m = mates[group[0]]; if (m.empty()) break; int j = m[rand() % m.size()]; if (find(group.begin(), group.end(), j) == group.end()) group.push_back(j); }
            vector<int> judged = movable; if (movable.size() > 40) { set<int> s(group.begin(), group.end()); for (int i : group) s.insert(mates[i].begin(), mates[i].end()); judged.assign(s.begin(), s.end()); }
            double was = total(judged); vector<Net> old; for (int i : group) old.push_back(nets[i]);
            for (int i : group) count(nets[i], -1);
            vector<char> laid(group.size(), 0); bool good = true;
            for (size_t k = 0; k < group.size() && good; k++) { int i = group[k]; good = route(nets[i], i + 1, 0, true, false); if (good) { count(nets[i], 1); laid[k] = 1; } }
            if (good) for (size_t k = 0; k < group.size(); k++) { int i = group[k]; count(nets[i], -1); Net one = nets[i]; if (!route(nets[i], i + 1, 0, true, false) || price(nets[i], i + 1) > price(one, i + 1)) nets[i] = one; count(nets[i], 1); }
            tried++; idle++;
            if (good && total(judged) < was - .5) { idle = 0; kept++; continue; }
            for (size_t k = 0; k < group.size(); k++) { if (laid[k]) count(nets[group[k]], -1); nets[group[k]] = old[k]; }
            for (int i : group) count(nets[i], 1);
        }
        for (int i : movable) { count(nets[i], -1); Net old = nets[i]; if (spent() > until + .25 * tidy || !route(nets[i], i + 1, 0, true, true) || price(nets[i], i + 1) > price(old, i + 1) + 1e-3) nets[i] = old; count(nets[i], 1); }
        fprintf(stderr, "groups: %d tried, %d kept, %.0f s\n", tried, kept, spent());
    }
    save(); return clean && impossible.empty() ? 0 : 1;
}
