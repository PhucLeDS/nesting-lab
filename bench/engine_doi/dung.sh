#!/usr/bin/env bash
# Cách dùng: dung.sh THU_MUC_ENGINE THU_MUC_DU_LIEU THU_MUC_BINS [FILE_THU ...]
# Dựng hai chương trình từ engine của đội:
#   hpfn_goc  mã gốc, không sửa gì
#   hpfn_do   mã gốc + mốc đo (moc_do.patch), bật --features measure
# Trước khi chạy lượt nào, kiểm bốn điều. Sai điều nào thì dừng ngay:
#   1. Mã gốc đúng từng byte so với GOC.sha256.
#   2. Bỏ mọi mốc đo khỏi bản đo thì ra đúng mã gốc, từng byte.
#   3. Tắt đo thì hai mã nguồn dựng ra cùng một chương trình, từng byte.
#   4. Cùng việc, cùng số ngẫu nhiên: bật đo hay tắt đo cho cùng bài xếp, từng bit.
set -euo pipefail

TOOLCHAIN="${ENGINE_DOI_TOOLCHAIN:-nightly-2026-12-16}" # như bench/build.sh
FLAGS="-C target-cpu=x86-64-v3"                         # máy dựng và máy chạy có thể khác nhau, nên không dùng native
ARGS="--locked --release -p hpfn"

here=$(dirname "$(realpath "$0")")
engine=$(realpath "$1"); data=$(realpath "$2"); mkdir -p "$3"; bins=$(realpath "$3"); shift 3
tests=("$@"); [ ${#tests[@]} -gt 0 ] || tests=(000200 000870)
# Thư mục tạm của máy GitHub mất theo máy, nên không cần dọn.
work=$(mktemp -d)

echo "== 1. Mã gốc"
python3 "$here/kiem_goc.py" bang "$engine"

echo "== 2. Bản đo = bản gốc + mốc đo"
cp -r "$engine" "$work/goc"; cp -r "$engine" "$work/do"
patch -d "$work/do" -p1 --fuzz=0 --silent < "$here/moc_do.patch"
python3 "$here/kiem_goc.py" moc "$work/goc" "$work/do"

command -v rustup > /dev/null || {
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
  . "$HOME/.cargo/env"; }
rustup toolchain install "$TOOLCHAIN" --profile minimal
build() {  # nguồn, thư mục dựng, tính năng, cờ thêm
  (cd "$work/$1" && RUSTFLAGS="$FLAGS${4:+ $4}" CARGO_TARGET_DIR="$work/$2" \
    cargo "+$TOOLCHAIN" build $ARGS --features "$3" --bin hpfn)
}

echo "== Dựng hai chương trình để chạy"
build goc t_goc simd ""
build do t_do simd,measure ""
cp "$work/t_goc/release/hpfn" "$bins/hpfn_goc"
cp "$work/t_do/release/hpfn" "$bins/hpfn_do"

echo "== 3. Tắt đo thì hai chương trình giống nhau từng byte"
# Hai mã nguồn lần lượt nằm ở cùng một thư mục và dùng cùng Cargo.toml (điều 2 đã kiểm: chỉ thêm dòng "measure = []"),
# nên khác nhau nếu có chỉ do mã. Bỏ số dòng, vì số dòng khác nhau dù máy làm cùng việc.
same_place() {  # mã nguồn, thư mục dựng
  mkdir -p "$work/engine"; mv "$work/engine" "$work/truoc_$1"; cp -r "$work/$1" "$work/engine"
  cp "$work/do/Cargo.toml" "$work/engine/Cargo.toml"
  build engine "$2" simd "-Zlocation-detail=none"
  cp "$work/$2/release/hpfn" "$work/tat_$1"
}
same_place goc t_a; same_place do t_b
cmp "$work/tat_goc" "$work/tat_do"
echo "giống nhau: $(sha256sum < "$work/tat_goc" | cut -c1-16)"

echo "== 4. Cùng việc thì cùng kết quả"
files=$(printf ",$data/set_%s.json" "${tests[@]}"); files=${files:1}
bits() {  # thư mục dựng, tính năng
  (cd "$work/do" && MEASURE_CHECK="$files" RUSTFLAGS="$FLAGS" CARGO_TARGET_DIR="$work/$1" \
    cargo "+$TOOLCHAIN" test $ARGS --features "$2" --lib same_work_same_bits -- --nocapture --test-threads=1) |
    grep -oE '(BITS [0-9a-f]{16} clean=[0-9]+|SECS [0-9.]+)'
}
bits t_goc simd > "$work/tat.txt"; bits t_do simd,measure > "$work/bat.txt"
paste "$work/tat.txt" "$work/bat.txt"                   # cột trái: tắt đo, cột phải: bật đo
[ "$(grep -c BITS "$work/tat.txt")" = ${#tests[@]} ] || { echo "thiếu dòng BITS"; exit 1; }
diff <(grep BITS "$work/tat.txt") <(grep BITS "$work/bat.txt")
echo "Đạt cả bốn điều."
rustc "+$TOOLCHAIN" -Vv
sha256sum "$bins/hpfn_goc" "$bins/hpfn_do"
