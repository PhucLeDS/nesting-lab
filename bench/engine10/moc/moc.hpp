// Mốc đo cho các lõi C++. Chỉ có trong mã DO; không định nghĩa MOC_BAT thì mọi macro rỗng và chương trình giống hệt bản gốc.
//
// Chỉ đọc đồng hồ và cộng bộ đếm riêng của từng luồng. Không có gì trong engine đọc lại số nào ở đây, không khóa luồng, không gọi
// số ngẫu nhiên, không in ra stdout hay stderr. Mỗi mốc trong engine là một dòng `MOC_…(…);  // measure`. Dạng log: LOG.md.
#pragma once
#ifndef MOC_BAT
#define MOC_MARK(ten, giai_doan)
#define MOC_ROUTE(ten, gia_tri)
#define MOC_VAO(viec)
#define MOC_TRONG(viec)
#define MOC_TRONG_LOI(ai, viec)
#define MOC_DEM(gi, them)
#define MOC_GIA(dung_som)
#define MOC_GIA_N(n)
#define MOC_DOI(...)
#define MOC_DONG(bien, k)
#define MOC_THU(bien, ai, kieu, dai)
#define MOC_SO(bien, ten, gia_tri)
#define MOC_CHU(bien, ten, gia_tri)
#define MOC_THO(bien, ten, gia_tri)
#define MOC_XONG(bien)
#define MOC_X(k, chu)
#define MOC_SO_DO(id, dai)
#define MOC_LAM(...)
#define MOC_XA()
#else
#ifndef MOC_TOI_DA_THU
#define MOC_TOI_DA_THU 20000  // số dòng `try` một tiến trình ghi riêng trước khi gộp; lõi sống ngắn thì dung.sh đặt nhỏ hơn
#endif
#ifndef MOC_NHIP_GHI
#define MOC_NHIP_GHI 2000000000  // nhịp đồng hồ giữa hai lần ghi số cộng dồn, cỡ 0,8 giây; lõi hay bị giết sau một hai giây thì đặt nhỏ hơn
#endif
#include <fcntl.h>
#include <sys/times.h>
#include <time.h>
#include <unistd.h>
#include <x86intrin.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <mutex>
#include <string>
#include <type_traits>

