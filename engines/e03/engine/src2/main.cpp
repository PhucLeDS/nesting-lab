// Điều phối bộ giải thứ hai (nest2): đọc đề, chia luồng, chọn kế hoạch cắt, xếp từng sơ đồ, nối sơ đồ và báo kết quả.
// Hai cách gọi:
//   nest2 --dong      một dòng JSON vào stdin, nhiều dòng JSON ra stdout, khuôn dạng ở dong.hpp. Phần mềm (backend/core/nester.py) dùng cách này.
//   nest2 đề.txt ra.json hạn số_luồng chế_độ hạt số_lớp_tối_đa số_bộ_tối_đa bàn_cắt_mm [khóa=giá_trị ...]
//                     hạn: số giây, hoặc @giờ_Unix là hạn chót tuyệt đối. Khóa: xem ThamTim trong tim.hpp.
// Trình tự một đơn: lập kế hoạch -> đo các khối ít bộ để chọn kế hoạch -> xếp từng sơ đồ -> nối sơ đồ ngắn thành sơ đồ dài rồi nén chỗ nối.

#define NOMINMAX
#include <windows.h>
#include "tim.hpp"
#include "ke_hoach.hpp"
#include "dong.hpp"
#include <condition_variable>

// 17 chữ số có nghĩa: đọc lại ra đúng số thực kép ban đầu. Cộng 0.0 để -0 thành 0.
static std::string so(double x) {
    char b[40];
    snprintf(b, 40, "%.17g", x + 0.0);
    return b;
}

// Kiểm độc lập trên đa giác thật: hai miếng không cắt cạnh nhau và không miếng nào nằm trong miếng kia.
// Cố ý không dùng vùng cấm, để lỗi ở phần dựng vùng cấm (nếu có) không tự che mình.
static bool tach_roi(const vector<P2> &A, const vector<P2> &B) {
    auto trong = [](const vector<P2> &P, P2 q) {
        bool c = false;
        for (size_t i = 0, j = P.size() - 1; i < P.size(); j = i++)
            if ((P[i].y > q.y) != (P[j].y > q.y) && q.x < (P[j].x - P[i].x) * (q.y - P[i].y) / (P[j].y - P[i].y) + P[i].x)
                c = !c;
        return c;
    };
    size_t n = A.size(), m = B.size();
    double bx0 = 1e300, bx1 = -1e300, by0 = 1e300, by1 = -1e300;
    for (auto &p : B) {
        bx0 = std::min(bx0, p.x);
        bx1 = std::max(bx1, p.x);
        by0 = std::min(by0, p.y);
        by1 = std::max(by1, p.y);
    }
    for (size_t i = 0; i < n; i++) {
        P2 a = A[i], b = A[(i + 1) % n];
        if (std::max(a.x, b.x) < bx0 || std::min(a.x, b.x) > bx1 || std::max(a.y, b.y) < by0 || std::min(a.y, b.y) > by1)
            continue;
        for (size_t j = 0; j < m; j++) {
            P2 c = B[j], d = B[(j + 1) % m];
            if (std::max(a.x, b.x) < std::min(c.x, d.x) || std::max(c.x, d.x) < std::min(a.x, b.x) || std::max(a.y, b.y) < std::min(c.y, d.y) ||
                std::max(c.y, d.y) < std::min(a.y, b.y))
                continue;
            auto cr = [](P2 o, P2 p, P2 q) { return (p.x - o.x) * (q.y - o.y) - (p.y - o.y) * (q.x - o.x); };
            double d1 = cr(a, b, c), d2 = cr(a, b, d), d3 = cr(c, d, a), d4 = cr(c, d, b);
            if (((d1 >= 0) != (d2 >= 0) || d1 == 0) && ((d3 >= 0) != (d4 >= 0) || d3 == 0))
                return false;
        }
    }
    return !trong(B, A[0]) && !trong(A, B[0]);
}

static std::atomic<int> dem_kiem{0}, dem_bac{0}, dem_kd{0}; // số thế đã kiểm, số thế bị bác; biến thứ ba không dùng

// Một sơ đồ cần xếp, dùng chung cho mọi luồng. Lời giải chung tot chỉ được thay bằng bản ngắn hơn, có khóa kh giữ.
struct ViecSD {
    vector<int> r; // số bộ từng cỡ
    int n = 0;     // số lớp
    vector<Mieng> M;
    double S = 0, trong_so = 0, uu = 0; // tổng diện tích miếng, mm2; S * n; trọng số chia giờ = trong_so^mw
    std::mutex kh;
    TheXep tot;
    bool co = false;
    int lan = 0;        // số lần lời giải chung khá lên
    bool am = false;    // đã có thế ghép sẵn, chỉ cần nén mối nối rồi tìm tiếp
    vector<TheXep> kd;  // các thế xuất phát khác nhau cho từng luồng, cùng thứ tự miếng với M
    double da_dung = 0; // giây-luồng đã giao

    // Nhận T nếu ngắn hơn lời giải chung.
    bool doi(const TheXep &T) {
        std::lock_guard<std::mutex> l(kh);
        if (co && T.L >= tot.L - 1e-7)
            return false;
        tot = T;
        co = true;
        lan++;
        return true;
    }

    // Chép lời giải chung ra T, false nếu chưa có.
    bool lay(TheXep &T) {
        std::lock_guard<std::mutex> l(kh);
        if (co)
            T = tot;
        return co;
    }
};

// Toàn bộ trạng thái của một lần chạy: đề, tham số, giới hạn của xưởng và các pha tính.
struct Chinh {
    DeBai de;
    Kho K;
    ThamTim tt;
    double t0 = DongHo::that(), han = 60; // lúc bắt đầu; số giây được dùng
    int luong = 1, che = 0;               // số luồng tính; chế độ xoay, xem DeBai::mieng
    uint64_t hat = 1;
    int max_lop = 80, max_bo = 12;    // số lớp vải tối đa mỗi lần trải, số bộ tối đa mỗi sơ đồ
    double max_dai = 12000;           // chiều dài bàn cắt, mm
    std::string ra;                   // file kết quả
    vector<std::string> id_co, id_ct; // tên cỡ, tên chi tiết, đã ở dạng chuỗi JSON

    double gio() const { return DongHo::that() - t0; }

    Dong D; // cổng ra theo dòng (--dong); tắt thì mọi hàm nộp của nó không làm gì

    // Kiểm một thế xếp trước khi nhận: nằm trong khổ vải (dung sai 1e-6 mm) và không hai miếng nào chồng nhau.
    bool kiem(const ViecSD &v, const TheXep &T) const {
        dem_kiem++;
        if (kiem0(v, T))
            return true;
        dem_bac++;
        return false;
    }

