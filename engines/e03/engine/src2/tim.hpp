// Đọc đề từ file, và vòng tìm kiếm cho một sơ đồ.
// Vòng tìm kiếm: co sơ đồ lại một chút và chấp nhận chồng, dời từng miếng để gỡ chồng (BoXep::gls),
// rồi dịch đồng thời mọi miếng cho hết chồng và ngắn thêm (BoXep::nen). Được thì lần sau co mạnh hơn, hỏng thì co nhẹ hơn.
// Khi bước co đã nhỏ nhất mà vẫn hỏng, các thế chồng ít nhất được giữ trong một bể để thử tiếp từ đó, không làm lại từ đầu.

#pragma once
#define NOMINMAX
#include <windows.h>
#include "xep.hpp"

// Đường dẫn UTF-8 (có dấu, có khoảng trắng) sang chuỗi rộng của Windows.
inline std::wstring rong(const std::string &s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, nullptr, 0);
    std::wstring w(n, 0);
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, &w[0], n);
    w.resize(n > 0 ? n - 1 : 0);
    return w;
}

// Đề bài. W: khổ vải, mm; nco: số cỡ; don: số lượng đặt từng cỡ.
struct DeBai {
    double W = 0;
    int nco = 0;
    vector<int> don;

    // Một chi tiết. co: cỡ; sl: số miếng trong một bộ; v: các đỉnh, mm.
    struct CT {
        int co, sl;
        vector<P2> v;
    };

    vector<CT> ct;
    vector<std::string> id_co, id_ct;

    // Đọc đề dạng chữ: khổ, số cỡ, số lượng, rồi từng chi tiết. Trả false nếu file thiếu hoặc sai.
    bool doc(const char *f) {
        FILE *h = _wfopen(rong(f).c_str(), L"rb");
        if (!h)
            return false;
        int np = 0;
        if (fscanf(h, "%lf %d", &W, &nco) != 2)
            return false;
        don.resize(nco);
        for (int &x : don)
            if (fscanf(h, "%d", &x) != 1)
                return false;
        if (fscanf(h, "%d", &np) != 1)
            return false;
        ct.resize(np);
        for (auto &p : ct) {
            int n;
            if (fscanf(h, "%d %d %d", &p.co, &p.sl, &n) != 3)
                return false;
            p.v.resize(n);
            for (auto &q : p.v)
                if (fscanf(h, "%lf %lf", &q.x, &q.y) != 2)
                    return false;
        }
        // Phần đuôi: tên cỡ và tên chi tiết, mỗi dòng một chuỗi JSON.
        auto dong = [&](std::string &s) {
            s.clear();
            int c;
            while ((c = fgetc(h)) != EOF && c != '\n')
                if (c != '\r')
                    s += (char)c;
        };
        std::string s;
        dong(s);
        id_co.resize(nco);
        for (auto &x : id_co)
            dong(x);
        id_ct.resize(np);
        for (auto &x : id_ct)
            dong(x);
        fclose(h);
        return true;
    }

    // Đổi chi tiết sang dạng bộ xếp cần: dời gốc về tâm hộp bao, làm sạch viền, tính diện tích và bề rộng.
    void nap(Kho &K) const {
        K.W = W;
        K.L.clear();
        for (size_t i = 0; i < ct.size(); i++) {
            Loai l;
            double a = 1e300, b = 1e300, c = -1e300, d = -1e300;
            for (auto &q : ct[i].v) {
                a = std::min(a, q.x);
                b = std::min(b, q.y);
                c = std::max(c, q.x);
                d = std::max(d, q.y);
            }
            l.cx = (a + c) / 2;
            l.cy = (b + d) / 2;
            l.w2 = (c - a) / 2;
            l.h2 = (d - b) / 2;
            l.P = ct[i].v;
            for (auto &q : l.P) {
                q.x -= l.cx;
                q.y -= l.cy;
            }
            l.P = chuan_hoa(l.P);
            l.S = dien_tich(l.P);
            l.P = go_nut(l.P);
            l.be = be_rong(l.P);
            l.co = ct[i].co;
            l.chi_so = (int)i;
            l.sl = ct[i].sl;
            K.L.push_back(std::move(l));
        }
        K.chuan_bi();
    }

