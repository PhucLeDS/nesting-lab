// Lập kế hoạch cắt: chọn tối đa bốn sơ đồ (số bộ từng cỡ, số lớp) cắt ra đúng bằng số lượng đặt.
// Giá ở đây ước từ diện tích, chưa xếp hình. Việc của file này là lọc ra vài chục kế hoạch đáng thử;
// main.cpp đo lại bằng sơ đồ thật rồi mới chọn. Đơn vị: chiều dài mm, thời gian giây.

#pragma once
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>

// Một sơ đồ trong kế hoạch. r: số bộ từng cỡ trong một lớp; n: số lớp vải.
struct SoDo {
    std::vector<int> r;
    int n;
};

// Các sơ đồ của một kế hoạch và giá ước: mm vải đã nhân phạt chia nhỏ.
struct KeHoach {
    std::vector<SoDo> sd;
    double gia = 1e300;
};

// Tìm n[j] và r[j][s] nguyên không âm sao cho tổng n[j] * r[j][s] = q[s] với mọi cỡ s, mỗi sơ đồ tối đa U bộ và dài tối đa Amax.
// Nếu không tìm được trong giờ cho phép thì cách chia tham chia_doi() vẫn cho ra một kế hoạch.
struct LapKeHoach {
    int S;                 // số cỡ
    std::vector<int> q;    // số lượng đặt từng cỡ
    std::vector<double> a; // chiều dài vải một bộ chiếm nếu lấp kín 100% khổ, mm
    int U;                 // số bộ tối đa trong một sơ đồ
    double Amax;           // tổng a tối đa của một sơ đồ, mm
    double cuoi = 25;      // mm hao phí mỗi lớp của mỗi sơ đồ, vì hai đầu không lấp kín được
    double han = 1.0;      // giây được dùng
    // Tập số lượng dạng bit: bit v bật nghĩa là số lượng v đạt được. B: số từ 64 bit của mỗi tập.
    typedef std::vector<uint64_t> Bit;
    int B;

    static double gio() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

    double t0 = 0;

    bool het() const { return gio() - t0 > han; }

    // r = r hợp (x dời lên d).
    void hoac(const Bit &x, int d, Bit &r) const {
        int t = d >> 6, b = d & 63;
        for (int i = B - 1; i >= t; i--)
            r[i] |= x[i - t] << b | (b && i > t ? x[i - t - 1] >> (64 - b) : 0);
    }

    // r = mọi giá trị x + k * n với k = 0..U: những số lượng đạt được khi thêm một sơ đồ n lớp.
    void them(const Bit &x, int n, int QM, Bit &r) const {
        r = x;
        for (int k = 1; k <= U && (long long)k * n <= QM; k++)
            hoac(x, k * n, r);
    }

    // Hai tập có phần tử chung không.
    static bool giao(const Bit &x, const Bit &y) {
        uint64_t t = 0;
        for (size_t i = 0; i < x.size(); i++)
            t |= x[i] & y[i];
        return t;
    }

    double Atong = 0;        // chiều dài vải của cả đơn nếu lấp kín 100%, mm
    std::vector<KeHoach> kq; // các kế hoạch rẻ nhất, giá tăng dần
    size_t giu = 24;         // số kế hoạch giữ lại

    // Thêm một kế hoạch, bỏ bản trùng.
    void nop(KeHoach &&k) {
        for (auto &o : kq)
            if (o.sd.size() == k.sd.size()) {
                bool g = true;
                for (size_t i = 0; i < k.sd.size() && g; i++)
                    g = o.sd[i].n == k.sd[i].n && o.sd[i].r == k.sd[i].r;
                if (g)
                    return;
            }
        kq.push_back(std::move(k));
        std::sort(kq.begin(), kq.end(), [](const KeHoach &x, const KeHoach &y) { return x.gia < y.gia; });
        if (kq.size() > giu)
            kq.pop_back();
    }

    // Phạt chia nhỏ: càng nhiều sơ đồ thì mỗi sơ đồ càng ít giờ tính nên xếp càng kém. Mô hình: phần kém giảm theo t^-p_tan.
    double b_tan = 0.005, p_tan = 0.5;

