"""Chạy một đơn hàng từ dòng lệnh: python -m backend.run data/228.json --giay 60 [--che-do tu_do] [--ra ket_qua.json]"""
import argparse
import sys
import time

from checker.checker import check
from checker.planio import read_input, write_result

from .core.optimizer import Optimizer, Options


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--giay", type=float, default=180)
    ap.add_argument("--luong", type=int)
    ap.add_argument("--che-do", default="tu_do")
    ap.add_argument("--max-lop", type=int)
    ap.add_argument("--max-bo", type=int)
    ap.add_argument("--ban-cat", type=float)
    ap.add_argument("--ra")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    inst = read_input(a.file)
    opt = Options(mode=a.che_do, max_layers=a.max_lop, max_sets=a.max_bo, table=a.ban_cat, seconds=a.giay, **({"threads": a.luong} if a.luong else {}))
    t, lead = time.time(), None

    def recipe(m, detail=False):
        """Các sơ đồ của kế hoạch: số bộ mỗi cỡ x số lớp."""
        return " + ".join("-".join(str(q["ratio"].get(s, 0)) for s in o.sizes) + f"x{q['layers']}" + (f" ({q['efficiency']:.2f}%, {q['length_m']:.2f} m)" if detail else "") for q in m["markers"])

    def show(e):
        nonlocal lead
        if not a.v or e["type"] not in ("phase", "plans"):
            return
        print(f"{time.time() - t:6.1f}s", e["name"] + " " + str(e["count"]) if e["type"] == "phase" else " | ".join(f"{p['name']} {p['metrics']['efficiency']:.3f}%" for p in e["plans"]), flush=True)
        if e["type"] == "plans" and e["plans"] and (now := recipe(e["plans"][0]["metrics"])) != lead:
            lead = now
            print("        dẫn đầu:", now, flush=True)
    o = Optimizer(inst, opt, show)
    plans = o.run()
    ok = True
    for p in plans:
        r = check(inst, p["result"], a.che_do, max_layers=a.max_lop, max_sets=a.max_bo, table=a.ban_cat, strict=True)
        ok &= r["valid"]
        m = p["metrics"]
        print(f"{a.file.split('/')[-1]:24s} {p['name']:20s} {'OK ' if r['valid'] else 'SAI'} {m['efficiency']:.3f}%  {m['fabric_m']:.2f} m  " + recipe(m, True) + ("" if r["valid"] else "  " + "; ".join(r["errors"][:2])), flush=True)
    print(f"xong sau {time.time() - t:.1f}s, đã xếp {len(o.nested)} tổ hợp, công {o.done_work:.0f} ({o.rate:.2f} mỗi luồng-giây)")
    if a.ra and plans:
        write_result(a.ra, plans[0]["result"])
    return 0 if ok and len(plans) >= 3 else 1


if __name__ == "__main__":
    sys.exit(main())
