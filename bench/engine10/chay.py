#!/usr/bin/env python3
"""Khung chạy 10 engine trên GitHub: mỗi lượt một engine, một máy 4 vCPU, một cây mã mới. Chạy bằng sudo, Python của hệ thống.

chay.py chia PLAN MA            in ma trận cho workflow: engine cần dựng, các job chạy
chay.py chay PLAN MA FILE,FILE  chạy các mã của những file đó, kết quả ở /e10/run

Thư mục /e10: goi/<mã> cây đã dựng · lib/<engine> thư viện · bench/<engine> script gọi · cay cây của lượt này · vao/DE.json đầu vào
· ra kết quả của engine · moc_log log mốc đo · nk dòng ra của engine · de đề đã đổi, chỉ root đọc được · run kết quả
"""
import json
import os
import pwd
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import duong

DOI = ["E01", "E02", "E03", "E04", "E05", "E06", "E07", "E08", "E09", "5NPC"]
MA = [f"{d}_{b}" for b in ("GOC", "DO") for d in DOI]
BUOC = [1, 3, 7, 9, 11, 13, 17, 19]
GIO, TRAN = 110, 120                    # giây báo cho engine và trần, ở mức chuẩn
NGUOI = "engine10"
E = Path("/e10")
CGROUP = Path("/sys/fs/cgroup")
HERE = Path(__file__).resolve().parent


class LoiKhung(Exception):
    pass


# ---- Plan và thứ tự ----

def doc_plan(tep):
    plan = json.loads(Path(tep).read_text(encoding="utf-8"))
    assert plan["schema"] == 60, "plan này không phải của khung engine10"
    return plan


def cac_ma(plan):
    """20 lượt của một file: (mã, mức giây)."""
    ma = [(m, g) for g in plan["muc"] for m in plan["ma"]]
    assert len(ma) == 20 and len(set(ma)) == 20
    return ma


