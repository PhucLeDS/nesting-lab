// Hình học của bộ giải thứ hai. File này làm ba việc:
//   1. Làm sạch đa giác rập: bỏ đỉnh thừa, đưa về ngược chiều kim đồng hồ, gỡ chỗ viền tự cắt.
//   2. Dựng vùng cấm (NFP) của từng cặp chi tiết: đặt gốc của B vào trong vùng này thì A và B chồng nhau.
//   3. Dựng trường độ sâu trên lưới, để hỏi "chồng sâu bao nhiêu, đẩy về hướng nào" mà không phải duyệt cả biên vùng cấm.
// Đơn vị dài là mm. Gốc của mỗi chi tiết là tâm hộp bao, nên xoay 180 độ chỉ là đổi dấu tọa độ.

#define _USE_MATH_DEFINES
#pragma once
#include <immintrin.h>
#include <algorithm>
#include <atomic>
#include <cfloat>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
using std::vector;

// Điểm hoặc vectơ trên mặt phẳng, mm.
struct P2 {
    double x, y;
};

// Làm sạch đa giác: bỏ đỉnh trùng, đỉnh thẳng hàng, đoạn đi ra rồi quay lại đúng đường cũ; trả về ngược chiều kim đồng hồ.
// Các hàm sau chia cho độ dài cạnh và dựa vào chiều quay, nên phải chạy hàm này trước.
inline vector<P2> chuan_hoa(vector<P2> v) {
    bool doi = true;
    while (doi && v.size() >= 3) {
        doi = false;
        vector<P2> u;
        int n = (int)v.size();
        for (int i = 0; i < n; i++) {
            const P2 &c = v[i];
            const P2 a = u.empty() ? v[n - 1] : u.back();
            if (hypot(c.x - a.x, c.y - a.y) < 1e-7) {
                doi = true;
                continue;
            }
            u.push_back(c);
        }
        v.swap(u);
        n = (int)v.size();
        if (n < 3)
            break;
        for (int i = 0; i < n; i++) {
            P2 a = v[(i + n - 1) % n], b = v[i], c = v[(i + 1) % n];
            double ux = b.x - a.x, uy = b.y - a.y, wx = c.x - b.x, wy = c.y - b.y;
            // Tích có hướng gần 0: ba đỉnh thẳng hàng, hoặc cạnh quay ngược lại chính nó.
            double cr = ux * wy - uy * wx, l1 = hypot(ux, uy), l2 = hypot(wx, wy);
            if (fabs(cr) <= 1e-9 * std::max(l1, l2) || fabs(cr) <= 1e-12 * l1 * l2) {
                v.erase(v.begin() + i);
                doi = true;
                break;
            }
        }
    }
    // Hai lần diện tích có dấu; âm là viền đang theo chiều kim đồng hồ.
    double s = 0;
    int n = (int)v.size();
    for (int i = 0; i < n; i++) {
        P2 a = v[i], b = v[(i + 1) % n];
        s += a.x * b.y - b.x * a.y;
    }
    if (s < 0)
        std::reverse(v.begin(), v.end());
    return v;
}

// Diện tích đa giác, mm2.
inline double dien_tich(const vector<P2> &v) {
    double s = 0;
    int n = (int)v.size();
    for (int i = 0; i < n; i++) {
        P2 a = v[i], b = v[(i + 1) % n];
        s += a.x * b.y - b.x * a.y;
    }
    return fabs(s) / 2;
}

