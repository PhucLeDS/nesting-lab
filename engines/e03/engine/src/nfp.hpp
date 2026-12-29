// Vùng cấm (no-fit polygon) giữa hai chi tiết. Đề Chung kết chỉ cho góc 0° và 180°, nên mọi cặp hình tính được trước khi xếp;
// sau đó hỏi "hai chi tiết có chồng nhau không, sâu bao nhiêu" chỉ còn là hỏi một điểm nằm đâu so với một đa giác.
#pragma once
#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include "../../legacy/solver/geometry.hpp"
#include "clipper2/clipper.h"
#ifdef __AVX2__
#include <immintrin.h>
#endif

constexpr double SCALE = 1e4;    // Clipper2 tính bằng số nguyên: 1 đơn vị = 0,1 µm
constexpr double CLEAR = 0.002;  // mm nới thêm quanh vùng cấm, che sai số float và làm tròn; kết quả vì vậy không chồng chút nào

struct Piece {                   // một loại chi tiết (một id của một cỡ), tọa độ lấy tâm hộp bao làm gốc
    Poly orig;                   // đa giác gốc, giữ nguyên thứ tự đỉnh như trong file
    Pt c{0, 0};                  // tâm trong tọa độ gốc: đặt tại (x, y) góc s = ±1 thì Q = (x, y) + s (P - c)
    Clipper2Lib::Paths64 out;    // bản bớt đỉnh, chỉ phình ra ngoài, ngược chiều kim đồng hồ, tọa độ nguyên; nhiều vòng nếu viền gốc tự cắt
    double area = 0, diam = 0, hw = 0, hh = 0;  // diện tích gốc, đường kính, nửa rộng, nửa cao
    bool ccw = true, simple = true;  // chiều của đa giác gốc; viền có tự cắt không
    double room = 0;             // mm được nhô quá khổ khi xếp, chỉ cho loại nằm trong một cột vừa khít khổ (xem Settle)
};

// Bỏ đỉnh trùng và đỉnh thẳng hàng sau khi làm tròn về tọa độ nguyên: cạnh dài 0 hoặc gập ngược 180° làm phép chập biên không khép vòng.
inline void tidy(Clipper2Lib::Path64& p) {
    for (size_t i = 0, still = 0; p.size() > 2 && still < p.size();) {
        const size_t n = p.size();
        const auto a = p[(i + n - 1) % n], b = p[i % n], c = p[(i + 1) % n];
        if ((b.x - a.x) * (c.y - b.y) == (b.y - a.y) * (c.x - b.x)) { p.erase(p.begin() + ptrdiff_t(i % n)); i = (i % n + n - 2) % (n - 1); still = 0; }
        else { i = (i + 1) % n; still++; }
    }
}

constexpr size_t MANY = 300;  // viền nhiều đỉnh hơn mức này thì đi đường nhanh; rập thật thường dưới 150 đỉnh

// Như isSimple, nhưng chỉ so các cặp cạnh có hộp bao chạm nhau.
inline bool simpleRing(const Poly& p) {
    const size_t n = p.size();
    if (n <= MANY) return isSimple(p);
    if (polyArea(p) <= 0) return false;
    struct Edge { double x0, x1, y0, y1; size_t i; };
    std::vector<Edge> es;
    for (size_t i = 0; i < n; i++) {
        const Pt a = p[i], b = p[(i + 1) % n];
        es.push_back({std::min(a.x, b.x), std::max(a.x, b.x), std::min(a.y, b.y), std::max(a.y, b.y), i});
    }
    std::sort(es.begin(), es.end(), [](const Edge& a, const Edge& b) { return a.x0 < b.x0; });
    for (size_t u = 0; u < n; u++)
        for (size_t v = u + 1; v < n && es[v].x0 <= es[u].x1 + 1e-9; v++) {
            const size_t i = es[u].i, j = es[v].i;
            if (es[v].y0 > es[u].y1 + 1e-9 || es[u].y0 > es[v].y1 + 1e-9 || (i + 1) % n == j || (j + 1) % n == i) continue;
            if (segSegDist(p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]) < 1e-9) return false;
        }
    return true;
}

