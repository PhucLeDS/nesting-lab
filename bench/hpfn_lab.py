#!/usr/bin/env python3
"""HPFN Lab v5. Runner, independent checker and report for the 18-code x 28-file study.

Standard library only. Python 3.10+. Windows x64 and Linux x64.

    python hpfn_lab.py selftest
    python hpfn_lab.py check INPUT.json OUTPUT.json
    python hpfn_lab.py init   --run DIR --plan plan_v5.json --train DATA --ref HPFN_ORIG --new HPFN_NEW
                              [--plain HPFN_NEW_WITHOUT_PGO]
                              (--preflight preflight.json | --cpu-list 0,1,2,3,4,5,6,7)
    python hpfn_lab.py run    --run DIR [--codes H0,CA] [--files 000000,000700] [--shard 1/3]
    python hpfn_lab.py status --run DIR
    python hpfn_lab.py report --run DIR [--run DIR2 ...] [--out DIR] [--codes H0,HB,HR,CS]

The solver never sees this file, the plan, reference areas or earlier results.
One solver runs at a time. Order is file by file, and all codes of a file run back to back,
so a file is always compared on one machine and partial results are already balanced.
"""
import argparse
import csv
import ctypes
import hashlib
import json
import math
import os
import platform
import random
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EPS = 1e-6
GAP = 1.0
WINDOWS = os.name == "nt"


class LabError(Exception):
    pass


def need(ok, why):
    if not ok:
        raise LabError(why)


