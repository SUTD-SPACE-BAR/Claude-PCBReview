// pinassign.cpp - choose MCU pins (and connector contacts) by simulated annealing around a live grid router.
//
// Every candidate assignment is judged by actually routing it: each net gets a path on a multi-layer grid that
// holds the board's existing copper, and the score is
//     sum over nets of  weight * (length_mm + via_cost * vias + uturn_cost * uturns)  +  clash_cost * clashes  +  rule penalties
// pinassign/problem.py writes the input file and pinassign/search.py reads the result. Compiled on first use by native/__init__.py.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <map>
#include <numeric>
#include <random>
#include <set>
#include <string>
#include <vector>
using namespace std;

// ---------------------------------------------------------------- problem
static int NX, NY, NL, PLANE, TOTAL;                       // grid size; PLANE = NX*NY; TOTAL = PLANE*NL
static double PITCH = .4, VIA_COST = 5, UTURN_COST = 12, CLASH_COST = 90, FAIL_COST = 3000;
static double clashNow = 15;                               // clash price during the search, rises to CLASH_COST
static vector<vector<int>> owner;                          // per layer: 0 free, k = only net id k, -1 blocked
static vector<int> viaOwner;                               // the same for a via at this spot
struct Escape { int node; double dist; };
struct Pin { int line = 0; vector<pair<int, int>> timers; vector<Escape> esc; };   // line = interrupt number; timers = (timer, channel)
static map<int, Pin> pins;
struct Net {
  string name; int id = 0; double w = 1; bool pair = false; int conn = 0;          // conn: 0 no connector, 1 any contact, 2 its assigned contact
  vector<vector<int>> groups;                              // each group must be reached at one of its nodes
  vector<int> choice; int bus = -1, role = -1; string sig; // where the pin options come from
  int pin = 0, contact = -1, mate = -1; bool lower = false, frozen = false, pinned = false;
  vector<int> path; int vias = 0, uturns = 0, open = 0; double len = 0;      // open = targets no path was found to
};
static vector<Net> N; static map<string, int> netIx;
struct Bus { string name; vector<string> roles, insts; vector<int> inst; map<string, map<string, vector<int>>> opt; map<pair<int, int>, double> discourage; };
static vector<Bus> buses; static map<string, int> busIx;
static set<int> reserved_; static vector<vector<int>> uniq; static vector<vector<int>> timerSets;
// connector
static vector<int> contactAt;                              // node -> contact key (contact, or 1000+contact on the mating board)
static map<int, vector<int>> contactNodes; static int CMIN = 0, CMAX = 0;
static vector<int> slotOf;                                 // contact -> net, or one of:
enum { GROUND = -1, POWER = -2, TAKEN = -3, FIXED = -9 };      // TAKEN: a net outside this study is already there
static set<int> guarded, held;             // held: signals whose contact may not change
static bool pairEven = false; static int pairStart = 0; static map<int, vector<vector<int>>> ownGroups;

// ---------------------------------------------------------------- occupancy
static vector<short> use_; static vector<int> diag, seen, dseen; static vector<float> hist; static int seenId = 0; static long over = 0, cross = 0;
static mt19937 rng; static double rnd() { return uniform_real_distribution<double>(0, 1)(rng); } static int ri(int n) { return int(rng() % n); }
inline int id3(int l, int j, int i) { return (l * NY + j) * NX + i; }
inline bool inside(int j, int i) { return j >= 0 && j < NY && i >= 0 && i < NX; }
static const int D4J[4] = {0, 0, 1, -1}, D4I[4] = {1, -1, 0, 0};
static void bump(int n, int s) { if (seen[n] == seenId) return; seen[n] = seenId; over -= max(0, use_[n] - 1); use_[n] += s; over += max(0, use_[n] - 1); }
// two traces can cross on the diagonals of one grid cell without sharing a node, so cells are counted as well
inline int cell(int l, int j, int i, int J, int I, int &d) { d = ((J - j) * (I - i) > 0) ? 0 : 1; return id3(l, min(j, J), min(i, I)) * 2; }
static void bumpDiag(int l, int j, int i, int J, int I, int s) {
  int d, c = cell(l, j, i, J, I, d); if (dseen[c + d] == seenId) return; dseen[c + d] = seenId;
  cross -= min(diag[c], diag[c + 1]); diag[c + d] += s; cross += min(diag[c], diag[c + 1]);
}
static double clashes() { return over + 1.5 * cross; }
static void occupy(const Net &n, int s) {                  // a via takes its node and the 4 around it on every layer; a pair is 3 nodes wide
  seenId++; const auto &p = n.path;
  for (size_t a = 0; a < p.size(); a++) {
    if (p[a] < 0) continue; int l = p[a] / PLANE, r = p[a] % PLANE, j = r / NX, i = r % NX; bump(p[a], s);
    if (contactAt[p[a]] >= 0) for (int z : contactNodes[contactAt[p[a]]]) bump(z, s);
    if (n.pair) for (int k = 0; k < 4; k++) if (inside(j + D4J[k], i + D4I[k])) bump(id3(l, j + D4J[k], i + D4I[k]), s);
    if (a + 1 == p.size() || p[a + 1] < 0) continue; int L = p[a + 1] / PLANE, q = p[a + 1] % PLANE, J = q / NX, I = q % NX;
    if (L != l) { for (int m = 0; m < NL; m++) { bump(id3(m, j, i), s); for (int k = 0; k < 4; k++) if (inside(j + D4J[k], i + D4I[k])) bump(id3(m, j + D4J[k], i + D4I[k]), s); } }
    else if (j != J && i != I) bumpDiag(l, j, i, J, I, s);
  }
}

