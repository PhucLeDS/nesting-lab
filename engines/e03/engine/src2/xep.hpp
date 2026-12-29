// Bộ xếp một sơ đồ. Hai công cụ chính:
//   gls: dời từng miếng đang chồng tới chỗ ít chồng hơn; cặp nào mãi không gỡ được thì tăng trọng số (tìm kiếm cục bộ có hướng dẫn, GLS).
//   nen: dịch đồng thời mọi miếng bằng quy hoạch tuyến tính, để gỡ nốt phần chồng nhỏ và rút ngắn sơ đồ.
// Đơn vị mm. Trục x theo chiều dài sơ đồ, trục y theo khổ vải; vị trí của miếng là tâm hộp bao; góc 1 là xoay 180 độ.

#pragma once
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include "hinh.hpp"
#include <array>
#include <chrono>
#include <functional>
#include <random>

// Đo số nhịp CPU từng đoạn khi dựng với -DDO_PHAN. Bản dùng thật không có phần này.
#ifdef DO_PHAN
#include <intrin.h>
static uint64_t PH[10], PD[10];

struct Do {
    int k;
    uint64_t t;

    Do(int a) : k(a), t(__rdtsc()) {}

    ~Do() {
        PH[k] += __rdtsc() - t;
        PD[k]++;
    }
};

#define DO(k) Do do_##k(k)
#else
#define DO(k)
#endif

// Bộ sinh số ngẫu nhiên xorshift: nhanh, và cùng hạt thì ra cùng dãy số. n(k): số nguyên 0..k-1; u(): số thực trong [0, 1).
struct Rng {
    uint64_t s;

    explicit Rng(uint64_t h = 1) : s(h * 0x9E3779B97F4A7C15ull + 0x1234567ull) {
        for (int i = 0; i < 5; i++)
            next();
    }

    uint64_t next() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        return s;
    }

    int n(int k) { return (int)((next() >> 11) % (uint64_t)k); }

    double u() { return (double)(next() >> 11) / 9007199254740992.0; }
};

// Bề rộng nhỏ nhất của bao lồi, mm: với mỗi cạnh bao lồi, đo tới đỉnh xa nhất rồi lấy giá trị nhỏ nhất. Cho biết miếng dài và mảnh tới đâu.
inline double be_rong(const vector<P2> &P) {
    vector<P2> v = P, h;
    std::sort(v.begin(), v.end(), [](P2 a, P2 b) { return a.x < b.x || (a.x == b.x && a.y < b.y); });
    int n = (int)v.size();
    h.resize(2 * n + 2);
    int k = 0;
    auto cr = [](P2 a, P2 b, P2 c) { return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x); };
    for (int i = 0; i < n; i++) {
        while (k >= 2 && cr(h[k - 2], h[k - 1], v[i]) <= 0)
            k--;
        h[k++] = v[i];
    }
    for (int i = n - 2, t = k + 1; i >= 0; i--) {
        while (k >= t && cr(h[k - 2], h[k - 1], v[i]) <= 0)
            k--;
        h[k++] = v[i];
    }
    double best = 1e300;
    for (int i = 0; i + 1 < k; i++) {
        double l = hypot(h[i + 1].x - h[i].x, h[i + 1].y - h[i].y), m = 0;
        if (l < 1e-9)
            continue;
        for (int j = 0; j < k; j++)
            m = std::max(m, cr(h[i], h[i + 1], h[j]) / l);
        best = std::min(best, m);
    }
    return best;
}

// Một loại chi tiết của một cỡ.
struct Loai {
    vector<P2> P;       // đỉnh đã làm sạch, gốc ở tâm hộp bao, mm
    double w2, h2;      // nửa rộng, nửa cao của hộp bao, mm
    double be;          // bề rộng nhỏ nhất của bao lồi, mm
    double S, cx, cy;   // diện tích, mm2; tâm hộp bao trong tọa độ của đề, mm
    int co, chi_so, sl; // cỡ, thứ tự trong đề, số miếng trong một bộ
};

// Dữ liệu dùng chung cho mọi sơ đồ và mọi luồng: các loại chi tiết và trường độ sâu của từng cặp loại.
// Trường của một cặp chỉ dựng khi có nơi hỏi tới, và chỉ dựng một lần.
struct Kho {
    double W = 0;                // khổ vải, mm
    float g = 12, ig = 1 / 12.f; // cạnh ô lưới mịn, mm, và nghịch đảo của nó; main.cpp đặt lại thành 16
    vector<Loai> L;
    vector<std::unique_ptr<Cap>> cap; // tra bằng chi(a, b, s), a <= b, s = 1 khi hai miếng ngược chiều
    std::unique_ptr<std::once_flag[]> co_cap;
    // Vùng nhớ cho các lưới thô: khối 4 MB liền nhau để các lưới nằm gần nhau, ít trượt bộ nhớ đệm hơn. da: số byte đã dùng của khối cuối.
    std::mutex kh;
    vector<std::unique_ptr<uint8_t[]>> khoi;
    size_t da = 1u << 30;

    // Chép v vào vùng nhớ trên. Mảng lớn hơn 4 MB có khối riêng, khối đang dùng dở vẫn nằm cuối danh sách.
    const uint8_t *cat(const vector<uint8_t> &v) {
        std::lock_guard<std::mutex> l(kh);
        const size_t KT = 4u << 20;
        if (v.size() > KT) {
            khoi.emplace_back(new uint8_t[v.size()]);
            std::swap(khoi.back(), khoi[khoi.size() > 1 ? khoi.size() - 2 : 0]);
            uint8_t *p = khoi.size() > 1 ? khoi[khoi.size() - 2].get() : khoi[0].get();
            if (khoi.size() == 1)
                da = 1u << 30;
            memcpy(p, v.data(), v.size());
            return p;
        }
        if (da + v.size() > KT) {
            khoi.emplace_back(new uint8_t[KT]);
            da = 0;
        }
        uint8_t *p = khoi.back().get() + da;
        memcpy(p, v.data(), v.size());
        da += (v.size() + 15) & ~(size_t)15;
        return p;
    }

    size_t chi(int a, int b, int s) const { return ((size_t)b * (b + 1) / 2 + a) * 2 + s; }

    void chuan_bi() {
        size_t n = L.size();
        cap.resize(n * (n + 1));
        co_cap.reset(new std::once_flag[n * (n + 1)]);
    }

    // Trường của cặp loại (a, b), a <= b. Gọi được từ nhiều luồng cùng lúc.
    const Cap *lay(int a, int b, int s) {
        size_t c = chi(a, b, s);
        std::call_once(co_cap[c], [&]() {
            auto p = std::make_unique<Cap>();
            // Vùng cấm là A (+) (-B). B xoay 180 độ chính là -B, nên khi s = 1 thì dùng thẳng B.
            vector<P2> C = L[b].P;
            if (s == 0)
                for (auto &q : C) {
                    q.x = -q.x;
                    q.y = -q.y;
                }
            bien_minkowski(L[a].P, C, p->E);
            dung_truong(*p, g);
            p->tho = {p->x0, p->y0, (int16_t)p->st, (int16_t)p->ty, nullptr};
            p->tho.T = cat(p->T);
            {
                // Bản cắt gọn cho phép cộng 16 bit: bỏ viền toàn số 0, bề rộng là bội của 16 ô.
                const int16_t *tk = (const int16_t *)p->T.data();
                const uint8_t *TT = p->T.data() + 4 * (size_t)p->ty + 8;
                int a = 1 << 20, b = 0, r0 = 1 << 20, r1 = 0;
                for (int v = 0; v < p->ty; v++)
                    if (tk[2 * v + 1] > tk[2 * v]) {
                        a = std::min(a, (int)tk[2 * v]);
                        b = std::max(b, (int)tk[2 * v + 1]);
                        r0 = std::min(r0, v);
                        r1 = v + 1;
                    }
                if (b > a) {
                    int m = (b - a + 15) / 16;
                    vector<uint8_t> d((size_t)(r1 - r0) * 16 * m, 0);
                    for (int v = r0; v < r1; v++)
                        memcpy(&d[(size_t)(v - r0) * 16 * m], TT + (size_t)v * p->st + a, b - a);
                    p->tho.D = cat(d);
                    p->tho.a0 = (int16_t)a;
                    p->tho.r0 = (int16_t)r0;
                    p->tho.h = (int16_t)(r1 - r0);
                    p->tho.m = (int16_t)m;
                }
            }
            p->T.clear();
            p->T.shrink_to_fit();
            p->oc.resize(p->cnt.size());
            for (size_t k = 0; k < p->oc.size(); k++)
                p->oc[k] = p->off[k] << 8 | p->cnt[k];
            cap[c] = std::move(p);
        });
        return cap[c].get();
    }

    // Trường của miếng i (loại a, góc ra) khi di động quanh miếng j (loại b, góc rb).
    // Vị trí cần hỏi là q = sg * (p_i - p_j); pháp tuyến đọc ra cũng phải nhân sg thì mới là hướng dời miếng i.
    const Cap *tra(int a, int ra, int b, int rb, int &sg) {
        int s = ra ^ rb;
        if (a <= b) {
            sg = ra ? 1 : -1;
            return lay(a, b, s);
        }
        sg = rb ? -1 : 1;
        return lay(b, a, s);
    }
};

// Một miếng trên sơ đồ. bo: thuộc bộ thứ mấy; tu_do: được tự chọn góc; goc: góc khởi đầu, 1 là xoay 180 độ.
struct Mieng {
    int loai, bo;
    bool tu_do;
    uint8_t goc = 0;
};

// Một thế xếp: tâm hộp bao từng miếng (mm), góc 0/1 và chiều dài sơ đồ.
struct TheXep {
    vector<double> x, y;
    vector<uint8_t> r;
    double L = 0;
};

// Thời gian CPU của cả tiến trình, giây.
inline double gio_cpu() {
    FILETIME a, b, c, d;
    GetProcessTimes(GetCurrentProcess(), &a, &b, &c, &d);
    auto f = [](const FILETIME &x) { return ((double)x.dwHighDateTime * 4294967296.0 + x.dwLowDateTime) * 1e-7; };
    return f(c) + f(d);
}

// Đồng hồ của một luồng tính. Bình thường là giờ thật. phep = true thì giờ là khối lượng phép tính quy đổi, không phụ thuộc máy bận hay rảnh.
struct DongHo {
    bool phep = false;
    double han = 0, bat_dau = 0; // giây
    double viec = 0;             // khối lượng đã làm, ns quy đổi
    // Lớn hơn 0: giờ = CPU của tiến trình chia cho số luồng này, để so các bản trên máy đang bận. Mặc định tắt.
    static inline double cpu = 0;

    static double that() {
        if (cpu > 0)
            return gio_cpu() / cpu;
        return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
    }

    double bay_gio() const { return phep ? viec * 1e-9 : that() - bat_dau; }

    bool het() const { return bay_gio() >= han; }
};

// Bộ giải quy hoạch tuyến tính bằng phương pháp điểm trong: min c.x + phạt vi phạm, với A x >= b và lo <= x <= hi.
// Bài nén nhỏ nhưng phải giải rất nhiều lần. Ma trận của nó hẹp khi xếp ẩn theo x, nên phân tích Cholesky theo đường bao, khối 4x4, bằng AVX2.
struct QHTT {
    // Một ràng buộc: tổng a[k] * x[v[k]] >= b, m ẩn. w < 0: bắt buộc; w > 0: được vi phạm, phạt w cho mỗi đơn vị.
    // giai() chỉ đọc tối đa 4 ẩn mỗi hàng.
    struct Hang {
        int v[5];
        double a[5];
        int m;
        double b, w;
    };

    double ds_mu = 1e-7, ds_rp = 1e-7; // ngưỡng dừng: độ bù trung bình, sai lệch ràng buộc lớn nhất
    int n = 0;                         // số ẩn
    vector<Hang> H;
    vector<double> c, lo, hi, x;    // hệ số mục tiêu, cận dưới, cận trên, nghiệm
    double viec = 0;                // khối lượng đã làm, ns quy đổi
    int so_lap = 0;                 // số vòng lần giải gần nhất
    uint64_t t_chol = 0, t_all = 0; // nhịp CPU, để đo
    // Ma trận lưu theo đường bao: hàng khối I có các khối 4x4 J = fb[I]..I, bắt đầu ở Kb + rb[I]; trong khối lưu theo cột. Kb là Kv căn 32 byte.
    vector<int> fb;
    vector<size_t> rb;
    vector<double> Kv;
    double *Kb = nullptr;

    double *khoi(int I, int J) { return Kb + rb[I] + (size_t)(J - fb[I]) * 16; }

