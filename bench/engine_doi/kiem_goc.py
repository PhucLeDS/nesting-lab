#!/usr/bin/env python3
"""Kiểm rằng engine của đội được giữ nguyên từng byte. Chỉ đọc tệp, không chạy engine.

kiem_goc.py bang THU_MUC          các tệp trong thư mục đúng bảng GOC.sha256, không thừa, không thiếu
kiem_goc.py git COMMIT THU_MUC    như trên, nhưng đọc các tệp đã nằm trong commit
kiem_goc.py moc GOC DO            bỏ mọi mốc đo khỏi DO thì ra đúng GOC
"""
import hashlib
import subprocess
import sys
from pathlib import Path

MARKS = (b'#[cfg(feature = "measure")]', b'#[cfg(test)] // measure')
NEW = {"src/measure.rs", "src/period/measure_check.rs"}


def tree(folder):
    folder = Path(folder)
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def table():
    rows = (Path(__file__).parent / "GOC.sha256").read_text(encoding="utf-8").split("\n")
    return {r[66:].strip(): r[:64] for r in rows if r.strip()}


def same(have):
    want = table()
    lack, more = sorted(want.keys() - have.keys()), sorted(have.keys() - want.keys())
    differ = sorted(n for n in want.keys() & have.keys() if hashlib.sha256(have[n]).hexdigest() != want[n])
    if lack or more or differ:
        sys.exit(f"SAI. Thiếu: {lack}. Thừa: {more}. Khác: {differ}")
    print(f"OK: {len(have)} tệp, đúng từng byte")


def marks(goc, do):
    a, b = tree(goc), tree(do)
    if b.keys() - a.keys() != NEW or a.keys() - b.keys():
        sys.exit(f"SAI. Tệp thêm: {sorted(b.keys() - a.keys())}. Tệp mất: {sorted(a.keys() - b.keys())}")
    hooks = 0
    for name in sorted(a):
        if a[name] == b[name]:
            continue
        if name == "Cargo.toml":
            left = b[name].replace(b"\nmeasure = []\n", b"\n", 1)
        else:
            rows, keep, i = b[name].split(b"\n"), [], 0
            while i < len(rows):
                if rows[i].strip() in MARKS:
                    hooks, i = hooks + 1, i + 2
                else:
                    keep.append(rows[i])
                    i += 1
            left = b"\n".join(keep)
        if left != a[name]:
            sys.exit(f"SAI. {name}: bỏ mốc đo rồi vẫn khác bản gốc")
    print(f"OK: {len(a)} tệp gốc, {hooks} mốc đo, bỏ mốc đo thì ra đúng bản gốc")


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    kind, *rest = sys.argv[1:] or [""]
    if kind == "bang" and len(rest) == 1:
        same(tree(rest[0]))
    elif kind == "git" and len(rest) == 2:
        commit, folder = rest[0], rest[1].replace("\\", "/").strip("/") + "/"
        run = lambda *a: subprocess.run(["git", *a], check=True, capture_output=True).stdout
        names = [n for n in run("ls-tree", "-r", "-z", "--name-only", "--full-tree", commit, folder).decode().split("\0") if n]
        same({n[len(folder):]: run("cat-file", "blob", f"{commit}:{n}") for n in names})
    elif kind == "moc" and len(rest) == 2:
        marks(*rest)
    else:
        sys.exit(__doc__)