// ---------------------------------------------------------------- router (A*)
static vector<float> dist_; static vector<int> from_, stamp_; static vector<char> isTarget; static int stampId = 0; static double cx0, cx1, cy0, cy1;
static bool leg(const Net &n, const vector<pair<int, double>> &src, bool anyContact, vector<int> &out, double x0, double y0, double x1, double y1) {
  stampId++; typedef pair<float, int> P; static vector<P> h; h.clear(); const double w = n.w, K = clashNow;
  auto H = [&](int nd) { int r = nd % PLANE; double x = r % NX, y = r / NX, dx = max({x0 - x, 0.0, x - x1}), dy = max({y0 - y, 0.0, y - y1}); return w * 1.15 * PITCH * (max(dx, dy) + .414 * min(dx, dy)); };
  auto relax = [&](int m, double c, int f) { if (stamp_[m] != stampId || c < dist_[m] - 1e-4) { stamp_[m] = stampId; dist_[m] = float(c); from_[m] = f; h.push_back({float(-(c + H(m))), m}); push_heap(h.begin(), h.end()); } };
  for (auto &s : src) relax(s.first, s.second, -1);
  while (!h.empty()) {
    pop_heap(h.begin(), h.end()); P t = h.back(); h.pop_back(); int nd = t.second; double g = dist_[nd]; if (-t.first > g + H(nd) + 1e-2) continue;
    if (isTarget[nd] || (anyContact && contactAt[nd] >= 0)) { for (int c = nd; c >= 0; c = from_[c]) out.push_back(c); reverse(out.begin(), out.end()); return true; }
    int l = nd / PLANE, r = nd % PLANE, j = r / NX, i = r % NX; static const int dj[8] = {0, 0, 1, -1, 1, 1, -1, -1}, di[8] = {1, -1, 0, 0, 1, -1, 1, -1};
    for (int k = 0; k < 8; k++) {
      int J = j + dj[k], I = i + di[k]; if (!inside(J, I)) continue; int m = id3(l, J, I), o = owner[l][J * NX + I];
      if (!isTarget[m]) { if (o != 0 && o != n.id) continue; if (contactAt[m] >= 0 && !anyContact) continue; }
      double c = g + w * PITCH * (k < 4 ? 1 : 1.414) + K * use_[m] + hist[m];
      if (n.pair) for (int z = 0; z < 4; z++) { int a = J + D4J[z], b = I + D4I[z]; if (!inside(a, b)) { c += K; continue; } int q = id3(l, a, b), ow = owner[l][a * NX + b]; if (ow != 0 && ow != n.id && contactAt[q] < 0) c += .6 * K; c += .5 * K * use_[q]; }
      if (k >= 4) { int d, q = cell(l, j, i, J, I, d); c += 1.5 * K * diag[q + 1 - d]; }
      relax(m, c, nd);
    }
    if (viaOwner[r] == 0 || viaOwner[r] == n.id) for (int L = 0; L < NL; L++) if (L != l) {
      int m = id3(L, j, i), o = owner[L][r]; if ((o != 0 && o != n.id) || contactAt[m] >= 0) continue; double c = g + w * VIA_COST + K * use_[m] + hist[m];
      for (int q = 0; q < NL; q++) for (int k = 0; k < 4; k++) if (inside(j + D4J[k], i + D4I[k])) c += .34 * K * use_[id3(q, j + D4J[k], i + D4I[k])];
      relax(m, c, nd);
    }
  }
  return false;
}
static int countUturns(const vector<int> &p) {             // heading over 2.4 mm windows; a total swing over 135 degrees is a U-turn
  int W = max(2, int(lround(2.4 / PITCH))), S = max(1, W / 2), T = 0; vector<pair<double, double>> q;
  auto check = [&] { if (int(q.size()) > 2 * W + 2) { vector<double> h; for (size_t a = 0; a + W < q.size(); a += S) h.push_back(atan2(q[a + W].second - q[a].second, q[a + W].first - q[a].first)); double acc = 0, mx = 0, mn = 0; for (size_t a = 1; a < h.size(); a++) { double d = h[a] - h[a - 1]; while (d > M_PI) d -= 2 * M_PI; while (d < -M_PI) d += 2 * M_PI; acc += d; mx = max(mx, acc); mn = min(mn, acc); } if (mx - mn > 2.36) T++; } q.clear(); };
  for (int a : p) { if (a < 0) { check(); continue; } int r = a % PLANE; pair<double, double> z{r % NX, r / NX}; if (q.empty() || q.back() != z) q.push_back(z); } check(); return T;
}
static void measure(Net &n) { n.vias = 0; n.len = 0; auto &p = n.path; for (size_t a = 0; a + 1 < p.size(); a++) { if (p[a] < 0 || p[a + 1] < 0) continue; if (p[a] / PLANE != p[a + 1] / PLANE) n.vias++; else { int x = p[a] % PLANE, y = p[a + 1] % PLANE; n.len += PITCH * ((x % NX != y % NX && x / NX != y / NX) ? 1.414 : 1); } } n.uturns = countUturns(p); }
static void route(Net &n) {
  n.path.clear(); if (n.conn == 1) n.contact = -1; vector<pair<int, double>> src; double failed = 0; n.open = 0;
  if (n.lower) { auto &c = contactNodes[1000 + n.contact]; if (n.pair) src.push_back({c[0] + pairStart, n.w}); else for (int q : c) src.push_back({q, 0}); }
  else for (auto &e : pins[n.pin].esc) if (owner[e.node / PLANE][e.node % PLANE] == 0 || owner[e.node / PLANE][e.node % PLANE] == n.id) src.push_back({e.node, n.w * e.dist + clashNow * use_[e.node]});
  auto todo = n.groups; bool any = n.conn == 1, first = true;
  while (!todo.empty() || any) {
    vector<int> best; double x0 = 1e9, x1 = -1, y0 = 1e9, y1 = -1; for (auto &g : todo) for (int a : g) { isTarget[a] = 1; int r = a % PLANE; x0 = min<double>(x0, r % NX); x1 = max<double>(x1, r % NX); y0 = min<double>(y0, r / NX); y1 = max<double>(y1, r / NX); }
    if (any) { x0 = min(x0, cx0); x1 = max(x1, cx1); y0 = min(y0, cy0); y1 = max(y1, cy1); }
    bool ok = leg(n, src, any, best, x0, y0, x1, y1); for (auto &g : todo) for (int a : g) isTarget[a] = 0;
    if (!ok) { n.open = int(todo.size()) + any; failed = FAIL_COST / n.w * n.open; break; }
    int e = best.back(); size_t hit = todo.size(); for (size_t a = 0; a < todo.size(); a++) if (find(todo[a].begin(), todo[a].end(), e) != todo[a].end()) { hit = a; break; }
    if (first) { src.clear(); first = false; }               // later branches start from the copper already laid, not from the pin
    if (hit < todo.size()) { for (int q : todo[hit]) src.push_back({q, 0}); todo.erase(todo.begin() + hit); } else { n.contact = contactAt[e]; any = false; }
    for (int q : best) src.push_back({q, 0}); if (!n.path.empty()) n.path.push_back(-1); n.path.insert(n.path.end(), best.begin(), best.end());
  }
  measure(n); n.len += failed;
}