    bool kiem0(const ViecSD &v, const TheXep &T) const {
        int N = (int)v.M.size();
        vector<vector<P2>> Q(N);
        vector<std::array<double, 4>> bb(N);
        for (int i = 0; i < N; i++) {
            const Loai &l = K.L[v.M[i].loai];
            double s = T.r[i] ? -1 : 1;
            Q[i] = l.P;
            for (auto &p : Q[i]) {
                p.x = T.x[i] + s * p.x;
                p.y = T.y[i] + s * p.y;
            }
            bb[i] = {T.x[i] - l.w2, T.x[i] + l.w2, T.y[i] - l.h2, T.y[i] + l.h2};
            if (bb[i][0] < -9.9e-7 || bb[i][2] < -9.9e-7 || bb[i][3] > K.W + 9.9e-7)
                return false;
            for (int j = 0; j < i; j++)
                if (bb[i][0] < bb[j][1] && bb[j][0] < bb[i][1] && bb[i][2] < bb[j][3] && bb[j][2] < bb[i][3] && !tach_roi(Q[i], Q[j]))
                    return false;
        }
        return true;
    }

    bool dung_du = false;   // giai_tap dừng ngay khi mọi sơ đồ đều có lời giải
    double vai_ghi = 1e300; // tổng mm vải của bản đã ghi
    bool vuot_ghi = true;   // bản đã ghi có sơ đồ dài hơn bàn cắt không

    // Ghi phương án nếu ít vải hơn bản đã ghi; bản vừa bàn cắt luôn thắng bản vượt bàn. Ở chế độ --dong chỉ báo kế hoạch, sơ đồ đã nộp riêng.
    // Ghi ra file tạm rồi đổi tên, để nơi đọc không bao giờ thấy file dở dang.
    void ghi(const vector<std::unique_ptr<ViecSD>> &vs, const vector<TheXep> &T) {
        double vai = 0;
        bool vuot = false;
        for (size_t v = 0; v < vs.size(); v++) {
            int u = 0;
            for (int x : vs[v]->r)
                u += x;
            vai += T[v].L * vs[v]->n;
            vuot = vuot || (u > 1 && T[v].L > max_dai);
        }
        if (vuot && !vuot_ghi)
            return;
        if (vuot == vuot_ghi && vai >= vai_ghi - 1e-7)
            return;
        vai_ghi = vai;
        vuot_ghi = vuot;
        if (D.bat) {
            vector<std::pair<int, vector<int>>> k;
            for (auto &v : vs)
                k.push_back({v->n, v->r});
            D.ke_hoach(k);
            return;
        }
        std::string s = "{\"markers\": [\n", p;
        int k = 0;
        bool dau = true;
        for (size_t v = 0; v < vs.size(); v++) {
            k++;
            if (v)
                s += ",\n";
            s += "  {\"marker_id\": " + std::to_string(k) + ", \"spreads\": [";
            int n = vs[v]->n;
            bool d = true;
            while (n > 0) {
                int x = std::min(n, max_lop);
                if (!d)
                    s += ", ";
                d = false;
                s += std::to_string(x);
                n -= x;
            }
            s += "]}";
            for (size_t i = 0; i < vs[v]->M.size(); i++) {
                const Mieng &m = vs[v]->M[i];
                const Loai &l = K.L[m.loai];
                const auto &g = de.ct[l.chi_so];
                if (!dau)
                    p += ",\n";
                dau = false;
                p += "  {\"marker_id\": " + std::to_string(k) + ", \"set_id\": " + std::to_string(m.bo + 1) + ", \"size\": " + id_co[g.co] +
                     ", \"piece_id\": " + id_ct[l.chi_so] + ", \"vertices\": [";
                double sg = T[v].r[i] ? -1 : 1, tx = T[v].x[i] - sg * l.cx, ty = T[v].y[i] - sg * l.cy;
                for (size_t q = 0; q < g.v.size(); q++) {
                    if (q)
                        p += ", ";
                    p += "[" + so(tx + sg * g.v[q].x) + ", " + so(ty + sg * g.v[q].y) + "]";
                }
                p += "]}";
            }
        }
        s += "\n], \"placements\": [\n" + p + "\n]}\n";
        std::string tam = ra + ".tam";
        std::wstring wt = rong(tam), wr = rong(ra);
        FILE *f = _wfopen(wt.c_str(), L"wb");
        if (!f)
            return;
        fwrite(s.data(), 1, s.size(), f);
        fclose(f);
        // Thử lại vì file đích có thể đang bị chương trình khác mở.
        for (int q = 0; q < 20; q++) {
            if (MoveFileExW(wt.c_str(), wr.c_str(), MOVEFILE_REPLACE_EXISTING))
                return;
            Sleep(20);
        }
    }

    // Tạo việc xếp cho từng sơ đồ của kế hoạch.
    vector<std::unique_ptr<ViecSD>> tao(const vector<SoDo> &sd) {
        vector<std::unique_ptr<ViecSD>> vs;
        for (auto &s : sd) {
            auto v = std::make_unique<ViecSD>();
            v->r = s.r;
            v->n = s.n;
            v->M = de.mieng(K, s.r, che);
            for (auto &m : v->M)
                v->S += K.L[m.loai].S;
            v->trong_so = v->S * s.n;
            vs.push_back(std::move(v));
        }
        return vs;
    }

    // Hết giờ khi chưa tới đoạn ghi: giữ bản đã ghi và thoát ngay, không đợi các luồng.
    [[noreturn]] void het_gio_ngoai() {
        if (D.bat)
            D.ket();
        printf("%.2fs het gio khi chua xong chang, giu ban da ghi\n", gio());
        fflush(stdout);
        TerminateProcess(GetCurrentProcess(), 0);
        std::abort();
    }

