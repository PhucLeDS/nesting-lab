// Vòng tìm kiếm một sơ đồ: đặt nhanh cho có kết quả hợp lệ, rồi lặp rút ngắn dải và gỡ chồng.
#pragma once
#include <mutex>
#include <numeric>
#include "bando.hpp"

// Các khoảng x mà chi tiết i (góc ro, tâm ở độ cao y) đè lên một chi tiết đã đặt. Điểm hỏi trong vùng cấm là (xj - x, yj - y) nhân dấu:
// khi x chạy, đó là một đường ngang, nên các khoảng này tính được chính xác.
inline void bans(const Problem& pb, int i, int ro, double y, const std::vector<Pos>& pos, const std::vector<char>& done, std::vector<std::pair<double, double>>& ban, std::vector<double>& xs) {
    ban.clear();
    for (int j = 0; j < pb.N(); j++) {
        if (!done[j]) continue;
        float dx = 0, dy = float(pos[j].y - y), sg;
        const Nfp& f = pb.nfp.get(pb.type[i], ro, pb.type[j], pos[j].r, dx, dy, sg);
        if (dy <= f.y0 || dy >= f.y1) continue;
        if (pos[j].x + std::max(-f.x0, f.x1) < pb.piece[pb.type[i]].hw) continue;
        xs.clear();
        const float *ax = f.col(0), *ay = f.col(1), *by = f.col(2), *ex = f.col(3), *ey = f.col(4);
        auto cross = [&](int k) { xs.push_back(ax[k] + double(dy - ay[k]) / ey[k] * ex[k]); };
#ifdef __AVX2__
        const __m256 Y = _mm256_set1_ps(dy);
        for (int k = 0; k < f.n; k += 8)
            for (unsigned m = unsigned(_mm256_movemask_ps(_mm256_xor_ps(_mm256_cmp_ps(_mm256_loadu_ps(ay + k), Y, _CMP_GT_OQ), _mm256_cmp_ps(_mm256_loadu_ps(by + k), Y, _CMP_GT_OQ)))); m; m &= m - 1) cross(k + __builtin_ctz(m));
#else
        for (int k = 0; k < f.n; k++) if ((ay[k] > dy) != (by[k] > dy)) cross(k);
#endif
        std::sort(xs.begin(), xs.end());
        for (size_t k = 0; k + 1 < xs.size(); k += 2) {  // sg (xj - x) trong (a, b)
            const double a = xs[k], b = xs[k + 1];
            ban.push_back(sg > 0 ? std::pair{pos[j].x - b, pos[j].x - a} : std::pair{pos[j].x + a, pos[j].x + b});
        }
    }
}

// Gỡ chồng chắc chắn được: đi từ trái sang phải. Chi tiết nào đè lên chi tiết đã đặt mà chỉ thiếu vài mm thì đẩy nó cùng mọi chi tiết phía
// sau sang phải (hình thế giữa chúng giữ nguyên); thiếu nhiều thì chỉ dời riêng nó tới chỗ trống gần nhất.
// Dùng cho điểm khởi đầu có sẵn (mối ghép hai khối, người dùng vừa kéo tay): chồng ít thì sơ đồ chỉ dài thêm rất ít.
inline std::vector<Pos> repair(const Problem& pb, const std::vector<Pos>& start, double& len) {
    const int n = pb.N();
    const double gap = 3e-4, small = 5;
    Layout a;
    a.init(pb, start, len);
    std::vector<Pos>& pos = a.pos;
    bool canPush = true;
    for (auto l : pb.locked) canPush = canPush && !l;
    std::vector<int> ord;
    std::vector<char> done(n, 0);
    for (int i = 0; i < n; i++) if (pb.locked[i]) done[i] = 1; else ord.push_back(i);
    std::sort(ord.begin(), ord.end(), [&](int a, int b) { return pos[a].x - pb.piece[pb.type[a]].hw < pos[b].x - pb.piece[pb.type[b]].hw; });
    std::vector<std::pair<double, double>> ban;
    std::vector<double> xs;
    for (size_t o = 0; o < ord.size(); o++) {
        const int i = ord[o];
        const Piece& s = pb.piece[pb.type[i]];
        Pos& p = pos[i];
        p.y = std::max(s.hh, std::min(pb.W + s.room - s.hh, p.y)); p.x = std::max(s.hw, p.x);
        bool clear = true;
        for (int j = 0; j < n && clear; j++) clear = !done[j] || a.pairLoss(i, p, j) <= 0;
        if (clear) { done[i] = 1; continue; }
        bans(pb, i, p.r, p.y, pos, done, ban, xs);
        std::sort(ban.begin(), ban.end());
        double best = 1e300, right = 1e300, x = s.hw;  // x: đầu của khoảng trống đang xét
        auto free = [&](double lo, double hi) {
            if (hi < lo) return;
            const double c = std::max(lo, std::min(hi, p.x));
            if (std::abs(c - p.x) < std::abs(best - p.x)) best = c;
            if (c >= p.x) right = std::min(right, c);
        };
        for (auto& [a, b] : ban) { free(x, a - gap); x = std::max(x, b + gap); }
        free(x, 1e299);
        const double push = right - p.x;
        if (canPush && push <= small) for (size_t q = o; q < ord.size(); q++) pos[ord[q]].x += push;
        else p.x = best;
        done[i] = 1;
    }
    len = 0;
    for (int i = 0; i < n; i++) len = std::max(len, pos[i].x + pb.piece[pb.type[i]].hw);
    return pos;
}

