// Cổng nói chuyện với chương trình gọi (chế độ --dong): đọc một dòng JSON ở stdin, đẩy dần kết quả ra stdout, mỗi dòng một JSON.
// Nhờ vậy nơi gọi có từng sơ đồ ngay khi vừa tìm được, và dừng giữa chừng cũng không mất phần đã nhận.
// Vào: W, order (số lượng từng cỡ), pieces (size là chỉ số trong order, quantity, vertices), seconds;
//      tùy chọn mode, max_layers, max_sets, table (mm), threads, seed, clock (wall | cpu), opts (ví dụ "bo=6 nkd=4", khóa xem ThamTim).
// Ra:  {"event":"marker","sets":[số bộ từng cỡ],"length":mm,"work":giây CPU,"at":[[chi tiết, bộ, tx, ty, r], ...]}
//      {"event":"plan","markers":[[số lớp, [số bộ từng cỡ]], ...]}
//      {"event":"done"}, hoặc {"event":"error","message":"..."} với mã thoát 1
// Đỉnh của chi tiết = (tx, ty) + P nếu r = 0, (tx, ty) - P nếu r = 1. Đóng stdin là lệnh dừng: ghi nốt rồi thoát.

#pragma once
#include "tim.hpp"
#include <map>

// tach_stdout: trả về luồng riêng cho JSON, còn stdout trỏ vào chỗ bỏ đi, để printf ở nơi khác không lẫn vào các dòng JSON.
// cpu_luong: thời gian CPU của luồng đang gọi, giây.
#ifdef _WIN32
#include <io.h>

inline FILE *tach_stdout() {
    fflush(stdout);
    FILE *f = _fdopen(_dup(1), "wb");
    if (!freopen("NUL", "w", stdout))
        return nullptr;
    return f;
}

inline double cpu_luong() {
    FILETIME a, b, c, d;
    GetThreadTimes(GetCurrentThread(), &a, &b, &c, &d);
    auto f = [](const FILETIME &x) { return ((double)x.dwHighDateTime * 4294967296.0 + x.dwLowDateTime) * 1e-7; };
    return f(c) + f(d);
}
#else
#include <ctime>
#include <unistd.h>

inline FILE *tach_stdout() {
    fflush(stdout);
    FILE *f = fdopen(dup(1), "wb");
    if (!freopen("/dev/null", "w", stdout))
        return nullptr;
    return f;
}

inline double cpu_luong() {
    timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}
#endif

// Một giá trị JSON, chỉ đủ dùng cho đề bài: không hiểu ký tự viết dạng \uXXXX.
struct Json {
    enum Kieu { RONG, LOGIC, SO, CHU, MANG, DOI_TUONG } k = RONG;

    double so = 0; // số, hoặc 0/1 nếu là LOGIC
    std::string chu;
    vector<Json> m;          // phần tử của mảng, hoặc giá trị của đối tượng
    vector<std::string> ten; // khóa của đối tượng, song song với m

    const Json *lay(const char *t) const {
        if (k == DOI_TUONG)
            for (size_t i = 0; i < ten.size(); i++)
                if (ten[i] == t)
                    return &m[i];
        return nullptr;
    }
};

// Bộ đọc JSON trên vùng [p, e). Sai ở đâu ném ngoại lệ ở đó. Số đọc bằng strtod nên chuỗi nguồn phải kết thúc bằng 0.
struct DocJson {
    const char *p, *e;
    int sau = 0;

    [[noreturn]] void loi(const char *s) { throw std::runtime_error(std::string("JSON: ") + s); }