    // Các luồng cùng giải tập sơ đồ vs, từ h1 tới h2 (giây kể từ t0). Luồng rảnh nhận một lát giờ cho sơ đồ đang được ít giờ nhất
    // so với trọng số của nó, xong lát lại nhận lát mới. ghi_ra: ghi kết quả dần trong lúc chạy; hết hạn của cả đơn thì ghi rồi thoát luôn.
    void giai_tap(vector<std::unique_ptr<ViecSD>> &vs, double h1, double h2, bool ghi_ra) {
        std::mutex kh;
        double tong_w = 0;
        for (auto &v : vs) {
            v->uu = pow(v->trong_so, tt.mw);
            tong_w += v->uu;
        }
        vector<double> da_lam(vs.size(), 0), tong_b0(vs.size(), 0); // giây-luồng đã làm thật; tổng lúc bắt đầu của các lát đang chạy
        vector<int> dang(vs.size(), 0);                             // số lát đang chạy
        vector<std::thread> th;
        std::atomic<int> chay{luong};
        for (int t = 0; t < luong; t++)
            th.emplace_back([&, t]() {
                DongHo dh;
                dh.bat_dau = t0;
                dh.han = h2;
                vector<std::unique_ptr<BoXep>> bx(vs.size());
                vector<std::unique_ptr<Tim>> tm(vs.size());
                const double tg = std::max(0.05, h2 - h1) * luong;
                while (gio() < h2 && !(dung_du && [&]() {
                           for (auto &v : vs) {
                               std::lock_guard<std::mutex> l(v->kh);
                               if (!v->co)
                                   return false;
                           }
                           return true;
                       }())) {
                    int k = -1;
                    double lat = 0;
                    {
                        std::lock_guard<std::mutex> l(kh);
                        // Sơ đồ chưa có lời giải được ưu tiên trước hết.
                        double b = 1e300;
                        for (size_t v = 0; v < vs.size(); v++) {
                            double u = vs[v]->da_dung / vs[v]->uu;
                            if (!vs[v]->co)
                                u -= 1e6 / (1 + vs[v]->da_dung);
                            if (u < b) {
                                b = u;
                                k = (int)v;
                            }
                        }
                        // Mỗi lát bằng 1/6 phần giờ của sơ đồ, ít nhất 0,3 giây. Cộng vào da_dung ngay để luồng khác thấy chỗ này đã có người làm.
                        double phan = tg * vs[k]->uu / tong_w;
                        lat = std::min(std::max(0.3, phan / 6), h2 - gio());
                        // Chặng chỉ cần mỗi sơ đồ có một cách xếp: lát ngắn để đủ rồi thì luồng nào cũng thoát ngay, không ngồi chờ luồng đang giữ lát dài.
                        if (dung_du && tt.ls > 0)
                            lat = std::min(lat, tt.ls);
                        vs[k]->da_dung += lat;
                    }
                    double *lam_ = &da_lam[k];
                    ViecSD &v = *vs[k];
                    // Mỗi luồng có bộ xếp riêng cho từng sơ đồ và giữ lại qua các lát, nên trọng số và bể không mất.
                    if (!bx[k]) {
                        bx[k] = std::make_unique<BoXep>(K, v.M, dh, hat * 1000003 + t * 101 + k * 7919);
                        for (size_t i = 0; i < v.M.size(); i++)
                            bx[k]->rot[i] = v.M[i].goc;
                        tm[k] = std::make_unique<Tim>(*bx[k], tt, v.S);
                        tm[k]->am = v.am;
                        if (!v.kd.empty()) {
                            tm[k]->kd = v.kd[t % v.kd.size()];
                            tm[k]->co_kd = true;
                        }
                    }
                    double b0 = gio();
                    dh.han = std::min(h2, b0 + lat);
                    {
                        std::lock_guard<std::mutex> l(kh);
                        dang[k]++;
                        tong_b0[k] += b0;
                    }
                    // tinh(): ghi sổ giây CPU vừa bỏ ra cho tổ hợp bộ này.
                    double phan = tg * v.uu / tong_w, c0 = cpu_luong();
                    auto tinh = [&]() {
                        double c1 = cpu_luong();
                        D.cong(v.r, c1 - c0);
                        c0 = c1;
                    };
                    // Phần giờ đã dùng tính theo giờ làm thật, không tính phần các luồng khác mới đặt chỗ.
                    tm[k]->lat(
                        v.co, [&](TheXep &T) { return v.lay(T); },
                        [&](const TheXep &T) {
                            if (!kiem(v, T) || !v.doi(T))
                                return false;
                            if (D.bat) {
                                tinh();
                                D.nop(v.r, v.M, T);
                            }
                            return true;
                        },
                        [&]() {
                            std::lock_guard<std::mutex> l(kh);
                            return std::min(1.0, (*lam_ + dang[k] * gio() - tong_b0[k]) / phan);
                        },
                        h2);
                    if (D.bat)
                        tinh();
                    {
                        std::lock_guard<std::mutex> l(kh);
                        double g1 = gio();
                        v.da_dung += g1 - b0 - lat;
                        dang[k]--;
                        tong_b0[k] -= b0;
                        *lam_ += g1 - b0;
                    }
                }
                chay--;
            });
        // Luồng chính chỉ canh giờ và ghi kết quả, nên một luồng tính bị kẹt cũng không làm trễ hạn.
        int cu = -1;
        double lan_ghi = -10;
        while (true) {
            bool xong = chay == 0;
            if (ghi_ra && (gio() - lan_ghi > 1.0 || xong)) {
                vector<TheXep> T(vs.size());
                int s = 0;
                bool du = true;
                for (size_t v = 0; v < vs.size(); v++) {
                    du = du && vs[v]->lay(T[v]);
                    s += vs[v]->lan;
                }
                if (du && s != cu) {
                    cu = s;
                    ghi(vs, T);
                    lan_ghi = gio();
                }
            }
            // Hết giờ của cả đơn: ghi bản đang có rồi thoát ngay, không đợi các luồng.
            if (ghi_ra && gio() >= han) {
                vector<TheXep> T(vs.size());
                int s = 0;
                bool du = true;
                for (size_t v = 0; v < vs.size(); v++) {
                    du = du && vs[v]->lay(T[v]);
                    s += vs[v]->lan;
                }
                if (du) {
                    if (s != cu)
                        ghi(vs, T);
                    in("het gio", vs);
                }
                if (!du)
                    for (auto &v : vs)
                        if (!v->co) {
                            printf("CHUA CO:");
                            for (int x : v->r)
                                printf(" %d", x);
                            printf(" N %zu da dung %.2f\n", v->M.size(), v->da_dung);
                        }
                if (D.bat)
                    D.ket();
                printf("kiem %d bac %d\n", (int)dem_kiem, (int)dem_bac);
                fflush(stdout);
                TerminateProcess(GetCurrentProcess(), 0);
            }
            if (!ghi_ra && gio() >= han)
                het_gio_ngoai();
            if (xong)
                break;
            Sleep(15);
        }
        for (auto &x : th)
            x.join();
    }

    // Hiệu suất của cả tập sơ đồ, tính theo số lớp, %.
    double hs(const vector<std::unique_ptr<ViecSD>> &vs) {
        double a = 0, b = 0;
        for (auto &v : vs) {
            a += v->S * v->n;
            b += v->tot.L * v->n;
        }
        return 100 * a / b / K.W;
    }

    // In nhật ký một dòng.
    void in(const char *t, const vector<std::unique_ptr<ViecSD>> &vs) {
        printf("%.2fs %s HS %.3f%%:", gio(), t, hs(vs));
        for (auto &v : vs) {
            printf("  %dx(", v->n);
            for (int x : v->r)
                printf("%d ", x);
            printf(") %.1fmm %.2f%%", v->tot.L, 100 * v->S / v->tot.L / K.W);
        }
        puts("");
        fflush(stdout);
    }