def sha_bytes(blob):
    return hashlib.sha256(blob).hexdigest()


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def write_atomic(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_json(path, obj):
    write_atomic(path, json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def read_json(path):
    raw = Path(path).read_bytes()  # Windows PowerShell 5.1 redirection writes UTF-16
    return json.loads(raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"))


# ---------------------------------------------------------------- independent checker

def is_num(v):
    return type(v) in (int, float) and math.isfinite(v)


def load_instance(path):
    raw = Path(path).read_bytes()
    d = json.loads(raw.decode("utf-8-sig"))
    need(is_num(d["L"]) and is_num(d["W"]) and d["L"] > 0 and d["W"] > 0, "bad sheet")
    types = {}
    for p in d["pieces"]:
        need(isinstance(p["id"], str) and p["id"] not in types, "bad or duplicate piece id")
        need(type(p["quantity"]) is int and p["quantity"] > 0, "bad quantity")
        if p.get("radius") is not None:
            r = float(p["radius"])
            need(r > 0, "bad radius")
            types[p["id"]] = dict(q=p["quantity"], r=r, area=math.pi * r * r)
        else:
            v = [(float(x), float(y)) for x, y in p["vertices"]]
            need(len(v) >= 3, "polygon needs three vertices")
            a = math.fsum(v[i - 1][0] * v[i][1] - v[i][0] * v[i - 1][1] for i in range(len(v))) / 2
            need(a != 0, "zero area polygon")
            types[p["id"]] = dict(q=p["quantity"], v=v, area=abs(a))
    area = math.fsum(t["area"] * t["q"] for t in types.values())
    return dict(L=float(d["L"]), W=float(d["W"]), types=types, area=area, sha=sha_bytes(raw))


def fit(src, dst):
    """Best rotation + translation by vertex means and complex phase. Returns (fitted, deviation)."""
    n = len(src)
    a = [complex(*p) for p in src]
    b = [complex(*p) for p in dst]
    ca, cb = sum(a) / n, sum(b) / n
    s = sum((x - ca).conjugate() * (y - cb) for x, y in zip(a, b))
    if abs(s) == 0:
        return None, math.inf
    r = s / abs(s)
    f = [(x - ca) * r + cb for x in a]
    return [(z.real, z.imag) for z in f], max(abs(x - y) for x, y in zip(f, b))


def pt_seg2(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    d = dx * dx + dy * dy
    t = 0.0 if d == 0 else ((px - ax) * dx + (py - ay) * dy) / d
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    ex, ey = px - ax - t * dx, py - ay - t * dy
    return ex * ex + ey * ey


def cross(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def seg_seg2(a, b):
    ax, ay, bx, by = a
    cx, cy, dx, dy = b
    if cross(ax, ay, bx, by, cx, cy) * cross(ax, ay, bx, by, dx, dy) < 0 and \
            cross(cx, cy, dx, dy, ax, ay) * cross(cx, cy, dx, dy, bx, by) < 0:
        return 0.0
    return min(pt_seg2(ax, ay, cx, cy, dx, dy), pt_seg2(bx, by, cx, cy, dx, dy),
               pt_seg2(cx, cy, ax, ay, bx, by), pt_seg2(dx, dy, ax, ay, bx, by))


def inside(poly, x, y):
    c = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            c = not c
        j = i
    return c


def edges_near(poly, box, pad):
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    out = []
    ax, ay = poly[-1]
    for bx, by in poly:
        if not (max(ax, bx) < x0 or min(ax, bx) > x1 or max(ay, by) < y0 or min(ay, by) > y1):
            out.append((ax, ay, bx, by))
        ax, ay = bx, by
    return out


def distance(a, b, pad):
    """Exact distance when it is below pad, otherwise a value >= pad."""
    if "r" in a and "r" in b:
        return max(0.0, math.hypot(a["c"][0] - b["c"][0], a["c"][1] - b["c"][1]) - a["r"] - b["r"])
    if "r" in a:
        a, b = b, a
    if "r" in b:
        cx, cy = b["c"]
        if inside(a["v"], cx, cy):
            return 0.0
        m = min(pt_seg2(cx, cy, *e) for e in zip_edges(a["v"]))
        return max(0.0, math.sqrt(m) - b["r"])
    if inside(a["v"], *b["v"][0]) or inside(b["v"], *a["v"][0]):
        return 0.0
    ea, eb = edges_near(a["v"], b["box"], pad), edges_near(b["v"], a["box"], pad)
    best = pad * pad
    for s in ea:
        sx0, sx1 = (s[0], s[2]) if s[0] < s[2] else (s[2], s[0])
        sy0, sy1 = (s[1], s[3]) if s[1] < s[3] else (s[3], s[1])
        for t in eb:
            if (t[0] > sx1 + pad and t[2] > sx1 + pad) or (t[0] < sx0 - pad and t[2] < sx0 - pad) or \
                    (t[1] > sy1 + pad and t[3] > sy1 + pad) or (t[1] < sy0 - pad and t[3] < sy0 - pad):
                continue
            d = seg_seg2(s, t)
            if d < best:
                best = d
                if d == 0:
                    return 0.0
    return math.sqrt(best)


def zip_edges(poly):
    ax, ay = poly[-1]
    for bx, by in poly:
        yield ax, ay, bx, by
        ax, ay = bx, by


def check_layout(inst, out_path):
    """Return a report dict. `malformed` means the file cannot be scored at all."""
    rep = dict(malformed=None, n_sets=0, bad_sets=[], n_strict=0, n_left=0, min_gap_mm=None, errors=[])
    try:
        d = json.loads(Path(out_path).read_bytes().decode("utf-8-sig"))
        places = d["placements"]
        need(isinstance(places, list), "placements must be a list")
        items, sets, bad = [], {}, set()
        for k, p in enumerate(places):
            sid, pid = p["set_id"], p["piece_id"]
            need(type(sid) is int, f"placement {k}: set_id must be an integer")
            need(pid in inst["types"], f"placement {k}: unknown piece {pid!r}")
            t = inst["types"][pid]
            count = sets.setdefault(sid, {})
            count[pid] = count.get(pid, 0) + 1
            if "r" in t:
                c = p["center"]
                need(len(c) == 2 and all(map(is_num, c)), f"placement {k}: bad center")
                x, y, r = float(c[0]), float(c[1]), t["r"]
                item = dict(c=(x, y), r=r, box=(x - r, y - r, x + r, y + r), sid=sid)
            else:
                v = p["vertices"]
                need(isinstance(v, list) and all(len(q) == 2 and all(map(is_num, q)) for q in v),
                     f"placement {k}: bad vertices")
                if len(v) != len(t["v"]):
                    bad.add(sid)
                    rep["errors"].append(f"placement {k}: wrong vertex count")
                    continue
                f, dev = fit(t["v"], [(float(x), float(y)) for x, y in v])
                if not dev <= EPS:
                    bad.add(sid)
                    rep["errors"].append(f"placement {k}: not a rigid copy, deviation {dev:.3g} mm")
                    continue
                xs, ys = [q[0] for q in f], [q[1] for q in f]
                item = dict(v=f, box=(min(xs), min(ys), max(xs), max(ys)), sid=sid)
            b = item["box"]
            if b[0] < -EPS or b[1] < -EPS or b[2] > inst["L"] + EPS or b[3] > inst["W"] + EPS:
                bad.add(sid)
                rep["errors"].append(f"placement {k}: outside the sheet")
            items.append(item)
    except (LabError, KeyError, TypeError, ValueError, UnicodeDecodeError, OverflowError) as e:
        rep["malformed"] = f"{type(e).__name__}: {e}"
        return rep
    want = {k: t["q"] for k, t in inst["types"].items()}
    for sid, count in sets.items():
        if count != want:
            bad.add(sid)
            rep["errors"].append(f"set {sid}: incomplete or wrong quantities")
    pad, best = GAP + 0.5, math.inf
    order = sorted(range(len(items)), key=lambda i: items[i]["box"][0])
    active = []
    for i in order:
        a = items[i]
        active = [j for j in active if items[j]["box"][2] + pad >= a["box"][0]]
        for j in active:
            b = items[j]
            if b["box"][3] + pad < a["box"][1] or a["box"][3] + pad < b["box"][1]:
                continue
            g = distance(a, b, pad)
            best = min(best, g)
            if g < GAP - EPS:
                bad.update((a["sid"], b["sid"]))
                if len(rep["errors"]) < 40:
                    rep["errors"].append(f"gap {g:.7f} mm between sets {a['sid']} and {b['sid']}")
        active.append(i)
    rep["n_sets"] = len(sets)
    rep["bad_sets"] = sorted(bad)
    rep["n_left"] = len(set(sets) - bad)
    rep["n_strict"] = 0 if bad else len(sets)
    rep["min_gap_mm"] = None if best is math.inf else best
    return rep


# ---------------------------------------------------------------- operating system layer

def kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H, M, P = ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
    k.GetCurrentProcess.restype = H
    k.GetCurrentProcess.argtypes = []
    k.OpenProcess.restype = H
    k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32]
    k.CloseHandle.argtypes = [H]
    k.SetProcessAffinityMask.restype = ctypes.c_int32
    k.SetProcessAffinityMask.argtypes = [H, M]
    k.GetProcessAffinityMask.restype = ctypes.c_int32
    k.GetProcessAffinityMask.argtypes = [H, P, P]
    return k


def get_cpus(pid=0):
    if not WINDOWS:
        return sorted(os.sched_getaffinity(pid))
    k = kernel32()
    handle = k.OpenProcess(0x1000, 0, pid) if pid else k.GetCurrentProcess()
    need(handle, f"OpenProcess failed, error {ctypes.get_last_error()}")
    proc, system = ctypes.c_size_t(), ctypes.c_size_t()
    ok = k.GetProcessAffinityMask(handle, ctypes.byref(proc), ctypes.byref(system))
    err = ctypes.get_last_error()
    if pid:
        k.CloseHandle(handle)
    need(ok, f"GetProcessAffinityMask failed, error {err}")
    return [i for i in range(64) if proc.value >> i & 1]


def pin_self(cpus):
    """Child processes inherit the affinity of the runner, so the solver starts already pinned."""
    if WINDOWS:
        k = kernel32()
        mask = sum(1 << c for c in cpus)
        need(k.SetProcessAffinityMask(k.GetCurrentProcess(), mask),
             f"SetProcessAffinityMask failed, error {ctypes.get_last_error()}")
    else:
        os.sched_setaffinity(0, cpus)
    need(get_cpus() == sorted(cpus), "CPU readback differs from the requested list")


def cpu_name():
    if WINDOWS:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def kill_tree(proc):
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(timeout=30)


def launcher(exe):
    return [sys.executable, str(exe)] if str(exe).endswith(".py") else [str(exe)]


def child_env(debug=False):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("HPFN_", "RAYON_"))}
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    if debug:  # a plan with "debug": true sends tile widths and squeeze steps to stderr.txt
        env["HPFN_DEBUG"] = "1"
    return env


# ---------------------------------------------------------------- plan and init

# Every program a code can run. "goc" and "do" are the team's engine: untouched, and with clocks and counters.
EXES = ("ref", "new", "plain", "old", "goc", "do")


def load_plan(path):
    plan = read_json(path)
    need(plan.get("schema") == 50, "plan schema must be 50")
    ids = [c["id"] for c in plan["codes"]]
    need(len(ids) == len(set(ids)) and all(i.isalnum() for i in ids), "code ids must be unique and alphanumeric")
    need(plan["baseline"] in ids and plan["repeat"] in ids, "baseline or repeat code missing")
    for c in plan["codes"]:
        need(c["exe"] in EXES, f"{c['id']}: exe must be one of {', '.join(EXES)}")
        need(("args" in c) != ("config" in c), f"{c['id']}: give args or config, not both")
    files = [f["id"] for f in plan["files"]]
    need(files == sorted(set(files)), "file list must be sorted and unique")
    return plan


def resolved(plan, code):
    cfg = dict(plan["common_config"])
    cfg.update(code["config"])
    cfg["code"] = code["id"]
    return cfg


def cmd_init(a):
    run = Path(a.run)
    need(not run.exists(), f"{run} already exists. Use a new folder for a new study.")
    plan = load_plan(a.plan)
    if a.preflight:
        rep = read_json(a.preflight)
        need(rep.get("status") == "CANDIDATE_4C8T", "preflight did not find four complete SMT pairs")
        cpus = rep["candidate"]["cpu_list"]
    else:
        cpus = sorted({int(x) for x in a.cpu_list.split(",")})
    need(len(cpus) == plan["resources"]["threads"], f"need exactly {plan['resources']['threads']} logical CPUs")
    need(set(cpus) <= set(get_cpus()), "a requested CPU is not available to this shell")
    inputs, missing = {}, []
    for row in plan["files"]:
        p = Path(a.train) / f"set_{row['id']}.json"
        if not p.is_file():
            missing.append(p.name)
            continue
        inst = load_instance(p)
        need(abs(inst["area"] - row["set_area_mm2"]) < 0.01, f"{p.name}: set area {inst['area']} differs from the plan")
        inputs[row["id"]] = dict(path=str(p.resolve()), sha256=inst["sha"], set_area_mm2=inst["area"])
    need(not missing, "missing inputs: " + ", ".join(missing))
    exes = {}
    for name in EXES:
        path = getattr(a, name, None)
        if path is None:
            need(all(c["exe"] != name for c in plan["codes"]), f"the plan needs the {name} executable")
            continue
        p = Path(path).resolve()
        need(p.is_file(), f"{name} executable not found: {p}")
        exes[name] = dict(path=str(p), sha256=sha_file(p))
    host = dict(cpu=cpu_name(), system=platform.system(), release=platform.version(),
                machine=platform.machine(), node=platform.node())
    (run / "cfg").mkdir(parents=True)
    for c in plan["codes"]:
        if "config" in c:
            write_json(run / "cfg" / f"{c['id']}.json", resolved(plan, c))
    meta = dict(plan=plan, plan_sha256=sha_bytes(canon(plan)), inputs=inputs, exes=exes, cpu_list=cpus,
                host=host, host_id=sha_bytes(canon([host, cpus]))[:16], lab_sha256=sha_file(__file__),
                python=sys.version.split()[0])
    write_json(run / "meta.json", meta)
    n = len(plan["codes"]) * len(plan["files"])
    limit = plan["limits"]["hard_wall_s"]
    print(f"Ready: {len(plan['codes'])} codes x {len(plan['files'])} files = {n} runs, "
          f"at most {n * limit / 3600:.1f} h on this machine. CPUs {cpus}.")


# ---------------------------------------------------------------- run

def schedule(plan, codes=None, files=None, shard=None):
    all_codes = [c["id"] for c in plan["codes"]]
    all_files = [f["id"] for f in plan["files"]]
    for given, known, what in ((codes, all_codes, "code"), (files, all_files, "file")):
        unknown = set(given or ()) - set(known)
        need(not unknown, f"unknown {what}: {sorted(unknown)}")
    out = []
    for i, f in enumerate(all_files):
        if (files and f not in files) or (shard and i % shard[1] != shard[0] - 1):
            continue
        n = len(all_codes)
        steps = [k for k in range(1, n + 1) if math.gcd(k, n) == 1]
        # Vary both the position and the preceding code. A step of 5 would always start at the first of 5 codes.
        start, step = i * (5 if n % 5 else 1) % n, steps[i % len(steps)]
        order = [all_codes[(start + k * step) % n] for k in range(n)]
        out += [(f, c) for c in order if not codes or c in codes]
    return out


def verify_run(meta):
    for name, e in meta["exes"].items():
        need(sha_file(e["path"]) == e["sha256"], f"{name} executable changed after init")
    need(sha_file(__file__) == meta["lab_sha256"], "hpfn_lab.py changed after init")


def solve_once(meta, run, file_id, code):
    plan, wall_limit = meta["plan"], meta["plan"]["limits"]["hard_wall_s"]
    home = run / "runs" / file_id / code["id"]
    if home.exists():
        k = 1
        while home.with_name(f"{code['id']}.interrupted{k}").exists():
            k += 1
        home.rename(home.with_name(f"{code['id']}.interrupted{k}"))
    home.mkdir(parents=True)
    src = meta["inputs"][file_id]
    need(sha_file(src["path"]) == src["sha256"], f"input {file_id} changed after init")
    out, stats = home / "output.json", home / "stats.json"
    slot = dict(input=src["path"], output=str(out), stats=str(stats), config=str(run / "cfg" / f"{code['id']}.json"),
                threads=str(plan["resources"]["threads"]), lane_workers=str(plan["resources"]["lane_workers"]))
    args = code.get("args") or plan["new_args"]
    cmd = launcher(meta["exes"][code["exe"]]["path"]) + [x.format(**slot) for x in args]
    extra = {} if WINDOWS else dict(start_new_session=True)
    with open(home / "stdout.txt", "wb") as so, open(home / "stderr.txt", "wb") as se:
        t0 = time.perf_counter_ns()
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=so, stderr=se, cwd=home,
                                env=child_env(meta["plan"].get("debug", False)), **extra)
        try:
            child_cpus = get_cpus(proc.pid)
        except (LabError, OSError):
            child_cpus = None
        try:
            code_out = proc.wait(timeout=wall_limit - (time.perf_counter_ns() - t0) / 1e9)
            wall = time.perf_counter_ns() - t0
        except subprocess.TimeoutExpired:
            wall = max(time.perf_counter_ns() - t0, int(wall_limit * 1e9) + 1)
            code_out = None
            kill_tree(proc)
        except BaseException:
            kill_tree(proc)
            raise
    if child_cpus is not None:
        need(child_cpus == meta["cpu_list"], f"solver ran on CPUs {child_cpus}, expected {meta['cpu_list']}")
    inst = load_instance(src["path"])
    sheet = inst["L"] * inst["W"]
    rep = None
    if code_out is None or wall > wall_limit * 1e9:
        status = "timeout"
    elif code_out != 0:
        status = "crash"
    elif not out.is_file():
        status = "no_output"
    else:
        rep = check_layout(inst, out)
        status = "invalid" if rep["malformed"] or rep["bad_sets"] else "ok" if rep["n_sets"] else "empty"
    n = rep["n_strict"] if status == "ok" else 0
    left = rep["n_left"] if rep and not rep["malformed"] else 0
    native = {}
    if out.is_file() and status != "timeout" and plan.get("validate_args"):
        for mode in ("strict", "checker"):
            v = subprocess.run(launcher(meta["exes"]["ref"]["path"]) +
                               [x.format(mode=mode, **slot) for x in plan["validate_args"]],
                               stdin=subprocess.DEVNULL, capture_output=True, env=child_env())
            (home / f"native_{mode}.txt").write_bytes(v.stdout + b"\n--- stderr ---\n" + v.stderr)
            native[mode] = v.returncode
    try:
        st = read_json(stats) if stats.is_file() else None
    except ValueError:
        st = None
    row = dict(file=file_id, code=code["id"], status=status, n=n, n_left=left, wa_mm2=sheet - n * inst["area"],
               wa_left_mm2=sheet - left * inst["area"], sheet_mm2=sheet, set_area_mm2=inst["area"],
               wall_ms=round(wall / 1e6, 3), exit_code=code_out, min_gap_mm=rep and rep["min_gap_mm"],
               errors=(rep["malformed"] and [rep["malformed"]] or rep["errors"][:10]) if rep else [],
               native_exit=native, child_cpus=child_cpus, cmd=cmd, plan_sha256=meta["plan_sha256"],
               exe_sha256=meta["exes"][code["exe"]]["sha256"], input_sha256=src["sha256"], host_id=meta["host_id"],
               output_sha256=sha_file(out) if out.is_file() else None, stats=st, finished_unix=round(time.time()))
    write_json(home / "row.json", row)  # written last, so its presence marks a finished run
    return row


def parse_ids(text):
    return [x.strip() for x in text.split(",") if x.strip()] if text else None


def cmd_run(a):
    run = Path(a.run).resolve()  # the solver runs in its own folder, so every path must be absolute
    meta = read_json(run / "meta.json")
    verify_run(meta)
    shard = None
    if a.shard:
        i, k = map(int, a.shard.split("/"))
        need(1 <= i <= k, "shard must look like 1/3")
        shard = (i, k)
    todo = schedule(meta["plan"], parse_ids(a.codes), parse_ids(a.files), shard)
    codes = {c["id"]: c for c in meta["plan"]["codes"]}
    lock = Path(tempfile.gettempdir()) / "hpfn_lab.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise LabError(f"another run holds {lock}. If none is alive, delete that file and retry.") from None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        pin_self(meta["cpu_list"])
        done = 0
        for f, c in todo:
            mark = run / "runs" / f / c / "row.json"
            if mark.is_file():
                old = read_json(mark)
                need(old["plan_sha256"] == meta["plan_sha256"] and old["host_id"] == meta["host_id"],
                     f"{mark} belongs to another study")
                done += 1
                continue
            row = solve_once(meta, run, f, codes[c])
            done += 1
            print(f"[{done}/{len(todo)}] {f} {c:4} {row['status']:9} n={row['n']:3} "
                  f"WA={row['wa_mm2'] / 1e6:7.4f} m2  {row['wall_ms'] / 1000:6.1f} s", flush=True)
    finally:
        lock.unlink(missing_ok=True)
    print("Done.")


def cmd_status(a):
    run = Path(a.run)
    meta = read_json(run / "meta.json")
    rows = load_rows([run])
    files = [f["id"] for f in meta["plan"]["files"]]
    codes = [c["id"] for c in meta["plan"]["codes"]]
    for c in codes:
        have = [f for f in files if (f, c) in rows]
        bad = [f for f in have if rows[f, c]["status"] != "ok"]
        print(f"{c:4} {len(have):2}/{len(files)}" + (f"  not ok: {', '.join(bad)}" if bad else ""))
    print(f"{len(rows)}/{len(files) * len(codes)} runs finished")


# ---------------------------------------------------------------- report

def load_rows(runs):
    rows = {}
    for run in runs:
        for p in sorted(Path(run).glob("runs/*/*/row.json")):
            if ".interrupted" in p.parent.name:
                continue
            r = read_json(p)
            key = (r["file"], r["code"])
            need(key not in rows, f"{key} appears in two run folders")
            rows[key] = r
    return rows


def bootstrap(values, rng, rounds=10000):
    n = len(values)
    s = sorted(sum(rng.choices(values, k=n)) for _ in range(rounds))
    return s[int(0.025 * rounds)], s[int(0.975 * rounds) - 1]


def max_t(gains, rng, rounds=10000):
    """Sign-flip test on paired gains. The maximum over codes corrects for testing many codes."""
    def t(v):
        q = math.sqrt(math.fsum(x * x for x in v))
        return math.fsum(v) / q if q else 0.0
    seen = {c: t(v) for c, v in gains.items()}
    data = [(math.sqrt(math.fsum(x * x for x in v)), v) for v in gains.values() if any(v)]
    hits = dict.fromkeys(gains, 0)
    n = len(next(iter(gains.values())))
    for _ in range(rounds):
        sign = [1 if rng.random() < 0.5 else -1 for _ in range(n)]
        top = max((sum(s * x for s, x in zip(sign, v)) / q for q, v in data), default=0.0)
        for c in hits:
            hits[c] += top >= seen[c] - 1e-12
    return {c: (h + 1) / (rounds + 1) for c, h in hits.items()}


def fmt(x, d=3, sign=False):
    return (f"{x:+.{d}f}" if sign else f"{x:.{d}f}").replace(".", ",")


def build_report(plan, rows, seed=50):
    rng = random.Random(seed)
    codes = [c["id"] for c in plan["codes"]]
    info = {c["id"]: c for c in plan["codes"]}
    files, dropped = [], []
    for f in (x["id"] for x in plan["files"]):
        have = [rows[f, c] for c in codes if (f, c) in rows]
        if len(have) == len(codes) and len({(r["host_id"], r["plan_sha256"], r["input_sha256"]) for r in have}) == 1:
            files.append(f)
        else:
            dropped.append(f)
    need(files, "no file has all codes finished on one machine yet")
    base, rep = plan["baseline"], plan["repeat"]
    W = {c: [rows[f, c]["wa_mm2"] / 1e6 for f in files] for c in codes}
    sheet = sum(rows[f, base]["sheet_mm2"] for f in files) / 1e6
    total = {c: math.fsum(W[c]) for c in codes}
    mean_set = statistics.fmean(rows[f, base]["set_area_mm2"] for f in files) / 1e6
    aa = total[base] - total[rep]
    aa_sd = math.sqrt(math.fsum((x - y) ** 2 for x, y in zip(W[base], W[rep])))  # spread of a no-change total
    aa_files = sum(rows[f, rep]["n"] != rows[f, base]["n"] for f in files)
    bar = max(plan["decision"]["min_sets"] * mean_set, 1.96 * aa_sd)
    refs = [c for c in codes if info[c].get("role") == "baseline"]
    strongest = min(refs, key=lambda c: total[c])
    gains = {c: [b - x for b, x in zip(W[base], W[c])] for c in codes if c != base}
    # A code counts as better only if it beats every original build, so it carries its worst p-value.
    p = {}
    for ref in refs:
        tested = {c: [b - x for b, x in zip(W[ref], W[c])] for c in codes if c != rep and c not in refs}
        for c, v in (max_t(tested, rng) if tested else {}).items():
            p[c] = max(p.get(c, 0.0), v)
    table = []
    for c in codes:
        rs = [rows[f, c] for f in files]
        g = gains.get(c, [0.0] * len(files))
        dn = [r["n"] - rows[f, base]["n"] for f, r in zip(files, rs)]
        bad = [r for r in rs if r["status"] not in ("ok", "empty")]
        gain = math.fsum(g)
        h = [b - x for b, x in zip(W[strongest], W[c])]
        worst = math.fsum(h)
        lo, hi = bootstrap(h, rng) if c != strongest else (0.0, 0.0)
        flips = sum((worst - x > 0) != (worst > 0) for x in h) if worst else 0
        if c in refs:
            verdict = "mốc"
        elif c == rep:
            verdict = "đo nhiễu"
        elif bad:
            verdict = "CÓ LỖI, chưa xét"
        elif worst <= -bar:
            verdict = "KÉM HƠN"
        elif worst < bar:
            verdict = "chỉ hơn mốc yếu" if gain >= bar else "không khác rõ"
        elif p[c] <= plan["decision"]["alpha"]:
            verdict = "CẢI THIỆN RÕ"
        else:
            verdict = "có dấu hiệu tốt hơn"
        walls = sorted(r["wall_ms"] / 1000 for r in rs)
        table.append(dict(code=c, label=info[c]["label"], sparrow=info[c]["sparrow"], n=sum(r["n"] for r in rs),
                          wa_m2=total[c], util_pct=100 * (1 - total[c] / sheet), gain_m2=gain, ci_low=lo, ci_high=hi,
                          p_adjusted=p.get(c), gain_vs_strongest_m2=worst,
                          wins=sum(x > 0 for x in dn), ties=dn.count(0), losses=sum(x < 0 for x in dn),
                          not_ok=len(bad), leave_one_out_flips=flips, wall_median_s=statistics.median(walls),
                          wall_max_s=walls[-1], verdict=verdict))
    cells = {tuple(c["cell"]): c["id"] for c in plan["codes"] if "cell" in c}
    effects = []
    for axis, names in enumerate((plan["factors"]["source"], plan["factors"]["finish"])):
        others = plan["factors"]["finish"] if axis == 0 else plan["factors"]["source"]
        ref = names[0]
        for name in names[1:]:
            pairs = [(cells.get((ref, o) if axis == 0 else (o, ref)), cells.get((name, o) if axis == 0 else (o, name))) for o in others]
            if None in (x for p2 in pairs for x in p2):
                continue  # only a complete table gives a fair average
            v = [statistics.fmean(W[x][i] - W[y][i] for x, y in pairs) for i in range(len(files))]
            effects.append(dict(factor=("source", "finish")[axis], change=f"{ref} -> {name}", gain_m2=math.fsum(v),
                                ci=bootstrap(v, rng), each={f"{x}->{y}": total[x] - total[y] for x, y in pairs}))
    return dict(files=files, dropped=dropped, baseline=base, repeat=rep, strongest=strongest, aa_m2=aa, aa_sd_m2=aa_sd, aa_files=aa_files,
                bar_m2=bar, mean_set_m2=mean_set, sheet_m2=sheet, table=table, effects=effects,
                hosts=sorted({rows[f, base]["host_id"] for f in files}))


def render(plan, r, rows):
    names = plan["names"]
    L = [f"# Kết quả {len(r['table'])} mã trên {len(r['files'])} file", ""]
    if r["dropped"]:
        L += [f"**Chưa đầy đủ.** Các file thiếu mã hoặc chạy lẫn máy nên bị loại: {', '.join(r['dropped'])}.", ""]
    if len(r["hosts"]) > 1:
        L += [f"**Có {len(r['hosts'])} cấu hình máy.** Mỗi file vẫn được so trọn trên một máy.", ""]
    L += [f"- Mốc: `{r['baseline']}`. Mốc mạnh nhất trong các bản gốc: `{r['strongest']}`.",
          f"- Nhiễu: `{r['repeat']}` (bản mới, tắt hết) lệch mốc {fmt(r['aa_m2'], 3, True)} m², đổi số bộ ở {r['aa_files']} file. "
          f"Sai số ước tính của một tổng: ±{fmt(r['aa_sd_m2'])} m².",
          f"- Ngưỡng để coi là khác: {fmt(r['bar_m2'])} m².", "", "## Bảng xếp hạng theo vải thừa", "",
          f"Lợi = số m² vải thừa giảm được. Số dương là tốt hơn. Kết luận dựa trên mốc mạnh nhất (`{r['strongest']}`), "
          "và p là giá trị xấu nhất khi so với từng bản gốc. Thắng/hòa/thua đếm theo số bộ so với "
          f"`{r['baseline']}`.", "",
          f"| Mã | Cấu hình | Có Sparrow | Số bộ | % vải | Vải thừa (m²) | Lợi so {r['baseline']} (m²) | Lợi so mốc mạnh nhất (m²) | Khoảng 95% | p đã hiệu chỉnh | Thắng/hòa/thua | Lỗi | Giây trung vị (max) | Kết luận |",
          "|---|---|---|---:|---:|---:|---:|---:|---|---:|---|---:|---|---|"]
    for t in sorted(r["table"], key=lambda t: t["wa_m2"]):
        pv = "" if t["p_adjusted"] is None else "<0,001" if t["p_adjusted"] < 0.001 else fmt(t["p_adjusted"])
        L.append(f"| {t['code']} | {t['label']} | {'có' if t['sparrow'] else 'không'} | {t['n']} | {fmt(t['util_pct'], 2)} | "
                 f"{fmt(t['wa_m2'])} | {fmt(t['gain_m2'], 3, True)} | {fmt(t['gain_vs_strongest_m2'], 3, True)} | "
                 f"{fmt(t['ci_low'], 2, True)} đến {fmt(t['ci_high'], 2, True)} | {pv} | {t['wins']}/{t['ties']}/{t['losses']} | {t['not_ok']} | "
                 f"{fmt(t['wall_median_s'], 1)} ({fmt(t['wall_max_s'], 1)}) | {t['verdict']} |")
    L += ["", "## Từng yếu tố đóng góp bao nhiêu", "",
          "Mỗi dòng lấy trung bình trên mọi tổ hợp của yếu tố còn lại nên ít nhiễu hơn so từng mã.", "",
          "| Thay đổi | Lợi trung bình (m²) | Khoảng 95% | Từng cặp |", "|---|---:|---|---|"]
    for e in r["effects"]:
        a, b = e["change"].split(" -> ")
        each = "; ".join(f"{k} {fmt(v, 2, True)}" for k, v in e["each"].items())
        L.append(f"| {names[a]} → {names[b]} | {fmt(e['gain_m2'], 3, True)} | {fmt(e['ci'][0], 2, True)} đến {fmt(e['ci'][1], 2, True)} | {each} |")
    T = {t["code"]: t for t in r["table"]}
    L += ["", "## So sánh theo cặp đã định trước", "", "| Câu hỏi | Cặp | Lợi (m²) | Số bộ |", "|---|---|---:|---|"]
    for q in plan["questions"]:
        if q["from"] not in T or q["to"] not in T:
            continue
        x, y = T[q["from"]], T[q["to"]]
        L.append(f"| {q['ask']} | {q['from']} → {q['to']} | {fmt(x['wa_m2'] - y['wa_m2'], 3, True)} | {x['n']} → {y['n']} |")
    codes = [t["code"] for t in r["table"]]
    L += ["", "## Số bộ từng file", "", "| File | " + " | ".join(codes) + " |", "|---|" + "---:|" * len(codes)]
    for f in r["files"]:
        L.append(f"| {f} | " + " | ".join(str(rows[f, c]["n"]) if rows[f, c]["status"] in ("ok", "empty")
                                          else rows[f, c]["status"] for c in codes) + " |")
    L += ["", "## Đọc bảng này thế nào", "",
          "- **CẢI THIỆN RÕ**: vượt ngưỡng so với mọi bản gốc, không lỗi, và p đã hiệu chỉnh cho việc thử nhiều mã không quá "
          f"{fmt(plan['decision']['alpha'], 2)}.",
          "- **chỉ hơn mốc yếu**: hơn bản gốc yếu nhưng chưa hơn bản gốc mạnh nhất. Chưa được coi là cải thiện.",
          "- **có dấu hiệu tốt hơn**: vượt ngưỡng nhưng số file này chưa đủ để loại trừ may rủi.",
          "- **không khác rõ**: chênh lệch nằm trong mức nhiễu.",
          "- Kết luận chỉ áp dụng cho các file này và cấu hình máy này.", ""]
    return "\n".join(L)


def cmd_report(a):
    runs = [Path(x) for x in a.run]
    metas = [read_json(x / "meta.json") for x in runs]
    need(len({m["plan_sha256"] for m in metas}) == 1, "run folders use different plans")
    plan, rows = metas[0]["plan"], load_rows(runs)
    if a.codes:  # a confirmation run of a few codes, still with both original builds and the repeat
        want = set(a.codes.split(",")) | {plan["baseline"], plan["repeat"]}
        need(want <= {c["id"] for c in plan["codes"]}, "unknown code in --codes")
        plan = dict(plan, codes=[c for c in plan["codes"] if c["id"] in want])
    out = Path(a.out) if a.out else runs[0] / "report"
    out.mkdir(parents=True, exist_ok=True)
    r = build_report(plan, rows)
    write_atomic(out / "report.md", render(plan, r, rows))
    write_json(out / "report.json", r)
    keep = ["file", "code", "status", "n", "n_left", "wa_mm2", "wa_left_mm2", "set_area_mm2", "wall_ms", "exit_code",
            "min_gap_mm", "host_id", "input_sha256", "exe_sha256", "output_sha256"]
    with open(out / "runs.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, keep, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))
    print(f"Wrote {out / 'report.md'} from {len(rows)} runs, {len(r['files'])} complete files.")


def cmd_check(a):
    inst = load_instance(a.input)
    rep = check_layout(inst, a.output)
    sheet = inst["L"] * inst["W"]
    rep["wa_mm2"] = sheet - rep["n_strict"] * inst["area"]
    rep["util_pct"] = 100 * rep["n_strict"] * inst["area"] / sheet
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 1 if rep["malformed"] or rep["bad_sets"] else 0


# ---------------------------------------------------------------- self test

MOCK = r'''
import json, pathlib, sys, time
a = sys.argv
if a[1] == "validate":
    print("{}"); sys.exit(0)
inp = json.load(open(a[2])); out = a[a.index("-o") + 1]
mode, sets = "ok", 2
if a[1] == "experiment":
    cfg = json.load(open(a[a.index("--config") + 1])); mode, sets = cfg["mode"], cfg.get("sets", 2)
    json.dump({"code": cfg["code"], "sparrow_calls": 0}, open(a[a.index("--stats") + 1], "w"))
if mode == "crash": sys.exit(3)
if mode == "hang": time.sleep(60)
if mode == "silent": sys.exit(0)
if mode == "garbage": pathlib.Path(out).write_text("{"); sys.exit(0)
dx = 100.5 if mode == "tight" else 101.5
pl = []
for s in range(sets if mode != "empty" else 0):
    for k in range(2):
        x = (2 * s + k) * dx
        pl.append({"set_id": s + 1, "piece_id": "R", "vertices": [[x, 0], [x + 100, 0], [x + 100, 50], [x, 50]]})
    pl.append({"set_id": s + 1, "piece_id": "C", "center": [30 + 80 * s, 200]})
json.dump({"placements": pl}, open(out, "w"))
'''


def cmd_selftest(a):
    n = 0

    def ok(test, what):
        nonlocal n
        need(test, f"self-test failed: {what}")
        n += 1
    with tempfile.TemporaryDirectory(prefix="hpfn lab ") as d:
        d = Path(d)
        demo = dict(L=6000, W=1500, pieces=[dict(id="R1", quantity=2, vertices=[[0, 0], [60, 0], [60, 80], [0, 80]]),
                                            dict(id="C1", quantity=1, radius=50)])
        write_json(d / "in.json", demo)
        inst = load_instance(d / "in.json")

        def rect(x, y, sid=1, w=60, h=80):
            return dict(set_id=sid, piece_id="R1", vertices=[[x, y], [x + w, y], [x + w, y + h], [x, y + h]])

        def circ(x, y, sid=1):
            return dict(set_id=sid, piece_id="C1", center=[x, y])
        turned = dict(set_id=1, piece_id="R1", vertices=[[180, 0], [180, 60], [100, 60], [100, 0]])

        def judge(p):
            write_json(d / "o.json", dict(placements=p))
            return check_layout(inst, d / "o.json")
        good = [rect(0, 0), turned, circ(260, 50)]
        r = judge(good)
        ok(r["n_strict"] == 1 and not r["errors"], "statement example")
        ok(judge([])["n_strict"] == 0 and not judge([])["bad_sets"], "empty layout is valid")
        ok(judge([rect(0, 0), rect(61, 0), circ(260, 50)])["n_strict"] == 1, "gap of exactly 1 mm")
        ok(judge([rect(0, 0), rect(60.999, 0), circ(260, 50)])["n_strict"] == 0, "gap of 0.999 mm")
        ok(judge([rect(0, 0), rect(100, 0), circ(211, 50)])["n_strict"] == 1, "circle to polygon, 1 mm")
        ok(judge([rect(0, 0), rect(100, 0), circ(210.9, 50)])["n_strict"] == 0, "circle to polygon, 0.9 mm")
        ok(judge([rect(0, 0), rect(100, 0), circ(130, 50)])["n_strict"] == 0, "circle on polygon")
        ok(judge([rect(0, 0), rect(0, 0), circ(260, 50)])["n_strict"] == 0, "identical overlap")
        ok(judge([rect(-0.01, 0), turned, circ(260, 50)])["n_strict"] == 0, "outside the sheet")
        ok(judge(good[:2])["n_strict"] == 0, "incomplete set")
        mirror = dict(set_id=1, piece_id="R1", vertices=[[160, 0], [100, 0], [100, 80], [160, 80]])
        ok(judge([rect(0, 0), mirror, circ(260, 50)])["n_strict"] == 0, "mirrored piece")
        ok(judge([rect(0, 0), rect(100, 0, w=60.01), circ(260, 50)])["n_strict"] == 0, "stretched piece")
        two = good + [rect(400, 0, 2), rect(500, 0, 2), circ(700, 50, 2)]
        ok(judge(two)["n_strict"] == 2, "two sets")
        two[3] = rect(400, 1420.5, 2)
        r = judge(two)
        ok(r["n_strict"] == 0 and r["n_left"] == 1, "one bad set out of two")
        far = [rect(0, 0), turned, circ(260, 50), rect(400, 0, 2), rect(460.5, 0, 2), circ(700, 50, 2)]
        ok(judge(far)["bad_sets"] == [2], "violation inside one set")
        (d / "o.json").write_text("{\"placements\": [{}]}")
        ok(check_layout(inst, d / "o.json")["malformed"], "malformed output")
        notch = dict(L=6000, W=1500, pieces=[
            dict(id="U", quantity=1, vertices=[[0, 0], [100, 0], [100, 100], [70, 100], [70, 30], [30, 30], [30, 100], [0, 100]]),
            dict(id="S", quantity=1, vertices=[[0, 0], [30, 0], [30, 30], [0, 30]])])
        write_json(d / "in2.json", notch)
        inst2 = load_instance(d / "in2.json")
        u = dict(set_id=1, piece_id="U", vertices=notch["pieces"][0]["vertices"])
        for x, want in ((35, 1), (30.5, 0)):
            write_json(d / "o.json", dict(placements=[u, dict(set_id=1, piece_id="S", vertices=[[x, 40], [x + 30, 40], [x + 30, 70], [x, 70]])]))
            ok(check_layout(inst2, d / "o.json")["n_strict"] == want, f"piece in a notch, x={x}")
        write_json(d / "o.json", dict(placements=[u, dict(set_id=1, piece_id="S", vertices=[[35, 0], [65, 0], [65, 30], [35, 30]])]))
        ok(check_layout(inst2, d / "o.json")["n_strict"] == 0, "piece fully inside another")

        # End-to-end run with a fake solver, a path with spaces and every failure class.
        train = d / "du lieu"
        train.mkdir()
        ids = ["000001", "000002", "000003", "000004"]
        for i, f in enumerate(ids):
            write_json(train / f"set_{f}.json", dict(L=6000, W=1500, pieces=[
                dict(id="R", quantity=2, vertices=[[0, 0], [100, 0], [100, 50], [0, 50]]), dict(id="C", quantity=1, radius=30 - i)]))
        (d / "mock.py").write_text(MOCK)
        area = [10000 + math.pi * (30 - i) ** 2 for i in range(4)]
        kinds = [("A2", "ok"), ("B1", "tight"), ("B2", "crash"), ("C1", "silent"), ("C2", "garbage"), ("D1", "empty"), ("D2", "hang")]
        solve = ["solve", "{input}", "-o", "{output}"]
        codes = [dict(id="A1", label="base", exe="ref", args=solve, role="baseline", sparrow=True, cell=["S", "Q"])]
        cells = {"A2": ["S", "A"], "B1": ["C", "Q"], "B2": ["C", "A"]}
        for i, (c, m) in enumerate(kinds):
            codes.append(dict(id=c, label=m, exe="new", config=dict(mode=m, sets=3 if c == "A2" else 2), sparrow=False,
                              **({"cell": cells[c]} if c in cells else {})))
        codes.append(dict(id="R1", label="again", exe="plain", args=solve, sparrow=True))
        codes.append(dict(id="Z1", label="before", exe="old", config=dict(mode="ok", sets=2), sparrow=False))
        plan = dict(schema=50, baseline="A1", repeat="R1", limits=dict(hard_wall_s=3), common_config={}, codes=codes,
                    resources=dict(threads=1, lane_workers=1), decision=dict(min_sets=4, alpha=0.05),
                    new_args=["experiment", "{input}", "-o", "{output}", "--config", "{config}", "--stats", "{stats}"],
                    validate_args=["validate", "{input}", "{output}", "--mode", "{mode}"],
                    files=[dict(id=f, set_area_mm2=x) for f, x in zip(ids, area)],
                    factors=dict(source=["S", "C"], finish=["Q", "A"]), names=dict(S="s", C="c", Q="q", A="a"),
                    questions=[{"ask": "?", "from": "A1", "to": "A2"}])
        write_json(d / "plan.json", plan)
        before = get_cpus()
        ns = argparse.Namespace
        run = d / "ket qua"
        init = dict(run=str(run), plan=str(d / "plan.json"), train=str(train), ref=str(d / "mock.py"), new=str(d / "mock.py"),
                    preflight=None, cpu_list=str(before[0]))
        for name in ("plain", "old"):
            (d / f"mock_{name}.py").write_text(MOCK + f"# another build: {name}\n")
        more = {name: str(d / f"mock_{name}.py") for name in ("plain", "old")}
        for name in more:
            try:
                cmd_init(ns(**init, **{**more, name: None}))
                missed = False
            except LabError:
                missed = True
            ok(missed and not run.exists(), f"a missing {name} program is noticed")
        cmd_init(ns(**init, **more))
        cmd_run(ns(run=str(run), codes=None, files=None, shard="1/2"))
        ok(len(load_rows([run])) == 20, "shard 1/2 runs half of the files")
        cmd_run(ns(run=str(run), codes=None, files=None, shard=None))
        rows = load_rows([run])
        ok(len(rows) == 40, "resume finishes the rest")
        want = dict(A1="ok", A2="ok", B1="invalid", B2="crash", C1="no_output", C2="invalid", D1="empty", D2="timeout", R1="ok", Z1="ok")
        ok(all(rows[f, c]["status"] == s for f in ids for c, s in want.items()), "failure classes")
        ok([rows[ids[0], c]["exe_sha256"] for c in ("A1", "R1", "Z1")]
           == [sha_file(d / f"mock{x}.py") for x in ("", "_plain", "_old")], "each code runs its own program")
        ok(all(rows[f, "A2"]["n"] == 3 and rows[f, "B1"]["n"] == 0 for f in ids), "set counts")
        ok(all(rows[f, "A1"]["child_cpus"] in (None, before[:1]) for f in ids), "solver pinned to the CPU list")
        first = [schedule(plan)[i * 10][1] for i in range(4)]
        ok(len(set(first)) == 4, "code order rotates between files")
        five = schedule(dict(codes=plan["codes"][:5], files=[dict(id=str(i)) for i in range(20)]))
        ok(all([c for _, c in five[k::5]].count(x["id"]) == 4 for k in range(5) for x in plan["codes"][:5]),
           "each of 5 codes is as often in every position")
        cmd_status(ns(run=str(run)))
        cmd_report(ns(run=[str(run)], out=None, codes=None))
        rep = read_json(run / "report" / "report.json")
        t = {x["code"]: x for x in rep["table"]}
        ok(abs(t["A2"]["gain_m2"] - sum(area) / 1e6) < 1e-9 and t["B2"]["verdict"].startswith("CÓ LỖI"), "report arithmetic")
        ok(rep["aa_m2"] == 0 and t["A1"]["n"] == 8, "A/A comparison")
        mark = run / "runs" / ids[0] / "A1" / "row.json"
        mark.unlink()
        cmd_run(ns(run=str(run), codes="A1", files=ids[0], shard=None))
        ok(mark.is_file() and (run / "runs" / ids[0] / "A1.interrupted1").is_dir(), "interrupted run is kept and repeated")
        rng = random.Random(1)
        noise = {f"N{i}": [rng.choice([-.4, 0, 0, 0, 0, 0, 0, 0, .4]) for _ in range(28)] for i in range(16)}
        real = dict(noise, G=[.4 if i % 2 else 0 for i in range(28)])
        p = max_t(real, rng, 2000)
        ok(p["G"] < 0.05 and min(p[k] for k in noise) > 0.05, "multiple-testing correction")
        shutil.rmtree(run)
        if WINDOWS:
            k = kernel32()
            k.SetProcessAffinityMask(k.GetCurrentProcess(), sum(1 << c for c in before))
        else:
            os.sched_setaffinity(0, before)
    print(f"Self-test passed: {n} checks on {platform.system()} / Python {sys.version.split()[0]}.")


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest").set_defaults(go=cmd_selftest)
    s = sub.add_parser("check")
    s.add_argument("input")
    s.add_argument("output")
    s.set_defaults(go=cmd_check)
    s = sub.add_parser("init")
    for x in ("--run", "--plan", "--train", "--ref"):
        s.add_argument(x, required=True)
    s.add_argument("--new", help="the program of this repository, for codes with that exe")
    s.add_argument("--plain", help="the new program built without a profile, for codes with that exe")
    s.add_argument("--old", help="the program of the study before, for codes with that exe")
    s.add_argument("--goc", help="the team's engine, untouched, for codes with that exe")
    s.add_argument("--do", help="the team's engine with clocks and counters, for codes with that exe")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--preflight")
    g.add_argument("--cpu-list")
    s.set_defaults(go=cmd_init)
    s = sub.add_parser("run")
    s.add_argument("--run", required=True)
    for x in ("--codes", "--files", "--shard"):
        s.add_argument(x)
    s.set_defaults(go=cmd_run)
    s = sub.add_parser("status")
    s.add_argument("--run", required=True)
    s.set_defaults(go=cmd_status)
    s = sub.add_parser("report")
    s.add_argument("--run", required=True, action="append")
    s.add_argument("--out")
    s.add_argument("--codes", help="report only these codes; needed when a run covers only some codes")
    s.set_defaults(go=cmd_report)
    a = ap.parse_args()
    try:
        return a.go(a) or 0
    except (LabError, OSError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
