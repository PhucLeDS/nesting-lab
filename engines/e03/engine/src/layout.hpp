// Trạng thái một sơ đồ: dải vải khổ W, dài L. Các chi tiết được phép chồng nhau tạm thời rồi gỡ dần
// (tìm kiếm cục bộ có trọng số, theo hướng của Gardeyn & cs. 2025; phần đo chồng bằng vùng cấm tính trước là viết mới cho đề này).
#pragma once
#include <chrono>
#include <cstring>
#include <limits>
#include "nfp.hpp"

struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed * 0x9E3779B97F4A7C15ull + 1) {}
    uint64_t next() { uint64_t z = (s += 0x9E3779B97F4A7C15ull); z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull; z = (z ^ (z >> 27)) * 0x94D049BB133111EBull; return z ^ (z >> 31); }
    double u() { return double(next() >> 11) * 0x1.0p-53; }
    double u(double a, double b) { return a + (b - a) * u(); }
    int i(int n) { return int(next() % uint64_t(n)); }
    double n() { return std::sqrt(-2 * std::log(1 - u())) * std::cos(2 * PI * u()); }
};

using Clock = std::chrono::steady_clock;
inline double since(Clock::time_point t) { return std::chrono::duration<double>(Clock::now() - t).count(); }
inline double envd(const char* n, double d) { const char* v = std::getenv((std::string("ENGINE_") + n).c_str()); return v && *v ? std::atof(v) : d; }  // núm chỉnh để đo A/B; biến rỗng là không đặt

struct Tuning {
    int nDiv = int(envd("ND", 40)), nFoc = int(envd("NF", 20)), nBest = int(envd("NB", 3));
    double decay = envd("WD", 0.98), incMin = envd("WLO", 1.2), incMax = envd("WHI", 2.0);
    double power = envd("PW", 1);     // mức phạt = hệ số hình × độ sâu^power
    double st0 = envd("ST0", 0.04), st1 = envd("ST1", 0.0005);
    double touch = envd("TOUCH", 0);  // tỉ lệ điểm rải nằm sát một chi tiết khác
};

struct Pos { double x = 0, y = 0; int r = 0; };  // tâm hộp bao và góc (0: 0°, 1: 180°)

struct Problem {
    double W = 0;
    std::vector<Piece> piece;
    NfpTable nfp;
    std::vector<int> type;        // loại của từng chi tiết trên sơ đồ
    std::vector<uint8_t> rots;    // bit 0: được đặt 0°, bit 1: được đặt 180°
    std::vector<uint8_t> locked;  // người dùng khóa vị trí
    std::vector<Pos> init;        // vị trí ban đầu nếu có
    double area = 0, minL = 0;    // tổng diện tích; chiều dài không thể ngắn hơn (chi tiết dài nhất, hoặc chi tiết bị khóa xa nhất)
    std::vector<std::vector<float>> pen;
    int N() const { return int(type.size()); }
    void prepare() {
        area = 0; minL = 0;
        for (int i = 0; i < N(); i++) {
            area += piece[type[i]].area;
            minL = std::max(minL, locked[i] ? init[i].x + piece[type[i]].hw : 2 * piece[type[i]].hw);
        }
        minL = std::max(minL, area / W);
        pen.assign(piece.size(), std::vector<float>(piece.size()));
        for (size_t a = 0; a < piece.size(); a++) for (size_t b = 0; b < piece.size(); b++) pen[a][b] = float(std::sqrt(std::sqrt(piece[a].area * piece[b].area)) * 1e-2);
    }
};