// Gỡ viền tự cắt (khía hoặc đỉnh bị lộn): tách viền thành hai vòng tại giao điểm, hai vòng ngược chiều thì đảo vòng nhỏ.
// Lý do: vùng cấm tính bằng số vòng quấn. Hai vòng ngược dấu sẽ triệt tiêu nhau và làm mất một phần vùng cấm.
// Chỉ dùng cho hình học bên trong; kết quả ghi ra vẫn theo đỉnh gốc của đề.
inline vector<P2> go_nut(const vector<P2> &v0) {
    vector<P2> v = v0;
    auto cr = [](P2 o, P2 p, P2 q) { return (p.x - o.x) * (q.y - o.y) - (p.y - o.y) * (q.x - o.x); };
    auto dt = [](const vector<P2> &p) {
        double s = 0;
        int n = (int)p.size();
        for (int i = 0; i < n; i++)
            s += p[i].x * p[(i + 1) % n].y - p[(i + 1) % n].x * p[i].y;
        return s / 2;
    };
    for (int lan = 0; lan < 100; lan++) {
        int n = (int)v.size();
        bool doi = false;
        for (int i = 0; i < n && !doi; i++)
            for (int j = i + 2; j < n && !doi; j++) {
                if (i == 0 && j == n - 1)
                    continue;
                P2 a = v[i], b = v[i + 1], c = v[j], d = v[(j + 1) % n];
                // Hộp bao hai cạnh không chạm nhau thì chắc chắn không cắt.
                if (std::max(a.x, b.x) < std::min(c.x, d.x) || std::max(c.x, d.x) < std::min(a.x, b.x) || std::max(a.y, b.y) < std::min(c.y, d.y) ||
                    std::max(c.y, d.y) < std::min(a.y, b.y))
                    continue;
                double d1 = cr(a, b, c), d2 = cr(a, b, d), d3 = cr(c, d, a), d4 = cr(c, d, b);
                if (d1 * d2 > 0 || d3 * d4 > 0 || fabs(d3 - d4) < 1e-12)
                    continue;
                double t = d3 / (d3 - d4);
                P2 X = {a.x + t * (b.x - a.x), a.y + t * (b.y - a.y)};
                // Hai vòng cùng đi qua giao điểm X.
                vector<P2> u{X}, w{X};
                for (int k = i + 1; k <= j; k++)
                    u.push_back(v[k]);
                for (int k = j + 1; k < n; k++)
                    w.push_back(v[k]);
                for (int k = 0; k <= i; k++)
                    w.push_back(v[k]);
                double su = dt(u), sw = dt(w);
                // Cùng chiều thì không triệt tiêu nhau, để nguyên. Vòng gần như không có diện tích thì bỏ qua.
                if (su * sw >= 0 || std::min(fabs(su), fabs(sw)) < 1e-9)
                    continue;
                if (fabs(su) < fabs(sw))
                    std::reverse(u.begin() + 1, u.end());
                else
                    std::reverse(w.begin() + 1, w.end());
                v = u;
                v.insert(v.end(), w.begin(), w.end());
                doi = true;
            }
        if (!doi)
            break;
    }
    // Số đỉnh không đổi nghĩa là không có nút: trả lại đúng đa giác gốc.
    return v.size() == v0.size() ? v0 : chuan_hoa(v);
}

// Một cạnh của biên vùng cấm, từ (ax, ay) tới (bx, by), mm. (nx, ny) là pháp tuyến đơn vị hướng ra vùng đặt được.
struct Canh {
    double ax, ay, bx, by, nx, ny;
};

// Tích chập của hai đa giác ngược chiều kim đồng hồ: một tập đoạn thẳng có hướng.
// Số vòng quấn của tập này quanh một điểm khác 0 đúng khi điểm đó nằm trong tổng Minkowski.
// Dùng cách này vì nó nhận thẳng đa giác lõm, không phải chia thành mảnh lồi.
struct TichChap {
    vector<float> dummy;
    vector<double> x0, y0, x1, y1;

    void them(double ax, double ay, double bx, double by) {
        x0.push_back(ax);
        y0.push_back(ay);
        x1.push_back(bx);
        y1.push_back(by);
    }

    // Hướng g có nằm trên cung quay ngược chiều kim đồng hồ từ lo tới hi không. mo_duoi: lấy (lo, hi]; ngược lại lấy [lo, hi).
    // Hai lượt trong dung() dùng hai kiểu đầu mút khác nhau, để khi hai cạnh song song thì mỗi cạnh chỉ vào tích chập một lần.
    static bool trong_cung(double lo, double hi, double g, bool mo_duoi) {
        if (mo_duoi)
            return lo < hi ? (g > lo && g <= hi) : (g > lo || g <= hi);
        return lo < hi ? (g >= lo && g < hi) : (g >= lo || g < hi);
    }

