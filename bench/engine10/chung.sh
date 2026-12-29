# Phần chung của mọi dung.sh, nạp bằng `. chung.sh` sau khi đặt biến doi. Chỉ chạy trên máy GitHub, sau chuan_bi_may.sh.
# Cây mã luôn nằm ở /e10/cay, cả lúc dựng lẫn lúc chạy, vì nhiều chương trình nhớ đường dẫn lúc dựng.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
RIENG=$REPO/bench/engines/$doi MOC=$REPO/bench/engine10/moc
CAY=/e10/cay LIB=/e10/lib/$doi MA=${doi^^}
TAM=$(mktemp -d); trap 'sudo rm -rf "$TAM"' EXIT
sudo install -d -m 755 -o "$(id -un)" -g "$(id -gn)" "$CAY" /e10/goi /e10/lib
export LANG=C.UTF-8 TMPDIR=$TAM/tmp CARGO_TERM_COLOR=never PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p "$TMPDIR"

hong() { echo "HỎNG: $*"; exit 1; }

# Điều 1 và 2: mã gốc đúng từng byte; bỏ mốc ra đúng (mã gốc + cau_hinh.patch). Để lại hai cây ở $TAM/cay/goc và $TAM/cay/do.
kiem_ma() {
  python3 "$REPO/bench/engine10/kiem_goc.py" bang "$doi"
  python3 "$REPO/bench/engine10/kiem_goc.py" moc "$doi" "$TAM/cay"
}

# dat_cay goc|do: cây mới tinh ở /e10/cay. Hai cây có cùng giờ sửa tệp.
dat_cay() {
  find "$CAY" -mindepth 1 -delete; rm -f "$TAM/co"
  cp -a "$TAM/cay/$1/." "$CAY/"
  find "$CAY" -exec touch -h -d @1766966400 {} +
}

# ghi_co TÊN CỜ…: ghi cờ thật của mỗi lần dựng trong cây đang đặt. goi cất lại; tới DO thì so_co bỏ cờ của mốc rồi so với GOC.
ghi_co() { echo "$1|${*:2}" >> "$TAM/co"; }
co_sach() {  # dựng lại cùng một chương trình thì lần sau đè lần trước
  sed -E 's/--cfg feature="measure"//g; s/-DMOC_[A-Z_]+(=[0-9]+)?//g; s/ +/ /g; s/ $//' "$1" | tac | LC_ALL=C sort -s -u -t'|' -k1,1
}
so_co() {
  [ -s "$TAM/co_GOC" ] && [ -s "$TAM/co_DO" ] || hong "chưa ghi cờ dựng"
  diff <(co_sach "$TAM/co_GOC") <(co_sach "$TAM/co_DO") || hong "cờ dựng của GOC và DO khác nhau, không chỉ ở cờ của mốc"
  echo "OK: cờ dựng của GOC và DO giống nhau, trừ cờ của mốc:"; co_sach "$TAM/co_GOC" | sed 's/^/  /'
}

# rust BẢN: đúng một bản trình dựng. dung_rust CỜ THƯ_MỤC cargo…: dựng bằng cờ x86-64-v3 và cờ thêm.
CO_CPU="-C target-cpu=x86-64-v3"
BAT='--cfg feature="measure"'      # bật mốc đo cho mọi crate, không phải sửa Cargo.toml nào
KHONG_DONG="-Zlocation-detail=none" # chỉ cho lần dựng kiểm: số dòng khác nhau dù máy làm cùng việc
rust() {
  command -v rustup >/dev/null || { curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none; . "$HOME/.cargo/env"; }
  rustup toolchain install "$1" --profile minimal --no-self-update >/dev/null 2>&1 || rustup toolchain install "$1" --profile minimal
  export RUSTUP_TOOLCHAIN=$1
  echo "trình dựng: $(rustc -Vv | tr '\n' ' ')"
}
dung_rust() {
  local them=$1 cho=$2; shift 2
  echo "+ RUSTFLAGS='$CO_CPU $them' cargo build $*"; ghi_co "$cho $*" "$CO_CPU $them"
  (cd "$CAY/$cho" && RUSTFLAGS="$CO_CPU $them" cargo build --quiet --locked --release "$@") || hong "cargo build ở $cho"
}
# tia THƯ_MỤC_TARGET CHƯƠNG_TRÌNH…: chỉ giữ chương trình, bỏ phần dựng dở.
tia() {
  local t=$CAY/$1; shift
  mkdir -p "$TAM/giu"; for b in "$@"; do mv "$t/release/$b" "$TAM/giu/"; done
  find "$t" -mindepth 1 -delete; mkdir -p "$t/release"
  for b in "$@"; do mv "$TAM/giu/$b" "$t/release/"; done
}