struct Layout {
    const Problem* pb = nullptr;
    Tuning tn;
    double L = 0;
    // Dải cuộn vòng: mép phải nối liền mép trái, L là chu kỳ. Dùng để tối ưu một khối sẽ được lát lặp lại dọc sơ đồ, không phí vải ở hai đầu.
    bool cyclic = false;
    std::vector<Pos> pos;
    std::vector<int16_t> cx, hw, y0, y1;  // hộp bao hiện tại quy ra số nguyên 16 bit (tâm và nửa rộng, mép dưới, mép trên), để loại nhanh 16 chi tiết một lượt
    double ux = 1, uy = 1;                // số đơn vị nguyên trên mỗi mm; ở dải cuộn vòng một chu kỳ là đúng 65536 đơn vị nên phép trừ tự cuộn vòng
    std::vector<float> w;                 // trọng số cặp
    std::vector<float> load;              // mức chồng của từng chi tiết sau lần đo gần nhất
    struct Hit { int i, j; float v; };
    std::vector<Hit> hits;
    uint64_t evals = 0;
    mutable uint64_t work = 0;
    Clock::time_point t0 = Clock::now();
    double deadline = 1e18;
    const std::atomic<bool>* stop = nullptr;

    int N() const { return pb->N(); }
    const Piece& pc(int i) const { return pb->piece[pb->type[i]]; }
    // Đo A/B: ENGINE_WORK=x thì hạn giờ tính theo khối lượng tính toán (work, quy ra nano giây trên nhân nhanh) thay cho đồng hồ, nên kết quả
    // với một luồng lặp lại được và không phụ thuộc máy bận hay rảnh, nhân nhanh hay chậm.
    double elapsed() const { static const double unit = envd("WORK", 0); return unit > 0 ? double(work) * 1e-9 : since(t0); }
    bool timeUp() const { return elapsed() > deadline || (stop && stop->load(std::memory_order_relaxed)); }

    void init(const Problem& p, std::vector<Pos> s, double len) {
        pb = &p; pos = std::move(s); L = len;
        const size_t n = size_t(N());
        const size_t cap = (n + 15) / 16 * 16;
        cx.assign(cap, 0); hw.assign(cap, -32768); y0.assign(cap, 32767); y1.assign(cap, -32768);
        w.assign(n * n, 1.f); load.assign(n, 0.f);
        refresh();
    }
    void clampIn(int i, Pos& p) const {
        const Piece& s = pc(i);
        if (cyclic) p.x -= L * std::floor(p.x / L); else p.x = std::max(std::min(p.x, L - s.hw), s.hw);
        p.y = std::max(std::min(p.y, pb->W + s.room - s.hh), s.hh);
    }
    void put(int i, const Pos& p) {
        const Piece& s = pc(i);
        pos[i] = p;
        cx[i] = turn(p.x); hw[i] = int16_t(std::min(32767.0, (s.hw + 0.01) * ux + 2)); y0[i] = low(p.y - s.hh); y1[i] = low(p.y + s.hh + 0.02);
    }
    int16_t turn(double x) const { return int16_t(uint16_t(int64_t(std::floor(x * ux)))); }
    int16_t low(double y) const { return int16_t(std::max(-32000.0, std::min(32000.0, std::floor((y - 0.005) * uy)))); }
    // Gọi f(j) lần lượt cho mọi chi tiết j có hộp bao chạm hộp bao của i khi i ở p (có thể dư vài phần mười mm, không bao giờ thiếu). f trả về false thì dừng.
    template <class F> void near(int i, const Pos& p, F&& f) const {
        const Piece& s = pc(i);
        const int cap = int(cx.size());
        const int16_t x = turn(p.x), h = int16_t(std::min(32767.0, (s.hw + 0.01) * ux + 2)), lo = low(p.y - s.hh), hi = low(p.y + s.hh + 0.02);
#ifdef __AVX2__
        const __m256i X = _mm256_set1_epi16(x), H = _mm256_set1_epi16(h), A = _mm256_set1_epi16(lo), B = _mm256_set1_epi16(hi);
        auto at = [](const std::vector<int16_t>& v, int k) { return _mm256_loadu_si256(reinterpret_cast<const __m256i*>(v.data() + k)); };
        for (int k = 0; k < cap; k += 16) {
            const __m256i d = _mm256_abs_epi16(_mm256_sub_epi16(at(cx, k), X));
            const __m256i no = _mm256_or_si256(_mm256_cmpgt_epi16(d, _mm256_adds_epi16(at(hw, k), H)), _mm256_or_si256(_mm256_cmpgt_epi16(at(y0, k), B), _mm256_cmpgt_epi16(A, at(y1, k))));
            for (uint32_t m = ~uint32_t(_mm256_movemask_epi8(no)) & 0x55555555u; m; m &= m - 1) {
                const int j = k + (__builtin_ctz(m) >> 1);
                if (j != i && !f(j)) return;
            }
        }
#else
        for (int j = 0; j < N(); j++) {
            const int16_t d = int16_t(uint16_t(cx[j]) - uint16_t(x));
            if (j != i && (d < 0 ? -int(d) : int(d)) <= int(hw[j]) + h && y0[j] <= hi && y1[j] >= lo && !f(j)) return;
        }
#endif
    }
    void refresh() {
        ux = 65536 / (cyclic ? L : 2.2 * L); uy = 30000 / pb->W;
        for (int i = 0; i < N(); i++) { Pos p = pos[i]; if (!pb->locked[i]) clampIn(i, p); put(i, p); }
    }