    // Danh sách miếng của một sơ đồ có ti_le[s] bộ cỡ s.
    // che: 0 là miếng nào cũng được xoay 180 độ; 1 là mỗi bộ một chiều, bộ chẵn và bộ lẻ ngược nhau; 2 là tất cả một chiều.
    vector<Mieng> mieng(const Kho &K, const vector<int> &ti_le, int che) const {
        vector<Mieng> M;
        int bo = 0;
        for (int s = 0; s < nco; s++)
            for (int k = 0; k < ti_le[s]; k++, bo++)
                for (size_t l = 0; l < K.L.size(); l++)
                    if (K.L[l].co == s)
                        for (int q = 0; q < K.L[l].sl; q++)
                            M.push_back({(int)l, bo, che == 0, (uint8_t)(che == 1 ? bo & 1 : 0)});
        return M;
    }
};

// Tham số của cả bộ giải. Đổi được từ dòng lệnh bằng khóa=giá_trị; các số ở đây là mức sản phẩm đang chạy trừ khi nơi gọi đặt khác.
// "Tỉ lệ" nghĩa là phần của 1 (0.01 là 1%). Tham số ghi "không dùng" vẫn được nhận để lệnh cũ không lỗi, nhưng không có tác dụng.
// K, ta, mu, t1 chọn bằng phép đo sàng 23 tham số rồi thử lại trên đơn lạ: dòng M48, M63, M65 đến M67 trong docs/DO_THUAT_TOAN.md.
struct ThamTim {
    // Không dùng.
    double d0 = 0.004, d1 = 0.0004;
    // cho: số lượt gls liền nhau không giảm được 2% chồng thì dừng gls. cho2: không dùng.
    int cho = 100, cho2 = 100;
    // hs0: hiệu suất giả định khi chọn chiều dài khởi đầu, tỉ lệ. kham: không dùng.
    double hs0 = 0.72, kham = 0.7;
    // noi: 1 là in nhật ký. K: số ứng viên vị trí được tinh chỉnh mỗi lần dời một miếng.
    int noi = 1, K = 3;
    // ptc: xác suất một lần dời quét cả sơ đồ thay vì cửa sổ quanh chỗ cũ.
    double ptc = 0.25;
    // hoan: số cặp miếng đổi chỗ mỗi lần xáo. xk: hai miếng đổi chỗ lệch nhau tối đa bấy nhiêu hạng diện tích.
    // dl: 1 là đặt lại trọng số cặp về 1 trước mỗi lần thử. bo: số bộ tối đa của sơ đồ gốc khi lập kế hoạch.
    // cb: 1 là chỉ nén phần vừa đổi (chia_nhom), 0 là nén cả sơ đồ.
    int hoan = 1, xk = 6, dl = 0, bo = 6, cb = 1;
    // lui: số lần gls quay về thế ít chồng nhất rồi thử lại. ta: mức nhận lời giải dài hơn, tỉ lệ chiều dài.
    // gt: ngắn thêm chưa tới gt lần mức co thì coi như hỏng. bs: lớn hơn 0 là không cất thế trùng vào bể. lui, gt, bs đang tắt.
    double lui = 0, ta = 0.002, gt = 0, bs = 0;
    // Bỏ ứng viên có giá thô lớn hơn kl * giá đang có + kc. kl: số lần; kc: mm chồng đã nhân trọng số.
    double kl = 4, kc = 40;
    // u16: 1 là quét bằng bản đồ 16 bit (nhanh), 0 là bản số thực.
    int u16 = 1;
    // pC: phần giờ cuối dành cho sơ đồ dài đã nối. pN: phần giờ dành cho việc đo khối để chọn kế hoạch. Cả hai là tỉ lệ.
    // dkd: cặp khối làm thế xuất phát được dài hơn cặp ngắn nhất tối đa tỉ lệ này. dkh: chỉ đo kế hoạch có giá ước hơn bản rẻ nhất tối đa tỉ lệ này.
    // lmin: số giây tính nhỏ nhất cho một lần đo khối; dùng để giới hạn số khối.
    double pC = 0.12, pN = 0.35, dkd = 0.012, lmin = 0.6, dkh = 0.006;
    // nkd: số thế xuất phát tối đa của một sơ đồ. nkh: số kế hoạch tối đa được đo. bo2: như bo, cho lượt lập kế hoạch thứ hai; 0 là bỏ lượt này.
    // gc: 1 là trên đĩa đã có phương án giữ chỗ hợp lệ, không ghi đè bằng bản có sơ đồ vượt bàn cắt.
    int nkd = 4, nkh = 20, bo2 = 4, gc = 0;
    // mw: số mũ khi chia giờ cho các sơ đồ theo (diện tích x số lớp); 1 là chia đúng tỉ lệ, 0 là chia đều.
    double mw = 0.7;
    // ls: số giây dài nhất của một lát ở chặng chỉ cần mỗi sơ đồ có một cách xếp; 0 là không giới hạn.
    double ls = 1;
    // dk: bước co nhỏ nhất, tỉ lệ chiều dài. lech: độ rộng khi bốc thế trong bể; càng nhỏ càng thiên về thế ít chồng.
    double dk = 0.001, lech = 0.25;
    // co_be: số thế tối đa trong bể. bo_be: hỏng liền bấy nhiêu lần thì bỏ bể.
    int co_be = 20, bo_be = 60;
    // len, xuong: hệ số nhân vào bước co sau khi được, sau khi hỏng. elp: tổng độ sâu chồng dưới mức này mới đáng nén, mm.
    // px: xác suất xáo khi lấy thế từ bể. xlon: miếng thứ nhất để xáo lấy trong phần lớn nhất này, tỉ lệ số miếng. tu: không dùng.
    double len = 1.5, xuong = 0.4, elp = 40, px = 1, xlon = 0.5, tu = 0;
    // R: nửa bề rộng cửa sổ quét, mm. pxa: xác suất quét thêm một cửa sổ ở xa. rcat: hệ số cắt sớm khi tinh chỉnh; càng nhỏ càng bỏ sớm.
    // dao: xác suất quét cả chiều xoay ngược. ih: hệ số phạt bậc hai theo độ sâu, 1/mm. mu, al: số mũ của hệ số kích thước cặp (BoXep::dat_cs).
    // rieng: phần giờ đầu mỗi luồng giữ thế riêng, tỉ lệ. nhip: giây giữa hai dòng nhật ký.
    // t0, t1, gi: cặp còn chồng nhân trọng số với t0 tới t0 + t1 tùy độ sâu, cặp hết chồng nhân với gi.
    double R = 300, pxa = 0, rcat = 1, dao = 1, ih = 0, mu = 1.05, al = 0.3, rieng = 0.3, nhip = 5, t0 = 1.2, t1 = 0.4, gi = 0.95;

