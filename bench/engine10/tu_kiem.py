#!/usr/bin/env python3
"""tu_kiem.py: thử khung bằng engine giả, trên chính máy GitHub. Chạy bằng sudo, trước mọi engine thật. Sai một dòng thì dừng."""
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

import chay

E = chay.E
DE = {"W": 100, "order": {"M": 840}, "pieces": [{"id": "A", "size": "M", "quantity": 1, "vertices": [[0, 0], [50, 0], [50, 40], [0, 40]]}]}
BAI = {"markers": [{"marker_id": 1, "spreads": [840]}],
       "placements": [{"marker_id": 1, "set_id": 1, "size": "M", "piece_id": "A", "vertices": DE["pieces"][0]["vertices"]}]}
SAI = {**BAI, "markers": [{"marker_id": 1, "spreads": [839]}]}
QUAY = "for i in $(seq {n}); do timeout {s} sh -c 'while :; do :; done' & done; wait\n"
RA = "/e10/ra/ket_qua.json"
loi = []


def gia(ten, script):
    """Một engine giả: cây trống và một tệp chay.sh."""
    for ma in (f"{ten}_GOC", f"{ten}_DO"):
        chay.moi(E / "goi" / ma)
    chay.moi(E / "lib" / ten.lower())
    chay.moi(E / "bench" / ten.lower())
    (E / "bench" / ten.lower() / "chay.sh").write_text(script, encoding="utf-8", newline="\n")


def luot(ten, script, tran=chay.TRAN, ban="GOC"):
    gia(ten, script)
    return chay.chay_va_cham(f"{ten}_{ban}", E / "de/thu.json", 110, tran)


def phai(dieu, dat, so=""):
    print(("ĐẠT  " if dat else "SAI  ") + dieu, so, flush=True)
    if not dat:
        loi.append(dieu)


def thu_tu():
    ma = [(m, 110) for m in chay.MA]
    cho, truoc = Counter(), Counter()
    for i in range(1000):
        t = chay.thu_tu(i, ma)
        assert sorted(t) == sorted(ma)
        for vt, m in enumerate(t):
            cho[m, vt] += 1
        for d in chay.DOI:
            a, b = t.index((f"{d}_GOC", 110)), t.index((f"{d}_DO", 110))
            assert abs(a - b) == 10
            truoc[d] += a < b
    return set(cho.values()) == {50} and len(cho) == 400 and set(truoc.values()) == {500}


