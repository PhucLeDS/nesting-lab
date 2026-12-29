#!/usr/bin/env bash
# Dựng GOC và DO của E02, với bốn điều kiểm. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e02; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
rust nightly-2026-12-16
LOI=solver/target/release/finals-nest
dung() { dung_rust "$1" solver --features simd --bin finals-nest; }   # như solver/build.sh; thiếu simd thì mất đường nhanh, không báo gì
dat_do() { dat_cay do; cp "$MOC/moc.rs" "$CAY/solver/vendor/sparrow/src/moc.rs"; }
giac() {  # RA: một lần giác 10 giây một bộ của đề gốc 228, cùng seed. Đủ dài để lõi dựng bảng vùng cấm
  "$CAY/$LOI" "$REPO/de-goc/228.json" --ratio "$BO" --time 10 --threads 1 --seed 1 --out "$1" > /dev/null || hong "finals-nest không chạy được"
}
BO=$(python3 -c 'import json, sys; print(json.dumps({next(iter(json.load(open(sys.argv[1], encoding="utf-8"))["order"])): 1}))' "$REPO/de-goc/228.json")
san_sang() {  # không thấy lõi ở đúng chỗ này thì engine chỉ còn xếp kệ, không báo gì
  (cd "$CAY" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. "$LIB/bin/python" -c 'import os, backend.planner as p; assert os.access(p.FINALS_NEST_BIN, os.X_OK)') || hong "engine không thấy lõi"
  in_ma $LOI
}

echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; dung "$KHONG_DONG"; mv "$CAY/$LOI" "$TAM/tat_goc"
dat_do; dung "$KHONG_DONG"; giong finals-nest "$TAM/tat_goc" "$CAY/$LOI"

echo "== Hai cây để chạy"
dat_cay goc; dung ""; tia solver/target finals-nest; co_avx2 "$CAY/$LOI"; san_sang; cp "$CAY/$LOI" "$TAM/goc"
giac "$TAM/a.json"; giac "$TAM/b.json"; goi GOC
echo "== 4. Lõi dừng theo đồng hồ nên không bắt buộc giống. Mã gốc gọi hai lần cùng seed: $(cmp -s "$TAM/a.json" "$TAM/b.json" && echo giống || echo khác). Dựa vào DO so với GOC"
dat_do; dung "$BAT"; tia solver/target finals-nest; co_avx2 "$CAY/$LOI"; san_sang
! cmp -s "$TAM/goc" "$CAY/$LOI" || hong "bật đo mà finals-nest không đổi"
mkdir "$TAM/moc"; MOC_DIR=$TAM/moc giac "$TAM/c.json"
grep -qh '"k":"run".*"simd":true' "$TAM"/moc/finals-nest-*.jsonl || hong "lõi dựng thiếu simd"
echo "OK: lõi có simd. Lần thử này đi đường nhanh separate_flat_nfp: $(grep -qh '"ten":"flat","gia_tri":"true"' "$TAM"/moc/finals-nest-*.jsonl && echo có || echo không)"
goi DO
xong