    // Góc hướng của từng cạnh, trong (-pi, pi].
    static vector<double> huong(const vector<P2> &A) {
        int n = (int)A.size();
        vector<double> d(n);
        for (int i = 0; i < n; i++) {
            const P2 &a = A[i], &b = A[(i + 1) % n];
            d[i] = atan2(b.y - a.y, b.x - a.x);
            if (d[i] <= -M_PI)
                d[i] = M_PI;
        }
        return d;
    }

    // Tại mỗi đỉnh của A, thêm các cạnh của C có hướng nằm trong góc quay ở đỉnh đó. Đỉnh lõm thì thêm theo chiều ngược lại.
    void mot_phia(const vector<P2> &A, const vector<double> &da, const vector<P2> &C, const vector<double> &dc, bool mo_duoi) {
        int n = (int)A.size(), m = (int)C.size();
        for (int i = 0; i < n; i++) {
            double a = da[(i + n - 1) % n], b = da[i], df = b - a;
            if (df < 0)
                df += 2 * M_PI;
            if (df == 0)
                continue;
            bool loi = df < M_PI;
            double lo = loi ? a : b, hi = loi ? b : a;
            for (int j = 0; j < m; j++) {
                if (!trong_cung(lo, hi, dc[j], mo_duoi))
                    continue;
                const P2 &p = C[j], &q = C[(j + 1) % m];
                if (loi)
                    them(A[i].x + p.x, A[i].y + p.y, A[i].x + q.x, A[i].y + q.y);
                else
                    them(A[i].x + q.x, A[i].y + q.y, A[i].x + p.x, A[i].y + p.y);
            }
        }
    }

    void dung(const vector<P2> &A, const vector<P2> &C) {
        x0.clear();
        y0.clear();
        x1.clear();
        y1.clear();
        vector<double> da = huong(A), dc = huong(C);
        mot_phia(A, da, C, dc, true);
        mot_phia(C, dc, A, da, false);
    }

    // Số vòng quấn của cả tập đoạn quanh điểm (px, py).
    int vong(double px, double py) const {
        int k = (int)x0.size(), wn = 0;
        const double *X0 = x0.data(), *Y0 = y0.data(), *X1 = x1.data(), *Y1 = y1.data();
        for (int i = 0; i < k; i++) {
            double cr = (X1[i] - X0[i]) * (py - Y0[i]) - (px - X0[i]) * (Y1[i] - Y0[i]);
            int up = (Y0[i] <= py) & (Y1[i] > py) & (cr > 0), dn = (Y0[i] > py) & (Y1[i] <= py) & (cr < 0);
            wn += up - dn;
        }
        return wn;
    }
};