// Đặt lần lượt từng chi tiết vào chỗ trái nhất còn trống. Với mỗi đường ngang y, các vùng cấm cắt đường đó thành những khoảng
// không được đặt; chỗ trái nhất tìm được chính xác, nên kết quả luôn không chồng. Sơ đồ đủ dài thì luôn đặt được.
inline std::vector<Pos> quickPlace(const Problem& pb, Rng& r, double noise, double& len, const std::function<bool()>& hurry = {}) {
    const int n = pb.N();
    std::vector<int> ord;
    std::vector<Pos> pos(n);
    std::vector<char> done(n, 0);
    for (int i = 0; i < n; i++) if (pb.locked[i]) { pos[i] = pb.init[i]; done[i] = 1; } else ord.push_back(i);
    std::vector<double> key(n);
    for (int i = 0; i < n; i++) key[i] = pb.piece[pb.type[i]].hw * pb.piece[pb.type[i]].hh * std::exp(noise * r.n());
    std::sort(ord.begin(), ord.end(), [&](int a, int b) { return key[a] > key[b]; });
    std::vector<std::pair<double, double>> ban;
    std::vector<double> xs;
    for (int i : ord) {
        const Piece& s = pb.piece[pb.type[i]];
        Pos best; double bs = 1e300;
        for (int ro = 0; ro < 2; ro++) {
            if (!(pb.rots[i] >> ro & 1)) continue;
            const double ylo = s.hh, yhi = pb.W + s.room - s.hh;
            const int G = hurry && hurry() ? 3 : 48;  // sắp hết giờ: ít đường ngang hơn, vẫn không chồng
            for (int g = 0; g <= G; g++) {
                const double y = yhi <= ylo ? (ylo + yhi) / 2 : ylo + (yhi - ylo) * g / G;
                bans(pb, i, ro, y, pos, done, ban, xs);
                std::sort(ban.begin(), ban.end());
                double x = s.hw;
                for (auto& [a, b] : ban) { if (a - 2e-3 > x) break; if (b + 2e-3 > x) x = b + 2e-3; }
                const double score = x + s.hw + 1e-3 * y;
                if (score < bs) { bs = score; best = {x, y, ro}; }
                if (yhi <= ylo) break;
            }
        }
        pos[i] = best; done[i] = 1;
    }
    len = 0;
    for (int i = 0; i < n; i++) len = std::max(len, pos[i].x + pb.piece[pb.type[i]].hw);
    return pos;
}

// Hai chi tiết i ở p và k ở q lấn nhau bao nhiêu mm, tính trên hình gốc. Vùng cấm để tìm kiếm dựng từ hình đã bớt đỉnh và phình ra nên báo
// chồng cả khi còn hở vài phần trăm mm; bản người dùng chỉnh tay hoặc khóa lại phải xét bằng hình thật.
inline double overlap(const Problem& pb, const Pos& p, const Pos& q, int i, int k) {
    const Piece &a = pb.piece[pb.type[i]], &b = pb.piece[pb.type[k]];
    if (std::abs(q.x - p.x) >= a.hw + b.hw || std::abs(q.y - p.y) >= a.hh + b.hh) return 0;
    const Nfp f = makeNfp(makePiece(a.orig, 0), makePiece(b.orig, 0), p.r != q.r);
    const float s = p.r ? -1.f : 1.f, dx = s * float(q.x - p.x), dy = s * float(q.y - p.y);
    return f.contains(dx, dy) ? std::max(0.0, std::sqrt(double(f.dist2(dx, dy))) - 0.97 * CLEAR) : 0;
}

inline Pt vertex(const Piece& s, const Pos& t, size_t v) { const double g = t.r ? -1 : 1; const Pt& o = s.orig[v % s.orig.size()]; return {t.x + g * (o.x - s.c.x), t.y + g * (o.y - s.c.y)}; }

// Diện tích chồng nhau (mm²) của hai chi tiết, tính bằng số thực trên hình gốc, đúng cả khi hai viền chạm khít. Một hình là tổng có dấu của các
// dải nằm dưới từng cạnh, nên diện tích chung là tổng có dấu của tích phân min(hai cạnh) trên đoạn x chung của mọi cặp cạnh.
inline double sharedArea(const Piece& a, const Pos& p, const Piece& b, const Pos& q) {
    if (std::abs(q.x - p.x) >= a.hw + b.hw || std::abs(q.y - p.y) >= a.hh + b.hh) return 0;
    const double base = std::min(p.y - a.hh, q.y - b.hh);
    double sum = 0;
    for (size_t e = 0; e < a.orig.size(); e++) {
        Pt u = vertex(a, p, e), v = vertex(a, p, e + 1);
        double su = a.ccw ? -1 : 1;
        if (u.x > v.x) { std::swap(u, v); su = -su; }
        if (v.x <= u.x) continue;
        for (size_t f = 0; f < b.orig.size(); f++) {
            Pt s = vertex(b, q, f), t = vertex(b, q, f + 1);
            double sg = b.ccw ? -su : su;
            if (s.x > t.x) { std::swap(s, t); sg = -sg; }
            const double lo = std::max(u.x, s.x), hi = std::min(v.x, t.x);
            if (hi <= lo) continue;
            auto y = [&](const Pt& g, const Pt& h, double x) { return g.y + (h.y - g.y) * ((x - g.x) / (h.x - g.x)) - base; };
            const double a0 = y(u, v, lo), a1 = y(u, v, hi), b0 = y(s, t, lo), b1 = y(s, t, hi), d0 = a0 - b0, d1 = a1 - b1, w = hi - lo;
            double m = (std::min(a0, b0) + std::min(a1, b1)) / 2 * w;
            if (d0 * d1 < 0) m += std::min(std::abs(d0), std::abs(d1)) * std::max(std::abs(d0), std::abs(d1)) / (std::abs(d0) + std::abs(d1)) * w / 2;  // hai cạnh cắt nhau giữa đoạn
            sum += sg * m;
        }
    }
    return sum;
}

