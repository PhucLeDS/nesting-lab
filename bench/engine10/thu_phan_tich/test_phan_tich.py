"""Bài thử của bộ phân tích, trên số liệu giả có đáp số tính tay. Chạy: python test_phan_tich.py"""
import contextlib
import csv
import io
import json
import math
import re
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

GOC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GOC))
import doc_moc
import kiem_ck
import phan_tich as pt

NAN = math.nan


def chu_nhat(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def bang(F, gio=None, A=None, co=None):
    F = np.array(F, float)
    A = np.where(np.isfinite(F), 80.0 if A is None else np.array(A, float)[:, None], NAN)
    return dict(F=F, A=A, co=np.ones(F.shape, bool) if co is None else np.array(co, bool), gio=np.full(F.shape, 110.0) if gio is None else np.array(gio, float))


def log(**tep):
    """Log giả: tên tệp -> các dòng."""
    t = tempfile.TemporaryDirectory()
    for ten, dong in tep.items():
        (Path(t.name) / f"{ten}.jsonl").write_text("".join(d if isinstance(d, str) else json.dumps(d) + "\n" for d in dong), encoding="utf-8")
    kq = doc_moc.Log(t.name)
    t.cleanup()
    return kq


def moc(t, ten, gd):
    return dict(k="mark", t=t, ten=ten, giai_doan=gd, cpu=0)


class XepHang(unittest.TestCase):
    def test_it_file_hong_hon_thi_tren(self):
        # Engine 0 hiệu suất cao hơn nhưng hỏng một file.
        h = pt.xep_hang(bang([[90, 100], [90, 100], [NAN, 100]]))
        self.assertEqual(h["hang"].tolist(), [2, 1])
        self.assertEqual(h["hong"].tolist(), [1, 0])
        self.assertAlmostEqual(h["hs"][0], 100 * 160 / 180)
        self.assertAlmostEqual(h["hs_chung"][1], 80.0)
        self.assertEqual(h["so_chung"], 2)

    def test_hoa_trong_1_cm_thi_xet_gio(self):
        gio = [[110, 100], [110, 100]]
        self.assertEqual(pt.xep_hang(bang([[1000, 1005], [1000, 1005]], gio))["hang"].tolist(), [2, 1])   # chênh đúng 10 mm
        self.assertEqual(pt.xep_hang(bang([[1000, 1005], [1000, 1005.1]], gio))["hang"].tolist(), [1, 2])

    def test_loi_khung_khong_tinh_la_hong(self):
        h = pt.xep_hang(bang([[90, 100], [NAN, 100]], co=[[1, 1], [0, 1]]))
        self.assertEqual((h["hong"].tolist(), h["so"].tolist()), ([0, 0], [1, 2]))

    def test_boc_lai(self):
        n = 200
        F = np.stack([np.full(n, 100.0), np.full(n, 101.0), 101 + np.tile([5.0, -5.0], n // 2)], 1)
        h = pt.xep_hang(bang(F))
        self.assertGreater(h["giu"][0], 0.99)                    # hơn engine 2 khoảng 2,8 lần sai số
        self.assertTrue(0.3 < h["giu"][1] < 0.7)                 # hai engine sau ngang nhau nên hạng chưa chắc
        self.assertAlmostEqual(h["duoi"][0], 80.0)
        self.assertTrue(h["duoi"][2] < h["hs"][2] < h["tren"][2])


class TungCap(unittest.TestCase):
    def test_thang_hoa_thua(self):
        F = [[100, 200], [100, 110], [100, 110.5], [300, 200], [100, NAN], [NAN, 100], [NAN, NAN]]
        r = pt.tung_cap(bang(F))[0, 1]
        self.assertEqual((r["thang"], r["hoa"], r["thua"], r["n"]), (3, 1, 2, 4))
        d = [80 / a * 100 - 80 / b * 100 for a, b in F[:4]]
        self.assertAlmostEqual(r["chenh"], np.mean(d))
        self.assertAlmostEqual(r["se"], np.std(d, ddof=1) / 2)

    def test_45_cap(self):
        rng = np.random.default_rng(1)
        F = 1000 + rng.normal(0, 1, (300, 10))
        F[:, 0] -= 3                                             # chỉ engine 0 tốt hơn thật
        F[:, 9] = F[:, 8]                                        # hai engine y hệt nhau
        c = pt.tung_cap(bang(F))
        self.assertEqual(len(c), 45)
        self.assertTrue(all(c[0, j]["p"] < 0.05 and c[0, j]["chenh"] > 0 for j in range(1, 10)))
        self.assertTrue(all(c[i, j]["p"] >= 0.05 for i, j in c if i))
        self.assertEqual((c[8, 9]["p"], c[8, 9]["hoa"]), (1.0, 300))

    def test_p_chat_hon_so_rieng_tung_cap(self):
        # Chênh vừa đủ 2 lần sai số: đứng riêng thì p khoảng 0,05; so cùng lúc 45 cặp thì không còn rõ.
        rng = np.random.default_rng(2)
        F = 1000 + rng.normal(0, 1, (400, 10))
        d = F[:, 1] - F[:, 0]
        F[:, 1] += -d.mean() + 2.1 * d.std() / 20
        c = pt.tung_cap(bang(F))[0, 1]
        self.assertAlmostEqual(c["chenh"] / c["se"], 2.1, delta=0.1)
        self.assertGreater(c["p"], 0.2)


class VaiMat(unittest.TestCase):
    DE = {"W": 10, "order": {"M": 5}, "pieces": [{"id": "A", "size": "M", "quantity": 2, "vertices": chu_nhat(0, 0, 8, 5)}]}

    def bai(self, so_do):
        m, p = [], []
        for k, (lop, cho) in enumerate(so_do, 1):
            m.append({"marker_id": k, "spreads": lop})
            p += [{"marker_id": k, "set_id": i // 2 + 1, "size": "M", "piece_id": "A", "vertices": chu_nhat(x, y, 8, 5)} for i, (x, y) in enumerate(cho)]
        return {"markers": m, "placements": p}

    def test_bai_lam_tay(self):
        # Sơ đồ 1: 2 bộ dài 18, trống 1 ở đầu trái và 1 ở giữa. Sơ đồ 2: 1 bộ dài 12. Vải 48 × 10, mảnh 400, mất 80.
        bai = self.bai([([1, 1], [(1, 0), (1, 5), (10, 0), (10, 5)]), ([1], [(0, 0), (4, 5)])])
        ck = kiem_ck.cham(self.DE, bai)
        self.assertTrue(ck["dat"], ck["loi"])
        v = pt.vai_mat(self.DE, bai, ck["so_do"])
        self.assertEqual((v["phu"], v["dau"], v["khe"], v["tong"], v["bo"], v["dai"]), (30, 25, 25, 80, 2, 18))

    def test_canh_nghieng_va_hang_trong(self):
        tam_giac = [[0, 0], [10, 0], [0, 10]]
        self.assertAlmostEqual(pt.hai_dau([tam_giac], 10, 10), 50)
        self.assertAlmostEqual(pt.hai_dau([tam_giac], 12, 20), 70)   # 10 hàng trên không có mảnh nào: tính vào khe hở
        self.assertAlmostEqual(pt.hai_dau([[[x, y] for x, y in reversed(tam_giac)]], 10, 10), 50)


class SoGio(unittest.TestCase):
    CPU = [[0, 0], [5, 10], [10, 40]]

    def test_long_nhau(self):
        l = log(dp=[moc(1000, "read", "read"), moc(2000, "search", "nest"), moc(9000, "exit", "idle"),
                    dict(k="viec", t0=3000, t1=6000, trong="plan"), dict(k="viec", t0=4000, t1=5000, trong="write")],
                loi=[moc(2500, "setup", "plan")])
        g, _ = doc_moc.so_gio(l, "E01", 10, self.CPU)
        self.assertEqual(g["loi"], [])
        self.assertEqual(g["gio"], {"read": 2, "nest": 4, "plan": 2, "write": 1, "idle": 1})
        self.assertAlmostEqual(sum(g["cpu"].values()), 40)

    def test_cpu_theo_tung_tien_trinh(self):
        # Cả engine: 1 giây CPU ở giây đầu, rồi 4 nhân chạy hết từ giây 1 tới 9. Điều phối tự dùng 1 giây lúc đọc và 2 giây sau đó,
        # trong đó hàm chọn kế hoạch 1,5 giây. Lõi chạy từ giây 1 tới 9; ở lần sau, từ giây 5 lõi chuyển sang chọn kế hoạch.
        cpu = [[0, 0], [1, 1], [9, 33], [10, 33]]
        dp = [moc(0, "read", "read") | dict(rieng=0), moc(1000, "search", "nest") | dict(rieng=1), moc(9000, "exit", "idle") | dict(rieng=3),
              dict(k="viec", t0=3000, t1=5000, trong="plan", cpu=1.5)]
        loi = [dict(k="dau", t=1000), dict(k="slots", t0=1000, t1=9000, luong=0, ns={})]
        g, _ = doc_moc.so_gio(log(dp=dp, loi=loi), "E01", 10, cpu)
        self.assertEqual((g["cpu"], g["loi"]), ({"read": 1, "nest": 30.5, "plan": 1.5, "idle": 0}, []))
        self.assertEqual(g["gio"], {"read": 1, "nest": 6, "plan": 2, "idle": 1})
        g, _ = doc_moc.so_gio(log(dp=dp, loi=loi + [moc(5000, "x", "plan")]), "E01", 10, cpu)
        self.assertEqual(g["cpu"], {"read": 1, "nest": 14.75, "plan": 17.25, "idle": 0})
        g, _ = doc_moc.so_gio(log(dp=dp), "E01", 10, cpu)         # không có tiến trình nào khác để tính cho: về mốc đang ở
        self.assertEqual(g["cpu"], {"read": 1, "nest": 30.5, "plan": 1.5, "idle": 0})
        dp[2]["rieng"] = 40                                       # điều phối khai nhiều hơn cả engine: sổ không khép
        self.assertTrue(any("giây CPU" in x for x in doc_moc.so_gio(log(dp=dp, loi=loi), "E01", 10, cpu)[0]["loi"]))

    def test_cpu_khi_loi_nam_trong_dieu_phoi(self):
        # 5NPC: luồng điều phối ở mốc `search` (plan) suốt lượt, các luồng khác giác từ giây 2 tới 6.
        g, _ = doc_moc.so_gio(log(dp=[moc(0, "read", "read"), moc(1000, "search", "plan"), moc(9000, "exit", "idle"), dict(k="nest", t0=2000, t1=6000, ai="period"),
                                      dict(k="nest", t0=3000, t1=5000, ai="sparrow")]), "5NPC", 10, [[0, 0], [10, 40]])
        self.assertEqual((g["gio"], g["cpu"]), ({"read": 1, "plan": 8, "idle": 1}, {"read": 4, "plan": 16, "nest": 16, "idle": 4}))

    def test_chia_nho(self):
        l = log(**{"dp": [moc(0, "read", "read"), moc(1000, "nest2", "nest"), moc(9000, "nest2_end", "plan"), moc(9500, "exit", "idle")],
                   "nest2-7": [moc(2000, "plan", "plan"), moc(3000, "main", "nest")]})
        g, _ = doc_moc.so_gio(l, "E03", 10, self.CPU)
        self.assertEqual((g["gio"], g["loi"]), ({"read": 1, "nest": 7, "plan": 1.5, "idle": 0.5}, []))

    def test_khong_khep(self):
        for dong, chu in (([moc(0, "read", "read"), moc(5, "search", "nest")], "đứt"), ([], "không có"), ([moc(0, "read", "read"), moc(10500, "exit", "idle")], "ngoài giờ")):
            self.assertTrue(any(chu in x for x in doc_moc.so_gio(log(dp=dong), "E01", 10, self.CPU)[0]["loi"]), chu)


class HoiTu(unittest.TestCase):
    def test_re_nhat(self):
        self.assertEqual([doc_moc.re_nhat(n, {3: 10, 5: 15}) for n in (8, 6, 7, 15)], [25, 20, math.inf, 45])

    def test_ghep_tu_so_do(self):
        l = log(dp=[dict(k="so_do", t=1000, ai="x", id="1", bo=1, dai=12), dict(k="so_do", t=2000, ai="x", id="2", bo=[2], dai=20),
                    dict(k="so_do", t=3000, ai="x", id="2", bo=2, dai=21), dict(k="plan", t=4000, **{"from": "a"}, vai_mm=95),
                    dict(k="plan", t=4500, **{"from": "a"}, vai_mm=80, that=False), dict(k="plan", t=5000, **{"from": "b"}, vai_mm=89.9)])
        h = doc_moc.hoi_tu(l, "E04", 10, 90, [[0, 4500, "nest", ""], [4500, 9000, "polish", ""]])
        self.assertEqual([(t, v, tu, g) for t, v, tu, g in h], [(1000, 120, "x", "nest"), (2000, 100, "x", "nest"), (4000, 95, "a", "nest"), (5000, 90, "b", "polish")])
        self.assertEqual([doc_moc.tot_luc(h, t) for t in (500, 1000, 3999, 9999)], [None, 120, 100, 90])
        self.assertEqual(len(doc_moc.hoi_tu(l, "E04", None, 90, [[0, 9000, "nest", ""]])), 2)       # đơn nhiều cỡ: chỉ kế hoạch thật

    def test_ghep_theo_ung_vien(self):
        l = log(n=[dict(k="so_do", t=1, ai="nest", id=4, dai=1), dict(k="ung_vien", t=2, ke_hoach=[[[4, 2, 5, 1]], [[5, 3, 3, 1], [6, 1, 1, 1]]]),
                   dict(k="so_do", t=3, ai="nest", id=4, dai=20), dict(k="so_do", t=4, ai="nest", id=5, dai=29), dict(k="so_do", t=5, ai="nest", id=6, dai=11)])
        self.assertEqual([(t, v) for t, v, *_ in doc_moc.hoi_tu(l, "E05", 10, 90, [[0, 9, "nest", ""]])], [(3, 100), (5, 98)])


class TrongLoi(unittest.TestCase):
    def test_lay_dong_cuoi(self):
        s = lambda t1, **ns: dict(k="slots", luong=0, t0=0, t1=t1, ns={k.replace("_", "."): v * 1e6 for k, v in ns.items()})
        c = lambda n: dict(k="count", ai="a", luong=0, t=1, prices=n, moves=2, gain=[1, 0, 0, 0], gia={"near": n})
        l = log(m=[s(10, a_near=10), c(5), s(30, a_near=12, a_fine=8, b_lp=10), c(9), '{"k":"slots","luong'], n=[s(10, a_near=9)])
        loi, lech = doc_moc.trong_loi(l)
        self.assertEqual((loi["a"]["ns"], loi["b"]["ns"], loi["a"]["dem"]["prices"], loi["a"]["dem"]["gain_near"]), ({"near": 21e6, "fine": 8e6}, {"lp": 10e6}, 9, 1))
        self.assertEqual((lech, l.hong), (1, 1))                  # luồng của tệp n thiếu 1 ms; một dòng đứt vì tiến trình bị giết


class DuongChay(unittest.TestCase):
    def test_tung_engine(self):
        r = lambda **k: [dict(k="route", ten=a, gia_tri=b) for a, b in k.items()]
        d = lambda doi, *dong, **tep: doc_moc.duong_chay(doi, log(m=list(dong), **tep))
        self.assertEqual(d("E04", *r(own=True)), [])
        self.assertEqual(d("E04", *r(own=True, fallback=True)), ["dùng đường dự phòng"])     # hai lõi tay trắng, phải nhờ bộ giải dự phòng
        self.assertEqual(len(d("E04", *r(own=False))), 1)
        self.assertEqual(d("E07", *r(fallback=True)), ["dùng đường dự phòng"])
        # E02: việc ngắn không dựng bảng nên đi đường thường là đúng; có bảng mà đi đường thường, hay cả lượt không đi đường nhanh thì sai.
        chay = lambda bang, flat, simd=True: [dict(k="run", simd=simd, bang=bang), *r(flat=flat)]
        self.assertEqual(d("E02", *r(slots=4), a=chay(True, "true"), b=chay(False, "false")), [])
        self.assertEqual(len(d("E02", *r(slots=4), a=chay(True, "true"), b=chay(True, "false"))), 1)
        self.assertEqual(len(d("E02", *r(slots=4), a=chay(False, "false"))), 1)
        self.assertEqual(len(d("E02", *r(slots=2), a=chay(True, "true", simd=False))), 2)
        self.assertEqual(len(d("E02", *r(slots=4, shelf="lõi hỏng"), a=chay(True, "true"), b=r(core_shelf="luồng hỏng"))), 2)
        self.assertEqual(d("E09", *r(engine="marker-v3", endgame=True)), [])
        self.assertEqual(d("E09", *r(engine="marker", endgame=False)), ["dùng đường dự phòng: engine = ['marker']", "chặng cuối bị tắt"])


class DanhMuc(unittest.TestCase):
    SO = {"E03": 10, "E08": 7, "E01": 8, "E09": 8, "5NPC": 8, "E05": 9, "E02": 8, "E07": 9, "E04": 8, "E06": 8}   # số phần phải chạy của mỗi engine

    def test_log_trong(self):
        for d in pt.DOI:
            p = doc_moc.cac_phan(d, log(), True)
            self.assertEqual((len(p), {n for _, n, _ in p}), (self.SO[d], {0}), d)

    def test_5npc_luot_dau_va_ep_tiep(self):
        # Số bộ chẵn thì lần giác đầu mang kiểu `doi`; có `dai0` mới là ép tiếp.
        dau = [dict(k="nest", bo=b, kieu="moi" if b % 2 else "doi", dai0=None) for b in [*range(1, 17), 24]]
        dem = lambda ds: [n for _, n, _ in doc_moc.cac_phan("5NPC", log(a=ds), False)][:3]
        self.assertEqual(dem(dau), [1, 9, 0])
        self.assertEqual(dem(dau[1:]), [1, 9, 0])                            # thiếu 1 bộ thì vẫn đủ
        self.assertEqual(dem(dau[:-1]), [0, 8, 0])
        self.assertEqual(dem(dau + [dict(k="nest", bo=8, kieu="doi", dai0=900.5), dict(k="nest", bo=8, kieu="tiep", dai0=900.5)]), [1, 10, 2])

    def test_moi_ten_deu_co_trong_moc(self):
        """Tên nào bộ phân tích đi tìm thì phải là tên mà bản vá mốc đo của engine đó có ghi."""
        for d in pt.DOI:
            chu = "".join(p.read_text(encoding="utf-8") for p in (GOC.parent / "engines" / d.lower()).glob("moc_do*.patch"))
            if not chu:
                continue
            can = set()

            class Ghi(doc_moc.Log):
                def loc(self, k, dau="", **dk):
                    can.update(x for v in dk.values() for x in (v if isinstance(v, tuple) else (v,)) if isinstance(x, str))
                    return super().loc(k, dau, **dk)

            with tempfile.TemporaryDirectory() as t:
                doc_moc.cac_phan(d, Ghi(t), True)
            thieu = {x for x in can if not re.search(rf"[\"' ]{re.escape(x)}[\"' ]", chu)}
            self.assertEqual(thieu - {"phase_1", "phase_2", "phase_3"}, set(), d)


class LoaiFile(unittest.TestCase):
    def test_dac_diem(self):
        de = {"W": 100, "order": {"M": 1}, "pieces": [{"id": "a", "size": "M", "quantity": 3, "vertices": chu_nhat(0, 0, 30, 40)},
                                                      {"id": "b", "size": "M", "quantity": 1, "vertices": [[0, 0], [20, 0], [20, 10], [10, 10], [10, 20], [0, 20]]}]}
        x = pt.dac_diem(de)
        self.assertEqual(x[:3], [4, 2, 3900])
        self.assertAlmostEqual(x[3], 1200 / 3900)
        self.assertAlmostEqual(x[4], 3900 / 3950)                 # chữ L 300, bao lồi 350
        L = 20 / math.hypot(20, 20)                               # bao lồi chữ L: hẹp nhất là 20 theo cạnh, theo đường chéo là 21,2
        self.assertAlmostEqual(x[5], (3600 * 30 / 50 + 300 * L) / 3900)
        self.assertAlmostEqual(x[6], 18 / 4)

    def test_tuong_quan_va_holm(self):
        self.assertEqual(pt.thu_hang(np.array([3, 1, 3, 2])).tolist(), [3.5, 1, 3.5, 2])
        self.assertAlmostEqual(pt.tuong_quan_hang(np.arange(50), np.arange(50) ** 3)[0], 1)
        self.assertEqual([round(p, 3) for p in pt.holm(np.array([0.04, 0.01, 0.03]))], [0.06, 0.03, 0.06])


    def test_moc_cat_khong_phu_thuoc_ket_qua(self):
        # 80 file, thước đo thứ nhất là 1…80, thước thứ hai là 1…80; 40 file đầu có một engine hỏng. Mốc tứ phân vị vẫn phải lấy từ cả 80 file.
        n = 80
        dd = np.array([[i + 1.0] * len(pt.THUOC) for i in range(n)])
        F = np.full((n, 2), 100.0)
        F[:, 1] += np.arange(n) / 10
        F[:40, 1] = NAN
        r = pt.theo_loai(bang(F), dd)
        self.assertEqual([k for _, k in r[1, 0]["nhom"]], [0, 0, 20, 20])
        self.assertAlmostEqual(r[1, 0]["r"], 1)
        self.assertLess(r[1, 1]["p"], 1e-6)


class GopEngine(unittest.TestCase):
    def test_tran(self):
        r = pt.gop(bang([[100, 90], [100, 120], [100, 105], [NAN, 100]]), 0, np.array([95, 100, 110, 100.0]))
        self.assertAlmostEqual(r["tran"], 100 * 320 / 390)
        self.assertEqual((r["nhat"].tolist(), r["mot_minh"].tolist(), r["n"], r["n_hai"]), ([2, 2], [1, 1], 4, 3))                              # file 1 chênh đúng 10 mm: không tính là một mình; file 4 engine kia hỏng
        self.assertAlmostEqual(r["hai_lan"], 100 * 240 / 295)
        self.assertAlmostEqual(r["bo"][0], 100 * 320 / 390 - 100 * 320 / 415)


class CaBaoCao(unittest.TestCase):
    """24 file, 10 engine, hai mã: engine thứ e tốn 100 + e mét mỗi file. Biết trước mọi hạng."""

    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.TemporaryDirectory()
        t = cls.goc = Path(cls.t.name)
        rng = np.random.default_rng(3)
        ids = [f"{i:06}" for i in range(24)]
        cls.plan = dict(schema=60, muc=[110], ma=[f"{d}_{b}" for b in ("GOC", "DO") for d in pt.DOI], file=[dict(id=i, bang="A") for i in ids] + [dict(id="b1", bang="B")])
        (t / "de").mkdir()
        for i in ids + ["b1"]:
            de = {"W": 1500, "order": {"M": 840}, "pieces": [{"id": "BIMAT", "size": "M", "quantity": 2, "vertices": chu_nhat(0, 0, 400 + int(i[-2:], 36), 700)}]}
            (t / "de" / f"{i}.json").write_text(json.dumps(de))
            for e, d in enumerate(pt.DOI):
                for ban in ("GOC", "DO"):
                    vai = 100_000 * (1 + e / 100) + rng.normal(0, 50)
                    o = dict(file=i, bang="B" if i == "b1" else "A", ma=f"{d}_{ban}", doi=d, ban=ban, muc=110, vi_tri=0, cpu="CPU giả", trang_thai="dat", giay=109.0, giay_bao=110,
                             lan_chay=1, cpu_s=430.0, phan_tram_may=98.6, ram_gb=1.0, tien_trinh=9, steal=0.0, ma_thoat=0, cpu_giay=[[0, 0], [109.0, 430.0]], vai_mm=vai, hieu_suat=8_000_000 / vai,
                             so_do=[dict(id=1, bo=4, co={"M": 4}, lop=210, ban=3, dai=vai / 210)], loi=[], duong=dict(dat=True, thieu=[]), het_ram=0, sot=0, ma_sau=0, giay_sau=None, bam_cay=f"cây {d}_{ban}")
                    if d in ("E04", "E06", "E07", "E08"):
                        o["duong"]["du_phong"] = d == "E04" and i in ids[:3]
                    if d == "E05":                                               # sau.sh chậm; một lượt hết bộ nhớ, sót tiến trình, sau.sh hỏng, khác cây
                        o |= dict(giay_sau=1.5 if i == ids[2] else 0.2)
                        if i == ids[2] and ban == "DO":
                            o |= dict(het_ram=2, sot=1, ma_sau=3, bam_cay="cây khác")
                    if d == "E06" and i in ids[:2]:                              # thiếu một bộ giải: chạy lại rồi đủ, và chạy lại rồi vẫn thiếu
                        o |= dict(lan_chay=2, lan_truoc=dict(trang_thai="dat", het_ram=0))
                        if i == ids[1]:
                            o["duong"] |= dict(thieu_bo_giai=True, du_phong=True)
                    if d == "E01" and ban == "GOC" and i == ids[0]:
                        o |= dict(trang_thai="khong_hop_le", vai_mm=None, hieu_suat=None, so_do=[])
                    if d == "5NPC" and ban == "GOC" and i == ids[1]:
                        o = {k: o[k] for k in ("file", "bang", "ma", "doi", "ban", "muc", "cpu")} | dict(trang_thai="loi_khung", ly_do="giả")
                    p = t / "runs" / "runs-1" / i / f"{d}_{ban}"
                    p.mkdir(parents=True)
                    (p / "luot.json").write_text(json.dumps(o), encoding="utf-8")
                    if o["trang_thai"] == "dat":
                        x = [[0, 0], [0, 700]] * 4
                        (p / "bai.json").write_text(json.dumps(dict(placements=[dict(marker_id=1, vertices=chu_nhat(a, b, 400, 700)) for a, b in x])))
                    if ban == "DO":
                        (p / "moc").mkdir()
                        (p / "moc" / "dp.jsonl").write_text("".join(json.dumps(m) + "\n" for m in (
                            moc(100, "read", "read"), moc(1000, "search", "nest"), dict(k="plan", t=20_000, **{"from": "search"}, vai_mm=vai * 1.1),
                            dict(k="plan", t=100_000, **{"from": "search"}, vai_mm=vai), moc(108_000, "exit", "idle"))))
        (t / "plan.json").write_text(json.dumps(cls.plan), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            pt.gon(t / "runs" / "runs-1", t / "de")
            pt.bao_cao(t / "plan.json", "all", t / "runs", t / "de", t / "report", t / "rieng")
        cls.cong_khai = (t / "report" / "BAO_CAO.md").read_text(encoding="utf-8")
        cls.chi_tiet = (t / "rieng" / "CHI_TIET.md").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.t.cleanup()

    def bang(self, chu, ten):
        """Các dòng của bảng đầu tiên sau tiêu đề có chữ `ten`."""
        phan = chu.split(ten, 1)[1]
        dong = re.search(r"((?:^\|.*\n)+)", phan, re.M).group(1).strip().split("\n")
        return [[o.strip() for o in d.strip("|").split("|")] for d in dong[2:]]

    def test_hang(self):
        b = self.bang(self.cong_khai, "## Bảng 1A")
        self.assertEqual([d[1] for d in b], pt.DOI[1:] + ["E01"])            # E01 ít vải nhất nhưng hỏng một file nên xuống cuối
        self.assertEqual([d[2] for d in b], ["0"] * 9 + ["1"])
        self.assertAlmostEqual(float(b[0][3].replace(",", ".")), 100 * 80 / 101, delta=0.05)

    def test_dem_luot(self):
        self.assertIn("Lượt phải có: 500. Có: 500. Lỗi khung: 1. Đọc log hỏng: 0.", self.cong_khai)
        self.assertIn("chỉ là tạm", self.cong_khai)

    def test_hoi_tu_va_so_gio(self):
        ht = {d[0]: d[1:] for d in self.bang(self.cong_khai, "## Bảng 7")}
        self.assertIn("(24 file chưa có)", ht["E02"][0])
        self.assertAlmostEqual(float(ht["E02"][1].replace(",", ".")), 100 * 80 / 101 / 1.1, delta=0.05)
        self.assertAlmostEqual(float(ht["E02"][9].replace(",", ".")), 100 * 80 / 101, delta=0.05)
        nam = self.bang(self.chi_tiet, "## Bảng 5")
        self.assertEqual(nam[0][2:], ["1,00 / 3,9", "0,00 / 0,0", "107,00 / 422,1", "0,00 / 0,0", "0,00 / 0,0", "0,00 / 0,0", "1,00 / 3,9"])
        sau = {d[0]: d for d in self.bang(self.chi_tiet, "## Bảng 6")}
        self.assertEqual(sau["E02"][3], "10,10")                           # từ 111,1 m xuống 101 m
        self.assertIn("thiếu giờ", sau["E02"][6])

    def test_mot_engine(self):
        """Lượt chỉ chọn một engine vẫn phải ra báo cáo."""
        with contextlib.redirect_stdout(io.StringIO()):
            pt.bao_cao(self.goc / "plan.json", "e05", self.goc / "runs", self.goc / "de", self.goc / "report1", self.goc / "rieng1")
        chu = (self.goc / "report1" / "BAO_CAO.md").read_text(encoding="utf-8")
        self.assertIn("Lượt phải có: 50. Có: 50.", chu)
        self.assertIn("Chỉ có một engine.", chu)

    def test_luot_thu(self):
        """Lượt thử chỉ có vài file: ra đủ báo cáo, không kết luận từ nhóm dưới 20 file."""
        plan = self.plan | dict(file=self.plan["file"][:4] + self.plan["file"][-1:])
        (self.goc / "thu.json").write_text(json.dumps(plan), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            pt.bao_cao(self.goc / "thu.json", "all", self.goc / "runs", self.goc / "de", self.goc / "report2", self.goc / "rieng2")
        self.assertIn("Lượt phải có: 100. Có: 100.", (self.goc / "report2" / "BAO_CAO.md").read_text(encoding="utf-8"))
        self.assertIn("chưa đủ file", (self.goc / "report2" / "BAO_CAO.md").read_text(encoding="utf-8"))
        self.assertIn("Chưa đủ 20 file", (self.goc / "rieng2" / "CHI_TIET.md").read_text(encoding="utf-8"))

    def test_so_khung(self):
        """Hết bộ nhớ, tiến trình sót, sau.sh, mã băm cây, đường dự phòng: mỗi số phải hiện ở phần "Kiểm trước khi đọc"."""
        k = {d[0]: d[1:] for d in self.bang(self.cong_khai, "**DỪNG: 1 lần chạy có tiến trình bị hệ thống tắt vì hết bộ nhớ.**")}
        self.assertEqual(k["E05"][:5], ["1", "1", "1", "1,50 **(quá 1 giây)**", "**KHÁC: E05_DO**"])
        self.assertEqual(k["E01"][:5], ["0", "0", "0", "không có", "giống"])
        self.assertEqual({d: k[d][5] for d in pt.DOI}, {"E01": "chưa theo dõi", "E02": "chưa theo dõi", "E03": "chưa theo dõi", "E04": "3/25", "E05": "chưa theo dõi", "E06": "1/25",
                                                        "E07": "0/25", "E08": "0/25", "E09": "chưa theo dõi", "5NPC": "chưa theo dõi"})
        self.assertEqual({d for d in pt.DOI if k[d][6] == "chưa theo dõi"}, {"E03", "E05", "5NPC"})
        self.assertIn("`E06` thiếu một bộ giải: 4 lượt phải chạy lại, 2/50 lượt vẫn thiếu ở lần lấy kết quả.", self.cong_khai)

    def test_nhan_khong_doi_hang(self):
        """Lượt dùng đường dự phòng hay thiếu một bộ giải vẫn tính vào hạng như mọi lượt đạt."""
        b = {d[1]: d for d in self.bang(self.cong_khai, "## Bảng 1A")}
        self.assertEqual((b["E04"][2], b["E06"][2]), ("0", "0"))
        self.assertAlmostEqual(float(b["E04"][3].replace(",", ".")), 100 * 80 / 103, delta=0.05)

    def test_du_moi_bang(self):
        for k in ("0", "1A", "1B", "2", "3", "7", "10"):
            self.assertIn(f"## Bảng {k}.", self.cong_khai)
        for k in "45689":
            self.assertIn(f"## Bảng {k}.", self.chi_tiet)

    def test_vai_mat_khep(self):
        for d in self.bang(self.chi_tiet, "## Bảng 9"):
            ba = [float(x.replace(",", ".")) for x in d[2:6]]
            self.assertAlmostEqual(sum(ba[:3]), ba[3], delta=0.002)
            self.assertEqual(d[-1], "khép")

    def test_phan_cong_khai_khong_lo(self):
        cot, *dong = csv.reader(io.StringIO((self.goc / "report" / "luot.csv").read_text(encoding="utf-8-sig")))
        self.assertEqual((cot, len(dong)), (pt.COT, 500))
        tat = self.cong_khai + "".join(map(str, dong))
        for chu in ("BIMAT", "vertices", "dai", "Bảng 4", "Bảng 9", "Hai đầu", "Diện tích"):
            self.assertNotIn(chu, tat.replace("## Bảng 9", ""))
        self.assertEqual({d[cot.index("ke_hoach")] for d in dong}, {"4x210", ""})
        self.assertEqual({p.name for p in (self.goc / "report").iterdir()}, {"BAO_CAO.md", "luot.csv"})

    def test_muc(self):
        cot, *dong = csv.reader(io.StringIO((self.goc / "report" / "luot.csv").read_text(encoding="utf-8-sig")))
        m, v, k = cot.index("muc"), cot.index("vai_m"), cot.index("ma")
        dong = [d for d in dong if d[cot.index("file")] not in ("000000", "000001")]
        for g, he in (("55", 1.03), ("220", 0.99)):                          # ở 55 giây, riêng E02 và E03 đổi chỗ
            for d in [d for d in dong if d[m] == "110"]:
                x = he * (1.015 if g == "55" and d[k].startswith("E02") else 1)
                dong.append([g if i == m else f"{float(c) * x}" if i == v else f"{float(c) / x}" if cot[i] == "hieu_suat" else c for i, c in enumerate(d)])
        ghi = self.goc / "muc.csv"
        with ghi.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([cot] + [d for d in dong if d[m] != "110"])
        pt.muc(self.goc / "report" / "luot.csv", ghi, self.goc / "muc.md")
        chu = (self.goc / "muc.md").read_text(encoding="utf-8")
        self.assertIn("22 file, các mức 55, 110, 220 giây", chu)
        self.assertIn("Tùy tài nguyên: E03 hơn khi ít giờ, E02 hơn khi nhiều giờ", next(d for d in chu.split("\n") if d.startswith("| E02 và E03 ")))
        self.assertIn("trong khoảng đã đo): E01, E04, E05", chu)


if __name__ == "__main__":
    unittest.main()