    // Khối B (các miếng Mb, thế Tb) phải dời sang phải ít nhất bao nhiêu mm để nằm bên phải khối A mà không chạm.
    // Tính bằng cách tra biên vùng cấm của từng cặp ở đúng độ cao giữa hai miếng.
    double doi_nho_nhat(const vector<Mieng> &Ma, const TheXep &Ta, const vector<Mieng> &Mb, const TheXep &Tb) {
        double X = 0;
        for (size_t i = 0; i < Ma.size(); i++)
            for (size_t j = 0; j < Mb.size(); j++) {
                const Loai &a = K.L[Ma[i].loai], &b = K.L[Mb[j].loai];
                if (fabs(Ta.y[i] - Tb.y[j]) >= a.h2 + b.h2)
                    continue;
                if (Ta.x[i] - Tb.x[j] + a.w2 + b.w2 <= X)
                    continue;
                int sg;
                const Cap *c = K.tra(Ma[i].loai, Ta.r[i], Mb[j].loai, Tb.r[j], sg);
                double qy = sg * (Ta.y[i] - Tb.y[j]), lo = 1e300, hi = -1e300;
                for (const Canh &e : c->E) {
                    double y0 = std::min(e.ay, e.by) - 1e-3, y1 = std::max(e.ay, e.by) + 1e-3;
                    if (qy < y0 || qy > y1)
                        continue;
                    double t = fabs(e.by - e.ay) < 1e-6 ? 0 : (qy - e.ay) / (e.by - e.ay);
                    t = std::min(1.0, std::max(0.0, t));
                    double x = e.ax + t * (e.bx - e.ax);
                    if (fabs(e.by - e.ay) < 2e-3) {
                        lo = std::min({lo, e.ax, e.bx});
                        hi = std::max({hi, e.ax, e.bx});
                    } else {
                        lo = std::min(lo, x);
                        hi = std::max(hi, x);
                    }
                }
                if (lo > hi)
                    continue;
                X = std::max(X, sg > 0 ? Ta.x[i] - Tb.x[j] - lo : Ta.x[i] - Tb.x[j] + hi);
            }
        return X;
    }

    // Nối các sơ đồ theo thứ tự, mỗi khối sát vào khối trước. Thử cả khối xoay 180 độ (trừ khi mọi miếng phải cùng chiều), lấy cách ngắn hơn.
    std::unique_ptr<ViecSD> noi(const vector<const ViecSD *> &ds) {
        auto v = std::make_unique<ViecSD>();
        v->r.assign(de.nco, 0);
        int bo = 0;
        double cu = 0;
        for (const ViecSD *o : ds) {
            for (int s = 0; s < de.nco; s++)
                v->r[s] += o->r[s];
            TheXep bt;
            double bL = 1e300, bX = 0;
            for (int q = 0; q < (che == 2 || v->M.empty() ? 1 : 2); q++) {
                TheXep T = o->tot;
                if (q)
                    for (size_t i = 0; i < T.x.size(); i++) {
                        T.x[i] = o->tot.L - T.x[i];
                        T.y[i] = K.W - T.y[i];
                        T.r[i] ^= 1;
                    }
                double X = v->M.empty() ? 0 : doi_nho_nhat(v->M, v->tot, o->M, T) + 0.02;
                double L = std::max(v->tot.L, X + o->tot.L);
                if (L < bL) {
                    bL = L;
                    bX = X;
                    bt = T;
                }
            }
            size_t n0 = v->M.size();
            for (size_t q = 0; q < o->M.size(); q++) {
                Mieng m = o->M[q];
                m.bo += bo;
                m.goc = bt.r[q];
                v->M.push_back(m);
                v->tot.x.push_back(bt.x[q] + bX);
                v->tot.y.push_back(bt.y[q]);
                v->tot.r.push_back(bt.r[q]);
            }
            v->tot.L = bL;
            v->S += o->S;
            for (int x : o->r)
                bo += x;
            // Không qua được phép kiểm thì đặt nối đuôi theo hộp bao, chắc chắn không chạm.
            if (n0 && !kiem(*v, v->tot)) {
                for (size_t q = 0; q < o->M.size(); q++)
                    v->tot.x[n0 + q] += cu + 0.001 - bX;
                v->tot.L = cu + 0.001 + o->tot.L;
            }
            cu = v->tot.L;
        }
        v->co = true;
        v->am = true;
        v->lan = 1;
        return v;
    }

    // Ghép các sơ đồ ngắn thành sơ đồ dài hơn, trong giới hạn số bộ và bàn cắt, để bớt hao phí hai đầu. Tổng số lớp x số bộ giữ nguyên.
    vector<std::unique_ptr<ViecSD>> ghep_dai(const vector<std::unique_ptr<ViecSD>> &vs) {
        int k = (int)vs.size();
        vector<int> con(k), u(k);
        for (int i = 0; i < k; i++) {
            con[i] = vs[i]->n;
            for (int x : vs[i]->r)
                u[i] += x;
        }

        struct G {
            vector<int> ds;
            int n;
        };

        vector<G> gs;
        for (int i = 0; i < k; i++) {
            // c: số bản của cùng một sơ đồ nối được với nhau.
            int c = std::min(max_bo / u[i], (int)(max_dai / (vs[i]->tot.L + 0.01)));
            c = std::max(1, c);
            if (con[i] >= c && c > 1) {
                gs.push_back({vector<int>(c, i), con[i] / c});
                con[i] %= c;
            } else if (c == 1) {
                gs.push_back({{i}, con[i]});
                con[i] = 0;
            }
        }
        // Phần lớp lẻ còn lại ghép lẫn nhau: sơ đồ nhiều bộ lấy trước, tới khi hết chỗ trên bàn.
        while (true) {
            G g;
            int ub = 0;
            double L = 0;
            vector<int> dem(k, 0);
            while (true) {
                int b = -1;
                for (int i = 0; i < k; i++)
                    if (con[i] > dem[i] && ub + u[i] <= max_bo && (g.ds.empty() || L + vs[i]->tot.L + 0.01 <= max_dai) && (b < 0 || u[i] > u[b]))
                        b = i;
                if (b < 0)
                    break;
                dem[b]++;
                ub += u[b];
                L += vs[b]->tot.L + 0.01;
                g.ds.push_back(b);
            }
            if (g.ds.empty())
                break;
            g.n = 1 << 30;
            for (int i = 0; i < k; i++)
                if (dem[i])
                    g.n = std::min(g.n, con[i] / dem[i]);
            for (int i = 0; i < k; i++)
                con[i] -= g.n * dem[i];
            std::sort(g.ds.begin(), g.ds.end());
            gs.push_back(g);
        }
        vector<std::unique_ptr<ViecSD>> ra;
        for (auto &g : gs) {
            vector<const ViecSD *> d;
            for (int i : g.ds)
                d.push_back(vs[i].get());
            auto v = noi(d);
            if (D.bat && kiem(*v, v->tot))
                D.nop(v->r, v->M, v->tot);
            v->n = g.n;
            v->trong_so = v->S * v->n;
            ra.push_back(std::move(v));
        }
        return ra;
    }

