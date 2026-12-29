// Chọn kế hoạch cắt đúng tuyệt đối đơn hàng, tốn ít vải nhất, khi đã biết (hoặc đã ước lượng) chiều dài của từng tổ hợp cỡ.
// Khi đã chọn số lớp n1 >= n2 >= ... của các sơ đồ thì mỗi cỡ là một phương trình riêng a1 n1 + a2 n2 + ... = d. Vì vậy vét cạn được
// mọi bộ số lớp: giải từng cỡ, cỡ nào vô nghiệm thì bỏ ngay, rồi ghép các cỡ dưới giới hạn số bộ mỗi sơ đồ.
// Vào (stdin JSON): {"order":[d...],"max_sets":K,"cost":[[a...,mm]...],"max_markers":4,"marker_cost":mm,"spread_cost":mm,
//                    "max_layers":0 hoặc N,"top":20,"seconds":2,"threads":4}
// Ra: {"complete":true/false,"plans":[{"cost":mm,"markers":[[n,[a...]],...]}]}. Tổ hợp không có trong "cost" là không được dùng.
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <iostream>
#include <mutex>
#include <numeric>
#include <sstream>
#include <thread>
#include "../../legacy/solver/json.hpp"

using Clock = std::chrono::steady_clock;
constexpr int KM = 5;  // nhiều nhất 5 sơ đồ khác nhau

struct Plan { double cost; int k; int n[KM]; int c[KM]; };
struct Solver {
    std::vector<int> d;
    int S = 0, K = 0, maxLayers = 0, top = 20, kmax = 4;
    double mCost = 0, sCost = 0;
    std::vector<int> mul;
    std::vector<double> cost;  // theo mã tổ hợp (hệ đếm K+1), < 0 là không dùng được
    std::mutex mu;
    std::vector<Plan> best;
    std::atomic<double> cut{1e300};
    Clock::time_point end;
    std::atomic<bool> late{false};

