"""Bài thử của bộ kiểm chung kết. Chạy: python -m unittest discover -s bench/engine10/thu_ck"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import kiem_ck

HINH = {"S": (60, 80), "M": (64, 84), "L": (68, 88), "XL": (72, 92)}


def chu_nhat(w, h, x=0, y=0):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def lat180(v, tx, ty):
    return [[tx - x, ty - y] for x, y in v]


# Hai ví dụ ở mục 3.3 của đề.
DE1 = {"W": 1500, "order": {"S": 60, "M": 30}, "pieces": [
    {"id": "R1", "size": c, "quantity": 1, "vertices": chu_nhat(*HINH[c])} for c in ("S", "M")]}
BAI1 = {"markers": [{"marker_id": 1, "spreads": [30]}], "placements": [
    {"marker_id": 1, "set_id": 1, "size": "S", "piece_id": "R1", "vertices": [[0, 0], [60, 0], [60, 80], [0, 80]]},
    {"marker_id": 1, "set_id": 2, "size": "S", "piece_id": "R1", "vertices": [[120, 80], [60, 80], [60, 0], [120, 0]]},
    {"marker_id": 1, "set_id": 3, "size": "M", "piece_id": "R1", "vertices": [[120, 0], [184, 0], [184, 84], [120, 84]]}]}
DE2 = {"W": 1500, "order": {"S": 200, "M": 275, "L": 250, "XL": 200}, "pieces": [
    {"id": "R1", "size": c, "quantity": 1, "vertices": chu_nhat(*HINH[c])} for c in HINH]}


def vi_du_2():
    bai = {"markers": [], "placements": []}
    for k, (cac_co, lop) in enumerate(((["S", "S", "M", "M", "L", "L", "XL", "XL"], 80), (["S", "M", "L", "XL"], 40), (["M", "L"], 50), (["M"], 25)), 1):
        bai["markers"].append({"marker_id": k, "spreads": [lop]})
        y = 0
        for b, c in enumerate(cac_co, 1):
            w, h = HINH[c]
            bai["placements"].append({"marker_id": k, "set_id": b, "size": c, "piece_id": "R1", "vertices": chu_nhat(w, h, 0, y)})
            y += h
    return bai


# Một đơn một cỡ như file train: mảnh lớn A (400 × 300) và hai mảnh lõm B, 840 sản phẩm.
A = chu_nhat(400, 300)
B = [[0, 0], [200, 0], [200, 50], [50, 50], [50, 200], [0, 200]]
DE = {"W": 1000, "order": {"M": 840}, "pieces": [
    {"id": "A", "size": "M", "quantity": 1, "vertices": A}, {"id": "B", "size": "M", "quantity": 2, "vertices": B}]}


def doi(v, x, y):
    return [[a + x, b + y] for a, b in v]


def bai():
    """Một bộ: A ở góc dưới, hai mảnh lõm cài vào nhau phía trên."""
    return {"markers": [{"marker_id": 1, "spreads": [840]}], "placements": [
        {"marker_id": 1, "set_id": 1, "size": "M", "piece_id": "A", "vertices": doi(A, 0, 0)},
        {"marker_id": 1, "set_id": 1, "size": "M", "piece_id": "B", "vertices": doi(B, 0, 300)},
        {"marker_id": 1, "set_id": 1, "size": "M", "piece_id": "B", "vertices": lat180(B, 250, 550)}]}


def loi(de, b):
    return {e["ma"] for e in kiem_ck.cham(de, b)["loi"]}


class Dat(unittest.TestCase):
    def test_vi_du_1(self):
        k = kiem_ck.cham(DE1, BAI1)
        self.assertEqual((k["dat"], k["so_do"][0]["dai"], k["vai_mm"]), (True, 184, 184 * 30))
        self.assertAlmostEqual(k["hieu_suat"], 100 * (60 * 4800 + 30 * 5376) / (184 * 30 * 1500))

    def test_vi_du_2(self):
        k = kiem_ck.cham(DE2, vi_du_2())
        self.assertTrue(k["dat"], k["loi"])
        self.assertEqual([s["bo"] for s in k["so_do"]], [8, 4, 2, 1])
        self.assertEqual(k["vai_mm"], 72 * 80 + 72 * 40 + 68 * 50 + 64 * 25)

    def test_cham_canh_cham_goc_va_cai_vao_nhau(self):
        self.assertEqual(loi(DE, bai()), set())           # A chạm B, hai B chạm nhau và cài vào nhau
        b = bai()
        b["placements"][1]["vertices"] = doi(B, 400, 300)  # chỉ còn chạm góc của A
        b["placements"][2]["vertices"] = lat180(B, 650, 550)
        self.assertEqual(loi(DE, b), set())

    def test_chong_5_phan_nghin(self):
        b = bai()
        b["placements"][1]["vertices"] = doi(B, 0, 299.995)
        self.assertEqual(loi(DE, b), set())

    def test_lech_toa_do_trong_sai_so(self):
        b = bai()
        b["placements"][0]["vertices"][2][0] += 0.01
        b["placements"][0]["vertices"][0][1] -= 0.01
        self.assertEqual(loi(DE, b), set())

    def test_mot_so_do_hai_ban(self):
        b = bai()
        b["markers"][0]["spreads"] = [440, 400]
        k = kiem_ck.cham(DE, b)
        self.assertEqual((k["dat"], k["so_do"][0]["ban"], k["so_do"][0]["lop"]), (True, 2, 840))

    def test_hai_so_do_chung_set_id_va_truong_thua(self):
        b = bai()
        b["markers"] = [{"marker_id": 1, "spreads": [400], "note": 1}, {"marker_id": 2, "spreads": [440]}]
        b["placements"] += [dict(p, marker_id=2, angle=0) for p in copy.deepcopy(b["placements"])]
        self.assertEqual(loi(DE, b), set())


class BiBat(unittest.TestCase):
    def sua(self, ham, ma, de=DE):
        b = bai()
        ham(b)
        self.assertIn(ma, loi(de, b))

    def dat_dinh(self, i, v, ma):
        self.sua(lambda b: b["placements"][i].update(vertices=v), ma)

    def test_chong_2_phan_tram(self):
        self.dat_dinh(1, doi(B, 0, 299.98), "chong")

    def test_nam_tron_va_trung_khit(self):
        self.dat_dinh(1, doi(B, 50, 50), "chong")
        self.dat_dinh(2, doi(B, 0, 300), "chong")
        self.assertEqual(kiem_ck.cham(DE, bai())["loi"], [])

    def test_hinh_dang(self):
        b1 = doi(B, 0, 300)
        self.dat_dinh(1, [[200 - x, y] for x, y in b1], "hinh_dang")            # lật
        self.dat_dinh(1, [[200 - y, x + 300] for x, y in B], "hinh_dang")       # xoay 90 độ
        self.dat_dinh(0, [[x * 1.0001, y * 1.0001] for x, y in A], "hinh_dang")  # mảnh 400 mm: phóng thế này lệch 0,04 mm
        self.dat_dinh(1, b1[1:] + b1[:1], "hinh_dang")                          # đổi đỉnh đầu
        self.dat_dinh(1, b1[::-1], "hinh_dang")                                 # đảo thứ tự
        self.dat_dinh(1, b1[:-1], "hinh_dang")                                  # thiếu một đỉnh

    def test_ngoai_vai(self):
        self.dat_dinh(0, doi(A, 0, -0.02), "ngoai_vai")
        self.dat_dinh(0, doi(A, -0.02, 0), "ngoai_vai")
        self.dat_dinh(0, doi(A, 300, 700.02), "ngoai_vai")

    def test_sai_don(self):
        for n in (839, 841):
            self.sua(lambda b: b["markers"][0].update(spreads=[n]), "sai_don")

    def test_thieu_thua_manh(self):
        self.sua(lambda b: b["placements"].pop(), "thieu_thua_manh")
        self.sua(lambda b: b["placements"].append(dict(b["placements"][0], vertices=doi(A, 500, 0))), "thieu_thua_manh")

    def test_bo_hai_co(self):
        b = copy.deepcopy(BAI1)
        b["placements"][2]["set_id"] = 1
        self.assertIn("bo_nhieu_co", loi(DE1, b))

    def test_so_do(self):
        self.sua(lambda b: b["markers"].append(dict(b["markers"][0])), "marker_trung")
        self.sua(lambda b: b["placements"][0].update(marker_id=7), "manh_ngoai_so_do")
        self.sua(lambda b: b["markers"].append({"marker_id": 2, "spreads": [1]}), "so_do_trong")
        self.sua(lambda b: b["placements"][0].update(piece_id="Z"), "manh_la")
        for lop in ([0], [-1], [1.5], [], None, [True], ["840"], 840):
            self.sua(lambda b: b["markers"][0].update(spreads=lop), "spreads")

    def test_moi_loi_deu_duoc_neu(self):
        b = bai()
        b["markers"][0]["spreads"] = [839]
        b["placements"][0]["vertices"] = doi(A, 0, -0.02)
        b["placements"][1]["vertices"] = doi(B, 0, 299.9)
        self.assertEqual(loi(DE, b), {"sai_don", "ngoai_vai", "chong"})

    def test_tep_hong(self):
        with tempfile.TemporaryDirectory() as t:
            tep = Path(t) / "ra.json"
            for chu in ("", "{", "[]", "null", "[" * 100000, '{"markers": 1, "placements": []}', '{"markers": [], "placements": [1]}',
                        json.dumps(bai()).replace("400", "NaN"), json.dumps(bai()).replace("400", "Infinity"),
                        json.dumps(bai()).replace("400", "1" + "0" * 400), json.dumps(bai()).replace("400", '"x"'), "\xff"):
                tep.write_text(chu, encoding="latin-1")
                k = kiem_ck.cham_tep(DE, tep)
                self.assertFalse(k["dat"])
                self.assertTrue(k["loi"])


if __name__ == "__main__":
    unittest.main()