def main():
    phai("20 mã × 20 vị trí, mỗi ô đúng 50 lần; GOC và DO cách nhau 10 lượt, mỗi bên đi trước 500 lần", thu_tu())
    if "--chi-thu-tu" in sys.argv:
        return
    os.environ["HPFN_KEY"] = "khong-phai-khoa-that"  # engine không được thấy biến này
    chay.moi(E / "de", quyen=0o700)
    (E / "de/thu.json").write_text(json.dumps(DE))
    chay.chuan_bi_cgroup()

    k = luot("Q4", QUAY.format(n=4, s=10))
    phai("quay 4 luồng: từ 97 % máy", k["phan_tram_may"] >= 97, k["phan_tram_may"])
    phai("không ra tệp: khong_co_bai", k["trang_thai"] == "khong_co_bai", k["trang_thai"])
    k = luot("Q1", QUAY.format(n=1, s=10))
    phai("quay 1 luồng: khoảng 25 % máy", 24 <= k["phan_tram_may"] <= 27, k["phan_tram_may"])
    k = luot("Q32", QUAY.format(n=32, s=10))
    phai("quay 32 luồng: từ 97 % máy, đếm từ 32 tiến trình", k["phan_tram_may"] >= 97 and k["tien_trinh"] >= 32, (k["phan_tram_may"], k["tien_trinh"]))
    phai("thấy tên tiến trình con", "timeout" in k["ten_tien_trinh"], k["ten_tien_trinh"])

    k = luot("NGU", 'echo "$GIAY" >> /e10/ra/giay.txt\nsetsid sleep 300 &\nsleep 300\n')
    phai("ngủ 300 giây: tắt ở giây 120, chạy lại đúng một lần với 5/6 số giây",
         k["trang_thai"] == "qua_gio" and k["lan_chay"] == 2 and k["giay_bao"] == 91.7 and 120 <= k["giay"] < 121 and 120 <= k["lan_truoc"]["giay"] < 121,
         (k["trang_thai"], k["lan_chay"], k["giay_bao"], k["giay"]))
    phai("lần chạy lại được báo số giây mới", (E / "ra/giay.txt").read_text() == "91.7\n")
    phai("không còn tiến trình nào, kể cả tiến trình đã mở phiên riêng", not chay.cua_nguoi_nay(chay.pwd.getpwnam(chay.NGUOI).pw_uid))
    k = luot("SOT", f"setsid sleep 300 &\nsleep 0.5\necho '{json.dumps(BAI)}' > {RA}\n")
    phai("tiến trình bị bỏ lại được đếm rồi tắt", k["sot"] == 1 and k["giay"] < 5 and k["trang_thai"] == "dat", (k["sot"], k["giay"]))
    k = luot("CON", "sh -c 'while :; do :; done' & p=$!\nsleep 6\nkill -9 $p\nsleep 1\n")
    phai("giây CPU của tiến trình con bị giết vẫn được tính", 5.5 <= k["cpu_s"] <= 7, k["cpu_s"])

    k = luot("MANG", f"""python3 - > /e10/ra/mang.txt 2>&1 <<'PY'
import socket
for dich in (("1.1.1.1", 443), ("140.82.112.3", 443)):
    try:
        socket.create_connection(dich, 3)
        print("ngoai duoc")
    except OSError:
        print("ngoai khong")
s = socket.create_server(("127.0.0.1", 0))
socket.create_connection(s.getsockname(), 3)
print("trong duoc")
PY
""")
    ra = (E / "ra/mang.txt").read_text().split("\n")
    phai("mạng ngoài bị chặn, 127.0.0.1 dùng được", ra == ["ngoai khong", "ngoai khong", "trong duoc", ""], ra)

    dau = "ls -A /e10/cay /tmp /dev/shm /e10/nha | grep -c dau_vet > /e10/ra/thay.txt; touch /e10/cay/dau_vet /tmp/dau_vet /dev/shm/dau_vet /e10/nha/dau_vet || exit 9\n"
    luot("DAU", dau)
    k = chay.chay_va_cham("DAU_GOC", E / "de/thu.json", 110, chay.TRAN)
    phai("ghi được vào cây, /tmp, /dev/shm, HOME, và lượt sau không thấy", k["ma_thoat"] == 0 and (E / "ra/thay.txt").read_text() == "0\n", k["ma_thoat"])
    k = luot("KHOA", """{ env | grep -c HPFN; cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' | grep -c HPFN_KEY
ls /e10/de >/dev/null 2>&1 && echo thay || echo khong; cat /e10/de/thu.json >/dev/null 2>&1 && echo thay || echo khong
sudo -n true >/dev/null 2>&1 && echo duoc || echo khong; touch /e10/lib/khoa/x 2>/dev/null && echo duoc || echo khong; id -u; } > /e10/ra/quyen.txt
""")
    ra = (E / "ra/quyen.txt").read_text().split("\n")
    phai("không thấy khóa, không đọc được đề đã mở, không gọi được sudo, không ghi được vào thư viện", ra[:6] == ["0", "0", "khong", "khong", "khong", "khong"] and ra[6] != "0", ra)
    k = luot("MT", "env > /e10/ra/mt.txt\n", ban="DO")
    ten = {d.split("=")[0] for d in (E / "ra/mt.txt").read_text().split("\n") if d} - {"PWD", "SHLVL", "_", "OLDPWD"}
    phai("môi trường trắng, DO có thêm hai biến của mốc đo", ten == {"PATH", "HOME", "TMPDIR", "LANG", "GIAY", "MOC_DIR", "MOC_T0"}, sorted(ten))

    # Ngay sau một lượt DO: log mốc của lượt đó, log và kết quả các lượt trước đều phải khuất.
    (E / "run/x").mkdir()
    (E / "run/x/bai.json").write_text("x")
    k = luot("XEM", """for t in /e10/run /e10/run/x /e10/moc_log /e10/nk; do ls $t >/dev/null 2>&1 && echo thay || echo khong; done > /e10/ra/xem.txt
cat /e10/run/x/bai.json >/dev/null 2>&1 && echo thay >> /e10/ra/xem.txt || echo khong >> /e10/ra/xem.txt
""")
    ra = (E / "ra/xem.txt").read_text()
    phai("không đọc được log và kết quả của lượt trước", ra == "khong\n" * 5, ra.split())
    shutil.rmtree(E / "run/x")
    k = luot("E06", f"echo '{json.dumps(BAI)}' > {RA}\n")
    phai("đạt mà thiếu một bộ giải: chạy lại đúng một lần, cùng số giây, vẫn là dat", (k["trang_thai"], k["lan_chay"], k["giay_bao"], k["duong"]["thieu_bo_giai"]) == ("dat", 2, 110, True),
         (k["trang_thai"], k["lan_chay"], k["giay_bao"]))

    for ten, script, muon in (("DUNG", f"echo '{json.dumps(BAI)}' > {RA}\n", "dat"), ("MA1", f"echo '{json.dumps(BAI)}' > {RA}\nexit 1\n", "dat"),
                              ("LECH", f"echo '{json.dumps(SAI)}' > {RA}\n", "khong_hop_le"), ("RAC", f"echo '{{' > {RA}\n", "khong_hop_le"),
                              ("CHET", "exit 3\n", "hong"), ("RONG", "true\n", "khong_co_bai")):
        k = luot(ten, script)
        phai(f"{ten}: {muon}", k["trang_thai"] == muon and (ten != "DUNG" or (k["vai_mm"], k["hieu_suat"]) == (840 * 50, 40)), (k["trang_thai"], k["ma_thoat"]))
    for t in ("goi", "lib", "bench"):
        for p in (E / t).iterdir():
            if p.name != "khung":
                shutil.rmtree(p)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
    sys.exit(f"SAI {len(loi)} điều" if loi else 0)