    // Chọn kế hoạch bằng số đo thay vì bằng công thức. Mỗi sơ đồ của các kế hoạch ứng viên được tách thành hai khối ít bộ.
    // Khối nhỏ xếp nhanh ra kết quả và nhiều kế hoạch dùng chung, nên đo được nhiều kế hoạch trong ít giờ.
    // Giá một kế hoạch tính từ chiều dài khối đo được. Chọn kế hoạch rẻ nhất, rồi nối các cặp khối ngắn nhất của nó làm thế xuất phát.
    void chon_ke_hoach(const vector<KeHoach> &kq, vector<std::unique_ptr<ViecSD>> &vs, double h2) {
        // Một khối cần đo; chay: số lượt đã đo. Chưa có lời giải thì coi như dài 1e7 mm.
        struct Khoi {
            vector<int> r;
            std::unique_ptr<ViecSD> v;
            int chay = 0;

            double L() const { return v->co ? v->tot.L : 1e7; }
        };

        // Hai khối ghép thành một sơ đồ, b = -1 nếu sơ đồ để nguyên một khối.
        struct Cap2 {
            int a, b;
        };

        // Một sơ đồ cùng mọi cách tách nó.
        struct SDo {
            vector<int> r;
            double S = 0;
            vector<Cap2> cs;
        };

        // Một kế hoạch. sd: {sơ đồ, số lớp}; kh: các khối cần đo; so: thứ tự trong kq.
        struct KH {
            vector<std::pair<int, int>> sd;
            vector<int> kh;
            int so = 0;
        };

        vector<Khoi> nu;
        vector<SDo> sd;
        vector<KH> ks;
        const double t1 = gio(), quy = (h2 - t1) * luong;            // quy: tổng giây-luồng của pha này
        const int tran = (int)std::min(48.0, quy / (2.2 * tt.lmin)); // số khối tối đa, để mỗi khối còn đủ giờ
        // Tìm khối có tổ hợp bộ r, chưa có thì tạo.
        auto tim = [&](const vector<int> &r) {
            for (size_t i = 0; i < nu.size(); i++)
                if (nu[i].r == r)
                    return (int)i;
            Khoi n;
            n.r = r;
            auto z = tao({SoDo{r, 1}});
            n.v = std::move(z[0]);
            nu.push_back(std::move(n));
            return (int)nu.size() - 1;
        };
        for (size_t q = 0; q < kq.size() && (int)ks.size() < tt.nkh; q++) {
            if (q && kq[q].gia > kq[0].gia * (1 + tt.dkh))
                continue;
            size_t nu0 = nu.size(), sd0 = sd.size();
            KH k;
            k.so = (int)q;
            for (auto &m : kq[q].sd) {
                int id = -1;
                for (size_t i = 0; i < sd.size(); i++)
                    if (sd[i].r == m.r)
                        id = (int)i;
                if (id < 0) {
                    SDo o;
                    o.r = m.r;
                    int u = 0;
                    for (int x : m.r)
                        u += x;
                    for (auto &l : K.L)
                        o.S += l.S * l.sl * m.r[l.co];
                    // Sơ đồ dưới 4 bộ để nguyên. Từ 4 bộ thì liệt kê mọi cách chia đôi, tối đa 40 cặp.
                    if (u < 4)
                        o.cs.push_back({tim(m.r), -1});
                    else {
                        int S = de.nco;
                        vector<int> a(S, 0);
                        int nua = u / 2;
                        auto dq = [&](auto &self, int s, int con) -> void {
                            if (o.cs.size() >= 40)
                                return;
                            if (s == S) {
                                if (con)
                                    return;
                                vector<int> b(S);
                                for (int i = 0; i < S; i++)
                                    b[i] = m.r[i] - a[i];
                                if (2 * nua == u && b < a)
                                    return;
                                int x = tim(a), y = tim(b);
                                o.cs.push_back({x, y});
                                return;
                            }
                            for (int c = std::min(con, m.r[s]); c >= 0; c--) {
                                a[s] = c;
                                self(self, s + 1, con - c);
                            }
                            a[s] = 0;
                        };
                        dq(dq, 0, nua);
                    }
                    id = (int)sd.size();
                    sd.push_back(std::move(o));
                }
                k.sd.push_back({id, m.n});
                for (auto &c : sd[id].cs)
                    for (int x : {c.a, c.b})
                        if (x >= 0 && std::find(k.kh.begin(), k.kh.end(), x) == k.kh.end())
                            k.kh.push_back(x);
            }
            // Kế hoạch này cần quá nhiều khối mới: bỏ nó cùng các khối vừa thêm. Kế hoạch đầu danh sách luôn được giữ.
            if (q && (int)nu.size() > tran) {
                while (nu.size() > nu0)
                    nu.pop_back();
                while (sd.size() > sd0)
                    sd.pop_back();
                continue;
            }
            ks.push_back(std::move(k));
        }
        // Chiều dài của một cặp khối, của một sơ đồ (cặp ngắn nhất), và giá của cả kế hoạch: tổng vải đo được nhân phạt chia nhỏ.
        auto dai_cap = [&](const Cap2 &c) { return nu[c.a].L() + (c.b >= 0 ? nu[c.b].L() : 0); };
        auto dai_sd = [&](int i) {
            double b = 1e9;
            for (auto &c : sd[i].cs)
                b = std::min(b, dai_cap(c));
            return b;
        };
        auto gia_kh = [&](const KH &k) {
            double f = 0, A = 0, D = 0;
            for (auto &m : k.sd) {
                f += dai_sd(m.first) * m.second;
                A += sd[m.first].S * m.second;
            }
            for (auto &m : k.sd)
                D += pow(sd[m.first].S * m.second / A, 1 / 1.5);
            return f * (1 + 0.005 * (pow(D, 1.5) - 1));
        };
        std::mutex kh;
        int dem = 0;
        vector<std::thread> th;
        const double lat = std::max(0.3, quy / std::max<double>(14, 2.2 * nu.size()));
        std::atomic<int> chay{luong};
        // Mỗi luồng lặp: chọn một khối, xếp lại từ đầu trong lat giây, giữ bản ngắn hơn.
        for (int t = 0; t < luong; t++)
            th.emplace_back([&, t]() {
                Rng R(hat * 77 + t);
                while (gio() < h2 - 0.3 * lat) {
                    int c = -1, so = 0;
                    {
                        std::lock_guard<std::mutex> l(kh);
                        so = dem++;
                        for (size_t q = 0; q < ks.size() && c < 0; q++) {
                            // Khối chưa đo được làm trước; kế hoạch sau kế hoạch đầu chỉ được đo mới trong nửa đầu của pha.
                            if (q && gio() > t1 + 0.5 * (h2 - t1))
                                break;
                            vector<int> z;
                            for (int x : ks[q].kh)
                                if (!nu[x].chay)
                                    z.push_back(x);
                            if (!z.empty())
                                c = z[R.n((int)z.size())];
                        }
                        // Mọi khối đã đo: dồn giờ cho kế hoạch đang rẻ (60% bản rẻ nhất, còn lại bốc trong 4 bản rẻ nhất), vào một trong ba cặp ngắn nhất.
                        if (c < 0) {
                            vector<std::pair<double, int>> g;
                            for (size_t q = 0; q < ks.size(); q++) {
                                double f = gia_kh(ks[q]);
                                if (f < 1e8 * 1.0 || q == 0)
                                    g.push_back({f, (int)q});
                            }
                            std::sort(g.begin(), g.end());
                            int top = std::min<int>(4, (int)g.size());
                            const KH &k = ks[g[R.u() < 0.6 ? 0 : R.n(top)].second];
                            double x = 0;
                            vector<double> w;
                            for (auto &m : k.sd) {
                                w.push_back(pow(sd[m.first].S * m.second, tt.mw));
                                x += w.back();
                            }
                            x *= R.u();
                            size_t i = 0;
                            for (; i + 1 < w.size(); i++) {
                                x -= w[i];
                                if (x <= 0)
                                    break;
                            }
                            const SDo &o = sd[k.sd[i].first];
                            vector<std::pair<double, int>> z;
                            for (size_t q = 0; q < o.cs.size(); q++)
                                z.push_back({dai_cap(o.cs[q]), (int)q});
                            std::sort(z.begin(), z.end());
                            const Cap2 &p = o.cs[z[R.n(std::min<int>(3, (int)z.size()))].second];
                            c = p.b < 0 || nu[p.a].chay < nu[p.b].chay || (nu[p.a].chay == nu[p.b].chay && R.n(2)) ? p.a : p.b;
                        }
                        nu[c].chay++;
                    }
                    ViecSD &v = *nu[c].v;
                    DongHo dh;
                    dh.bat_dau = t0;
                    dh.han = std::min(h2, gio() + lat);
                    BoXep X(K, v.M, dh, hat * 999983 + so * 31 + 7);
                    for (size_t i = 0; i < v.M.size(); i++)
                        X.rot[i] = v.M[i].goc;
                    ThamTim q = tt;
                    Tim T(X, q, v.S);
                    TheXep D;
                    bool co = false;
                    double b0 = gio(), c0 = cpu_luong();
                    T.lat(
                        false,
                        [&](TheXep &Z) {
                            if (co)
                                Z = D;
                            return co;
                        },
                        [&](const TheXep &Z) {
                            if (!co || Z.L < D.L) {
                                D = Z;
                                co = true;
                            }
                            return true;
                        },
                        [&]() { return std::min(1.0, (gio() - b0) / lat); }, h2);
                    if (this->D.bat)
                        this->D.cong(v.r, cpu_luong() - c0);
                    if (co && kiem(v, D)) {
                        std::lock_guard<std::mutex> l(kh);
                        v.doi(D);
                        this->D.nop(v.r, v.M, D);
                    }
                }
                chay--;
            });
        // Luồng chính canh hạn của cả đơn trong lúc các luồng đo.
        while (chay > 0) {
            if (gio() >= han)
                het_gio_ngoai();
            Sleep(15);
        }
        for (auto &x : th)
            x.join();
        int tot = 0;
        double gt = 1e300, g0 = gia_kh(ks[0]);
        for (size_t q = 0; q < ks.size(); q++) {
            double f = gia_kh(ks[q]);
            if (f < gt) {
                gt = f;
                tot = (int)q;
            }
        }
        const KH &k = ks[tot];
        if (k.so)
            vs = tao(kq[k.so].sd);
        printf("%.2fs %zu ke hoach, %zu khoi, %d lan chay (lat %.2fs): chon ke hoach %d, gia %.0f (ke hoach dau %.0f)", gio(), ks.size(), nu.size(), dem, lat,
               k.so, gt / 1e3, g0 / 1e3);
        for (auto &m : k.sd) {
            printf(" %dx(", m.second);
            for (int x : sd[m.first].r)
                printf("%d ", x);
            printf(")%.2f", 100 * sd[m.first].S / dai_sd(m.first) / K.W);
        }
        puts("");
        fflush(stdout);
        for (size_t i = 0; i < vs.size(); i++) {
            const SDo &o = sd[k.sd[i].first];
            ViecSD &v = *vs[i];
            vector<std::pair<double, Cap2>> z;
            for (auto &q : o.cs)
                if (dai_cap(q) < 1e7)
                    z.push_back({dai_cap(q), q});
            if (z.empty())
                continue;
            std::sort(z.begin(), z.end(), [](const auto &x, const auto &y) { return x.first < y.first; });
            // Nối vài cặp ngắn nhất: bản ngắn nhất làm lời giải chung, các bản sau làm thế xuất phát cho từng luồng để tìm theo nhiều hướng.
            int nhieu = che == 0 ? std::min<int>((int)z.size(), std::min(luong, std::max(1, tt.nkd))) : 1;
            vector<std::unique_ptr<ViecSD>> g;
            for (int j = 0; j < nhieu; j++) {
                if (j && z[j].first > z[0].first * (1 + tt.dkd))
                    break;
                vector<const ViecSD *> d{nu[z[j].second.a].v.get()};
                if (z[j].second.b >= 0)
                    d.push_back(nu[z[j].second.b].v.get());
                g.push_back(noi(d));
                if (D.bat && kiem(*g.back(), g.back()->tot))
                    D.nop(g.back()->r, g.back()->M, g.back()->tot);
            }
            std::sort(g.begin(), g.end(), [](const auto &x, const auto &y) { return x->tot.L < y->tot.L; });
            if (v.co && v.tot.L <= g[0]->tot.L) {
                v.am = true;
                v.kd.clear();
                continue;
            }
            v.M = g[0]->M;
            v.tot = g[0]->tot;
            v.co = true;
            v.am = true;
            v.lan = 1;
            v.kd.clear();
            if (g.size() > 1)
                for (auto &x : g) {
                    // Đổi thứ tự miếng về đúng thứ tự của v.M. Miếng cùng loại thay nhau được.
                    vector<vector<int>> cho(K.L.size());
                    for (size_t j = v.M.size(); j-- > 0;)
                        cho[v.M[j].loai].push_back((int)j);
                    TheXep T = x->tot;
                    bool du = x->M.size() == v.M.size();
                    for (size_t q = 0; q < x->M.size() && du; q++) {
                        auto &c = cho[x->M[q].loai];
                        if (c.empty()) {
                            du = false;
                            break;
                        }
                        int j = c.back();
                        c.pop_back();
                        T.x[j] = x->tot.x[q];
                        T.y[j] = x->tot.y[q];
                        T.r[j] = x->tot.r[q];
                    }
                    if (du)
                        v.kd.push_back(T);
                }
        }
    }

