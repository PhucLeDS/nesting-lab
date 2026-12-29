"""thu_moc.py CHUONG_TRINH …: chạy từng chương trình thử của mốc đo rồi kiểm log. Không có chương trình nào thì chỉ thử moc_do.py."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PY = """
import sys, multiprocessing, threading, time
import moc_do
@moc_do.quanh("lam", "plan", vao=lambda a: {"a": a}, ra=lambda r: {"r": r})
def lam(a):
    time.sleep(.02); return a * 2
@moc_do.quanh("hong", trong="plan", ra=lambda r: r.khong_co)
def hong():
    return 7
def con():
    d = moc_do.nest("loi", bo=2); time.sleep(.01); d.xong(dai1=3.5)
if __name__ == "__main__":
    moc_do.mark("read", "read"); moc_do.route("bo_lenh", "a")
    assert lam(3) == 6 and hong() == 7
    p = multiprocessing.get_context("fork").Process(target=con) if sys.platform == "linux" else threading.Thread(target=con)
    p.start(); p.join()
    moc_do.plan("thu", vai_mm=1.5, ke_hoach=[[3, 280]]); moc_do.mark("exit", "idle")
"""


def doc(thu_muc):
    kq = {}
    for p in Path(thu_muc).glob("*.jsonl"):
        for d in p.read_text(encoding="utf-8").split("\n"):
            if d:
                o = json.loads(d)
                kq.setdefault(o["k"], []).append(o | {"tep": p.name})
    return kq


def chay(lenh, giet=None):
    with tempfile.TemporaryDirectory() as t:
        p = subprocess.Popen(lenh, env=os.environ | {"MOC_DIR": t, "MOC_T0": str(time.time_ns()), "PYTHONPATH": str(Path(__file__).parent)},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if giet:
            time.sleep(giet)
            p.kill()
        ra = p.communicate(timeout=60)[0]
        assert giet or p.returncode == 0, ra
        assert not ra, ("có in ra ngoài", ra)
        return doc(t)


def cuoi(ds):
    return list({(o["tep"], o["luong"], o.get("ai")): o for o in ds}.values())


def loi_may(ct):
    kq = chay([ct])
    assert [m["ten"] for m in kq["mark"]] == ["read", "exit"] and 0 <= kq["mark"][0]["t"] < 1000, kq["mark"]
    assert kq["route"][0]["gia_tri"] == "a vx2 "
    sl = cuoi(kq["slots"])
    assert len(sl) == 4, len(sl)
    for o in sl:
        assert abs(sum(o["ns"].values()) / 1e6 - (o["t1"] - o["t0"])) < 0.01, o
    chinh = [o for o in sl if "chinh.near" in o["ns"]]
    assert len(chinh) == 3
    for o in chinh:
        assert 19 < o["ns"]["chinh.setup"] / 1e6 < 60 and 49 < o["ns"]["chinh.near"] / 1e6 < 150, o
    assert any(o["ns"].get("phu.lp", 0) > 4.9e6 for o in sl)
    for o in cuoi(kq["count"]):
        assert (o["prices"], o["cut_short"], o["moves"], o["moved"], o["rounds"], o["real_checks"]) == (100, 50, 50, 50, 1, 50), o
        assert o["gain"] == [25, 0, 12.5, 12.5] and o["gia"] == {"near": 100}, o
    assert len(kq["try"]) == 3 and all((o["kieu"], o["dai"], o["con_chong"], o["rounds"], o["moves"], o["duoc"]) == ("1", 12.5, None, 1, 50, True) for o in kq["try"])
    n, = kq["nest"]
    assert n["bo"] == 3 and n["dai1"] == 99.5 and n["phoi"] == [["M", 3]] and n["t1"] - n["t0"] > 70
    assert kq["plan"][0]["vai_mm"] == 1.5
    if "so_do" in kq:
        assert [(o["id"], o["dai"]) for o in kq["so_do"]] == [(7, 50), (7, 40)] and kq["rieng"][0]["a"] == [1, 2]
    kq = chay([ct, "giet"], 3.5)
    sl = cuoi(kq["slots"])
    assert len(sl) == 3 and all(o["t1"] > 1800 for o in sl), [o["t1"] for o in sl]
    print("OK:", Path(ct).name)


def python():
    with tempfile.TemporaryDirectory() as t:
        tep = Path(t) / "thu.py"
        tep.write_text(PY, encoding="utf-8")
        kq = chay([sys.executable, "-B", str(tep)])
        ngoai = subprocess.run([sys.executable, "-B", str(tep)], env={k: v for k, v in os.environ.items() if k != "MOC_DIR"} | {"PYTHONPATH": str(Path(__file__).parent)}, capture_output=True)
        assert ngoai.returncode == 0 and not ngoai.stdout + ngoai.stderr
    assert [m["ten"] for m in kq["mark"]] == ["read", "lam", "exit"]
    lam, hong = kq["viec"]
    assert (lam["a"], lam["r"]) == (3, 6) and lam["t1"] - lam["t0"] >= 19 and "loi" not in hong and hong["trong"] == "plan" and "trong" not in lam
    assert 0 <= hong["cpu"] < 1 and "cpu" not in lam and all(0 <= m["rieng"] <= m["cpu"] for m in kq["mark"])
    assert len(kq["loi_moc"]) == 1 and kq["nest"][0]["dai1"] == 3.5 and kq["plan"][0]["ke_hoach"] == [[3, 280]]
    assert len({o["tep"] for v in kq.values() for o in v}) == (2 if sys.platform == "linux" else 1)
    print("OK: moc_do.py")


if __name__ == "__main__":
    python()
    for ct in sys.argv[1:]:
        loi_may(ct)
