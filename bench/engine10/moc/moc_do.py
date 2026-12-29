"""Mốc đo cho phần Python của các engine. Nằm trong thư viện dùng chung, chỉ mã DO gọi tới. Không có MOC_DIR thì không làm gì.

Chỉ đọc đồng hồ và ghi log. Mỗi mốc trong engine là một dòng có đuôi `# measure`. Lỗi trong mốc không bao giờ làm hỏng engine:
nó thành một dòng `loi_moc` trong log. Dạng log: LOG.md.
"""
import functools
import json
import os
import sys
import threading
import time

_DIR = os.environ.get("MOC_DIR")
_T0 = int(os.environ.get("MOC_T0") or time.time_ns())
_LECH = time.time_ns() - time.perf_counter_ns() - _T0   # đồng hồ chạy đều, gốc ở lúc khung bấm giờ
_tep = {}
_khoa = threading.Lock()


def gio():
    """Mili giây từ lúc khung bấm giờ."""
    return round((time.perf_counter_ns() + _LECH) / 1e6, 3)


def _ghi(o):
    if not _DIR:
        return
    pid = os.getpid()  # tiến trình con của multiprocessing có tệp riêng
    f = _tep.get(pid)
    if f is None:
        with _khoa:
            f = _tep.get(pid)
            if f is None:
                ten = "py-" + (os.path.splitext(os.path.basename(sys.argv[0] or "py"))[0] or "py")
                f = os.open(os.path.join(_DIR, f"{ten}-{pid}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
                os.write(f, (json.dumps({"k": "dau", "t": gio(), "ten": ten, "pid": pid, "cha": os.getppid()}) + "\n").encode())
                _tep[pid] = f
    os.write(f, (json.dumps(o, ensure_ascii=False, default=_doi) + "\n").encode())


def _doi(v):
    """numpy và những kiểu khác: số thì thành số, còn lại thành chữ ngắn."""
    try:
        return v.item()
    except (AttributeError, ValueError):
        return str(v)[:80]


def _an_toan(f):
    @functools.wraps(f)
    def g(*a, **k):
        try:
            return f(*a, **k)
        except Exception as e:  # mốc hỏng thì ghi lại, engine chạy tiếp như không có mốc
            try:
                _ghi({"k": "loi_moc", "t": gio(), "ten": f.__name__, "loi": f"{type(e).__name__}: {e}"[:200]})
            except Exception:
                pass
    return g


@_an_toan
def mark(ten, giai_doan):
    t = os.times()
    _ghi({"k": "mark", "t": gio(), "ten": ten, "giai_doan": giai_doan, "cpu": round(sum(t[:4]), 2), "rieng": round(t[0] + t[1], 2)})


@_an_toan
def route(ten, gia_tri=True):
    _ghi({"k": "route", "t": gio(), "ten": ten, "gia_tri": gia_tri})


@_an_toan
def plan(tu, vai_mm=None, hieu_suat=None, ke_hoach=None, **o):
    """Kế hoạch tốt hơn. ke_hoach: [[số bộ, số lớp], …]."""
    _ghi({"k": "plan", "t": gio(), "from": tu, "vai_mm": vai_mm, "hieu_suat": hieu_suat, "ke_hoach": ke_hoach} | o)


@_an_toan
def x(k, **o):
    _ghi({"k": k, "t": gio()} | o)


class Dong:
    """Một dòng log mở ở đây, ghi khi gọi xong()."""

    def __init__(self, k, o):
        self.k, self.o, self.c0, self.t0 = k, o, time.thread_time(), gio()

    @_an_toan
    def them(self, **o):
        self.o |= o

    @_an_toan
    def xong(self, **o):
        cpu = {"cpu": round(time.thread_time() - self.c0, 4)} if "trong" in self.o else {}  # mở và đóng trong cùng một hàm, cùng luồng
        _ghi({"k": self.k, "t0": self.t0, "t1": gio(), "luong": threading.get_native_id()} | self.o | cpu | o)


def dong(k, **o):
    return Dong(k, o)


def nest(ai, **o):
    """Một lần gọi lõi giác. Trường: bo, phoi, xin_s, kieu, dai0, dai1."""
    return Dong("nest", {"ai": ai} | o)


def quanh(ten, giai_doan=None, vao=None, ra=None, k="viec", trong=None):
    """Đo cả một hàm, mọi lối ra. giai_doan: thêm một dòng mark ở đầu. trong: chỉ trong lúc hàm chạy là
    giai đoạn này, xong thì về giai đoạn cũ. vao(*a, **k) và ra(kết quả) trả về dict các trường thêm."""
    def boc(f):
        @functools.wraps(f)
        def g(*a, **kw):
            if giai_doan:
                mark(ten, giai_doan)
            d = dong(k, ten=ten, **({"trong": trong} if trong else {}))
            if vao:
                _them(d, vao, *a, **kw)
            try:
                kq = f(*a, **kw)
            except BaseException as e:
                d.xong(loi=type(e).__name__)
                raise
            if ra:
                _them(d, ra, kq)
            d.xong()
            return kq
        return g
    return boc


@_an_toan
def _them(d, f, *a, **kw):
    d.o |= f(*a, **kw)


def xa():
    """Mọi dòng đã ở phía hệ điều hành ngay khi ghi. Có hàm này để bảng mốc ghi được chỗ flush."""