    void offer(const Plan& p) {
        std::lock_guard<std::mutex> g(mu);
        if (p.cost >= cut) return;
        best.insert(std::upper_bound(best.begin(), best.end(), p, [](auto& a, auto& b) { return a.cost < b.cost; }), p);
        if (int(best.size()) > top) best.pop_back();
        if (int(best.size()) == top) cut = best.back().cost;
    }
    struct Rep { int a[KM]; };
    // Mọi cách viết v = a1 n1 + ... + ak nk, 0 <= a <= K.
    void reps(int v, const int* n, int k, int i, Rep& cur, std::vector<Rep>& out) const {
        if (i == k - 1) { if (v % n[i] == 0 && v / n[i] <= K) { cur.a[i] = v / n[i]; out.push_back(cur); } return; }
        int64_t rest = 0;
        for (int j = i + 1; j < k; j++) rest += int64_t(n[j]) * K;
        const int hi = std::min(K, v / n[i]);
        int lo = 0;
        if (v > rest) lo = int((v - rest + n[i] - 1) / n[i]);
        for (int a = lo; a <= hi; a++) { cur.a[i] = a; reps(v - a * n[i], n, k, i + 1, cur, out); }
    }
    struct Ws { std::vector<Rep> r[8]; int ord[8]; };
    void combine(const Ws& w, const int* n, int k, int s, int* sum, int* code, double base) {
        if (s == S) {
            double c = base;
            for (int m = 0; m < k; m++) {
                if (!sum[m] || (m && n[m] == n[m - 1] && code[m] <= code[m - 1])) return;  // số lớp bằng nhau: giữ một thứ tự
                for (int q = 0; q < m; q++) if (code[q] == code[m]) return;                 // trùng tổ hợp thì là kế hoạch ít sơ đồ hơn
                const double l = cost[code[m]];
                if (l < 0) return;
                c += l * n[m];
            }
            if (c < cut) { Plan p; p.cost = c; p.k = k; for (int m = 0; m < k; m++) p.n[m] = n[m], p.c[m] = code[m]; offer(p); }
            return;
        }
        for (auto& r : w.r[s]) {
            bool ok = true;
            for (int m = 0; m < k; m++) { sum[m] += r.a[m]; code[m] += r.a[m] * mul[s]; ok &= sum[m] <= K; }
            if (ok) combine(w, n, k, s + 1, sum, code, base);
            for (int m = 0; m < k; m++) { sum[m] -= r.a[m]; code[m] -= r.a[m] * mul[s]; }
        }
    }
    void test(const int* n, int k, Ws& w) {
        for (int s = 0; s < S; s++) { w.r[s].clear(); Rep c; reps(d[s], n, k, 0, c, w.r[s]); if (w.r[s].empty()) return; }
        double base = 0;
        for (int m = 0; m < k; m++) base += mCost + sCost * (maxLayers ? (n[m] + maxLayers - 1) / maxLayers : 1);
        int sum[KM] = {}, code[KM] = {};
        combine(w, n, k, 0, sum, code, base);
    }
    void layers(int* n, int k, int i, int g, int total, int dmax, Ws& w) {  // chọn n[i..k-1] không tăng, là bội của g
        if (late) return;
        if (i == k) { test(n, k, w); return; }
        const int hi = std::min(i ? n[i - 1] : dmax, dmax) / g;
        int used = 0;
        for (int j = 0; j < i; j++) used += n[j];
        const int need = (total + K - 1) / K - used;  // tổng số lớp phải đủ để mỗi lớp <= K bộ
        const int lo = std::max(1, (need + (k - i) * g - 1) / ((k - i) * g));
        for (int q = lo; q <= hi; q++) {
            n[i] = q * g;
            layers(n, k, i + 1, g, total, dmax, w);
            if (i == k - 2 ? Clock::now() > end : i == k - 1 && !(q & 255) && Clock::now() > end) late = true;
            if (late) return;
        }
    }
    // Ít tổ hợp dùng được (kho sơ đồ đã xếp): duyệt từng nhóm k tổ hợp rồi giải hệ phương trình số lớp. Nhóm độc lập tuyến tính có
    // đúng một nghiệm; nhóm thừa một ẩn thì thử từng giá trị của ẩn thừa.
    std::vector<std::vector<int>> cols;
    std::vector<int> colCode;
    void solveGroup(const int* id, int k) {
        double a[8][KM + 1];
        int where[KM], fre = -1, row = 0;
        for (int i = 0; i < S; i++) { for (int j = 0; j < k; j++) a[i][j] = cols[id[j]][i]; a[i][k] = d[i]; }
        for (int j = 0; j < k; j++) {
            int p = row;
            for (int i = row; i < S; i++) if (std::abs(a[i][j]) > std::abs(a[p][j])) p = i;
            if (row >= S || std::abs(a[p][j]) < 1e-9) { if (fre >= 0) return; fre = j; where[j] = -1; continue; }
            std::swap(a[p], a[row]);
            for (int i = 0; i < S; i++) if (i != row && a[i][j] != 0) { const double f = a[i][j] / a[row][j]; for (int q = j; q <= k; q++) a[i][q] -= f * a[row][q]; }
            where[j] = row++;
        }
        for (int i = row; i < S; i++) if (std::abs(a[i][k]) > 1e-6) return;
        int lo = 1, hi = fre < 0 ? 1 : *std::max_element(d.begin(), d.end()), step = 1;
        double c0 = k * mCost, c1 = 0;  // tổng vải theo ẩn thừa v là đường thẳng c0 + c1 v, chưa kể tiền bàn trải
        if (fre >= 0) {
            double vlo = 1, vhi = hi;
            for (int j = 0; j < k; j++) {
                const double l = cost[colCode[id[j]]];
                if (where[j] < 0) { c1 += l; continue; }
                const double* r = a[where[j]]; const double b0 = r[k] / r[j], b1 = -r[fre] / r[j];  // số lớp = b0 + b1 v, phải từ 1 trở lên
                c0 += l * b0; c1 += l * b1;
                if (std::abs(b1) < 1e-12) { if (b0 < 1 - 1e-6) return; }
                else if (b1 > 0) vlo = std::max(vlo, (1 - b0) / b1); else vhi = std::min(vhi, (1 - b0) / b1);
            }
            lo = int(std::ceil(vlo - 1e-6)); hi = int(std::floor(vhi + 1e-6));
            if (lo > hi) return;
            if (c1 < 0) std::swap(lo, hi), step = -1;  // đi từ đầu rẻ nhất, gặp chỗ đắt hơn mức cắt là dừng
        }
        for (int v = lo; step > 0 ? v <= hi : v >= hi; v += step) {
            if (fre >= 0 && c0 + c1 * v >= cut + 1e-6) return;
            Plan p; p.k = k; p.cost = 0;
            bool ok = true;
            for (int j = 0; j < k && ok; j++) {
                const double x = where[j] < 0 ? v : (a[where[j]][k] - (fre >= 0 ? a[where[j]][fre] * v : 0)) / a[where[j]][j];
                p.n[j] = int(std::lround(x)); p.c[j] = colCode[id[j]];
                ok = p.n[j] >= 1 && std::abs(x - p.n[j]) < 1e-6;
                if (ok) p.cost += cost[p.c[j]] * p.n[j] + mCost + sCost * (maxLayers ? (p.n[j] + maxLayers - 1) / maxLayers : 1);
            }
            if (!ok || p.cost >= cut) continue;
            for (int i = 0; i < S && ok; i++) { int t = 0; for (int j = 0; j < k; j++) t += cols[id[j]][i] * p.n[j]; ok = t == d[i]; }
            if (ok) offer(p);
        }
    }
    void groups(int* id, int k, int i) {
        if (late) return;
        if (i == k) { solveGroup(id, k); return; }
        for (id[i] = id[i - 1] + 1; id[i] < int(cols.size()); id[i]++) { groups(id, k, i + 1); if (i == 1 && Clock::now() > end) late = true; }
    }
    void runGroups(int threads) {
        for (int k = 1; k <= std::min(kmax, S + 1) && !late; k++) {
            std::atomic<int> next{0};
            std::vector<std::thread> th;
            for (int t = 0; t < threads; t++) th.emplace_back([&] { for (int q; (q = next++) < int(cols.size()) && !late;) { int id[KM] = {q}; groups(id, k, 1); } });
            for (auto& x : th) x.join();
        }
    }
    // Nhiều tổ hợp dùng được: vẫn duyệt theo nhóm k tổ hợp, nhưng tổ hợp cuối không phải thử từng cái bằng cách giải cả hệ. Chọn xong k-1 tổ hợp
    // thì khử được các phương trình thành vài hàng F với F·c = 0 cho mọi tổ hợp đã chọn; tổ hợp cuối c cắt n lớp phải thỏa (F·c) n = F·d ở mọi
    // hàng, nên một phép chia cho cả dãy tổ hợp là biết cái nào hợp. Thời gian không phụ thuộc đơn lớn hay nhỏ, và không bỏ sót kế hoạch nào.
    std::vector<std::vector<double>> colBy;  // colBy[cỡ][tổ hợp]
    struct Elim { int rows; double f[8][8], n[8]; };
    void pick(int* id, int t, int k, const Elim& e, bool dep, std::vector<uint8_t>& ok) {
        if (late) return;
        const int from = t ? id[t - 1] + 1 : 0, m = int(cols.size());
        if (t == k - 1) {
            int z = 0;
            for (int r = 1; r < e.rows; r++) if (std::abs(e.n[r]) > std::abs(e.n[z])) z = r;
            std::fill(ok.begin(), ok.end(), 1);
            const double nz = e.n[z];
            double g[256], h[256];
            for (int b = from; b < m; b += 256) {
                const int len = std::min(256, m - b);
                uint8_t* o = ok.data();
                auto row = [&](int r, double* out) {
                    for (int i = 0; i < len; i++) out[i] = 0;
                    for (int s = 0; s < S; s++) { const double f = e.f[r][s]; const double* c = colBy[s].data() + b; if (f != 0) for (int i = 0; i < len; i++) out[i] += f * c[i]; }
                };
                row(z, g);
                if (nz == 0) for (int i = 0; i < len; i++) o[i] = g[i] == 0;
                else for (int i = 0; i < len; i++) { const double q = nz / g[i]; o[i] = (q >= 1) & (q == std::floor(q)) & (q * g[i] == nz); }
                for (int r = 0; r < e.rows; r++) if (r != z) { row(r, h); const double nr = e.n[r]; if (nz == 0) for (int i = 0; i < len; i++) o[i] &= h[i] == 0; else for (int i = 0; i < len; i++) o[i] &= h[i] * nz == g[i] * nr; }
                for (int i = 0; i < len; i++) if (o[i]) { id[t] = b + i; solveGroup(id, k); }
            }
            return;
        }
        for (id[t] = from; id[t] < m && !late; id[t]++) {
            const std::vector<int>& u = cols[id[t]];
            double v[8]; int p = -1;
            for (int r = 0; r < e.rows; r++) { v[r] = 0; for (int s = 0; s < S; s++) v[r] += e.f[r][s] * u[s]; if (v[r] != 0 && (p < 0 || std::abs(v[r]) < std::abs(v[p]))) p = r; }
            if (p < 0) { if (!dep) pick(id, t + 1, k, e, true, ok); continue; }  // phụ thuộc các tổ hợp trước: cho nhiều nhất một ẩn thừa
            Elim q; q.rows = 0;
            for (int r = 0; r < e.rows; r++) {
                if (r == p) continue;
                int64_t c = 0;
                double* f = q.f[q.rows];
                for (int s = 0; s < S; s++) { f[s] = v[p] * e.f[r][s] - v[r] * e.f[p][s]; c = std::gcd(c, int64_t(f[s])); }
                double n = 0;
                for (int s = 0; s < S; s++) { f[s] /= double(c); n += f[s] * d[s]; }
                q.n[q.rows++] = n;
            }
            pick(id, t + 1, k, q, dep, ok);
            if (t == k - 2 && Clock::now() > end) late = true;
        }
    }
    // Giữ lại m tổ hợp ít hao nhất khi kho quá lớn cho k sơ đồ: so chiều dài với tổng giá trị các cỡ, giá mỗi cỡ khớp bình phương tối thiểu.
    void keep(size_t m) {
        if (cols.size() <= m) return;
        double a[8][9] = {};
        for (size_t j = 0; j < cols.size(); j++) for (int r = 0; r < S; r++) { for (int s = 0; s < S; s++) a[r][s] += cols[j][r] * cols[j][s]; a[r][S] += cols[j][r] * cost[colCode[j]]; }
        for (int p = 0; p < S; p++) for (int r = 0; r < S; r++) if (r != p) { const double f = a[r][p] / a[p][p]; for (int s = p; s <= S; s++) a[r][s] -= f * a[p][s]; }
        std::vector<std::pair<double, int>> o;
        for (size_t j = 0; j < cols.size(); j++) { double v = 0; for (int s = 0; s < S; s++) v += cols[j][s] * a[s][S] / a[s][s]; o.push_back({cost[colCode[j]] / v, int(j)}); }
        std::nth_element(o.begin(), o.begin() + m, o.end());
        std::vector<std::vector<int>> c; std::vector<int> q;
        for (size_t j = 0; j < m; j++) { c.push_back(cols[o[j].second]); q.push_back(colCode[o[j].second]); }
        cols = c; colCode = q; part = true;
    }
    bool part = false, onlyPick = false;
    void runPick(int threads) {
        for (int k = 1; k <= std::min(kmax, S) && !late; k++) {
            if (k == 3 && !onlyPick && cols.size() > 600 && *std::max_element(d.begin(), d.end()) <= 500) { run(threads, 3, 3); continue; }  // đơn nhỏ, nhiều tổ hợp: duyệt số lớp nhanh hơn
            if (k == 4 && !onlyPick && cols.size() > 130 && std::accumulate(d.begin(), d.end(), 0, [](int a, int b) { return std::gcd(a, b); }) > 1) { run(threads, 4, 4); if (!best.empty()) continue; }  // đơn tròn số
            if (k == 4) keep(250); else if (k == 3) keep(2000);
            colBy.assign(S, {});
            for (int s = 0; s < S; s++) for (auto& c : cols) colBy[s].push_back(c[s]);
            Elim e{}; e.rows = S;
            for (int s = 0; s < S; s++) e.f[s][s] = 1, e.n[s] = d[s];
            if (k == 1) { int id[KM]; std::vector<uint8_t> ok(256); pick(id, 0, 1, e, false, ok); continue; }
            std::atomic<int> next{0};
            std::vector<std::thread> th;
            const int m = int(cols.size());
            for (int t = 0; t < threads; t++) th.emplace_back([&] {
                std::vector<uint8_t> ok(256);
                for (int q; (q = next++) < m && !late;) {
                    int id[KM] = {q}, p = 0;
                    const std::vector<int>& u = cols[q];
                    while (!u[p]) p++;
                    Elim f; f.rows = 0;
                    for (int r = 0; r < S; r++) if (r != p) { const int c = std::gcd(u[p], u[r]); double* w = f.f[f.rows]; for (int s = 0; s < S; s++) w[s] = 0; w[r] = u[p] / c; w[p] = -u[r] / c; f.n[f.rows++] = w[r] * d[r] + w[p] * d[p]; }
                    pick(id, 1, k, f, false, ok);
                }
            });
            for (auto& x : th) x.join();
        }
    }
    void run(int threads, int from = 1, int to = KM) {
        const int total = std::accumulate(d.begin(), d.end(), 0), dmax = *std::max_element(d.begin(), d.end());
        int g = 0;
        for (int x : d) g = std::gcd(g, x);
        // Ít sơ đồ thì xét mọi số lớp; từ 4 sơ đồ trở lên chỉ xét bội của ước chung (đơn hàng thật thường tròn 5) để kịp giờ.
        for (int k = from; k <= std::min(kmax, to) && !late; k++) {
            const int step = k >= 4 ? g : 1;
            std::atomic<int> next{dmax / step};
            std::vector<std::thread> th;
            for (int t = 0; t < threads; t++) th.emplace_back([&] {
                Ws w;
                for (int q; (q = next--) >= 1 && !late;) {
                    int n[KM] = {q * step};
                    if (int64_t(n[0]) * k * K < total) break;
                    if (Clock::now() > end) late = true;
                    if (k == 1) test(n, 1, w); else layers(n, k, 1, step, total, dmax, w);
                }
            });
            for (auto& x : th) x.join();
        }
    }
};