# Thư viện Python đúng danh sách đã ghim, dùng chung cho GOC và DO. moc_do.py nằm cùng chỗ, chỉ mã DO gọi tới.
thu_vien() {
  local py=${1:-python3.12}
  "$py" -m venv "$LIB"
  "$LIB/bin/pip" install --quiet --only-binary=:all: --no-deps -r "$RIENG/thu_vien.txt"
  them_moc_py
}
them_moc_py() {
  cp "$MOC/moc_do.py" "$("$LIB/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/"
  "$LIB/bin/python" -m compileall -q "$LIB" >/dev/null || true
  "$LIB/bin/python" -m pip freeze 2>/dev/null | sed 's/^/thư viện: /'
}

# giong TEN A B: điều 3, hai chương trình giống từng byte.
giong() {
  cmp "$2" "$3" || hong "$1: tắt đo mà chương trình vẫn khác bản gốc"
  echo "OK: $1, tắt đo thì giống từng byte bản gốc"
}

# Cờ dựng thật và đường chạy: dùng được AVX2 và FMA không.
in_ma() { (cd "$CAY" && sha256sum "$@"); }
co_avx2() {  # đọc hết rồi mới đếm, vì grep -q ngắt ống sớm làm pipefail báo hỏng
  local n
  n=$(objdump -d --no-show-raw-insn "$1" | grep -cE '%ymm|vfmadd') || true
  [ "$n" -gt 0 ] || hong "$1 không có lệnh AVX2"
  echo "$1: $n lệnh AVX2/FMA"
}
khong_avx512() {
  local n
  n=$(objdump -d --no-show-raw-insn "$1" | grep -c '%zmm') || true
  [ "$n" = 0 ] || hong "$1 có $n lệnh AVX-512, máy khác có thể không chạy được"
  echo "$1: không có lệnh AVX-512"
}

# goi GOC|DO: cất cây đang ở /e10/cay, kèm bảng mã băm.
goi() {
  local ma=${MA}_$1
  if [ -e "$TAM/co" ]; then cp "$TAM/co" "$TAM/co_$1"; fi
  if [ "$1" = DO ]; then so_co; fi
  [ ! -x "$LIB/bin/python" ] || "$LIB/bin/python" -m compileall -q "$CAY" >/dev/null || true
  rm -rf "/e10/goi/$ma"; mkdir "/e10/goi/$ma"
  cp -a "$CAY/." "/e10/goi/$ma/"
  bang_bam "/e10/goi/$ma"
  echo "$ma: mã băm của cây $(cut -c1-16 "/e10/goi/$ma.sha256"), $(wc -l < "/e10/goi/$ma.bang") tệp"
}
bang_bam() {
  (cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum) > "$1.bang"
  sha256sum < "$1.bang" > "$1.sha256"
}

# Gói cả hai cây và thư viện. tar giữ quyền chạy của tệp, artifact thì không.
xong() {
  mkdir -p "$LIB"; bang_bam "$LIB"
  tar -C /e10 -cf - goi/"$MA"_{GOC,DO}{,.bang,.sha256} "lib/$doi" "lib/$doi.bang" "lib/$doi.sha256" | zstd -q -T0 -6 -f -o "$REPO/engine-$doi.tar.zst"
  ls -l "$REPO/engine-$doi.tar.zst" | awk '{print "gói:", $5, "byte"}'
}