    // Đặt tham số theo khóa. Khóa trùng tên biến, riêng co_be và bo_be là "cobe" và "bobe". Trả false nếu khóa lạ.
    bool dat(const std::string &k, double x) {
        // clang-format off
        if (k == "gc") gc = (int)x;
        else if (k == "d0") d0 = x;
        else if (k == "d1") d1 = x;
        else if (k == "cho") cho = (int)x;
        else if (k == "cho2") cho2 = (int)x;
        else if (k == "hs0") hs0 = x;
        else if (k == "kham") kham = x;
        else if (k == "noi") noi = (int)x;
        else if (k == "K") K = (int)x;
        else if (k == "ptc") ptc = x;
        else if (k == "dl") dl = (int)x;
        else if (k == "cb") cb = (int)x;
        else if (k == "bo") bo = (int)x;
        else if (k == "mw") mw = x;
        else if (k == "ls") ls = x;
        else if (k == "bo2") bo2 = (int)x;
        else if (k == "nkh") nkh = (int)x;
        else if (k == "dkh") dkh = x;
        else if (k == "lmin") lmin = x;
        else if (k == "nkd") nkd = (int)x;
        else if (k == "dkd") dkd = x;
        else if (k == "pN") pN = x;
        else if (k == "pC") pC = x;
        else if (k == "dk") dk = x;
        else if (k == "lech") lech = x;
        else if (k == "cobe") co_be = (int)x;
        else if (k == "bobe") bo_be = (int)x;
        else if (k == "len") len = x;
        else if (k == "xuong") xuong = x;
        else if (k == "elp") elp = x;
        else if (k == "xk") xk = (int)x;
        else if (k == "px") px = x;
        else if (k == "xlon") xlon = x;
        else if (k == "tu") tu = x;
        else if (k == "ih") ih = x;
        else if (k == "rieng") rieng = x;
        else if (k == "nhip") nhip = x;
        else if (k == "al") al = x;
        else if (k == "mu") mu = x;
        else if (k == "t0") t0 = x;
        else if (k == "t1") t1 = x;
        else if (k == "gi") gi = x;
        else if (k == "R") R = x;
        else if (k == "lui") lui = x;
        else if (k == "ta") ta = x;
        else if (k == "gt") gt = x;
        else if (k == "bs") bs = x;
        else if (k == "kl") kl = x;
        else if (k == "kc") kc = x;
        else if (k == "u16") u16 = (int)x;
        else if (k == "dao") dao = x;
        else if (k == "rcat") rcat = x;
        else if (k == "pxa") pxa = x;
        else if (k == "hoan") hoan = (int)x;
        else return false;
        // clang-format on
        return true;
    }
};