    float raw(float d2) const { return tn.power == 1 ? std::sqrt(d2) + 0.02f : std::pow(std::sqrt(d2) + 0.02f, float(tn.power)); }

    // Độ lệch ngang từ p tới ảnh gần nhất của j; far là ảnh gần nhì (chỉ có ở dải cuộn vòng).
    double gap(const Pos& p, int j) const { const double d = pos[j].x - p.x; return !cyclic ? d : d > 0.5 * L ? d - L : d < -0.5 * L ? d + L : d; }
    double farGap(double d) const { return d > 0 ? d - L : d + L; }

    float pairLoss(int i, const Pos& p, int j) const {
        const double d = gap(p, j);
        const float v = lossAt(i, p, j, d);
        return cyclic && std::abs(farGap(d)) < pc(i).hw + pc(j).hw ? v + lossAt(i, p, j, farGap(d)) : v;
    }
    float lossAt(int i, const Pos& p, int j, double shift) const {
        float dx = float(shift), dy = float(pos[j].y - p.y), sg;
        const Nfp& f = pb->nfp.get(pb->type[i], p.r, pb->type[j], pos[j].r, dx, dy, sg);
        if (dx <= f.x0 || dx >= f.x1 || dy <= f.y0 || dy >= f.y1) return 0.f;
        work += 8 + f.n / 5;
        if (!f.contains(dx, dy)) return 0.f;
        work += 8 + f.n / 3;
        return raw(f.dist2(dx, dy)) * pb->pen[pb->type[i]][pb->type[j]];
    }

    struct Spot { double f = 1e300; Pos p; int worst = -1; uint64_t cost = 0; };  // một chỗ đặt đã tính trọn: mức chồng, chi tiết chồng nặng nhất, công đã tốn
    // Tổng mức chồng có trọng số nếu đặt i ở p, dừng sớm khi vượt bound (lúc đó chỉ f là dùng được, và chỉ biết f >= bound).
    Spot eval(int i, const Pos& p, double bound) {
        const uint64_t before = work;
        evals++; work += 35 + N() / 8;
        const float* wi = &w[size_t(i) * N()];
        Spot r{0, p};
        float top = 0;
        near(i, p, [&](int j) {
            const float v = pairLoss(i, p, j) * wi[j];
            if (v <= 0) return true;
            if (v > top) { top = v; r.worst = j; }
            return (r.f += v) < bound;
        });
        r.cost = work - before;
        return r;
    }

    double measure() {
        hits.clear();
        std::fill(load.begin(), load.end(), 0.f);
        double z = 0;
        const int n = N();
        work += uint64_t(n) * (20 + n / 8);
        for (int i = 0; i < n; i++) near(i, pos[i], [&](int j) {
            if (j < i || (pb->locked[i] && pb->locked[j])) return true;
            const float v = pairLoss(i, pos[i], j);
            if (v > 0) { hits.push_back({i, j, v}); z += v; load[i] += v; load[j] += v; }
            return true;
        });
        return z;
    }