// Viền rất nhiều đỉnh: bỏ các đỉnh lệch dưới eps rồi nới ra đủ để vẫn trùm viền gốc, tốn tối đa chừng nửa budget diện tích.
// Kiểm lại là trùm thật; không trùm thì trả viền gốc, chỉ chậm chứ không sai.
inline Poly thin(const Poly& p, double& budget) {
    using namespace Clipper2Lib;
    double round = 0;
    for (size_t i = 0; i < p.size(); i++) round += dist(p[i], p[(i + 1) % p.size()]);
    const double eps = 0.2 * budget / round;
    if (p.size() <= MANY || eps * SCALE < 5) return p;
    Path64 q;
    for (auto& t : p) q.push_back({int64_t(std::llround(t.x * SCALE)), int64_t(std::llround(t.y * SCALE))});
    const Paths64 u = InflatePaths(Paths64{RamerDouglasPeucker(q, eps * SCALE)}, eps * SCALE + 3, JoinType::Miter, EndType::Polygon, 2.0);
    if (u.size() != 1 || u[0].size() >= p.size()) return p;
    Poly r;
    for (auto& t : u[0]) r.push_back({t.x / SCALE, t.y / SCALE});
    const double more = polyArea(r) - polyArea(p);
    if (more < 0 || more > budget || !inside(r, p[0])) return p;
    for (size_t i = 0; i < r.size(); i++) {
        const Pt a = r[i], b = r[(i + 1) % r.size()];
        const double x0 = std::min(a.x, b.x) - 1e-6, x1 = std::max(a.x, b.x) + 1e-6, y0 = std::min(a.y, b.y) - 1e-6, y1 = std::max(a.y, b.y) + 1e-6;
        for (size_t j = 0; j < p.size(); j++) {
            const Pt c = p[j], d = p[(j + 1) % p.size()];
            if (std::max(c.x, d.x) < x0 || std::min(c.x, d.x) > x1 || std::max(c.y, d.y) < y0 || std::min(c.y, d.y) > y1) continue;
            if (segSegDist(a, b, c, d) < 1e-9) return p;
        }
    }
    budget -= more;
    return r;
}

inline Piece makePiece(const Poly& v, double budget) {
    Piece s;
    s.orig = v;
    s.area = std::abs(polyArea(v));
    double x0 = 1e18, y0 = 1e18, x1 = -1e18, y1 = -1e18;
    for (auto& q : v) { x0 = std::min(x0, q.x); x1 = std::max(x1, q.x); y0 = std::min(y0, q.y); y1 = std::max(y1, q.y); }
    s.c = {(x0 + x1) / 2, (y0 + y1) / 2}; s.hw = (x1 - x0) / 2; s.hh = (y1 - y0) / 2;
    Poly p;
    for (auto& q : v) { Pt t{q.x - s.c.x, q.y - s.c.y}; if (p.empty() || dist(p.back(), t) > 1e-6) p.push_back(t); }
    while (p.size() > 1 && dist(p.front(), p.back()) <= 1e-6) p.pop_back();
    s.ccw = polyArea(v) > 0;
    if (polyArea(p) < 0) std::reverse(p.begin(), p.end());
    std::vector<Poly> rings{p};
    s.simple = simpleRing(p);
    if (!s.simple) {  // viền tự cắt hoặc tự chạm: giữ mọi thùy, vì bỏ thùy nào thì chi tiết khác sẽ đè lên thùy đó
        Clipper2Lib::Path64 q;
        for (auto& t : p) q.push_back({int64_t(std::llround(t.x * SCALE)), int64_t(std::llround(t.y * SCALE))});
        auto u = Clipper2Lib::InflatePaths(Clipper2Lib::Union({q}, Clipper2Lib::FillRule::NonZero), 2, Clipper2Lib::JoinType::Miter, Clipper2Lib::EndType::Polygon);
        rings.clear();
        for (auto& r : u) if (Clipper2Lib::Area(r) > 0) { Poly o; for (auto& t : r) o.push_back({t.x / SCALE, t.y / SCALE}); if (simpleRing(o)) rings.push_back(o); else rings.push_back(convexHull(o)); }
        if (rings.empty()) throw std::runtime_error("chi tiết có diện tích bằng 0");
    }
    for (auto& r : rings) {
        Clipper2Lib::Path64 o;
        double spare = budget * s.area;
        const Poly few = thin(r, spare);
        for (auto& t : simplifyOut(few, spare)) o.push_back({int64_t(std::llround(t.x * SCALE)), int64_t(std::llround(t.y * SCALE))});
        tidy(o);
        if (o.size() > 2) s.out.push_back(std::move(o));
    }
    if (s.out.empty()) throw std::runtime_error("chi tiết có diện tích bằng 0");
    const Poly wide = p.size() > MANY ? convexHull(p) : p;
    for (auto& a : wide) for (auto& b : wide) s.diam = std::max(s.diam, dist(a, b));
    return s;
}