    // Phân tích Cholesky tại chỗ, K = L L^T. Đường chéo lưu nghịch đảo để các bước sau chỉ nhân, không chia.
    void phan_tich(int nb) {
        for (int I = 0; I < nb; I++) {
            double *RI = khoi(I, fb[I]) - (ptrdiff_t)fb[I] * 16;
            for (int J = fb[I]; J <= I; J++) {
                const double *RJ = khoi(J, fb[J]) - (ptrdiff_t)fb[J] * 16;
                const int k0 = std::max(fb[I], fb[J]);
                double *X = RI + (size_t)J * 16;
                __m256d a0 = _mm256_setzero_pd(), a1 = a0, a2 = a0, a3 = a0, b0 = a0, b1 = a0, b2 = a0, b3 = a0;
                const double *p = RI + (size_t)k0 * 16, *q = RJ + (size_t)k0 * 16, *e = RI + (size_t)J * 16;
                for (; p < e; p += 8, q += 8) {
                    __m256d u = _mm256_load_pd(p), v = _mm256_load_pd(p + 4);
                    a0 = _mm256_fmadd_pd(u, _mm256_broadcast_sd(q), a0);
                    a1 = _mm256_fmadd_pd(u, _mm256_broadcast_sd(q + 1), a1);
                    a2 = _mm256_fmadd_pd(u, _mm256_broadcast_sd(q + 2), a2);
                    a3 = _mm256_fmadd_pd(u, _mm256_broadcast_sd(q + 3), a3);
                    b0 = _mm256_fmadd_pd(v, _mm256_broadcast_sd(q + 4), b0);
                    b1 = _mm256_fmadd_pd(v, _mm256_broadcast_sd(q + 5), b1);
                    b2 = _mm256_fmadd_pd(v, _mm256_broadcast_sd(q + 6), b2);
                    b3 = _mm256_fmadd_pd(v, _mm256_broadcast_sd(q + 7), b3);
                }
                __m256d x0 = _mm256_sub_pd(_mm256_load_pd(X), _mm256_add_pd(a0, b0)), x1 = _mm256_sub_pd(_mm256_load_pd(X + 4), _mm256_add_pd(a1, b1)),
                        x2 = _mm256_sub_pd(_mm256_load_pd(X + 8), _mm256_add_pd(a2, b2)), x3 = _mm256_sub_pd(_mm256_load_pd(X + 12), _mm256_add_pd(a3, b3));
                // Khối ngoài đường chéo: nhân với nghịch đảo chuyển vị của khối chéo J.
                if (J < I) {
                    const double *D = RJ + (size_t)J * 16;
                    auto B = [&](int c, int r) { return _mm256_broadcast_sd(D + c * 4 + r); };
                    x0 = _mm256_mul_pd(x0, B(0, 0));
                    x1 = _mm256_mul_pd(_mm256_fnmadd_pd(x0, B(0, 1), x1), B(1, 1));
                    x2 = _mm256_mul_pd(_mm256_fnmadd_pd(x1, B(1, 2), _mm256_fnmadd_pd(x0, B(0, 2), x2)), B(2, 2));
                    x3 = _mm256_mul_pd(_mm256_fnmadd_pd(x2, B(2, 3), _mm256_fnmadd_pd(x1, B(1, 3), _mm256_fnmadd_pd(x0, B(0, 3), x3))), B(3, 3));
                    _mm256_store_pd(X, x0);
                    _mm256_store_pd(X + 4, x1);
                    _mm256_store_pd(X + 8, x2);
                    _mm256_store_pd(X + 12, x3);
                } else {
                    _mm256_store_pd(X, x0);
                    _mm256_store_pd(X + 4, x1);
                    _mm256_store_pd(X + 8, x2);
                    _mm256_store_pd(X + 12, x3);
                    for (int r = 0; r < 4; r++)
                        for (int s = 0; s <= r; s++) {
                            double v = X[s * 4 + r];
                            for (int k = 0; k < s; k++)
                                v -= X[k * 4 + r] * X[k * 4 + s];
                            if (s < r)
                                X[s * 4 + r] = v * X[s * 4 + s];
                            else {
                                // Chốt không dương là do làm tròn lúc sắp hội tụ. Thay bằng số rất lớn để ẩn đó gần như đứng yên trong vòng này.
                                if (v <= 1e-300)
                                    v = 1e30;
                                X[r * 4 + r] = 1.0 / sqrt(v);
                            }
                        }
                }
            }
        }
    }

    // Giải L L^T d = g tại chỗ: thế xuôi rồi thế ngược. g có 4 * nb ô.
    void the(int nb, double *g) {
        for (int I = 0; I < nb; I++) {
            const double *R = khoi(I, fb[I]);
            __m256d s = _mm256_loadu_pd(g + 4 * I);
            __m256d s2 = _mm256_setzero_pd();
            for (int J = fb[I]; J < I; J++, R += 16) {
                s = _mm256_fnmadd_pd(_mm256_load_pd(R), _mm256_broadcast_sd(g + 4 * J), s);
                s2 = _mm256_fmadd_pd(_mm256_load_pd(R + 4), _mm256_broadcast_sd(g + 4 * J + 1), s2);
                s = _mm256_fnmadd_pd(_mm256_load_pd(R + 8), _mm256_broadcast_sd(g + 4 * J + 2), s);
                s2 = _mm256_fmadd_pd(_mm256_load_pd(R + 12), _mm256_broadcast_sd(g + 4 * J + 3), s2);
            }
            alignas(32) double t[4];
            _mm256_store_pd(t, _mm256_sub_pd(s, s2));
            for (int r = 0; r < 4; r++) {
                double v = t[r];
                for (int k = 0; k < r; k++)
                    v -= R[k * 4 + r] * g[4 * I + k];
                g[4 * I + r] = v * R[r * 4 + r];
            }
        }
        // Thế ngược: xong khối I thì trừ phần của nó ở các khối trước, g_J -= L_IJ^T y.
        for (int I = nb - 1; I >= 0; I--) {
            const double *D = khoi(I, I);
            double *y = g + 4 * I;
            for (int r = 3; r >= 0; r--) {
                double v = y[r];
                for (int k = r + 1; k < 4; k++)
                    v -= D[r * 4 + k] * y[k];
                y[r] = v * D[r * 4 + r];
            }
            const __m256d Y = _mm256_loadu_pd(y);
            const double *R = khoi(I, fb[I]);
            for (int J = fb[I]; J < I; J++, R += 16) {
                __m256d a = _mm256_mul_pd(_mm256_load_pd(R), Y), b = _mm256_mul_pd(_mm256_load_pd(R + 4), Y), c_ = _mm256_mul_pd(_mm256_load_pd(R + 8), Y),
                        d = _mm256_mul_pd(_mm256_load_pd(R + 12), Y);
                __m256d ab = _mm256_hadd_pd(a, b), cd = _mm256_hadd_pd(c_, d);
                __m256d t = _mm256_add_pd(_mm256_permute2f128_pd(ab, cd, 0x20), _mm256_permute2f128_pd(ab, cd, 0x31));
                _mm256_storeu_pd(g + 4 * J, _mm256_sub_pd(_mm256_loadu_pd(g + 4 * J), t));
            }
        }
    }

    vector<double> bo;
    vector<int> V;
    vector<double> Aa;

    // Giải bài hiện tại, tối đa lap_max vòng, kiểu Mehrotra: mỗi vòng dự đoán rồi hiệu chỉnh, dùng chung một lần phân tích ma trận.
    // Trả true nếu hội tụ. Nơi gọi vẫn phải đo lại thế xếp, không tin thẳng nghiệm.
    bool giai(int lap_max = 40) {
#pragma clang fp reassociate(on)
        uint64_t T0 = __rdtsc();
        const int m = (int)H.size(), nb = (n + 3) / 4, n4 = 4 * nb, m4 = (m + 3) & ~3;
        fb.resize(nb);
        rb.assign(nb + 1, 0);
        for (int I = 0; I < nb; I++)
            fb[I] = I;
        // Trải các ràng buộc ra mảng 4 ẩn mỗi hàng. Chỗ thiếu trỏ vào ẩn giả n4 luôn bằng 0, để vòng tính không phải rẽ nhánh.
        V.assign((size_t)4 * m4, n4);
        Aa.assign((size_t)4 * m4, 0.0);
        for (int k = 0; k < m; k++) {
            int mn = n;
            for (int q = 0; q < H[k].m; q++) {
                V[4 * k + q] = H[k].v[q];
                Aa[4 * k + q] = H[k].a[q];
                mn = std::min(mn, H[k].v[q]);
            }
            for (int q = 0; q < H[k].m; q++)
                fb[H[k].v[q] / 4] = std::min(fb[H[k].v[q] / 4], mn / 4);
        }
        // Ẩn cuối dính nhiều hàng nên hàng khối cuối để đầy.
        fb[nb - 1] = 0;
        for (int I = 0; I < nb; I++)
            rb[I + 1] = rb[I] + (size_t)(I - fb[I] + 1) * 16;
        if (Kv.size() < rb[nb] + 4)
            Kv.resize(rb[nb] + 4);
        Kb = (double *)(((uintptr_t)Kv.data() + 31) & ~(uintptr_t)31);
        double cp = 0;
        for (int I = 0; I < nb; I++)
            cp += 16.0 * (I - fb[I]) * (I - fb[I]);
        // Mọi mảng làm việc nằm trong một vùng nhớ: m4 ô cho mỗi mảng theo hàng, nx ô cho mỗi mảng theo ẩn.
        const int nx = n4 + 4;
        bo.assign((size_t)14 * m4 + (size_t)18 * nx + 8, 0.0);
        double *P = bo.data();
        auto xm = [&]() {
            double *r = P;
            P += m4;
            return r;
        };
        auto xn = [&]() {
            double *r = P;
            P += nx;
            return r;
        };
        // Theo hàng: t phần dư, s phần vi phạm (chỉ hàng được vi phạm, ms = 1), y đối ngẫu, z = w - y.
        // Theo ẩn: tl, tu phần dư tới cận dưới, cận trên; yl, yh đối ngẫu của chúng. Tên bắt đầu bằng d là hướng đi.
        double *t = xm(), *s = xm(), *y = xm(), *z = xm(), *w = xm(), *ms = xm(), *b = xm(), *th = xm(), *rhs = xm(), *rp = xm(), *rt = xm(), *rs = xm(),
               *dy = xm(), *dts = xm();
        static thread_local vector<double> bb2;
        bb2.assign(2 * m4, 0.0);
        double *dt = dts, *ds = bb2.data();
        double *X = xn(), *tl = xn(), *tu = xn(), *yl = xn(), *yh = xn(), *dx = xn(), *rd = xn(), *dyl = xn(), *dyh = xn(), *dtl = xn(), *dth = xn(),
               *cl = xn(), *ch = xn(), *lo_ = xn(), *hi_ = xn(), *cc = xn(), *itl = xn(), *ith = xn();
        for (int i = 0; i < n; i++) {
            lo_[i] = lo[i];
            hi_[i] = hi[i];
            cc[i] = c[i];
            X[i] = std::min(std::max(0.0, lo[i] + 1e-3 * (hi[i] - lo[i])), hi[i] - 1e-3 * (hi[i] - lo[i]));
        }
        for (int i = 0; i < n; i++) {
            tl[i] = std::max(X[i] - lo[i], 1e-3);
            tu[i] = std::max(hi[i] - X[i], 1e-3);
            yl[i] = yh[i] = 0.1;
        }
        const int *v = V.data();
        const double *a = Aa.data();
        // nhan: r = A u. nhan_t: r += sg * A^T u.
        auto nhan = [&](const double *u, double *r) {
            for (int k = 0; k < m; k++) {
                const int *vk = v + 4 * k;
                const double *ak = a + 4 * k;
                r[k] = ak[0] * u[vk[0]] + ak[1] * u[vk[1]] + ak[2] * u[vk[2]] + ak[3] * u[vk[3]];
            }
        };
        auto nhan_t = [&](const double *u, double *r, double sg) {
            for (int k = 0; k < m; k++) {
                const int *vk = v + 4 * k;
                const double *ak = a + 4 * k;
                const double uk = sg * u[k];
                r[vk[0]] += ak[0] * uk;
                r[vk[1]] += ak[1] * uk;
                r[vk[2]] += ak[2] * uk;
                r[vk[3]] += ak[3] * uk;
            }
        };
        static thread_local vector<double> av;
        av.assign(m4, 0.0);
        double *ax = av.data();
        nhan(X, ax);
        for (int k = 0; k < m4; k++) {
            t[k] = y[k] = z[k] = 1;
            w[k] = 1e300;
        }
        for (int k = 0; k < m; k++) {
            b[k] = H[k].b;
            double e = ax[k] - b[k];
            t[k] = std::max(e, 1.0);
            if (H[k].w > 0) {
                ms[k] = 1;
                w[k] = H[k].w;
                s[k] = std::max(t[k] - e, 1.0);
                y[k] = std::min(0.1, w[k] / 2);
                z[k] = w[k] - y[k];
            } else {
                y[k] = 0.1;
                z[k] = 1e300;
            }
        }
        bool ok = false;
        int dem = 2 * n;
        for (int k = 0; k < m; k++)
            dem += 1 + (ms[k] > 0);
        // Mỗi vòng: rd, rp là sai lệch đối ngẫu và sai lệch ràng buộc, mu là độ bù trung bình. Cả ba đủ nhỏ thì dừng.
        for (int lap = 0; lap < lap_max; lap++) {
            so_lap = lap;
            double mu = 0, rpm = 0, rdm = 0;
            nhan(X, ax);
            for (int i = 0; i < n; i++)
                rd[i] = cc[i] - yl[i] + yh[i];
            nhan_t(y, rd, -1.0);
            rd[n4] = 0;
            for (int k = 0; k < m; k++) {
                rp[k] = b[k] - ax[k] - s[k] + t[k];
                double q = fabs(rp[k]);
                rpm = q > rpm ? q : rpm;
                mu += t[k] * y[k] + ms[k] * s[k] * z[k];
            }
            for (int i = 0; i < n; i++) {
                mu += tl[i] * yl[i] + tu[i] * yh[i];
                double q = fabs(rd[i]);
                rdm = q > rdm ? q : rdm;
            }
            mu /= dem;
            if (mu < ds_mu && rpm < ds_rp && rdm < 1e-6) {
                ok = true;
                break;
            }
            // K = A^T diag(th) A cộng phần của hai cận trên đường chéo. Phần vi phạm s đã khử vào th nên không làm hệ to thêm.
            memset(Kb, 0, rb[nb] * sizeof(double));
            for (int k = 0; k < m; k++)
                th[k] = 1.0 / (t[k] / y[k] + s[k] / z[k]);
            for (int k = 0; k < m; k++) {
                const int *vk = v + 4 * k;
                const double *ak = a + 4 * k;
                const int km = H[k].m;
                for (int p = 0; p < km; p++) {
                    const int vp = vk[p], I = vp >> 2;
                    double *R = Kb + rb[I] - (ptrdiff_t)fb[I] * 16 + (vp & 3);
                    const double ap = ak[p] * th[k];
                    for (int q = 0; q < km; q++)
                        if (vk[q] <= vp)
                            R[4 * (ptrdiff_t)vk[q]] += ap * ak[q];
                }
            }
            for (int i = 0; i < n; i++) {
                itl[i] = 1 / tl[i];
                ith[i] = 1 / tu[i];
            }
            for (int i = 0; i < n4; i++)
                khoi(i >> 2, i >> 2)[(i & 3) * 5] += i < n ? yl[i] * itl[i] + yh[i] * ith[i] + 1e-12 : 1.0;
            uint64_t q0 = __rdtsc();
            phan_tich(nb);
            t_chol += __rdtsc() - q0;
            viec += cp * 0.06 + m * 60.0;
            // Hướng đi ứng với tâm sm. hc = 1 thì cộng phần hiệu chỉnh bậc hai lấy từ hướng dự đoán.
            auto huong = [&](double sm, double hc) {
                for (int k = 0; k < m; k++) {
                    rt[k] = sm - t[k] * y[k] - hc * dt[k] * dy[k];
                    rs[k] = ms[k] * (sm - s[k] * z[k] + hc * ds[k] * dy[k]);
                    rhs[k] = rp[k] + rt[k] / y[k] - rs[k] / z[k];
                    ax[k] = th[k] * rhs[k];
                }
                for (int i = 0; i < n; i++) {
                    cl[i] = sm - tl[i] * yl[i] - hc * dtl[i] * dyl[i];
                    ch[i] = sm - tu[i] * yh[i] - hc * dth[i] * dyh[i];
                    double el = lo_[i] - X[i] + tl[i], eh = X[i] + tu[i] - hi_[i];
                    dx[i] = -rd[i] + (yl[i] * el + cl[i]) * itl[i] - (yh[i] * eh + ch[i]) * ith[i];
                }
                for (int i = n; i < nx; i++)
                    dx[i] = 0;
                nhan_t(ax, dx, 1.0);
                dx[n4] = 0;
                the(nb, dx);
                for (int i = n; i < nx; i++)
                    dx[i] = 0;
                nhan(dx, ax);
                for (int k = 0; k < m; k++) {
                    dy[k] = (rhs[k] - ax[k]) * th[k];
                    dt[k] = (rt[k] - t[k] * dy[k]) / y[k];
                    ds[k] = ms[k] * (rs[k] + s[k] * dy[k]) / z[k];
                }
                for (int i = 0; i < n; i++) {
                    double el = lo_[i] - X[i] + tl[i], eh = X[i] + tu[i] - hi_[i];
                    dtl[i] = dx[i] - el;
                    dth[i] = -dx[i] - eh;
                    dyl[i] = (cl[i] - yl[i] * dtl[i]) * itl[i];
                    dyh[i] = (ch[i] - yh[i] * dth[i]) * ith[i];
                }
            };
            // Bước dài nhất mà mọi biến còn dương, tách riêng ap (x, t, s) và ad (đối ngẫu). Lấy max của -d/v để véc-tơ hóa được.
            auto buoc = [&](double &ap, double &ad) {
                double p = 1, d = 1;
                for (int k = 0; k < m; k++) {
                    double u = -dt[k] / t[k], u2 = s[k] > 0 ? -ds[k] / s[k] : 0, q = -dy[k] / y[k], q2 = dy[k] / z[k];
                    u = u > u2 ? u : u2;
                    q = q > q2 ? q : q2;
                    p = u > p ? u : p;
                    d = q > d ? q : d;
                }
                for (int i = 0; i < n; i++) {
                    double u = -dtl[i] * itl[i], u2 = -dth[i] * ith[i], q = -dyl[i] / yl[i], q2 = -dyh[i] / yh[i];
                    u = u > u2 ? u : u2;
                    q = q > q2 ? q : q2;
                    p = u > p ? u : p;
                    d = q > d ? q : d;
                }
                ap = 1 / p;
                ad = 1 / d;
            };
            double ap, ad;
            huong(0, 0);
            buoc(ap, ad);
            double m2 = 0;
            for (int k = 0; k < m; k++)
                m2 += (t[k] + ap * dt[k]) * (y[k] + ad * dy[k]) + ms[k] * (s[k] + ap * ds[k]) * (z[k] - ad * dy[k]);
            for (int i = 0; i < n; i++)
                m2 += (tl[i] + ap * dtl[i]) * (yl[i] + ad * dyl[i]) + (tu[i] + ap * dth[i]) * (yh[i] + ad * dyh[i]);
            m2 /= dem;
            double sg = m2 / mu;
            sg = sg * sg * sg;
            huong(std::max(sg * mu, 1e-10), 1.0);
            buoc(ap, ad);
            ap = std::min(1.0, ap * 0.995);
            ad = std::min(1.0, ad * 0.995);
            for (int i = 0; i < n; i++) {
                X[i] += ap * dx[i];
                tl[i] += ap * dtl[i];
                tu[i] += ap * dth[i];
                yl[i] += ad * dyl[i];
                yh[i] += ad * dyh[i];
            }
            for (int k = 0; k < m; k++) {
                t[k] += ap * dt[k];
                y[k] += ad * dy[k];
                s[k] += ap * ds[k];
                double q = w[k] - y[k];
                z[k] = q > 1e-300 ? q : 1e-300;
            }
        }
        x.assign(X, X + n);
        t_all += __rdtsc() - T0;
        return ok;
    }
};

