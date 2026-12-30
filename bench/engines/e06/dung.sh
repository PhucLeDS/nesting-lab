#!/usr/bin/env bash
# Dựng GOC và DO của E06: lõi nén (Rust), lõi vùng cấm và 6 thư viện C++, lõi cũ (Rust). Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e06; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc đã vá cấu hình"; kiem_ma
echo "== Thư viện"; thu_vien
rust 1.101.0   # mã không ghim: bản ổn định mới nhất lúc soạn
MOI=b911_nfp2/solver CU=loi_cu/old/solver
CT=($MOI/target/release/{strip,nest} $CU/target/release/nest)
TV=(libdean.so libguard.so libpopulation.so libtxnfp.so libreduced.so libfinal.so)

dung() {  # CỜ_RUST_THÊM CỜ_C++_THÊM. build.sh để "${CXX:-c++}" trong dấu nháy nên cờ phải đi qua một script bọc; cờ đứng cuối thắng
  printf '#!/bin/sh\nexec c++ "$@" -march=x86-64-v3 %s\n' "${2:-}" > "$TAM/cxx"; chmod +x "$TAM/cxx"
  IU_CUDA=0 dung_rust "$1" $CU --bin nest
  ghi_co b911_nfp2/build.sh "CXX=c++ … -march=x86-64-v3 ${2:-} RUSTFLAGS=$CO_CPU $1"
  echo "+ CXX='c++ … -march=x86-64-v3 ${2:-}' RUSTFLAGS='$CO_CPU $1' bash b911_nfp2/build.sh"
  (cd "$CAY" && CXX="$TAM/cxx" RUSTFLAGS="$CO_CPU $1" CARGO_BUILD_JOBS=4 bash b911_nfp2/build.sh) || hong "b911_nfp2/build.sh"
  tia $CU/target nest; tia $MOI/target strip nest "${TV[@]}"
}
dat_do() {
  dat_cay do
  for d in $MOI $CU; do cp "$MOC/moc.rs" "$CAY/$d/vendor/sparrow/src/"; done
  cp "$MOC/moc.hpp" "$CAY/$MOI/finals/"
}
giu() { mkdir -p "$TAM/$1/cu"; cp "$CAY/$MOI"/target/release/* "$TAM/$1/"; cp "$CAY/$CU/target/release/nest" "$TAM/$1/cu/"; }
TEP=(strip nest cu/nest "${TV[@]}")

echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_goc
dat_do; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_do
for b in "${TEP[@]}"; do giong $b "$TAM/tat_goc/$b" "$TAM/tat_do/$b"; done
echo "== 4. Không kiểm được: hai bộ giải đua theo đồng hồ. Dựa vào DO so với GOC"

echo "== Hai cây để chạy"
san_sang() {  # thiếu một tệp, hay lõi cũ sai bản, thì engine lùi về đường dự phòng mà không báo gì
  local f; for f in strip nest "${TV[@]}"; do [ -s "$CAY/$MOI/target/release/$f" ] || hong "thiếu $f"; done
  [ "$("$CAY/$CU/target/release/nest" --print-gap-mm)" = 0 ] || hong "lõi cũ không phải bản khe 0"
  for f in "${CT[@]}"; do co_avx2 "$CAY/$f"; done
  khong_avx512 "$CAY/$MOI/target/release/libpopulation.so"   # build.sh đặt -march=native cho riêng thư viện này
  in_ma "${CT[@]}" "${TV[@]/#/$MOI/target/release/}"
}
chay_thu() {  # GOC|DO: 40 giây với đề gốc 228, đi đúng đường hai bộ giải; thiếu thì thử lại đúng một lần với 110 giây. Chạy sau khi đã cất cây, vì engine ghi vào cây
  local giay
  for giay in 40 110; do
    find "$CAY" -mindepth 1 -delete; cp -a "/e10/goi/${MA}_$1/." "$CAY/"
    rm -rf "${TAM:?}/$1" "$TAM/bc.json"; mkdir "$TAM/$1"
    (cd "$CAY" && env MOC_DIR="$TAM/$1" IU_RUSTIFICATION_BIN="$CAY/$CU/target/release/nest" IU_CUDA=0 \
      "$LIB/bin/python" -m solver.cutting "$REPO/de-goc/228.json" "$TAM/ra.json" --seconds "$giay" --report "$TAM/bc.json" > /dev/null) || echo "$1 chạy thử $giay giây: mã thoát $?"
    if du_hai "$1" "$giay"; then return 0; fi
  done
  hong "$1 không đi đường hai bộ giải, đã thử hai lần"
}
du_hai() {  # GOC|DO GIÂY
  "$LIB/bin/python" - "$TAM/bc.json" "$@" <<'PY'
import json, os, sys
bc = json.load(open(sys.argv[1], encoding="utf-8")) if os.path.exists(sys.argv[1]) else {}
co = sorted((bc.get("portfolio") or {}).get("checked", {}))
print(f"{sys.argv[2]} chạy thử {sys.argv[3]} giây: engine={bc.get('engine')}, có bài từ {co}")
sys.exit(bc.get("engine") != "portfolio" or co != ["b911", "rustification"])
PY
}
dat_cay goc; dung ""; giu goc; san_sang; goi GOC; chay_thu GOC
dat_do; dung "$BAT" "-DMOC_BAT -DMOC_TOI_DA_THU=300 -DMOC_NHIP_GHI=1000000000"; giu do; san_sang
for b in strip nest cu/nest; do ! cmp -s "$TAM/goc/$b" "$TAM/do/$b" || hong "bật đo mà $b không đổi"; done
for b in "${TV[@]}"; do giong $b "$TAM/goc/$b" "$TAM/do/$b"; done
goi DO; chay_thu DO
[ -z "$(ls "$TAM/GOC")" ] || hong "GOC mà lại ghi log mốc"
for l in strip nfp old; do grep -qsh "\"k\":\"run\".*\"ai\":\"$l\"" "$TAM"/DO/*.jsonl || hong "lõi $l không ghi mốc"; done
echo "OK: ba lõi DO đều ghi mốc"
xong