// Trạng thái tìm kiếm của một luồng trên một sơ đồ. Sống qua nhiều lát thời gian, nên lát sau đi tiếp từ chỗ lát trước dừng.
struct Tim {
    BoXep &X;
    ThamTim t;
    double S;                   // tổng diện tích các miếng, mm2
    int so_ok = 0, so_hong = 0; // số lần thử được và hỏng, để in nhật ký

    // Chép tham số vào bộ xếp. Giá trị trong ThamTim thắng giá trị mặc định ghi ở ThamSo (xep.hpp).
    Tim(BoXep &x, ThamTim a, double s) : X(x), t(a), S(s) {
        X.ts.K = t.K;
        X.ts.cua_so = (float)t.R;
        X.ts.p_xa = t.pxa;
        X.ts.rcat = (float)t.rcat;
        X.ts.p_dao = (float)t.dao;
        X.ts.u16 = t.u16;
        X.so_lui = (int)t.lui;
        X.ts.kl = (float)t.kl;
        X.ts.kc = (float)t.kc;
        X.ts.ih = (float)t.ih;
        X.ts.mu_cs = t.mu;
        X.ts.al = t.al;
        X.ts.tang0 = (float)t.t0;
        X.ts.tang1 = (float)t.t1;
        X.ts.giam = (float)t.gi;
        X.dat_cs();
    }

    // Hiệu suất ở chiều dài L, %.
    double hs(double L) const { return 100 * S / (L * X.W); }

    // Co dải xuống chiều dài Lm: chọn một cột ngẫu nhiên, dời mọi miếng bên phải cột sang trái.
    // Chồng chỉ sinh ra quanh cột đó, phần còn lại giữ nguyên nên bước nén sau rẻ hơn.
    void co_lai(double Lm) {
        double d = X.L - Lm;
        float cot = (float)(X.rng.u() * X.L);
        for (int i = 0; i < X.N; i++)
            if (X.px[i] > cot)
                X.px[i] -= (float)d;
        X.L = Lm;
        X.kep();
    }

    vector<int> theo_S; // chỉ số miếng, diện tích giảm dần