// Tham số của bộ xếp. Giá trị thật sự chạy do Tim chép từ ThamTim (tim.hpp), không phải các số ghi ở đây.
struct ThamSo {
    float ih = 0;                                   // giá của độ sâu D là D * (1 + ih * D)
    double al = 1;                                  // số mũ của tỉ lệ (căn diện tích / bề rộng) trong hệ số cặp
    double mu_cs = 0.5;                             // số mũ của kích thước trung bình trong hệ số cặp
    float tang0 = 1.2f, tang1 = 0.8f, giam = 0.95f; // cập nhật trọng số, xem cap_nhat_trong_so
    float kl = 4, kc = 40;                          // ứng viên có giá thô > kl * giá đang có + kc thì bỏ
    int u16 = 1;                                    // 1: quét bằng bản đồ 16 bit
    float p_dao = 1;                                // xác suất quét cả chiều xoay ngược trong cửa sổ gần
    float rcat = 2;                                 // cắt sớm: coi như mỗi độ sâu chỉ giảm được rcat * r
    float cua_so = 300;                             // nửa bề rộng cửa sổ quét quanh vị trí cũ, mm
    double p_xa = 0.5;                              // xác suất quét thêm một cửa sổ ngẫu nhiên ở chỗ khác
    int K = 10;                                     // số ứng viên được tinh chỉnh
    double ngoai = 0;                               // cho lố mép khổ, mm; chỉ khác 0 ở chế độ khít, vẫn dưới dung sai 1e-6 của bộ kiểm
    double bien_lp = 2e-4;                          // khe hở tối thiểu giữa hai miếng khi nén, mm
};

// Trạng thái xếp của một luồng trên một sơ đồ: vị trí các miếng, trọng số và độ sâu chồng của từng cặp.
struct BoXep {
    Kho &K;
    vector<Mieng> M;
    int N;
    double W;
    ThamSo ts;
    DongHo &dh;
    Rng rng;
    vector<float> px, py, hw, hh; // tâm và nửa hộp bao từng miếng, mm
    vector<uint8_t> rot;          // góc 0/1
    double L = 0;                 // chiều dài đang nhắm tới, mm
    vector<float> lam, cs;        // N*N: trọng số GLS, luôn >= 1; hệ số kích thước, trung bình 1
    // Bảng tra theo (loại i * 2 + góc i) * T2 + (loại j * 2 + góc j), điền dần khi cần: trường, dấu sg (0 là chưa điền), lưới thô.
    vector<const Cap *> bang;
    vector<int8_t> dau;
    vector<Tho> btho;
    int T2 = 0;

    // Bản gọn của Cap cho tinh_chinh: vừa một dòng bộ nhớ đệm 64 byte.
    struct alignas(64) CapN {
        float x0, y0;
        int nx, ny;
        const uint32_t *o;
        const uint16_t *lst;
        const CanhF *F;
        float sg;
    };

    vector<CapN> bh;
    vector<float> bd;                // bản đồ giá của quet(), 1 ô = 1 ô lưới thô
    vector<float> ov;                // N*N: giá chồng từng cặp, chưa nhân trọng số
    double so_cong = 0, so_dcap = 0; // số ô đã cộng, số cặp đã quét, để đo
    bool vet = false;
    double dem_nuoc = 0, dem_quet = 0; // số lần gọi chuyen, số lượt gls, để đo

    BoXep(Kho &k, vector<Mieng> m, DongHo &d, uint64_t hat) : K(k), M(std::move(m)), N((int)M.size()), W(k.W), dh(d), rng(hat) {
        px.assign(N, 0);
        py.assign(N, 0);
        hw.resize(N);
        hh.resize(N);
        rot.assign(N, 0);
        doi.assign(N, 1);
        for (int i = 0; i < N; i++) {
            hw[i] = (float)K.L[M[i].loai].w2;
            hh[i] = (float)K.L[M[i].loai].h2;
        }
        cs.assign((size_t)N * N, 1);
        lam.assign((size_t)N * N, 1);
        ov.assign((size_t)N * N, 0);
        dat_cs();
        T2 = (int)K.L.size() * 2;
        bang.assign((size_t)T2 * T2, nullptr);
        dau.assign((size_t)T2 * T2, 0);
        btho.assign((size_t)T2 * T2, Tho{});
        bh.assign((size_t)T2 * T2, CapN{});
    }

    // Hệ số từng cặp: (căn diện tích nhỏ hơn / bề rộng trung bình)^al * (kích thước trung bình)^mu_cs, chia để trung bình bằng 1.
    // Nhờ al, hai dải mỏng đè khít lên nhau bị phạt nặng ngang một miếng lớn chồng một phần.
    void dat_cs() {
        vector<double> be(N), sq(N);
        double sm = 0;
        for (int i = 0; i < N; i++) {
            const Loai &l = K.L[M[i].loai];
            sq[i] = sqrt(l.S);
            sm += sq[i] / N;
            be[i] = std::min(l.be, sq[i]);
        }
        double tb = 0;
        for (int i = 0; i < N; i++)
            for (int j = 0; j < N; j++) {
                double c = pow(std::min(sq[i], sq[j]) / (0.5 * (be[i] + be[j])), ts.al) * pow(sqrt(sq[i] * sq[j]) / sm, ts.mu_cs);
                cs[(size_t)i * N + j] = (float)c;
                tb += c / N / N;
            }
        for (float &c : cs)
            c = (float)(c / tb);
    }

    inline float phat(float d) const { return d * (1 + ts.ih * d); }

    // Trường của cặp miếng (i, j) ở góc (ri, rj), lấy từ bảng tra, thiếu thì điền.
    inline const Cap *cap(int i, int ri, int j, int rj, int &sg) {
        size_t c = (size_t)(M[i].loai * 2 + ri) * T2 + (M[j].loai * 2 + rj);
        const Cap *p = bang[c];
        if (!p) {
            int s;
            p = K.tra(M[i].loai, ri, M[j].loai, rj, s);
            bang[c] = p;
            dau[c] = (int8_t)s;
            btho[c] = p->tho;
            bh[c] = {p->x0, p->y0, p->nx, p->ny, p->oc.data(), p->lst.data(), p->F.data(), (float)s};
        }
        sg = dau[c];
        return p;
    }

    // Độ sâu miếng i (góc ri, tâm (x, y)) chồng lên miếng j đang đứng yên; (nx, ny) là hướng dời i để hết chồng.
    inline float do_sau(int i, int ri, float x, float y, int j, float &nx, float &ny) {
        int sg;
        const Cap *c = cap(i, ri, j, rot[j], sg);
        float d = hoi(*c, K.ig, sg * (x - px[j]), sg * (y - py[j]), nx, ny);
        nx *= sg;
        ny *= sg;
        return d;
    }

