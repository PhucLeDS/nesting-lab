#!/usr/bin/env python3
"""Phân tích kết quả 10 engine, đúng theo SO_SANH.md.

phan_tich.py gon RUN DE                              rút gọn từng lượt ngay trên máy chạy: viết gon.json cạnh luot.json
phan_tich.py bao_cao PLAN MA RUNS DE REPORT RIENG    REPORT: phần công khai. RIENG: phần có số đo của đề, để khóa lại
phan_tich.py muc LUOT_1000.csv LUOT_MUC.csv RA.md    mục 7B, cách 2: ghép mức 110 giây với mức 55 và 220 giây
"""
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from functools import cmp_to_key
from itertools import combinations
from pathlib import Path

import numpy as np
import shapely

import doc_moc
import duong

DOI = ["E01", "E02", "E03", "E04", "E05", "E06", "E07", "E08", "E09", "5NPC"]
HONG = {"khong_hop_le", "qua_gio", "hong", "khong_co_bai"}
HOA = 10.0             # mm: tổng vải chênh không quá 1 cm là hòa
LAN, HAT = 10_000, 20261229
LUONG = {"E03": "14", "E08": "4", "E01": "tự chọn (4)", "E09": "8", "5NPC": "16", "E05": "16", "E06": "32", "E02": "4", "E07": "10", "E04": "32"}
DIEU_4 = {"5NPC": "đạt, với lõi riêng", "E09": "chỉ thử với lõi", "E02": "chỉ thử với lõi"}
# Bảng 8: việc nào khớp, việc nào chỉ gần khớp (có dấu sao). Việc không có tên ở đây thì để trống.
S13 = set(doc_moc.VIEC_13)
KHOP = {("5NPC", "period"): (S13, set()), ("5NPC", "sparrow"): (S13 - {"measure_all", "real_edges"}, {"order"}),
        ("E05", "nest"): (S13, {"order", "anywhere"}), ("E05", "nen"): (S13, {"order", "anywhere"}),
        ("E03", "nest2"): (S13, {"order", "near", "anywhere", "coarse", "fine"}),
        ("E01", "so_do"): (S13 - {"coarse", "real_edges"}, {"anywhere"}), ("E01", "nester"): ({"setup", "fine", "plan"}, set()),
        ("E09", "marker"): (S13 - {"measure_all", "real_edges"}, {"order"}), ("E02", "finals-nest"): (S13 - {"measure_all"}, {"order", "real_edges"}),
        ("E07", "bin6"): ({"setup", "round", "order", "coarse", "fine", "real_edges", "plan"}, {"round", "order", "coarse", "fine"}),
        ("E07", "bin1"): (S13 - {"measure_all", "real_edges"}, {"order"}), ("E04", "nest"): (S13 - {"measure_all", "real_edges"}, {"order", "near", "anywhere"}),
        ("E06", "strip"): (S13 - {"measure_all", "real_edges"}, {"order", "place"}), ("E06", "old"): (S13 - {"measure_all", "real_edges"}, {"order", "place"})}