def thu_tu(i, ma):
    """Thứ tự chạy của file thứ i."""
    buoc = BUOC[i // 20 % 8]
    return [ma[(i + buoc * k) % 20] for k in range(20)]


def chon(plan, codes):
    """Các mã được chọn: "all", hoặc danh sách mã hay tên engine cách nhau bằng dấu phẩy."""
    if codes == "all":
        return set(plan["ma"])
    muon = {c.strip().upper() for c in codes.split(",") if c.strip()}
    la = muon - set(plan["ma"]) - set(DOI)
    if la or not muon:
        sys.exit(f"mã không có trong plan: {sorted(la)}")
    return {m for m in plan["ma"] if m in muon or m.split("_")[0] in muon}


def chia(plan, codes):
    ma = chon(plan, codes)
    dung = [d.lower() for d in DOI if any(m.split("_")[0] == d for m in ma)]
    k, job = plan["file_moi_job"], []
    for bang in ("A", "B"):
        ids = [f["id"] for f in plan["file"] if f["bang"] == bang]
        job += [{"so": len(job) + 1 + i // k, "file": ",".join(ids[i:i + k]), "bang": bang} for i in range(0, len(ids), k)]
    assert len(job) <= 256
    return dung, job


# ---- Một lượt ----

def cua_nguoi_nay(uid):
    kq = []
    for p in Path("/proc").iterdir():
        try:
            if p.name.isdigit() and p.stat().st_uid == uid:
                kq.append(int(p.name))
        except OSError:
            pass
    return kq


def don(uid):
    """Không còn tiến trình nào và tệp tạm nào của lượt trước. Còn sót thì dừng cả job."""
    for _ in range(50):
        con = cua_nguoi_nay(uid)
        if not con:
            break
        for p in con:
            try:
                os.kill(p, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.1)
    else:
        raise SystemExit(f"còn {len(con)} tiến trình của lượt trước, dừng job")
    for goc in ("/tmp", "/var/tmp", "/dev/shm"):
        for ten in os.listdir(goc):
            p = os.path.join(goc, ten)
            if os.lstat(p).st_uid == uid:
                shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        for thu_muc, con, tep in os.walk(goc):
            for ten in con + tep:
                try:
                    if os.lstat(os.path.join(thu_muc, ten)).st_uid == uid:
                        raise SystemExit("còn tệp tạm của lượt trước, dừng job")
                except FileNotFoundError:
                    pass


def moi(thu_muc, uid=0, quyen=0o755):
    """Một thư mục trống mới."""
    if thu_muc.exists():
        shutil.rmtree(thu_muc)
    thu_muc.mkdir(parents=True)
    os.chown(thu_muc, uid, uid)
    thu_muc.chmod(quyen)


def lam_nong(*thu_muc):
    """Đọc hết một lần để không lượt nào phải chờ đĩa, và ghi hết những gì còn chờ ghi."""
    for goc in thu_muc:
        for cha, _, tep in os.walk(goc):
            for t in tep:
                try:
                    with open(os.path.join(cha, t), "rb", buffering=0) as f:
                        while f.read(1 << 20):
                            pass
                except OSError:
                    pass
    os.sync()


def bien(doi, giay, them):
    """Môi trường trắng của engine."""
    b = {"PATH": f"/e10/lib/{doi}/bin:/usr/local/bin:/usr/bin:/bin", "HOME": "/e10/nha", "TMPDIR": "/tmp", "LANG": "C.UTF-8", "GIAY": f"{giay:g}"}
    tep = E / "bench" / doi / "moi_truong.txt"
    if tep.exists():
        b.update(d.split("=", 1) for d in tep.read_text(encoding="utf-8").split("\n") if d and not d.startswith("#"))
    return b | them


def lenh(doi, script, bien_mt):
    """Không gian mạng riêng, người dùng riêng, không có quyền sudo, môi trường trắng."""
    return ["unshare", "--net", "--", "sh", "-c", 'ip link set lo up; exec "$@"', "sh", "setpriv", f"--reuid={NGUOI}", f"--regid={NGUOI}",
            "--clear-groups", "--no-new-privs", "env", "-i", *(f"{k}={v}" for k, v in bien_mt.items()), "bash", f"/e10/bench/{doi}/{script}"]


def so_trong(tep, ten=None):
    """Số trong một tệp của cgroup; None nếu nhân không có tệp này."""
    try:
        chu = tep.read_text()
    except OSError:
        return None
    if ten is None:
        return int(chu)
    return next((int(d.split()[1]) for d in chu.split("\n") if d.startswith(ten + " ")), None)


def cpu_may():
    n = list(map(int, Path("/proc/stat").read_text().split("\n")[0].split()[1:]))
    return sum(n[:8]), n[7]


def ten_tien_trinh(cg):
    """Tên và đường dẫn chương trình của mọi tiến trình đang chạy, và số tiến trình."""
    ten, so = set(), 0
    for p in (cg / "cgroup.procs").read_text().split():
        try:
            ten |= {Path(f"/proc/{p}/comm").read_text().strip(), os.readlink(f"/proc/{p}/exe")}
        except OSError:
            continue
        so += 1
    return ten, so


def tat(cg):
    """Tắt cả nhóm, kể cả tiến trình đã mở phiên riêng."""
    (cg / "cgroup.kill").write_text("1")
    for _ in range(300):
        if so_trong(cg / "cgroup.events", "populated") == 0:
            return
        time.sleep(0.05)
    raise SystemExit("không tắt được hết tiến trình của engine, dừng job")


def bam_gio(doi, bien_mt, tran, co_moc):
    """Chạy chay.sh trong một cgroup riêng, bấm giờ tới lúc tiến trình chính thoát, rồi đọc số."""
    cg = CGROUP / "e10_luot"
    if cg.exists():
        cg.rmdir()
    cg.mkdir()
    ten, dinh, cpu_giay = set(), 0, [[0, 0]]
    truoc = cpu_may()
    with open(E / "nk/out.txt", "wb") as ra, open(E / "nk/err.txt", "wb") as loi:
        if co_moc:
            bien_mt = bien_mt | {"MOC_DIR": "/e10/moc_log", "MOC_T0": str(time.time_ns())}
        t0 = time.perf_counter()
        p = subprocess.Popen(["sh", "-c", 'echo $$ > "$0/cgroup.procs" && exec "$@"', str(cg), *lenh(doi, "chay.sh", bien_mt)],
                             cwd=E / "cay", stdin=subprocess.DEVNULL, stdout=ra, stderr=loi, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
        fd = os.pidfd_open(p.pid)
        cho = select.poll()
        cho.register(fd, select.POLLIN)
        qua, ke = False, 1.0
        while True:
            con = min(ke, tran) - (time.perf_counter() - t0)
            if cho.poll(max(0.0, con) * 1000):
                break
            if time.perf_counter() - t0 >= tran:
                qua = True
                break
            if time.perf_counter() - t0 >= ke:  # mỗi giây ghi tên, số tiến trình và giây CPU đã dùng
                t, n = ten_tien_trinh(cg)
                ten, dinh, ke = ten | t, max(dinh, so_trong(cg / "pids.current") or n), ke + 1
                cpu_giay.append([round(time.perf_counter() - t0, 3), round(so_trong(cg / "cpu.stat", "usage_usec") / 1e6, 3)])
        giay = time.perf_counter() - t0
        os.close(fd)
        if not qua:
            p.wait()
        cpu = so_trong(cg / "cpu.stat", "usage_usec") / 1e6
        t, sot = ten_tien_trinh(cg)
        sau = cpu_may()
        tat(cg)
        p.wait()
    kq = dict(qua=qua, giay=round(giay, 3), ma_thoat=None if qua else p.returncode, cpu_s=round(cpu, 3),
              phan_tram_may=round(100 * cpu / (giay * 4), 2), ram_gb=round((so_trong(cg / "memory.peak") or 0) / 2**30, 3),
              het_ram=so_trong(cg / "memory.events", "oom_kill"), tien_trinh=so_trong(cg / "pids.peak") or dinh,
              ten_tien_trinh=sorted(ten | t), sot=0 if qua else sot, cpu_giay=cpu_giay + [[round(giay, 3), round(cpu, 3)]],
              steal=round(100 * (sau[1] - truoc[1]) / max(1, sau[0] - truoc[0]), 3))
    cg.rmdir()
    return kq


def ngoai_gio(doi, script, bien_mt):
    """truoc.sh và sau.sh: cùng cách ly như engine, không tính giờ. Trả về (mã thoát, số giây); không có script thì (0, None)."""
    if not (E / "bench" / doi / script).exists():
        return 0, None
    t0 = time.perf_counter()
    with open(E / f"nk/{script}.txt", "wb") as ra:
        ma = subprocess.run(lenh(doi, script, bien_mt), cwd=E / "cay", stdin=subprocess.DEVNULL, stdout=ra, stderr=ra, timeout=120).returncode
    return ma, round(time.perf_counter() - t0, 3)


def mot_luot(ma, de, giay, tran, bam=None):
    """Một lượt từ dọn dẹp tới lúc có tệp kết quả. Trả về các số đo; kết quả để ở /e10/ra."""
    doi, ban = ma.split("_")[0].lower(), ma.split("_")[1]
    uid = pwd.getpwnam(NGUOI).pw_uid
    don(uid)
    if (E / "cay").exists():
        shutil.rmtree(E / "cay")
    subprocess.run(["cp", "-a", str(E / "goi" / ma), str(E / "cay")], check=True)
    subprocess.run(["chown", "-R", f"{NGUOI}:{NGUOI}", str(E / "cay")], check=True)
    for t in ("ra", "nha"):
        moi(E / t, uid)
    moi(E / "nk", quyen=0o700)
    moi(E / "vao")
    if (E / "moc_log").exists():  # log của lượt DO trước: engine sau không được đọc
        shutil.rmtree(E / "moc_log")
    if ban == "DO":
        moi(E / "moc_log", uid)
    shutil.copyfile(de, E / "vao/DE.json")
    (E / "vao/DE.json").chmod(0o444)
    if bam and duong.bam(E / "vao/DE.json") != bam:
        raise LoiKhung("đầu vào sai mã băm")
    b = bien(doi, giay, {})
    if ngoai_gio(doi, "truoc.sh", b)[0]:
        raise LoiKhung("truoc.sh hỏng")
    lam_nong(E / "cay", E / "lib" / doi)
    kq = bam_gio(doi, b, tran, ban == "DO")
    kq["ma_sau"], kq["giay_sau"] = ngoai_gio(doi, "sau.sh", b)
    don(uid)
    return kq


def co_tep(p):
    try:
        s = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISREG(s.st_mode) and s.st_size > 0


def cham(de, bai):
    r = subprocess.run(["/e10/lib/khung/bin/python", "-I", str(HERE / "kiem_ck.py"), str(de), str(bai), "--json"], capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise LoiKhung("bộ kiểm hỏng")
    return json.loads(r.stdout)


def trang_thai(kq, bai):
    """SO_SANH.md, mục 2. bai là kết quả chấm, None nếu không có tệp."""
    if kq["qua"]:
        return "qua_gio"
    if bai is None:
        return "hong" if kq["ma_thoat"] else "khong_co_bai"
    return "dat" if bai["dat"] else "khong_hop_le"


def chay_va_cham(ma, de, giay, tran, bam=None):
    """Một lượt theo luật của SO_SANH.md, mục 2. Không bao giờ quá hai lần chạy, và luôn lấy lần sau: quá trần thì chạy lại với
    5/6 số giây; đạt mà thiếu một bộ giải (chỉ E06) thì chạy lại với cùng số giây."""
    doi, bao, truoc = ma.split("_")[0].lower(), giay, None
    for lan in (1, 2):
        kq = mot_luot(ma, de, bao, tran, bam) | dict(giay_bao=bao, lan_chay=lan)
        bai = cham(de, E / "ra/ket_qua.json") if not kq["qua"] and co_tep(E / "ra/ket_qua.json") else None
        kq["trang_thai"] = trang_thai(kq, bai)
        kq["duong"] = duong.xem(doi, E, kq["ten_tien_trinh"])
        thieu = kq["trang_thai"] == "dat" and kq["duong"].get("thieu_bo_giai", False)
        if lan == 2 or not (kq["qua"] or thieu):
            break
        truoc = {k: kq[k] for k in ("trang_thai", "giay", "cpu_s", "phan_tram_may", "tien_trinh", "het_ram")}
        bao = round(giay * 5 / 6, 1) if kq["qua"] else giay
    if truoc:
        kq["lan_truoc"] = truoc
    if bai:
        kq |= dict(vai_mm=bai["vai_mm"], hieu_suat=bai["hieu_suat"], so_do=bai["so_do"], loi=bai["loi"][:50], so_loi=len(bai["loi"]))
    return kq


# ---- Cả job ----

def cat_ket_qua(ra, kq, co_chay):
    """Chép log và bài xếp của lượt, rồi ghi luot.json sau cùng: có tệp này nghĩa là lượt đã xong."""
    ra.mkdir(parents=True)
    for p in sorted((E / "nk").iterdir()) if co_chay else []:
        b = p.read_bytes()
        (ra / p.name).write_bytes(b if len(b) < 2**21 else b[:2**20] + b"\n...\n" + b[-2**20:])
    if co_chay and kq["ma"].endswith("_DO"):
        shutil.copytree(E / "moc_log", ra / "moc")
    for ten in ("ket_qua.json", "BC.json") if co_chay else ():
        if co_tep(E / "ra" / ten):
            shutil.copyfile(E / "ra" / ten, ra / ("bai.json" if ten == "ket_qua.json" else ten))
    (ra / "luot.json").write_text(json.dumps(kq, ensure_ascii=False) + "\n", encoding="utf-8")


def chay(plan, codes, ids):
    muon, tat_ca = chon(plan, codes), cac_ma(plan)
    vi_tri = {f["id"]: i for i, f in enumerate(plan["file"])}
    bang = {f["id"]: f["bang"] for f in plan["file"]}
    he_so = json.loads((HERE / "giay.json").read_text(encoding="utf-8"))
    dai = dict(re.findall(r"^(model name|flags)\s*: (.*)$", Path("/proc/cpuinfo").read_text(), re.M))
    if not {"avx2", "fma", "bmi2"} <= set(dai["flags"].split()):
        sys.exit("CPU này không có AVX2, FMA, BMI2")
    if os.cpu_count() != 4 or len(os.sched_getaffinity(0)) != 4:
        sys.exit(f"cần đúng 4 vCPU, máy này có {os.cpu_count()}")
    chuan_bi_cgroup()
    hong = 0
    for i in ids:
        de = E / "de" / f"{i}.json"
        bam = duong.bam(de)
        for vt, (ma, muc) in enumerate(thu_tu(vi_tri[i], tat_ca)):
            if ma not in muon:
                continue
            ten = ma if len(plan["muc"]) == 1 else f"{ma}_{muc}"
            chung = dict(file=i, bang=bang[i], ma=ma, doi=ma.split("_")[0], ban=ma.split("_")[1], muc=muc, vi_tri=vt, cpu=dai["model name"])
            co_chay = (E / "goi" / ma).exists()
            if not co_chay:
                kq = dict(trang_thai="loi_khung", ly_do="chưa dựng được engine này")
            else:
                giay, tran = he_so[ma.split("_")[0]] * muc / GIO, TRAN * muc / GIO
                try:
                    kq = chay_va_cham(ma, de, giay, tran, bam)
                    kq["bam_cay"] = (E / "goi" / f"{ma}.sha256").read_text().split()[0]
                except (LoiKhung, OSError, subprocess.SubprocessError, ValueError, TypeError) as e:
                    kq = dict(trang_thai="loi_khung", ly_do=f"{type(e).__name__}: {e}"[:300])
            hong += kq["trang_thai"] == "loi_khung"
            cat_ket_qua(E / "run" / i / ten, chung | kq, co_chay)
            # Log công khai: chỉ mã, số file, trạng thái, hiệu suất, giờ, % máy, và loại lỗi.
            print(f"{i:>18} {ten:12} {kq['trang_thai']:13} {kq.get('hieu_suat') or 0:8.4f} % {kq.get('giay', 0):7.2f} s {kq.get('phan_tram_may', 0):6.2f} % máy"
                  + (f"  lần {kq['lan_chay']}" if kq.get("lan_chay") == 2 else "")
                  + (f"  mã thoát {kq['ma_thoat']}" if kq.get("ma_thoat") else "")
                  + (f"  {', '.join(sorted({x['ma'] for x in kq['loi']}))}" if kq.get("loi") else ""), flush=True)
    return hong


def chuan_bi_cgroup():
    co = (CGROUP / "cgroup.controllers").read_text().split()
    for c in ("cpu", "memory", "pids"):
        if c not in co:
            sys.exit(f"máy này không cho dùng cgroup {c}")
        (CGROUP / "cgroup.subtree_control").write_text(f"+{c}")


if __name__ == "__main__":
    viec, tep, codes, *con = sys.argv[1:]
    plan = doc_plan(tep)
    if viec == "chia":
        dung, job = chia(plan, codes)
        print("dung=" + json.dumps(dung))
        print("job=" + json.dumps(job))
    elif viec == "chay":
        # Lượt loi_khung làm job đỏ để bấm "Re-run failed jobs"; kết quả của các lượt khác vẫn được gói.
        sys.exit(bool(chay(plan, codes, con[0].split(","))))
    else:
        sys.exit(__doc__)
