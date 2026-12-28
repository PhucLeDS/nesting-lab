#!/usr/bin/env python3
"""phan_tich.py LOGS.tar.gz THU_MUC_RA

Đọc log của plan_engine_doi_4cpu và trả lời: engine của đội mất vải ở đâu, tốn giờ ở đâu, giai đoạn nào
mạnh, giai đoạn nào yếu. Cách tính và ngưỡng nằm trong LUAT_DOC.md, viết trước khi chạy.

Ghi ra: PHAN_TICH.md, tung_file.csv (mỗi file một dòng), tung_luong.csv (mỗi việc tìm kiếm một dòng),
duong_hoi_tu.csv (chiều dài khối theo giờ của từng file), tong_hop.json (mọi con số trong báo cáo).
Chỉ dùng thư viện chuẩn của Python.
"""
import csv
import json
import math
import re
import statistics as st
import sys
import tarfile
from collections import Counter, defaultdict
from pathlib import Path

BUDGET_S = 110.0  # --time của lệnh vòng loại
SLOTS = ["setup", "measure_all", "round", "order", "near", "anywhere", "coarse", "fine", "place", "reweigh",
         "real_edges", "restore", "plan"]
SLOT_VI = dict(setup="lập và dọn việc", measure_all="đo lại mọi cặp", round="chọn mảnh và thứ tự",
               order="tính giá chỗ cũ", near="thử 40 chỗ gần", anywhere="thử 80 chỗ khắp nơi",
               coarse="dò xuống từ 3 chỗ tốt nhất", fine="dò tinh chỗ tốt nhất", place="đặt mảnh, đo lại",
               reweigh="cập nhật mức phạt", real_edges="kiểm cạnh thật", restore="quay lại thế tốt nhất",
               plan="rút ngắn, chia sẻ")
MODE_VI = {0: "mở đầu: gỡ sạch lần đầu", 1: "rút nhanh 1%", 2: "tìm rộng 0,1%", 3: "ép tinh"}
GRID = [x / 20 for x in range(1, 21)]
PHASES = [("read", "đọc đề"), ("shelf", "xếp dải"), ("tiles", "viên"), ("period", "chuẩn bị khối"),
          ("cell_search", "tìm khối"), ("ends", "hai đầu, vòng ngắn"), ("ends_long", "hai đầu, vòng dài"),
          ("ends_done", "dựng và kiểm dải"), ("squeeze", "nén"), ("squeeze_end", "ghi bài")]


# ------------------------------------------------------------------ đọc log

def load(path):
    rows, debug, plan = {}, {}, None
    with tarfile.open(path) as tar:
        for m in tar:
            if ".interrupted" in m.name or not m.isfile():
                continue
            part = m.name.split("/")
            if part[-1] == "row.json":
                r = json.load(tar.extractfile(m))
                key = r["file"], r["code"]
                assert key not in rows, f"{key} có hai lần"
                rows[key] = r
            elif part[-1] == "stderr.txt" and part[-2] == "GOC":
                text = tar.extractfile(m).read().decode("utf-8", "replace")
                hit = re.search(r"period period_mm=([\d.]+) ends=\[([-\d.]+),([-\d.]+)\] fit=(\d+)", text)
                debug[part[-3]] = [float(x) for x in hit.groups()] if hit else None
            elif part[-1] == "meta.json" and plan is None:
                plan = json.load(tar.extractfile(m))["plan"]
    return rows, debug, plan


# ------------------------------------------------------------------ hình học của dải

def cut(p, sets, fronts, m):
    """Chiều dài dải m bộ, đúng như hàm cut trong src/period/mod.rs."""
    middle = 0.5 * p * (m - 2 * sets)
    return min(fronts[h] + middle + fronts[(h + m) % 2] for h in (0, 1))


def most(p, sets, fronts, length):
    """Số bộ nhiều nhất vừa chiều dài này. 0 nếu hai đầu đã dài hơn tấm."""
    m = 2 * sets
    if cut(p, sets, fronts, m) > length:
        return 0
    while cut(p, sets, fronts, m + 1) <= length:
        m += 1
    return m


def with_period(p, q, sets, fronts):
    """Hai đầu khi chu kỳ đổi từ p sang q mà phần dư của mỗi đầu giữ nguyên."""
    return [f + 0.5 * sets * (q - p) for f in fronts]


# ------------------------------------------------------------------ một lượt chạy