struct Nfp {  // cạnh của vùng cấm, xếp theo cột để tính bằng SIMD; n là bội của 8, phần đệm đặt rất xa
    int n = 0;
    float x0 = 0, y0 = 0, x1 = 0, y1 = 0;
    std::vector<float> b;
    const float* col(int k) const { return b.data() + size_t(k) * n; }  // 0 ax, 1 ay, 2 by, 3 dx, 4 dy, 5 1/|d|²

    bool contains(float px, float py) const {
        const float *ax = col(0), *ay = col(1), *by = col(2), *dx = col(3), *dy = col(4);
        int c = 0;
#ifdef __AVX2__
        const __m256 X = _mm256_set1_ps(px), Y = _mm256_set1_ps(py), O = _mm256_setzero_ps();
        __m256 q = O;
        for (int i = 0; i < n; i += 8) {
            const __m256 a = _mm256_loadu_ps(ay + i), e = _mm256_loadu_ps(dy + i);
            const __m256 k = _mm256_sub_ps(_mm256_mul_ps(_mm256_loadu_ps(dx + i), _mm256_sub_ps(Y, a)), _mm256_mul_ps(e, _mm256_sub_ps(X, _mm256_loadu_ps(ax + i))));
            const __m256 cr = _mm256_xor_ps(_mm256_cmp_ps(a, Y, _CMP_GT_OQ), _mm256_cmp_ps(_mm256_loadu_ps(by + i), Y, _CMP_GT_OQ));
            const __m256 ne = _mm256_xor_ps(_mm256_cmp_ps(k, O, _CMP_GT_OQ), _mm256_cmp_ps(e, O, _CMP_GT_OQ));
            q = _mm256_xor_ps(q, _mm256_andnot_ps(ne, cr));
        }
        return __builtin_popcount(unsigned(_mm256_movemask_ps(q))) & 1;
#endif
        for (int i = 0; i < n; i++) {
            const float k = dx[i] * (py - ay[i]) - dy[i] * (px - ax[i]);
            c ^= int((ay[i] > py) != (by[i] > py)) & int((k > 0) == (dy[i] > 0));
        }
        return c & 1;
    }
    float dist2(float px, float py) const {  // bình phương khoảng cách tới biên
        const float *ax = col(0), *ay = col(1), *dx = col(3), *dy = col(4), *il = col(5);
        float m = 1e30f;
#ifdef __AVX2__
        const __m256 X = _mm256_set1_ps(px), Y = _mm256_set1_ps(py), O = _mm256_setzero_ps(), I = _mm256_set1_ps(1.f);
        __m256 M = _mm256_set1_ps(1e30f);
        for (int i = 0; i < n; i += 8) {
            const __m256 ux = _mm256_loadu_ps(dx + i), uy = _mm256_loadu_ps(dy + i);
            const __m256 wx = _mm256_sub_ps(X, _mm256_loadu_ps(ax + i)), wy = _mm256_sub_ps(Y, _mm256_loadu_ps(ay + i));
            const __m256 t = _mm256_min_ps(_mm256_max_ps(_mm256_mul_ps(_mm256_add_ps(_mm256_mul_ps(wx, ux), _mm256_mul_ps(wy, uy)), _mm256_loadu_ps(il + i)), O), I);
            const __m256 ex = _mm256_sub_ps(wx, _mm256_mul_ps(t, ux)), ey = _mm256_sub_ps(wy, _mm256_mul_ps(t, uy));
            M = _mm256_min_ps(M, _mm256_add_ps(_mm256_mul_ps(ex, ex), _mm256_mul_ps(ey, ey)));
        }
        alignas(32) float v[8];
        _mm256_store_ps(v, M);
        for (float d : v) m = std::min(m, d);
        return m;
#endif
        for (int i = 0; i < n; i++) {
            const float wx = px - ax[i], wy = py - ay[i];
            const float t = std::min(std::max((wx * dx[i] + wy * dy[i]) * il[i], 0.f), 1.f);
            const float ex = wx - t * dx[i], ey = wy - t * dy[i], d = ex * ex + ey * ey;
            m = std::min(m, d);
        }
        return m;
    }
    Pt exit(float px, float py) const {  // vectơ ngắn nhất đưa điểm bên trong ra tới biên
        const float *ax = col(0), *ay = col(1), *dx = col(3), *dy = col(4), *il = col(5);
        int k = 0;
#ifdef __AVX2__
        const __m256 X = _mm256_set1_ps(px), Y = _mm256_set1_ps(py), O = _mm256_setzero_ps(), I = _mm256_set1_ps(1.f);
        __m256 M = _mm256_set1_ps(1e30f);
        __m256i at = _mm256_setzero_si256();
        for (int i = 0; i < n; i += 8) {
            const __m256 ux = _mm256_loadu_ps(dx + i), uy = _mm256_loadu_ps(dy + i);
            const __m256 wx = _mm256_sub_ps(X, _mm256_loadu_ps(ax + i)), wy = _mm256_sub_ps(Y, _mm256_loadu_ps(ay + i));
            const __m256 t = _mm256_min_ps(_mm256_max_ps(_mm256_mul_ps(_mm256_add_ps(_mm256_mul_ps(wx, ux), _mm256_mul_ps(wy, uy)), _mm256_loadu_ps(il + i)), O), I);
            const __m256 ex = _mm256_sub_ps(wx, _mm256_mul_ps(t, ux)), ey = _mm256_sub_ps(wy, _mm256_mul_ps(t, uy));
            const __m256 d = _mm256_add_ps(_mm256_mul_ps(ex, ex), _mm256_mul_ps(ey, ey)), lt = _mm256_cmp_ps(d, M, _CMP_LT_OQ);
            M = _mm256_blendv_ps(M, d, lt);
            at = _mm256_blendv_epi8(at, _mm256_set1_epi32(i), _mm256_castps_si256(lt));
        }
        alignas(32) float v[8];
        alignas(32) int id[8];
        _mm256_store_ps(v, M);
        _mm256_store_si256(reinterpret_cast<__m256i*>(id), at);
        int b = 0;
        for (int q = 1; q < 8; q++) if (v[q] < v[b]) b = q;
        k = id[b] + b;
#else
        float m = 1e30f;
        for (int i = 0; i < n; i++) {
            const float wx = px - ax[i], wy = py - ay[i], t = std::min(std::max((wx * dx[i] + wy * dy[i]) * il[i], 0.f), 1.f);
            const float ex = wx - t * dx[i], ey = wy - t * dy[i], d = ex * ex + ey * ey;
            if (d < m) { m = d; k = i; }
        }
#endif
        const float wx = px - ax[k], wy = py - ay[k], t = std::min(std::max((wx * dx[k] + wy * dy[k]) * il[k], 0.f), 1.f);
        return {double(t * dx[k] - wx), double(t * dy[k] - wy)};
    }
};