// Biên của tổng Minkowski A (+) C, trả ra dạng tập cạnh rời có pháp tuyến hướng ra ngoài. Lỗ bên trong cũng có mặt trong tập này.
// Cách làm: cắt mỗi đoạn tích chập tại mọi giao điểm rồi hỏi số vòng quấn ở sát hai bên. Đúng một bên bằng 0 thì đoạn đó thuộc biên.
inline void bien_minkowski(const vector<P2> &A, const vector<P2> &C, vector<Canh> &ra) {
    static thread_local TichChap T;
    T.dung(A, C);
    int k = (int)T.x0.size();
    ra.clear();
    const double EPS = 1e-5; // lệch sang hai bên bấy nhiêu mm khi hỏi số vòng quấn
    // ts: vị trí các điểm cắt trên đoạn đang xét. bx, by: hộp bao từng đoạn, để loại nhanh cặp không chạm nhau.
    static thread_local vector<double> ts, bx0, bx1, by0, by1;
    bx0.resize(k);
    bx1.resize(k);
    by0.resize(k);
    by1.resize(k);
    for (int i = 0; i < k; i++) {
        bx0[i] = std::min(T.x0[i], T.x1[i]) - 1e-7;
        bx1[i] = std::max(T.x0[i], T.x1[i]) + 1e-7;
        by0[i] = std::min(T.y0[i], T.y1[i]) - 1e-7;
        by1[i] = std::max(T.y0[i], T.y1[i]) + 1e-7;
    }
    static thread_local vector<uint8_t> cham;
    cham.resize(k);
    for (int i = 0; i < k; i++) {
        double ax = T.x0[i], ay = T.y0[i], dx = T.x1[i] - ax, dy = T.y1[i] - ay, len = hypot(dx, dy);
        if (len < 1e-9)
            continue;
        dx /= len;
        dy /= len;
        ts.clear();
        ts.push_back(0);
        ts.push_back(len);
        double X0 = bx0[i], X1 = bx1[i], Y0 = by0[i], Y1 = by1[i];
        const double *pb0 = bx0.data(), *pb1 = bx1.data(), *pc0 = by0.data(), *pc1 = by1.data();
        uint8_t *ch = cham.data();
        for (int j = 0; j < k; j++)
            ch[j] = (pb0[j] <= X1) & (pb1[j] >= X0) & (pc0[j] <= Y1) & (pc1[j] >= Y0);
        for (int j = 0; j < k; j++) {
            if (!ch[j] || j == i)
                continue;
            double ux = T.x0[j] - ax, uy = T.y0[j] - ay, vx = T.x1[j] - ax, vy = T.y1[j] - ay;
            // h: khoảng cách có dấu từ hai đầu đoạn j tới đường thẳng của đoạn i. t: hình chiếu của hai đầu đó lên đoạn i.
            double h0 = dx * uy - dy * ux, h1 = dx * vy - dy * vx, t0 = dx * ux + dy * uy, t1 = dx * vx + dy * vy;
            if (fabs(h0) < 1e-7) {
                if (t0 > 0 && t0 < len)
                    ts.push_back(t0);
            }
            if (fabs(h1) < 1e-7) {
                if (t1 > 0 && t1 < len)
                    ts.push_back(t1);
            }
            if ((h0 > 0) != (h1 > 0) && fabs(h0 - h1) > 1e-12) {
                double t = t0 + (t1 - t0) * h0 / (h0 - h1);
                if (t > 0 && t < len)
                    ts.push_back(t);
            }
        }
        std::sort(ts.begin(), ts.end());
        // Đoạn biên đang gộp là [bd, cu], bd < 0 là chưa có. Gộp các khúc liền nhau để biên không bị vụn.
        double bd = -1, cu = 0;
        double nx = 0, ny = 0;
        auto day = [&]() {
            if (bd >= 0)
                ra.push_back({ax + dx * bd, ay + dy * bd, ax + dx * cu, ay + dy * cu, nx, ny});
            bd = -1;
        };
        double truoc = 0;
        for (size_t q = 1; q < ts.size(); q++) {
            double a = truoc, b = ts[q];
            if (b - a < 2e-6)
                continue;
            truoc = b;
            double m = (a + b) / 2, mx = ax + dx * m, my = ay + dy * m, e = std::min(EPS, (b - a) / 4);
            // wl, wr: số vòng quấn ở bên trái và bên phải khúc [a, b]. Bên phải gần như luôn là wl - 1, nhưng các cạnh trùng nhau
            // có thể lệch nhiều hơn nên vẫn phải tính.
            int wl = T.vong(mx - dy * e, my + dx * e);
            int wr = (wl > 1 && false) ? wl - 1 : T.vong(mx + dy * e, my - dx * e);
            bool L = wl != 0, R = wr != 0;
            if (L == R) {
                day();
                continue;
            }
            double ex = L ? dy : -dy, ey = L ? -dx : dx;
            if (bd >= 0 && ex == nx && ey == ny && fabs(a - cu) < 1e-5)
                cu = b;
            else {
                day();
                bd = a;
                cu = b;
                nx = ex;
                ny = ey;
            }
        }
        day();
    }
}

// Bản float của Canh để đo nhanh: gốc (ax, ay), hướng đơn vị (dx, dy), độ dài len, pháp tuyến (nx, ny). pad cho đủ 32 byte.
struct CanhF {
    float ax, ay, dx, dy, len, nx, ny, pad;
};

