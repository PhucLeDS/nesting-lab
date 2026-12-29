#!/usr/bin/env python3
"""Kiểm mã gốc của các engine được giữ nguyên từng byte. Chỉ đọc tệp và áp bản vá trên bản nháp, không dựng, không chạy.

kiem_goc.py ghi DOI THU_MUC     lập bảng mã băm từ bản gốc ở THU_MUC, rồi so với đĩa
kiem_goc.py bang DOI [CAY]      tệp trên đĩa đúng bảng, không thừa, không thiếu
kiem_goc.py git COMMIT DOI      như trên, nhưng đọc các tệp đã nằm trong commit
kiem_goc.py moc DOI [RA]        áp cau_hinh.patch và moc_do.patch, bỏ mọi mốc thì ra đúng (mã gốc + cau_hinh.patch).
                                Có RA thì để lại hai cây ở RA/goc và RA/do
"""
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

GOC = Path(__file__).resolve().parents[2]
# Mỗi engine là một hoặc hai cây: (thư mục trong engines/, bảng mã băm, bản vá cấu hình, bản vá mốc đo, chỗ đặt trong cây chạy).
CAY = {"e06": [("e06", "GOC.sha256", "cau_hinh.patch", "moc_do.patch", ""),
              ("e06_phu", "GOC_phu.sha256", None, "moc_do_phu.patch", "loi_cu")]}
RUST = b'#[cfg(feature = "measure")]'


def cay(doi):
    return CAY.get(doi, [(doi, "GOC.sha256", "cau_hinh.patch", "moc_do.patch", "")])


def rieng(doi):
    return GOC / "bench/engines" / doi


def bam(b):
    return hashlib.sha256(b).hexdigest()


def git(*a, kho=GOC, **k):
    return subprocess.run(["git", "-C", str(kho), *a], check=True, capture_output=True, **k).stdout


def tren_dia(thu_muc):
    return {p.relative_to(thu_muc).as_posix(): p.read_bytes() for p in Path(thu_muc).rglob("*") if p.is_file()}


def blob(kho, commit, ten):
    """Nội dung nhiều tệp của một commit, đọc một lượt."""
    ra = git("cat-file", "--batch", kho=kho, input="".join(f"{commit}:{t}\n" for t in ten).encode())
    kq, i = {}, 0
    for t in ten:
        j = ra.index(b"\n", i)
        loai, n = ra[i:j].split()[1:]
        assert loai == b"blob", t
        kq[t] = ra[j + 1:j + 1 + int(n)]
        i = j + 2 + int(n)
    return kq


def ghi_bang(tep, co):
    tep.write_text("".join(f"{bam(co[t])}  {t}\n" for t in sorted(co)), encoding="utf-8", newline="\n")


def so_bang(tep, co):
    muon = {d[66:]: d[:64] for d in tep.read_text(encoding="utf-8").split("\n") if d}
    thieu, thua = sorted(muon.keys() - co.keys()), sorted(co.keys() - muon.keys())
    khac = sorted(t for t in muon.keys() & co.keys() if bam(co[t]) != muon[t])
    if thieu or thua or khac:
        sys.exit(f"SAI. Thiếu: {thieu}. Thừa: {thua}. Khác: {khac}")
    return len(co)


def bo_moc(ten, b):
    """Bỏ mọi mốc bằng máy. Trả về mã còn lại và số mốc."""
    dong, giu, n, i = b.split(b"\n"), [], 0, 0
    duoi = ten.rsplit(".", 1)[-1]
    while i < len(dong):
        d = dong[i].rstrip(b"\r")
        if duoi == "rs" and d.strip() == RUST:
            n, i = n + 1, i + 2
            continue
        if duoi in ("c", "cpp", "hpp", "h", "inc") and re.search(rb"(^|\s)(MOC_\w+\(.*\);|#include \"moc\.hpp\") // measure$", d):
            assert d.strip().startswith((b"MOC_", b"#include")), (ten, i)
            n, i = n + 1, i + 1
            continue
        if duoi == "py" and d.endswith(b"  # measure"):
            n, i = n + 1, i + 1
            continue
        giu.append(dong[i])
        i += 1
    return b"\n".join(giu), n


def ap(va, thu_muc):
    # git apply thay cho patch: có sẵn cùng git ở mọi máy, và không bao giờ áp lệch dòng.
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "apply", "--whitespace=nowarn", str(va)], check=True, cwd=thu_muc,
                   env={**__import__("os").environ, "GIT_CEILING_DIRECTORIES": str(Path(thu_muc).parent), "GIT_DIR": "/khong/co"})


def moc(doi, ra):
    tong = 0
    for ten, _, va_cau_hinh, va_moc, cho in cay(doi):
        goc, do = Path(ra) / "goc" / cho, Path(ra) / "do" / cho
        shutil.copytree(GOC / "engines" / ten, goc, dirs_exist_ok=True)
        if va_cau_hinh and (rieng(doi) / va_cau_hinh).exists():
            ap(rieng(doi) / va_cau_hinh, goc)
        shutil.copytree(goc, do, dirs_exist_ok=True)
        ap(rieng(doi) / va_moc, do)
        a, b = tren_dia(goc), tren_dia(do)
        if cho == "" and len(cay(doi)) > 1:  # cây thứ hai chưa chép vào lúc này
            assert not any(t.startswith(cay(doi)[1][4] + "/") for t in a)
        if a.keys() != b.keys():
            sys.exit(f"SAI. Bản vá mốc đo thêm hay bớt tệp: {sorted(a.keys() ^ b.keys())}")
        for t in sorted(a):
            con, n = bo_moc(t, b[t])
            tong += n
            if con != a[t]:
                sys.exit(f"SAI. {t}: bỏ mốc đo rồi vẫn khác bản gốc")
    print(f"OK: {doi}, {tong} mốc, bỏ mốc ra đúng mã gốc")


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    viec, *d = sys.argv[1:] or [""]
    if viec == "ghi" and len(d) == 2:
        for ten, bang, *_ in cay(d[0]):
            ghi_bang(rieng(d[0]) / bang, tren_dia(Path(d[1]) / ten))
            print(f"OK: {ten}, {so_bang(rieng(d[0]) / bang, tren_dia(GOC / 'engines' / ten))} tệp, trên đĩa giống hệt")
    elif viec == "bang" and len(d) in (1, 2):
        for ten, bang, *_, cho in cay(d[0]):
            goc = Path(d[1]) / cho if len(d) == 2 else GOC / "engines" / ten
            co = tren_dia(goc)
            if len(d) == 2 and cho == "" and d[0] in CAY:
                co = {t: b for t, b in co.items() if not t.startswith(CAY[d[0]][1][4] + "/")}
            print(f"OK: {ten}, {so_bang(rieng(d[0]) / bang, co)} tệp, đúng từng byte")
    elif viec == "git" and len(d) == 2:
        for ten, bang, *_ in cay(d[1]):
            dau = f"engines/{ten}/"
            co = [t for t in git("ls-tree", "-r", "-z", "--name-only", "--full-tree", d[0], dau).decode().split("\0") if t]
            co = {t[len(dau):]: b for t, b in blob(GOC, d[0], co).items()}
            print(f"OK: {ten}, {so_bang(rieng(d[1]) / bang, co)} tệp trong commit, đúng từng byte")
    elif viec == "moc" and len(d) in (1, 2):
        if len(d) == 2:
            moc(d[0], d[1])
        else:
            with tempfile.TemporaryDirectory() as t:
                moc(d[0], t)
    else:
        sys.exit(__doc__)