inline bool apart(const Problem& pb, const std::vector<Pos>& at, int i, int k) {
    const Piece &a = pb.piece[pb.type[i]], &b = pb.piece[pb.type[k]];
    return a.simple && b.simple ? sharedArea(a, at[i], b, at[k]) < 2e-7 : overlap(pb, at[i], at[k], i, k) <= 0;
}

// Đơn có vài mảnh cộng chiều cao vừa khít khổ (ví dụ 500 + 500 + 500 trên khổ 1500): vùng cấm nới CLEAR làm chúng thiếu vài phần nghìn mm
// nên không xếp chồng được. Các loại đó được nhô quá khổ chừng ấy khi xếp; trước khi nhận kết quả thì hạ từng mảnh xuống tới khi chạm thật,
// tính bằng số thực trên hình gốc.
struct Settle {
    const Problem& pb;

    // Tìm các cột 2 tới 4 mảnh vừa khít khổ và ghi phần được nhô cho từng loại. Trả về phần nhô lớn nhất, 0 nếu không có cột nào.
    static double mark(Problem& pb) {
        std::vector<double> h;
        for (auto& p : pb.piece) h.push_back(2 * p.hh);
        std::sort(h.rbegin(), h.rend());
        h.erase(std::unique(h.begin(), h.end(), [](double a, double b) { return a - b < 1e-7; }), h.end());
        std::vector<double> room(h.size());
        std::vector<size_t> at;
        int budget = 2000000;
        std::function<void(size_t, double)> go = [&](size_t i, double left) {
            const double need = 1.05 * CLEAR * (double(at.size()) - 1);
            if (at.size() > 1 && left < need && left > -1e-6) { for (size_t k : at) room[k] = std::max(room[k], need); return; }
            if (at.size() == 4) return;
            if (at.size() == 3) {  // mảnh cuối: chỉ một khoảng chiều cao còn khớp
                i = std::max(i, size_t(std::lower_bound(h.begin(), h.end(), left + 1e-6, std::greater<double>()) - h.begin()));
                for (; i < h.size() && h[i] > left - 4 * CLEAR; i++) { at.push_back(i); go(i, left - h[i]); at.pop_back(); }
                return;
            }
            for (; i < h.size() && --budget > 0; i++) if (h[i] <= left + 1e-6) { at.push_back(i); go(i, left - h[i]); at.pop_back(); }
        };
        go(0, pb.W);
        double most = 0;
        for (auto& p : pb.piece) for (size_t k = 0; k < h.size(); k++) if (std::abs(h[k] - 2 * p.hh) < 1e-7) { p.room = room[k]; most = std::max(most, room[k]); }
        return most;
    }
    // Mảnh a đang nằm trên mảnh b: a hạ được bao nhiêu thì chạm b (1e9 nếu không vướng). left: a nằm bên phải b, dời sang trái; tính y như
    // vậy trên hình đã đổi chỗ x với y, khi đó chiều đi của viền đảo lại.
    double gap(int i, const Pos& p, int k, const Pos& q, bool left = false) const {
        const Piece &a = pb.piece[pb.type[i]], &b = pb.piece[pb.type[k]];
        double m = 1e9;
        if (left ? std::abs(p.y - q.y) >= a.hh + b.hh || p.x + a.hw < q.x - b.hw : std::abs(p.x - q.x) >= a.hw + b.hw || p.y + a.hh < q.y - b.hh) return m;
        auto vertex = [&](const Piece& s, const Pos& t, size_t v) { const Pt g = ::vertex(s, t, v); return left ? Pt{g.y, g.x} : g; };
        for (size_t e = 0; e < a.orig.size(); e++) {
            Pt u = vertex(a, p, e), v = vertex(a, p, e + 1);
            const bool low = (v.x > u.x) == (a.ccw != left);  // cạnh dưới của a
            if (u.x > v.x) std::swap(u, v);
            for (size_t f = 0; f < b.orig.size(); f++) {
                Pt s = vertex(b, q, f), t = vertex(b, q, f + 1);
                const bool top = (t.x < s.x) == (b.ccw != left);  // cạnh trên của b
                if (s.x > t.x) std::swap(s, t);
                const double lo = std::max(u.x, s.x), hi = std::min(v.x, t.x);
                if (hi - lo < 1e-9) continue;
                auto y = [](const Pt& g, const Pt& h, double x) { return g.y + (h.y - g.y) * (x - g.x) / (h.x - g.x); };
                const double g0 = y(u, v, lo) - y(s, t, lo), g1 = y(u, v, hi) - y(s, t, hi);
                // Đang chạm thì khe tính ra có thể âm cỡ 1e-13: khi đó dựa vào chiều của hai cạnh để biết a nằm trên hay dưới b.
                if (g0 + g1 > 1e-9 || (g0 + g1 > -1e-9 && low && top)) m = std::min(m, std::max(0.0, std::min(g0, g1)));
            }
        }
        return m;
    }
    bool operator()(std::vector<Pos>& p) const {
        const int n = pb.N();
        auto half = [&](int i) { return pb.piece[pb.type[i]].hh; };
        auto high = [&] { for (int i = 0; i < n; i++) if (p[i].y + half(i) > pb.W + 1e-9) return true; return false; };
        if (!high()) return true;
        double most = 0;
        for (auto& s : pb.piece) most = std::max(most, s.room);
        std::vector<int> ord(n);
        std::iota(ord.begin(), ord.end(), 0);
        std::sort(ord.begin(), ord.end(), [&](int a, int b) { return p[a].y - half(a) < p[b].y - half(b); });
        const std::vector<Pos> from = p;
        for (int pass = 0; pass < 6 && high(); pass++)
            for (int i : ord) {
                double d = std::min(p[i].y - half(i), p[i].y - (from[i].y - most));
                for (int k = 0; k < n && d > 0; k++) if (k != i) d = std::min(d, gap(i, p[i], k, p[k]));
                if (d > 0) p[i].y -= d;
            }
        if (high()) return false;
        for (int i = 0; i < n; i++) for (int k = i + 1; k < n; k++) if (!apart(pb, p, i, k)) return false;
        return true;
    }
    // Sơ đồ dài hơn bàn vài phần nghìn mm chỉ vì khe CLEAR: dời từng mảnh sang trái tới khi chạm thật. Trả về chiều dài mới; không ngắn được
    // tới bàn thì giữ nguyên.
    double tighten(std::vector<Pos>& p, double length, double table) const {
        const int n = pb.N();
        if (length <= table || length > table + 10 * CLEAR * n) return length;
        auto half = [&](int i) { return pb.piece[pb.type[i]].hw; };
        std::vector<int> ord(n);
        std::iota(ord.begin(), ord.end(), 0);
        std::sort(ord.begin(), ord.end(), [&](int a, int b) { return p[a].x - half(a) < p[b].x - half(b); });
        std::vector<Pos> q = p;
        double far = length;
        for (int pass = 0; pass < 6 && far > table; pass++) {
            for (int i : ord) {
                double d = pb.locked[i] ? 0 : q[i].x - half(i);
                for (int k = 0; k < n && d > 0; k++) if (k != i) d = std::min(d, gap(i, q[i], k, q[k], true));
                if (d > 0) q[i].x -= d;
            }
            far = 0;
            for (int i = 0; i < n; i++) far = std::max(far, q[i].x + half(i));
        }
        if (far > table + 1e-9) return length;
        for (int i = 0; i < n; i++) for (int k = i + 1; k < n; k++) if (!apart(pb, q, i, k)) return length;
        p = q;
        return std::min(far, table);
    }
};

