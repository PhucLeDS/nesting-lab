"""Đọc log mốc đo của một lượt DO và rút thành vài con số. Nghĩa từng trường: LOG.md. Được phan_tich.py gọi."""
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

GIAI_DOAN = ["read", "plan", "nest", "polish", "certify", "write", "idle"]
MOC_GIAY = list(range(10, 111, 10))
VIEC_13 = ["setup", "measure_all", "round", "order", "near", "anywhere", "coarse", "fine", "place", "reweigh", "real_edges", "restore", "plan"]
# Khoảng của luồng điều phối được chia nhỏ theo mốc của một tiến trình khác: {engine: (tên mốc, đầu tên tệp)}.
CHIA_NHO = {"E03": ("nest2", "nest2-"), "E07": ("giac90", "py-fresh-")}
# Engine công bố ít kế hoạch giữa chừng: ghép kế hoạch rẻ nhất từ các sơ đồ đã có. {engine: (loại dòng, lõi)}. Chỉ cho đơn một cỡ.
GHEP = {"E01": ("so_do", None), "E04": ("so_do", None), "E07": ("so_do", None), "E02": ("so_do", None), "E09": ("so_do", None),
        "E03": ("best", "nest2"), "E06": ("so_do", "rust")}


class Log:
    """Mọi dòng của một lượt, xếp theo loại `k`. Dòng đứt vì tiến trình bị giết thì bỏ, có đếm."""

    def __init__(self, thu_muc):
        self.k, self.hong, self.tep = defaultdict(list), 0, 0
        for p in sorted(Path(thu_muc).glob("*.jsonl")):
            self.tep += 1
            for d in p.read_text(encoding="utf-8", errors="replace").split("\n"):
                if not d:
                    continue
                try:
                    o = json.loads(d)
                    self.k[o["k"]].append(o | {"tep": p.stem})
                except (ValueError, KeyError, TypeError):
                    self.hong += 1

    def loc(self, k, dau="", **dk):
        """Các dòng loại k, ở tệp có tên bắt đầu bằng `dau`, khớp mọi trường trong dk (giá trị hay tập giá trị)."""
        return [o for o in self.k[k] if o["tep"].startswith(dau)
                and all(o.get(t) in v if isinstance(v, (set, tuple)) else o.get(t) == v for t, v in dk.items())]

    def dem(self, k, dau="", **dk):
        return len(self.loc(k, dau, **dk))

    def cuoi(self, k):
        """slots và count là số cộng dồn: lấy dòng cuối của mỗi luồng."""
        return list({(o["tep"], o["luong"], o.get("ai")): o for o in self.k[k]}.values())


# ---- Sổ giờ ----