// Phép chập biên của hai đa giác đơn ngược chiều kim đồng hồ (Guibas, Ramshaw, Stolfi 1983): một cạnh của hình này ghép với một đỉnh
// của hình kia khi hướng cạnh nằm trong góc quay tại đỉnh đó; đỉnh lồi thì đi xuôi, đỉnh lõm thì đi ngược. Các cạnh khép thành vòng, và
// số vòng quấn quanh một điểm bằng số mảng chồng nhau, nên lấy phần có số quấn khác 0 là được đúng A ⊕ B, kể cả lỗ thật bên trong.
// Cạnh song song: coi như B bị xoay thêm một góc vô cùng bé để hai phía so sánh nhất quán.
inline Clipper2Lib::Paths64 convolve(const Clipper2Lib::Path64& A, const Clipper2Lib::Path64& B) {
    using namespace Clipper2Lib;
    const int n = int(A.size()), m = int(B.size());
    auto cr = [](Point64 u, Point64 v) { return u.x * v.y - u.y * v.x; };  // tối đa ~1e15, không tràn int64
    auto dir = [](const Path64& p, int i) { const Point64 &a = p[i], &b = p[(size_t(i) + 1) % p.size()]; return Point64(b.x - a.x, b.y - a.y); };
    std::vector<Point64> da(n), db(m);
    for (int i = 0; i < n; i++) da[i] = dir(A, i);
    for (int j = 0; j < m; j++) db[j] = dir(B, j);
    struct Go { int to; };
    std::vector<std::vector<Go>> out(size_t(n) * m);  // nút (i, j): đang ở đỉnh i của A và đỉnh j của B
    auto link = [&](int i0, int j0, int i1, int j1, bool fwd) { if (!fwd) { std::swap(i0, i1); std::swap(j0, j1); } out[size_t(i0) * m + j0].push_back({i1 * m + j1}); };
    // d nằm trong góc quay từ u tới v: loEq/hiEq cho biết có nhận hướng trùng đầu nhỏ/đầu lớn không.
    auto within = [&](Point64 d, Point64 lo, Point64 hi, bool loEq, bool hiEq) { const int64_t a = cr(lo, d), b = cr(d, hi); return (a > 0 || (loEq && a == 0)) && (b > 0 || (hiEq && b == 0)) && (a != 0 || b != 0); };
    for (int j = 0; j < m; j++) {
        const Point64 u = db[(j + m - 1) % m], v = db[j];
        const int64_t t = cr(u, v);
        if (t) for (int i = 0; i < n; i++) if (t > 0 ? within(da[i], u, v, false, true) : within(da[i], v, u, false, true)) link(i, j, (i + 1) % n, j, t > 0);
    }
    for (int i = 0; i < n; i++) {
        const Point64 u = da[(i + n - 1) % n], v = da[i];
        const int64_t t = cr(u, v);
        if (t) for (int j = 0; j < m; j++) if (t > 0 ? within(db[j], u, v, true, false) : within(db[j], v, u, true, false)) link(i, j, i, (j + 1) % m, t > 0);
    }
    Paths64 r;
    for (size_t s = 0; s < out.size(); s++)
        while (!out[s].empty()) {
            Path64 c;
            for (size_t k = s;;) {
                c.push_back({A[k / m].x + B[k % m].x, A[k / m].y + B[k % m].y});
                if (out[k].empty()) throw std::runtime_error("phép chập biên không khép vòng");
                const size_t nx = size_t(out[k].back().to);
                out[k].pop_back();
                if ((k = nx) == s) break;
            }
            r.push_back(std::move(c));
        }
    return r;
}