    void updateWeights() {
        float mx = 0;
        for (auto& h : hits) mx = std::max(mx, h.v);
        const float dc = float(tn.decay), lo = float(tn.incMin), hi = float(tn.incMax);
        for (auto& x : w) x = std::max(1.f, x * dc);
        const int n = N();
        float top = 0;
        for (auto& h : hits) {
            float& a = w[size_t(h.i) * n + h.j];
            a = a / dc * (lo + (hi - lo) * h.v / mx);
            w[size_t(h.j) * n + h.i] = a;
            top = std::max(top, a);
        }
        if (top > 1e8f) for (auto& x : w) x = std::max(1.f, x * 1e-4f);
    }

    // Dò quanh chỗ a: thử nhảy theo hướng thoát ngắn nhất khỏi chi tiết chồng nặng nhất, rồi dò từng trục với bước giảm dần.
    // work vẫn cộng công của lần tính lại a mà bản đầu phải làm, để một đơn vị công luôn là cùng một lượng tìm kiếm.
    void descend(int i, Spot& a, double st, double minT, Rng& r) {
        const Pos& p = a.p;
        for (int k = 0; k < 6 && a.f > 0; k++) {
            const int j = a.worst;
            if (j < 0) break;
            work += a.cost;
            float dx = float(gap(p, j)), dy = float(pos[j].y - p.y), sg;
            const Nfp& g = pb->nfp.get(pb->type[i], p.r, pb->type[j], pos[j].r, dx, dy, sg);
            const Pt e = g.exit(dx, dy);
            Pos q{p.x - sg * e.x * 1.0001 - (sg * e.x > 0 ? 2e-4 : -2e-4), p.y - sg * e.y * 1.0001 - (sg * e.y > 0 ? 2e-4 : -2e-4), p.r};
            clampIn(i, q);
            const Spot v = eval(i, q, a.f);
            if (v.f >= a.f) break;
            a = v;
        }
        while (a.f > 0 && st > minT) {
            const int ax = r.i(4);
            const double dx = ax == 1 ? 0 : ax == 0 ? st : st * 0.7071, dy = ax == 0 ? 0 : ax == 1 ? st : ax == 2 ? dx : -dx;
            bool ok = false;
            for (int s = 1; s >= -1; s -= 2) {
                Pos q{p.x + s * dx, p.y + s * dy, p.r};
                clampIn(i, q);
                if (q.x == p.x && q.y == p.y) continue;
                const Spot v = eval(i, q, a.f);
                if (v.f < a.f) { a = v; ok = true; break; }
            }
            st *= ok ? 1.1 : 0.6;
        }
    }

