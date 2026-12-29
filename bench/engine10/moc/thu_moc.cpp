// Chương trình thử cho moc.hpp: cùng việc như thu_moc.rs. Dựng không có MOC_BAT thì phải ra đúng chương trình không có mốc.
#ifndef KHONG_MOC
#include "moc.hpp"
#endif
#include <chrono>
#include <cstring>
#include <limits>
#include <thread>
#include <unistd.h>
#include <vector>
static void quay(int ms) {
  const auto t = std::chrono::steady_clock::now();
  while (std::chrono::steady_clock::now() - t < std::chrono::milliseconds(ms)) {}
}
static void viec(bool mai) {
#ifndef KHONG_MOC
  MOC_TRONG_LOI("chinh", SETUP);
#endif
  quay(20);
  for (;;) {
#ifndef KHONG_MOC
    MOC_THU(d, "chinh", "1", 12.5);
#endif
    for (int i = 0; i < 50; i++) {
#ifndef KHONG_MOC
      MOC_VAO(NEAR);
      MOC_GIA(false);
      MOC_GIA(true);
#endif
      quay(1);
#ifndef KHONG_MOC
      { MOC_TRONG(REAL_EDGES); MOC_DEM(REAL_CHECKS, 1); }
      MOC_DOI(4, 2, 2, 1, 0);
#endif
    }
#ifndef KHONG_MOC
    MOC_DEM(ROUNDS, 1);
    MOC_VAO(PLAN);
    MOC_SO(d, "con_chong", std::numeric_limits<double>::quiet_NaN());
    MOC_THO(d, "duoc", "true");
#endif
    if (!mai) return;
  }
}
int main(int n, char** v) {
  const bool mai = n > 1 && !std::strcmp(v[1], "giet");
#ifndef KHONG_MOC
  MOC_MARK("read", "read");
  MOC_ROUTE("bo_lenh", "a\"vx2\\");
  MOC_DONG(g, "nest");
  MOC_CHU(g, "ai", "chinh");
  MOC_SO(g, "bo", 3);
  MOC_SO(g, "dai1", 99.5);
  MOC_THO(g, "phoi", "[[\"M\",3]]");
#endif
  std::vector<std::thread> l;
  for (int i = 0; i < 3; i++) l.emplace_back(viec, mai);
  for (auto& t : l) t.join();
  {
#ifndef KHONG_MOC
    MOC_TRONG_LOI("phu", LP);
#endif
    quay(5);
  }
#ifndef KHONG_MOC
  MOC_XONG(g);
  MOC_DONG(p, "plan");
  MOC_CHU(p, "from", "thu");
  MOC_SO(p, "vai_mm", 1.5);
  MOC_XONG(p);
  for (double dai : {50., 60., 40., 1e18}) MOC_SO_DO(7, dai);
  MOC_X("rieng", ",\"a\":[1,2]");
  MOC_MARK("exit", "idle");
  MOC_XA();
#endif
  _exit(0);
}