inline bool startValid(const Problem& pb, double& len) {
    len = 0;
    for (int i = 0; i < pb.N(); i++) {
        const Pos& p = pb.init[i];
        const Piece& s = pb.piece[pb.type[i]];
        if (!(pb.rots[i] >> p.r & 1) || p.x < s.hw - 1e-6 || p.y < s.hh - 1e-6 || p.y > pb.W + s.room - s.hh + 1e-6) return false;
        len = std::max(len, p.x + s.hw);
    }
    Layout a;
    a.init(pb, pb.init, len + 1);
    a.measure();
    for (auto& h : a.hits) if (!apart(pb, pb.init, h.i, h.j)) return false;
    return true;
}

struct Shared {  // nghiệm tốt nhất chung của các luồng
    std::mutex mu;
    double L = 1e300;
    double minL = 0;  // không thể ngắn hơn: chạm tới thì mọi luồng dừng
    std::atomic<bool> done{false};
    std::vector<Pos> pos;
    std::function<void(double, const std::vector<Pos>&)> report;
    std::function<bool(const std::vector<Pos>&)> usable;  // xét thêm trước khi nhận (khổ vải nới, xem Settle)
    std::atomic<uint64_t> evals{0}, work{0};
    void offer(double l, const std::vector<Pos>& p) {
        if (usable && !usable(p)) return;
        std::lock_guard<std::mutex> g(mu);
        if (l < L - 1e-9) { L = l; pos = p; if (report) report(l, p); if (l <= minL + 1e-6) done = true; }
    }
    bool take(double worse, double& l, std::vector<Pos>& p) {  // lấy nghiệm chung nếu ngắn hơn hẳn nghiệm riêng
        std::lock_guard<std::mutex> g(mu);
        if (!(L < worse)) return false;
        l = L; p = pos;
        return true;
    }
};

struct Run { uint64_t seed; double until; const std::atomic<bool>* stop; Clock::time_point t0; uint64_t work = 0; };

// Bản đưa vào còn chồng: nộp ngay một bản chắc chắn hợp lệ, để dừng lúc nào cũng có kết quả. len: chiều dài đưa vào, đổi thành của bản trả về.
inline std::vector<Pos> secure(const Problem& pb, Shared& sh, const std::vector<Pos>& start, double& len, Rng& r, bool cyclic) {
    std::vector<Pos> safe = repair(pb, start, len);
    if (cyclic) return safe;
    Layout c;
    c.init(pb, safe, len);
    if (c.measure() > 0) safe = quickPlace(pb, r, 0, len);
    sh.offer(len, safe);
    return safe;
}