def so_gio(log, doi, giay, cpu_giay):
    """Giờ thật: mỗi khoảng của cả lượt thuộc đúng một giai đoạn, theo việc của luồng điều phối. Giây CPU: theo từng tiến trình,
    tức phần của tiến trình điều phối tính cho việc nó đang làm, phần còn lại tính cho việc của các tiến trình khác đang sống.
    Trả về bảng giờ và các khoảng."""
    T = giay * 1000
    dp = next((o["tep"] for o in log.k["mark"] if o["ten"] == "read"), None)
    loi = []
    if dp is None:
        return dict(loi=["không có log điều phối"]), []
    dong_moc = [o for o in log.k["mark"] if o["tep"] == dp]
    moc = [(o["t"], o["ten"], o["giai_doan"]) for o in dong_moc]
    if any(b[0] < a[0] - 1 for a, b in zip(moc, moc[1:])):
        loi.append("mốc chạy lùi")
    if moc[-1][1] not in ("exit", "write"):
        loi.append(f"đứt ở mốc {moc[-1][1]}")
    if not 0 <= moc[0][0] or moc[-1][0] > T + 100:
        loi.append("mốc nằm ngoài giờ của lượt")
    if {g for *_, g in moc} - set(GIAI_DOAN):
        loi.append("giai đoạn lạ")
    khoang = [[0.0, moc[0][0], "read", "bat_dau"]] + [[a[0], b[0], a[2], a[1]] for a, b in zip(moc, moc[1:] + [(T,)])]
    khoang = [[max(0.0, a), min(T, b), g, t] for a, b, g, t in khoang if min(T, b) > max(0.0, a)]
    if doi in CHIA_NHO:
        ten, dau = CHIA_NHO[doi]
        con = sorted((o["t"], o["ten"], o["giai_doan"]) for o in log.loc("mark", dau))
        moi = []
        for a, b, g, t in khoang:
            trong = [m for m in con if a <= m[0] < b] if t == ten else []
            diem = [(a, t, g)] + trong + [(b,)]
            moi += [[x[0], y[0], x[2], x[1]] for x, y in zip(diem, diem[1:]) if y[0] > x[0]]
        khoang = moi
    # Việc có trường `trong`: chỉ trong lúc hàm chạy là giai đoạn đó. Lồng nhau thì việc mở sau thắng.
    phu = sorted((o["t0"], o["t1"], o["trong"], o.get("cpu", 0)) for k in log.k for o in log.k[k] if o["tep"] == dp and o.get("trong") and "t0" in o)
    diem = sorted({x for a, b, *_ in khoang for x in (a, b)} | {min(T, max(0.0, x)) for a, b, *_ in phu for x in (a, b)})
    ra, i, j, mo = [], 0, 0, []       # [từ, tới, giai đoạn, tên mốc, giai đoạn của mốc, giây CPU của hàm]
    for a, b in zip(diem, diem[1:]):
        while khoang[i][1] <= a:
            i += 1
        while j < len(phu) and phu[j][0] <= a:
            mo.append(phu[j])
            j += 1
        mo = [p for p in mo if p[1] > a]
        t0, t1, g, c = max(mo, default=(a, b, khoang[i][2], 0))
        ra.append([a, b, g, khoang[i][3], khoang[i][2], c * (b - a) / (t1 - t0)])
    gio = Counter()
    for a, b, g, *_ in ra:
        gio[g] += (b - a) / 1000
    khac = viec_khac(log, dp)
    if not khac:  # 5NPC, E08: lõi chạy ngay trong tiến trình điều phối, nên việc giác lấy từ các dòng `nest` của chính nó
        dong_moc, khac = [], [(o["t0"], o["t1"], "nest") for o in log.k["nest"]]
    cpu, lech_cpu = chia_cpu(ra, dong_moc, cpu_giay, khac)
    lech = sum(gio.values()) - giay
    if abs(lech) > 0.1:
        loi.append(f"lệch {lech:.2f} giây")
    if lech_cpu > 0.03 * cpu_giay[-1][1]:
        loi.append(f"lệch {lech_cpu:.1f} giây CPU")
    return dict(gio=lam_tron(gio), cpu=lam_tron(cpu), loi=loi), khoang


def chia_cpu(doan, dong_moc, cpu_giay, khac):
    """Giây CPU của cả engine, chia theo từng tiến trình: hàm có trường `trong` tính theo giờ CPU của luồng gọi nó; phần còn lại của
    tiến trình điều phối theo mốc nó đang ở; phần của các tiến trình khác theo việc của những tiến trình đang sống lúc đó. Trả thêm
    số giây mà tiến trình điều phối khai nhiều hơn cả engine: phải gần 0."""
    moc = sorted([(x, 1, g) for x, _, g in khac] + [(y, -1, g) for _, y, g in khac])
    manh, song, j = [], Counter(), 0                    # cắt nhỏ ở mỗi lần có tiến trình bắt đầu hay kết thúc
    for a, b, g, _, nen, cpu_ham in doan:
        x = a
        while x < b:
            while j < len(moc) and moc[j][0] <= x:
                song[moc[j][2]] += moc[j][1]
                j += 1
            y = min(b, moc[j][0]) if j < len(moc) else b
            c = cpu_luc(cpu_giay, y / 1000) - cpu_luc(cpu_giay, x / 1000)
            manh.append((x, y, g, nen, c, min(c, cpu_ham * (y - x) / (b - a)), +song))
            x = y
    rieng = [(0.0, 0.0)]
    for o in dong_moc:
        if "rieng" in o:
            rieng.append((o["t"], max(rieng[-1][1], o["rieng"] - sum(m[5] for m in manh if m[1] <= o["t"]))))
    cpu, qua = Counter(), 0.0
    for x, y, g, nen, c, ham, dang in manh:
        dp = cpu_luc(rieng, y) - cpu_luc(rieng, x) if len(rieng) > 1 else 0.0
        qua += max(0.0, ham + dp - c)
        dp = min(dp, c - ham)
        cpu[g] += ham
        cpu[nen] += dp
        for gk, v in (dang or {nen: 1}).items():
            cpu[gk] += (c - ham - dp) * v / (dang.total() or 1)
    return cpu, qua