    // Xáo: đổi chỗ t.hoan cặp miếng có diện tích gần nhau, lấy từ nhóm miếng lớn. Mục đích là thoát khỏi thế đang kẹt.
    void xao() {
        if (theo_S.empty()) {
            theo_S.resize(X.N);
            for (int i = 0; i < X.N; i++)
                theo_S[i] = i;
            std::sort(theo_S.begin(), theo_S.end(), [&](int a, int b) { return X.K.L[X.M[a].loai].S > X.K.L[X.M[b].loai].S; });
        }
        if (X.N < 2)
            return;
        int lon = std::min(X.N, std::max(2, (int)(X.N * t.xlon)));
        for (int q = 0, thu = 0; q < t.hoan && thu < 50; thu++) {
            int u = X.rng.n(lon), w = std::min(X.N - 1, std::max(0, u + X.rng.n(2 * t.xk + 1) - t.xk)), a = theo_S[u], b = theo_S[w];
            if (X.M[a].loai == X.M[b].loai)
                continue;
            // a chiếm chỗ cũ của b, b tìm chỗ ít chồng nhất (thường là chỗ a vừa rời), rồi a tìm lại chỗ.
            float bx = X.px[b], by = X.py[b];
            X.px[a] = bx;
            X.py[a] = by;
            X.kep();
            X.chuyen(b, true, true);
            X.chuyen(a, true, true);
            q++;
        }
        X.kep();
    }

    // Dựng thế hợp lệ ban đầu: xếp tham ở chiều dài ngắn, rồi vừa gỡ chồng vừa nới dài cho tới khi nén được.
    // nop: hàm nhận thế hợp lệ, trả false nếu không nhận.
    template <class F>
    bool khoi_dau(TheXep &tot, F nop) {
        double L0 = S / X.W / t.hs0;
        // Sơ đồ không thể ngắn hơn miếng rộng nhất.
        double wm = 0;
        for (int i = 0; i < X.N; i++)
            wm = std::max(wm, 2 * X.hwD(i));
        L0 = std::max(L0, wm * 1.0001);
        TheXep C;
        // Lát trước hết giờ giữa chừng thì làm tiếp, không xếp lại từ đầu.
        if (kd_q < 0) {
            X.khoi_tao(L0);
            kd_q = 0;
        }
        for (int &q = kd_q; q < 200; q++) {
            double e = X.gls(t.cho, C, t.ptc);
            X.nap(C);
            TheXep D = C;
            if (X.sau_tot < 4 * t.elp && X.nen(D, 30, 25, e > 0) && nop(D)) {
                tot = D;
                kd_q = -1;
                return true;
            }
            if (X.dh.het())
                return false;
            X.L *= q < 4 ? 1.02 : 1.05;
            // Mãi không gỡ được có thể vì các miếng vừa khít khổ vải: lần thứ 4 bật chế độ khít rồi xếp lại, lần thứ 41 thì thôi khít.
            if (q == 3 || q == 40) {
                X.dat_khit(q == 3);
                X.khoi_tao(L0);
            }
        }
        kd_q = -1;
        return false;
    }

    int kd_q = -1; // bước đang dở của khoi_dau, -1 là chưa bắt đầu

    // Thế nhận từ nơi khác có thể được xếp ở chế độ khít (khe 2e-7 mm). Khi đó phải bật lại chế độ này,
    // nếu không mọi lần nén đều coi nó là đang chồng.
    void khop_khe(const TheXep &T) {
        if (X.ts.ngoai == 0 && X.do_sau_max(T) > -0.5 * X.ts.bien_lp)
            X.dat_khit(true);
    }

    // Ba dòng này không dùng, biến hong bên dưới cũng vậy.
    TheXep dod;
    double do_L = 0, do_e = 0;
    bool co_do = false;
    // am: có thế ghép sẵn để xuất phát; kd: thế xuất phát của riêng luồng này, có khi co_kd bật.
    bool am = false, co_kd = false;
    // rieng: thế hợp lệ luồng này đang giữ, có khi co_rieng bật.
    TheXep kd, rieng;
    int hong = 0;
    bool co_rieng = false;
    int so_va = 0, so_va_ok = 0; // số lần vá cải tiến lên lời giải chung, và số lần được