    vector<int> hx; // hàng xóm của lần gọi hang_xom gần nhất

    // Các miếng có hộp bao chạm hộp bao của miếng i đặt tại (x, y), nới thêm r mm.
    void hang_xom(int i, float x, float y, float r) {
        hx.clear();
        const float *PX = px.data(), *PY = py.data(), *HW = hw.data(), *HH = hh.data();
        float a = hw[i] + r, b = hh[i] + r;
        static thread_local vector<uint8_t> c;
        c.resize(N);
        uint8_t *C = c.data();
        for (int j = 0; j < N; j++)
            C[j] = (std::fabs(PX[j] - x) < HW[j] + a) & (std::fabs(PY[j] - y) < HH[j] + b);
        for (int j = 0; j < N; j++)
            if (C[j] && j != i)
                hx.push_back(j);
        dh.viec += 40 + N * 0.3;
    }

    double tong_sau = 0; // tổng độ sâu chồng, mm
    double tong_tho = 0; // tổng chồng đã nhân hệ số kích thước; dùng để so thế nào ít chồng hơn
    float chong_max = 0;
    static constexpr float NG = 0.02f; // chồng dưới mức này (mm) coi như không: để phần nén xử lý
    vector<uint8_t> doi;               // 1: miếng đã dời từ lần tính chồng trước

    // Tính lại độ sâu chồng mọi cặp và các tổng. tat_ca = false: chỉ tính lại các cặp có miếng vừa dời.
    void tinh_chong(bool tat_ca = true) {
        DO(0);
        if (tat_ca) {
            std::fill(ov.begin(), ov.end(), 0.f);
            doi.assign(N, 1);
        } else
            for (int i = 0; i < N; i++)
                if (doi[i])
                    for (int j = 0; j < N; j++)
                        ov[(size_t)i * N + j] = ov[(size_t)j * N + i] = 0;
        for (int i = 0; i < N; i++)
            if (doi[i]) {
                hang_xom(i, px[i], py[i], 0);
                for (int j : hx)
                    if (j > i || !doi[j]) {
                        float a, b;
                        float d = do_sau(i, rot[i], px[i], py[i], j, a, b);
                        if (d > NG)
                            ov[(size_t)i * N + j] = ov[(size_t)j * N + i] = phat(d);
                    }
                dh.viec += hx.size() * 60.0;
            }
        std::fill(doi.begin(), doi.end(), 0);
        tong_tho = 0;
        chong_max = 0;
        tong_sau = 0;
        for (int i = 0; i < N; i++) {
            const float *o = &ov[(size_t)i * N], *c = &cs[(size_t)i * N];
            float s = 0, m = 0, d = 0;
            {
#pragma clang fp reassociate(on)
                for (int j = 0; j < N; j++) {
                    s += o[j] * c[j];
                    d += o[j];
                    m = o[j] > m ? o[j] : m;
                }
            }
            tong_tho += s * 0.5;
            tong_sau += d * 0.5;
            chong_max = std::max(chong_max, m);
        }
        if (chong_max <= 0)
            tong_tho = 0;
    }

    // Giá của miếng i tại (x, y): tổng chồng nhân trọng số với các hàng xóm có sẵn trong hx. Vượt cat thì dừng sớm.
    float chi_phi(int i, int ri, float x, float y, float cat = 1e30f) {
        const float *lm = &lam[(size_t)i * N], *cc = &cs[(size_t)i * N];
        float s = 0, a, b;
        for (int j : hx) {
            float d = do_sau(i, ri, x, y, j, a, b);
            if (d > 0) {
                s += phat(d) * lm[j] * cc[j];
                if (s > cat)
                    break;
            }
        }
        dh.viec += hx.size() * 60.0;
        return s;
    }

    // Phần sau của hoi() khi đã có danh sách cạnh: độ sâu có dấu và pháp tuyến.
    static inline float canh_gan(const CanhF *F, const uint16_t *p, int n, float qx, float qy, float &nx, float &ny) {
        float best = 1e30f, du = 0, s = 0, bnx = 0, bny = 0, bx = 0, by = 0;
        bool dinh = false;
        for (int k = 0; k < n; k++) {
            const CanhF &e = F[p[k]];
            float ux = qx - e.ax, uy = qy - e.ay, t = ux * e.dx + uy * e.dy, tt = t < 0 ? 0 : (t > e.len ? e.len : t);
            float vx = ux - tt * e.dx, vy = uy - tt * e.dy, d2 = vx * vx + vy * vy;
            if (d2 > best + du)
                continue;
            float h = ux * e.nx + uy * e.ny;
            if (d2 < best - du || std::fabs(h) > std::fabs(s)) {
                s = h;
                bnx = e.nx;
                bny = e.ny;
                bx = vx;
                by = vy;
                dinh = tt != t;
            }
            if (d2 < best) {
                best = d2;
                du = 1e-4f + 3e-5f * best;
            }
        }
        float d = std::sqrt(best);
        if (dinh && d > 0.05f) {
            float k = (s < 0 ? -1.0f : 1.0f) / d;
            nx = bx * k;
            ny = by * k;
        } else {
            nx = bnx;
            ny = bny;
            if (!dinh)
                return -s;
        }
        return s < 0 ? d : -d;
    }

    // Bảng hoán vị dồn các phần tử được chọn trong mặt nạ 8 bit về đầu thanh ghi.
    static inline __m256i nen_chi_so(unsigned mk) {
        uint64_t e = _pdep_u64(mk, 0x0101010101010101ull) * 0xff;
        return _mm256_cvtepu8_epi32(_mm_cvtsi64_si128((long long)_pext_u64(0x0706050403020100ull, e)));
    }