    // Giá = (vải ở 100% + hao phí hai đầu) nhân với phạt chia nhỏ.
    double gia(const std::vector<SoDo> &sd) const {
        double f = Atong, D = 0;
        for (auto &s : sd) {
            f += s.n * cuoi;
            double A = 0;
            for (int i = 0; i < S; i++)
                A += s.r[i] * a[i];
            D += pow(A * s.n / Atong, 1 / (1 + p_tan));
        }
        return f * (1 + b_tan * (pow(D, 1 + p_tan) - 1));
    }

    // Nút của quy hoạch động: đã chia xong vài cỡ. A, u: chiều dài và số bộ của từng sơ đồ; v: số bộ của cỡ vừa chia; truoc: nút cha.
    struct Nut {
        double A[4];
        int u[4];
        int truoc;
        int v[4];
    };

    std::vector<Nut> kho;

    // Cho trước số lớp n[], chia từng cỡ vào các sơ đồ cho đúng số lượng, sao cho chiều dài các sơ đồ cân nhau.
    // Quy hoạch động theo cỡ, cắt nhánh: mỗi tầng chỉ giữ RONG nút. Trả false nếu không chia được.
    bool ghep(const std::vector<int> &n) {
        int K = (int)n.size();
        std::vector<int> od(S);
        for (int i = 0; i < S; i++)
            od[i] = i;
        std::sort(od.begin(), od.end(), [&](int x, int y) { return q[x] > q[y]; });
        kho.clear();
        Nut g{};
        g.truoc = -1;
        kho.push_back(g);
        std::vector<int> cur{0}, nx;
        const size_t RONG = 400;
        for (int s = 0; s < S; s++) {
            nx.clear();
            int v[4] = {0};
            double as = a[od[s]];
            // Thử mọi cách viết con = tổng v[j] * n[j]; k là sơ đồ đang chia.
            auto day = [&](auto &self, int k, int con) -> void {
                if (k == K - 1) {
                    if (con % n[k] || con / n[k] > U)
                        return;
                    v[k] = con / n[k];
                    // Chặn bộ nhớ khi U lớn.
                    if (kho.size() > 4000000)
                        return;
                    for (int id : cur) {
                        Nut m = kho[id];
                        bool ok = true;
                        for (int j = 0; j < K; j++) {
                            m.u[j] += v[j];
                            m.A[j] += v[j] * as;
                            m.v[j] = v[j];
                            // Chỉ có một bộ mà vẫn dài hơn bàn thì phải cho qua, vì không còn cách nào ngắn hơn.
                            if (m.u[j] > U || (m.A[j] > Amax && m.u[j] > 1)) {
                                ok = false;
                                break;
                            }
                        }
                        if (!ok)
                            continue;
                        m.truoc = id;
                        kho.push_back(m);
                        nx.push_back((int)kho.size() - 1);
                    }
                    return;
                }
                // duoi: số lượng nhiều nhất các sơ đồ sau gánh được, từ đó suy ra cận dưới của v[k].
                int duoi = 0;
                for (int j = k + 1; j < K; j++)
                    duoi += U * n[j];
                for (int c = std::max(0, (con - duoi + n[k] - 1) / n[k]); c <= U && c * n[k] <= con; c++) {
                    v[k] = c;
                    self(self, k + 1, con - c * n[k]);
                }
            };
            day(day, 0, q[od[s]]);
            if (nx.empty())
                return false;
            // Giữ các nút cân nhất: xét theo sơ đồ đầy nhất của nút, càng vơi càng tốt.
            if (nx.size() > RONG) {
                auto diem = [&](int id) {
                    double z = 0;
                    for (int j = 0; j < K; j++)
                        z = std::max(z, kho[id].A[j] / Amax);
                    return z;
                };
                std::vector<std::pair<double, int>> t;
                for (int id : nx)
                    t.push_back({diem(id), id});
                std::nth_element(t.begin(), t.begin() + RONG, t.end());
                nx.clear();
                for (size_t i = 0; i < RONG; i++)
                    nx.push_back(t[i].second);
            }
            cur.swap(nx);
        }
        // Trong các cách chia khớp đơn, lấy cách có chiều dài các sơ đồ đều nhau nhất, sơ đồ nhiều lớp được tính nặng hơn.
        double tb = 1e300;
        int tot = -1;
        for (int id : cur) {
            bool ok = true;
            for (int j = 0; j < K; j++)
                if (!kho[id].u[j])
                    ok = false;
            if (!ok)
                continue;
            double z = 0;
            for (int j = 0; j < K; j++)
                z += fabs(kho[id].A[j] - Atong / tong(n)) * n[j];
            if (z < tb) {
                tb = z;
                tot = id;
            }
        }
        if (tot < 0)
            return false;
        // Đi ngược từ nút cuối về gốc để lấy lại số bộ từng cỡ.
        KeHoach k;
        k.sd.resize(K);
        for (int j = 0; j < K; j++) {
            k.sd[j].n = n[j];
            k.sd[j].r.assign(S, 0);
        }
        int x = tot;
        for (int s = S - 1; s >= 0; s--) {
            for (int j = 0; j < K; j++)
                k.sd[j].r[od[s]] = kho[x].v[j];
            x = kho[x].truoc;
        }
        k.gia = gia(k.sd);
        nop(std::move(k));
        return true;
    }