// ---------------------------------------------------------------- assignment and rules
static vector<int> *options(int a) { Net &n = N[a]; if (!n.choice.empty()) return &n.choice; if (n.bus >= 0) return &buses[n.bus].opt[buses[n.bus].insts[buses[n.bus].inst[n.role]]][n.sig]; return nullptr; }
static map<int, int> at;                                   // pin -> net
static void unplace(int a) { auto it = at.find(N[a].pin); if (it != at.end() && it->second == a) at.erase(it); N[a].pin = -1; }
static bool place(int a, int depth, set<int> &changed) {   // random legal pin; if all are taken, push another net off (depth times at most)
  auto *o = options(a); if (!o || o->empty()) return false; auto v = *o; shuffle(v.begin(), v.end(), rng); int old = N[a].pin;
  for (int p : v) { if (reserved_.count(p)) continue; auto it = at.find(p); if (it == at.end() || it->second == a) { unplace(a); at[p] = a; N[a].pin = p; changed.insert(a); return true; } }
  if (depth > 0) for (int p : v) {
    if (reserved_.count(p)) continue; int b = at[p]; auto *q = options(b); if (N[b].pinned || !q || q->size() < 2) continue;
    unplace(a); at[p] = a; N[a].pin = p; N[b].pin = -1; if (place(b, depth - 1, changed)) { changed.insert(a); return true; }
    N[b].pin = p; at[p] = b; N[a].pin = old; if (old > 0) at[old] = a;
  }
  return false;
}
static int timersSatisfied(size_t k, set<int> &used) {     // give each set of PWM nets one timer of its own, all on different channels
  if (k == timerSets.size()) return 0; int best = timersSatisfied(k + 1, used); set<int> cand; for (auto &t : pins[N[timerSets[k][0]].pin].timers) cand.insert(t.first);
  for (int t : cand) { if (used.count(t)) continue; set<int> ch; bool ok = true; for (int a : timerSets[k]) { bool got = false; for (auto &x : pins[N[a].pin].timers) if (x.first == t && ch.insert(x.second).second) { got = true; break; } ok = ok && got; }
    if (ok) { used.insert(t); best = max(best, 1 + timersSatisfied(k + 1, used)); used.erase(t); if (best == int(timerSets.size() - k)) break; } }
  return best;
}
static bool isGround(int c) { return c < 1 || c >= int(slotOf.size()) || slotOf[c] == GROUND || slotOf[c] == FIXED; } static bool isSupply(int c) { return isGround(c) || slotOf[c] == POWER; } static int opposite(int c) { return c % 2 ? c + 1 : c - 1; }
static double rules() {
  double s = 0; for (auto &b : buses) for (auto &d : b.discourage) if (b.inst[d.first.first] == d.first.second) s += d.second;
  for (auto &u : uniq) { map<int, int> c; for (int a : u) c[pins[N[a].pin].line]++; for (auto &x : c) s += 400 * (x.second - 1); }
  if (!timerSets.empty()) { set<int> used; s += 500.0 * (int(timerSets.size()) - timersSatisfied(0, used)); }
  if (!slotOf.empty()) for (auto &n : N) if (n.conn == 2 && !n.lower) {
    int c = n.contact; bool g = guarded.count(netIx[n.name]); vector<int> around = n.pair ? vector<int>{c - 2, c + 4, opposite(c), opposite(c + 2)} : vector<int>{c - 2, c + 2, opposite(c)};
    if (g) { for (int q : around) s += isGround(q) ? 0 : isSupply(q) ? 15 : 60; } else if (n.w >= 5) { bool near = false; for (int q : around) near = near || isSupply(q); if (!near) s += 25; } }
  return s;
}
static double wire() { double s = 0; for (auto &n : N) s += n.w * (n.len + VIA_COST * n.vias + UTURN_COST * n.uturns); return s; }
static double cost() { return wire() + clashNow * clashes() + rules(); }
static void setContact(int a, int c) { N[a].contact = c; int m = N[a].mate; auto g = contactNodes[c]; if (N[a].pair) { auto &z = contactNodes[c + 2]; g.insert(g.end(), z.begin(), z.end()); } N[a].groups = ownGroups[a]; N[a].groups.push_back(g); if (m >= 0) N[m].contact = c; }
static void reroute(vector<int> v) { sort(v.begin(), v.end(), [](int a, int b) { return N[a].w > N[b].w; }); for (int a : v) occupy(N[a], -1); for (int a : v) { route(N[a]); occupy(N[a], 1); } }