def viec_khac(log, dp):
    """[(từ, tới, giai đoạn)] của mọi tiến trình khác tiến trình điều phối. Trước mốc đầu, hay không có mốc, thì là giác. Lúc nghỉ thì không tính."""
    tep = {}
    for ds in log.k.values():
        for o in ds:
            if o["tep"] != dp:
                m = tep.setdefault(o["tep"], [math.inf, 0.0, []])
                m[0] = min(m[0], o.get("t0", o.get("t", math.inf)))
                m[1] = max(m[1], o.get("t1", o.get("t", 0.0)))
                if o["k"] == "mark":
                    m[2].append((o["t"], o["giai_doan"]))
    ra = []
    for dau, cuoi, moc in tep.values():
        diem = [(dau, "nest")] + sorted(moc) + [(cuoi, "")]
        ra += [(x[0], y[0], x[1]) for x, y in zip(diem, diem[1:]) if y[0] > x[0] and x[1] != "idle"]
    return ra


def cpu_luc(mau, t):
    """Giây CPU đã dùng tới giây t: nối thẳng giữa hai lần lấy mẫu."""
    for (a, x), (b, y) in zip(mau, mau[1:]):
        if t <= b:
            return x + (y - x) * (t - a) / (b - a) if b > a else y
    return mau[-1][1]


def lam_tron(d, n=4):
    return {k: round(v, n) for k, v in d.items()}


# ---- Đường hội tụ ----

def re_nhat(don, dai):
    """Vải ít nhất để cắt đúng `don` bộ từ các sơ đồ {số bộ: chiều dài}. Vô cực nếu không ghép được."""
    c = [0.0] + [math.inf] * don
    co = [(s, l) for s, l in dai.items() if s <= don]
    for j in range(1, don + 1):
        c[j] = min((c[j - s] + l for s, l in co if s <= j), default=math.inf)
    return c[don]


def bo_cua(v):
    return int(sum(v)) if isinstance(v, list) else int(v)


def hoi_tu(log, doi, don, vai, khoang):
    """Các lần kế hoạch tốt nhất ngắn đi: [mili giây, vải mm, từ đâu, giai đoạn]. don: số bộ nếu đơn một cỡ, không thì None."""
    moc = [(o["t"], 0, o["from"], float(o["vai_mm"])) for o in log.k["plan"] if so_duoc(o.get("vai_mm")) and o.get("that") is not False]
    if don and doi in GHEP:
        k, ai = GHEP[doi]
        moc += [(o["t"], 1, o["ai"], (bo_cua(o["bo"]), float(o.get("dai", o.get("dai1"))))) for o in log.k[k]
                if (ai is None or o["ai"] == ai) and so_duoc(o.get("dai", o.get("dai1")))]
    if don and doi == "E05":  # lõi chỉ biết số của sơ đồ; kế hoạch nào dùng sơ đồ nào thì có ở dòng ung_vien
        uv = log.k["ung_vien"][-1:]
        moc += [(o["t"], 2, "nest", (o["id"], float(o["dai"]))) for o in log.k["so_do"] if uv and o["t"] >= uv[0]["t"] and so_duoc(o.get("dai"))]
    moc.sort(key=lambda m: m[:2])
    tot, dai, ra = math.inf, {}, []
    for t, loai, tu, v in moc:
        if loai:
            if v[1] >= dai.get(v[0], math.inf):
                continue
            dai[v[0]] = v[1]
            v = re_nhat(don, dai) if loai == 1 else min((sum(c * dai.get(m, math.inf) for m, _, c, *_ in kh) for kh in uv[0]["ke_hoach"] if kh), default=math.inf)
        v = max(v, vai)  # số đo của engine có thể lệch vài phần mm; không bao giờ tốt hơn bài cuối
        if v < tot - 1e-6:
            tot = v
            ra.append([round(t, 1), round(v, 3), tu, next((g for a, b, g, _ in khoang if a <= t < b), "idle")])
    return ra