    // Chạy trọn một đơn. h1: lúc bắt đầu pha nối sơ đồ dài.
    int chay() {
        if (tt.gc)
            vuot_ghi = false;
        LapKeHoach P;
        P.S = de.nco;
        P.q = de.don;
        P.a.assign(de.nco, 0);
        for (auto &l : K.L)
            P.a[l.co] += l.S * l.sl / de.W;
        P.U = std::min(max_bo, std::max(1, tt.bo));
        P.Amax = max_dai * 0.84;
        P.han = std::min(1.0, han * 0.02);
        P.chay();
        vector<std::unique_ptr<ViecSD>> vs;
        double h1 = han - tt.pC * (han - gio());
        // Sơ đồ có nguy cơ dài hơn bàn thì giải thử trước. Vượt thật thì hạ Amax và lập lại kế hoạch, tối đa 3 lần.
        for (int lan = 0;; lan++) {
            vs = tao(P.kq[0].sd);
            printf("%.2fs ke hoach:", gio());
            for (auto &s : P.kq[0].sd) {
                printf(" %dx(", s.n);
                for (int x : s.r)
                    printf("%d ", x);
                printf(")");
            }
            puts("");
            fflush(stdout);
            auto nhieu_bo = [&](const ViecSD &v) {
                int u = 0;
                for (int x : v.r)
                    u += x;
                return u > 1;
            };
            bool sat = false;
            for (auto &v : vs)
                sat = sat || (nhieu_bo(*v) && v->S / K.W > 0.78 * max_dai);
            if (!sat || lan == 3)
                break;
            giai_tap(vs, gio(), std::min(h1, gio() + 0.12 * (h1 - gio())), true);
            double ds = 1;
            bool vuot = false;
            for (auto &v : vs)
                if (nhieu_bo(*v)) {
                    if (!v->co) {
                        vuot = true;
                        ds = std::min(ds, 0.7 * P.Amax / max_dai);
                    } else if (v->tot.L > max_dai) {
                        vuot = true;
                        ds = std::min(ds, v->S / v->tot.L / K.W);
                    }
                }
            if (!vuot)
                break;
            P.Amax = std::min(P.Amax * 0.97, max_dai * ds * 1.005);
            P.kq.clear();
            P.kho.clear();
            P.chay();
        }
        // Thêm ứng viên có sơ đồ gốc ít bộ hơn, xếp xen kẽ vào danh sách: hội tụ nhanh hơn, tỉ lệ cỡ linh hoạt hơn.
        if (tt.pN > 0 && tt.bo2 > 0 && tt.bo2 < P.U) {
            LapKeHoach P2 = P;
            P2.U = tt.bo2;
            P2.kq.clear();
            P2.kho.clear();
            P2.chay();
            vector<KeHoach> z;
            std::swap(z, P.kq);
            for (size_t i = 0; i < std::max(z.size(), P2.kq.size()); i++) {
                if (i < z.size())
                    P.kq.push_back(z[i]);
                if (i < P2.kq.size())
                    P.kq.push_back(P2.kq[i]);
            }
        }
        if (tt.pN > 0) {
            bool co = true;
            for (auto &v : vs)
                co = co && v->co;
            // som: lời giải nhanh cho kế hoạch đầu, để luôn có thứ mà trả nếu các pha sau hỏng.
            vector<std::unique_ptr<ViecSD>> som;
            if (!co) {
                som = tao(P.kq[0].sd);
                dung_du = true;
                giai_tap(som, gio(), gio() + 0.15 * (han - gio()), true);
                dung_du = false;
            }
            chon_ke_hoach(P.kq, vs, gio() + tt.pN * (han - gio()));
            // Sơ đồ nào pha chọn không tìm được thế thì lấy bản giữ chỗ.
            for (auto &v : vs)
                if (!v->co)
                    for (auto &z : som)
                        if (z->co && z->r == v->r) {
                            v->M = z->M;
                            v->tot = z->tot;
                            v->co = v->am = true;
                            v->lan = 1;
                            break;
                        }
        }
        // Pha chính: xếp các sơ đồ của kế hoạch đã chọn.
        giai_tap(vs, gio(), h1, true);
        // Vẫn có sơ đồ vượt bàn: hạ Amax, lập lại kế hoạch và giải lại. Lần cuối mỗi sơ đồ chỉ một bộ, không thể ngắn hơn nữa.
        for (int lan = 0; lan < 4; lan++) {
            double ds = 1;
            bool vuot = false;
            for (auto &v : vs) {
                int u = 0;
                for (int x : v->r)
                    u += x;
                if (u > 1 && v->co && v->tot.L > max_dai) {
                    vuot = true;
                    ds = std::min(ds, v->S / v->tot.L / K.W);
                }
            }
            if (!vuot)
                break;
            P.Amax = lan == 3 ? 1.0 : std::min(P.Amax * 0.97, max_dai * ds);
            P.kq.clear();
            P.kho.clear();
            P.chay();
            vs = tao(P.kq[0].sd);
            printf("%.2fs so do vuot ban, lap lai ke hoach:", gio());
            for (auto &s : P.kq[0].sd) {
                printf(" %dx(", s.n);
                for (int x : s.r)
                    printf("%d ", x);
                printf(")");
            }
            puts("");
            fflush(stdout);
            giai_tap(vs, gio(), gio() + 0.5 * (han - gio()), false);
        }
        bool du = true;
        for (auto &v : vs)
            du = du && v->co;
        if (!du) {
            giai_tap(vs, gio(), han, true);
            return 0;
        }
        in("nho", vs);
        // Pha cuối: nối sơ đồ ngắn thành sơ đồ dài, rồi nén các mối nối tới hết giờ.
        if (tt.pC > 0) {
            auto vd = ghep_dai(vs);
            in("ghep", vd);
            giai_tap(vd, gio(), han, true);
            in("dai", vd);
        }
        return 0;
    }
};