inline Clipper2Lib::Path64 hull(const Clipper2Lib::Path64& p) {
    Poly v;
    for (auto& t : p) v.push_back({double(t.x), double(t.y)});
    Clipper2Lib::Path64 r;
    for (auto& t : convexHull(v)) r.push_back({int64_t(t.x), int64_t(t.y)});
    tidy(r);
    return r;
}

// { b - a : a đặt tại gốc chồng lên b (góc 0 hoặc 180) } = A ⊕ (-B), nới CLEAR.
inline Nfp makeNfp(const Piece& a, const Piece& b, bool turned) {
    using namespace Clipper2Lib;
    Paths64 all;
    for (Path64 q : b.out) {
        if (!turned) for (auto& v : q) v = {-v.x, -v.y};  // nếu b xoay 180° thì -(-B) = B
        for (auto& p : a.out) {
            Paths64 r;
            try { r = convolve(p, q); }
            catch (const std::runtime_error&) { r = convolve(hull(p), hull(q)); }  // hình suy biến: dùng bao lồi, cấm rộng hơn mức cần nhưng không bao giờ chồng
            for (auto& c : r) all.push_back(std::move(c));
        }
    }
    Paths64 u = Union(all, FillRule::NonZero);
    u = InflatePaths(u, CLEAR * SCALE, JoinType::Miter, EndType::Polygon, 2.0);
    u = SimplifyPaths(u, CLEAR * SCALE * 0.3);
    Nfp f;
    struct E { double ax, ay, bx, by; };
    std::vector<E> es;
    for (auto& r : u) {
        if (std::abs(Area(r)) < 1e-4 * SCALE * SCALE) continue;  // lỗ bé hơn 1e-4 mm²: coi như đặc
        for (size_t i = 0; i < r.size(); i++) { auto &p = r[i], &q = r[(i + 1) % r.size()]; es.push_back({p.x / SCALE, p.y / SCALE, q.x / SCALE, q.y / SCALE}); }
    }
    f.n = int((es.size() + 7) / 8 * 8);
    f.b.assign(size_t(f.n) * 6, 0.f);
    f.x0 = f.y0 = 1e9f; f.x1 = f.y1 = -1e9f;
    float* c[6];
    for (int k = 0; k < 6; k++) c[k] = f.b.data() + size_t(k) * f.n;
    for (int i = 0; i < f.n; i++) {
        if (i >= int(es.size())) { c[0][i] = c[1][i] = c[2][i] = 1e8f; continue; }
        const E& e = es[i];
        const float ax = float(e.ax), ay = float(e.ay), bx = float(e.bx), by = float(e.by), dx = bx - ax, dy = by - ay, l = dx * dx + dy * dy;
        c[0][i] = ax; c[1][i] = ay; c[2][i] = by; c[3][i] = dx; c[4][i] = dy; c[5][i] = l > 0 ? 1 / l : 0;
        f.x0 = std::min(f.x0, ax); f.x1 = std::max(f.x1, ax); f.y0 = std::min(f.y0, ay); f.y1 = std::max(f.y1, ay);
    }
    // Hình đã bớt đỉnh phình ra ngoài hộp bao một chút; hộp bao của hai hình gốc cách nhau thì chắc chắn không chồng.
    const float rx = float(a.hw + b.hw) + 0.01f, ry = float(a.hh + b.hh) + 0.01f;
    f.x0 = std::max(f.x0, -rx); f.x1 = std::min(f.x1, rx); f.y0 = std::max(f.y0, -ry); f.y1 = std::min(f.y1, ry);
    return f;
}

