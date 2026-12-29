// Bộ xếp một sơ đồ. Đọc yêu cầu JSON, in ra từng dòng JSON: mỗi lần tìm được sơ đồ ngắn hơn và một dòng kết thúc.
//   nest yeu_cau.json | nest - (đọc stdin tới hết) | nest --theo (đọc một dòng từ stdin; khi stdin đóng thì dừng sớm và in kết quả đang có,
//   nên chương trình gọi nó đóng stdin là dừng, và nó bị tắt đột ngột thì bộ xếp cũng tự dừng theo)
//   {"W":1500,"seconds":30,"threads":4,"seed":1,"types":[{"vertices":[[x,y],...]}],
//    "items":[{"type":0,"rots":3,"locked":0,"at":[tx,ty,r]}]}
// rots: 1 = chỉ 0°, 2 = chỉ 180°, 3 = cả hai. Vị trí trả về (và "at") là [tx, ty, r, dy]: Q = T + P nếu r = 0, Q = T - P nếu r = 1;
// dy là phần khổ nới bên trong bộ xếp, chỉ cần gửi lại khi xếp tiếp.
#include <cstdio>
#include <fstream>
#include <iostream>
#include <sstream>
#include "../../legacy/solver/json.hpp"
#include "search.hpp"

static std::atomic<bool> stop{false};