int main() try {
    std::stringstream ss; ss << std::cin.rdbuf();
    const Json j = Json::parse(ss.str());
    Solver s;
    for (auto& x : j["order"].arr) s.d.push_back(int(x.num));
    s.S = int(s.d.size());
    if (s.S < 1 || s.S > 8) throw std::runtime_error("số cỡ phải từ 1 đến 8");
    s.K = int(j["max_sets"].num);
    auto num = [&](const char* k, double v) { return j.has(k) ? j[k].num : v; };
    s.kmax = std::clamp(int(num("max_markers", 4)), 1, KM);
    s.mCost = num("marker_cost", 0); s.sCost = num("spread_cost", 0); s.maxLayers = int(num("max_layers", 0)); s.top = int(num("top", 20));
    double size = 1;
    for (int i = 0; i < s.S; i++) { s.mul.push_back(int(size)); size *= s.K + 1; }
    if (size > 2e8) throw std::runtime_error("quá nhiều tổ hợp cỡ");
    s.cost.assign(size_t(size), -1);
    for (auto& r : j["cost"].arr) { int c = 0; for (int i = 0; i < s.S; i++) c += int(r.arr.at(i).num) * s.mul[i]; s.cost.at(c) = r.arr.at(s.S).num; }
    for (int c = 0; c < int(s.cost.size()); c++) if (s.cost[c] >= 0) {
        std::vector<int> a;
        for (int i = 0, q = c; i < s.S; i++, q /= s.K + 1) a.push_back(q % (s.K + 1));
        s.cols.push_back(a); s.colCode.push_back(c);
    }
    s.end = Clock::now() + std::chrono::milliseconds(int(1000 * num("seconds", 2)));
    const int threads = std::max(1, int(num("threads", 4)));
    s.onlyPick = j.has("force_pick");
    if (j.has("force_layers")) s.run(threads);
    else if (s.cols.size() <= 100 && !s.onlyPick) s.runGroups(threads);
    else if (s.S >= 3) s.runPick(threads);
    else s.run(threads);
    std::printf("{\"complete\":%s,\"plans\":[", s.late || s.part ? "false" : "true");
    for (size_t i = 0; i < s.best.size(); i++) {
        const Plan& p = s.best[i];
        std::printf("%s{\"cost\":%.3f,\"markers\":[", i ? "," : "", p.cost);
        for (int m = 0; m < p.k; m++) {
            std::printf("%s[%d,[", m ? "," : "", p.n[m]);
            int c = p.c[m];
            for (int q = 0; q < s.S; q++, c /= s.K + 1) std::printf("%s%d", q ? "," : "", c % (s.K + 1));
            std::printf("]]");
        }
        std::printf("]}");
    }
    std::printf("]}\n");
    return 0;
} catch (const std::exception& e) { std::printf("{\"error\":\"%s\"}\n", e.what()); return 1; }