def study(row):
    """Mọi con số của một lượt DO. Độ dài tính bằng mm, giờ tính bằng giây."""
    log = row["stats"]["log"]
    out = dict(file=row["file"], n=row["n"], set_area=row["set_area_mm2"], sheet=row["sheet_mm2"],
               wall_s=row["wall_ms"] / 1000, peak_mb=row["stats"].get("peak_mb"))
    assert row["stats"]["schema"] == "measure-1"
    res = row["stats"]["outcome"]
    out.update(log_n=res["n"], shelf_n=res["shelf_n"], tile_n=res["tile_n"], best_s=res["best_ms"] / 1000)
    steps = [(p, n) for p, n, _ in res["trace"]]
    out["source"] = next((p for p, n in steps if n == res["n"]), "?")

    pieces = log.get("pieces") or []
    if pieces:
        q = sum(x[0] for x in pieces)
        out.update(pieces=q, types=len(pieces), biggest=max(x[2] for x in pieces) / row["set_area_mm2"],
                   convex=sum(x[0] * x[2] for x in pieces) / sum(x[0] * x[3] for x in pieces),
                   slender=st.median(x[4] / max(x[5], 1e-9) for x in pieces for _ in range(x[0])),
                   circles=sum(x[0] for x in pieces if x[1] == 0) / q)

    # Giờ của từng giai đoạn: từ mốc này tới mốc sau. Không giai đoạn nào bị bỏ sót.
    at = {name: (t / 1000, cpu) for name, t, cpu in log["marks"]}
    end = at["exit"][0]
    names = [k for k, _ in PHASES if k in at]
    for k, key in enumerate(names):
        a, b = at[key], at[names[k + 1]] if k + 1 < len(names) else at["exit"]
        out[f"s_{key}"] = b[0] - a[0]
        if a[1] is not None and b[1] is not None:
            out[f"cpu_{key}"] = b[1] - a[1]
    out["s_start"] = at[names[0]][0]
    out["s_idle"] = BUDGET_S - end
    out["s_sum"] = out["s_start"] + sum(out[f"s_{k}"] for k in names) + out["s_idle"]

    jobs = log["jobs"]
    life = sum(j["until_ms"] - j["from_ms"] for j in jobs) * 1e6
    out["closed"] = sum(sum(j["ns"]) for j in jobs) / life if life else None

    cells = [j for j in jobs if j["kind"] == "cell"]
    found = next((x for x in log["period"] if "period_mm" in x), None)
    fit = next((x for x in log["period"] if "fit" in x), None)
    out["has_period"] = bool(found and fit)
    if not out["has_period"]:
        return out, cells, jobs
    p, sets, fronts, high = found["period_mm"], found["sets_per_end"], found["fronts"], found["height"]
    sheet_l, area, n = row["sheet_mm2"] / high, row["set_area_mm2"], row["n"]
    for m, length in fit["lengths"]:
        assert abs(cut(p, sets, fronts, m) - length) < 1e-6, (row["file"], m)
    extra = [f - 0.5 * sets * p for f in fronts]
    out.update(period_mm=p, density=2 * area / (p * high), sets_per_end=sets, extra0=extra[0], extra1=extra[1],
               fit=fit["fit"])

    # Vải mất ở đâu. Ba phần cộng lại đúng bằng vải thừa của tấm.
    strip = cut(p, sets, fronts, n)
    out.update(lost_holes=n * (0.5 * p * high - area), lost_ends=(strip - 0.5 * n * p) * high,
               lost_rest=(sheet_l - strip) * high)
    out["lost_error"] = out["lost_holes"] + out["lost_ends"] + out["lost_rest"] - (row["sheet_mm2"] - n * area)

    # Hai đầu: cắt thẳng, sau vòng ngắn, sau vòng dài.
    def after(kinds):
        best = [None, None]
        for e in log["ends"]:
            for v in [e["start"]] * (e["kind"] == "short") + [e["front"]] * (e["kind"] in kinds):
                if v is not None and (best[e["half"]] is None or v < best[e["half"]]):
                    best[e["half"]] = v
        return best if None not in best else fronts
    plain, short = after(()), after(("short",))
    out["ends_tried"] = len(log["ends"])
    out["ends_better"] = sum(e["front"] is not None and e["front"] < e["start"] for e in log["ends"])
    m = max(n, 2 * sets)
    out.update(mm_ends_short=cut(p, sets, plain, m) - cut(p, sets, short, m),
               mm_ends_long=cut(p, sets, short, m) - cut(p, sets, fronts, m))

    out.update(soft_ends_short=out["mm_ends_short"] / (0.5 * p), soft_ends_long=out["mm_ends_long"] / (0.5 * p))

    # Mỗi giai đoạn đem lại bao nhiêu bộ. Cộng lại đúng bằng số bộ cuối.
    chain = [res["shelf_n"], res["tile_n"], most(p, sets, plain, sheet_l), most(p, sets, short, sheet_l),
             most(p, sets, fronts, sheet_l), n]
    for k in range(1, 5):
        chain[k] = max(chain[k], chain[k - 1])
    out.update({f"sets_{k}": chain[i + 1] - chain[i] for i, k in
                enumerate(("tiles", "cell", "ends_short", "ends_long", "squeeze"))})
    base = chain[4]
    out["n_before_squeeze"] = base
    out["loss_no_tiles"] = base - max(res["shelf_n"], most(p, sets, fronts, sheet_l))

    # Nếu … thì thêm bao nhiêu bộ, chưa tính nén.
    ideal = 2 * area / high

    def shorter(share):
        q = p - share * (p - ideal)
        return most(q, sets, with_period(p, q, sets, fronts), sheet_l)
    out["if_holes_10"] = shorter(0.1) - base if shorter(0.1) > base else 0
    out["if_period_1"] = max(0, most(0.99 * p, sets, with_period(p, 0.99 * p, sets, fronts), sheet_l) - base)

    def ends(share):
        f = [0.5 * sets * p + (x if x < 0 else x * (1 - share)) for x in extra]
        return max(0, most(p, sets, f, sheet_l) - base)
    out["if_ends_10"], out["if_ends_50"], out["if_ends_100"] = ends(0.1), ends(0.5), ends(1.0)
    out["next_over"] = cut(p, sets, fronts, n + 1) - sheet_l

    # Đường hội tụ của tìm khối: khối ngắn nhất của cả đội theo giờ.
    a, b = at["cell_search"][0], at["ends"][0]
    events = sorted((t / 1000, length, how) for j in cells for t, length, how in j["best"] if how != 9)
    best, gain, curve = math.inf, Counter(), []
    for t, length, how in events:
        if length < best:
            if best < math.inf:
                gain[how] += 0.5 * n * (best - length)
            best = length
            curve.append((t, best))
    out["first_s"], out["first_mm"] = curve[0][0] - a, 0.5 * n * (curve[0][1] - p)

    def at_time(t):
        return min((q for s, q in curve if s <= t), default=None)
    out["curve"] = [at_time(a + g * (b - a)) for g in GRID]
    for k in MODE_VI:
        out[f"mm_mode{k}"] = gain[k]
    one = 0.5 * p  # một bộ thêm vào làm dải dài thêm chừng này mm
    for share in (0.5, 0.8):
        q = at_time(a + share * (b - a))
        out[f"mm_after_{int(share * 100)}"] = None if q is None else 0.5 * n * (q - p)
        out[f"soft_after_{int(share * 100)}"] = None if q is None else 0.5 * n * (q - p) / one
        out[f"sets_after_{int(share * 100)}"] = None if q is None else base - max(
            res["tile_n"], most(q, sets, with_period(p, q, sets, fronts), sheet_l))
    out["last_gain_share"] = (curve[-1][0] - a) / (b - a)

    # Bốn luồng khác nhau ra sao ngay trước khi chia sẻ (40% giờ).
    share_at = a + 0.4 * (b - a)
    own = [min((x[1] for x in j["best"] if x[0] / 1000 <= share_at), default=None) for j in cells]
    own = [x for x in own if x is not None]
    if len(own) > 1:
        out["mm_threads"] = 0.5 * n * (st.fmean(own) - min(own))
    out["trades"] = sum(x[2] == 9 for j in cells for x in j["best"])

    # Nén: vượt bao nhiêu, ép được bao nhiêu.
    tries = [q for q in log["squeeze"] if q["from_ms"] / 1000 >= at["squeeze"][0]]
    out["squeeze_runs"] = len(tries)
    if tries:
        first = min(tries, key=lambda q: q["from_ms"])
        out["squeeze_over"] = first["start_len"] - first["target"]
        out["squeeze_mm"] = max(q["start_len"] - q["len"] for q in tries if q["target"] == first["target"])
        out["squeeze_ok"] = any(q["reached"] for q in tries if q["target"] == first["target"])
        curve2 = [(t / 1000 - at["squeeze"][0], first["start_len"] - v) for q in tries for t, v, _ in q["curve"]]
        half = [v for t, v in curve2 if t <= out["s_squeeze"] / 2]
        out["squeeze_mm_half"] = max(half, default=0.0)
        out["squeeze_late"] = int(n > base and out["best_s"] > at["squeeze"][0] + 5)
    return out, cells, jobs