// Rút ngắn dần từ một cách xếp có sẵn (được phép còn chồng) cho tới giờ hẹn. good: điểm xuất phát đã kín (ghép từ khối, hoặc xếp tiếp),
// nên bắt đầu bằng bước rút nhỏ. Cuối giờ là pha nén: luôn đi từ nghiệm tốt nhất, bước rất nhỏ, không xáo trộn.
inline void improve(const Problem& pb, Shared& sh, Run& run, std::vector<Pos> start, double len, Rng& r, bool cyclic, bool good) {
    Layout a;
    a.cyclic = cyclic;
    a.t0 = run.t0; a.deadline = run.until; a.stop = run.stop; a.work = run.work;
    a.init(pb, start, len);
    double bestL;
    std::vector<Pos> best;
    if (a.measure() > 0) {  // điểm xuất phát còn chồng: có ngay một bản chắc chắn hợp lệ, rồi thử gỡ tại chỗ để ngắn hơn bản đó
        double safeL = len;
        std::vector<Pos> safe = secure(pb, sh, start, safeL, r, cyclic);
        bool ok = false;
        if (cyclic || safeL > len * 1.002)
            for (double g = cyclic ? 0.01 : 1e-3; !ok && !a.timeUp() && (cyclic || a.L < safeL); g = std::min(0.05, g * 2)) { ok = a.separate(2, 60, r); if (!ok) { a.L *= 1 + g; a.refresh(); } }
        if (!ok && cyclic) { sh.evals += a.evals; sh.work += a.work - run.work; run.work = a.work; return; }
        if (!ok) { a.pos = safe; a.L = safeL; a.refresh(); }
    }
    a.flushLeft();
    bestL = a.usedLength(); best = a.pos; sh.offer(bestL, best);
    static const double s0 = envd("SH0", 0.01), s1 = envd("SH1", 0.0003), big_ = envd("BIG", 0.35), adopt = envd("ADOPT", 3);
    static const int strikes = int(envd("KK", 2)), patience = int(envd("NN", 60)), reset = int(envd("RS", 4));
    static const double warmStep = envd("SHW", 0.0015), warmTop = envd("SHT", 0.01), squeeze = envd("SQ", 0.2);
    // ENGINE_KEEPW=1: giữ trọng số cặp qua các lần rút ngắn; cặp hết chồng tự giảm dần về 1 theo WD.
    static const bool keepW = envd("KEEPW", 0) > 0;
    const double top = good ? warmTop : s0, begin = a.elapsed(), calm = run.until - squeeze * (run.until - begin);
    double step = good ? warmStep : s0;
    int fails = 0;
    std::vector<int> big;
    for (int i = 0; i < pb.N(); i++) if (!pb.locked[i]) big.push_back(i);
    std::sort(big.begin(), big.end(), [&](int x, int y) { return pb.piece[pb.type[x]].hw * pb.piece[pb.type[x]].hh > pb.piece[pb.type[y]].hw * pb.piece[pb.type[y]].hh; });
    big.resize(std::max<size_t>(std::min<size_t>(big.size(), 2), size_t(big.size() * big_)));
    while (!a.timeUp() && bestL > pb.minL + 1e-6) {
        if (adopt > 0 && fails >= adopt && sh.take(bestL * (1 - 1e-5), bestL, best)) { fails = 0; step = std::max(step, 4 * s1); }
        const double now = a.elapsed();
        const bool tight = squeeze > 0 && now > calm && !cyclic;
        if (tight) {
            sh.take(bestL * (1 - 1e-7), bestL, best);
            const double target = std::max(pb.minL, bestL * (1 - (5e-4 + (1e-5 - 5e-4) * std::min(1.0, (now - calm) / (run.until - calm)))));
            a.L = bestL; a.pos = best; a.refresh(); if (!keepW) std::fill(a.w.begin(), a.w.end(), 1.f);
            a.shrinkAt(r.u(0, a.L), target);
            if (a.separate(strikes, patience, r)) { a.flushLeft(); bestL = a.usedLength(); best = a.pos; sh.offer(bestL, best); }
            continue;
        }
        const double target = std::max(pb.minL, bestL * (1 - step));
        if (fails % reset == 0) { a.L = bestL; a.pos = best; a.refresh(); if (!keepW) std::fill(a.w.begin(), a.w.end(), 1.f); }
        if (a.L > target) a.shrinkAt(r.u(0, a.L), target); else { a.L = target; a.refresh(); }
        if (fails > 0 && big.size() > 1) {  // xáo trộn: đổi chỗ hai chi tiết lớn khác loại
            for (int t = 0; t < 30; t++) {
                const int i = big[r.i(int(big.size()))], j = big[r.i(int(big.size()))];
                if (pb.type[i] == pb.type[j]) continue;
                Pos p = a.pos[i], q = a.pos[j];
                std::swap(p.x, q.x); std::swap(p.y, q.y);
                a.clampIn(i, p); a.clampIn(j, q); a.put(i, p); a.put(j, q);
                break;
            }
        }
        if (a.separate(strikes, patience, r)) {
            a.flushLeft();
            bestL = a.usedLength(); best = a.pos; fails = 0;
            step = std::min(top, step * 1.5);
            sh.offer(bestL, best);
        } else {
            fails++;
            step = std::max(s1, step * 0.6);
        }
    }
    sh.evals += a.evals; sh.work += a.work - run.work; run.work = a.work;
}