def doc(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


# ---- Vải mất ở đâu: SO_SANH.md, mục 9. Chỉ đọc bài cuối và đề ----

def hai_dau(hinh, L, W):
    """Vải trống ở hai đầu, mm²: mỗi hàng cao 1 mm, từ x = 0 tới mảnh đầu và từ mảnh cuối tới L. Hàng không có mảnh nào thì không tính ở đây."""
    y = np.arange(int(math.ceil(W))) + 0.5
    trai, phai = np.full(len(y), np.inf), np.full(len(y), -np.inf)
    for v in hinh:
        for (x0, y0), (x1, y1) in zip(v, v[1:] + v[:1]):
            if y0 > y1:
                x0, y0, x1, y1 = x1, y1, x0, y0
            a, b = max(0, math.ceil(y0 - 0.5)), min(len(y), math.ceil(y1 - 0.5))
            if a < b:
                x = x0 + (x1 - x0) * (y[a:b] - y0) / (y1 - y0)
                np.minimum(trai[a:b], x, out=trai[a:b])
                np.maximum(phai[a:b], x, out=phai[a:b])
    co = np.isfinite(trai)
    return float((trai[co] + L - phai[co]).sum())


def vai_mat(de, bai, so_do):
    """Ba phần vải mất, mm². so_do: kết quả của bộ kiểm (số bộ, lớp, chiều dài)."""
    W, don = de["W"], sum(de["order"].values())
    dt = {(p["size"], p["id"]): shapely.Polygon(p["vertices"]).area * p["quantity"] for p in de["pieces"]}
    A = sum(n * sum(a for (c, _), a in dt.items() if c == co) for co, n in de["order"].items())
    chinh = min(so_do, key=lambda s: s["dai"] / s["bo"])
    f = chinh["dai"] / chinh["bo"]
    phu = W * sum(s["lop"] * (s["dai"] - s["bo"] * f) for s in so_do)
    dau = don / chinh["bo"] * hai_dau([p["vertices"] for p in bai["placements"] if p["marker_id"] == chinh["id"]], chinh["dai"], W)
    tong = W * sum(s["lop"] * s["dai"] for s in so_do) - A
    return dict(phu=round(phu, 1), dau=round(dau, 1), khe=round(tong - phu - dau, 1), tong=round(tong, 1), A=round(A, 3), W=W,
                bo=chinh["bo"], dai=round(chinh["dai"], 3), so_do=len(so_do))


def gon(run, de_dir):
    n = loi = 0
    for tep in sorted(Path(run).glob("*/*/luot.json")):
        luot, kq = doc(tep), {}
        if luot["trang_thai"] == "loi_khung" and "giay" not in luot:
            continue
        de = doc(Path(de_dir) / f"{luot['file']}.json")
        try:  # một lượt đọc hỏng không được làm mất số của các lượt khác; bao_cao đếm và nêu tên
            if luot["trang_thai"] == "dat":
                kq["vai"] = vai_mat(de, doc(tep.with_name("bai.json")), luot["so_do"])
            if luot["ban"] == "DO":
                kq |= doc_moc.rut_gon(tep.with_name("moc"), luot, de)
        except Exception as e:
            kq["doc_hong"] = f"{type(e).__name__}: {e}"[:200]
            loi += 1
        tep.with_name("gon.json").write_text(json.dumps(kq, ensure_ascii=False), encoding="utf-8", newline="\n")
        n += 1
    print(f"rút gọn {n} lượt, {loi} lượt đọc hỏng")


# ---- Đọc mọi lượt ----

class SoLieu:
    def __init__(self, plan, codes, runs):
        muon = {c.strip().upper() for c in codes.split(",")}
        self.plan = plan
        self.ma = [m for m in plan["ma"] if codes == "all" or m in muon or m.split("_")[0] in muon]
        self.doi = [d for d in DOI if any(m.startswith(d + "_") for m in self.ma)]
        self.file = {b: [f["id"] for f in plan["file"] if f["bang"] == b] for b in "AB"}
        self.luot, self.cheo = {}, []
        for tep in sorted(Path(runs).rglob("luot.json")):
            o = doc(tep)
            g = tep.with_name("gon.json")
            self.luot[o["file"], o["ma"], o["muc"]] = o | {"gon": doc(g) if g.exists() else {}}
        for tep in Path(runs).rglob("cheo.json"):
            self.cheo += doc(tep)

    def lay(self, i, ma, muc=110):
        """Lượt đã tính được; None nếu thiếu hay là lỗi khung."""
        o = self.luot.get((i, ma, muc))
        return None if o is None or o["trang_thai"] == "loi_khung" else o

    def bang(self, ids, ban="GOC", muc=110):
        """Mảng [file, engine]: vải mm (NaN nếu không đạt), A×(1/W) mm, có tính được không, giờ."""
        F, A, co, gio = (np.full((len(ids), len(self.doi)), np.nan) for _ in range(4))
        for a, i in enumerate(ids):
            for b, d in enumerate(self.doi):
                o = self.lay(i, f"{d}_{ban}", muc)
                if o is None:
                    continue
                co[a, b], gio[a, b] = 1, o["giay"]
                if o["trang_thai"] == "dat":
                    F[a, b], A[a, b] = o["vai_mm"], o["hieu_suat"] / 100 * o["vai_mm"]
        return dict(F=F, A=A, co=co == 1, gio=gio)


# ---- Xếp hạng: mục 3 ----

def hang(hong, F, A, gio):
    """Hạng của từng engine, theo ba luật của mục 3. Mảng [..., engine]; dùng chung cho kết quả thật và cho mọi lần bốc lại."""
    with np.errstate(divide="ignore", invalid="ignore"):
        hs = np.where(F > 0, A / F, -1.0)
    x = lambda v: (v[..., :, None], v[..., None, :])
    (h1, h2), (f1, f2), (e1, e2), (g1, g2) = map(x, (hong, F, hs, gio))
    hoa = np.abs(f1 - f2) <= HOA
    hon = (h1 < h2) | ((h1 == h2) & np.where(hoa, g1 < g2, e1 > e2))   # hàng hơn cột
    return 1 + hon.sum(axis=-2)


def xep_hang(b):
    """Bảng 1 trên các file của mảng b, có bốc lại."""
    n = len(b["F"])
    dat = np.isfinite(b["F"])
    hong = (b["co"] & ~dat).astype(float)
    F, A, gio = np.nan_to_num(b["F"]), np.nan_to_num(b["A"]), np.nan_to_num(b["gio"])
    that = hang(hong.sum(0), F.sum(0), A.sum(0), gio.sum(0))
    w = np.random.default_rng(HAT).multinomial(n, np.full(n, 1 / n), size=LAN).astype(float)
    bF, bA = w @ F, w @ A
    with np.errstate(divide="ignore", invalid="ignore"):
        hs, bhs = 100 * A.sum(0) / F.sum(0), 100 * bA / bF
    giu = (hang(w @ hong, bF, bA, w @ gio) == that).mean(0)
    chung = dat.all(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        hs_chung = 100 * A[chung].sum(0) / F[chung].sum(0)
    return dict(hang=that, hong=hong.sum(0).astype(int), hs=hs, duoi=np.nanpercentile(bhs, 2.5, axis=0), tren=np.nanpercentile(bhs, 97.5, axis=0),
                F=F.sum(0), gio=gio.sum(0), giu=giu, hs_chung=hs_chung, so_chung=int(chung.sum()), so=b["co"].sum(0))


# ---- Đối đầu từng cặp: mục 5 ----

def tung_cap(b):
    """45 cặp: thắng, hòa, thua, chênh trung bình, sai số chuẩn, p đã chỉnh."""
    k = b["F"].shape[1]
    cap, hs = list(combinations(range(k), 2)), 100 * b["A"] / b["F"]
    ra, D = {}, []
    for i, j in cap:
        ca = b["co"][:, i] & b["co"][:, j]
        x, y = b["F"][:, i], b["F"][:, j]
        dx, dy = np.isfinite(x), np.isfinite(y)
        hai = ca & dx & dy
        d = np.where(hai, x - y, 0.0)
        thang = int((hai & (d < -HOA)).sum() + (ca & dx & ~dy).sum())
        thua = int((hai & (d > HOA)).sum() + (ca & ~dx & dy).sum())
        ra[i, j] = dict(thang=thang, hoa=int((hai & (np.abs(d) <= HOA)).sum()), thua=thua, n=int(hai.sum()))
        D.append(np.where(hai, hs[:, i] - hs[:, j], 0.0))
    D = np.nan_to_num(np.array(D).T)                       # [file, cặp]
    n = np.array([ra[c]["n"] for c in cap], float)
    def t(tong, vuong):
        with np.errstate(divide="ignore", invalid="ignore"):
            tb = tong / n
            se = np.sqrt(np.maximum(0, vuong - n * tb**2) / (n - 1) / n)
            return tb, se, np.where((n > 1) & (se > 0), np.abs(tb) / se, 0.0)
    vuong = (D**2).sum(0)
    tb, se, that = t(D.sum(0), vuong)
    dau = np.random.default_rng(HAT).integers(0, 2, size=(LAN, len(D))) * 2.0 - 1   # một dấu cho cả 45 cặp ở mỗi file
    lon = t(dau @ D, vuong)[2].max(1)
    for c, cc in enumerate(cap):
        ra[cc] |= dict(chenh=float(tb[c]), se=float(se[c]), p=float((lon >= that[c]).mean()) if that[c] > 0 else 1.0)
    return ra


# ---- Đặc điểm của file, chỉ từ đầu vào: mục 6 ----

THUOC = ["Số mảnh một bộ", "Số loại mảnh", "Diện tích một bộ", "Phần của mảnh lớn nhất", "Độ lõm", "Độ thon", "Số đỉnh trung bình một mảnh"]
MOC_CAT = {0: (19, 25, 30), 3: (0.098, 0.129, 0.164)}


def dac_diem(de):
    q = np.array([p["quantity"] for p in de["pieces"]], float)
    h = [shapely.Polygon(p["vertices"]) for p in de["pieces"]]
    a, loi = np.array([x.area for x in h]), [x.convex_hull for x in h]
    thon = []
    for x in loi:
        v = np.array(x.exterior.coords)[:-1]
        c = np.roll(v, -1, 0) - v
        c /= np.linalg.norm(c, axis=1)[:, None]
        hep = np.ptp(v @ np.stack([-c[:, 1], c[:, 0]]), axis=0).min()        # bề hẹp nhất nằm vuông góc với một cạnh của bao lồi
        thon.append(hep / np.sqrt(((v[:, None] - v[None]) ** 2).sum(-1)).max())
    bo = float(q @ a)
    return [float(q.sum()), float(len(q)), bo, float(a.max() / bo), float(bo / (q @ [x.area for x in loi])), float((q * a) @ thon / bo),
            float(q @ [len(p["vertices"]) for p in de["pieces"]] / q.sum())]


def thu_hang(v):
    """Hạng trung bình khi bằng nhau."""
    u, i, n = np.unique(v, return_inverse=True, return_counts=True)
    return (np.cumsum(n) - (n - 1) / 2)[i]


def tuong_quan_hang(x, y):
    if np.ptp(x) == 0 or np.ptp(y) == 0:  # thước đo không đổi giữa các file: không có gì để tương quan
        return math.nan, 1.0
    r = float(np.corrcoef(thu_hang(x), thu_hang(y))[0, 1])
    if abs(r) >= 1 - 1e-12:
        return r, 0.0
    return r, math.erfc(abs(r) * math.sqrt((len(x) - 2) / (1 - r * r)) / math.sqrt(2))


def holm(p):
    """p đã chỉnh Holm, cùng thứ tự."""
    thu, ra, lon = np.argsort(p), np.empty(len(p)), 0.0
    for k, i in enumerate(thu):
        lon = max(lon, min(1.0, (len(p) - k) * p[i]))
        ra[i] = lon
    return ra


def moc_cat(dd):
    """Ba mốc cắt của mỗi thước đo."""
    return [MOC_CAT.get(t) or np.quantile(dd[:, t], (0.25, 0.5, 0.75)) for t in range(len(THUOC))]


def theo_loai(b, dd):
    """(thước, engine) -> 4 nhóm [chênh, số file], tương quan, p đã chỉnh. Mốc cắt lấy từ mọi file; số chỉ tính trên các file cả nhóm cùng đạt."""
    ok = np.isfinite(b["F"]).all(1)
    hs = 100 * b["A"][ok] / b["F"][ok]
    chenh, x = hs - hs.mean(1, keepdims=True), np.array(dd)[ok]
    cat = moc_cat(np.array(dd))
    if len(x) < 20:
        return {}
    ra, p = {}, []
    for t in range(len(THUOC)):
        nhom = np.searchsorted(cat[t], x[:, t], side="left")
        for e in range(hs.shape[1]):
            r, pp = tuong_quan_hang(x[:, t], chenh[:, e])
            ra[t, e] = dict(nhom=[(float(chenh[nhom == g, e].mean()) if (nhom == g).any() else math.nan, int((nhom == g).sum())) for g in range(4)], r=r)
            p.append(pp)
    for k, pp in zip(ra, holm(np.array(p))):
        ra[k]["p"] = float(pp)
    return ra


# ---- Mỗi file lấy engine tốt nhất: mục 7 ----

def gop(b, dung_dau, F_do):
    F, A = b["F"], b["A"]
    co = np.isfinite(F).any(1)
    F, A = F[co], np.nanmax(A[co], 1)
    hs = lambda f: 100 * A.sum() / f.sum()
    tot = np.nanmin(F, 1)
    tran, thu = hs(tot), np.sort(np.where(np.isfinite(F), F, np.inf), 1)
    bo = []
    for e in range(F.shape[1]):
        con = np.where(np.isfinite(np.delete(F, e, 1)), np.delete(F, e, 1), np.inf).min(1)
        ok = np.isfinite(con)
        bo.append(100 * A[ok].sum() / tot[ok].sum() - 100 * A[ok].sum() / con[ok].sum())
    nhat = np.nan_to_num(F, nan=np.inf) <= tot[:, None] + 1e-9
    mot_minh = nhat & (thu[:, 1] - thu[:, 0] > HOA)[:, None]
    dau, do = F[:, dung_dau], F_do[co]
    hai = np.isfinite(dau) & np.isfinite(do)
    return dict(tran=tran, bo=bo, nhat=nhat.sum(0), mot_minh=mot_minh.sum(0), n=int(co.sum()), n_hai=int(hai.sum()),
                dau=100 * A[hai].sum() / dau[hai].sum(), hai_lan=100 * A[hai].sum() / np.minimum(dau, do)[hai].sum(), tran_hai=100 * A[hai].sum() / tot[hai].sum())


# ---- Viết báo cáo ----

def so(v, n=2):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "–"
    s = f"{v:,.{n}f}".replace(",", " ").replace(".", ",")
    return "0" + s[2:] if s.startswith("-0") and float(v).__round__(n) == 0 else s


def ve(dau, hang_, trai=1):
    """Bảng Markdown. `trai` cột đầu canh trái, còn lại canh phải."""
    return "\n".join(["| " + " | ".join(dau) + " |", "|" + "|".join(["---"] * trai + ["--:"] * (len(dau) - trai)) + "|"]
                     + ["| " + " | ".join(str(o) for o in h) + " |" for h in hang_]) + "\n"


def tb(v):
    v = [x for x in v if x is not None and math.isfinite(x)]
    return sum(v) / len(v) if v else math.nan


class BaoCao:
    def __init__(self, sl):
        self.s, self.doi = sl, sl.doi
        self.muc, self.muc_nay = sl.plan["muc"], sl.plan["muc"][0]
        self.co_do = any(m.endswith("_DO") for m in sl.ma)
        self.thu = list(range(len(self.doi)))

    def luot(self, d, ban, bang="AB", muc=None):
        return [o for k in bang for i in self.s.file[k] if (o := self.s.lay(i, f"{d}_{ban}", muc or self.muc_nay))]

    def gon(self, d, bang="A", dat=False):
        return [(o, o["gon"]) for o in self.luot(d, "DO", bang) if o["gon"] and "doc_hong" not in o["gon"] and (o["trang_thai"] == "dat" or not dat)]

    def du_phong(self, d, ban):
        """Số lượt đạt có dùng đường dự phòng. Không thấy được thì nói là chưa theo dõi, không ghi 0. Chỉ là nhãn: không đổi hạng hay việc so cặp."""
        ngoai, theo_moc = d.lower() in duong.THAY_DU_PHONG, ban == "DO" and d in doc_moc.THAY_DU_PHONG
        if not ngoai and not theo_moc:
            return "chưa theo dõi"
        co = [o["duong"].get("du_phong") is True or any(x.startswith(doc_moc.DU_PHONG) for x in o["gon"].get("duong", []) if theo_moc)
              for o in self.luot(d, ban) if o["trang_thai"] == "dat" and ("du_phong" in o["duong"] or theo_moc and "duong" in o["gon"])]
        return f"{sum(co)}/{len(co)}" if co else "–"

    def so_khung(self):
        """Những số khung ghi về chính các lượt: hết bộ nhớ, tiến trình sót, sau.sh, mã băm của cây đã chạy, đường dự phòng."""
        dong, ra, het = [], [], 0
        for d in self.doi:
            tat = [o for ban in ("GOC", "DO") for g in self.muc for o in self.luot(d, ban, muc=g)]
            ram = [n for o in tat for n in (o["het_ram"], (o.get("lan_truoc") or {}).get("het_ram", 0))]
            het += sum(bool(n) for n in ram)
            sau = [o["giay_sau"] for o in tat if o["giay_sau"] is not None]
            cay = defaultdict(set)
            for o in tat:
                cay[o["ma"]].add(o["bam_cay"])
            khac = sorted(m for m, v in cay.items() if len(v) > 1)
            dong.append([d, "không đo được" if None in ram else sum(n > 0 for n in ram), sum(o["sot"] > 0 for o in tat), sum(o["ma_sau"] != 0 for o in tat),
                         "không có" if not sau else so(max(sau), 2) + (" **(quá 1 giây)**" if max(sau) > 1 else ""), "**KHÁC: " + ", ".join(khac) + "**" if khac else "giống" if tat else "–",
                         self.du_phong(d, "GOC"), self.du_phong(d, "DO")])
        if het:
            ra.append(f"**DỪNG: {het} lần chạy có tiến trình bị hệ thống tắt vì hết bộ nhớ.** Tìm lý do trước khi đọc tiếp.\n")
        ra.append(ve(["Engine", "Lần chạy hết bộ nhớ", "Lượt có tiến trình sót", "Lượt `sau.sh` hỏng", "`sau.sh` lâu nhất (giây, ngoài giờ đo)", "Mã băm cây giữa các job", "Dùng đường dự phòng, `GOC`",
                      "Dùng đường dự phòng, `DO`"], dong))
        ls = [o for ban in ("GOC", "DO") for g in self.muc for o in self.luot("E06", ban, muc=g)] if "E06" in self.doi else []
        if ls:
            ra.append(f"`E06` thiếu một bộ giải: {sum((o.get('lan_truoc') or {}).get('trang_thai') == 'dat' for o in ls)} lượt phải chạy lại, "
                      f"{sum(o['trang_thai'] == 'dat' and o['duong'].get('thieu_bo_giai') is True for o in ls)}/{len(ls)} lượt vẫn thiếu ở lần lấy kết quả. Các lượt đó vẫn tính vào hạng như mọi engine.\n")
        return "\n".join(ra)

    # -- kiểm trước khi đọc --
    def kiem(self):
        s, ra = self.s, []
        mong = [(i, m, g) for k in "AB" for i in s.file[k] for m in s.ma for g in self.muc]
        thieu = [x for x in mong if x not in s.luot]
        khung = [x for x in mong if x in s.luot and s.luot[x]["trang_thai"] == "loi_khung"]
        hong = [x for x in mong if x in s.luot and "doc_hong" in s.luot[x]["gon"]]
        ra.append(f"Lượt phải có: {len(mong)}. Có: {len(mong) - len(thieu)}. Lỗi khung: {len(khung)}. Đọc log hỏng: {len(hong)}.\n")
        for ten, ds in (("Thiếu", thieu), ("Lỗi khung", khung), ("Đọc log hỏng", hong)):
            if ds:
                ra.append(f"- **{ten}:** " + ", ".join(f"{i} {m}" + (f" {g} giây" if len(self.muc) > 1 else "") for i, m, g in ds[:40]) + (" …" if len(ds) > 40 else ""))
        if thieu or khung:
            ra.append("\n**Chưa đủ lượt, nên mọi hạng dưới đây chỉ là tạm.** Chạy lại các job đỏ, mỗi file đủ 20 mã trên một máy.\n")
        dong = []
        cheo = {(r["file"], r["ma"]): not r["lech"] for r in s.cheo}
        for d in self.doi:
            tat = [o for ban in ("GOC", "DO") for g in self.muc for o in self.luot(d, ban, muc=g)]
            do, g = self.luot(d, "DO"), [x for _, x in self.gon(d, "AB")]
            khep = sum(not x["so_gio"]["loi"] and not x["luong_lech"] for x in g)
            kc = [v for (_, m), v in cheo.items() if m.startswith(d + "_")]
            dong.append([d, f"{sum(o['trang_thai'] == 'dat' for o in tat)}/{len(tat)}", f"{sum(o['duong']['dat'] for o in tat)}/{len(tat)}",
                         f"{sum(not x['duong'] for x in g)}/{len(do)}" if do else "–", self.du(d), f"{khep}/{len(do)}" if do else "–", sum(x["loi_moc"] > 0 for x in g),
                         f"{sum(kc)}/{len(kc)}" if kc else "–"])
        ra.append(ve(["Engine", "Lượt đạt", "Đường chạy đúng, nhìn từ ngoài", "Đường chạy đúng, theo mốc", "Đủ logic", "Sổ giờ khép", "Lượt có mốc hỏng", "Kiểm chéo giống"], dong))
        ra.append(self.so_khung())
        ra.append("Trạng thái không đạt, theo loại: " + (", ".join(f"{d} {ban} {t} {n}" for (d, ban, t), n in sorted(Counter(
            (o["doi"], o["ban"], o["trang_thai"]) for o in s.luot.values() if o["trang_thai"] in HONG).items())) or "không có") + ".\n")
        return "\n".join(ra)

    # -- Bảng 0 --
    def phan(self, d):
        """[(tên, % lượt Bảng A, % lượt Bảng B, lý do, thiếu không)]"""
        co = {k: [g["phan"] for _, g in self.gon(d, k)] for k in "AB"}
        ten = next((p for k in "AB" for p in co[k]), [])
        ra = []
        for j, (t, *_) in enumerate(ten):
            ly = max(p[j][2] for k in "AB" for p in co[k])  # lượt nhiều cỡ không được miễn phần phối cỡ
            ty = [100 * tb([float(p[j][1] > 0) for p in co[k]]) if co[k] else math.nan for k in "AB"]
            xem_o = ty[1] if ly == doc_moc.NHIEU_CO else max((v for v in ty if math.isfinite(v)), default=math.nan)
            thieu = xem_o == 0 and ly in ("", doc_moc.NHIEU_CO)
            ra.append((t, *ty, ly if not (ly == doc_moc.NHIEU_CO and not co["B"]) else ly + "; chưa chạy Bảng B", thieu))
        return ra

    def du(self, d):
        p = self.phan(d)
        thieu = [x[0] for x in p if x[-1]]
        return "chưa có số" if not p else "đủ" if not thieu else f"THIẾU {len(thieu)} phần" + ": " + "; ".join(thieu)

    def bang_0(self):
        dong = []
        for d in self.doi:
            p = self.phan(d)
            # Chạy ở bảng này mà bằng 0 ở bảng kia, chưa ghi lý do: không phải thiếu logic, nhưng phải xem lại, có khi do đếm sai.
            dong += [[d, t, so(a, 1), so(b, 1), ("**BẰNG 0, chưa có lý do.** " if thieu else f"Bằng 0 ở Bảng {'A' if a == 0 else 'B'}, xem `LOG.md` mục 3. " if not ly and 0 in (a, b) else "") + ly]
                     for t, a, b, ly, thieu in p]
        return ve(["Engine", "Phần phải chạy", "% lượt, Bảng A", "% lượt, Bảng B", "Ghi chú"], dong, 5)

    # -- Bảng 1 và 2 --
    def bang_1(self, k):
        b = self.b[k]
        if not b["co"].any():
            return "Chưa có lượt nào.\n", None
        h = xep_hang(b)
        self.thu = sorted(range(len(self.doi)), key=lambda e: (h["hang"][e], self.doi[e]))
        dong = []
        for e in self.thu:
            ls = self.luot(self.doi[e], "GOC", k)
            dong.append([h["hang"][e], self.doi[e], h["hong"][e], so(h["hs"][e], 4), f"{so(h['duoi'][e], 3)} – {so(h['tren'][e], 3)}", so(h["F"][e] / 1000, 2),
                         so(h["gio"][e] / 60, 1), so(tb([o["phan_tram_may"] for o in ls]), 1), so(h["hs_chung"][e], 4),
                         so(100 * h["giu"][e], 0) + ("" if h["giu"][e] >= 0.8 else ", **hạng chưa chắc**"), sum(bool(o["ma_thoat"]) for o in ls if o["trang_thai"] == "dat")])
        return (ve(["Hạng", "Engine", "File không đạt", "Hiệu suất chung (%)", "Khoảng 95 %", "Tổng vải (m)", "Tổng giờ (phút)", "% máy đã dùng",
                    f"Hiệu suất trên {h['so_chung']} file cả nhóm cùng đạt", "% lần bốc giữ đúng hạng", "Đạt nhưng mã thoát khác 0"], dong), h)

    def bang_2(self, k="A"):
        dong = []
        for d in self.doi:
            ls = [o for o in self.luot(d, "GOC", k)]
            if ls:
                may = tb([o["phan_tram_may"] for o in ls])
                dong.append([d, LUONG[d], so(may, 1) + ("" if may >= 90 else " **(dưới 90, cần lý do)**"), so(min(o["phan_tram_may"] for o in ls), 1), so(max(o["ram_gb"] for o in ls), 2),
                             max(o["tien_trinh"] for o in ls), so(tb([o["giay"] for o in ls]), 1), sum(o["lan_chay"] == 2 for o in ls), so(tb([o["steal"] for o in ls]), 2), self.du(d)])
        return ve(["Engine", "Luồng báo", "% máy đã dùng", "Thấp nhất", "RAM nhiều nhất (GB)", "Tiến trình và luồng nhiều nhất", "Giờ thật (giây)", "Lượt phải chạy lại", "`steal` (%)", "Đủ logic"], dong)

    def do_ben(self, h):
        ids, b = self.s.file["A"], self.b["A"]
        tat = [[o for d in self.doi for ban in ("GOC", "DO") if (o := self.s.lay(i, f"{d}_{ban}"))] for i in ids]
        steal = np.array([tb([o["steal"] for o in ls]) if ls else math.nan for ls in tat])
        cpu = [ls[0]["cpu"] if ls else "" for ls in tat]
        xem_ = [("Bỏ các file có `steal` trung bình trên 2 %", ~(steal > 2))] + [(f"Chỉ {c}", np.array([x == c for x in cpu])) for c, n in Counter(cpu).most_common() if c and n >= 100]
        dong = []
        for ten, chon in xem_:
            if chon.any():
                h2 = xep_hang({k: v[chon] for k, v in b.items()})["hang"]
                doi_ = [f"{self.doi[e]} {h['hang'][e]}→{h2[e]}" for e in self.thu if h2[e] != h["hang"][e]]
                dong.append([ten, int(chon.sum()), ", ".join(doi_) or "không đổi"])
        return ve(["Xếp lại", "Số file", "Hạng đổi"], dong)

    # -- Bảng 3 --
    def bang_3(self, b):
        c, t = tung_cap(b), self.thu
        o = []
        for x, i in enumerate(t):
            hang_ = [f"**{self.doi[i]}**"]
            for y, j in enumerate(t):
                if x == y:
                    hang_.append("")
                    continue
                r, dau = (c[i, j], 1) if i < j else (c[j, i], -1)
                if x < y:
                    s = ("+" if dau * r["chenh"] > 0 else "") + so(dau * r["chenh"], 3) + f" ± {so(r['se'], 3)}"
                    hang_.append(f"**{s}**" if r["p"] < 0.05 else s)
                else:
                    hang_.append("–".join(str(v) for v in ((r["thang"], r["hoa"], r["thua"]) if dau > 0 else (r["thua"], r["hoa"], r["thang"]))))
            o.append(hang_)
        chua = [f"{self.doi[i]} và {self.doi[j]} (p = {so(r['p'], 3)})" for (i, j), r in c.items() if r["p"] >= 0.05]
        return (ve([""] + [self.doi[e] for e in t], o) + "\nNửa trên: chênh trung bình của hàng trừ cột, điểm phần trăm ± sai số chuẩn, in đậm nếu p đã chỉnh dưới 0,05. "
                "Nửa dưới: thắng–hòa–thua của hàng trước cột.\n\n**Chưa phân biệt được:** " + (", ".join(chua) or "không có cặp nào") + ".\n"), c

    def nhieu(self, d):
        """DO trừ GOC trên các file cả hai cùng đạt ở Bảng A."""
        x = [(a, b) for i in self.s.file["A"] if (a := self.s.lay(i, f"{d}_GOC")) and (b := self.s.lay(i, f"{d}_DO")) and a["trang_thai"] == b["trang_thai"] == "dat"]
        ch = np.array([b["hieu_suat"] - a["hieu_suat"] for a, b in x])
        may = tb([b["phan_tram_may"] - a["phan_tram_may"] for a, b in x])
        return (float(ch.mean()), float(ch.std(ddof=1) / math.sqrt(len(ch))), float(ch.std(ddof=1)) / math.sqrt(2), may, len(ch)) if len(ch) > 1 else (math.nan,) * 4 + (len(ch),)

    def bang_10(self):
        dong = []
        for d in self.doi:
            m, se, nh, may, n = self.nhieu(d)
            ty = abs(m) / se if se else 0.0 if m == 0 else math.inf
            dat = "chưa đủ file" if n < 20 else "đạt" if ty < 3 and abs(may) <= 2 else "**KHÔNG ĐẠT**"
            dong.append([d, n, so(m, 4), so(se, 4), so(ty, 1), so(may, 2), dat, so(nh, 3), DIEU_4.get(d, "không làm được")])
        return ve(["Engine", "Số file", "DO − GOC (điểm)", "Sai số chuẩn", "Tỷ số", "Chênh % máy", "Mốc đo", "Nhiễu của một lượt (điểm)", "Điều kiểm 4"], dong)

    # -- Bảng 7 và mục 7 --
    def hoi_tu(self):
        """{engine: [(hiệu suất, số file chưa có kế hoạch) ở mỗi mốc giây]}; engine chỉ có số ở cuối thì không có trong bảng."""
        ra = {}
        for d in self.doi:
            x = self.gon(d, "A", dat=True)
            if not x or tb([float(any(m[0] < 0.75e3 * o["giay"] for m in g["hoi_tu"])) for o, g in x]) < 0.5:
                continue
            ra[d] = []
            for t in doc_moc.MOC_GIAY:
                v = [(o["hieu_suat"] / 100 * o["vai_mm"], o["vai_mm"] if t * 1000 >= 1e3 * o["giay"] or t == 110 else doc_moc.tot_luc(g["hoi_tu"], t * 1000)) for o, g in x]
                co = [(a, f) for a, f in v if f]
                ra[d].append((100 * sum(a for a, _ in co) / sum(f for _, f in co) if co else math.nan, len(v) - len(co)))
        return ra

    def bang_7(self):
        ht = self.hoi_tu()
        dong = [[d] + ([so(h, 2) + (f" ({n} file chưa có)" if n else "") for h, n in ht[d]] if d in ht else ["không có số giữa chừng"] + [""] * (len(doc_moc.MOC_GIAY) - 1)) for d in self.doi]
        ra = ve(["Engine"] + [f"{t} s" for t in doc_moc.MOC_GIAY], dong)
        if ht:
            dong = []
            for t in (30, 60, 90, 110):
                luc = sorted(((*ht[d][doc_moc.MOC_GIAY.index(t)], d) for d in ht), key=lambda o: -o[0] if math.isfinite(o[0]) else math.inf)
                dong.append([t, " > ".join(d + (f" (thiếu {n} file)" if n else "") for _, n, d in luc)])
            ra += "\nXếp lại theo hiệu suất ở từng mốc, chỉ gồm engine có số giữa chừng. Engine còn thiếu file thì chưa so ngang được ở mốc đó:\n\n" + ve(["Giây", "Thứ tự"], dong, 2)
        return ra

    def muc_7(self, h):
        dau = self.thu[0]
        r = gop(self.b["A"], dau, self.s.bang(self.s.file["A"], "DO")["F"][:, dau])
        ra = [f"- Trần khi gộp, {r['n']} file: **{so(r['tran'], 4)} %**. Engine đứng đầu, {self.doi[dau]}: {so(h['hs'][dau], 4)} %."]
        if r["n_hai"]:
            ra.append(f"- Đối chiếu trên {r['n_hai']} file: {self.doi[dau]} một lượt {so(r['dau'], 4)} %; lấy tốt nhất trong hai lượt GOC và DO của chính nó {so(r['hai_lan'], 4)} %; "
                      f"lấy tốt nhất trong cả nhóm {so(r['tran_hai'], 4)} %. Phần hơn nhờ khác engine: {so(r['tran_hai'] - r['hai_lan'], 4)} điểm.")
        return "\n".join(ra) + "\n\n" + ve(["Engine", "Bỏ engine này thì trần giảm (điểm)", "Số file tốt nhất", "Tốt nhất một mình"],
                                          [[self.doi[e], so(r["bo"][e], 4), r["nhat"][e], r["mot_minh"][e]] for e in self.thu])

    def bang_4(self):
        r = theo_loai(self.b["A"], self.dd)
        if not r:
            return "Chưa đủ 20 file mà cả nhóm cùng đạt.\n"
        ten = lambda t, g: f"{THUOC[t]}, nhóm {g + 1}/4"
        dong, het = [], []
        for e in self.thu:
            o = sorted(((v, t, g, n) for t in range(len(THUOC)) for g, (v, n) in enumerate(r[t, e]["nhom"]) if n >= 20 and r[t, e]["p"] < 0.05), reverse=True)
            viet = lambda ds: "; ".join(f"{ten(t, g)}: {'+' if v > 0 else ''}{so(v, 2)} ({n} file)" for v, t, g, n in ds) or "không thấy"
            dong.append([self.doi[e], viet([x for x in o if x[0] > 0][:2]), viet([x for x in o[::-1] if x[0] < 0][:2])])
            het += [[self.doi[e], THUOC[t], *(f"{so(v, 2)} ({n})" for v, n in r[t, e]["nhom"]), so(r[t, e]["r"], 3), so(r[t, e]["p"], 4)] for t in range(len(THUOC))]
        return (ve(["Engine", "Hai loại mạnh nhất", "Hai loại yếu nhất"], dong, 3) + "\nChỉ nêu loại có p đã chỉnh Holm dưới 0,05 và từ 20 file. Số là hiệu suất trừ trung bình của cả nhóm ở cùng file.\n\n"
                + ve(["Engine", "Thước đo", "Nhóm 1", "Nhóm 2", "Nhóm 3", "Nhóm 4", "Tương quan hạng", "p đã chỉnh"], het, 2))

    def bang_5_6(self):
        nam, sau = [], []
        for d in self.doi:
            tat = self.gon(d)
            x = [(o, g) for o, g in tat if not g["so_gio"]["loi"]]
            if len(x) < len(tat):
                loi = Counter(e for _, g in tat for e in g["so_gio"]["loi"]).most_common(3)
                nam.append([d, f"{len(x)}/{len(tat)}", "**KHÔNG DÙNG sổ giờ của engine này: chưa khép.** " + "; ".join(f"{e} ({n} lượt)" for e, n in loi)] + [""] * (len(doc_moc.GIAI_DOAN) - 1))
            if not x:
                continue
            gd = doc_moc.GIAI_DOAN
            cpu = {k: tb([g["so_gio"]["cpu"].get(k, 0) for _, g in x]) for k in gd}
            nam.append([d, len(x)] + [f"{so(tb([g['so_gio']['gio'].get(k, 0) for _, g in x]), 2)} / {so(cpu[k], 1)}" for k in gd])
            x = [(o, g) for o, g in x if o["trang_thai"] == "dat" and g["hoi_tu"]]
            if not x:
                continue
            A = sum(o["hieu_suat"] / 100 * o["vai_mm"] for o, _ in x)
            dau, cuoi = sum(g["hoi_tu"][0][1] for _, g in x), sum(o["vai_mm"] for o, _ in x)
            duoc, tu = Counter(), Counter()
            for o, g in x:
                for (_, v0, *_), (_, v1, t, gdo) in zip(g["hoi_tu"], g["hoi_tu"][1:]):
                    duoc[gdo] += v0 - v1
                    tu[t] += v0 - v1
                duoc["không rõ"] += g["hoi_tu"][-1][1] - o["vai_mm"]
            diem = 100 * A * (1 / cuoi - 1 / dau)
            tren = lambda v: diem * v / (dau - cuoi) if dau > cuoi else 0.0
            cuoi_20 = [(o["hieu_suat"] / 100 * o["vai_mm"], doc_moc.tot_luc(g["hoi_tu"], 800 * o["giay"]), o["vai_mm"]) for o, g in x]
            cuoi_20 = [c for c in cuoi_20 if c[1]]
            a20 = sum(c[0] for c in cuoi_20)
            them = 100 * a20 * (1 / sum(c[2] for c in cuoi_20) - 1 / sum(c[1] for c in cuoi_20)) if cuoi_20 else math.nan
            sau.append([d, len(x), so(tb([g["hoi_tu"][0][0] / 1000 for _, g in x]), 1), so((dau - cuoi) / len(x) / 1000, 2), so(diem, 3),
                        "; ".join(f"{k}: {so(v / len(x) / 1000, 2)} m, {so(tren(v), 3)} điểm" + (f", {so(1000 * tren(v) / cpu[k], 2)} phần nghìn điểm mỗi giây CPU" if cpu.get(k) else "")
                                  for k, v in duoc.most_common() if v > len(x)), so(them, 3) + (" thiếu giờ" if them >= 0.1 else " gần bão hòa" if them >= 0.03 else " đã bão hòa" if them < 0.03 else ""),
                        "; ".join(f"{k} {so(v / len(x) / 1000, 2)} m" for k, v in tu.most_common() if v > len(x))])
        return (ve(["Engine", "Số lượt"] + doc_moc.GIAI_DOAN, nam) + "\nMỗi ô: giây thật / giây CPU, trung bình trên các lượt có sổ giờ khép. Giờ thật theo luồng điều phối, giây CPU theo từng tiến trình.\n",
                ve(["Engine", "Số lượt", "Có kế hoạch đầu ở giây", "Ngắn đi (m mỗi đơn)", "Bằng (điểm)", "Do giai đoạn nào", "20 % giờ cuối đem lại (điểm)", "Theo tên nguồn trong log"], sau))

    def bang_8(self):
        dong = []
        for d in self.doi:
            loi = defaultdict(Counter)
            for _, g in self.gon(d):
                for l, v in g["loi"].items():
                    loi[l].update(v["ns"])
            if not loi:
                dong.append([d, "lõi dựng sẵn hay chưa có số"] + [""] * (len(doc_moc.VIEC_13) + 1))
            tat_ca = sum(v for ns in loi.values() for k, v in ns.items() if k != "cho")
            for l, ns in sorted(loi.items(), key=lambda t: -sum(t[1].values())):
                tong = sum(v for k, v in ns.items() if k != "cho")
                if l == "cho" or not tong:
                    continue
                co, gan = KHOP.get((d, l), (set(), set()))
                rieng = Counter({k: v for k, v in ns.items() if k not in co and k != "cho"})
                dong.append([d, f"{l} ({so(100 * tong / tat_ca, 0)} % giờ lõi)"] + [(so(100 * ns.get(v, 0) / tong, 1) + ("*" if v in gan else "")) if v in co else "" for v in doc_moc.VIEC_13]
                            + ["; ".join(f"{k} {so(100 * v / tong, 1)}" for k, v in rieng.most_common(6) if v / tong >= 0.0005)])
        return ve(["Engine", "Lõi"] + doc_moc.VIEC_13 + ["Việc riêng, hay việc không khớp"], dong, 2) + "\nPhần trăm giờ của từng lõi, bỏ lúc chờ. Dấu sao: chỉ gần khớp. Ô trống: engine không có việc này, hay không tách được.\n"

    def bang_9(self):
        dong = []
        for d in self.doi:
            v = [(o, o["gon"]["vai"]) for o in self.luot(d, "GOC", "A") if o["trang_thai"] == "dat" and "vai" in o["gon"]]
            if not v:
                continue
            FW = sum(o["vai_mm"] * x["W"] for o, x in v)
            lech = max(abs(o["vai_mm"] * x["W"] - x["A"] - x["phu"] - x["dau"] - x["khe"]) / (o["vai_mm"] * x["W"]) for o, x in v)
            dong.append([d, len(v)] + [so(100 * sum(x[k] for _, x in v) / FW, 3) for k in ("phu", "dau", "khe", "tong")]
                        + [so(float(np.median([x["bo"] for _, x in v])), 1), so(float(np.median([x["dai"] for _, x in v])) / 1000, 2), so(tb([x["so_do"] for _, x in v]), 2), "khép" if lech < 1e-6 else "**KHÔNG KHÉP**"])
        return ve(["Engine", "Số file", "Sơ đồ phụ", "Hai đầu", "Khe hở", "Tổng mất", "Số bộ giữa của sơ đồ chính", "Chiều dài giữa của sơ đồ chính (m)", "Số sơ đồ trong bài", "Sổ vải"], dong) + "\nBa phần mất tính bằng điểm hiệu suất.\n\nRiêng phần hai đầu, theo nhóm diện tích một bộ (nhóm 1 là bộ nhỏ nhất), để đối chiếu suy đoán số 3:\n\n" + self.hai_dau_theo_bo()

    def hai_dau_theo_bo(self):
        t, dong = THUOC.index("Diện tích một bộ"), []
        dt = np.array(self.dd)[:, t]
        nhom = dict(zip(self.s.file["A"], np.searchsorted(moc_cat(np.array(self.dd))[t], dt, side="left")))
        for d in self.doi:
            mat, vai, n = np.zeros(4), np.zeros(4), np.zeros(4, int)
            for o in self.luot(d, "GOC", "A"):
                if "vai" in o["gon"]:
                    g, v = nhom[o["file"]], o["gon"]["vai"]
                    mat[g], vai[g], n[g] = mat[g] + v["dau"], vai[g] + o["vai_mm"] * v["W"], n[g] + 1
            dong.append([d] + [f"{so(100 * m / f, 3)} ({k})" if f else "–" for m, f, k in zip(mat, vai, n)])
        return ve(["Engine", "Nhóm 1 (số file)", "Nhóm 2", "Nhóm 3", "Nhóm 4"], dong)

    def loi_giac(self):
        dong = []
        for d in self.doi:
            x = self.gon(d)
            g_, t_ = defaultdict(lambda: np.zeros(4)), defaultdict(lambda: np.zeros(3))
            for _, g in x:
                for k, v in g["giac"].items():
                    g_[k] += v
                for k, v in g["thu"].items():
                    t_[k] += v
            dong += [[d, "lần giác " + k.replace("|", ", "), so(v[0] / len(x), 1), so(v[1] / len(x), 1), so(100 * v[2] / v[0], 0), so(v[3] / v[2] if v[2] else math.nan, 1)] for k, v in g_.items()]
            if any(g.get("dung_som") for _, g in x):
                dong.append([d, "lượt có dừng sớm (`early_stop`)", so(tb([float(g["dung_som"] > 0) for _, g in x]), 2), "", "", ""])
            dong += [[d, "lần thử " + k.replace("|", ", "), so(v[0] / len(x), 1), so(v[2] / len(x), 1), so(100 * v[1] / v[0], 0), ""] for k, v in t_.items()]
        return ve(["Engine", "Việc", "Số lần mỗi lượt", "Giây mỗi lượt, cộng mọi luồng", "% lần được", "Rút trung bình khi được (mm)"], dong, 2)


COT = ["file", "bang", "ma", "muc", "trang_thai", "hieu_suat", "vai_m", "giay", "cpu_s", "phan_tram_may", "ram_gb", "tien_trinh", "steal", "cpu", "du_logic", "giay_bao", "lan_chay", "ke_hoach"]


def dong_cong_khai(o):
    """Đúng các cột trong danh sách được phép công khai. Thêm cột khác thì phải sửa ở đây, không lấy nguyên cả lượt."""
    thieu = [t for t, n, ly in o["gon"].get("phan", []) if not n and not ly]
    d = {k: o.get(k) for k in COT if k in o}
    d["vai_m"] = round(o["vai_mm"] / 1000, 6) if o.get("vai_mm") else None
    d["du_logic"] = "" if o["ban"] == "GOC" or not o["gon"].get("phan") else "thiếu" if thieu else "đủ"
    d["ke_hoach"] = " ".join(f"{s['bo']}x{s['lop']}" for s in o.get("so_do") or []) if o["trang_thai"] == "dat" else ""
    return [d.get(k) for k in COT]


def ghi_csv(tep, dau, dong):
    with open(tep, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([dau, *dong])


def bao_cao(plan, codes, runs, de_dir, report, rieng):
    plan = doc(plan)
    s = SoLieu(plan, codes, runs)
    r = BaoCao(s)
    for p in (report, rieng):
        Path(p).mkdir(parents=True, exist_ok=True)
    c = ["# Kết quả 10 engine\n", "Cách tính và luật đọc: `bench/engine10/SO_SANH.md`. Hạng lấy từ mã `GOC`; mã `DO` chỉ để phân tích.\n",
         "Hai giới hạn: Bảng A mỗi đơn chỉ có một cỡ, nên phần phối cỡ gần như không được thử. Điểm ở đây là của 4 vCPU trong 110 giây; không so với điểm đo ở đề, giờ hay máy khác.\n",
         "## Kiểm trước khi đọc\n", r.kiem()]
    rr = ["# Phần chi tiết, có số đo của đề và của sơ đồ. Không để công khai\n"]
    if r.co_do:
        c += ["## Bảng 0. Đủ logic\n", r.bang_0()]
    h = None
    for muc in r.muc:
        r.muc_nay, r.b = muc, {k: s.bang(s.file[k], muc=muc) for k in "AB"}
        for k, ten in (("A", "file train một cỡ, dùng để xếp hạng"), ("B", "đề gốc của ban tổ chức, chỉ để tham khảo")):
            if s.file[k]:
                b1, hk = r.bang_1(k)
                c += [f"## Bảng 1{k}{'' if len(r.muc) == 1 else f', mức {muc} giây'}. Xếp hạng trên {len(s.file[k])} {ten}\n", b1]
                h = hk if k == "A" else h
                if hk and k == "A" and len(r.muc) == 1:
                    c += ["## Bảng 2. Máy có được dùng hết không\n", r.bang_2(), r.do_ben(hk)]
    if len(r.muc) > 1:  # plan đổi mức: chỉ xếp hạng ở đây; so các mức thì dùng lệnh `muc`
        c.append("So giữa các mức: tải `luot.csv` của lượt này và của lượt 1.000 file, rồi chạy `phan_tich.py muc`.\n")
    elif h:
        r.bang_1("A")  # đặt lại thứ tự theo Bảng A
        b3, cap = r.bang_3(r.b["A"]) if len(r.doi) > 1 else ("Chỉ có một engine.\n", {})
        c += ["## Bảng 3. Đối đầu từng cặp, Bảng A\n", b3]
        ghi_csv(Path(rieng) / "cap.csv", ["engine 1", "engine 2", "thắng", "hòa", "thua", "file cả hai đạt", "chênh (điểm)", "sai số chuẩn", "p đã chỉnh"],
                [[r.doi[i], r.doi[j], v["thang"], v["hoa"], v["thua"], v["n"], v["chenh"], v["se"], v["p"]] for (i, j), v in cap.items()])
        if len(r.doi) > 1:
            c += ["## Mỗi file lấy engine tốt nhất\n", r.muc_7(h)]
        if r.co_do:
            c += ["## Bảng 7. Đường hội tụ, mã `DO`\n", r.bang_7(), "## Bảng 10. Mốc đo có làm đổi engine không\n", r.bang_10()]
            b5, b6 = r.bang_5_6()
            rr += ["## Bảng 5. Sổ giờ\n", b5, "## Bảng 6. Phần đem lại của từng giai đoạn\n", b6, "## Bảng 8. Giờ trong lõi\n", r.bang_8(), "## Các lần giác và các lần thử\n", r.loi_giac()]
        r.dd = [dac_diem(doc(Path(de_dir) / f"{i}.json")) for i in s.file["A"]]
        rr += ["## Bảng 4. Mạnh yếu theo loại file\n", r.bang_4(), "## Bảng 9. Vải mất ở đâu\n", r.bang_9()]
        ghi_csv(Path(rieng) / "dac_diem.csv", ["file", *THUOC], [[i, *x] for i, x in zip(s.file["A"], r.dd)])
    tat = [s.luot[k] for k in sorted(s.luot, key=lambda k: (k[0], DOI.index(k[1].split("_")[0]), k[1], k[2]))]
    ghi_csv(Path(report) / "luot.csv", COT, [dong_cong_khai(o) for o in tat])
    with open(Path(rieng) / "luot.jsonl", "w", encoding="utf-8", newline="\n") as f:
        f.writelines(json.dumps(o, ensure_ascii=False) + "\n" for o in tat)
    (Path(report) / "BAO_CAO.md").write_text("\n".join(c), encoding="utf-8", newline="\n")
    (Path(rieng) / "CHI_TIET.md").write_text("\n".join(rr), encoding="utf-8", newline="\n")
    print(f"báo cáo từ {len(tat)} lượt")


# ---- Mục 7B, cách 2 ----

def muc(tep_1000, tep_muc, ra):
    """Mọi file train cùng một khổ vải nên hiệu suất × mét vải là đủ để cộng."""
    d = defaultdict(dict)
    for tep in (tep_1000, tep_muc):
        for o in csv.DictReader(Path(tep).read_text(encoding="utf-8-sig").splitlines()):
            if o["ma"].endswith("_GOC") and o["bang"] == "A" and o["trang_thai"] != "loi_khung":
                d[int(o["muc"])][o["file"], o["ma"][:-4]] = o
    muc_ = sorted(d)
    ids = sorted(set.intersection(*({i for i, _ in d[m]} for m in muc_)))
    doi = [x for x in DOI if all((i, x) in d[m] for m in muc_ for i in ids)]
    ket, cap = {}, {}
    for m in muc_:
        o = [[d[m][i, x] for x in doi] for i in ids]
        lay = lambda f: np.array([[f(v) for v in h] for h in o])
        F = lay(lambda v: float(v["vai_m"]) * 1000 if v["trang_thai"] == "dat" else math.nan)
        b = dict(F=F, A=F * lay(lambda v: float(v["hieu_suat"] or "nan")) / 100, co=np.ones(F.shape, bool), gio=lay(lambda v: float(v["giay"])))
        ket[m], cap[m] = xep_hang(b), tung_cap(b)
    thu = sorted(range(len(doi)), key=lambda e: ket[muc_[-1]]["hang"][e])
    c = [f"# Hạng có đổi khi tài nguyên đổi không: {len(ids)} file, các mức {', '.join(map(str, muc_))} giây\n",
         ve(["Engine"] + [f"Hạng ở {m} s" for m in muc_] + [f"Hiệu suất ở {m} s" for m in muc_] + [f"Thêm từ {muc_[0]} lên {muc_[-1]} s (điểm)"],
            [[doi[e]] + [ket[m]["hang"][e] for m in muc_] + [so(ket[m]["hs"][e], 3) for m in muc_] + [so(ket[muc_[-1]]["hs"][e] - ket[muc_[0]]["hs"][e], 3)] for e in thu])]
    dong = []
    for i, j in combinations(range(len(doi)), 2):
        ch = [cap[m][i, j] for m in muc_]
        ro = [doi[i] if r["chenh"] > 0 else doi[j] for r in ch if r["p"] < 0.05]     # ai hơn, ở các mức phân biệt được
        doi_chieu = len({r["chenh"] > 0 for r in ch}) > 1
        if len(set(ro)) > 1:
            doc_ = f"Tùy tài nguyên: {ro[0]} hơn khi ít giờ, {ro[-1]} hơn khi nhiều giờ" if ro[0] != ro[-1] else "Tùy tài nguyên, không theo một chiều"
        elif doi_chieu:
            doc_ = "Hai engine này ngang nhau trong mức đo được"
        elif len(ro) < len(muc_):
            doc_ = "Cùng chiều, chưa phân biệt được ở mọi mức"
        else:
            continue
        dong.append([f"{doi[i]} và {doi[j]}"] + [so(r["chenh"], 3) + (" rõ" if r["p"] < 0.05 else "") for r in ch] + [doc_])
    c += ["Các cặp không giữ nguyên và rõ ở mọi mức:\n", ve(["Cặp"] + [f"Chênh ở {m} s" for m in muc_] + ["Đọc"], dong),
          "Giữ nguyên hạng ở mọi mức (hơn nhờ thuật toán, không phụ thuộc mức tài nguyên trong khoảng đã đo): "
          + (", ".join(doi[e] for e in thu if len({ket[m]["hang"][e] for m in muc_}) == 1) or "không có") + ".\n"]
    bo = [x for x in DOI if x not in doi and any(e == x for m in muc_ for _, e in d[m])]
    if bo:
        c.append(f"**Thiếu lượt nên không xếp:** {', '.join(bo)}.\n")
    Path(ra).write_text("\n".join(c), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    viec = {"gon": gon, "bao_cao": bao_cao, "muc": muc}.get(sys.argv[1] if len(sys.argv) > 1 else "")
    sys.exit(viec(*sys.argv[2:]) if viec else __doc__)