# ------------------------------------------------------------------ gộp

def num(x, d=1, sign=False):
    if x is None:
        return "–"
    s = f"{x:+.{d}f}" if sign else f"{x:.{d}f}"
    if float(s) == 0:
        s = f"{0:.{d}f}"
    return s.replace("-", "−").replace(".", ",")


def mean(rows, key, scale=1.0):
    v = [r[key] * scale for r in rows if r.get(key) is not None]
    return (st.fmean(v), st.stdev(v) / math.sqrt(len(v)) if len(v) > 1 else 0.0) if v else (None, None)


def pm(rows, key, d=1, scale=1.0, sign=False):
    a, b = mean(rows, key, scale)
    return "–" if a is None else f"{num(a, d, sign)} ± {num(b, d)}"


def table(head, rows, right=1):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * right + "---:|" * (len(head) - right)]
    return out + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows] + [""]


def rank(v):
    order = sorted(range(len(v)), key=v.__getitem__)
    out, i = [0.0] * len(v), 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2
        i = j + 1
    return out


def spearman(rows, x, y):
    pairs = [(r[x], r[y]) for r in rows if r.get(x) is not None and r.get(y) is not None]
    if len(pairs) < 10:
        return None
    a, b = rank([u for u, _ in pairs]), rank([v for _, v in pairs])
    try:
        return st.correlation(a, b)
    except st.StatisticsError:
        return None


def label(late):
    """Luật ở LUAT_DOC.md, mục 4. `late`: đoạn cuối của giai đoạn đem lại bao nhiêu bộ trên 1.000 file."""
    if late is None:
        return "–"
    if late >= 10:
        return "còn thiếu giờ: nhanh hơn hoặc lâu hơn thì vẫn lợi"
    if late >= 3:
        return "gần bão hòa"
    return "đã bão hòa: thêm giờ không lợi, muốn hơn phải đổi cách làm"


