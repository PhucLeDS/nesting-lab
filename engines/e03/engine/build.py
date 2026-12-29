"""Dựng bộ xếp và bộ chọn kế hoạch bằng Zig (pip install ziglang), không cần trình biên dịch nào khác.

python engine/build.py                      dựng cho máy này, ra engine/build/
python engine/build.py linux windows macos  biên dịch chéo, ra engine/bin/<hệ>-<kiến trúc>/

Có engine/src2/ thì dựng thêm bộ giải thứ hai, tên nest2. Phần này không bắt buộc: dựng hỏng thì báo ra màn hình, không để lại bản cũ,
và phần mềm chạy như khi chưa có nó.
"""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIPPER = [f"third_party/clipper2/src/clipper.{n}.cpp" for n in ("engine", "offset", "rectclip")]
FLAGS = ("-std=c++20 -O3 -s -fno-math-errno -fno-trapping-math -fassociative-math -fno-signed-zeros -fno-sanitize=all "
         "-Wno-pass-failed -Ithird_party/clipper2/include").split()
FLAGS2 = "-std=c++20 -O3 -s -ffp-contract=fast -fno-math-errno -fno-sanitize=all -Wno-pass-failed".split()  # bộ giải thứ hai tự kiểm chồng lấn bằng số thực thường nên không dùng -fassociative-math
TARGETS = {"windows": ("windows-x86_64", ["-target", "x86_64-windows-gnu", "-march=x86_64_v3"], ".exe"),
           "linux": ("linux-x86_64", ["-target", "x86_64-linux-gnu.2.28", "-march=x86_64_v3"], ""),
           "macos": ("macos-arm64", ["-target", "aarch64-macos.12.0"], "")}


def build(out: Path, arch: list[str], ext: str):
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "ZIG_LOCAL_CACHE_DIR": os.environ.get("ZIG_LOCAL_CACHE_DIR", str(HERE / "build" / "zc"))}
    for name, src in (("nest", ["src/main.cpp", *CLIPPER]), ("plan", ["src/plan.cpp"])):
        subprocess.run([sys.executable, "-m", "ziglang", "c++", *FLAGS, *arch, *src, "-o", str(out / (name + ext))], cwd=HERE, env=env, check=True)
        (out / f"{name}.pdb").unlink(missing_ok=True)
    second = out / ("nest2" + ext)
    second.unlink(missing_ok=True)  # bản dựng từ mã cũ mà còn nằm đây thì sẽ được dùng nhầm
    if (HERE / "src2" / "main.cpp").exists() and "-march=x86_64_v3" in arch:  # mã dùng thẳng lệnh AVX2
        shim = [] if ext else ["-Isrc2/linux"]
        done = subprocess.run([sys.executable, "-m", "ziglang", "c++", *FLAGS2, *arch, *shim, "src2/main.cpp", "-o", str(second)], cwd=HERE, env=env).returncode == 0
        second.with_suffix(".pdb").unlink(missing_ok=True)
        if not done:
            second.unlink(missing_ok=True)
            print("KHÔNG dựng được bộ giải thứ hai (nest2). Phần mềm vẫn chạy như khi chưa có nó.", file=sys.stderr)
    print("đã dựng", out)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    if names := sys.argv[1:]:
        with ThreadPoolExecutor() as ex:
            list(ex.map(lambda n: build(HERE / "bin" / TARGETS[n][0], *TARGETS[n][1:]), names))
    else:
        host = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
        build(HERE / "build", *TARGETS[host][1:])