// Chạy f(0..k-1) trên k luồng; luồng nào ném lỗi thì ném lại ở đây, sau khi mọi luồng đã xong.
template <class F> void parallel(int threads, F f) {
    std::exception_ptr err;
    std::mutex mu;
    std::vector<std::thread> th;
    for (int k = 0; k < threads; k++) th.emplace_back([&, k] { try { f(k); } catch (...) { std::lock_guard<std::mutex> g(mu); err = std::current_exception(); } });
    for (auto& x : th) x.join();
    if (err) std::rethrow_exception(err);
}

struct NfpTable {
    int n = 0;
    std::vector<Nfp> t;  // chỉ lưu a <= b với a ở góc 0; các trường hợp khác suy ra bằng đối xứng
    size_t at(int a, int b, int r) const { return (size_t(a) * n + b) * 2 + r; }

    void build(const std::vector<Piece>& p, int threads) {
        n = int(p.size());
        t.assign(size_t(n) * n * 2, {});
        std::vector<std::pair<int, int>> job;
        for (int a = 0; a < n; a++) for (int b = a; b < n; b++) job.push_back({a, b});
        std::atomic<size_t> next{0};
        parallel(threads, [&](int) {
            for (size_t i; (i = next++) < job.size();) for (int r = 0; r < 2; r++) t[at(job[i].first, job[i].second, r)] = makeNfp(p[job[i].first], p[job[i].second], r);
        });
    }
    // Vùng cấm và điểm hỏi cho a (góc ra) tại gốc, b (góc rb) tại (dx, dy). Xoay cả hai 180° là đổi dấu điểm hỏi; đổi vai cũng vậy.
    const Nfp& get(int a, int ra, int b, int rb, float& dx, float& dy, float& sign) const {
        const bool swap = a > b;
        const bool neg = swap ? !rb : ra;  // a>b: v -> -v do đổi vai, rồi đổi dấu lần nữa nếu b đang ở 180°
        sign = neg ? -1.f : 1.f;
        dx *= sign; dy *= sign;
        return swap ? t[at(b, a, ra ^ rb)] : t[at(a, b, ra ^ rb)];
    }
};