    // Tinh chỉnh (x, y) bắt đầu từ hộp nửa cạnh r, trả về giá sau cùng. Quanh một điểm, độ sâu với mỗi hàng xóm gần như tuyến tính,
    // nên mỗi vòng giải đúng bài toán hai ẩn đó rồi đo lại bằng độ sâu thật. fcat: giá đang có; thấy khó bằng được thì bỏ sớm.
    float tinh_chinh(int i, int ri, float &x, float &y, float r, float fcat) {
        DO(1);
        const float x0 = hw[i], x1 = (float)L - hw[i], y0 = hh[i], y1 = (float)W - hh[i], m0 = 0.006f;
        // Hàng xóm trong tầm 2,5r, lập một lần cho mọi vòng: vị trí, trọng số và trường của từng miếng.
        alignas(32) float PJX[256], PJY[256], WJ[256];
        const CapN *CJ[256];
        int nh = 0;
        {
            const float a = hw[i] + r * 2.5f, b = hh[i] + r * 2.5f;
            const __m256 X = _mm256_set1_ps(x), Y = _mm256_set1_ps(y), A = _mm256_set1_ps(a), B = _mm256_set1_ps(b), am = _mm256_set1_ps(-0.f);
            const float *lm = &lam[(size_t)i * N], *cc = &cs[(size_t)i * N];
            const size_t hb = (size_t)(M[i].loai * 2 + ri) * T2;
            const float *PX = px.data(), *PY = py.data(), *HW = hw.data(), *HH = hh.data();
            auto nhan = [&](int j) {
                if (j == i || nh == 256)
                    return;
                const CapN *c = &bh[hb + M[j].loai * 2 + rot[j]];
                if (c->sg == 0) {
                    int z;
                    cap(i, ri, j, rot[j], z);
                }
                _mm_prefetch((const char *)c, _MM_HINT_T0);
                CJ[nh] = c;
                PJX[nh] = PX[j];
                PJY[nh] = PY[j];
                WJ[nh++] = lm[j] * cc[j];
            };
            int j = 0;
            for (; j + 8 <= N; j += 8) {
                __m256 u = _mm256_cmp_ps(_mm256_andnot_ps(am, _mm256_sub_ps(_mm256_loadu_ps(PX + j), X)), _mm256_add_ps(_mm256_loadu_ps(HW + j), A),
                                         _CMP_LT_OQ),
                       v = _mm256_cmp_ps(_mm256_andnot_ps(am, _mm256_sub_ps(_mm256_loadu_ps(PY + j), Y)), _mm256_add_ps(_mm256_loadu_ps(HH + j), B),
                                         _CMP_LT_OQ);
                unsigned mk = _mm256_movemask_ps(_mm256_and_ps(u, v));
                while (mk) {
                    nhan(j + (int)_tzcnt_u32(mk));
                    mk &= mk - 1;
                }
            }
            for (; j < N; j++)
                if (std::fabs(PX[j] - x) < HW[j] + a && std::fabs(PY[j] - y) < HH[j] + b)
                    nhan(j);
        }
        dh.viec += 40 + N * 0.1;
        float bf = 1e30f, bx = x, by = y, cx = x, cy = y;
        const float ig = K.ig, rc = ts.rcat * r;
        for (int lap = 0; lap < 7; lap++) {
            alignas(32) float S[64], NX[64], NY[64], WT[64];
            int m = 0;
            float f = 0, can = 0;
            // Tách thành các vòng nhỏ để nạp trước bộ nhớ: tìm ô chứa q, rồi đọc danh sách cạnh của ô, rồi mới tính độ sâu.
            const uint32_t *O[256];
            const uint16_t *Lp[256];
            int Ln[256];
            float QX[256], QY[256];
            int id[256], u = 0;
            for (int k = 0; k < nh; k++) {
                const CapN &c = *CJ[k];
                float qx = c.sg * (cx - PJX[k]), qy = c.sg * (cy - PJY[k]), a = (qx - c.x0) * ig, b = (qy - c.y0) * ig;
                int ix = (int)a, iy = (int)b;
                O[u] = c.o + (size_t)(iy * c.nx + ix);
                QX[u] = qx;
                QY[u] = qy;
                id[u] = k;
                bool co = (a >= 0) & (b >= 0) & (ix < c.nx) & (iy < c.ny);
                if (co)
                    _mm_prefetch((const char *)O[u], _MM_HINT_T0);
                u += co;
            }
            int u2 = 0;
            for (int k = 0; k < u; k++) {
                uint32_t e = *O[k];
                int kk = id[k];
                Lp[u2] = CJ[kk]->lst + (e >> 8);
                _mm_prefetch((const char *)Lp[u2], _MM_HINT_T0);
                Ln[u2] = e & 255;
                QX[u2] = QX[k];
                QY[u2] = QY[k];
                id[u2] = kk;
                u2 += (e & 255) != 0;
            }
            if (lap == 0)
                for (int k = 0; k < u2; k++)
                    _mm_prefetch((const char *)&CJ[id[k]]->F[Lp[k][0]], _MM_HINT_T0);
            for (int k = 0; k < u2; k++) {
                const CapN &c = *CJ[id[k]];
                float nx, ny, d = canh_gan(c.F, Lp[k], Ln[k], QX[k], QY[k], nx, ny);
                if (d < -1.5f * r - 1.0f)
                    continue;
                float w = WJ[id[k]];
                if (d > 0) {
                    f += w * phat(d);
                    if (d > rc)
                        can += w * (d - rc);
                    w *= 1 + 2 * ts.ih * d;
                }
                if (m < 64) {
                    S[m] = d + m0;
                    NX[m] = nx * c.sg;
                    NY[m] = ny * c.sg;
                    WT[m] = w;
                    m++;
                }
            }
            dh.viec += nh * 25.0;
            // Cắt sớm: dù mỗi cặp bớt được rc mm thì giá vẫn cao hơn fcat.
            if (lap == 0 && can > fcat) {
                x = cx;
                y = cy;
                return 1e30f;
            }
            // Khá hơn thì ghi lại. Không khá hơn thì thu hộp và thử lại từ điểm rẻ nhất đã gặp.
            if (f < bf - 1e-4f) {
                bf = f;
                bx = cx;
                by = cy;
                if (f <= 0)
                    break;
            } else {
                r *= 0.35f;
                if (r < 0.02f)
                    break;
                if (lap > 0) {
                    cx = bx;
                    cy = by;
                    bf += 1e-3f;
                    continue;
                }
            }
            if (lap >= 3 && bf > fcat * 3)
                break;
            const float lx = std::max(-r, x0 - cx), ux = std::min(r, x1 - cx), ly = std::max(-r, y0 - cy), uy = std::min(r, y1 - cy);
            // Quá nhiều ràng buộc thì chỉ lấy giao điểm của 24 cái nặng nhất; lúc chấm điểm vẫn tính đủ.
            const int mm = std::min(m, 24);
            if (m > 24)
                for (int a = 0; a < 24; a++) {
                    int b = a;
                    for (int c = a + 1; c < m; c++)
                        if (S[c] * WT[c] > S[b] * WT[b])
                            b = c;
                    std::swap(S[a], S[b]);
                    std::swap(NX[a], NX[b]);
                    std::swap(NY[a], NY[b]);
                    std::swap(WT[a], WT[b]);
                }
            // Giá là hàm lồi, tuyến tính từng khúc, nên đáy nằm ở một giao điểm: liệt kê hết giao điểm rồi chấm 8 điểm một lượt.
            alignas(32) float CX[24 * 12 + 24 * 6 + 24 * 8 + 32], CY[24 * 12 + 24 * 6 + 24 * 8 + 32];
            int nc = 0;
            auto day = [&](float a, float b) {
                CX[nc] = a;
                CY[nc++] = b;
            };
            day(std::min(std::max(0.f, lx), ux), std::min(std::max(0.f, ly), uy));
            day(lx, ly);
            day(lx, uy);
            day(ux, ly);
            day(ux, uy);
            const __m256 LX = _mm256_set1_ps(lx - 1e-4f), UX = _mm256_set1_ps(ux + 1e-4f), LY = _mm256_set1_ps(ly - 1e-4f), UY = _mm256_set1_ps(uy + 1e-4f),
                         am = _mm256_set1_ps(-0.f), Z = _mm256_setzero_ps();
            // Giữ lại các điểm nằm trong hộp.
            auto loc = [&](__m256 dx, __m256 dy, unsigned mk) {
                mk &= (unsigned)_mm256_movemask_ps(_mm256_and_ps(_mm256_and_ps(_mm256_cmp_ps(dx, LX, _CMP_GE_OQ), _mm256_cmp_ps(dx, UX, _CMP_LE_OQ)),
                                                                 _mm256_and_ps(_mm256_cmp_ps(dy, LY, _CMP_GE_OQ), _mm256_cmp_ps(dy, UY, _CMP_LE_OQ))));
                __m256i p = nen_chi_so(mk);
                _mm256_storeu_ps(CX + nc, _mm256_permutevar8x32_ps(dx, p));
                _mm256_storeu_ps(CY + nc, _mm256_permutevar8x32_ps(dy, p));
                nc += (int)_mm_popcnt_u32(mk);
            };
            for (int a = mm; a < ((mm + 7) & ~7); a++)
                S[a] = NX[a] = NY[a] = 0;
            // Giao với 4 cạnh hộp và 2 trục.
            for (int a = 0; a < mm; a += 8) {
                const __m256 s = _mm256_load_ps(S + a), nx = _mm256_load_ps(NX + a), ny = _mm256_load_ps(NY + a), inx = _mm256_div_ps(_mm256_set1_ps(1), nx),
                             iny = _mm256_div_ps(_mm256_set1_ps(1), ny);
                const unsigned kx = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_andnot_ps(am, nx), _mm256_set1_ps(1e-4f), _CMP_GT_OQ)),
                               ky = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_andnot_ps(am, ny), _mm256_set1_ps(1e-4f), _CMP_GT_OQ));
                const __m256 vlx = _mm256_set1_ps(lx), vux = _mm256_set1_ps(ux), vly = _mm256_set1_ps(ly), vuy = _mm256_set1_ps(uy);
                loc(_mm256_mul_ps(_mm256_fnmadd_ps(ny, vly, s), inx), vly, kx);
                loc(_mm256_mul_ps(_mm256_fnmadd_ps(ny, vuy, s), inx), vuy, kx);
                loc(_mm256_mul_ps(s, inx), Z, kx);
                loc(vlx, _mm256_mul_ps(_mm256_fnmadd_ps(nx, vlx, s), iny), ky);
                loc(vux, _mm256_mul_ps(_mm256_fnmadd_ps(nx, vux, s), iny), ky);
                loc(Z, _mm256_mul_ps(s, iny), ky);
            }
            // Giao của từng cặp đường.
            for (int a = 0; a + 1 < mm; a++) {
                const __m256 sa = _mm256_set1_ps(S[a]), na = _mm256_set1_ps(NX[a]), ya = _mm256_set1_ps(NY[a]);
                for (int b = a + 1; b < mm; b += 8) {
                    const __m256 sb = _mm256_loadu_ps(S + b), nb = _mm256_loadu_ps(NX + b), yb = _mm256_loadu_ps(NY + b),
                                 D = _mm256_fmsub_ps(na, yb, _mm256_mul_ps(nb, ya)), iD = _mm256_div_ps(_mm256_set1_ps(1), D);
                    unsigned mk = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_andnot_ps(am, D), _mm256_set1_ps(1e-3f), _CMP_GE_OQ));
                    if (mm - b < 8)
                        mk &= (1u << (mm - b)) - 1;
                    loc(_mm256_mul_ps(_mm256_fmsub_ps(sa, yb, _mm256_mul_ps(sb, ya)), iD), _mm256_mul_ps(_mm256_fmsub_ps(na, sb, _mm256_mul_ps(nb, sa)), iD),
                        mk);
                }
            }
            for (int k = nc; k < ((nc + 7) & ~7); k++) {
                CX[k] = CX[0];
                CY[k] = CY[0];
            }
            // Chấm điểm. Cộng thêm 1e-5 cho mỗi mm dời, để khi bằng giá thì chọn bước ngắn.
            float best = 1e30f, bdx = 0, bdy = 0;
            __m256 vb = _mm256_set1_ps(1e30f);
            const __m256 e5 = _mm256_set1_ps(1e-5f);
            for (int k = 0; k < nc; k += 8) {
                const __m256 dx = _mm256_loadu_ps(CX + k), dy = _mm256_loadu_ps(CY + k);
                __m256 s = _mm256_mul_ps(e5, _mm256_add_ps(_mm256_andnot_ps(am, dx), _mm256_andnot_ps(am, dy)));
                for (int q = 0; q < m; q++)
                    s = _mm256_fmadd_ps(
                        _mm256_set1_ps(WT[q]),
                        _mm256_max_ps(Z, _mm256_fnmadd_ps(_mm256_set1_ps(NY[q]), dy, _mm256_fnmadd_ps(_mm256_set1_ps(NX[q]), dx, _mm256_set1_ps(S[q])))), s);
                unsigned mk = _mm256_movemask_ps(_mm256_cmp_ps(s, vb, _CMP_LT_OQ));
                if (!mk)
                    continue;
                alignas(32) float sv[8];
                _mm256_store_ps(sv, s);
                while (mk) {
                    int q = (int)_tzcnt_u32(mk);
                    mk &= mk - 1;
                    if (sv[q] < best) {
                        best = sv[q];
                        bdx = CX[k + q];
                        bdy = CY[k + q];
                    }
                }
                vb = _mm256_set1_ps(best);
            }
            dh.viec += 60 + nc * m * 0.05 + mm * mm * 0.2;
            cx = std::min(std::max(cx + bdx, x0), x1);
            cy = std::min(std::max(cy + bdy, y0), y1);
            if (std::fabs(bdx) + std::fabs(bdy) < 1e-3f)
                break;
        }
        x = bx;
        y = by;
        return bf > 1e29f ? bf : std::max(0.f, bf);
    }

    // Cộng giá của n ô độ sâu D vào hàng bản đồ R, 8 ô một lượt.
    static inline void cong_hang(float ih, float *R, const uint8_t *D, int n, float w) {
        const __m256 W8 = _mm256_set1_ps(w), I8 = _mm256_set1_ps(2 * ih * w);
        ih *= 2;
        int u = 0;
        for (; u < n; u += 8) {
            __m256 d = _mm256_cvtepi32_ps(_mm256_cvtepu8_epi32(_mm_loadl_epi64((const __m128i *)(D + u))));
            _mm256_storeu_ps(R + u, _mm256_fmadd_ps(_mm256_fmadd_ps(I8, d, W8), d, _mm256_loadu_ps(R + u)));
        }
    }

    // Như cong_hang nhưng đọc D từ phải sang trái, dùng khi sg < 0.
    static inline void cong_nguoc(float ih, float *R, const uint8_t *D, int n, float w) {
        const __m256 W8 = _mm256_set1_ps(w), I8 = _mm256_set1_ps(2 * ih * w);
        ih *= 2;
        const __m128i dao = _mm_setr_epi8(7, 6, 5, 4, 3, 2, 1, 0, -1, -1, -1, -1, -1, -1, -1, -1);
        int u = 0;
        for (; u < n; u += 8) {
            __m256 d = _mm256_cvtepi32_ps(_mm256_cvtepu8_epi32(_mm_shuffle_epi8(_mm_loadl_epi64((const __m128i *)(D - u - 7)), dao)));
            _mm256_storeu_ps(R + u, _mm256_fmadd_ps(_mm256_fmadd_ps(I8, d, W8), d, _mm256_loadu_ps(R + u)));
        }
    }

    // Ứng viên vị trí: giá thô f, tâm (x, y), góc r.
    struct UngVien {
        float f, x, y;
        int r;
    };

    vector<UngVien> uv;

    // Quét lưới thô cho miếng i góc ri, tâm trong dải [xa, xb]: cộng trường của mọi hàng xóm vào bản đồ giá, rồi đưa các ô rẻ vào uv.
    // Mọi ô trong dải đều được chấm giá, không lấy mẫu ngẫu nhiên. Đây là bản số thực; quet16 là bản nhanh.
    void quet(int i, int ri, float xa, float xb) {
        const float g = 2 * K.g, ig = 0.5f * K.ig;
        float X0 = hw[i], Y0 = hh[i];
        int NX = (int)std::floor(((float)L - 2 * hw[i]) * ig) + 1, NY = (int)std::floor(((float)W - 2 * hh[i]) * ig) + 1;
        if (NX < 1)
            NX = 1;
        if (NY < 1)
            NY = 1;
        int c0 = std::max(0, (int)std::floor((xa - X0) * ig)), c1 = std::min(NX, (int)std::ceil((xb - X0) * ig) + 1);
        if (c1 <= c0) {
            c0 = std::max(0, std::min(c0, NX - 1));
            c1 = c0 + 1;
        }
        // Lệch ngẫu nhiên trong phần dư để lưới không rơi mãi vào cùng một chỗ.
        float jx = 0, jy = 0;
        {
            float dx = (float)L - 2 * hw[i] - (NX - 1) * g, dy = (float)W - 2 * hh[i] - (NY - 1) * g;
            if (dx > 0)
                jx = dx * (float)rng.u();
            if (dy > 0)
                jy = dy * (float)rng.u();
        }
        X0 += jx;
        Y0 += jy;
        int nx = c1 - c0;
        int stride = (nx + 23) & ~7;
        bd.assign((size_t)stride * NY, 0.f);
        float *B = bd.data();
        const float *lm = &lam[(size_t)i * N], *cc = &cs[(size_t)i * N];
        float PX0 = X0 + c0 * g;
        const size_t hb = (size_t)(M[i].loai * 2 + ri) * T2;
        double cong = 0, dcap = 0;
        {
            DO(2);
            for (int j = 0; j < N; j++) {
                if (j == i)
                    continue;
                if (px[j] + hw[j] + hw[i] < PX0 || px[j] - hw[j] - hw[i] > PX0 + nx * g)
                    continue;
                const size_t cb = hb + (M[j].loai * 2 + rot[j]);
                int sg = dau[cb];
                if (!sg)
                    cap(i, ri, j, rot[j], sg);
                const Tho *c = &btho[cb];
                dcap++;
                float w = lm[j] * cc[j] * 2.0f;
                const int tx = c->st;
                const uint8_t *TT = c->T + 4 * (size_t)c->ty + 8;
                const int16_t *tk = (const int16_t *)c->T;
                if (sg > 0) {
                    int ox = (int)std::floor((PX0 - px[j] - c->x0) * ig), oy = (int)std::floor((Y0 - py[j] - c->y0) * ig);
                    int a = std::max(0, -oy), b = std::min(NY, c->ty - oy);
                    for (int iy = a; iy < b; iy++) {
                        int v = iy + oy, u0 = std::max((int)tk[2 * v], ox), u1 = std::min((int)tk[2 * v + 1], nx + ox), n = u1 - u0;
                        if (n <= 0)
                            continue;
                        cong_hang(ts.ih, B + (size_t)iy * stride + (u0 - ox), TT + (size_t)v * tx + u0, n, w);
                        cong += n;
                    }
                } else {
                    // Chiều ngược: cột của trường = ox - ix.
                    int ox = (int)std::floor((px[j] - PX0 - c->x0) * ig), oy = (int)std::floor((py[j] - Y0 - c->y0) * ig);
                    int a = std::max(0, oy - c->ty + 1), b = std::min(NY, oy + 1);
                    for (int iy = a; iy < b; iy++) {
                        int v = oy - iy, i0 = std::max(0, ox - (int)tk[2 * v + 1] + 1), i1 = std::min(nx, ox - (int)tk[2 * v] + 1), n = i1 - i0;
                        if (n <= 0)
                            continue;
                        cong_nguoc(ts.ih, B + (size_t)iy * stride + i0, TT + (size_t)v * tx + (ox - i0), n, w);
                        cong += n;
                    }
                }
            }
        }
        DO(3);
        dh.viec += cong * 0.12 + dcap * 90.0 + N * 1.0 + (double)nx * NY * 0.25;
        so_cong += cong;
        so_dcap += dcap;
        // Mỗi khối 8 cột x 2 hàng góp một ô rẻ nhất, để các ứng viên không dồn vào một chỗ trũng.
        const int KY = 2;
        for (int by = 0; by < NY; by += KY)
            for (int bx = 0; bx < nx; bx += 8) {
                float mn = 1e30f;
                int ey = std::min(NY, by + KY), ex = std::min(nx, bx + 8);
                if (ex - bx == 8) {
                    float t[8];
                    for (int q = 0; q < 8; q++)
                        t[q] = 1e30f;
                    for (int y = by; y < ey; y++) {
                        const float *R = B + (size_t)y * stride + bx;
                        for (int q = 0; q < 8; q++)
                            t[q] = R[q] < t[q] ? R[q] : t[q];
                    }
                    for (int q = 0; q < 8; q++)
                        mn = std::min(mn, t[q]);
                } else
                    for (int y = by; y < ey; y++)
                        for (int q = bx; q < ex; q++)
                            mn = std::min(mn, B[(size_t)y * stride + q]);
                if (mn >= nguong)
                    continue;
                // Nhiều ô bằng giá thì bốc ngẫu nhiên.
                int cx = bx, cy = by, dem = 0;
                for (int y = by; y < ey; y++)
                    for (int q = bx; q < ex; q++)
                        if (B[(size_t)y * stride + q] <= mn) {
                            dem++;
                            if (dem == 1 || rng.n(dem) == 0) {
                                cx = q;
                                cy = y;
                            }
                        }
                them_uv({mn, PX0 + cx * g, Y0 + cy * g, ri});
            }
    }

    // Bản đồ 16 bit cộng bão hòa, mỗi lệnh 16 ô.
    vector<uint16_t> bu;

    // Cộng khối h hàng x 16m ô của trường D vào bản đồ R với trọng số w. D bị chặn ở c trước khi nhân để tích không tràn 16 bit.
    // u_nguoc: D trỏ tới khối 16 ô ứng với R[0..15], đọc ngược cả hàng lẫn cột.
    template <int m>
    static void u_xuoi(uint16_t *R, size_t sR, const uint8_t *D, ptrdiff_t sD, int h, uint16_t w, uint8_t c) {
        const __m256i Wv = _mm256_set1_epi16((short)w);
        const __m128i cap = _mm_set1_epi8((char)c);
        for (; h > 0; h--, R += sR, D += sD)
            for (int q = 0; q < m; q++)
                _mm256_storeu_si256(
                    (__m256i *)(R + 16 * q),
                    _mm256_adds_epu16(_mm256_mullo_epi16(_mm256_cvtepu8_epi16(_mm_min_epu8(cap, _mm_loadu_si128((const __m128i *)(D + 16 * q)))), Wv),
                                      _mm256_loadu_si256((const __m256i *)(R + 16 * q))));
    }

    template <int m>
    static void u_nguoc(uint16_t *R, size_t sR, const uint8_t *D, ptrdiff_t sD, int h, uint16_t w, uint8_t c) {
        const __m256i Wv = _mm256_set1_epi16((short)w);
        const __m128i cap = _mm_set1_epi8((char)c), dao = _mm_setr_epi8(15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0);
        for (; h > 0; h--, R += sR, D -= sD)
            for (int q = 0; q < m; q++)
                _mm256_storeu_si256(
                    (__m256i *)(R + 16 * q),
                    _mm256_adds_epu16(
                        _mm256_mullo_epi16(_mm256_cvtepu8_epi16(_mm_min_epu8(cap, _mm_shuffle_epi8(_mm_loadu_si128((const __m128i *)(D - 16 * q)), dao))), Wv),
                        _mm256_loadu_si256((const __m256i *)(R + 16 * q))));
    }

    typedef void (*HamCong)(uint16_t *, size_t, const uint8_t *, ptrdiff_t, int, uint16_t, uint8_t);

    // Một việc cộng đã tính sẵn địa chỉ. Lập cả danh sách và nạp trước bộ nhớ rồi mới cộng, để khỏi ngồi đợi bộ nhớ.
    // k: số khối 16 ô mỗi hàng; sg: 1 là đọc xuôi; sD: bước hàng của D.
    struct Lenh {
        uint16_t *R;
        const uint8_t *D;
        int h;
        uint16_t w;
        uint8_t cap;
        int8_t k, sg;
        int16_t sD;
    };

    vector<Lenh> ln;

    // Như quet() nhưng dùng bản đồ 16 bit, không tính ih. F: giá lớn nhất còn cần phân biệt. Ô đắt hơn F đằng nào cũng bị bỏ
    // nên cho bão hòa; nhờ vậy 16 bit là đủ. Giá F ứng với 60000 trên thang 16 bit.
    void quet16(int i, int ri, float xa, float xb, float F) {
        static const HamCong ham[2][5] = {{nullptr, u_nguoc<1>, u_nguoc<2>, u_nguoc<3>, u_nguoc<4>}, {nullptr, u_xuoi<1>, u_xuoi<2>, u_xuoi<3>, u_xuoi<4>}};
        const float g = 2 * K.g, ig = 0.5f * K.ig;
        float X0 = hw[i], Y0 = hh[i];
        const int NX = std::max(1, (int)std::floor(((float)L - 2 * hw[i]) * ig) + 1), NY = std::max(1, (int)std::floor(((float)W - 2 * hh[i]) * ig) + 1);
        int c0 = std::max(0, (int)std::floor((xa - X0) * ig)), c1 = std::min(NX, (int)std::ceil((xb - X0) * ig) + 1);
        if (c1 <= c0) {
            c0 = std::max(0, std::min(c0, NX - 1));
            c1 = c0 + 1;
        }
        {
            float dx = (float)L - 2 * hw[i] - (NX - 1) * g, dy = (float)W - 2 * hh[i] - (NY - 1) * g;
            if (dx > 0)
                X0 += dx * (float)rng.u();
            if (dy > 0)
                Y0 += dy * (float)rng.u();
        }
        const int nx = c1 - c0;
        const size_t stride = (size_t)((nx + 15) & ~15) + 48, can = stride * NY + 64;
        if (bu.size() < can)
            bu.resize(can + can / 2);
        memset(bu.data(), 0, can * 2);
        uint16_t *B = bu.data() + 16;
        const float *lm = &lam[(size_t)i * N], *cc = &cs[(size_t)i * N];
        const float PX0 = X0 + c0 * g, PX1 = PX0 + nx * g, ti = 60000.f / F;
        const size_t hb = (size_t)(M[i].loai * 2 + ri) * T2;
        double cong = 0;
        int dcap = 0;
        {
            DO(2);
            if ((int)ln.size() < N)
                ln.resize(N);
            Lenh *Q = ln.data();
            for (int j = 0; j < N; j++) {
                if (px[j] + hw[j] + hw[i] < PX0 || px[j] - hw[j] - hw[i] > PX1 || j == i)
                    continue;
                const size_t cb = hb + (M[j].loai * 2 + rot[j]);
                int sg = dau[cb];
                if (!sg)
                    cap(i, ri, j, rot[j], sg);
                const Tho &c = btho[cb];
                dcap++;
                const int m = c.m, w16 = (int)std::min(65535.f, std::max(1.f, lm[j] * cc[j] * 2.0f * ti + 0.5f)), cap8 = std::min(255, 65535 / w16);
                if (sg > 0) {
                    const int ox = (int)std::floor((PX0 - px[j] - c.x0) * ig), oy = (int)std::floor((Y0 - py[j] - c.y0) * ig), ix = c.a0 - ox, iy = c.r0 - oy;
                    const int a = std::max(0, iy), b = std::min(NY, iy + c.h), q0 = ix < 0 ? (-ix) >> 4 : 0, q1 = std::min(m, (nx - ix + 15) >> 4), k = q1 - q0;
                    if (b <= a || k <= 0)
                        continue;
                    const uint8_t *D = c.D + (size_t)(a - iy) * 16 * m + 16 * q0;
                    uint16_t *R = B + (size_t)a * stride + ix + 16 * q0;
                    cong += k * (b - a);
                    {
                        const char *p0 = (const char *)(c.D + (size_t)(a - iy) * 16 * m), *p1 = p0 + (size_t)(b - a) * 16 * m;
                        for (p0 = (const char *)((uintptr_t)p0 & ~(uintptr_t)63); p0 < p1; p0 += 64)
                            _mm_prefetch(p0, _MM_HINT_T0);
                    }
                    *Q++ = {R, D, b - a, (uint16_t)w16, (uint8_t)cap8, (int8_t)k, 1, (int16_t)(16 * m)};
                } else {
                    const int ox = (int)std::floor((px[j] - PX0 - c.x0) * ig), oy = (int)std::floor((py[j] - Y0 - c.y0) * ig), ix = ox - (c.a0 + 16 * m - 1),
                              iy = oy - (c.r0 + c.h - 1);
                    const int a = std::max(0, iy), b = std::min(NY, iy + c.h), q0 = ix < 0 ? (-ix) >> 4 : 0, q1 = std::min(m, (nx - ix + 15) >> 4), k = q1 - q0;
                    if (b <= a || k <= 0)
                        continue;
                    const uint8_t *D = c.D + (size_t)(c.h - 1 - (a - iy)) * 16 * m + 16 * (m - 1 - q0);
                    uint16_t *R = B + (size_t)a * stride + ix + 16 * q0;
                    cong += k * (b - a);
                    {
                        const char *p0 = (const char *)(c.D + (size_t)(c.h - 1 - (b - 1 - iy)) * 16 * m), *p1 = p0 + (size_t)(b - a) * 16 * m;
                        for (p0 = (const char *)((uintptr_t)p0 & ~(uintptr_t)63); p0 < p1; p0 += 64)
                            _mm_prefetch(p0, _MM_HINT_T0);
                    }
                    *Q++ = {R, D, b - a, (uint16_t)w16, (uint8_t)cap8, (int8_t)k, 0, (int16_t)(16 * m)};
                }
            }
            for (Lenh *q = ln.data(); q < Q; q++) {
                if (q->k <= 4)
                    ham[q->sg][q->k](q->R, stride, q->D, q->sD, q->h, q->w, q->cap);
                else
                    for (int z = 0; z < q->k; z++)
                        if (q->sg)
                            u_xuoi<1>(q->R + 16 * z, stride, q->D + 16 * z, q->sD, q->h, q->w, q->cap);
                        else
                            u_nguoc<1>(q->R + 16 * z, stride, q->D - 16 * z, q->sD, q->h, q->w, q->cap);
            }
        }
        DO(3);
        dh.viec += cong * 0.6 + dcap * 45.0 + N * 0.6 + (double)nx * NY * 0.06 + 100;
        so_cong += cong;
        so_dcap += dcap;
        // ngu(): ngưỡng nhận ứng viên hiện tại, tính trên thang 16 bit.
        const float nti = F / 60000.f;
        auto ngu = [&]() { return (int)std::min(65534.f, std::max(0.f, std::ceil(nguong * ti) - 1)); };
        __m256i LM = _mm256_set1_epi16((short)ngu());
        // Lấy ô rẻ nhất của mỗi khối 8 cột x 2 hàng, như trong quet().
        for (int by = 0; by < NY; by += 2) {
            const uint16_t *R0 = B + (size_t)by * stride, *R1 = by + 1 < NY ? R0 + stride : R0;
            for (int bx = 0; bx < nx; bx += 16) {
                __m256i v = _mm256_min_epu16(_mm256_loadu_si256((const __m256i *)(R0 + bx)), _mm256_loadu_si256((const __m256i *)(R1 + bx)));
                unsigned mk = (unsigned)_mm256_movemask_epi8(_mm256_cmpeq_epi16(_mm256_min_epu16(v, LM), v));
                if (nx - bx < 16)
                    mk &= (1u << (2 * (nx - bx))) - 1;
                if (!mk)
                    continue;
                for (int h = 0; h < 2; h++) {
                    if (!(mk >> (16 * h) & 0xFFFF))
                        continue;
                    const int x0 = bx + 8 * h, x1 = std::min(nx, x0 + 8);
                    int mn = 65536, cx = 0, cy = 0, dem = 0;
                    for (int y = 0; y < (by + 1 < NY ? 2 : 1); y++) {
                        const uint16_t *R = y ? R1 : R0;
                        for (int q = x0; q < x1; q++)
                            if (R[q] <= mn) {
                                if (R[q] < mn) {
                                    mn = R[q];
                                    dem = 0;
                                }
                                dem++;
                                if (dem == 1 || rng.n(dem) == 0) {
                                    cx = q;
                                    cy = by + y;
                                }
                            }
                    }
                    float f = mn * nti;
                    if (mn >= 65535 || f >= nguong)
                        continue;
                    them_uv({f, PX0 + cx * g, Y0 + cy * g, ri});
                }
                LM = _mm256_set1_epi16((short)ngu());
            }
        }
    }

    float nguong = 1e30f; // giá của ứng viên đắt nhất đang giữ; ô đắt hơn thì bỏ qua

    // Giữ K ứng viên rẻ nhất.
    void them_uv(UngVien u) {
        int k = ts.K;
        if ((int)uv.size() < k) {
            uv.push_back(u);
            if ((int)uv.size() == k) {
                nguong = 0;
                for (auto &q : uv)
                    nguong = std::max(nguong, q.f);
            }
            return;
        }
        int b = 0;
        for (int q = 1; q < k; q++)
            if (uv[q].f > uv[b].f)
                b = q;
        if (u.f < uv[b].f) {
            uv[b] = u;
            nguong = 0;
            for (auto &q : uv)
                nguong = std::max(nguong, q.f);
        }
    }

    // Dời miếng i tới chỗ có giá (chồng nhân trọng số) thấp hơn. Trả true nếu đã dời.
    // toan_cuc: quét cả sơ đồ thay vì cửa sổ quanh chỗ cũ. bat_buoc: phải rời chỗ cũ, dù chỗ mới đắt hơn.
    bool chuyen(int i, bool toan_cuc, bool bat_buoc = false) {
        dem_nuoc++;
        DO(6);
        hang_xom(i, px[i], py[i], 0);
        float f0 = bat_buoc ? 1e30f : chi_phi(i, rot[i], px[i], py[i]);
        if (f0 <= 0)
            return false;
        uv.clear();
        nguong = 1e30f;
        float R = ts.cua_so;
        const bool u16 = ts.u16 && !bat_buoc;
        const float F = ts.kl * f0 + ts.kc;
        auto quet = [&](int i, int r, float a, float b) {
            if (u16)
                quet16(i, r, a, b, F);
            else
                this->quet(i, r, a, b);
        };
        if (toan_cuc || 4 * R >= L) {
            quet(i, rot[i], 0, (float)L);
            if (M[i].tu_do)
                quet(i, rot[i] ^ 1, 0, (float)L);
        } else {
            quet(i, rot[i], px[i] - R, px[i] + R);
            if (M[i].tu_do && rng.u() < ts.p_dao)
                quet(i, rot[i] ^ 1, px[i] - R, px[i] + R);
            if (rng.u() < ts.p_xa) {
                float x = hw[i] + (float)rng.u() * std::max(0.f, (float)L - 2 * hw[i]);
                int r = M[i].tu_do ? rng.n(2) : rot[i];
                x = std::min(std::max(x, hw[i] + R), std::max(hw[i], (float)L - hw[i] - R));
                quet(i, r, x - R, x + R);
            }
        }
        std::sort(uv.begin(), uv.end(), [](const UngVien &a, const UngVien &b) { return a.f < b.f; });
        float bf = f0, bx = px[i], by = py[i];
        int br = rot[i];
        // Thử tinh chỉnh ngay tại chỗ cũ trước.
        if (!bat_buoc) {
            float x = px[i], y = py[i];
            float f = tinh_chinh(i, rot[i], x, y, K.g, bf);
            if (f < bf) {
                bf = f;
                bx = x;
                by = y;
            }
        }
        for (auto &u : uv) {
            if (bf <= 0)
                break;
            if (u.f > bf * ts.kl + ts.kc && bf < 1e29f)
                break;
            float x = u.x, y = u.y;
            float f = tinh_chinh(i, u.r, x, y, 1.5f * K.g, bf);
            if (f < bf) {
                bf = f;
                bx = x;
                by = y;
                br = u.r;
            }
        }
        if (bf < f0) {
            px[i] = bx;
            py[i] = by;
            rot[i] = (uint8_t)br;
            doi[i] = 1;
            return true;
        }
        return false;
    }

    // Cặp còn chồng thì tăng trọng số, chồng sâu tăng nhiều hơn; cặp hết chồng thì giảm dần về 1.
    // Nhờ vậy chỗ kẹt đắt dần lên cho tới khi có miếng chịu dời đi.
    void cap_nhat_trong_so() {
        DO(4);
        float mx = std::max(1e-6f, chong_max);
        size_t n2 = (size_t)N * N;
        const float *O = ov.data();
        float *A = lam.data();
        for (size_t k = 0; k < n2; k++) {
            float a = O[k] > 0 ? A[k] * (ts.tang0 + ts.tang1 * O[k] / mx) : A[k] * ts.giam;
            A[k] = a < 1 ? 1 : a;
        }
        dh.viec += n2 * 0.3;
        float m = 0;
        for (size_t k = 0; k < n2; k++)
            m = std::max(m, A[k]);
        // Co thang để số float không tràn.
        if (m > 1e12f)
            for (size_t k = 0; k < n2; k++)
                A[k] = std::max(1.f, A[k] * 1e-6f);
    }

    // Chép thế hiện tại ra S.
    void luu(TheXep &S) const {
        S.x.assign(px.begin(), px.end());
        S.y.assign(py.begin(), py.end());
        S.r = rot;
        S.L = L;
    }

    // Nạp thế S vào bộ xếp.
    void nap(const TheXep &S) {
        for (int i = 0; i < N; i++) {
            px[i] = (float)S.x[i];
            py[i] = (float)S.y[i];
        }
        rot = S.r;
        L = S.L;
    }

    // Kéo mọi miếng về trong khung L x W.
    void kep() {
        for (int i = 0; i < N; i++) {
            px[i] = std::min(std::max(px[i], hw[i]), std::max(hw[i], (float)L - hw[i]));
            py[i] = std::min(std::max(py[i], hh[i]), std::max(hh[i], (float)W - hh[i]));
        }
    }

    // Thế khởi đầu ở chiều dài L0: đặt lần lượt từng miếng vào chỗ ít chồng nhất, miếng lớn trước, thứ tự có xáo nhẹ.
    void khoi_tao(double L0) {
        L = L0;
        for (int i = 0; i < N; i++) {
            px[i] = -1e6f;
            py[i] = -1e6f;
        }
        vector<int> tt(N);
        for (int i = 0; i < N; i++)
            tt[i] = i;
        vector<double> key(N);
        for (int i = 0; i < N; i++)
            key[i] = K.L[M[i].loai].S * (0.7 + 0.6 * rng.u());
        std::sort(tt.begin(), tt.end(), [&](int a, int b) { return key[a] > key[b]; });
        std::fill(lam.begin(), lam.end(), 1.f);
        for (int i : tt)
            chuyen(i, true, true);
    }

    double sau_tot = 0; // tổng độ sâu chồng của thế gls trả về, mm
    int so_lui = 0;     // số lần liền nhau được quay về thế ít chồng nhất để thử lại

    // Gỡ chồng ở chiều dài L hiện tại. Trả 0 nếu hết chồng, ngược lại trả tổng chồng nhỏ nhất đã gặp; S là thế ứng với giá trị đó.
    // cho_max: số lượt liền nhau không giảm được 2% thì thôi. p_toan_cuc: xác suất một lần dời quét cả sơ đồ.
    // Trả 0 chưa phải là hợp lệ: chồng dưới NG bị bỏ qua, phải qua nen() rồi kiểm lại.
    double gls(int cho_max, TheXep &S, double p_toan_cuc = 0.0) {
        double tot = 1e300, moc = 1e300;
        int cho = 0, lui = 0;
        vector<int> ds;
        tinh_chong();
        while (true) {
            if (tong_tho < tot * 0.98) {
                cho = 0;
                tot = tong_tho;
                sau_tot = tong_sau;
                luu(S);
            } else
                cho++;
            if (tong_tho <= 0)
                return 0;
            if (dh.het())
                return tot;
            // Hết kiên nhẫn: quay về thế ít chồng nhất, giữ trọng số rồi thử lại, tối đa so_lui lần liền nhau không khá hơn.
            if (cho > cho_max) {
                if (tot >= moc * 0.98)
                    lui++;
                else
                    lui = moc > 1e299 ? 1 : 0;
                if (so_lui == 0 || lui >= so_lui)
                    return tot;
                moc = tot;
                for (int i = 0; i < N; i++) {
                    px[i] = (float)S.x[i];
                    py[i] = (float)S.y[i];
                }
                rot = S.r;
                tinh_chong();
                cho = 0;
            }
            cap_nhat_trong_so();
            // ds: các miếng còn chồng, theo thứ tự ngẫu nhiên.
            ds.clear();
            for (int i = 0; i < N; i++) {
                const float *o = &ov[(size_t)i * N];
                float m = 0;
                for (int j = 0; j < N; j++)
                    m = std::max(m, o[j]);
                if (m > 0)
                    ds.push_back(i);
            }
            for (size_t k = ds.size(); k > 1; k--)
                std::swap(ds[k - 1], ds[rng.n((int)k)]);
            for (int i : ds) {
                chuyen(i, rng.u() < p_toan_cuc);
                if (dh.het())
                    break;
            }
            dem_quet++;
            tinh_chong(false);
        }
    }

    // Phần nén: dịch đồng thời mọi miếng bằng quy hoạch tuyến tính.
    QHTT lp;
    double nn[1];

    // Vùng đặt được quanh q không lồi, nên lấy một vùng lồi nằm trong nó, viết thành các nửa mặt phẳng n.p >= c (ra).
    // r: bán kính cần xét, mm. sau: độ sâu có dấu tại q. Nửa mặt phẳng đầu dựa vào điểm biên gần q nhất;
    // sau đó mỗi cạnh còn thò vào vùng thì thêm một nửa mặt phẳng để loại nó ra.
    static void vung_tu_do(const vector<Canh> &E, double qx, double qy, double r, vector<std::array<double, 3>> &ra, double &sau) {
        ra.clear();
        double best = 1e300, s = 0;
        int ib = -1;
        static thread_local vector<double> d2;
        d2.resize(E.size());
        double vx = 0, vy = 0;
        for (size_t k = 0; k < E.size(); k++) {
            const Canh &e = E[k];
            double dx = e.bx - e.ax, dy = e.by - e.ay, l2 = dx * dx + dy * dy;
            double t = ((qx - e.ax) * dx + (qy - e.ay) * dy) / l2;
            t = t < 0 ? 0 : t > 1 ? 1 : t;
            double ux = e.ax + t * dx - qx, uy = e.ay + t * dy - qy;
            d2[k] = ux * ux + uy * uy;
            double h = (qx - e.ax) * e.nx + (qy - e.ay) * e.ny;
            const double du = d2[k] < best * 1.01 + 1 ? 1e-9 + 1e-4 * sqrt(best) : 0;
            if (d2[k] < best - du || (d2[k] < best + du && fabs(h) > fabs(s))) {
                s = h;
                ib = (int)k;
                vx = e.ax + t * dx;
                vy = e.ay + t * dy;
            }
            best = std::min(best, d2[k]);
        }
        bool trong = s < 0;
        double d = sqrt(best);
        sau = trong ? d : -d;
        const Canh &e0 = E[ib];
        // (cx, cy): điểm neo, chắc chắn nằm trong vùng đặt được.
        double cx = qx, cy = qy;
        auto them = [&](double nx, double ny, double c) { ra.push_back({nx, ny, c}); };
        if (trong || d < 1e-3) {
            them(e0.nx, e0.ny, e0.nx * e0.ax + e0.ny * e0.ay);
            if (trong) {
                cx = vx + e0.nx * 1e-6;
                cy = vy + e0.ny * 1e-6;
            }
        } else {
            double nx = (qx - vx) / d, ny = (qy - vy) / d;
            them(nx, ny, nx * vx + ny * vy);
        }
        // Xét các cạnh khác, gần trước.
        double R = r + (trong ? d : 0);
        static thread_local vector<std::pair<double, int>> tt;
        tt.clear();
        for (size_t k = 0; k < E.size(); k++)
            if ((int)k != ib && d2[k] < R * R)
                tt.push_back({d2[k], (int)k});
        std::sort(tt.begin(), tt.end());
        for (auto &pr : tt) {
            const Canh &e = E[pr.second];
            double t0 = 0, t1 = 1, dx = e.bx - e.ax, dy = e.by - e.ay;
            bool con = true;
            // Cắt cạnh bằng các nửa mặt phẳng đã có, giữ phần có a + t * b > 0. Không còn gì thì cạnh này đã bị loại rồi.
            for (auto &h : ra) {
                double a = h[0] * e.ax + h[1] * e.ay - h[2] - 1e-6, b = h[0] * dx + h[1] * dy;
                if (fabs(b) < 1e-12) {
                    if (a <= 0) {
                        con = false;
                        break;
                    }
                    continue;
                }
                double t = -a / b;
                if (b > 0)
                    t0 = std::max(t0, t);
                else
                    t1 = std::min(t1, t);
                if (t1 <= t0) {
                    con = false;
                    break;
                }
            }
            if (!con)
                continue;
            double h = (cx - e.ax) * e.nx + (cy - e.ay) * e.ny;
            if (h >= -1e-7)
                them(e.nx, e.ny, e.nx * e.ax + e.ny * e.ay);
            else {
                // Cạnh quay lưng về phía điểm neo: tách bằng điểm gần nhất của phần còn lại.
                double l2 = dx * dx + dy * dy, t = ((cx - e.ax) * dx + (cy - e.ay) * dy) / l2;
                t = std::min(std::max(t, t0), t1);
                double wx = e.ax + t * dx, wy = e.ay + t * dy, l = hypot(cx - wx, cy - wy);
                if (l < 1e-9)
                    them(e.nx, e.ny, e.nx * e.ax + e.ny * e.ay);
                else {
                    double nx = (cx - wx) / l, ny = (cy - wy) / l;
                    them(nx, ny, nx * wx + ny * wy);
                }
            }
        }
    }

    // Độ sâu lớn nhất của thế xếp, tính bằng số thực kép: giữa các cặp miếng, với mép trái và hai mép khổ.
    // Lớn hơn -bien_lp nghĩa là có chỗ chưa đủ khe. tong: nhận tổng độ sâu chồng, mm.
    double do_sau_max(const TheXep &S, double *tong = nullptr) {
        double mx = -1e9, tg = 0;
        for (int i = 0; i < N; i++) {
            const Loai &a = K.L[M[i].loai];
            mx = std::max(
                {mx, a.w2 - S.x[i] - 1e-9 - ts.bien_lp, a.h2 - S.y[i] - 1e-9 - ts.bien_lp - ts.ngoai, S.y[i] + a.h2 - W - 1e-9 - ts.bien_lp - ts.ngoai});
            for (int j = i + 1; j < N; j++) {
                const Loai &b = K.L[M[j].loai];
                if (fabs(S.x[i] - S.x[j]) > a.w2 + b.w2 || fabs(S.y[i] - S.y[j]) > a.h2 + b.h2)
                    continue;
                int sg;
                const Cap *c = cap(i, S.r[i], j, S.r[j], sg);
                double qx = sg * (S.x[i] - S.x[j]), qy = sg * (S.y[i] - S.y[j]);
                double d = sau_chinh_xac(*c, qx, qy);
                if (d > 0)
                    tg += d;
                mx = std::max(mx, d);
            }
        }
        if (tong)
            *tong = tg;
        return mx;
    }

    // Độ sâu có dấu tại q bằng số thực kép. Chỉ đo các cạnh trong danh sách của ô chứa q.
    double sau_chinh_xac(const Cap &c, double qx, double qy) {
        double u = (qx - c.x0) * K.ig, v = (qy - c.y0) * K.ig;
        if (!(u >= 0 && v >= 0) || u >= c.nx || v >= c.ny)
            return -1e9;
        size_t o = (size_t)((int)v) * c.nx + (int)u;
        double best = 1e300, s = 0;
        if (!c.cnt[o])
            return -1e9;
        for (uint32_t p = c.off[o]; p < c.off[o] + c.cnt[o]; p++) {
            const Canh &e = c.E[c.lst[p]];
            double dx = e.bx - e.ax, dy = e.by - e.ay, l2 = dx * dx + dy * dy;
            double t = ((qx - e.ax) * dx + (qy - e.ay) * dy) / l2;
            t = t < 0 ? 0 : t > 1 ? 1 : t;
            double ux = e.ax + t * dx - qx, uy = e.ay + t * dy - qy, d2 = ux * ux + uy * uy, h = (qx - e.ax) * e.nx + (qy - e.ay) * e.ny;
            const double du = best < 1e299 ? 1e-9 + 1e-4 * sqrt(best) : 0;
            if (d2 < best - du || (d2 < best + du && fabs(h) > fabs(s)))
                s = h;
            best = std::min(best, d2);
        }
        return s < 0 ? sqrt(best) : -sqrt(best);
    }

    vector<uint8_t> nhom; // 0 tự do, 1 đứng yên (khối trái), 2 đi cùng mép phải; rỗng là tất cả tự do

    // Một bước nén: dịch đồng thời các miếng tự do, mỗi trục tối đa r mm, để giảm chiều dài; mỗi mm chồng bị phạt `phat`.
    // Ẩn: dx, dy của từng miếng tự do, ẩn cuối là độ dời của mép phải. Trả về bộ giải có hội tụ hay không.
    bool buoc_lp(TheXep &S, double r, double phat) {
        DO(7);
        static thread_local vector<int> tt, vx, vy;
        tt.clear();
        vx.assign(N, -1);
        vy.assign(N, -1);
        for (int i = 0; i < N; i++)
            if (nhom.empty() || !nhom[i])
                tt.push_back(i);
        // Xếp ẩn theo x của miếng để ma trận hẹp.
        std::sort(tt.begin(), tt.end(), [&](int a, int b) { return S.x[a] < S.x[b]; });
        int T = (int)tt.size(), n = 2 * T + 1;
        bool co_phai = false;
        for (int k = 0; k < T; k++) {
            vx[tt[k]] = 2 * k;
            vy[tt[k]] = 2 * k + 1;
        }
        if (!nhom.empty())
            for (int i = 0; i < N; i++)
                if (nhom[i] == 2) {
                    vx[i] = n - 1;
                    co_phai = true;
                }
        lp.n = n;
        lp.H.clear();
        lp.c.assign(n, 0);
        lp.lo.assign(n, -r);
        lp.hi.assign(n, r);
        double Lgoc = 0;
        for (int i = 0; i < N; i++)
            Lgoc = std::max(Lgoc, S.x[i] + hwD(i));
        lp.c[n - 1] = 1;
        lp.lo[n - 1] = co_phai ? -r : -2 * r;
        lp.hi[n - 1] = co_phai ? r : 2 * r + 50;
        const double B = ts.bien_lp;
        static thread_local vector<std::array<double, 3>> vg;
        for (int i = 0; i < N; i++) {
            double w = hwD(i), h = hhD(i);
            if (vy[i] >= 0) {
                int X = vx[i], Y = vy[i];
                lp.lo[X] = std::max(-r, w - S.x[i]);
                if (lp.lo[X] > r - 1e-3)
                    lp.hi[X] = lp.lo[X] + r;
                double a = h - S.y[i] - ts.ngoai, b = W - h - S.y[i] + ts.ngoai;
                // Miếng cao đúng bằng khổ: ghim y.
                if (b - a < 1e-6) {
                    a = b = (a + b) / 2;
                    a -= 1e-9;
                    b += 1e-9;
                }
                lp.lo[Y] = std::min(std::max(-r, a), b);
                lp.hi[Y] = std::max(std::min(r, b), a);
                if (lp.hi[Y] - lp.lo[Y] < 1e-9) {
                    lp.lo[Y] = a;
                    lp.hi[Y] = b;
                }
            }
            // Miếng gần mép phải: mép phải không được lấn vào miếng.
            if (vx[i] != n - 1 && S.x[i] + w > Lgoc - 4 * r - 1) {
                QHTT::Hang H;
                H.m = 0;
                if (vx[i] >= 0) {
                    H.v[0] = vx[i];
                    H.a[0] = -1;
                    H.m = 1;
                }
                H.v[H.m] = n - 1;
                H.a[H.m++] = 1;
                H.b = S.x[i] + w - Lgoc;
                H.w = -1;
                lp.H.push_back(H);
            }
            for (int j = i + 1; j < N; j++) {
                // Hai miếng cùng một khối cứng: vị trí tương đối không đổi, không cần ràng buộc.
                if (vx[i] == vx[j] && vy[i] < 0 && vy[j] < 0)
                    continue;
                // Hai miếng cùng dịch tối đa r mỗi trục thì lệch nhau không quá 2 * căn(2) * r.
                double R = 2.8285 * r;
                if (fabs(S.x[i] - S.x[j]) > w + hwD(j) + 2 * r || fabs(S.y[i] - S.y[j]) > h + hhD(j) + 2 * r)
                    continue;
                int sg;
                const Cap *c = cap(i, S.r[i], j, S.r[j], sg);
                double qx = sg * (S.x[i] - S.x[j]), qy = sg * (S.y[i] - S.y[j]), sau;
                vung_tu_do(c->E, qx, qy, R, vg, sau);
                dh.viec += c->E.size() * 6.0;
                if (sau < -R)
                    continue;
                for (auto &hf : vg) {
                    // n.(q + sg * (d_i - d_j)) >= c + B, được vi phạm với mức phạt `phat`.
                    QHTT::Hang H;
                    H.m = 0;
                    double nx = hf[0] * sg, ny = hf[1] * sg;
                    auto them = [&](int v, double a) {
                        if (v >= 0) {
                            H.v[H.m] = v;
                            H.a[H.m++] = a;
                        }
                    };
                    them(vx[i], nx);
                    them(vy[i], ny);
                    them(vx[j], -nx);
                    them(vy[j], -ny);
                    H.b = hf[2] + B - (hf[0] * qx + hf[1] * qy);
                    H.w = phat;
                    if (H.b < -R * 1.0001)
                        continue;
                    lp.H.push_back(H);
                }
            }
        }
        lp.viec = 0;
        bool ok;
        {
            DO(5);
            ok = lp.giai();
        }
        dh.viec += lp.viec;
        // Cộng nghiệm, rồi kẹp về trong khổ vải và mép trái.
        for (int i = 0; i < N; i++) {
            if (vx[i] >= 0)
                S.x[i] += lp.x[vx[i]];
            if (vy[i] >= 0) {
                S.y[i] += lp.x[vy[i]];
                S.x[i] = std::max(S.x[i], hwD(i));
                S.y[i] = std::max(hhD(i) - ts.ngoai, std::min(S.y[i], W - hhD(i) + ts.ngoai));
            }
        }
        return ok;
    }

    // Chia nhóm để nén cục bộ: miếng không đổi so với thế goc (hoặc chỉ dời theo mép phải) thì giữ cứng.
    // Chép lại tọa độ kép của goc cho chúng, vì tọa độ float đi qua gls đã bị làm tròn. goc phải hợp lệ. Dùng xong phải gọi nhom.clear().
    void chia_nhom(const TheXep &goc, TheXep &C) {
        nhom.assign(N, 0);
        double d = goc.L - C.L;
        int tu = 0;
        for (int i = 0; i < N; i++) {
            if (goc.r[i] != C.r[i] || fabs(C.y[i] - goc.y[i]) > 3e-3) {
                tu++;
                continue;
            }
            if (fabs(C.x[i] - goc.x[i]) < 3e-3) {
                nhom[i] = 1;
                C.x[i] = goc.x[i];
                C.y[i] = goc.y[i];
            } else if (fabs(C.x[i] - goc.x[i] + d) < 3e-3) {
                nhom[i] = 2;
                C.x[i] = goc.x[i] - d;
                C.y[i] = goc.y[i];
            } else
                tu++;
        }
        // Miếng cứng ở gần miếng tự do, hoặc nằm sát khối cứng kia, thì cũng thả tự do.
        static thread_local vector<uint8_t> n0;
        n0 = nhom;
        const double R = 250;
        for (int i = 0; i < N; i++)
            if (n0[i])
                for (int j = 0; j < N; j++) {
                    bool gan = fabs(C.x[i] - C.x[j]) < hwD(i) + hwD(j) + R && fabs(C.y[i] - C.y[j]) < hhD(i) + hhD(j) + R;
                    if (gan && (!n0[j] || (n0[j] != n0[i] && fabs(C.x[i] - C.x[j]) < hwD(i) + hwD(j) + 20))) {
                        nhom[i] = 0;
                        tu++;
                        break;
                    }
                }
        // Phần lớn đã tự do thì chia nhóm không còn lợi: nén cả sơ đồ.
        if (tu > 0.7 * N)
            nhom.clear();
    }

    double hwD(int i) const { return K.L[M[i].loai].w2; } // nửa rộng hộp bao, mm

    double hhD(int i) const { return K.L[M[i].loai].h2; } // nửa cao hộp bao, mm

    // Chiều dài thật của thế S: mép phải xa nhất, mm.
    double dai(const TheXep &S) const {
        double m = 0;
        for (int i = 0; i < N; i++)
            m = std::max(m, S.x[i] + hwD(i));
        return m;
    }

    int so_lp = 0; // số bước nén đã làm, để đo

    // Chế độ khít: khe 2e-7 mm và cho lố mép 7,5e-7 mm, để các miếng có tổng chiều cao đúng bằng khổ vải vẫn xếp được.
    void dat_khit(bool k) {
        ts.bien_lp = k ? 2e-7 : 2e-4;
        ts.ngoai = k ? 7.5e-7 : 0;
        lp.ds_mu = k ? 1e-10 : 1e-7;
        lp.ds_rp = k ? 1e-8 : 1e-7;
    }

    // Gỡ nốt chồng rồi nén chiều dài bằng nhiều bước buoc_lp. r0: tầm dịch của bước đầu, mm; con_chong: thế đưa vào còn chồng.
    // Trả true nếu S thành thế hợp lệ, S.L là chiều dài thật. Trả false thì S vẫn bị đổi, nên nơi gọi phải đưa bản sao vào.
    bool nen(TheXep &S, double r0, int max_buoc, bool con_chong) {
        TheXep T = S, tot;
        bool co = false;
        double Lt = 1e300;
        double r = r0;
        int that_bai = 0;
        double chong_cu = 1e300;
        for (int b = 0; b < max_buoc && !dh.het(); b++) {
            TheXep U = T;
            buoc_lp(U, r, con_chong && !co ? 30.0 : 200.0);
            so_lp++;
            double tg, mx = do_sau_max(U, &tg);
            double Lu = dai(U);
            U.L = Lu;
            // Hợp lệ: giữ bản ngắn nhất. Ngắn thêm chẳng bao nhiêu thì thu nhỏ tầm dịch.
            if (mx <= -ts.bien_lp * 0.2) {
                bool hon = Lu < Lt - 1e-9;
                double gi = Lt - Lu;
                if (hon) {
                    tot = U;
                    Lt = Lu;
                }
                co = true;
                T = tot;
                if (gi < 0.02) {
                    if (r <= 2.0)
                        break;
                    r *= 0.3;
                } else if (gi < 0.3 && r > 4)
                    r *= 0.5;
            } else if (!co) {
                // Chưa hợp lệ lần nào: tiếp tục gỡ. Hai lần chồng không giảm được 30% thì bỏ.
                if (tg > chong_cu * 0.7 && ++that_bai >= 2)
                    break;
                chong_cu = std::min(chong_cu, tg);
                T = U;
                r = std::max(r * 0.6, 1.0);
            } else {
                r *= 0.3;
                T = tot;
                if (r < 0.5)
                    break;
            }
        }
        if (co) {
            S = tot;
            S.L = Lt;
        } else
            S = T;
        return co;
    }
};
