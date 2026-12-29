"""so_loi.py LOI_CO_SAN LOI_VUA_DUNG THU_MUC_DE: hai chương trình lõi có làm việc như nhau không.
Seed lấy từ đồng hồ nên không so từng bit được. 4 đề gốc công khai, mỗi lõi 5 lượt 30 giây, chạy xen kẽ. Thoát 1 nếu lệch."""
import json
import os
import re
import statistics as tk
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine10"))
import kiem_ck

CAY = Path("/e10/cay/cutting-plan-solver")
DE, LAN = ("228", "9968"), 5


def luot(loi, de, t):
    boc = Path(t) / "loi.sh"  # engine giữ stderr của lõi trong một tệp tạm, nên bọc lại để đọc dòng STATS
    boc.write_text(f'#!/bin/sh\nexec "{loi}" 2>>"{t}/err.txt"\n')
    boc.chmod(0o755)
    (Path(t) / "err.txt").write_text("")
    subprocess.run(["/e10/lib/e05/bin/python", "solver/run.py", str(de), "--mode", "free_180", "--time", "30", "--threads", "16", "--out", t],
                   cwd=CAY, env=os.environ | {"NEST_CORE": str(boc)}, stdout=subprocess.DEVNULL, timeout=60, check=True)
    kq = kiem_ck.cham_tep(json.loads(de.read_text(encoding="utf-8")), Path(t) / f"{de.stem}.result.json")
    assert kq["dat"], kq["loi"][:3]
    return kq["hieu_suat"], sum(float(x) for x in re.findall(r"STATS evals=([\d.]+)M", (Path(t) / "err.txt").read_text()))


def main():
    loi, thu_muc = [Path(p).resolve() for p in sys.argv[1:3]], Path(sys.argv[3])
    de = [thu_muc / f"{i}.json" for i in DE]
    de += sorted(p for p in thu_muc.glob("*.json") if p.stem not in DE)[:4 - len(DE)]
    so = {(k, d): [] for k in (0, 1) for d in de}
    for lan in range(LAN):
        for d in de:
            for k in ((0, 1) if lan % 2 == 0 else (1, 0)):
                with tempfile.TemporaryDirectory() as t:
                    so[k, d].append(luot(loi[k], d.resolve(), t))
    lech = tk.mean(tk.mean(h for h, _ in so[1, d]) - tk.mean(h for h, _ in so[0, d]) for d in de)
    se = sum(tk.variance([h for h, _ in v]) / LAN for v in so.values()) ** 0.5 / len(de)
    ti = tk.mean(tk.mean(e for _, e in so[1, d]) / tk.mean(e for _, e in so[0, d]) for d in de)
    print(f"lõi vừa dựng so với lõi có sẵn: hiệu suất lệch {lech:+.4f} điểm, sai số chuẩn {se:.4f}; số phép tính giá bằng {ti:.3f} lần")
    if abs(lech) > 3 * se or abs(ti - 1) > 0.1:
        sys.exit("LỆCH. Dừng engine này, báo người dùng.")


if __name__ == "__main__":
    main()