    // Nộp D, là thế cải tiến từ goc. Nếu trong lúc đó luồng khác đã đổi lời giải chung, thì vá phần mình vừa đổi lên lời giải chung mới
    // rồi nén lại, để hai cải tiến ở hai chỗ khác nhau cộng được vào nhau. Đúng vì mọi luồng dùng cùng thứ tự miếng.
    template <class A, class B>
    void nop_ghep(const TheXep &D, const TheXep &goc, A lay, B nop, bool chung) {
        TheXep T;
        if (!lay(T) || !chung || fabs(T.L - goc.L) < 1e-9) {
            nop(D);
            return;
        }
        nop(D);
        for (int lan = 0; lan < 2; lan++) {
            if (lan && !lay(T))
                return;
            if (fabs(T.L - D.L) < 1e-9)
                return;
            // V = lời giải chung cộng phần dời của mình. Miếng nào mình đổi góc thì lấy góc của D.
            TheXep V = T;
            so_va++;
            for (int i = 0; i < X.N; i++) {
                V.x[i] += D.x[i] - goc.x[i];
                V.y[i] += D.y[i] - goc.y[i];
                if (D.r[i] != goc.r[i])
                    V.r[i] = D.r[i];
            }
            // Chồng quá 60 mm nghĩa là hai cải tiến đụng cùng một chỗ, không vá được.
            double tg;
            X.do_sau_max(V, &tg);
            if (tg > 60)
                return;
            V.L = T.L;
            X.chia_nhom(T, V);
            bool duoc = X.nen(V, 12, 8, true);
            X.nhom.clear();
            if (duoc && V.L < T.L - 1e-6) {
                if (nop(V)) {
                    so_va_ok++;
                    rieng = V;
                    return;
                }
            } else
                return;
        }
    }