    static double tong(const std::vector<int> &n) {
        double t = 0;
        for (int x : n)
            t += x;
        return t;
    }

    // Liệt kê kế hoạch một sơ đồ, rồi hai đến bốn sơ đồ theo tổng số lớp tăng dần. Tập bit loại nhanh các bộ số lớp vô nghiệm trước khi gọi ghep().
    void chay() {
        t0 = gio();
        Atong = 0;
        long long Q = 0;
        int qm = 0;
        for (int i = 0; i < S; i++) {
            Atong += q[i] * a[i];
            Q += q[i];
            qm = std::max(qm, q[i]);
        }
        if (U > 60)
            U = 60;
        // N0: tổng số lớp ít nhất có thể, tính theo số bộ và theo chiều dài bàn.
        int N0 = (int)std::max<long long>((Q + U - 1) / U, (long long)ceil(Atong / std::max(Amax, *std::max_element(a.begin(), a.end())) - 1e-9));
        N0 = std::max(N0, 1);
        // g: ước chung lớn nhất của các số lượng. Một sơ đồ chỉ khớp đơn khi số lớp là ước của g.
        int g = q[0];
        for (int x : q) {
            int y = g;
            while (x) {
                int t = y % x;
                y = x;
                x = t;
            }
            g = y;
        }
        for (int d = 1; d <= g && d <= 200000; d++)
            if (g % d == 0)
                ghep({d});
        // Số lượng quá lớn thì tập bit tốn kém: chuyển sang cách chia tham.
        if (qm > 20000) {
            chia_doi();
            return;
        }
        B = (qm >> 6) + 1;
        std::vector<int> qs = q;
        std::sort(qs.rbegin(), qs.rend());
        qs.erase(std::unique(qs.begin(), qs.end()), qs.end());
        // Chỉ dò tổng số lớp tới 1,3 lần mức ít nhất, cộng 12.
        int Nm = std::min<long long>(Q, (long long)N0 * 13 / 10 + 12);
        // M1[n]: các số lượng đạt được với một sơ đồ n lớp.
        Bit M0(B, 0);
        M0[0] = 1;
        std::vector<Bit> M1(Nm + 1);
        for (int n = 1; n <= Nm; n++)
            them(M0, n, qm, M1[n]);
        // Lật tập x quanh qq: bit v thành bit qq - v. Tập lật này giao với tập kia nghĩa là có tổng đúng bằng qq.
        auto lat = [&](const Bit &x, int qq, Bit &r) {
            r.assign(B, 0);
            for (int v = 0; v <= qq; v++)
                if (x[v >> 6] >> (v & 63) & 1)
                    r[(qq - v) >> 6] |= 1ull << ((qq - v) & 63);
        };
        std::vector<Bit> R(qs.size());
        for (int K = 2; K <= 4; K++) {
            // Chia giờ: 30% cho hai sơ đồ, 40% cho ba, 30% cho bốn. dat: số kế hoạch khớp đơn đã có với K này.
            double tk = gio(), hk = han * (K == 2 ? 0.3 : K == 3 ? 0.4 : 0.3);
            int dat = 0;
            auto hetk = [&]() { return gio() - tk > hk; };
            for (int N = N0; N <= Nm && !hetk(); N++) {
                // Tổng số lớp tăng thì giá chỉ tăng, nên không thể rẻ hơn bản kém nhất đang giữ.
                if (kq.size() >= giu && Atong + N * cuoi >= kq.back().gia)
                    break;
                if (K == 2) {
                    for (int n1 = 1; 2 * n1 <= N && !hetk(); n1++) {
                        for (size_t i = 0; i < qs.size(); i++)
                            lat(M1[n1], qs[i], R[i]);
                        bool ok = true;
                        for (size_t i = 0; i < qs.size() && ok; i++)
                            ok = giao(M1[N - n1], R[i]);
                        if (ok && ghep({N - n1, n1}))
                            dat++;
                    }
                } else {
                    Bit P, P2;
                    // lop_dat: số kế hoạch khớp đơn ở tổng số lớp này. Đủ 25 thì sang tổng khác, để danh sách có nhiều kiểu hơn.
                    int lop_dat = 0;
                    for (int n2 = 1; 3 * n2 <= N && !hetk() && lop_dat < 25; n2++)
                        for (int n3 = K == 4 ? 1 : 0; n3 <= (K == 4 ? n2 : 0) && !hetk() && lop_dat < 25; n3++) {
                            if (K == 4)
                                them(M1[n2], n3, qm, P);
                            else
                                P = M1[n2];
                            for (size_t i = 0; i < qs.size(); i++)
                                lat(P, qs[i], R[i]);
                            int m = N - n2 - n3;
                            for (int n1 = n2; 2 * n1 <= m && !hetk() && lop_dat < 25; n1++) {
                                them(M1[m - n1], n1, qm, P2);
                                bool ok = true;
                                for (size_t i = 0; i < qs.size() && ok; i++)
                                    ok = giao(P2, R[i]);
                                if (ok) {
                                    std::vector<int> n{m - n1, n1, n2};
                                    if (K == 4)
                                        n.push_back(n3);
                                    if (ghep(n)) {
                                        dat++;
                                        lop_dat++;
                                    }
                                }
                            }
                        }
                }
                if (dat >= 60)
                    break;
            }
        }
        if (kq.empty())
            chia_doi();
    }