namespace moc {
// Mỗi luồng luôn ở đúng một việc. 13 việc chung, `cho` (ngoài mọi đoạn được đo), rồi việc riêng của các engine.
enum Viec { SETUP, MEASURE_ALL, ROUND, ORDER, NEAR, ANYWHERE, COARSE, FINE, PLACE, REWEIGH, REAL_EDGES, RESTORE, PLAN, CHO, LP, NFP, SYNC,
            PAIRS, DISRUPT, PUSH, GRAVITY, SLIDE, FUSE, SYMMETRY, SMOOTH, PATCH, POLISH, WHOLE, QP, ANNEAL, SEGMENT, ROWS, BUILD, OTHER, VIEC };
inline constexpr const char* TEN[VIEC] = {
    "setup", "measure_all", "round", "order", "near", "anywhere", "coarse", "fine", "place", "reweigh", "real_edges", "restore",
    "plan", "cho", "lp", "nfp", "sync", "pairs", "disrupt", "push", "gravity", "slide", "fuse", "symmetry", "smooth", "patch", "polish",
    "whole", "qp", "anneal", "segment", "rows", "build", "other"};
enum Dem { CUT_SHORT, MOVES, MOVED, ROUNDS, REAL_CHECKS, REAL_FAILED, PAIRS_BUILT, LINES, QP_THU, QP_DUOC, THU_GOP, THU_GOP_MS, DEM };
inline constexpr const char* TEN_DEM[DEM] = {"cut_short", "moves", "moved", "rounds", "real_checks", "real_failed", "pairs_built",
                                              "lines", "qp", "qp_ok", "thu_gop", "thu_gop_ms"};
inline constexpr int LOI = 4;                 // số lõi khác nhau trong một tiến trình
inline constexpr uint32_t TOI_DA_THU = MOC_TOI_DA_THU;
inline constexpr uint64_t MOT_GIAY = MOC_NHIP_GHI;

inline double dong_ho(clockid_t c) {
  timespec t;
  clock_gettime(c, &t);
  return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

struct Goc {
  double ms, luc;
  uint64_t nhip;
  int tep = -1;
  Goc() {
    timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    const char* t0 = std::getenv("MOC_T0");
    const int64_t nay = t.tv_sec * 1000000000LL + t.tv_nsec;
    ms = t0 ? (nay - std::strtoll(t0, nullptr, 10)) / 1e6 : 0;
    luc = dong_ho(CLOCK_MONOTONIC);
    nhip = __rdtsc();
    const char* thu_muc = std::getenv("MOC_DIR");
    char duong[4096], dau[4400];
    const ssize_t n = readlink("/proc/self/exe", duong, sizeof duong - 1);
    if (!thu_muc || n <= 0) return;
    duong[n] = 0;
    std::string ten(duong);
    ten = ten.substr(ten.rfind('/') + 1);
    const int pid = getpid();
    tep = open((std::string(thu_muc) + "/" + ten + "-" + std::to_string(pid) + ".jsonl").c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    ghi(std::string(dau, std::snprintf(dau, sizeof dau, "{\"k\":\"dau\",\"t\":%.3f,\"ten\":\"%s\",\"pid\":%d}\n", ms, ten.c_str(), pid)));
  }
  // Một lần gọi hệ thống cho mỗi lần ghi: tiến trình bị giết thì những dòng đã ghi vẫn còn.
  void ghi(const std::string& s) const {
    if (tep >= 0) [[maybe_unused]] ssize_t n = write(tep, s.data(), s.size());
  }
};
// Không bao giờ hủy: luồng và hàm hủy khác còn ghi được tới phút cuối.
inline Goc& goc() {
  static Goc* g = new Goc;
  return *g;
}
inline double gio() { return goc().ms + dong_ho(CLOCK_MONOTONIC) - goc().luc; }

inline std::string so(double v, const char* dang = "%.6g") {
  char b[64];
  return std::isfinite(v) ? std::string(b, std::snprintf(b, sizeof b, dang, v)) : "null";
}
template <class T>
std::string so_json(T v) {
  if constexpr (std::is_integral_v<T> || std::is_enum_v<T>) return std::to_string((long long)v);
  else return so((double)v, "%.9g");
}
inline std::string chu_json(std::string s) {
  for (char& c : s)
    if ((unsigned char)c < 32 || c == '"' || c == '\\') c = ' ';
  return "\"" + s + "\"";
}

inline std::atomic<uint32_t> so_luong{0}, so_thu{0};
inline std::mutex khoa_loi;
inline const char* ten_loi[LOI] = {"", "", "", ""};
inline int so_loi = 0;
inline int loi_ten(const char* ai) {
  std::lock_guard<std::mutex> k(khoa_loi);
  for (int i = 0; i < so_loi; i++)
    if (std::string(ten_loi[i]) == ai) return i;
  if (so_loi < LOI) ten_loi[so_loi++] = ai;
  return so_loi - 1;
}

struct Luong {
  int so = -1, loi = 0, viec = CHO;
  uint64_t dau = 0, cuoi = 0, hen = 0;
  uint64_t nhip[LOI][VIEC] = {}, gia[LOI][VIEC] = {}, dem[LOI][DEM] = {};
  double gain[LOI][4] = {};

  // Giờ từ lần đổi việc trước tới bây giờ thuộc về việc cũ.
  void sang(int l, int v) {
    uint64_t t = __rdtsc();
    if (so < 0) {
      goc();
      so = (int)so_luong++;
      dau = cuoi = t;
      hen = t + MOT_GIAY;
    }
    if (t < cuoi) t = cuoi;
    nhip[loi][viec] += t - cuoi;
    cuoi = t;
    loi = l;
    viec = v;
    if (t > hen) chup();
  }
  // Ghi số cộng dồn từ đầu luồng. Người đọc lấy dòng cuối của mỗi luồng.
  __attribute__((noinline, cold)) void chup() {
    hen = cuoi + MOT_GIAY;
    const Goc& g = goc();
    if (so < 0 || g.tep < 0) return;
    const double he = (dong_ho(CLOCK_MONOTONIC) - g.luc) / std::max<double>(1, (double)(__rdtsc() - g.nhip));
    const auto ms = [&](uint64_t t) { return moc::so(g.ms + ((double)t - (double)g.nhip) * he, "%.3f"); };
    const std::string ai = std::to_string(so), t1 = ms(cuoi);
    std::string s = "{\"k\":\"slots\",\"luong\":" + ai + ",\"t0\":" + ms(dau) + ",\"t1\":" + t1 + ",\"ns\":{", phay;
    for (int l = 0; l < LOI; l++)
      for (int v = 0; v < VIEC; v++)
        if (nhip[l][v]) s += phay + "\"" + ten_loi[l] + "." + TEN[v] + "\":" + moc::so(nhip[l][v] * he * 1e6, "%.0f"), phay = ",";
    s += "}}\n";
    for (int l = 0; l < LOI; l++) {
      uint64_t tong = 0, co = 0;
      for (uint64_t n : gia[l]) tong += n;
      for (uint64_t n : dem[l]) co += n;
      if (!tong && !co) continue;
      s += std::string("{\"k\":\"count\",\"ai\":\"") + ten_loi[l] + "\",\"luong\":" + ai + ",\"t\":" + t1 + ",\"prices\":" + std::to_string(tong);
      for (int d = 0; d < DEM; d++)
        if (dem[l][d]) s += std::string(",\"") + TEN_DEM[d] + "\":" + std::to_string(dem[l][d]);
      s += ",\"gain\":[" + moc::so(gain[l][0], "%.3f") + "," + moc::so(gain[l][1], "%.3f") + "," + moc::so(gain[l][2], "%.3f") + "," + moc::so(gain[l][3], "%.3f") + "],\"gia\":{";
      phay = "";
      for (int v = 0; v < VIEC; v++)
        if (gia[l][v]) s += phay + "\"" + TEN[v] + "\":" + std::to_string(gia[l][v]), phay = ",";
      s += "}}\n";
    }
    g.ghi(s);
  }
  ~Luong() {
    if (so < 0) return;
    sang(loi, viec);
    chup();
  }
};
inline thread_local Luong L;

struct Trong {  // tới hết khối thì quay về việc trước đó
  int loi = L.loi, viec = L.viec;
  explicit Trong(int v) { L.sang(L.loi, v); }
  Trong(const char* ai, int v) { L.sang(loi_ten(ai), v); }
  Trong(const Trong&) = delete;
  ~Trong() { L.sang(loi, viec); }
};
inline void dem(int gi, uint64_t them) { L.dem[L.loi][gi] += them; }
inline void gia(bool dung_som) { ++L.gia[L.loi][L.viec], L.dem[L.loi][CUT_SHORT] += dung_som; }
// Một lần dời mảnh: giá chỗ cũ, rồi giá tốt nhất sau từng bước near, anywhere, coarse, fine.
inline void doi(double v0, double v1, double v2, double v3, double v4) {
  dem(MOVES, 1);
  const double all = v0 - v4;
  if (!(all > 0) || !std::isfinite(v0 + v1 + v2 + v3 + v4)) return;
  dem(MOVED, 1);
  double* g = L.gain[L.loi];
  g[0] += (v0 - v1) / all, g[1] += (v1 - v2) / all, g[2] += (v2 - v3) / all, g[3] += (v3 - v4) / all;
}

// Bắt đầu một giai đoạn: read, plan, nest, polish, certify, write, idle.
inline void mark(const char* ten, const char* giai_doan) {
  tms c;
  times(&c);
  const double cpu = double(c.tms_utime + c.tms_stime + c.tms_cutime + c.tms_cstime) / sysconf(_SC_CLK_TCK);
  goc().ghi("{\"k\":\"mark\",\"t\":" + so(gio(), "%.3f") + ",\"ten\":\"" + ten + "\",\"giai_doan\":\"" + giai_doan + "\",\"cpu\":" + so(cpu, "%.2f") + "}\n");
}
inline void route(const char* ten, const std::string& v) {
  goc().ghi("{\"k\":\"route\",\"t\":" + so(gio(), "%.3f") + ",\"ten\":\"" + ten + "\",\"gia_tri\":" + chu_json(v) + "}\n");
}

// Dòng tự do: `chu` là phần trong ngoặc nhọn, bắt đầu bằng dấu phẩy, đã là JSON.
inline void x(const char* k, const std::string& chu) { goc().ghi(std::string("{\"k\":\"") + k + "\",\"t\":" + so(gio(), "%.3f") + chu + "}\n"); }

// Sơ đồ số `id` có bài dài `dai` mm. Chỉ ghi khi ngắn hơn mọi lần trước của sơ đồ đó.
inline void so_do(long long id, double dai) {
  static std::mutex khoa;
  static auto* tot = new std::map<long long, double>;
  if (!(dai < 1e15)) return;
  {
    std::lock_guard<std::mutex> g(khoa);
    auto [o, moi] = tot->try_emplace(id, dai);
    if (!moi && dai >= o->second) return;
    o->second = dai;
  }
  x("so_do", ",\"ai\":" + chu_json(ten_loi[L.loi]) + ",\"id\":" + std::to_string(id) + ",\"dai\":" + so_json(dai));
}

// Một dòng log mở ở đây và ghi khi ra khỏi khối, dù ra bằng lối nào.
struct Dong {
  const char* k;
  double t0 = gio();
  std::string chu;
  bool thu = false, xong = false;
  uint64_t vong = 0, doi_ = 0;
  explicit Dong(const char* k) : k(k) {}
  Dong(const char* ai, const std::string& kieu, double dai) : k("try"), thu(true), vong(L.dem[L.loi][ROUNDS]), doi_(L.dem[L.loi][MOVES]) {
    chu = ",\"ai\":" + chu_json(ai) + ",\"kieu\":" + chu_json(kieu) + ",\"dai\":" + so_json(dai);
  }
  Dong(const Dong&) = delete;
  void them(const char* ten, const std::string& v) { chu += std::string(",\"") + ten + "\":" + v; }
  void dong() {
    if (xong) return;
    xong = true;
    const double t1 = gio();
    if (thu) {
      if (so_thu++ >= TOI_DA_THU) {
        dem(THU_GOP, 1), dem(THU_GOP_MS, uint64_t(t1 - t0));
        return;
      }
      them("rounds", std::to_string(L.dem[L.loi][ROUNDS] - vong)), them("moves", std::to_string(L.dem[L.loi][MOVES] - doi_));
    }
    L.sang(L.loi, L.viec);
    goc().ghi(std::string("{\"k\":\"") + k + "\",\"t0\":" + so(t0, "%.3f") + ",\"t1\":" + so(t1, "%.3f") + ",\"luong\":" + std::to_string(L.so) + chu + "}\n");
  }
  ~Dong() { dong(); }
};
}  // namespace moc

#define MOC_NOI2(a, b) a##b
#define MOC_NOI(a, b) MOC_NOI2(a, b)
#define MOC_MARK(ten, giai_doan) moc::mark(ten, giai_doan)
#define MOC_ROUTE(ten, gia_tri) moc::route(ten, gia_tri)
#define MOC_VAO(viec) moc::L.sang(moc::L.loi, moc::viec)
#define MOC_TRONG(viec) moc::Trong MOC_NOI(moc_trong_, __LINE__)(moc::viec)
#define MOC_TRONG_LOI(ai, viec) moc::Trong MOC_NOI(moc_trong_, __LINE__)(ai, moc::viec)
#define MOC_DEM(gi, them) moc::dem(moc::gi, them)
#define MOC_GIA(dung_som) moc::gia(dung_som)
#define MOC_GIA_N(n) (moc::L.gia[moc::L.loi][moc::L.viec] += (n))
#define MOC_DOI(...) moc::doi(__VA_ARGS__)
#define MOC_DONG(bien, k) moc::Dong bien(k)
#define MOC_THU(bien, ai, kieu, dai) moc::Dong bien(ai, std::string(kieu), dai)
#define MOC_SO(bien, ten, gia_tri) bien.them(ten, moc::so_json(gia_tri))
#define MOC_CHU(bien, ten, gia_tri) bien.them(ten, moc::chu_json(gia_tri))
#define MOC_THO(bien, ten, gia_tri) bien.them(ten, gia_tri)
#define MOC_XONG(bien) bien.dong()
#define MOC_X(k, chu) moc::x(k, chu)
#define MOC_SO_DO(id, dai) moc::so_do(id, dai)
#define MOC_LAM(...) __VA_ARGS__
#define MOC_XA() (moc::L.sang(moc::L.loi, moc::L.viec), moc::L.chup())
#endif