static void fatal(const string &s) { cerr << "router: " << s << "\n"; exit(2); }
int main(int argc, char **argv) {
  if (argc != 6) fatal("usage: router problem.txt seconds seed out.json fresh|warm|routes");
  ifstream f(argv[1]); if (!f) fatal("cannot open the problem file"); double secs = atof(argv[2]); rng.seed(atoi(argv[3])); string mode = argv[5], k; map<string, vector<int>> startRoute; map<string, int> startContact; map<int, pair<int, int>> pairPins;
  auto ints = [&] { int n; f >> n; vector<int> v(n); for (int &x : v) f >> x; return v; }; auto netOf = [&](const string &s) { auto it = netIx.find(s); if (it == netIx.end()) fatal("unknown signal " + s); return it->second; };
  while (f >> k && k != "END") {
    if (k == "GRID") { f >> NX >> NY >> NL; PLANE = NX * NY; TOTAL = PLANE * NL; owner.assign(NL, vector<int>(PLANE)); contactAt.assign(TOTAL, -1); for (auto &o : owner) for (int &x : o) f >> x; viaOwner.resize(PLANE); for (int &x : viaOwner) f >> x; }
    else if (k == "COST") f >> PITCH >> VIA_COST >> UTURN_COST >> CLASH_COST;
    else if (k == "PIN") { int p, n, m; f >> p; Pin &q = pins[p]; f >> q.line >> n; q.timers.resize(n); for (auto &t : q.timers) f >> t.first >> t.second; f >> m; q.esc.resize(m); for (auto &e : q.esc) f >> e.node >> e.dist; }
    else if (k == "CONTACT") { int c; f >> c; auto v = ints(); contactNodes[c] = v; for (int x : v) { contactAt[x] = c; owner[x / PLANE][x % PLANE] = 0; } if (c < 1000) { CMIN = CMIN ? min(CMIN, c) : c; CMAX = max(CMAX, c); } }
    else if (k == "NET") { Net n; int p, g; f >> n.name >> n.id >> n.w >> p >> n.conn >> g; n.pair = p; while (g--) n.groups.push_back(ints()); netIx[n.name] = int(N.size()); N.push_back(n); }
    else if (k == "MATE") { string s; int id; f >> s >> id; int a = netOf(s); Net m; m.name = s + "~mate"; m.id = id; m.w = N[a].w; m.pair = N[a].pair; m.lower = true; m.conn = 2; m.pinned = true; m.groups.push_back(ints()); N[a].mate = int(N.size()); netIx[m.name] = int(N.size()); N.push_back(m); }
    else if (k == "FIX") { string s; int p; f >> s >> p; int a = netOf(s); N[a].pin = p; N[a].pinned = true; at[p] = a; }
    else if (k == "PAIRPINS") { int a, b; f >> a >> b; pairPins[a] = {a, b}; }
    else if (k == "CHOICE") { string s; f >> s; int a = netOf(s); N[a].choice = ints(); if (N[a].choice.empty()) fatal("no pin can do " + s); }
    else if (k == "BUS") { Bus b; int n; f >> b.name >> n; b.roles.resize(n); for (auto &r : b.roles) f >> r; f >> n; b.insts.resize(n); for (auto &r : b.insts) f >> r; if (b.insts.size() < b.roles.size()) fatal("more roles than peripherals on bus " + b.name); busIx[b.name] = int(buses.size()); buses.push_back(b); }
    else if (k == "OPTION") { string b, i, s; f >> b >> i >> s; buses[busIx.at(b)].opt[i][s] = ints(); }
    else if (k == "MEMBER") { string n, b, r, s; f >> n >> b >> r >> s; int a = netOf(n); auto &B = buses[busIx.at(b)]; N[a].bus = busIx.at(b); N[a].role = int(find(B.roles.begin(), B.roles.end(), r) - B.roles.begin()); N[a].sig = s; }
    else if (k == "DISCOURAGE") { string b, r, i; double p; f >> b >> r >> i >> p; auto &B = buses[busIx.at(b)]; B.discourage[{int(find(B.roles.begin(), B.roles.end(), r) - B.roles.begin()), int(find(B.insts.begin(), B.insts.end(), i) - B.insts.begin())}] = p; }
    else if (k == "RESERVE") { for (int p : ints()) reserved_.insert(p); }
    else if (k == "UNIQUE" || k == "TIMER") { int n; f >> n; vector<int> v; while (n--) { string s; f >> s; v.push_back(netOf(s)); } (k == "UNIQUE" ? uniq : timerSets).push_back(v); }
    else if (k == "SLOTS") { slotOf = ints(); }
    else if (k == "HOLD") { string s; int c; f >> s >> c; held.insert(netOf(s)); startContact[s] = c; }
    else if (k == "GUARD") { string s; f >> s; guarded.insert(netOf(s)); }
    else if (k == "PAIRCONTACT") { int e; f >> e >> pairStart; pairEven = e; }
    else if (k == "START") { string s; int p; f >> s >> p; N[netOf(s)].pin = p; }
    else if (k == "STARTROLE") { string b, r, i; f >> b >> r >> i; auto &B = buses[busIx.at(b)]; if (B.inst.empty()) B.inst.assign(B.roles.size(), 0); B.inst[find(B.roles.begin(), B.roles.end(), r) - B.roles.begin()] = int(find(B.insts.begin(), B.insts.end(), i) - B.insts.begin()); }
    else if (k == "STARTCONTACT") { string s; int c; f >> s >> c; startContact[s] = c; }
    else if (k == "ROUTE") { string s; f >> s; startRoute[s] = ints(); }
    else if (k == "FREEZE") { string s; f >> s; int a = netOf(s); N[a].frozen = N[a].pinned = true; }
    else fatal("unknown keyword " + k);
  }
  if (k != "END") fatal("the problem file is cut short");
  for (auto &p : pairPins) { auto e = pins[p.second.second].esc; auto &d = pins[p.first].esc; d.insert(d.end(), e.begin(), e.end()); reserved_.insert(p.second.second); }
  use_.assign(TOTAL, 0); hist.assign(TOTAL, 0); seen.assign(TOTAL, 0); diag.assign(2 * TOTAL, 0); dseen.assign(2 * TOTAL, 0); dist_.assign(TOTAL, 0); from_.assign(TOTAL, 0); stamp_.assign(TOTAL, 0); isTarget.assign(TOTAL, 0);
  cx0 = cy0 = 1e9; cx1 = cy1 = -1; for (auto &c : contactNodes) if (c.first < 1000) for (int x : c.second) { int r = x % PLANE; cx0 = min<double>(cx0, r % NX); cx1 = max<double>(cx1, r % NX); cy0 = min<double>(cy0, r / NX); cy1 = max<double>(cy1, r / NX); }
  for (auto &n : N) if (n.pinned && n.pin > 0) reserved_.insert(n.pin);
  vector<int> movable, live, onConn; for (size_t a = 0; a < N.size(); a++) { if (!N[a].frozen) live.push_back(int(a)); if (!N[a].pinned && (!N[a].choice.empty() || N[a].bus >= 0)) movable.push_back(int(a)); if (N[a].conn == 2 && !N[a].lower) { onConn.push_back(int(a)); ownGroups[int(a)] = N[a].groups; } }

  // ---- starting assignment
  bool fresh = mode == "fresh"; if (mode == "routes") movable.clear();
  if (fresh && !movable.empty()) {
    bool good = false; auto at0 = at; for (int t = 0; t < 200000 && !good; t++) {
      at = at0; for (int a : movable) N[a].pin = -1; for (auto &b : buses) { bool fixed = false; for (auto &n : N) if (n.bus == busIx[b.name] && n.pinned) fixed = true; if (fixed && !b.inst.empty()) continue; vector<int> v(b.insts.size()); iota(v.begin(), v.end(), 0); shuffle(v.begin(), v.end(), rng); b.inst.assign(v.begin(), v.begin() + b.roles.size()); }
      good = true; set<int> ch; auto m = movable; sort(m.begin(), m.end(), [](int a, int b) { return options(a)->size() < options(b)->size(); }); for (int a : m) if (!place(a, 2, ch)) { good = false; break; }
    } if (!good) fatal("no legal pin assignment exists for these signals (checked 200000 random ones)");
  }
  for (auto &b : buses) if (b.inst.empty()) { b.inst.resize(b.roles.size()); iota(b.inst.begin(), b.inst.end(), 0); }
  for (size_t a = 0; a < N.size(); a++) if (!N[a].lower) { if (N[a].pin <= 0) fatal("no starting pin for " + N[a].name); auto it = at.find(N[a].pin); if (it != at.end() && it->second != int(a)) fatal("two signals start on one pin: " + N[a].name + ", " + N[it->second].name); at[N[a].pin] = int(a); }
  if (!onConn.empty()) { auto v = onConn; sort(v.begin(), v.end(), [](int a, int b) { return N[a].pair != N[b].pair ? N[a].pair : N[a].w > N[b].w; });
    for (int pass = 0; pass < 3; pass++) for (int a : v) { bool have = startContact.count(N[a].name); if ((held.count(a) ? 0 : have ? 1 : 2) != pass) continue; int want = have ? startContact[N[a].name] : CMIN + ri(CMAX - CMIN + 1), bc = -1; double bd = 1e9; for (int c = CMIN; c <= CMAX; c++) { if (slotOf[c] != GROUND || (N[a].pair && ((pairEven && c % 2) || c + 2 > CMAX || slotOf[c + 2] != GROUND))) continue; double d = abs(c - want) + .01 * rnd(); if (d < bd) { bd = d; bc = c; } } if (bc < 0) fatal("not enough free contacts"); if (held.count(a) && bc != want) fatal("contact " + to_string(want) + " is not free for " + N[a].name); slotOf[bc] = a; if (N[a].pair) slotOf[bc + 2] = a; setContact(a, bc); } }
  for (auto &r : startRoute) { int a = netOf(r.first); N[a].path = r.second; measure(N[a]); if (N[a].conn == 1) for (int x : r.second) if (x >= 0 && contactAt[x] >= 0) N[a].contact = contactAt[x]; occupy(N[a], 1); }
  { vector<int> v; for (int a : live) if (N[a].path.empty()) v.push_back(a); sort(v.begin(), v.end(), [](int a, int b) { return N[a].w > N[b].w; }); for (int a : v) { route(N[a]); occupy(N[a], 1); } }

  // ---- negotiated-congestion passes: contested nodes get dearer every pass (PathFinder), a clean start for a warm search
  auto clock0 = chrono::steady_clock::now(); auto elapsed = [&] { return chrono::duration<double>(chrono::steady_clock::now() - clock0).count(); }; double usedUp = 0;
  if (!fresh) {
    double price = 6, best = startRoute.empty() ? 1e18 : wire() + CLASH_COST * clashes(); vector<Net> keep = N; auto v = live; while (elapsed() < secs * .35) {
      clashNow = min(CLASH_COST, price); price *= 1.12; shuffle(v.begin(), v.end(), rng); stable_sort(v.begin(), v.end(), [](int a, int b) { return N[a].w > N[b].w; }); for (int a : v) { occupy(N[a], -1); route(N[a]); occupy(N[a], 1); }
      double s = wire() + CLASH_COST * clashes(); if (s < best) { best = s; keep = N; } if (clashes() == 0 && clashNow >= CLASH_COST) break; for (int a = 0; a < TOTAL; a++) { if (use_[a] > 1) hist[a] += 5 * (use_[a] - 1); if (diag[2 * a] && diag[2 * a + 1]) hist[a] += 5; }
    } for (auto &n : N) occupy(n, -1); N = keep; for (auto &n : N) occupy(n, 1); fill(hist.begin(), hist.end(), 0); clashNow = CLASH_COST; usedUp = elapsed();
  }

  // ---- simulated annealing: try a change, re-route what it touches, keep it if better, or sometimes if worse (less often as T falls)
  vector<int> swappable; for (size_t b = 0; b < buses.size(); b++) { bool ok = !movable.empty(); for (auto &n : N) if (n.bus == int(b) && n.pinned) ok = false; if (ok && (buses[b].roles.size() > 1 || buses[b].insts.size() > buses[b].roles.size())) swappable.push_back(int(b)); }
  double cur = cost(), best = 1e18; long tries = 0, kept = 0; vector<Net> bN; vector<int> bSlot; vector<vector<int>> bInst; auto snapshot = [&] { best = cur; bN = N; bSlot = slotOf; bInst.clear(); for (auto &b : buses) bInst.push_back(b.inst); }; bool contacts = onConn.size() > held.size() && mode != "routes"; if (!fresh) snapshot();
  while (true) {
    double t = (elapsed() - usedUp) / max(1e-9, secs - usedUp); if (t > 1) break; double T = fresh ? 120 * pow(.012, t) : 30 * pow(.035, t), K = fresh ? 12 + (CLASH_COST - 12) * t * t : CLASH_COST; if (fabs(K - clashNow) > 1) { clashNow = K; cur = cost(); best = 1e18; } tries++;
    set<int> ch; auto at0 = at; auto slot0 = slotOf; vector<int> pin0, con0; vector<vector<int>> inst0; for (auto &n : N) { pin0.push_back(n.pin); con0.push_back(n.contact); } for (auto &b : buses) inst0.push_back(b.inst); bool ok = true; double q = rnd();
    auto undo = [&] { at = at0; slotOf = slot0; for (size_t a = 0; a < N.size(); a++) { N[a].pin = pin0[a]; if (N[a].conn == 2 && !N[a].lower && N[a].contact != con0[a]) setContact(int(a), con0[a]); } for (size_t b = 0; b < buses.size(); b++) buses[b].inst = inst0[b]; };
    vector<Net> before;
    if (contacts && (movable.empty() ? q < .7 : q < .35)) {
      int a = onConn[ri(int(onConn.size()))]; if (held.count(a)) continue; int c = rnd() < .6 ? N[a].contact + ri(13) - 6 : CMIN + ri(CMAX - CMIN + 1), o = N[a].contact; if (c < CMIN || c > CMAX || c == o) continue;
      if (N[a].pair) { if ((pairEven && c % 2) || c + 2 > CMAX) continue; vector<int> out, room; slotOf[o] = slotOf[o + 2] = GROUND; for (int z : {c, c + 2}) { if (slotOf[z] < GROUND || (slotOf[z] >= 0 && (N[slotOf[z]].pair || held.count(slotOf[z])))) ok = false; else if (slotOf[z] >= 0) { out.push_back(slotOf[z]); slotOf[z] = GROUND; } } if (!ok) { slotOf = slot0; continue; }
        slotOf[c] = slotOf[c + 2] = a; for (int z : {o, o + 2}) if (slotOf[z] == GROUND) room.push_back(z); if (room.size() < out.size()) { slotOf = slot0; continue; } for (size_t z = 0; z < out.size(); z++) { slotOf[room[z]] = out[z]; ch.insert(out[z]); } ch.insert(a); }
      else { int b = slotOf[c]; if (b < GROUND || (b >= 0 && (N[b].pair || held.count(b)))) continue; slotOf[o] = b; slotOf[c] = a; ch.insert(a); if (b >= 0) ch.insert(b); }
      set<int> both; for (int x : ch) { both.insert(x); if (N[x].mate >= 0) both.insert(N[x].mate); } for (int x : both) before.push_back(N[x]); for (int x : both) occupy(N[x], -1); for (int x : ch) for (int z = CMIN; z <= CMAX; z++) if (slotOf[z] == x) { setContact(x, z); break; } ch = both;
      vector<int> v(ch.begin(), ch.end()); shuffle(v.begin(), v.end(), rng); for (int x : v) { route(N[x]); occupy(N[x], 1); }
    } else {
      if (!movable.empty() && q < .60) ok = place(movable[ri(int(movable.size()))], 2, ch);
      else if (movable.size() > 1 && q < .68) { int a = movable[ri(int(movable.size()))], b = movable[ri(int(movable.size()))]; if (a == b) continue; auto has = [&](int n, int p) { auto *o = options(n); return find(o->begin(), o->end(), p) != o->end(); }; int pa = N[a].pin, pb = N[b].pin; if (!has(a, pb) || !has(b, pa)) continue; N[a].pin = pb; N[b].pin = pa; at[pb] = a; at[pa] = b; ch = {a, b}; }
      else if (!swappable.empty() && q < .88) { int b = swappable[ri(int(swappable.size()))]; auto &B = buses[b]; int r = ri(int(B.roles.size())), i = ri(int(B.insts.size())); if (B.inst[r] == i) continue; set<int> hit{r}; for (size_t z = 0; z < B.roles.size(); z++) if (B.inst[z] == i) { B.inst[z] = B.inst[r]; hit.insert(int(z)); } B.inst[r] = i;
        vector<int> v; for (int a : movable) if (N[a].bus == b && hit.count(N[a].role)) { unplace(a); v.push_back(a); } for (int a : v) if (N[a].pin < 0) ok = ok && place(a, 2, ch); }
      else { ch.insert(live[ri(int(live.size()))]); if (rnd() < .4) ch.insert(live[ri(int(live.size()))]); }
      if (!ok) { undo(); continue; }
      vector<int> v(ch.begin(), ch.end()); for (int a : v) { before.push_back(N[a]); before.back().pin = pin0[a]; } reroute(v);
    }
    double now = cost(); if (now <= cur || rnd() < exp((cur - now) / T)) { cur = now; kept++; if (cur < best - 1e-6) snapshot(); }
    else { for (int a : ch) occupy(N[a], -1); undo(); size_t i = 0; for (int a : ch) { N[a] = before[i++]; } for (int a : ch) occupy(N[a], 1); }
  }
  if (best < 1e17) { for (auto &n : N) occupy(n, -1); N = bN; slotOf = bSlot; for (size_t b = 0; b < buses.size(); b++) buses[b].inst = bInst[b]; for (auto &n : N) occupy(n, 1); }

  ofstream r(argv[4]); int V = 0, U = 0; double L = 0; for (auto &n : N) { V += n.vias; U += n.uturns; L += n.len; }
  r << "{\"wire\":" << wire() << ",\"rules\":" << rules() << ",\"clashes\":" << clashes() << ",\"vias\":" << V << ",\"uturns\":" << U << ",\"length\":" << L << ",\"tries\":" << tries << ",\"roles\":{"; bool c = false; for (auto &b : buses) for (size_t i = 0; i < b.roles.size(); i++) { r << (c ? "," : "") << "\"" << b.roles[i] << "\":\"" << b.insts[b.inst[i]] << "\""; c = true; }
  r << "},\"nets\":{"; c = false; for (auto &n : N) { r << (c ? "," : "") << "\"" << n.name << "\":{\"w\":" << n.w << ",\"pin\":" << n.pin << ",\"contact\":" << (n.contact % 1000) << ",\"vias\":" << n.vias << ",\"len\":" << n.len << ",\"uturns\":" << n.uturns << ",\"open\":" << n.open << ",\"path\":["; for (size_t a = 0; a < n.path.size(); a++) r << (a ? "," : "") << n.path[a]; r << "]}"; c = true; } r << "}}\n";
  printf("score %.0f = wire %.0f + rules %.0f + clashes %.0f x %.0f | vias %d uturns %d length %.0f mm | %ld tries, %ld kept\n", wire() + rules() + CLASH_COST * clashes(), wire(), rules(), clashes(), CLASH_COST, V, U, L, tries, kept); return 0;
}