// Sơ đồ mà mọi loại chi tiết đều chẵn thì tách được thành hai nửa giống nhau: xếp nửa trước cho kỹ, nhân đôi rồi mới xếp cả sơ đồ.
// Bản thứ hai là bản tịnh tiến (hai chi tiết của cặp có cùng góc được phép) hoặc bản xoay 180° (góc được phép ngược nhau, như hai bộ
// ngược chiều ở chế độ mỗi bộ một chiều). Cặp đầu tiên thuộc về nửa được xếp trước.
struct Halves { std::vector<std::pair<int, int>> pair; bool shift = false, turn = false; };
inline Halves halves(const Problem& pb) {
    auto flip = [](int r) { return r == 1 ? 2 : r == 2 ? 1 : 3; };
    auto match = [&](bool turned) {
        std::vector<std::pair<int, int>> h;
        std::map<std::pair<int, int>, std::vector<int>> open;
        for (int i = 0; i < pb.N(); i++) {
            if (pb.locked[i]) return std::vector<std::pair<int, int>>{};
            auto& o = open[{pb.type[i], turned ? flip(pb.rots[i]) : int(pb.rots[i])}];
            if (o.empty()) { open[{pb.type[i], int(pb.rots[i])}].push_back(i); continue; }
            std::pair<int, int> p{o.back(), i};
            o.pop_back();
            if (turned && pb.type[i] % 2) std::swap(p.first, p.second);  // nửa đầu có cả hai chiều thì khít hơn
            h.push_back(p);
        }
        return h.size() * 2 == size_t(pb.N()) ? h : std::vector<std::pair<int, int>>{};
    };
    Halves r;
    r.pair = match(false);
    r.shift = !r.pair.empty();
    if (!r.shift) { r.pair = match(true); r.turn = !r.pair.empty(); }
    else { r.turn = true; for (auto m : pb.rots) r.turn = r.turn && m == 3; }
    return r;
}

// Sơ đồ gồm k khối giống hệt nhau: tối ưu một khối trên dải cuộn vòng (chu kỳ P, không phí vải ở hai đầu), lát k lần rồi ép tiếp cả sơ đồ.
// copies[m][q] là chi tiết của sơ đồ ứng với chi tiết q của khối trong bản thứ m.
inline std::vector<std::vector<int>> blockCopies(const Problem& pb) {
    std::map<std::pair<int, int>, std::vector<int>> by;
    for (int i = 0; i < pb.N(); i++) { if (pb.locked[i]) return {}; by[{pb.type[i], int(pb.rots[i])}].push_back(i); }
    int k = 0;
    for (auto& [_, v] : by) k = std::gcd(k, int(v.size()));
    if (k < 2) return {};
    std::vector<std::vector<int>> c(k);
    for (auto& [_, v] : by) for (size_t q = 0; q < v.size(); q++) c[q / (v.size() / k)].push_back(v[q]);
    return c;
}

// Trải khối chu kỳ P thành k bản. Chỗ cắt chu kỳ chọn sao cho phần lởm chởm ở hai đầu ngắn nhất.
inline double tile(const Problem& block, const std::vector<Pos>& p, double P, const std::vector<std::vector<int>>& copies, std::vector<Pos>& out) {
    double best = 1e300, bestCut = 0, bestLo = 0;
    auto at = [&](int q, double cut) { const double x = p[q].x - cut; return x - P * std::floor(x / P); };
    for (int c = 0; c < block.N(); c++) {
        const double cut = p[c].x;
        double lo = 1e300, hi = -1e300;
        for (int q = 0; q < block.N(); q++) { const double x = at(q, cut), h = block.piece[block.type[q]].hw; lo = std::min(lo, x - h); hi = std::max(hi, x + h); }
        if (hi - lo < best) { best = hi - lo; bestCut = cut; bestLo = lo; }
    }
    for (size_t m = 0; m < copies.size(); m++) for (int q = 0; q < block.N(); q++) out[copies[m][q]] = {at(q, bestCut) - bestLo + double(m) * P, p[q].y, p[q].r};
    return best + double(copies.size() - 1) * P;
}

struct Stage { Problem pb; Halves half; std::vector<std::vector<int>> copies; bool cyclic = false; Shared sh; double until = 0; };  // tầng 0 là sơ đồ gốc

inline Problem subProblem(const Problem& pb, const std::vector<int>& keep) {
    Problem n = pb;
    n.type.clear(); n.rots.clear(); n.locked.clear(); n.init.clear();
    for (int i : keep) { n.type.push_back(pb.type[i]); n.rots.push_back(pb.rots[i]); n.locked.push_back(0); n.init.push_back({}); }
    n.prepare();
    return n;
}

inline std::vector<std::unique_ptr<Stage>> makeStages(const Problem& pb, double seconds, bool warm) {
    static const double share = envd("HALF", 0.55);
    static const int minN = int(envd("HMIN", 60));
    std::vector<std::unique_ptr<Stage>> st;
    st.push_back(std::make_unique<Stage>());
    st[0]->pb = pb; st[0]->until = seconds;
    while (!warm && share > 0 && st.back()->pb.N() >= 2 * minN) {
        Stage& s = *st.back();
        auto n = std::make_unique<Stage>();
        static const double block = envd("CYC", 0.6);
        if (block > 0 && !(s.copies = blockCopies(s.pb)).empty()) {
            n->pb = subProblem(s.pb, s.copies[0]);
            n->cyclic = true;
            n->until = s.until * block;
            st.push_back(std::move(n));
            break;
        }
        s.half = halves(s.pb);
        if (s.half.pair.empty()) break;
        std::vector<int> keep;
        for (auto& h : s.half.pair) keep.push_back(h.first);
        n->pb = subProblem(s.pb, keep);
        n->until = s.until * share;
        st.push_back(std::move(n));
    }
    for (auto& s : st) s->sh.minL = s->pb.minL;
    return st;
}