// Lưới thô của một cặp chi tiết: đúng phần mà vòng quét vị trí cần đọc. Tách khỏi Cap để vừa ít dòng bộ nhớ đệm.
struct Tho {
    float x0, y0;     // góc của lưới, mm
    int16_t st, ty;   // số ô từ hàng này sang hàng sau (có ít nhất 8 ô 0 đệm giữa hai hàng); số hàng
    const uint8_t *T; // bảng đầy đủ, cách xếp như Cap::T
    // Bản cắt gọn: h hàng x 16m ô, ô đầu là cột a0, hàng r0 của lưới. Bỏ viền toàn số 0 để phép cộng 16 bit đọc ít hơn.
    const uint8_t *D = nullptr;
    int16_t a0 = 0, r0 = 0, h = 0, m = 0;
};

// Vùng cấm và trường độ sâu của một cặp loại chi tiết. A ở góc 0, B ở góc 0 hoặc 180; mọi vị trí tính theo q = vị trí B - vị trí A.
// Lưới mịn (ô g) trả lời chính xác từ danh sách cạnh gần ô. Lưới thô (ô 2g) chỉ để xếp hạng vị trí khi quét.
struct Cap {
    Tho tho{};
    vector<Canh> E;       // biên vùng cấm, số thực kép
    vector<CanhF> F;      // cùng các cạnh đó, dạng float
    float x0 = 0, y0 = 0; // góc của lưới mịn, mm
    int nx = 0, ny = 0;   // số cột, số hàng của lưới mịn
    vector<int16_t> D;    // độ sâu tại tâm ô mịn, đơn vị 1/32 mm, chặn ở 1000 mm; chỉ dùng lúc dựng lưới thô
    // Cạnh gần của từng ô mịn: cnt cạnh, bắt đầu từ vị trí off trong lst. oc = off << 8 | cnt, gộp lại để chỉ đọc bộ nhớ một lần.
    vector<uint32_t> off;
    vector<uint8_t> cnt;
    vector<uint32_t> oc;
    vector<uint16_t> lst;
    float bx0, by0, bx1, by1; // hộp bao vùng cấm, mm
    // Lưới thô: tx cột, ty hàng, st là bước hàng. T gồm ty cặp int16 rồi tới các ô 1 byte, đơn vị 2 mm.
    // Cặp int16 của một hàng là khoảng cột [đầu, cuối) có ô khác 0.
    int tx = 0, ty = 0, st = 0;
    vector<uint8_t> T;
};

static const float DON_VI_D = 1.0f / 32; // một đơn vị của Cap::D, mm

// Bình phương khoảng cách từ (qx, qy) tới cạnh e. t trả về hình chiếu lên cạnh, chưa kẹp vào hai đầu.
inline float kc_canh(const CanhF &e, float qx, float qy, float &t) {
    float ux = qx - e.ax, uy = qy - e.ay;
    t = ux * e.dx + uy * e.dy;
    float tt = t < 0 ? 0 : (t > e.len ? e.len : t);
    float vx = ux - tt * e.dx, vy = uy - tt * e.dy;
    return vx * vx + vy * vy;
}