// Chế độ --dong: đọc đề từ một dòng JSON, soát từng trường, chạy, rồi báo kết quả qua Dong. Sai đề thì báo lỗi JSON và thoát mã 1.
static int chay_dong() {
    static Chinh C;
    Dong &D = C.D;
    D.f = tach_stdout();
    if (!D.f)
        return 4;
    std::string z;
    int c;
    while ((c = fgetc(stdin)) != EOF && c != '\n')
        z += (char)c;
    try {
        DocJson dj{z.data(), z.data() + z.size()};
        Json j = dj.gia_tri();
        auto loi = [](const std::string &s) { throw std::runtime_error(s); };
        // so, chu: lấy một trường số, trường chữ; thiếu thì dùng mức mặc định md, hoặc báo lỗi nếu bắt buộc.
        auto so = [&](const char *t, double md, bool can) {
            const Json *q = j.lay(t);
            if (!q || q->k == Json::RONG) {
                if (can)
                    loi(std::string("thieu ") + t);
                return md;
            }
            if (q->k != Json::SO)
                loi(std::string(t) + " phai la so");
            return q->so;
        };
        auto chu = [&](const char *t, const char *md) {
            const Json *q = j.lay(t);
            if (!q || q->k == Json::RONG)
                return std::string(md);
            if (q->k != Json::CHU)
                loi(std::string(t) + " phai la chuoi");
            return q->chu;
        };
        C.de.W = so("W", 0, true);
        if (C.de.W <= 0)
            loi("W phai duong");
        const Json *o = j.lay("order"), *ps = j.lay("pieces");
        if (!o || o->k != Json::MANG || !ps || ps->k != Json::MANG)
            loi("thieu order hoac pieces");
        // Cỡ đặt 0 bị bỏ khỏi bài toán. moi: chỉ số mới của từng cỡ, -1 là đã bỏ; co_goc, ct_goc nhớ chỉ số gốc để báo ra.
        D.nco = (int)o->m.size();
        vector<int> moi(D.nco, -1), co_ct;
        for (int i = 0; i < D.nco; i++) {
            double x = o->m[i].so;
            if (o->m[i].k != Json::SO || x < 0 || x > 1e9 || x != floor(x))
                loi("order phai la so nguyen khong am");
            if (x > 0) {
                moi[i] = C.de.nco++;
                C.de.don.push_back((int)x);
                D.co_goc.push_back(i);
            }
        }
        if (!C.de.nco)
            loi("don khong dat san pham nao");
        co_ct.assign(C.de.nco, 0);
        for (size_t i = 0; i < ps->m.size(); i++) {
            const Json &p = ps->m[i], *s = p.lay("size"), *q = p.lay("quantity"), *v = p.lay("vertices");
            std::string ten = "pieces[" + std::to_string(i) + "]";
            if (!s || s->k != Json::SO || s->so < 0 || s->so >= D.nco || s->so != floor(s->so))
                loi(ten + ": size sai");
            if (!q || q->k != Json::SO || q->so < 0 || q->so > 1e6 || q->so != floor(q->so))
                loi(ten + ": quantity sai");
            if (!v || v->k != Json::MANG || v->m.size() < 3)
                loi(ten + ": vertices sai");
            if (moi[(int)s->so] < 0 || q->so == 0)
                continue;
            DeBai::CT t;
            t.co = moi[(int)s->so];
            t.sl = (int)q->so;
            double y0 = 1e300, y1 = -1e300;
            for (auto &d : v->m) {
                if (d.k != Json::MANG || d.m.size() != 2 || d.m[0].k != Json::SO || d.m[1].k != Json::SO)
                    loi(ten + ": toa do sai");
                t.v.push_back({d.m[0].so, d.m[1].so});
                y0 = std::min(y0, d.m[1].so);
                y1 = std::max(y1, d.m[1].so);
            }
            if (y1 - y0 > C.de.W + 1e-6)
                loi(ten + ": cao hon kho vai");
            co_ct[t.co]++;
            C.de.ct.push_back(std::move(t));
            D.ct_goc.push_back((int)i);
        }
        for (int i = 0; i < C.de.nco; i++)
            if (!co_ct[i])
                loi("co " + std::to_string(D.co_goc[i]) + " dat hang nhung khong co chi tiet");
        std::string cd = chu("mode", "tu_do");
        C.che = cd == "tu_do" ? 0 : cd == "bo_1_chieu" ? 1 : cd == "1_chieu" ? 2 : -1;
        if (C.che < 0)
            loi("mode la: " + cd);
        C.han = so("seconds", 60, true);
        C.luong = (int)so("threads", 1, false);
        C.hat = (uint64_t)std::max(0.0, so("seed", 1, false));
        C.max_lop = (int)so("max_layers", 80, false);
        C.max_bo = (int)so("max_sets", 12, false);
        C.max_dai = so("table", 12000, false);
        if (C.han <= 0 || C.luong < 1 || C.luong > 256 || C.max_lop < 1 || C.max_bo < 1 || C.max_dai <= 0)
            loi("seconds, threads, max_layers, max_sets, table phai duong");
        C.tt.noi = 0;
        std::string ts = chu("opts", ""), dh = chu("clock", "wall");
        if (dh != "wall" && dh != "cpu")
            loi("clock phai la wall hoac cpu");
        // opts: các cặp khóa=giá_trị cách nhau bằng dấu cách.
        for (size_t a = 0; a < ts.size();) {
            size_t b = std::min(ts.find(' ', a), ts.size()), e = ts.find('=', a);
            if (b > a) {
                if (e >= b || !C.tt.dat(ts.substr(a, e - a), atof(ts.c_str() + e + 1)))
                    loi("opts la: " + ts.substr(a, b - a));
            }
            a = b + 1;
        }
        if (dh == "cpu")
            DongHo::cpu = C.luong;
    } catch (const std::exception &e) {
        D.loi(e.what());
    }
    C.t0 = DongHo::that();
    D.ban = C.max_dai;
    D.de = &C.de;
    D.K = &C.K;
    // Luồng chính chỉ canh giờ và ghi kết quả nên được ưu tiên cao, để không trễ hạn khi máy bận.
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
    D.bat_dau();
    // Ô lưới mịn 16 mm.
    C.K.g = 16;
    C.K.ig = 1 / 16.f;
    C.de.nap(C.K);
    C.chay();
    D.ket();
}