inline void quickStart(const Problem& pb, Shared& sh, const Run& run, Rng& r, std::vector<Pos>& start, double& len) {
    static const bool count = envd("WORK", 0) > 0;
    auto late = [&](double part) { return (run.stop && *run.stop) || (!count && since(run.t0) > part * run.until); };
    start = quickPlace(pb, r, 0, len, [&] { return late(0.3); });
    for (int k = 0; k < 8 && !late(0.1); k++) { double l; auto q = quickPlace(pb, r, 0.35, l); if (l < len) { len = l; start = q; } }
    sh.offer(len, start);
}

// Cách xếp thứ hai (bando.hpp).
// mapStore: kho trường độ sâu theo cặp loại, dùng chung cho mọi luồng và mọi tầng (các tầng có cùng danh sách loại). Rỗng là để cách chính làm:
// bộ xử lý không có AVX2, hình suy biến có vùng cấm rỗng, một cặp quá nhiều cạnh, hoặc kho sẽ quá lớn (nó tăng theo bình phương số loại).
#ifdef __AVX2__
inline bando::Kho* mapStore(const Problem& root, int threads) {
    using namespace bando;
    static Kho K;
    static std::once_flag once;
    static bool usable = false;
    std::call_once(once, [&] {  // mỗi tiến trình chỉ xếp một sơ đồ gốc, nên giữ con trỏ tới root là đủ
        double mb = 0;
        bool sane = true;
        for (int a = 0; a < root.nfp.n; a++) for (int b = a; b < root.nfp.n; b++) for (int r = 0; r < 2; r++) {
            const Nfp& f = root.nfp.t[root.nfp.at(a, b, r)];
            sane = sane && f.n > 0 && f.n < 65536;
            mb += K.uoc_byte(f.x1 - f.x0, f.y1 - f.y0, f.n) / 1048576;
        }
        const double most = envd("MAPMB", threads > 1 ? 600 : 320);  // MB cho một tiến trình; lúc dò tổ hợp có nhiều tiến trình một luồng cùng chạy
        if (envd("SHOW", 0) > 0) std::fprintf(stderr, "cach hai: kho %d loai, uoc %.0f MB, tran %.0f MB\n", root.nfp.n, mb, most);
        if (!sane || mb > most) { std::fprintf(stderr, "cach hai: khong chay (%s)\n", sane ? "kho qua lon" : "hinh suy bien"); return; }
        K.pb = &root; K.W = root.W;
        for (auto& s : root.piece) {
            Loai l;
            for (auto& v : s.orig) l.P.push_back({v.x - s.c.x, v.y - s.c.y});
            l.w2 = s.hw; l.h2 = s.hh; l.S = s.area; l.be = be_rong(l.P); l.cao = root.W + s.room;
            K.L.push_back(std::move(l));
        }
        K.chuan_bi();
        usable = true;
    });
    return usable ? &K : nullptr;
}

// Chạy trên sơ đồ này tới giờ hẹn. Lấy và nộp lời giải qua cùng kho chung; lời giải nào cũng đo chồng lại bằng Layout trước khi nộp.
// start: bản có sẵn để đi tiếp (ghép từ khối, hoặc xếp tiếp); resume: đi tiếp từ kho chung; không có thì tự dựng.
inline void improveByMap(bando::Kho& K, const Problem& pb, Shared& sh, Run& run, const std::vector<Pos>* start, double len, Rng& r, bool resume = false) {
    using namespace bando;
    if (start) {
        Layout c;
        c.init(pb, *start, len);
        if (c.measure() > 0) secure(pb, sh, *start, len, r, false);
        else sh.offer(c.usedLength(), c.pos);
    }
    std::vector<Mieng> m;
    for (int i = 0; i < pb.N(); i++) m.push_back({pb.type[i], 0, pb.rots[i] == 3, uint8_t(pb.rots[i] == 2)});
    DongHo dh;
    dh.phep = envd("WORK", 0) > 0; dh.viec = double(run.work); dh.bat_dau = run.t0; dh.han = run.until; dh.dung = run.stop; dh.xong = &sh.done;
    BoXep box(K, m, dh, run.seed);
    for (int i = 0; i < pb.N(); i++) box.rot[i] = m[i].goc;
    Tim tim(box, ThamTim{}, pb.area);
    auto from = [&](const std::vector<Pos>& p) {
        TheXep t;
        for (int i = 0; i < pb.N(); i++) { t.x.push_back(p[i].x); t.y.push_back(p[i].y); t.r.push_back(uint8_t(p[i].r)); }
        t.L = box.dai(t);
        return t;
    };
    if (start) { tim.kd = from(*start); tim.co_kd = true; }
    tim.am = start || resume;
    const double begin = dh.bay_gio();
    auto lay = [&](TheXep& t) { double l; std::vector<Pos> p; if (!sh.take(1e299, l, p)) return false; t = from(p); t.L = l; return true; };
    auto nop = [&](const TheXep& t) {
        std::vector<Pos> p(pb.N());
        for (int i = 0; i < pb.N(); i++) {
            p[i] = {t.x[i], t.y[i], int(t.r[i])};
            if (!std::isfinite(t.x[i]) || !std::isfinite(t.y[i])) return false;
        }
        Layout c;
        c.init(pb, p, t.L);
        if (c.measure() > 0) return false;
        sh.offer(c.usedLength(), c.pos);  // nộp đúng bản vừa đo: init đã đưa các mảnh vào trong khổ
        return true;
    };
    while (!dh.het()) tim.lat(lay, nop, [&] { return std::min(1.0, (dh.bay_gio() - begin) / std::max(1e-9, run.until - begin)); });
    if (envd("SHOW", 0) > 0) {
        Layout c;
        std::vector<Pos> p(tim.rieng.x.size());
        for (size_t i = 0; i < p.size(); i++) p[i] = {tim.rieng.x[i], tim.rieng.y[i], int(tim.rieng.r[i])};
        if (!p.empty()) c.init(pb, p, tim.rieng.L);
        std::fprintf(stderr, "cach hai: %d manh, %d hon, %d khong hon, ban rieng dai %.1f %s\n", pb.N(), tim.so_ok, tim.so_hong, tim.rieng.L, p.empty() ? "chua co" : c.measure() > 0 ? "con chong" : "kin");
    }
    sh.work += uint64_t(dh.viec) - run.work; run.work = uint64_t(dh.viec);
}
#else
namespace bando { struct Kho; }
inline bando::Kho* mapStore(const Problem&, int) { return nullptr; }
inline void improveByMap(bando::Kho&, const Problem&, Shared&, Run&, const std::vector<Pos>*, double, Rng&, bool = false) {}
#endif