// Dựng lưới mịn và lưới thô của một cặp từ biên C.E; g là cạnh ô mịn, mm.
// Mỗi ô mịn giữ những cạnh có thể là cạnh gần nhất của một điểm bất kỳ trong ô, nên về sau chỉ phải đo vài cạnh thay vì cả biên.
inline void dung_truong(Cap &C, float g) {
    int k = (int)C.E.size();
    C.F.resize(k);
    double bx0 = 1e18, by0 = 1e18, bx1 = -1e18, by1 = -1e18;
    for (int i = 0; i < k; i++) {
        const Canh &e = C.E[i];
        double dx = e.bx - e.ax, dy = e.by - e.ay, l = hypot(dx, dy);
        C.F[i] = {(float)e.ax, (float)e.ay, (float)(dx / l), (float)(dy / l), (float)l, (float)e.nx, (float)e.ny, 0};
        bx0 = std::min({bx0, e.ax, e.bx});
        bx1 = std::max({bx1, e.ax, e.bx});
        by0 = std::min({by0, e.ay, e.by});
        by1 = std::max({by1, e.ay, e.by});
    }
    C.bx0 = bx0;
    C.by0 = by0;
    C.bx1 = bx1;
    C.by1 = by1;
    // Lưới phủ hộp bao vùng cấm, nới 1,5 ô mỗi phía.
    C.x0 = (float)(bx0 - 1.5 * g);
    C.y0 = (float)(by0 - 1.5 * g);
    C.nx = (int)std::ceil((bx1 - bx0) / g + 3);
    C.ny = (int)std::ceil((by1 - by0) / g + 3);
    int nx = C.nx, ny = C.ny;
    C.D.assign((size_t)nx * ny, 0);
    C.off.assign((size_t)nx * ny, 0);
    // Lọc cạnh theo khối 8x8 ô trước rồi mới tới từng ô: rẻ hơn là lọc cả biên cho mỗi ô.
    const int B = 8;
    // Đường chéo ô. Điểm trong ô cách tâm không quá nửa đường chéo, nên cạnh gần nó nhất cách tâm không quá dc + R2.
    const float R2 = g * 1.41421357f;
    C.cnt.assign((size_t)nx * ny, 0);
    C.lst.clear();
    C.lst.reserve((size_t)nx * ny * 3);
    // Các mảng song song cho AVX2, đệm tới bội của 8. Tên chữ hoa là cả biên, chữ thường là phần đã lọc cho khối đang xét.
    static thread_local vector<float> buf;
    int k8 = (k + 7) & ~7;
    buf.assign((size_t)k8 * 16 + 64, 0.f);
    float *p = buf.data();
    float *AX = p, *AY = p + k8, *DX = p + 2 * k8, *DY = p + 3 * k8, *LN = p + 4 * k8, *NX = p + 5 * k8, *NY = p + 6 * k8;
    float *ax = p + 7 * k8, *ay = p + 8 * k8, *ddx = p + 9 * k8, *ddy = p + 10 * k8, *ln = p + 11 * k8, *nnx = p + 12 * k8, *nny = p + 13 * k8,
          *e2 = p + 14 * k8, *hh = p + 15 * k8;
    for (int i = 0; i < k; i++) {
        const CanhF &e = C.F[i];
        AX[i] = e.ax;
        AY[i] = e.ay;
        DX[i] = e.dx;
        DY[i] = e.dy;
        LN[i] = e.len;
        NX[i] = e.nx;
        NY[i] = e.ny;
    }
    // Ô đệm đặt thật xa để không bao giờ được chọn.
    for (int i = k; i < k8; i++) {
        AX[i] = AY[i] = 1e7f;
    }
    static thread_local vector<int> gan;
    // Bình phương khoảng cách từ (qx, qy) tới m cạnh, ghi vào out; trả về giá trị nhỏ nhất.
    auto kc = [](const float *ax, const float *ay, const float *dx, const float *dy, const float *ln, int m, float qx, float qy, float *out) {
        __m256 X = _mm256_set1_ps(qx), Y = _mm256_set1_ps(qy), Z = _mm256_setzero_ps(), mn = _mm256_set1_ps(1e30f);
        for (int i = 0; i < m; i += 8) {
            __m256 ux = _mm256_sub_ps(X, _mm256_loadu_ps(ax + i)), uy = _mm256_sub_ps(Y, _mm256_loadu_ps(ay + i)), ex = _mm256_loadu_ps(dx + i),
                   ey = _mm256_loadu_ps(dy + i);
            __m256 t = _mm256_fmadd_ps(ux, ex, _mm256_mul_ps(uy, ey));
            t = _mm256_min_ps(_mm256_max_ps(t, Z), _mm256_loadu_ps(ln + i));
            __m256 vx = _mm256_fnmadd_ps(t, ex, ux), vy = _mm256_fnmadd_ps(t, ey, uy), d = _mm256_fmadd_ps(vx, vx, _mm256_mul_ps(vy, vy));
            _mm256_storeu_ps(out + i, d);
            mn = _mm256_min_ps(mn, d);
        }
        __m128 a = _mm_min_ps(_mm256_castps256_ps128(mn), _mm256_extractf128_ps(mn, 1));
        a = _mm_min_ps(a, _mm_movehl_ps(a, a));
        a = _mm_min_ss(a, _mm_shuffle_ps(a, a, 1));
        return _mm_cvtss_f32(a);
    };
    // Lấy chỉ số các phần tử có v <= ng, trả về số lượng.
    auto loc = [](const float *v, int m, float ng, int *ra) {
        int c = 0;
        __m256 T = _mm256_set1_ps(ng);
        for (int i = 0; i < m; i += 8) {
            unsigned b = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(v + i), T, _CMP_LE_OQ));
            while (b) {
                ra[c++] = i + (int)_tzcnt_u32(b);
                b &= b - 1;
            }
        }
        return c;
    };
    gan.resize(k8 + 8);
    static thread_local vector<int> chon;
    chon.resize(k8 + 8);
    for (int by = 0; by < ny; by += B)
        for (int bx = 0; bx < nx; bx += B) {
            int ex = std::min(nx, bx + B), ey = std::min(ny, by + B);
            float cx = C.x0 + g * 0.5f * (bx + ex), cy = C.y0 + g * 0.5f * (by + ey);
            float R = 0.5f * g * std::sqrt((float)((ex - bx) * (ex - bx) + (ey - by) * (ey - by)));
            float dm = std::sqrt(kc(AX, AY, DX, DY, LN, k, cx, cy, e2));
            float ng = dm + 2 * R + 0.01f;
            int m = loc(e2, k8, ng * ng, gan.data()), m8 = (m + 7) & ~7;
            // Khối cách biên quá xa: xét dấu tại tâm, nằm bên ngoài thì bỏ cả khối.
            if (dm > R + 2 * g) {
                float s = 0, n1 = dm * dm * 1.0001f + 1e-4f;
                for (int u = 0; u < m; u++)
                    if (e2[gan[u]] <= n1) {
                        int i = gan[u];
                        float h = (cx - AX[i]) * NX[i] + (cy - AY[i]) * NY[i];
                        if (std::fabs(h) > std::fabs(s))
                            s = h;
                    }
                if (s >= 0)
                    continue;
            }
            for (int u = 0; u < m; u++) {
                int i = gan[u];
                ax[u] = AX[i];
                ay[u] = AY[i];
                ddx[u] = DX[i];
                ddy[u] = DY[i];
                ln[u] = LN[i];
                nnx[u] = NX[i];
                nny[u] = NY[i];
            }
            for (int u = m; u < m8; u++) {
                ax[u] = ay[u] = 1e7f;
                ddx[u] = ddy[u] = ln[u] = nnx[u] = nny[u] = 0;
            }
            for (int iy = by; iy < ey; iy++)
                for (int ix = bx; ix < ex; ix++) {
                    float qx = C.x0 + g * (ix + 0.5f), qy = C.y0 + g * (iy + 0.5f);
                    float best = kc(ax, ay, ddx, ddy, ln, m, qx, qy, e2);
                    int q = loc(e2, m8, best * 1.0001f + 1e-4f, chon.data());
                    // Dấu lấy theo các cạnh gần nhất. Tại đỉnh có nhiều cạnh cách đều; cạnh có |tích vô hướng| lớn nhất cho dấu đúng.
                    float s = 0;
                    for (int z = 0; z < q; z++) {
                        int u = chon[z];
                        float h = (qx - ax[u]) * nnx[u] + (qy - ay[u]) * nny[u];
                        if (std::fabs(h) > std::fabs(s))
                            s = h;
                    }
                    float dc = std::sqrt(best);
                    bool trong = s < 0;
                    size_t o = (size_t)iy * nx + ix;
                    if (trong)
                        C.D[o] = (int16_t)std::min(32000.0f, dc / DON_VI_D);
                    else if (dc > 2 * g)
                        continue;
                    // Ô rất sâu thì chỉ giữ cạnh gần tâm nhất: danh sách đầy đủ sẽ dài mà ở đó không cần chính xác đến vậy.
                    if (!(trong && dc > 4 * g)) {
                        float n2 = dc + R2 + 0.01f;
                        q = loc(e2, m8, n2 * n2, chon.data());
                    }
                    C.off[o] = (uint32_t)C.lst.size();
                    q = std::min(q, 255);
                    C.cnt[o] = (uint8_t)q;
                    for (int z = 0; z < q; z++)
                        C.lst.push_back((uint16_t)gan[chon[z]]);
                }
        }
    (void)hh;
    C.lst.shrink_to_fit();
    // Lưới thô: mỗi ô là trung bình 2x2 ô mịn, đơn vị 2 mm, chặn ở 255. Ghi kèm khoảng cột khác 0 của từng hàng để vòng quét bỏ phần trống.
    C.tx = (nx + 1) / 2;
    C.ty = (ny + 1) / 2;
    const int st = C.st = C.tx + 8;
    C.T.assign((size_t)st * C.ty + 4 * (size_t)C.ty + 16, 0);
    uint8_t *TT = C.T.data() + 4 * (size_t)C.ty + 8;
    int16_t *TK = (int16_t *)C.T.data();
    for (int iy = 0; iy < C.ty; iy++) {
        int a = C.tx, b = 0;
        for (int ix = 0; ix < C.tx; ix++) {
            int s = 0;
            for (int v = 2 * iy; v < std::min(ny, 2 * iy + 2); v++)
                for (int u = 2 * ix; u < std::min(nx, 2 * ix + 2); u++)
                    s += C.D[(size_t)v * nx + u];
            int t = std::min(255, (int)(s * 0.25f * DON_VI_D * 0.5f + 0.5f));
            TT[(size_t)iy * st + ix] = (uint8_t)t;
            if (t) {
                a = std::min(a, ix);
                b = ix + 1;
            }
        }
        if (a > b)
            a = b = 0;
        TK[2 * iy] = (int16_t)a;
        TK[2 * iy + 1] = (int16_t)b;
    }
    C.D.clear();
    C.D.shrink_to_fit();
}