    void trang() {
        while (p < e && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n'))
            p++;
    }

    char nhin() {
        trang();
        if (p >= e)
            loi("het chuoi giua chung");
        return *p;
    }

    void an(char c) {
        if (nhin() != c)
            loi("sai ky tu");
        p++;
    }

    std::string chuoi() {
        an('"');
        std::string s;
        while (true) {
            if (p >= e)
                loi("chuoi khong dong");
            char c = *p++;
            if (c == '"')
                return s;
            if (c != '\\') {
                s += c;
                continue;
            }
            if (p >= e)
                loi("chuoi khong dong");
            c = *p++;
            s += c == 'n' ? '\n' : c == 't' ? '\t' : c;
        }
    }

    Json gia_tri() {
        // Chặn độ lồng để dữ liệu hỏng không làm tràn ngăn xếp.
        if (++sau > 32)
            loi("long qua sau");
        Json j;
        char c = nhin();
        if (c == '{') {
            p++;
            j.k = Json::DOI_TUONG;
            if (nhin() == '}')
                p++;
            else
                while (true) {
                    j.ten.push_back((trang(), chuoi()));
                    an(':');
                    j.m.push_back(gia_tri());
                    if (nhin() == ',') {
                        p++;
                        continue;
                    }
                    an('}');
                    break;
                }
        } else if (c == '[') {
            p++;
            j.k = Json::MANG;
            if (nhin() == ']')
                p++;
            else
                while (true) {
                    j.m.push_back(gia_tri());
                    if (nhin() == ',') {
                        p++;
                        continue;
                    }
                    an(']');
                    break;
                }
        } else if (c == '"') {
            j.k = Json::CHU;
            j.chu = chuoi();
        } else if (c == 't' || c == 'f' || c == 'n') {
            const char *w = c == 't' ? "true" : c == 'f' ? "false" : "null";
            size_t n = strlen(w);
            if ((size_t)(e - p) < n || strncmp(p, w, n))
                loi("tu la");
            p += n;
            j.k = c == 'n' ? Json::RONG : Json::LOGIC;
            j.so = c == 't';
        } else {
            char *q;
            j.k = Json::SO;
            j.so = strtod(p, &q);
            if (q == p || !std::isfinite(j.so))
                loi("so sai");
            p = q;
        }
        sau--;
        return j;
    }
};

// Kho sơ đồ chờ báo ra ngoài. Các luồng tính chỉ nộp vào kho, một luồng riêng ghi ra theo nhịp, nên nơi nhận đọc chậm không làm chậm việc tính.
struct Dong {
    // Sơ đồ ngắn nhất đang có của một tổ hợp bộ. moi: chưa báo; cong: giây CPU đã bỏ ra; da_bao: giá trị cong lần báo trước; lan_ghi: lúc báo trước.
    struct Muc {
        vector<Mieng> M;
        TheXep T;
        bool co = false, moi = false;
        double cong = 0, da_bao = -1, lan_ghi = -1e9;
    };

    bool bat = false; // đang chạy chế độ --dong; tắt thì các hàm nộp không làm gì
    FILE *f = nullptr;
    const DeBai *de = nullptr;
    const Kho *K = nullptr;
    double ban = 1e300;                     // chiều dài bàn cắt, mm
    int nco = 0;                            // số cỡ trong đề gửi vào, kể cả cỡ không đặt
    vector<int> co_goc, ct_goc;             // chỉ số trong đề gửi vào của từng cỡ, từng chi tiết
    std::mutex kh, kh_ra;                   // kh giữ dữ liệu bên dưới; kh_ra giữ thứ tự ghi
    std::map<vector<int>, Muc> m;           // khóa: số bộ từng cỡ
    vector<std::pair<int, vector<int>>> kd; // kế hoạch trọn đơn ít vải nhất đang có: {số lớp, số bộ từng cỡ}
    bool kd_moi = false;

    // Giờ của đồng hồ chỉ tiến, giây.
    static double that() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

    // 17 chữ số có nghĩa: đọc lại ra đúng số thực kép ban đầu. Cộng 0.0 để -0 thành 0.
    static std::string so(double x) {
        char b[40];
        snprintf(b, 40, "%.17g", x + 0.0);
        return b;
    }

    // Cộng giây CPU vừa bỏ ra cho tổ hợp r.
    void cong(const vector<int> &r, double giay) {
        if (!bat)
            return;
        std::lock_guard<std::mutex> l(kh);
        m[r].cong += giay;
    }

    // Nộp một thế xếp đã qua kiểm tra. Chỉ giữ khi ngắn hơn bản đang có; sơ đồ từ hai bộ trở lên mà dài hơn bàn cắt thì bỏ.
    void nop(const vector<int> &r, const vector<Mieng> &M, const TheXep &T) {
        if (!bat)
            return;
        int u = 0;
        for (int x : r)
            u += x;
        if (u > 1 && T.L > ban)
            return;
        std::lock_guard<std::mutex> l(kh);
        Muc &q = m[r];
        if (q.co && T.L >= q.T.L - 1e-7)
            return;
        q.M = M;
        q.T = T;
        q.co = q.moi = true;
    }

    void ke_hoach(const vector<std::pair<int, vector<int>>> &k) {
        std::lock_guard<std::mutex> l(kh);
        kd = k;
        kd_moi = true;
    }