int main(int argc, char** argv) try {
    const auto t0 = Clock::now();
    std::stringstream ss;
    const bool follow = argc > 1 && std::string(argv[1]) == "--theo";
    if (follow) {
        std::string line;
        std::getline(std::cin, line);
        ss << line;
        std::thread([] { while (std::cin.get() != EOF) {} stop = true; }).detach();
    } else if (argc > 1 && std::string(argv[1]) != "-") {
        std::ifstream f(argv[1], std::ios::binary);
        if (!f) throw std::runtime_error("không mở được tệp yêu cầu");
        ss << f.rdbuf();
    } else ss << std::cin.rdbuf();
    const Json j = Json::parse(ss.str());
    Problem pb;
    pb.W = j["W"].num;
    const double seconds = j.has("seconds") ? j["seconds"].num : 30;
    const int threads = std::max(1, j.has("threads") ? int(j["threads"].num) : 1);
    auto finite = [](double v) { if (!std::isfinite(v)) throw std::runtime_error("yêu cầu có số không hợp lệ"); return v; };
    if (finite(pb.W) <= 0 || finite(seconds) < 0) throw std::runtime_error("yêu cầu có số không hợp lệ");
    const double fit = j.has("fit") ? j["fit"].num : 0;  // chiều dài bàn: chỉ dùng để ép sát sơ đồ dài hơn bàn vài phần nghìn mm
    const uint64_t seed = j.has("seed") ? uint64_t(j["seed"].num) : 1;
    for (auto& t : j["types"].arr) {
        Poly v;
        for (auto& q : t["vertices"].arr) v.push_back({finite(q.arr.at(0).num), finite(q.arr.at(1).num)});
        pb.piece.push_back(makePiece(v, envd("SIMP", 2e-4)));
        if (2 * pb.piece.back().hh > pb.W + 0.01) throw std::runtime_error("chi tiết cao hơn khổ vải");
    }
    bool warm = !j["items"].arr.empty();
    std::vector<double> lift;
    for (auto& it : j["items"].arr) {
        const int t = int(it["type"].num);
        if (t < 0 || t >= int(pb.piece.size())) throw std::runtime_error("yêu cầu có loại chi tiết không tồn tại");
        const Piece& s = pb.piece.at(t);
        pb.type.push_back(t);
        const int rots = it.has("rots") ? int(it["rots"].num) : 3;
        if (rots < 1 || rots > 3) throw std::runtime_error("yêu cầu có góc không hợp lệ");
        pb.rots.push_back(uint8_t(rots));
        pb.locked.push_back(it.has("locked") && it["locked"].num != 0);
        Pos p;
        lift.push_back(NAN);
        if (it.has("at")) { auto& a = it["at"].arr; p.r = int(a.at(2).num); if (a.size() > 3) lift.back() = finite(a[3].num);
            if (p.r != 0 && p.r != 1) throw std::runtime_error("yêu cầu có góc không hợp lệ");
            const double sg = p.r ? -1 : 1;
            p.x = finite(a.at(0).num) + sg * s.c.x; p.y = finite(a.at(1).num) + sg * s.c.y;
            if (!(rots >> p.r & 1)) { if (pb.locked.back()) throw std::runtime_error("chi tiết bị khóa ở góc không được phép"); p.r ^= 1; }
        }
        else { warm = false; if (pb.locked.back()) throw std::runtime_error("chi tiết bị khóa phải có vị trí"); }
        pb.init.push_back(p);
    }
    for (auto& p : pb.piece) pb.W = std::max(pb.W, 2 * p.hh);  // cao hơn khổ trong mức sai số của đề
    bool anyLocked = false;
    for (auto l : pb.locked) anyLocked |= l != 0;
    const double room = anyLocked ? 0 : Settle::mark(pb);
    const Settle settle{pb};
    // Vị trí đọc lại từ file kết quả không có dy: nới chiều ngang khổ theo tỉ lệ, bước gỡ chồng lo phần còn thiếu.
    if (room > 0) for (int i = 0; i < pb.N(); i++) pb.init[i].y += std::isnan(lift[i]) ? pb.init[i].y * room / pb.W : lift[i];
    pb.prepare();
    pb.nfp.build(pb.piece, threads);
    if (anyLocked) {
        Layout a;
        a.init(pb, pb.init, 1e7);
        for (int i = 0; i < pb.N(); i++) {
            if (!pb.locked[i]) continue;
            const Piece& s = pb.piece[pb.type[i]];
            const Pos& p = pb.init[i];
            if (p.x < s.hw - 0.01 || p.y < s.hh - 0.01 || p.y > pb.W - s.hh + 0.01) throw std::runtime_error("chi tiết bị khóa nằm ngoài khổ vải");
            for (int k = i + 1; k < pb.N(); k++) if (pb.locked[k] && a.pairLoss(i, p, k) > 0 && overlap(pb, p, pb.init[k], i, k) > 0.01) throw std::runtime_error("các chi tiết bị khóa đang chồng lên nhau");
        }
    }
    std::printf("{\"event\":\"ready\",\"t\":%.3f,\"pieces\":%d,\"types\":%zu}\n", since(t0), pb.N(), pb.piece.size());
    std::fflush(stdout);
    auto dump = [&](const char* ev, double l, const std::vector<Pos>& p) {
        std::string o;
        std::vector<Pos> q = p;
        settle(q);
        l = settle.tighten(q, l, fit);
        char b[160];
        std::snprintf(b, sizeof b, "{\"event\":\"%s\",\"t\":%.3f,\"length\":%.10f,\"efficiency\":%.5f,\"at\":[", ev, since(t0), l, 100 * pb.area / (l * pb.W));
        o = b;
        for (int i = 0; i < pb.N(); i++) {
            const Piece& s = pb.piece[pb.type[i]];
            const double sg = p[i].r ? -1 : 1;
            std::snprintf(b, sizeof b, "%s[%.10f,%.10f,%d,%.10f]", i ? "," : "", q[i].x - sg * s.c.x, q[i].y - sg * s.c.y, p[i].r, p[i].y - q[i].y);
            o += b;
        }
        o += "]";
        std::fputs(o.c_str(), stdout);
    };
    if (pb.N() == 0) throw std::runtime_error("sơ đồ không có chi tiết nào");
    auto st = makeStages(pb, seconds, warm);
    Shared& sh = st[0]->sh;
    sh.report = [&](double l, const std::vector<Pos>& p) { dump("best", l, p); std::puts("}"); std::fflush(stdout); };
    if (room > 0) sh.usable = [&](const std::vector<Pos>& p) { auto q = p; return settle(q); };
    if (double l; warm && startValid(pb, l)) sh.offer(l, pb.init);  // bản đưa vào đã dùng được thì không bao giờ trả về bản dài hơn, cũng không báo lỗi
    try { parallel(threads, [&](int k) { searchThread(st, k, seed * 1000 + k, &stop, t0, warm ? &pb.init : nullptr, threads); }); }
    catch (...) { if (sh.pos.empty()) throw; }  // một luồng hỏng thì vẫn trả kết quả của các luồng khác
    if (sh.pos.empty()) throw std::runtime_error("không tìm được cách xếp hợp lệ");
    uint64_t evals = 0, work = 0;
    for (auto& s : st) { evals += s->sh.evals; work += s->sh.work; }
    dump("done", sh.L, sh.pos);
    std::printf(",\"evals\":%llu,\"work\":%.3f}\n", (unsigned long long)evals, double(work) * 1e-9);
    std::fflush(stdout);
    std::_Exit(0);  // luồng canh stdin có thể còn đang chờ đọc
} catch (const std::exception& e) {
    std::printf("{\"event\":\"error\",\"message\":\"%s\"}\n", e.what());
    std::fflush(stdout);
    std::_Exit(1);
}