    // Một lát thời gian trên sơ đồ này. lay: chép lời giải chung, false nếu chưa có; nop: nộp thế hợp lệ, false nếu không được nhận;
    // tien: phần thời gian của sơ đồ đã dùng, 0 tới 1.
    template <class A, class B, class C_>
    void lat(bool, A lay, B nop, C_ tien, double) {
        TheXep tot, C;
        // Xuất phát từ thế ghép sẵn: nén các mối nối trước.
        if (am && (co_kd || lay(rieng))) {
            if (co_kd)
                rieng = kd;
            khop_khe(rieng);
            am = false;
            co_rieng = true;
            TheXep D = rieng;
            if (X.nen(D, 40, 25, false)) {
                rieng = D;
                nop(D);
            }
        }
        if (!lay(tot) || !co_rieng) {
            co_rieng = false;
            if (!khoi_dau(rieng, [&](const TheXep &D) {
                    TheXep Z;
                    if (lay(Z) && Z.L <= D.L)
                        return true;
                    return nop(D) || (lay(Z) && Z.L <= D.L);
                }))
                return;
            co_rieng = true;
        }
        while (!X.dh.het()) {
            if (!lay(tot))
                return;
            // Phần đầu (t.rieng) mỗi luồng giữ thế riêng để đi các hướng khác nhau; sau đó mọi luồng cùng cải tiến lời giải chung.
            double f0 = tien();
            bool chung = f0 >= t.rieng;
            // Tn: ngưỡng nhận lời giải dài hơn một chút, giảm dần về cuối.
            double Tn = t.ta * pow(0.15, f0);
            // Theo lời giải chung khi đã tới pha chung, hoặc khi thế riêng kém nó quá 1% (2% nếu có thế xuất phát riêng).
            if ((chung && tot.L < rieng.L * (1 - 4 * Tn) - 1e-9) || rieng.L > tot.L * (co_kd ? 1.02 : 1.01)) {
                rieng = tot;
                if (be_L >= rieng.L * (1 - 0.2 * t.dk))
                    be.clear();
            }
            TheXep goc = rieng;
            bool tu_be = false;
            // Bể có thế: bốc một thế, thiên về thế ít chồng, xáo rồi gỡ lại ở cùng chiều dài đích be_L. Bể rỗng: co từ thế đang giữ.
            if (!be.empty()) {
                double z = 0;
                for (int q = 0; q < 6; q++)
                    z += X.rng.u();
                z = fabs(z - 3) * 1.41 * t.lech;
                size_t k = std::min(be.size() - 1, (size_t)(z * be.size()));
                X.nap(be[k].second);
                X.L = be_L;
                tu_be = true;
            } else {
                double d = std::min(std::max(buoc, t.dk), 0.03);
                X.nap(rieng);
                X.L = rieng.L;
                co_lai(rieng.L * (1 - d));
                be_L = X.L;
            }
            if (t.dl)
                std::fill(X.lam.begin(), X.lam.end(), 1.f);
            if (tu_be && X.rng.u() < t.px)
                xao();
            // Gỡ chồng. Phần chồng còn lại đủ nhỏ thì nén; chia_nhom giữ cứng phần không đổi để bài toán nén nhỏ hơn.
            double e = X.gls(t.cho, C, t.ptc), d = 1 - be_L / rieng.L;
            TheXep D = C;
            if (t.cb)
                X.chia_nhom(goc, D);
            bool ok = X.sau_tot < t.elp && X.nen(D, e > 0 ? 15 : 20, 12, e > 0);
            X.nhom.clear();
            bool ban_sao = ok && fabs(D.L - rieng.L) < 0.05; // ra lại đúng thế cũ
            // Ngắn hơn không đáng kể: vẫn nhận, nhưng tính như hỏng để lần sau đổi cách thử.
            if (ok && D.L < rieng.L - 1e-6 && t.gt > 0 && rieng.L - D.L < t.gt * (rieng.L - be_L)) {
                rieng = D;
                if (D.L < tot.L)
                    nop(D);
                ban_sao = true;
            }
            if (ok && !ban_sao && t.ta > 0 && D.L >= rieng.L && D.L < rieng.L * (1 - Tn * log(X.rng.u() + 1e-12))) {
                rieng = D;
                be.clear();
                lien_hong = 0;
                continue;
            }
            if (ok && !(ban_sao && t.gt > 0) && D.L < rieng.L - 1e-6) {
                rieng = D;
                so_ok++;
                buoc = d * t.len;
                be.clear();
                if (D.L < tot.L)
                    nop_ghep(D, goc, lay, nop, chung);
            } else {
                so_hong++;
                buoc = d * t.xuong;
                // Bước còn lớn thì lần sau co nhẹ hơn từ thế hợp lệ. Bước đã nhỏ nhất thì cất thế còn chồng vào bể.
                if (d > t.dk * 1.5)
                    be.clear();
                else {
                    auto it = std::upper_bound(be.begin(), be.end(), e, [](double v, const std::pair<double, TheXep> &p) { return v < p.first; });
                    if (!(t.bs > 0 && ban_sao && !be.empty())) {
                        be.insert(it, {e, C});
                        if ((int)be.size() > t.co_be)
                            be.pop_back();
                    }
                    // Hỏng liền quá nhiều lần: bỏ bể, co lại ở một cột khác.
                    if (++lien_hong >= t.bo_be) {
                        lien_hong = 0;
                        be.clear();
                    }
                }
            }
            if (ok)
                lien_hong = 0;
            if (t.noi && X.dh.bay_gio() - in_cuoi > t.nhip) {
                in_cuoi = X.dh.bay_gio();
                printf("  %.1fs %.3f%% (buoc %.4f, ok %d hong %d, chong con %.2f, be %zu)\n", in_cuoi, hs(rieng.L), d, so_ok, so_hong, e, be.size());
                fflush(stdout);
            }
        }
    }

    // Bể các thế còn chồng, cùng chiều dài be_L, xếp tăng theo độ chồng. lien_hong: số lần hỏng liền nhau.
    vector<std::pair<double, TheXep>> be;
    double be_L = 0;
    int lien_hong = 0;
    double in_cuoi = 0, buoc = 0.03; // lúc in nhật ký trước, giây; bước co kế tiếp, tỉ lệ chiều dài

    // Chạy một luồng cho tới khi có lời giải. Hết hạn mà chưa có thì nới thêm 1 giây rồi chạy tiếp.
    void chay(TheXep &tot) {
        bool co = false;
        double han = X.dh.han;
        while (!co) {
            lat(
                co,
                [&](TheXep &T) {
                    if (co)
                        T = tot;
                    return co;
                },
                [&](const TheXep &T) {
                    if (!co || T.L < tot.L) {
                        tot = T;
                        co = true;
                    }
                    return true;
                },
                [&]() { return X.dh.bay_gio() / han; }, han);
            if (!co)
                X.dh.han += 1;
        }
    }
};