    // Dựng dòng JSON của một sơ đồ. Đổi vị trí từ tâm hộp bao về gốc tọa độ của đề, mép trái sơ đồ là x = 0.
    std::string dong(const vector<int> &r, const Muc &q) const {
        double x0 = 1e300, x1 = -1e300;
        for (size_t i = 0; i < q.M.size(); i++) {
            double w = K->L[q.M[i].loai].w2;
            x0 = std::min(x0, q.T.x[i] - w);
            x1 = std::max(x1, q.T.x[i] + w);
        }
        vector<int> s(nco, 0);
        for (size_t i = 0; i < r.size(); i++)
            s[co_goc[i]] = r[i];
        std::string z = "{\"event\":\"marker\",\"sets\":[";
        for (int i = 0; i < nco; i++)
            z += (i ? "," : "") + std::to_string(s[i]);
        z += "],\"length\":" + so(x1 - x0) + ",\"work\":" + so(q.cong) + ",\"at\":[";
        for (size_t i = 0; i < q.M.size(); i++) {
            const Loai &l = K->L[q.M[i].loai];
            int c = q.T.r[i] ? 1 : 0;
            double sg = c ? -1 : 1;
            z += (i ? ",[" : "[") + std::to_string(ct_goc[l.chi_so]) + "," + std::to_string(q.M[i].bo + 1) + "," + so(q.T.x[i] - sg * l.cx - x0) + "," +
                 so(q.T.y[i] - sg * l.cy) + "," + std::to_string(c) + "]";
        }
        return z + "]}\n";
    }

    // Ghi ra những gì mới, mỗi tổ hợp cách nhau ít nhất 1 giây để không ngập dòng. het: lần ghi cuối, ghi cả mục chỉ đổi số giây công.
    void nhip(bool het) {
        std::string z;
        double t = that();
        {
            std::lock_guard<std::mutex> l(kh);
            for (auto &[r, q] : m)
                if (q.co && (q.moi ? het || t - q.lan_ghi >= 1 : het && q.cong != q.da_bao)) {
                    z += dong(r, q);
                    q.moi = false;
                    q.lan_ghi = t;
                    q.da_bao = q.cong;
                }
            // Kế hoạch ghi sau các sơ đồ của nó, để nơi gọi nhận kế hoạch là đã có đủ sơ đồ.
            if (kd_moi) {
                kd_moi = false;
                z += "{\"event\":\"plan\",\"markers\":[";
                bool dau = true;
                for (auto &[n, r] : kd) {
                    vector<int> s(nco, 0);
                    for (size_t i = 0; i < r.size(); i++)
                        s[co_goc[i]] = r[i];
                    z += (dau ? "[" : ",[") + std::to_string(n) + ",[";
                    dau = false;
                    for (int i = 0; i < nco; i++)
                        z += (i ? "," : "") + std::to_string(s[i]);
                    z += "]]";
                }
                z += "]}\n";
            }
        }
        if (het)
            z += "{\"event\":\"done\"}\n";
        if (!z.empty()) {
            fwrite(z.data(), 1, z.size(), f);
            fflush(f);
        }
    }

    // Ghi nốt, báo xong rồi tắt tiến trình ngay, không đợi các luồng tính. Giữ khóa ghi tới khi tắt nên không có dòng nào sau "done".
    [[noreturn]] void ket() {
        kh_ra.lock();
        nhip(true);
        TerminateProcess(GetCurrentProcess(), 0);
        std::abort();
    }

    // Báo lỗi dạng JSON rồi thoát với mã 1.
    [[noreturn]] void loi(const std::string &s) {
        std::string z = "{\"event\":\"error\",\"message\":\"";
        for (char c : s)
            if (c == '"' || c == '\\') {
                z += '\\';
                z += c;
            } else if ((unsigned char)c >= 32)
                z += c;
        z += "\"}\n";
        kh_ra.lock();
        fwrite(z.data(), 1, z.size(), f);
        fflush(f);
        TerminateProcess(GetCurrentProcess(), 1);
        std::abort();
    }

    // Mở hai luồng phụ: một luồng ghi mỗi 100 ms, một luồng đợi stdin đóng để dừng.
    void bat_dau() {
        bat = true;
        std::thread([this]() {
            while (true) {
                {
                    std::lock_guard<std::mutex> l(kh_ra);
                    nhip(false);
                }
                Sleep(100);
            }
        }).detach();
        std::thread([this]() {
            while (fgetc(stdin) != EOF) {
            }
            ket();
        }).detach();
    }
};