    // Cách dự phòng, luôn cho ra kết quả: lấy sơ đồ đầy nhất đặt được, trừ khỏi đơn, rồi lặp với phần còn lại.
    void chia_doi() {
        std::vector<int> c = q;
        KeHoach k;
        while (true) {
            long long T = 0;
            for (int x : c)
                T += x;
            if (!T)
                break;
            double best = -1;
            SoDo bs;
            // ung: các số lớp đáng thử, là thương của số lượng còn lại chia cho 1..U.
            std::vector<int> ung;
            for (int x : c)
                if (x)
                    for (int u = 1; u <= U; u++)
                        if (x / u >= 1)
                            ung.push_back(x / u);
            std::sort(ung.begin(), ung.end());
            ung.erase(std::unique(ung.begin(), ung.end()), ung.end());
            for (int n : ung) {
                SoDo s;
                s.n = n;
                s.r.assign(S, 0);
                int u = 0;
                double A = 0;
                std::vector<int> con = c;
                // Thêm dần từng bộ, cỡ còn nhiều được lấy trước.
                while (u < U) {
                    int b = -1;
                    for (int i = 0; i < S; i++)
                        if (con[i] >= n && (A + a[i] <= Amax || u == 0) && (b < 0 || con[i] > con[b]))
                            b = i;
                    if (b < 0)
                        break;
                    con[b] -= n;
                    s.r[b]++;
                    u++;
                    A += a[b];
                }
                if (!u)
                    continue;
                // Điểm của sơ đồ: mm vải cắt được, trừ hao phí mỗi lớp. Hết sạch đơn thì thưởng 5%.
                double d = n * (A - cuoi * 4);
                bool het = true;
                for (int x : con)
                    if (x)
                        het = false;
                if (het)
                    d *= 1.05;
                if (d > best) {
                    best = d;
                    bs = s;
                }
            }
            // Không chọn được sơ đồ nào: cắt riêng cỡ còn nhiều nhất, mỗi lớp một bộ.
            if (best < 0 && bs.r.empty()) {
                int b = 0;
                for (int i = 0; i < S; i++)
                    if (c[i] > c[b])
                        b = i;
                bs.n = c[b];
                bs.r.assign(S, 0);
                bs.r[b] = 1;
            }
            for (int i = 0; i < S; i++)
                c[i] -= bs.r[i] * bs.n;
            k.sd.push_back(bs);
        }
        k.gia = gia(k.sd);
        nop(std::move(k));
    }
};