def so_duoc(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def tot_luc(ht, t):
    """Vải của kế hoạch tốt nhất đã có ở mili giây t; None nếu chưa có."""
    return next((v for luc, v, *_ in reversed(ht) if luc <= t), None)


# ---- Trong lõi ----

def trong_loi(log):
    """{lõi: {ns: {việc: nano giây}, dem: {bộ đếm: tổng}}} và số luồng có tổng việc lệch giờ của luồng quá 0,1 %."""
    ns, dem, lech = defaultdict(Counter), defaultdict(Counter), 0
    for o in log.cuoi("slots"):
        tong = sum(o["ns"].values()) / 1e6
        lech += abs(tong - (o["t1"] - o["t0"])) > max(0.02, 0.001 * (o["t1"] - o["t0"]))
        for ten, n in o["ns"].items():
            loi, viec = ten.rsplit(".", 1)
            ns[loi or "cho"][viec] += n
    for o in log.cuoi("count"):
        for ten, n in o.items():
            if ten not in ("k", "ai", "luong", "t", "tep", "gain", "gia") and isinstance(n, (int, float)):
                dem[o["ai"]][ten] += n
        for i, ten in enumerate(("gain_near", "gain_anywhere", "gain_coarse", "gain_fine")):
            dem[o["ai"]][ten] += o["gain"][i]
    return {l: dict(ns=dict(ns[l]), dem=lam_tron(dem[l], 1)) for l in sorted(ns.keys() | dem.keys())}, lech


def lan_giac(log):
    """{lõi|kiểu: [số lần, tổng giây, số lần ngắn hơn, tổng mm rút được]}."""
    ra = defaultdict(lambda: [0, 0.0, 0, 0.0])
    for o in log.k["nest"]:
        r = ra[f"{o.get('ai')}|{o.get('kieu')}"]
        r[0] += 1
        r[1] += (o["t1"] - o["t0"]) / 1000
        if so_duoc(o.get("dai0")) and so_duoc(o.get("dai1")) and o["dai1"] < o["dai0"] - 1e-3:
            r[2] += 1
            r[3] += o["dai0"] - o["dai1"]
    return {k: [a, round(b, 2), c, round(d, 1)] for k, (a, b, c, d) in sorted(ra.items())}


def lan_thu(log):
    ra = defaultdict(lambda: [0, 0, 0.0])
    for o in log.k["try"]:
        r = ra[f"{o.get('ai')}|{o.get('kieu')}"]
        r[0] += 1
        r[1] += o.get("duoc") is True
        r[2] += (o["t1"] - o["t0"]) / 1000
    return {k: [a, b, round(c, 2)] for k, (a, b, c) in sorted(ra.items())}


def tu_dau(log, so_do):
    """Mỗi sơ đồ của bài cuối đến từ lần giác nào: cùng số bộ, chiều dài lệch không quá 1 mm. Không thấy thì để None."""
    ra = []
    for s in so_do:
        ung = [o for o in log.k["nest"] if so_duoc(o.get("dai1")) and o.get("bo") is not None and bo_cua(o["bo"]) == s["bo"] and abs(o["dai1"] - s["dai"]) <= 1]
        o = min(ung, key=lambda o: abs(o["dai1"] - s["dai"]), default=None)
        ra.append([s["bo"], s["lop"], o and o.get("ai"), o and o.get("kieu"), o and round(o["t1"] / 1000, 1)])
    return ra


# ---- Danh mục phần phải chạy. Mỗi dòng: tên, số lần thấy trong log, và khi nào được bằng 0 ----

NHIEU_CO = "đơn một cỡ thì không có"


def cac_phan(doi, log, nhieu_co):
    """[(tên, số lần, lý do được phép bằng 0 hay "")]."""
    c, m = log.dem, lambda ten, dau="": log.dem("mark", dau, ten=ten)
    loi, _ = trong_loi(log)
    viec = lambda l, v: int(loi.get(l, {}).get("ns", {}).get(v, 0) > 0)
    dem = lambda l, v: int(loi.get(l, {}).get("dem", {}).get(v, 0))
    r = lambda ten, *gia: sum(str(o["gia_tri"]).lower() in gia for o in log.k["route"] if o["ten"] == ten)
    khac = lambda k, t, **dk: len({json.dumps(o.get(t)) for o in log.loc(k, **dk) if o.get(t) is not None})
    phoi = sum(isinstance(o.get("phoi"), list) and sum(map(bool, o["phoi"])) > 1 for o in log.k["nest"])
    nc = lambda n: n if nhieu_co else 0
    if doi == "E03":
        va = int(sum(o.get("patch_tries") or 0 for o in log.loc("nest", ai="nest2")))
        return [("mở đầu bằng nest", min(m("nest_open"), c("nest", ai="nest")), ""),
                ("nest2: liệt kê, giữ chỗ, đo khối, pha chính", min(m(t, "nest2-") for t in ("plan", "hold", "blocks", "main")), ""),
                ("nest2: nối dài", m("join", "nest2-"), "chỉ khi có sơ đồ ngắn nối được trong bàn 12 m"),
                ("co dải và bốc lại từ bể", min(c("try", ai="nest2", kieu="co"), c("try", ai="nest2", kieu="tu be")), ""),
                ("nén tuyến tính", viec("nest2", "lp"), ""), ("vá cải tiến giữa các luồng", va, ""),
                ("kiểm lại bằng nest", c("settle"), ""), ("dồn giờ cuối", m("polish"), ""),
                ("thử thêm tổ hợp", m("try_mixes"), "nest2 đã nhận 97 % giờ, ở máy nào cũng vậy"),
                ("phối nhiều cỡ", nc(c("plan_call")), NHIEU_CO)]
    if doi == "E08":
        return [("hai biến thể free và bundle", min(c("nest", bien_the="free"), c("nest", bien_the="bundle")), ""),
                ("giác mới", c("nest", kieu="moi"), ""), ("giác tiếp từ bố cục cũ", c("nest", kieu="tiep"), ""),
                ("chọn sơ đồ bằng bài toán số nguyên", c("pick", ten="chon_so_do"), ""),
                ("nén cuối: tuyến tính, lõi ép lại, tuyến tính", min(c("polish", ten=t) for t in ("lp", "core", "lp2")), ""),
                ("chia lại số lớp sau nén", c("plan", **{"from": "polish"}), "nén không rút ngắn được thì không có"),
                ("phối nhiều cỡ", nc(phoi), NHIEU_CO)]
    if doi == "E01":
        return [("dựng theo hàng và theo khối, học kiểu hợp", min(c("learn"), c("lean")), ""),
                ("lõi so-do và lõi nester", min(c("nest", ai="so_do"), c("nest", ai="nester")), ""), ("tập trung", m("focus"), ""),
                ("mô hình đoán sơ đồ dài", min(r("ml", "true"), c("pick", ten="chon_mo_hinh")), ""),
                ("dồn giờ, giác chen lúc chọn kế hoạch", min(c("press_kind", loai="ngan"), c("turn")), ""),
                ("ép từng đoạn, luyện kim, nén bậc hai", min(c("windows"), c("anneal"), dem("so_do", "qp")), ""),
                ("ép dài", c("press_kind", loai="dai"), "đơn một cỡ thường không có sơ đồ dài, ở máy nào cũng vậy"),
                ("nhân giống", nc(c("breed")), NHIEU_CO)]
    if doi == "E09":
        return [("giác mới", c("nest", kieu="moi"), ""), ("ghép hai sơ đồ", c("nest", kieu="ghep"), ""),
                ("ép tiếp", c("nest", kieu="tiep", cach=("plain", "pair", "borrow")), ""),
                ("cặp mảnh cài nhau", c("nest", cach="pair"), "chỉ khi có cặp lợi từ 1 %"), ("chặng cuối", c("nest", cach="endgame"), ""),
                ("rút ngắn cuối", c("polish", ten="slp"), ""),
                ("lõi: khám phá, nén, đổi chỗ hai mảnh lớn", min(c("try", kieu="explore"), c("try", kieu="compress"), dem("marker", "swaps")), ""),
                ("phối nhiều cỡ", nc(phoi), NHIEU_CO)]
    if doi == "5NPC":
        # Sơ đồ có số bộ chẵn thì lần giác đầu và lần ép tiếp đầu đều đi theo thế đôi (planner/src/search.rs, reserve), nên mang kiểu `doi`.
        # Có `dai0` là có bài cũ để ép tiếp. Sơ đồ 1 bộ đã ngắn hết mức từ đầu thì engine không giác nữa, nên không đòi (search.rs, check_floor).
        moi = [o for o in log.loc("nest", kieu=("moi", "doi")) if not so_duoc(o.get("dai0"))]
        tiep = [o for o in log.loc("nest", kieu=("tiep", "doi")) if so_duoc(o.get("dai0"))]
        return [("lượt giác đầu: 2 tới 16 bộ và 24 bộ", int(set(range(2, 17)) | {24} <= {bo_cua(o["bo"]) for o in moi}) if not nhieu_co else len(moi), ""),
                ("thế đôi quay 180°", c("nest", kieu="doi"), ""), ("ép tiếp sơ đồ cũ", len(tiep), ""),
                ("lõi riêng period", c("nest", ai="period"), ""), ("Sparrow", c("nest", ai="sparrow"), ""), ("ép tuyến tính", c("lp"), ""),
                ("mảnh lớn trước, mảnh nhỏ sau", c("big_first"), ""), ("phối nhiều cỡ", nc(phoi), NHIEU_CO)]
    if doi == "E05":
        uv = sum(len(q) > 3 and q[3] > 1 for o in log.k["ung_vien"] for kh in o["ke_hoach"] for q in kh)
        dao = min(5, max((o["luong"] for o in log.k["bat_dau"]), default=0) // 4)  # đúng công thức của lõi
        return [("đo mã hàng, lập kế hoạch bằng CP-SAT", min(c("fabric_model"), c("de_xuat")), ""),
                ("đua ba vòng", int(khac("race", "vong") >= 3), "cần từ 3 kế hoạch"), ("4 đảo", c("nest", ai="nest", kieu=("moi", "tiep")) if dao >= 4 else 0, ""),
                ("khung trước, lấp sau", c("route", ten="skeleton"), "cần đơn có mảnh nhỏ gọn để lấp"),
                ("trao đổi giữa các đảo", c("route", ten="islands"), "cần vòng cuối từ 26 giây cho một sơ đồ"),
                ("đẩy mọi mảnh cùng lúc", viec("nest", "push") + viec("nen", "push"), ""),
                ("phá thế kẹt", viec("nest", "disrupt") + viec("nen", "disrupt"), ""),
                ("nén thường và nén phá mạnh", min(r("compress_role", "thuong"), r("compress_role", "pha manh")), ""), ("phối nhiều cỡ", nc(uv), NHIEU_CO)]
    if doi == "E02":
        return [("pha 1, pha 2, pha 3", min(m(f"phase_{i}") for i in (1, 2, 3)), ""), ("khởi đầu đối xứng", c("built", sym=True), ""),
                ("khởi đầu từ sơ đồ có sẵn", c("nest", kieu=("tiep", "ghep")), ""),
                ("bốc cụm xếp lại, đổi chỗ hai mảnh lớn", min(dem("finals-nest", "lns"), dem("finals-nest", "swaps")), ""),
                ("trả lại đối xứng", viec("finals-nest", "symmetry"), ""), ("ép nhẹ, nén tuyến tính", min(c("try", kieu="compress"), c("lp")), ""),
                ("đường nhanh bảng vùng cấm phẳng", r("flat", "true"), ""), ("mượn khuôn của phối cỡ khác", nc(c("nest", kieu="doi co")), NHIEU_CO)]
    if doi == "E07":
        kieu = [sum(o["kinds"][i][0] for o in log.k["kinds"]) for i in range(7)]
        return [("kế hoạch nhanh", c("plan", **{"from": "quick"}), ""), ("chặng fresh", m("fresh", "py-fresh-"), ""),
                ("chặng move: ghép hai sơ đồ", c("nest", kieu="ghep"), "cần hai sơ đồ ghép được dưới trần số bộ"),
                ("chặng move: đổi cỡ", nc(c("nest", kieu="doi co")), NHIEU_CO), ("chặng warm", c("nest", kieu="tiep"), ""),
                ("khởi đầu bằng bin1", c("best", ai="bin1"), ""), ("bảy kiểu xáo", min(kieu), ""), ("ép cả sơ đồ", viec("bin6", "whole"), ""),
                ("kiểm chặt lần cuối", m("certify", "py-fresh-"), "")]
    if doi == "E04":
        return [("nhiều phối cỡ, 8 đội 4 người", c("budget", so_doi=8, doi=4), ""), ("lõi place", c("run", ai="place"), ""), ("lõi nest", c("run", ai="nest"), ""),
                ("ép trên hình thật, tháo ô xếp lại, đánh bóng", min(c("try", kieu=t) for t in ("press", "patch", "polish")), ""),
                ("ép kế hoạch tốt nhất", m("press"), ""), ("nối đuôi hai sơ đồ", m("seams"), "cần hai sơ đồ dưới 400 mảnh"),
                ("chạy thêm", m("extra"), "chỉ chạy khi có dưới 3 phương án"), ("phối nhiều cỡ", nc(phoi), NHIEU_CO)]
    if doi == "E06":
        return [("hai bộ giải cùng đua", min(c("plan", **{"from": "b911"}), c("plan", **{"from": "rustification"})), ""),
                ("b911: luồng dựng, luồng nén, luồng vùng cấm", min(c("build"), c("nest", ai="b911"), c("nest", ai="nfp")), ""),
                ("b911: tuyến tính trên viền gốc", c("lp", ai="b911"), ""), ("rustification: đủ 16 làn", int(khac("nest", "lan", ai="rust") == 16), ""),
                ("lõi cũ: ép tuyến tính", c("lp", ai="old"), ""), ("lõi cũ: đổi hai mảnh lớn khi kẹt", viec("old", "disrupt"), ""),
                ("lõi cũ: trộn hai thế hỏng", c("fuse", ai="old"), "chỉ khi kẹt hai lần ở cùng một chiều dài"),
                ("ghép kế hoạch, trọng tài", min(c("viec", ten="milp", ai="rust"), c("winner")), "")]
    raise KeyError(doi)


DU_PHONG = "dùng đường dự phòng"
THAY_DU_PHONG = {"E01", "E02", "E04", "E07", "E08", "E09"}  # engine có mốc ở chỗ lùi về đường dự phòng


def duong_chay(doi, log):
    """Đường chạy thật nhìn từ log của mốc: danh sách chỗ sai, trống là đúng."""
    gia = defaultdict(list)
    for o in log.k["route"]:
        gia[o["ten"]].append(str(o["gia_tri"]).lower())
    loi = [f"{DU_PHONG} {v}" for v in gia["shelf"] + gia["core_shelf"]] + [DU_PHONG] * bool(gia["fallback"])
    if doi == "E02":  # việc ngắn hơn ngưỡng của engine thì không dựng bảng và đi đường thường, theo đúng thiết kế
        if gia["slots"] != ["4"]:
            loi.append(f"slots = {gia['slots']}")
        phang = {o["tep"] for o in log.k["route"] if o["ten"] == "flat" and str(o["gia_tri"]).lower() == "true"}
        thuong = {o["tep"] for o in log.k["route"] if o["ten"] == "flat"} - phang
        loi += ["lõi dựng thiếu simd"] * any(o["simd"] is not True for o in log.k["run"])
        loi += ["có bảng mà không đi đường nhanh"] * any(o["bang"] is True and o["tep"] in thuong for o in log.k["run"])
        loi += ["cả lượt không có lần nào đi đường nhanh"] * (not phang)
    if doi == "E09":
        if gia["engine"] != ["marker-v3"]:
            loi.append(f"{DU_PHONG}: engine = {gia['engine']}")
        loi += ["chặng cuối bị tắt"] * (gia["endgame"] != ["true"])
    if doi == "E04":
        loi += ["không đi đường chính"] * (gia["own"] != ["true"])
    if doi in ("E06", "E09"):
        loi += ["lõi dựng không có AVX2"] * any(o.get("avx2") is False for o in log.k["run"])
    if doi == "E01":
        loi += [f"{t} = {gia[t]}" for t in ("nester", "ml") if "true" not in gia[t]] + [f"{DU_PHONG}: một phần của engine văng lỗi"] * ("true" in gia["crashed"])
    return loi


def rut_gon(thu_muc, luot, de):
    """Mọi số của một lượt DO mà báo cáo cần."""
    log, doi = Log(thu_muc), luot["doi"]
    don = {c: n for c, n in de["order"].items() if n}
    nhieu_co, mot = len(don) > 1, next(iter(don.values())) if len(don) == 1 else None
    kq = dict(tep=log.tep, dong_hong=log.hong, loi_moc=log.dem("loi_moc"))
    gio, khoang = so_gio(log, doi, luot["giay"], luot["cpu_giay"])
    loi, lech = trong_loi(log)
    kq |= dict(so_gio=gio, loi=loi, luong_lech=lech, giac=lan_giac(log), thu=lan_thu(log), duong=duong_chay(doi, log),
               phan=[[t, int(n), "" if nhieu_co and ly == NHIEU_CO else ly] for t, n, ly in cac_phan(doi, log, nhieu_co)])
    if luot["trang_thai"] == "dat":
        kq["hoi_tu"] = hoi_tu(log, doi, mot, luot["vai_mm"], khoang)
        kq["tu_dau"] = tu_dau(log, luot["so_do"])
    if doi == "E08":
        kq["dung_som"] = log.dem("early_stop", dung=True)
    return kq
