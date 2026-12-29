#!/usr/bin/env python3
"""kiem_cheo.py THU_MUC_DE THU_MUC_RUN RA.json

Kiểm lại kiem_ck.py hai lớp, trên mọi bài xếp có trong THU_MUC_RUN:
1. Bộ kiểm có sẵn trong ba engine E03, E08, E01: cùng kết luận, chiều dài sơ đồ lệch không quá 0,01 mm.
2. 1 % số bài, và bài đầu của mỗi thư mục: đo khoảng cách và độ sâu bằng distance, inside của hpfn_lab.py, chỉ dùng thư viện chuẩn.
Chỉ in số đếm. Chi tiết ở RA.json. Lệch không làm hỏng job: người đọc tìm lý do.
"""
import hashlib
import importlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

GOC = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(GOC / p) for p in ("bench", "bench/engine10", "engines/e03", "engines/e08", "engines/e01/chung_ket")]
import hpfn_lab  # noqa: E402
import kiem_ck  # noqa: E402


def cua_e03(de, bai):
    m = importlib.import_module("checker.checker")
    r = m.check(m.read_input(de), m._read_result(bai), "tu_do")
    return r["valid"], [x["length_m"] * 1000 for x in r["markers"]]


def cua_e08(de, bai):
    m = importlib.import_module("finals_core.checker")
    r = m.check_solution(m.load_instance(str(de)), m.read_json(str(bai)), "free_180", strict=False)
    return r.ok, [x["length_m"] * 1000 for x in r.metrics.get("markers", [])]


def cua_e01(de, bai):
    m, d = importlib.import_module("app.check"), importlib.import_module("app.model")
    r = m.check(d.parse(json.loads(Path(de).read_text(encoding="utf-8"))), json.loads(Path(bai).read_text(encoding="utf-8")), "free")
    return r["ok"], [x["length_mm"] for x in r["markers"]]


def sau_nhat(a, b):
    """Đỉnh và điểm giữa cạnh của a nằm sâu bao nhiêu trong b: (sâu nhất theo đỉnh, theo điểm giữa)."""
    kq = [0.0, 0.0]
    for x0, y0, x1, y1 in hpfn_lab.zip_edges(a["v"]):
        for k, (x, y) in enumerate(((x0, y0), ((x0 + x1) / 2, (y0 + y1) / 2))):
            if b["box"][0] < x < b["box"][2] and b["box"][1] < y < b["box"][3] and hpfn_lab.inside(b["v"], x, y):
                kq[k] = max(kq[k], math.sqrt(min(hpfn_lab.pt_seg2(x, y, *e) for e in hpfn_lab.zip_edges(b["v"]))))
    return kq


def thu_vien_chuan(de, bai, cham):
    """Chỗ hai cách đo hình học trái nhau: shapely nói không chồng mà có điểm nằm sâu, hoặc nói chồng mà hai mảnh cách nhau."""
    chong = {tuple(sorted((e["manh"], e["voi"]))) for e in cham["loi"] if e["ma"] == "chong"}
    theo = defaultdict(list)
    for i, p in enumerate(bai["placements"]):
        v = [tuple(q) for q in p["vertices"]]
        xs, ys = zip(*v)
        theo[p["marker_id"]].append((i, dict(v=v, box=(min(xs), min(ys), max(xs), max(ys)))))
    trai, cap, gan = [], 0, math.inf
    for ds in theo.values():
        ds.sort(key=lambda t: t[1]["box"][0])
        for k, (i, a) in enumerate(ds):
            for j, b in ds[k + 1:]:
                if b["box"][0] > a["box"][2] + 1:
                    break
                if b["box"][1] > a["box"][3] + 1 or b["box"][3] < a["box"][1] - 1:
                    continue
                cap += 1
                d = hpfn_lab.distance(a, b, 1.0)
                gan = min(gan, d)
                if tuple(sorted((i, j))) in chong:
                    if d > 0:
                        trai.append("shapely nói chồng, hai mảnh cách nhau")
                else:
                    dinh, giua = map(max, zip(sau_nhat(a, b), sau_nhat(b, a)))
                    # Góc nhọn cắm sâu một chút vẫn mỏng hơn 0,01 mm, nên đỉnh có ngưỡng rộng hơn điểm giữa cạnh.
                    if giua > 0.0101 or dinh > 0.1:
                        trai.append("shapely nói không chồng, có điểm nằm sâu")
    return dict(cap=cap, trai=trai)


def main(de_dir, run_dir, ra):
    kq = []
    for luot in sorted(Path(run_dir).glob("*/*/luot.json")):
        bai = luot.with_name("bai.json")
        if not bai.exists():
            continue
        i, ten = luot.parts[-3:-1]
        de = Path(de_dir) / f"{i}.json"
        ck = kiem_ck.cham_tep(json.loads(de.read_text(encoding="utf-8")), bai)
        r = dict(file=i, ma=ten, dat=ck["dat"], doi={}, lech=[])
        minh = sorted(s["dai"] for s in ck["so_do"] if s["dai"] is not None)
        for doi, f in (("e03", cua_e03), ("e08", cua_e08), ("e01", cua_e01)):
            try:
                dat, dai = f(de, bai)
            except Exception as e:  # bộ kiểm của engine có thể văng lỗi ở bài hỏng: ghi lại, đi tiếp
                r["doi"][doi] = type(e).__name__
                r["lech"] += [f"{doi}: văng lỗi"] if ck["dat"] else []
                continue
            r["doi"][doi] = bool(dat)
            if bool(dat) != ck["dat"]:
                r["lech"].append(f"{doi}: khác kết luận")
            if ck["dat"] and (len(dai) != len(minh) or any(abs(a - b) > 0.01 for a, b in zip(sorted(dai), minh))):
                r["lech"].append(f"{doi}: khác chiều dài")
        mau = int(hashlib.sha256(f"{i}/{ten}".encode()).hexdigest(), 16) % 100 == 0 or not any(x["file"] == i for x in kq)
        if mau and all(e["ma"] == "chong" for e in ck["loi"]):
            r["thu_vien_chuan"] = thu_vien_chuan(de, json.loads(bai.read_text(encoding="utf-8")), ck)
            r["lech"] += r["thu_vien_chuan"]["trai"]
        kq.append(r)
    Path(ra).write_text(json.dumps(kq, ensure_ascii=False), encoding="utf-8", newline="\n")
    print(f"kiểm chéo {len(kq)} bài với ba bộ kiểm, {sum('thu_vien_chuan' in r for r in kq)} bài với thư viện chuẩn: {sum(bool(r['lech']) for r in kq)} bài lệch")
    for r in kq:
        if r["lech"]:
            print(f"  {r['file']} {r['ma']}: {'; '.join(sorted(set(r['lech'])))}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*sys.argv[1:])
