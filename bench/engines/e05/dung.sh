#!/usr/bin/env bash
# Dựng GOC và DO của E05, với các điều kiểm. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e05; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
LOI=cutting-plan-solver/solver/core
CO=(-target x86_64-linux-gnu.2.28 -std=c++20 -O3 -mavx2 -mfma -mbmi -mlzcnt -pthread -s)   # đúng dòng trong build_linux.sh
zig() {  # BẢN RA CỜ_THÊM…
  local ban=$1 ra=$2; shift 2
  [ -x "$TAM/zig-$ban/bin/python" ] || { python3.12 -m venv "$TAM/zig-$ban"; "$TAM/zig-$ban/bin/pip" install --quiet --only-binary=:all: --no-deps "ziglang==$ban"; }
  (cd "$CAY/$LOI" && ZIG_GLOBAL_CACHE_DIR="$TAM/zig-dem" ZIG_LOCAL_CACHE_DIR="$TAM/zig-dem" "$TAM/zig-$ban/bin/python" -m ziglang c++ "${CO[@]}" "$@" nest.cpp -o "$ra") || hong "ziglang $ban"
  echo "ziglang $ban ${CO[*]} $*" > "$ra.co"
}

echo "== Dựng lại theo build_linux.sh, so với tệp core/nest có sẵn"
dat_cay goc
SAN=$TAM/nest_san; cp "$CAY/$LOI/nest" "$SAN"; chmod 755 "$SAN"
echo "cdfb24242fd1bdf8f50b66e3a977cabffad4e08ff6e618c3a5099475d2c7bb97  $SAN" | sha256sum -c --quiet
BAN=
for b in 0.17.1 0.17.0.post0 0.16.0; do
  zig "$b" "$TAM/nest_kiem_$b"
  echo "ziglang $b: $(sha256sum < "$TAM/nest_kiem_$b" | cut -c1-16)"
  if cmp -s "$TAM/nest_kiem_$b" "$SAN"; then BAN=$b; break; fi
done
if [ -n "$BAN" ]; then
  echo "OK: ziglang $BAN cho ra đúng từng byte tệp có sẵn"
else
  BAN=0.17.1
  echo "Không bản nào trùng mã băm. So cách làm việc, ziglang $BAN"
  "$LIB/bin/python" -B "$RIENG/so_loi.py" "$SAN" "$TAM/nest_kiem_$BAN" "$REPO/de-goc"
fi

V3=-march=x86_64_v3
dat_do() { dat_cay do; cp "$MOC/moc.hpp" "$CAY/$LOI/"; }
echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; zig "$BAN" "$TAM/tat_goc" $V3
dat_do; zig "$BAN" "$TAM/tat_do" $V3
giong nest "$TAM/tat_goc" "$TAM/tat_do"
echo "== 4. Không kiểm được: seed của lõi lấy từ đồng hồ. Dựa vào DO so với GOC"

echo "== Hai cây để chạy"
xep() {  # TỆP MÃ
  ghi_co nest.cpp "$(cat "$1.co")"
  mkdir "$CAY/nest_moi"; install -m 755 "$1" "$CAY/nest_moi/nest"
  chmod 644 "$CAY/$LOI/nest"   # tệp có sẵn chỉ để so, không cho chạy
  in_ma nest_moi/nest; goi "$2"
}
co_avx2 "$TAM/tat_goc"
dat_cay goc; xep "$TAM/tat_goc" GOC
dat_do; zig "$BAN" "$TAM/bat" $V3 -DMOC_BAT; co_avx2 "$TAM/bat"; xep "$TAM/bat" DO
xong