def main():
    rows, debug, plan = load(sys.argv[1])
    folder = Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    files = [f["id"] for f in plan["files"]]
    whole = [f for f in files if (f, "GOC") in rows and (f, "DO") in rows]
    status = {c: Counter(rows[f, c]["status"] for f in files if (f, c) in rows) for c in ("GOC", "DO")}
    good = [f for f in whole if rows[f, "DO"]["status"] == "ok" and rows[f, "DO"]["stats"]]
    R, luong, cells, ends = [], [], [], []
    for f in good:
        r, own, jobs = study(rows[f, "DO"])
        goc = rows[f, "GOC"]
        r["goc_n"], r["goc_period_mm"] = goc["n"], (debug.get(f) or [None])[0]
        r["two_runs"] = max(goc["n"], r["n"]) - st.fmean((goc["n"], r["n"]))
        R.append(r)
        cells += own
        ends += [j for j in jobs if j["kind"] == "end"]
        for j in jobs:
            row = dict(file=f, viec=j["kind"], seed=j["seed"], tu_s=j["from_ms"] / 1000, den_s=j["until_ms"] / 1000,
                       dich_chuyen=j["moves"], tot_len=j["moved"], vong=j["rounds"],
                       tot_nhat_mm=min((x[1] for x in j["best"]), default=None),
                       lay_cua_ban=sum(x[2] == 9 for x in j["best"]))
            row.update({f"s_{s}": j["ns"][k] / 1e9 for k, s in enumerate(SLOTS)})
            for k in MODE_VI:
                t = [x for x in j["tries"] if x[3] == k]
                row[f"lan_{k}"], row[f"sach_{k}"] = len(t), sum(x[4] == 0 for x in t)
                row[f"giay_{k}"] = sum(x[1] - x[0] for x in t) / 1000
            luong.append(row)
    P = [r for r in R if r["has_period"]]
    out, T = [], {}

    def add(*lines):
        out.extend(lines)

    def se(v):
        return st.stdev(v) / math.sqrt(len(v)) if len(v) > 1 else 0.0
    total = {c: sum(rows[f, c]["n"] for f in whole) for c in ("GOC", "DO")}
    wa = {c: sum(rows[f, c]["wa_mm2"] for f in whole) / 1e6 for c in ("GOC", "DO")}
    sheet = sum(rows[f, "GOC"]["sheet_mm2"] for f in whole) / 1e6
    dn = [rows[f, "DO"]["n"] - rows[f, "GOC"]["n"] for f in whole]
    dp = [r["period_mm"] - r["goc_period_mm"] for r in P if r["goc_period_mm"]]
    dp_strip = [0.5 * r["n"] * (r["period_mm"] - r["goc_period_mm"]) for r in P if r["goc_period_mm"]]
    k1000 = 1000 / max(len(whole), 1)

    add(f"# Engine của đội trên {len(whole)} file: mất vải ở đâu, tốn giờ ở đâu", "",
        "`GOC` là engine nguyên bản, dùng làm **kết quả chính thức**. `DO` là cùng engine, có thêm mốc đo, dùng để "
        "**phân tích**. Số sau dấu ± là sai số chuẩn. Cách tính và ngưỡng: `bench/engine_doi/LUAT_DOC.md`.", "")

    top = len(out)

    # 1
    closed = [r["closed"] for r in R if r["closed"]]
    checks = [
        ("Đủ cả hai mã", f"{len(whole)}/{len(files)} file", len(whole) == len(files)),
        ("Lượt không lỗi", f"GOC {status['GOC'].get('ok', 0)}, DO {status['DO'].get('ok', 0)}",
         all(set(s) <= {"ok"} for s in status.values())),
        ("Mọi lượt DO đều có log", f"{len(R)}/{len(whole)}", len(R) == len(whole)),
        ("Số bộ trong log bằng số bộ do lab kiểm", f"{sum(r['log_n'] == r['n'] for r in R)}/{len(R)}",
         all(r["log_n"] == r["n"] for r in R)),
        ("Sổ giờ của các luồng khép kín", f"{num(100 * min(closed, default=0), 3)}% đến {num(100 * max(closed, default=0), 3)}%",
         bool(closed) and min(closed) > 0.999 and max(closed) < 1.001),
        ("Sổ giờ của cả lượt cộng đúng 110 giây", f"lệch nhiều nhất {num(1000 * max((abs(r['s_sum'] - BUDGET_S) for r in R), default=0), 3)} ms",
         all(abs(r["s_sum"] - BUDGET_S) < 1e-3 for r in R)),
        ("Sổ vải cộng đúng diện tích thừa", f"lệch nhiều nhất {num(max((abs(r['lost_error']) for r in P), default=0), 3)} mm²",
         all(abs(r["lost_error"]) < 1 for r in P)),
        ("Lâu nhất dưới 120 giây", f"{num(max(rows[k]['wall_ms'] for k in rows) / 1000, 2)} giây",
         max(rows[k]["wall_ms"] for k in rows) < 120000),
        ("Mốc đo không làm đổi số bộ", f"DO − GOC = {num(k1000 * sum(dn), 1, True)} ± {num(1000 * se(dn), 1)} bộ/1.000 file",
         abs(sum(dn)) <= 3 * se(dn) * len(dn) or not any(dn)),
    ]
    add("## 1. Kiểm dữ liệu", "", *table(["Điều kiểm", "Kết quả", "Đạt"], [(a, b, "đạt" if c else "**KHÔNG ĐẠT**") for a, b, c in checks], 3))
    T["kiem"] = [dict(dieu=a, ket_qua=b, dat=c) for a, b, c in checks]

    # 2
    add("## 2. Kết quả", "", *table(["Mã", "Số bộ", "Bộ/file", "Vải thừa (m²)", "Vải dùng được"], [
        (c, total[c], num(total[c] / max(len(whole), 1), 3), num(wa[c], 2), num(100 * (1 - wa[c] / sheet), 2) + "%") for c in ("GOC", "DO")]))
    src = Counter(r["source"] for r in R)
    vi = dict(shelf="xếp dải", cells="viên", cells_end="viên", period="khối tuần hoàn", squeeze="nén")
    add("Bài cuối lấy từ: " + ", ".join(f"{vi.get(k, k)} {v} file" for k, v in src.most_common()) + ". "
        f"Có {len(R) - len(P)} file không ra khối tuần hoàn.", "")
    T["ket_qua"] = dict(so_bo=total, wa_m2=wa, nguon=dict(src), khong_ra_khoi=len(R) - len(P))
    if not P:
        (folder / "PHAN_TICH.md").write_text("\n".join(out), encoding="utf-8")
        return

    # 3
    S = sum(r["sheet"] for r in P)
    used = sum(r["n"] * r["set_area"] for r in P)
    parts = [("Mảnh (vải dùng được)", used), ("Lỗ hổng trong khối", sum(r["lost_holes"] for r in P)),
             ("Hai đầu dải", sum(r["lost_ends"] for r in P)), ("Đoạn dư chưa đủ một bộ", sum(r["lost_rest"] for r in P))]
    lost = S - used
    add("## 3. Vải mất ở đâu", "", "Mỗi tấm vải được chia hết thành bốn phần, không phần nào bị bỏ sót.", "",
        *table(["Phần", "% tấm vải", "% của vải thừa", "m² mỗi tấm"], [
            (a, num(100 * v / S, 2), "" if k == 0 else num(100 * v / lost, 1), num(v / len(P) / 1e6, 3)) for k, (a, v) in enumerate(parts)]),
        "Đoạn dư là do số bộ phải nguyên: mỗi file dừng ở đâu đó giữa hai số bộ. File nén được có đoạn dư âm.", "")
    T["vai"] = {a: v / S for a, v in parts}

    # 4
    rowsT = []
    threads = plan["resources"]["threads"]
    for key, name in PHASES:
        s, cpu = mean(R, f"s_{key}")[0], mean(R, f"cpu_{key}")[0]
        if s is None:
            continue
        rowsT.append((name, num(s, 2), num(100 * s / BUDGET_S, 1), "–" if cpu is None or s < 0.5 else num(cpu / s, 2),
                      num(max(r.get(f"s_{key}", 0) for r in R), 2)))
    idle = mean(R, "s_idle")[0]
    rowsT.append(("**không dùng tới** (dừng trước giây 110)", num(idle, 2), num(100 * idle / BUDGET_S, 1), "0", num(max(r["s_idle"] for r in R), 2)))
    add("## 4. Giờ tiêu vào đâu", "", *table(["Giai đoạn", "Giây/file", "% của 110 giây", f"Nhân CPU dùng (có {threads})", "Lâu nhất (giây)"], rowsT),
        f"Số file dừng sớm hơn 5 giây: {sum(r['s_idle'] > 5 for r in R)}/{len(R)}. Bộ nhớ nhiều nhất: "
        f"{num(max((r['peak_mb'] or 0) for r in R), 0)} MB.", "")
    T["gio"] = {k: mean(R, f"s_{k}")[0] for k, _ in PHASES} | dict(khong_dung=idle)

    # 5
    names = [("sets_tiles", "Viên, so với xếp dải"), ("sets_cell", "Khối tuần hoàn, hai đầu cắt thẳng"),
             ("sets_ends_short", "Hai đầu, vòng ngắn"), ("sets_ends_long", "Hai đầu, vòng dài"), ("sets_squeeze", "Nén")]
    add("## 5. Mỗi giai đoạn đem lại bao nhiêu bộ", "",
        "Cộng dồn từ trên xuống thì ra đúng số bộ cuối.", "",
        *table(["Giai đoạn", "Bộ/1.000 file", "Số file được thêm bộ"], [("Xếp dải (khởi điểm)", num(1000 * mean(P, "shelf_n")[0], 0), len(P))] + [
            (n, pm(P, k, 0, 1000, True), sum(r[k] > 0 for r in P)) for k, n in names]))
    T["dem_lai"] = {k: mean(P, k, 1000) for k, _ in names}

    # 6
    curve = [[0.5 * r["n"] * (r["curve"][k] - r["period_mm"]) for r in P if r["curve"][k] is not None] for k in range(len(GRID))]
    pick = [k for k, g in enumerate(GRID) if round(g * 100) in (5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100)]
    add("## 6. Tìm khối: càng về sau còn lợi bao nhiêu", "",
        "Dải còn dài hơn kết quả cuối bao nhiêu mm nếu dừng tìm khối ở mốc giờ đó.", "",
        *table(["Đã qua (% giờ tìm khối)"] + [f"{round(GRID[k] * 100)}%" for k in pick],
               [["Còn dài hơn (mm)"] + [num(st.fmean(curve[k]) if curve[k] else None, 1) for k in pick],
                ["File đã có khối"] + [len(curve[k]) for k in pick]]),
        f"- Bỏ nửa giờ sau thì mất {pm(P, 'sets_after_50', 0, 1000)} bộ/1.000 file. Bỏ 20% giờ cuối thì mất {pm(P, 'sets_after_80', 0, 1000)}. "
        "Lưu ý: 20% cuối là bước ép tinh, nên bỏ nó khác với chạy ngắn hơn.",
        f"- Khối sạch đầu tiên có ở giây {pm(P, 'first_s', 1)} kể từ lúc bắt đầu tìm.",
        f"- Lần cải thiện cuối cùng rơi vào {num(100 * st.median(r['last_gain_share'] for r in P), 0)}% giờ tìm khối (file giữa).", "")
    T["hoi_tu_mm"] = {str(round(g * 100)): st.fmean(c) if c else None for g, c in zip(GRID, curve)}

    # 7
    modes = []
    whole_s = sum(j["until_ms"] - j["from_ms"] for j in cells) / 1000
    for k, name in MODE_VI.items():
        t = [x for j in cells for x in j["tries"] if x[3] == k]
        sec = sum(x[1] - x[0] for x in t) / 1000
        gain = sum(r[f"mm_mode{k}"] for r in P)
        by = Counter()
        for x in t:
            by[x[4]] += (x[1] - x[0]) / 1000
        modes.append((name, num(100 * sec / whole_s, 1), num(len(t) / len(cells), 1), num(100 * sum(x[4] == 0 for x in t) / max(len(t), 1), 0),
                      num(gain / len(P), 1), num(100 * gain / sec, 1) if k and sec else "–",
                      num(100 * by[3] / max(sec, 1e-9), 0), num(100 * by[2] / max(sec, 1e-9), 0)))
        T[f"che_do_{k}"] = dict(giay=sec / len(P), lan=len(t) / len(cells), sach=sum(x[4] == 0 for x in t), mm=gain / len(P),
                                giay_ket_qua={str(a): b / len(P) for a, b in by.items()})
    add("## 7. Tìm khối: bốn chế độ", "",
        *table(["Chế độ", "% giờ luồng", "Lần thử/luồng", "Gỡ sạch (%)", "Dải ngắn đi (mm/file)", "mm mỗi 100 giây luồng",
                "% giờ cho lần thử bị kẹt", "% giờ cho lần thử bị bạn vượt trước"], modes),
        "Bị kẹt: thử hết kiên nhẫn mà vẫn còn chồng lấn. Bị bạn vượt trước: luồng khác đã có khối ngắn hơn, nên bỏ dở.", "",
        "**Bốn luồng phối hợp.** Ngay trước lúc chia sẻ (40% giờ), luồng tốt nhất hơn trung bình bốn luồng "
        f"{pm(P, 'mm_threads', 1)} mm dải. Mỗi file có {pm(P, 'trades', 1)} lần một luồng lấy khối của luồng khác.", "")

    # 8
    def inside(jobs, title):
        ns = [sum(j["ns"][k] for j in jobs) for k in range(13)]
        price = [sum(j["prices"][k] for j in jobs) for k in range(13)]
        short = [sum(j["cut_short"][k] for j in jobs) for k in range(13)]
        moved, moves = sum(j["moved"] for j in jobs), sum(j["moves"] for j in jobs)
        gain = [sum(j["gain"][k] for j in jobs) / max(moved, 1) for k in range(4)]
        whole = sum(ns)
        lines = []
        for k, s in enumerate(SLOTS):
            g = gain[k - 4] if 4 <= k <= 7 else None
            share = ns[k] / max(whole, 1)
            lines.append((SLOT_VI[s], num(100 * share, 2), num(ns[k] / price[k], 0) if price[k] else "–",
                          num(100 * short[k] / price[k], 0) if price[k] else "–", "–" if g is None else num(100 * g, 1),
                          "–" if g is None or not share else num(g / share, 2)))
        timed = max(sum(j["timed"] for j in jobs), 1)
        part = [sum(j["parts_ns"][k] for j in jobs) / timed for k in range(3)]
        real, bad = sum(j["real_checks"] for j in jobs), sum(j["real_failed"] for j in jobs)
        add(f"### {title}", "", *table(["Việc", "% giờ", "ns mỗi lần tính giá", "% dừng sớm", "% phần gỡ được", "Lợi/giờ (1 là vừa)"], lines),
            f"- {num(1e9 * moves / max(whole, 1), 0)} lần dời mảnh mỗi giây luồng, mỗi lần {num(whole / 1e3 / max(moves, 1), 0)} µs. "
            f"{num(100 * moved / max(moves, 1), 0)}% lần dời tìm được chỗ tốt hơn.",
            f"- Một lần tính giá: xét mép tấm {num(part[0], 0)} ns, tìm mảnh lân cận {num(part[1], 0)} ns, tính chồng lấn {num(part[2], 0)} ns "
            f"(đo mẫu {timed} lần; số của mép tấm hơi thấp hơn thật).",
            f"- Kiểm cạnh thật {real} lần, {num(100 * bad / max(real, 1), 1)}% phải gỡ lại.", "")
        T["ben_trong_" + ("khoi" if jobs is cells else "hai_dau")] = dict(
            phan_gio={s: ns[k] / max(whole, 1) for k, s in enumerate(SLOTS)}, phan_loi=dict(zip(SLOTS[4:8], gain)),
            doi_moi_giay=1e9 * moves / max(whole, 1), gia_ns=part)
    add("## 8. Bên trong một lần dời mảnh", "",
        "Lợi/giờ trên 1: bước này đem lại nhiều hơn phần giờ nó dùng. Dưới 1: tốn giờ hơn phần nó đem lại.", "")
    inside(cells, "Khi tìm khối")
    if ends:
        inside(ends, "Khi xếp hai đầu")

    # 9
    add("## 9. Hai đầu dải", "", *table(["", "Trung bình"], [
        ("Phần dư ở hai đầu, sau khi xếp (mm)", num(st.fmean(r["lost_ends"] / (r["sheet"] / 6000) for r in P), 1)),
        ("Vòng ngắn rút được (mm)", pm(P, "mm_ends_short", 1)), ("Vòng dài rút thêm (mm)", pm(P, "mm_ends_long", 1)),
        ("Số việc mỗi file", pm(P, "ends_tried", 1)), ("Số việc ra đầu ngắn hơn", pm(P, "ends_better", 1))]))
    T["hai_dau"] = {k: mean(P, k) for k in ("mm_ends_short", "mm_ends_long", "ends_tried", "ends_better")}

    # 10
    bins = [(0, 15), (15, 30), (30, 45), (45, 60), (60, 90), (90, 120)]
    tried = [r for r in P if r.get("squeeze_runs")]
    lines = []
    for a, b in bins:
        g = [r for r in tried if a <= r["squeeze_over"] < b]
        lines.append((f"{a} đến {b}", len(g), sum(r["squeeze_ok"] for r in g), pm(g, "squeeze_mm", 1), pm(g, "s_squeeze", 1)))
    lines.append(("từ 120 (không thử)", sum(not r.get("squeeze_runs") and r["next_over"] >= 120 for r in P), "–", "–", "–"))
    add("## 10. Nén", "", "Vượt: dải thêm một bộ dài hơn tấm bao nhiêu mm.", "",
        *table(["Vượt (mm)", "Số file", "Nén được", "Ép được nhiều nhất (mm)", "Giây"], lines))
    if tried:
        full, half = mean(tried, "squeeze_mm")[0], mean(tried, "squeeze_mm_half")[0]
        add(f"Nửa giờ đầu của nén đã ép được {num(100 * half / full if full else 0, 0)}% số mm. Mức lớn nhất nén thành công: "
            f"{num(max((r['squeeze_over'] for r in tried if r['squeeze_ok']), default=None), 1)} mm.", "")
    T["nen"] = [dict(zip(("vuot", "file", "duoc", "ep_mm", "giay"), x)) for x in lines]

    # 11
    near = {k: 1000 * st.fmean(0 < r["next_over"] <= k for r in P) for k in (15, 45, 120)}
    what = [("Lỗ hổng trong khối giảm 10%", pm(P, "if_holes_10", 0, 1000)), ("Khối ngắn thêm 1%", pm(P, "if_period_1", 0, 1000)),
            ("Phần dư hai đầu giảm 10%", pm(P, "if_ends_10", 0, 1000)), ("Phần dư hai đầu giảm một nửa", pm(P, "if_ends_50", 0, 1000)),
            ("Hai đầu không còn phần dư", pm(P, "if_ends_100", 0, 1000)), ("Nén cứu hết các file còn vượt tới 15 mm", num(near[15], 0)),
            ("Nén cứu hết các file còn vượt tới 45 mm", num(near[45], 0)), ("Nén cứu hết các file còn vượt tới 120 mm", num(near[120], 0)),
            ("Chạy hai lần, lấy bài tốt hơn (đo may rủi)", pm(R, "two_runs", 0, 1000))]
    add("## 11. Nếu cải thiện từng phần thì được thêm bao nhiêu bộ", "",
        "Tính lại từng file với đúng công thức chiều dài dải của engine. Đây là **trần**, không phải dự báo. Ba dòng đầu cùng "
        "mức giảm 10% hoặc 1% nên so được với nhau.", "", *table(["Giả sử", "Thêm bộ/1.000 file"], what))
    T["neu"] = dict(what)

    # 12
    def k(key):
        return mean(P, key, 1000)[0]
    ends_s = (mean(R, "s_ends")[0] or 0) + (mean(R, "s_ends_long")[0] or 0)
    late_press = 1000 * st.fmean(r.get("squeeze_late", 0) for r in P)
    no_tiles = 1000 * sum(r["loss_no_tiles"] if r["has_period"] else r["n"] - r["shelf_n"] for r in R) / len(R)

    def each(stage, gain):  # số bộ đem chia cho số giây, theo mục 4 của LUAT_DOC.md
        return no_tiles if stage == "Viên" else gain
    grade = [
        ("Viên", mean(R, "s_tiles")[0], k("sets_tiles"), None, None,
         f"bỏ hẳn viên thì mất {num(no_tiles, 0)} bộ/1.000, vì khối tuần hoàn thay được ở các file còn lại"),
        ("Tìm khối", mean(R, "s_cell_search")[0], k("sets_cell"), k("soft_after_80"), k("if_holes_10"), label(k("soft_after_80"))),
        ("Hai đầu", ends_s, k("sets_ends_short") + k("sets_ends_long"), k("soft_ends_long"), k("if_ends_10"), label(k("soft_ends_long"))),
        ("Nén", mean(R, "s_squeeze")[0], k("sets_squeeze"), late_press, 0.1 * near[45], label(late_press)),
        ("Không dùng tới", idle, 0.0, None, None, "giờ trống ở cuối, chưa ai dùng"),
    ]
    add("## 12. Chấm từng giai đoạn", "",
        "**Đoạn cuối:** 20% giờ cuối của tìm khối, vòng dài của hai đầu, nửa giờ sau của nén. Đổi mm ra bộ bằng cách chia cho "
        "chiều dài một bộ, nên không bị làm tròn. **Trần:** thêm bao nhiêu bộ nếu bớt 10% phần vải mất của chính giai đoạn đó. "
        "**Mỗi giây:** số bộ đem lại chia cho số giây; riêng viên lấy số bộ mất nếu bỏ hẳn viên.", "",
        *table(["Giai đoạn", "Nhận xét theo luật", "% giờ", "Đem lại (bộ/1.000)", "Bộ/1.000 mỗi giây", "Đoạn cuối đem lại (bộ/1.000)", "Trần (bộ/1.000)"],
               [(a, note, num(100 * s / BUDGET_S, 1), num(g, 0), num(each(a, g) / s, 1) if s > 0.05 else "–", num(q, 1), num(c, 0))
                for a, s, g, q, c, note in grade], 2))
    T["cham"] = [dict(zip(("giai_doan", "giay", "bo_1000", "doan_cuoi", "tran_10", "nhan"), x)) for x in grade]

    # Tóm tắt, đặt lên đầu báo cáo.
    inner = T["ben_trong_khoi"]
    worth = {x: inner["phan_loi"][x] / inner["phan_gio"][x] for x in SLOTS[4:8] if inner["phan_gio"][x]}
    big = max(parts[1:], key=lambda x: x[1])
    room = max((x for x in grade if x[4] is not None), key=lambda x: x[4])
    fast = [(x[0], x[1], each(x[0], x[2])) for x in grade if x[1] > 0.05 and x[0] != "Không dùng tới"]
    cpu = [sum(r.get(f"cpu_{q}", 0) for q, _ in PHASES) for r in R]
    cost = max(inner["phan_gio"], key=inner["phan_gio"].get)
    brief = [
        f"- **Kết quả chính thức:** {total['GOC']} bộ trên {len(whole)} file, vải dùng được {num(100 * (1 - wa['GOC'] / sheet), 2)}%.",
        f"- **Mất vải nhiều nhất:** {big[0].lower()}, {num(100 * big[1] / lost, 0)}% của vải thừa.",
        f"- **Còn cải thiện được nhiều nhất:** {room[0].lower()}, thêm {num(room[4], 0)} bộ/1.000 file nếu bớt 10% phần mất.",
        f"- **Đem lại nhiều nhất mỗi giây:** {max(fast, key=lambda x: x[2] / x[1])[0].lower()}. **Ít nhất:** {min(fast, key=lambda x: x[2] / x[1])[0].lower()}.",
        f"- **Trong một lần dời mảnh:** tốn giờ nhất là {SLOT_VI[cost]} ({num(100 * inner['phan_gio'][cost], 0)}%). Lãi nhất là "
        f"{SLOT_VI[max(worth, key=worth.get)]}, kém nhất là {SLOT_VI[min(worth, key=worth.get)]}.",
        f"- **Giờ chưa dùng hết:** mỗi file trống {num(idle, 1)} giây ở cuối. Cả lượt dùng {num(100 * st.fmean(cpu) / (BUDGET_S * threads), 0)}% "
        f"sức của {threads} nhân.", ""]
    T["tom_tat"] = brief

    # 13
    add("## 13. Mạnh và yếu ở loại file nào", "", "Chỉ xem theo nhóm. Không dùng từng file của nhóm `new` để chỉnh mã.", "")
    feats = [("pieces", "Mảnh mỗi bộ", [15, 20, 25, 30], 0), ("n", "Số bộ trên tấm", [12, 18, 25], 0),
             ("biggest", "Mảnh lớn nhất, phần của diện tích bộ", [0.1, 0.15, 0.2, 0.3], 2),
             ("convex", "Độ lồi (1 là lồi hẳn)", [0.8, 0.85, 0.9, 0.95], 2), ("slender", "Độ dài/rộng của mảnh giữa", [1.5, 2, 3], 1)]
    for r in P:
        r["use"] = 100 * r["n"] * r["set_area"] / r["sheet"]
        r["pc_holes"], r["pc_ends"], r["pc_rest"] = (100 * r[f"lost_{k}"] / r["sheet"] for k in ("holes", "ends", "rest"))
        r["dens"] = 100 * r["density"]
    T["nhom"] = {}
    for key, name, edges, d in feats:
        have = [r for r in P if r.get(key) is not None]
        if not have:
            continue
        lines = []
        for a, b in zip([-math.inf] + edges, edges + [math.inf]):
            g = [r for r in have if a < r[key] <= b]
            if g:
                title = f"tới {num(b, d)}" if a == -math.inf else f"trên {num(a, d)}" if b == math.inf else f"trên {num(a, d)} đến {num(b, d)}"
                lines.append((title, len(g), pm(g, "use", 2), pm(g, "dens", 2), num(mean(g, "pc_holes")[0], 2), num(mean(g, "pc_ends")[0], 2),
                              num(mean(g, "pc_rest")[0], 2), pm(g, "mm_after_80", 1), pm(g, "if_holes_10", 0, 1000)))
        add(f"### {name}", "", *table([name, "File", "Vải dùng được (%)", "Độ dày khối (%)", "Lỗ hổng (%)", "Hai đầu (%)", "Dư (%)",
                                      "20% giờ cuối còn lợi (mm)", "Bớt 10% lỗ hổng: thêm bộ/1.000"], lines))
        T["nhom"][key] = lines
    lines = []
    for key, name, _, _ in feats + [("circles", "Tỉ lệ mảnh tròn", None, 0), ("types", "Số loại mảnh", None, 0)]:
        lines.append((name, *(num(spearman(P, key, y), 2, True) for y in ("dens", "pc_ends", "mm_after_80", "use"))))
    add("### Đặc điểm nào đi cùng kết quả nào", "", "Tương quan hạng, từ −1 đến 1. Gần 0: không liên quan.", "",
        *table(["Đặc điểm", "Độ dày khối", "Mất ở hai đầu", "20% giờ cuối còn lợi", "Vải dùng được"], lines))

    # 14
    add("## 14. May rủi", "",
        f"- Hai lần chạy cùng engine (GOC và DO) cho số bộ khác nhau ở {sum(x != 0 for x in dn)}/{len(dn)} file.",
        f"- Dải của hai lần lệch nhau {num(st.pstdev(dp_strip), 1) if len(dp_strip) > 1 else '–'} mm (độ lệch chuẩn), "
        f"trung bình {num(st.fmean(dp_strip), 2, True) if dp_strip else '–'} ± {num(se(dp_strip), 2)} mm. "
        "Trung bình gần 0 nghĩa là mốc đo không làm engine chậm đi thấy được.", "")
    T["may_rui"] = dict(khac_bo=sum(x != 0 for x in dn), lech_mm=st.fmean(dp_strip) if dp_strip else None, chu_ky=len(dp))

    out[top:top] = ["## Tóm tắt", "", *brief]
    (folder / "PHAN_TICH.md").write_text("\n".join(out), encoding="utf-8")
    (folder / "tong_hop.json").write_text(json.dumps(T, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    group = {f["id"]: f.get("group", "") for f in plan["files"]}
    keys = []
    for r in R:
        r["group"] = group.get(r["file"], "")
        keys += [k for k in r if k not in keys and k != "curve"]
    with open(folder / "tung_file.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(R)
    with open(folder / "tung_luong.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(luong[0]) if luong else ["file"])
        w.writeheader()
        w.writerows(luong)
    with open(folder / "duong_hoi_tu.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "n", "chu_ky_cuoi_mm"] + [f"{round(g * 100)}%" for g in GRID])
        w.writerows([r["file"], r["n"], r["period_mm"], *r["curve"]] for r in P)
    failed = [a for a, _, c in checks if not c]
    print(f"Đã ghi {folder / 'PHAN_TICH.md'} từ {len(R)} lượt DO và {len(whole)} cặp." + (f" KHÔNG ĐẠT: {'; '.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()