// Độ sâu có dấu tại q: dương là đang chồng, âm là còn cách. (nx, ny) là hướng đi ra vùng đặt được.
// Trả -1e9 khi q ở xa: lúc đó không cần biết cách bao nhiêu.
inline float hoi(const Cap &C, float ig, float qx, float qy, float &nx, float &ny) {
    float u = (qx - C.x0) * ig, v = (qy - C.y0) * ig;
    if (!(u >= 0 && v >= 0))
        return -1e9f;
    int ix = (int)u, iy = (int)v;
    if (ix >= C.nx || iy >= C.ny)
        return -1e9f;
    size_t o = (size_t)iy * C.nx + ix;
    uint32_t a = C.off[o], b = a + C.cnt[o];
    if (a == b)
        return -1e9f;
    const CanhF *F = C.F.data();
    // du: hai cạnh chung đỉnh cho hai khoảng cách hơi lệch nhau vì làm tròn, độ lệch tăng theo khoảng cách. Lệch dưới du coi như bằng nhau.
    float best = 1e30f, du = 0, s = 0, bnx = 0, bny = 0, bx = 0, by = 0;
    bool dinh = false;
    for (uint32_t p = a; p < b; p++) {
        const CanhF &e = F[C.lst[p]];
        float ux = qx - e.ax, uy = qy - e.ay, t = ux * e.dx + uy * e.dy;
        float tt = t < 0 ? 0 : (t > e.len ? e.len : t);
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
    // Điểm gần nhất là đỉnh: pháp tuyến theo hướng nối q với đỉnh. Quá sát đỉnh thì hướng nối không tin được, dùng pháp tuyến cạnh.
    if (dinh && d > 0.05f) {
        float k = (s < 0 ? -1.0f : 1.0f) / d;
        nx = bx * k;
        ny = by * k;
    } else {
        nx = bnx;
        ny = bny;
        if (dinh)
            return s < 0 ? d : -d;
        return -s;
    }
    return s < 0 ? d : -d;
}
