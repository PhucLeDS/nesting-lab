"""Bài thử các luật của khung, không cần engine nào và không cần quyền root. Chạy: python test_khung.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

GOC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GOC))
try:
    import pwd  # noqa: F401
except ImportError:  # máy Windows không có; các bài thử dưới đây không dùng tới
    sys.modules["pwd"] = types.ModuleType("pwd")
import chay
import duong
import tu_kiem

ENGINES, CAC_ENGINE = GOC.parents[1] / "engines", GOC.parent / "engines"
DOI = sorted(p.name for p in CAC_ENGINE.iterdir() if p.is_dir())
BASH = shutil.which("bash")


def ghi(p, s):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(s, encoding="utf-8", newline="\n")


def sh(lenh, cwd, **bien):
    """Chạy bash với sudo và zstd giả: sudo chỉ chạy thẳng lệnh, và bỏ qua việc tạo thư mục ở gốc máy; zstd chép nguyên tệp."""
    gia = Path(cwd) / "gia"
    ghi(gia / "sudo", '#!/bin/sh\n[ "$1" = install ] || exec "$@"\n')
    ghi(gia / "zstd", '#!/bin/sh\nfor t; do :; done\nexec cat "$t"\n')
    for t in ("sudo", "zstd"):
        (gia / t).chmod(0o755)
    r = subprocess.run([BASH, "-c", 'export PATH="$PWD/gia:$PATH"\n' + lenh], cwd=cwd, env=os.environ | bien, capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


class MoGoi(unittest.TestCase):
    """Bảng mã băm trống chỉ được qua khi engine không khai thư viện nào."""

    def goi(self, thu_vien=None, trong_goi="a", trong_lib=None, hong=False):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            ghi(t / "bench/engine10/mo_goi.sh", (GOC / "mo_goi.sh").read_text(encoding="utf-8"))
            (t / "bench/engines/x1").mkdir(parents=True)
            if thu_vien is not None:
                ghi(t / "bench/engines/x1/thu_vien.txt", thu_vien)
            for cay, noi_dung in (("goi/X1_GOC", trong_goi), ("goi/X1_DO", trong_goi), ("lib/x1", trong_lib)):
                (t / "dung" / cay).mkdir(parents=True)
                if noi_dung:
                    ghi(t / "dung" / cay / "con/tep.txt", noi_dung)
            ma, ra = sh('''set -e; mkdir e10 tai; cd dung
for c in goi/X1_GOC goi/X1_DO lib/x1; do (cd $c && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum) > $c.bang; sha256sum < $c.bang > $c.sha256; done
''' + ("echo khac > goi/X1_DO/con/tep.txt\n" if hong else "") + '''tar -cf ../tai/engine-x1.tar.zst goi lib; cd ..
export E10=$PWD/e10; bash bench/engine10/mo_goi.sh tai''', t)
            return ma, ra

    def test_bang_trong(self):
        self.assertEqual(self.goi()[0], 0)                                             # như 5npc: không có thu_vien.txt
        self.assertEqual(self.goi(thu_vien="# không cần gì\n")[0], 0)
        ma, ra = self.goi(thu_vien="numpy==1\n")
        self.assertNotEqual(ma, 0)
        self.assertIn("HỎNG: bảng mã băm của lib/x1 trống", ra)
        ma, ra = self.goi(trong_goi=None)                                              # cây engine thì không bao giờ được trống
        self.assertNotEqual(ma, 0)
        self.assertIn("HỎNG: bảng mã băm của goi/X1_GOC trống", ra)

    def test_co_thu_vien(self):
        self.assertEqual(self.goi(thu_vien="numpy==1\n", trong_lib="b")[0], 0)
        self.assertNotEqual(self.goi(thu_vien="numpy==1\n", trong_lib="b", hong=True)[0], 0)   # một tệp khác mã băm


class CoDung(unittest.TestCase):
    """Cờ dựng của GOC và DO phải giống nhau, trừ cờ của mốc."""

    def so(self, goc, do):
        with tempfile.TemporaryDirectory() as t:
            dong = lambda ds: "".join(f"ghi_co {d}\n" for d in ds) or ":\n"
            return sh(f'''doi=thu; . "{GOC.as_posix()}/chung.sh"
{dong(goc)}[ ! -e "$TAM/co" ] || mv "$TAM/co" "$TAM/co_GOC"
{dong(do)}[ ! -e "$TAM/co" ] || mv "$TAM/co" "$TAM/co_DO"
so_co''', t)

    def test_so_co(self):
        g = ["'. --bin a' \"$CO_CPU \"", "b.cpp '-O3 -march=x86-64-v3'"]
        d = ["b.cpp '-O3 -march=x86-64-v3'", "'. --bin a' \"$CO_CPU $KHONG_DONG\"", "'. --bin a' \"$CO_CPU $BAT\"", "b.cpp '-O3 -DMOC_BAT -DMOC_TOI_DA_THU=300 -march=x86-64-v3'"]
        ma, ra = self.so(g, d)                                                         # dựng lại cùng chương trình thì lấy lần sau
        self.assertEqual(ma, 0, ra)
        self.assertIn(". --bin a|-C target-cpu=x86-64-v3\n", ra)
        for khac in (["'. --bin a' \"$BAT\"", d[3]], [d[2], "b.cpp '-O2 -DMOC_BAT -march=x86-64-v3'"], [d[2]], []):   # mất cờ CPU, khác mức tối ưu, thiếu một chương trình, không ghi gì
            self.assertNotEqual(self.so(g, khac)[0], 0, khac)

    def test_moi_engine_co_ghi(self):
        """Mỗi dung.sh có ghi cờ, và đếm lệnh AVX2 ở cả hai bản: sau lần đặt cây DO cuối cùng phải còn một lần co_avx2, trực tiếp hay qua hàm."""
        for d in DOI:
            s = (CAC_ENGINE / d / "dung.sh").read_text(encoding="utf-8")
            self.assertRegex(s, r"ghi_co |dung_rust ", d)
            ham = {m[1] for m in re.finditer(r"^(\w+)\(\) \{(.*?)(?:^\}| \}$)", s, re.M | re.S) if "co_avx2" in m[2]} | {"co_avx2"}
            cuoi = s[max(m.start() for m in re.finditer(r"^.*\bdat_(?:do|cay do)\b", s, re.M)):]
            self.assertTrue(any(re.search(rf"\b{h}\b", cuoi) for h in ham), d)


class ChayLai(unittest.TestCase):
    """SO_SANH.md, mục 2: không bao giờ quá hai lần chạy, luôn lấy lần sau."""

    def chay(self, doi, *lan):
        """lan: (quá giờ, thiếu bộ giải, có tệp, vải) của từng lần chạy."""
        bao, con = [], iter(lan)

        def mot_luot(ma, de, giay, tran, bam=None):
            nonlocal nay
            nay = next(con)
            bao.append(giay)
            return dict(qua=nay[0], ma_thoat=0, giay=float(len(bao)), cpu_s=1.0, phan_tram_may=1.0, tien_trinh=1, het_ram=0, ten_tien_trinh=[])

        nay = None
        xem = lambda *_: dict(dat=not nay[1], thieu=[]) | (dict(thieu_bo_giai=True) if nay[1] else {})
        cham = lambda *_: dict(dat=nay[3] > 0, vai_mm=nay[3], hieu_suat=1, so_do=[], loi=[])
        with mock.patch.multiple(chay, mot_luot=mot_luot, cham=cham, co_tep=lambda p: nay[2]), mock.patch.object(duong, "xem", xem):
            kq = chay.chay_va_cham(f"{doi}_GOC", "de", 110, 120)
        return bao, kq

    def test_binh_thuong(self):
        bao, kq = self.chay("E01", (False, False, True, 5))
        self.assertEqual((bao, kq["trang_thai"], kq["lan_chay"], "lan_truoc" in kq), ([110], "dat", 1, False))

    def test_qua_gio(self):
        bao, kq = self.chay("E04", (True, False, True, 5), (False, False, True, 7))
        self.assertEqual((bao, kq["trang_thai"], kq["lan_chay"], kq["vai_mm"], kq["lan_truoc"]["trang_thai"]), ([110, 91.7], "dat", 2, 7, "qua_gio"))
        bao, kq = self.chay("E04", (True, False, True, 5), (True, False, True, 7))
        self.assertEqual((bao, kq["trang_thai"], "vai_mm" in kq, kq["lan_truoc"]["giay"]), ([110, 91.7], "qua_gio", False, 1.0))

    def test_thieu_bo_giai(self):
        bao, kq = self.chay("E06", (False, True, True, 5), (False, False, True, 9))    # lấy lần hai dù kém hơn
        self.assertEqual((bao, kq["trang_thai"], kq["vai_mm"], kq["lan_truoc"]["trang_thai"]), ([110, 110], "dat", 9, "dat"))
        bao, kq = self.chay("E06", (False, True, True, 5), (False, True, True, 9))     # vẫn thiếu: giữ trạng thái, còn nhãn
        self.assertEqual((bao, kq["trang_thai"], kq["vai_mm"], kq["duong"]["thieu_bo_giai"]), ([110, 110], "dat", 9, True))

    def test_khong_qua_hai_lan(self):
        for hai in ((False, True, True, 9), (True, True, True, 9)):                    # lần đầu vừa quá giờ vừa thiếu bộ giải
            bao, kq = self.chay("E06", (True, True, True, 5), hai, (False, False, True, 1))
            self.assertEqual((bao, kq["lan_chay"], kq["trang_thai"]), ([110, 91.7], 2, "qua_gio" if hai[0] else "dat"))
        bao, kq = self.chay("E06", (False, True, True, 5), (True, True, True, 9), (False, False, True, 1))
        self.assertEqual((bao, kq["trang_thai"]), ([110, 110], "qua_gio"))

    def test_hong_thi_khong_chay_lai(self):
        for lan, tt in (((False, True, False, 0), "khong_co_bai"), ((False, True, True, 0), "khong_hop_le")):
            bao, kq = self.chay("E06", lan)
            self.assertEqual((bao, kq["trang_thai"]), ([110], tt))


class NhanDuPhong(unittest.TestCase):
    def xem(self, doi, ten=(), **tep):
        with tempfile.TemporaryDirectory() as t:
            for p, s in tep.items():
                ghi(Path(t) / {"err": "nk/err.txt", "bc": "ra/BC.json", "bai": "ra/ket_qua.json"}[p], s if isinstance(s, str) else json.dumps(s))
            return duong.xem(doi, Path(t), ten)

    def test_e04(self):
        self.assertIs(self.xem("e04", ["place", "nest", "/e10/cay/.cache/main/nest"])["du_phong"], False)
        self.assertIs(self.xem("e04", ["place", "nest", "/e10/cay/baseline/one_way/.cache/nest"])["du_phong"], True)

    def test_e08(self):
        loi = dict(native=True, module="/e10/cay/engine/native/a.so", fallback_used=False, layouts={"M:1": dict(source="engine")})
        self.assertEqual([self.xem("e08", bc=dict(engine=loi | x)).get("du_phong") for x in ({}, dict(fallback_used=True), dict(layouts={"M:1": dict(source="engine"), "M:2": dict(source="shelf (x)")}))],
                         [False, True, True])
        dau = dict(engine=loi | dict(layouts={"M1": dict(source="shelf (first plan)"), "M3": dict(source="engine")}))   # kệ lúc đầu, có ở mọi lượt
        bai = lambda n: dict(placements=[dict(marker_id=1, set_id=k, size="M") for k in range(n) for _ in range(2)])
        self.assertEqual([self.xem("e08", bc=dau, bai=bai(n))["du_phong"] for n in (3, 1)], [False, True])
        self.assertNotIn("du_phong", self.xem("e08"))                                  # không có báo cáo thì không biết

    def test_e06_e07(self):
        self.assertEqual({k: v for k, v in self.xem("e06", bc=dict(engine="portfolio", portfolio=dict(checked=dict(b911={})))).items() if k != "thieu"}, dict(thieu_bo_giai=True, du_phong=True, dat=False))
        kq = self.xem("e06", ["strip", "nest"], bc=dict(engine="portfolio", portfolio=dict(checked=dict(b911={}, rustification={}))))
        self.assertEqual(kq, dict(du_phong=False, dat=True, thieu=[]))
        self.assertEqual([self.xem("e07", err=e)["du_phong"] for e in ("", "Traceback")], [False, True])

    def test_engine_chua_theo_doi(self):
        for d in set(DOI) - duong.THAY_DU_PHONG:
            self.assertNotIn("du_phong", self.xem(d), d)


THU_VIEN = {"OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "PYTHONPATH"}   # biến của thư viện hay của Python, không phải của engine


def bien_doc(cay):
    """Tên mọi biến môi trường mà mã nguồn trong một cây có đọc. Hiểu cả chỗ C++ ghép tên từ một tiền tố: envd("MAP") đọc <tiền tố>MAP."""
    chu = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in Path(cay).rglob("*")
                    if p.suffix in (".py", ".rs", ".cpp", ".hpp", ".h", ".sh", ".toml") and p.is_file())
    ten = set(re.findall(r"""(?:environ(?:\.get|\.setdefault|\.pop)?\s*[(\[]|getenv\(|env::var(?:_os)?\(|_int\()\s*["'](\w+)["']""", chu))
    for ham, dau in re.findall(r'(\w+)\(const char\* n[^{]*\{[^\n]*getenv\(\(std::string\("(\w+)"\) \+ n\)', chu):
        ten |= {dau + t for t in re.findall(rf'\b{ham}\("(\w+)"', chu)}
    return ten


class BienMoiTruong(unittest.TestCase):
    """Đặt sai tên biến thì engine không báo gì, chỉ âm thầm chạy với mặc định."""

    def test_co_that_trong_ma(self):
        dat = {}
        for d in DOI:
            tep = CAC_ENGINE / d / "moi_truong.txt"
            dong = tep.read_text(encoding="utf-8").split("\n") if tep.exists() else []
            chay_sh = (CAC_ENGINE / d / "chay.sh").read_text(encoding="utf-8")
            ten = {x.split("=")[0] for x in dong if x and not x.startswith("#")} | set(re.findall(r"^(\w+)=\S* ", chay_sh, re.M))
            ten |= {t for x in re.findall(r"^unset (.*)$", chay_sh, re.M) for t in x.split()}
            doc = bien_doc(ENGINES / d)
            self.assertEqual(ten - THU_VIEN - doc, set(), d)
            dat[d] = ten - THU_VIEN
        self.assertEqual(dat, {"5npc": set(), "e01": set(), "e02": {"SOLVER_ORCHESTRATOR"}, "e03": {"ENGINE_MAP", "ENGINE_MAP1", "ENGINE_SECOND"}, "e04": {"MAIN_WORKERS"},
                               "e05": {"NEST_CORE"}, "e06": {"IU_RUSTIFICATION_BIN", "IU_CUDA", "IU_NEST_BIN", "IU_ORDER_ENGINE"}, "e07": set(), "e08": set(),
                               "e09": {"CUTPLAN_CORES", "SOLVER_PROCS"}})

    def test_ten_sai_thi_thay(self):
        co = bien_doc(ENGINES / "e03")
        self.assertIn("ENGINE_MAP1", co)
        self.assertFalse({"MAP", "ENGINE_MAPS", "NEST_MAP"} & co)

    def test_khung_dua_dung_cho_engine(self):
        """Biến trong moi_truong.txt tới được tay engine, cùng số giây."""
        with tempfile.TemporaryDirectory() as t, mock.patch.object(chay, "E", Path(t)):
            shutil.copytree(CAC_ENGINE / "e03", Path(t) / "bench/e03")
            b = chay.bien("e03", 91.7, {})
        self.assertEqual({k: v for k, v in b.items() if k.startswith("ENGINE_")} | {"GIAY": b["GIAY"]}, {"ENGINE_MAP": "1", "ENGINE_MAP1": "1", "ENGINE_SECOND": "0.97", "GIAY": "91.7"})


class ThuTu(unittest.TestCase):
    """Thứ tự 20 mã, theo đúng vị trí của từng file trong plan thật."""

    def test_can_bang(self):
        plan = chay.doc_plan(GOC.parent / "plan_engine10_1000.json")
        ma = chay.cac_ma(plan)
        self.assertEqual([m for m, _ in ma], chay.MA)
        cho, cach = Counter(), Counter()
        for i, f in enumerate(plan["file"]):
            if f["bang"] == "A":
                t = chay.thu_tu(i, ma)
                self.assertEqual(sorted(t), sorted(ma))
                cho.update((m, vt) for vt, m in enumerate(t))
                for d in chay.DOI:
                    a, b = t.index((f"{d}_GOC", 110)), t.index((f"{d}_DO", 110))
                    cach[abs(a - b)] += 1
                    cho[d, "GOC trước"] += a < b
        self.assertEqual({n for (_, vt), n in cho.items() if vt != "GOC trước"}, {50})
        self.assertEqual({n for (_, vt), n in cho.items() if vt == "GOC trước"}, {500})
        self.assertEqual((len(cho), dict(cach)), (410, {10: 10_000}))
        self.assertTrue(tu_kiem.thu_tu())

    def test_plan_va_giay(self):
        for t, n in (("thu", 6), ("1000", 1011), ("muc", 100)):
            plan = chay.doc_plan(GOC.parent / f"plan_engine10_{t}.json")
            self.assertEqual((len(plan["file"]), len(chay.cac_ma(plan)), {m.split("_")[0] for m in plan["ma"]}), (n, 20, set(chay.DOI)))
        self.assertEqual(set(json.loads((GOC / "giay.json").read_text(encoding="utf-8"))), set(chay.DOI))
        self.assertEqual({d.lower() for d in chay.DOI}, set(DOI))


if __name__ == "__main__":
    unittest.main()