    // Tìm chỗ ít chồng nhất cho chi tiết i: điểm rải khắp dải + điểm quanh chỗ cũ, rồi tinh chỉnh vài điểm tốt nhất.
    bool relocate(int i, Rng& r) {
        const Pos old = pos[i];
        const Spot cur = eval(i, old, 1e300);
        if (cur.f <= 0) return false;
        const Piece& s = pc(i);
        const uint8_t rm = pb->rots[i];
        Spot best[8];
        const int nb = std::min(tn.nBest, 8);
        auto push = [&](Pos q) {
            clampIn(i, q);
            const Spot v = eval(i, q, best[nb - 1].f);
            if (v.f >= best[nb - 1].f) return;
            for (int k = 0; k < nb; k++)
                if (best[k].f < 1e300 && best[k].p.r == q.r && std::abs(best[k].p.x - q.x) + std::abs(best[k].p.y - q.y) < 0.03 * s.diam) {
                    if (v.f < best[k].f) { best[k] = v; for (; k > 0 && best[k].f < best[k - 1].f; k--) std::swap(best[k], best[k - 1]); }
                    return;
                }
            best[nb - 1] = v;
            for (int k = nb - 1; k > 0 && best[k].f < best[k - 1].f; k--) std::swap(best[k], best[k - 1]);
        };
        auto rot = [&] { return rm == 3 ? r.i(2) : rm == 2 ? 1 : 0; };
        best[0] = cur; work += cur.cost;
        for (int k = 0; k < tn.nFoc; k++) push({old.x + 0.1 * s.diam * r.n(), old.y + 0.1 * s.diam * r.n(), r.i(4) ? old.r : rot()});
        const int nt = int(tn.nDiv * tn.touch);
        for (int k = 0; k < nt; k++) {  // điểm ngẫu nhiên trên biên vùng cấm của một chi tiết khác: vừa chạm nó
            const int j = r.i(N());
            if (j == i) continue;
            const int ro = rot();
            float zx = 0, zy = 0, sg;
            const Nfp& f = pb->nfp.get(pb->type[i], ro, pb->type[j], pos[j].r, zx, zy, sg);
            const int e = r.i(f.n);
            if (f.col(0)[e] > 9e7f) continue;
            const double t = r.u();
            Pos q{pos[j].x - sg * (f.col(0)[e] + t * f.col(3)[e]), pos[j].y - sg * (f.col(1)[e] + t * f.col(4)[e]), ro};
            if (q.y < s.hh - 0.02 * s.diam || q.y > pb->W + s.room - s.hh + 0.02 * s.diam || (!cyclic && (q.x < s.hw - 0.02 * s.diam || q.x > L - s.hw + 0.02 * s.diam))) continue;
            push(q);
        }
        for (int k = nt; k < tn.nDiv; k++) push({cyclic ? r.u(0, L) : r.u(s.hw, std::max(s.hw, L - s.hw)), r.u(s.hh, std::max(s.hh, pb->W + s.room - s.hh)), rot()});
        Spot top = cur;
        for (int k = 0; k < nb; k++) {
            if (best[k].f >= 1e300) continue;
            descend(i, best[k], tn.st0 * s.diam, 0.05 * tn.st0 * s.diam, r);
            if (best[k].f < top.f) top = best[k];
            if (top.f <= 0) break;
        }
        if (top.f > 0) descend(i, top, 0.05 * tn.st0 * s.diam, tn.st1 * s.diam, r);
        if (top.f >= cur.f) return false;
        put(i, top.p);
        return true;
    }

    double sweep(Rng& r) {
        std::vector<int> c;
        for (int i = 0; i < N(); i++) if (load[i] > 0 && !pb->locked[i]) c.push_back(i);
        for (size_t k = c.size(); k > 1; k--) std::swap(c[k - 1], c[r.i(int(k))]);
        for (int i : c) { if (timeUp()) break; relocate(i, r); }
        return measure();
    }

    // true nếu gỡ hết chồng; nếu không thì để lại trạng thái ít chồng nhất từng gặp.
    bool separate(int strikes, int patience, Rng& r) {
        double z = measure(), zb = z;
        std::vector<Pos> keep = pos;
        for (int k = 0; k < strikes && z > 0 && !timeUp();) {
            const double zs = zb;
            for (int n = 0; n < patience && z > 0 && !timeUp();) {
                updateWeights();
                z = sweep(r);
                if (z < zb) { n = z < 0.98 * zb ? 0 : n + 1; zb = z; keep = pos; } else n++;
            }
            if (z <= 0) break;
            k = zb < 0.98 * zs ? 0 : k + 1;
            pos = keep; refresh(); z = measure();
        }
        return z <= 0;
    }

    // Rút ngắn dải: mọi chi tiết có tâm bên phải đường cắt dồn sang trái, giữ nguyên cấu trúc đã khít ở hai phía.
    void shrinkAt(double cut, double nl) {
        const double d = L - nl;
        L = nl;
        for (int i = 0; i < N(); i++) if (!pb->locked[i] && pos[i].x > cut) pos[i].x -= d;
        refresh();
    }
    // Vải tính từ x = 0: khoảng trống đầu sơ đồ cũng là hao phí, nên dồn cả khối sang trái nếu không có chi tiết bị khóa.
    void flushLeft() {
        double m = 1e300;
        if (cyclic) return;
        for (int i = 0; i < N(); i++) { if (pb->locked[i]) return; m = std::min(m, pos[i].x - pc(i).hw); }
        if (m > 0 && m < 1e300) { for (auto& p : pos) p.x -= m; refresh(); }
    }
    double usedLength() const { if (cyclic) return L; double m = 0; for (int i = 0; i < N(); i++) m = std::max(m, pos[i].x + pc(i).hw); return m; }
};