// Lấy tham số dòng lệnh dạng UTF-16 rồi đổi sang UTF-8, vì argv trên Windows làm hỏng đường dẫn có dấu.
int main(int c0, char **) {
    int c = 0;
    wchar_t **wv = CommandLineToArgvW(GetCommandLineW(), &c);
    vector<std::string> av(c);
    vector<const char *> v(c);
    for (int i = 0; i < c; i++) {
        int n = WideCharToMultiByte(CP_UTF8, 0, wv[i], -1, nullptr, 0, nullptr, nullptr);
        av[i].assign(n, 0);
        WideCharToMultiByte(CP_UTF8, 0, wv[i], -1, &av[i][0], n, nullptr, nullptr);
        av[i].resize(n - 1);
        v[i] = av[i].c_str();
    }
    (void)c0;
    if (c == 2 && av[1] == "--dong")
        return chay_dong();
    if (c < 10)
        return 2;
    static Chinh C;
    if (!C.de.doc(v[1]))
        return 3;
    // Luồng chính chỉ canh giờ và ghi file.
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
    C.ra = v[2];
    // @giờ_Unix: hạn chót tuyệt đối, đổi sang số giây còn lại.
    if (v[3][0] == '@') {
        FILETIME ft;
        GetSystemTimePreciseAsFileTime(&ft);
        double n = ((double)ft.dwHighDateTime * 4294967296.0 + ft.dwLowDateTime) * 1e-7 - 11644473600.0;
        C.han = std::max(0.25, atof(v[3] + 1) - n);
    } else
        C.han = atof(v[3]);
    C.luong = std::max(1, atoi(v[4]));
    C.che = atoi(v[5]);
    C.hat = strtoull(v[6], 0, 10);
    C.max_lop = atoi(v[7]);
    C.max_bo = atoi(v[8]);
    C.max_dai = atof(v[9]);
    C.tt.noi = 0;
    // Từ tham số thứ 10 trở đi là khóa=giá_trị. cpu=1: tính giờ theo CPU, chỉ để đo.
    for (int i = 10; i < c; i++) {
        std::string s = v[i];
        if (s == "cpu=1") {
            DongHo::cpu = C.luong;
            C.t0 = DongHo::that();
            continue;
        }
        size_t e = s.find('=');
        if (!C.tt.dat(s.substr(0, e), atof(s.c_str() + e + 1)))
            fprintf(stderr, "tham so la: %s\n", v[i]);
    }
    C.id_co = C.de.id_co;
    C.id_ct = C.de.id_ct;
    C.K.g = 16;
    C.K.ig = 1 / 16.f;
    C.de.nap(C.K);
    return C.chay();
}