// Mỗi luồng đi từ tầng nhỏ nhất lên; các luồng gặp nhau ở cuối mỗi tầng qua nghiệm chung của tầng đó.
inline void searchThread(std::vector<std::unique_ptr<Stage>>& st, int index, uint64_t seed, const std::atomic<bool>* stop, Clock::time_point t0, const std::vector<Pos>* warm, int threads) {
    // ENGINE_MAP=n: cứ n luồng của sơ đồ này thì một luồng dùng cách xếp thứ hai; 1 là mọi luồng; 0 là tắt.
    // Chạy một luồng thì cách thứ hai nhận phần cuối ENGINE_MAP1 (0 đến 1) của thời gian; 0 là tắt phần đó.
    static const int every = int(envd("MAP", 0));
    static const double tail = std::min(1.0, std::max(0.0, envd("MAP1", 0.5)));
    bool useMap = every > 0 && (threads > 1 ? index % every == every - 1 : tail > 0);
    for (auto l : st[0]->pb.locked) useMap = useMap && !l;
    bando::Kho* store = useMap ? mapStore(st[0]->pb, threads) : nullptr;
    auto climb = [&](Stage& s, Run& run, const std::vector<Pos>& from, double len, Rng& r, bool good) {
        if (!store || s.cyclic) return improve(s.pb, s.sh, run, from, len, r, s.cyclic, good);
        if (threads > 1) return improveByMap(*store, s.pb, s.sh, run, good ? &from : nullptr, len, r);
        Run part = run;
        const double now = envd("WORK", 0) > 0 ? double(run.work) * 1e-9 : since(run.t0);
        part.until = run.until - tail * std::max(0.0, run.until - now);
        improve(s.pb, s.sh, part, from, len, r, false, good);
        run.work = part.work;
        improveByMap(*store, s.pb, s.sh, run, nullptr, len, r, true);
    };
    Rng r(seed);
    std::vector<Pos> start;
    double len = 0;
    uint64_t work = 0;
    if (index == 0 && st.size() > 1) { std::vector<Pos> p; double l; Rng q(seed ^ 77); quickStart(st[0]->pb, st[0]->sh, {seed, st[0]->until, stop, t0}, q, p, l); }  // luôn có kết quả hợp lệ sớm cho sơ đồ gốc
    for (int k = int(st.size()) - 1; k >= 0; k--) {
        Stage& s = *st[k];
        Run run{seed, s.until, stop, t0, work};
        if (k == int(st.size()) - 1) {
            if (warm) { start = *warm; for (int i = 0; i < s.pb.N(); i++) len = std::max(len, start[i].x + s.pb.piece[s.pb.type[i]].hw); }
            else quickStart(s.pb, s.sh, run, r, start, len);
        } else {  // ghép hai bản của nửa tốt nhất; xoay bản thứ hai thì hai mép lởm chởm giống nhau áp vào nhau
            double hl = 1e300;
            std::vector<Pos> h;
            if (!st[k + 1]->sh.take(1e299, hl, h)) return;
            if (st[k + 1]->cyclic) {
                if (index == 0 && envd("SHOW", 0) > 0) std::fprintf(stderr, "chu ky %.1f hieu suat %.3f, lat dai %.1f\n", hl, 100 * st[k + 1]->pb.area / hl / s.pb.W, (start.assign(s.pb.N(), {}), tile(st[k + 1]->pb, h, hl, s.copies, start)));
                start.assign(s.pb.N(), {});
                len = tile(st[k + 1]->pb, h, hl, s.copies, start);
                climb(s, run, start, len, r, true);
                work = run.work;
                continue;
            }
            const bool turn = s.half.turn && (index % 2 == 1 || !s.half.shift);
            start.assign(s.pb.N(), {});
            for (size_t q = 0; q < s.half.pair.size(); q++) {
                const Pos p = h[q];
                start[s.half.pair[q].first] = p;
                start[s.half.pair[q].second] = turn ? Pos{2 * hl - p.x, s.pb.W - p.y, p.r ^ 1} : Pos{hl + p.x, p.y, p.r};
            }
            len = 2 * hl;
        }
        climb(s, run, start, len, r, warm || k < int(st.size()) - 1);
        work = run.work;
    }
}
