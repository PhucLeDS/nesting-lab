#!/usr/bin/env bash
# Dựng GOC và DO của 5NPC, với bốn điều kiểm. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=5npc; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
rust nightly-2026-12-16
dung() { dung_rust "$1" . -p hpfn --features simd --bin hpfn-final; }   # thiếu simd thì vẫn chạy nhưng chậm hơn
dat_do() { dat_cay do; cp "$MOC/moc.rs" "$CAY/vendor/sparrow/src/moc.rs"; }

echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; dung "$KHONG_DONG"; mv "$CAY/target/release/hpfn-final" "$TAM/tat_goc"
dat_do; dung "$KHONG_DONG"; giong hpfn-final "$TAM/tat_goc" "$CAY/target/release/hpfn-final"

echo "== 4. Cùng việc, cùng seed thì cùng kết quả, từng bit (lõi riêng, một cỡ của đề gốc 228)"
python3 - "$REPO/de-goc/228.json" "$TAM/set_thu.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
co = next(iter(d["order"]))
# L chỉ để qua cổng của lõi riêng, vốn không nhận khổ dài quá 20.000 mm; bài thử tự đặt chiều dài sơ đồ.
json.dump({"L": 20000.0, "W": d["W"], "pieces": [{k: v for k, v in p.items() if k != "size"} for p in d["pieces"] if p["size"] == co]}, open(sys.argv[2], "w"))
PY
bits() {  # cờ thêm
  cp "$RIENG/measure_check.rs" "$CAY/src/period/measure_check.rs"
  printf '#[cfg(test)]\nmod measure_check;\n' >> "$CAY/src/period/mod.rs"
  (cd "$CAY" && MEASURE_CHECK="$TAM/set_thu.json" RUSTFLAGS="$CO_CPU $1" cargo test --quiet --locked --release -p hpfn --features simd --lib same_work_same_bits -- --nocapture --test-threads=1) |
    grep -oE 'BITS [0-9a-f]{16} clean=[0-9]+'
}
dat_cay goc; bits "" > "$TAM/bits_goc"
dat_do; bits "$BAT" > "$TAM/bits_do"
cmp "$TAM/bits_goc" "$TAM/bits_do" || hong "bật đo thì kết quả khác"
echo "OK: $(cat "$TAM/bits_goc")"

echo "== Hai cây để chạy"
dat_cay goc; dung ""; tia target hpfn-final; co_avx2 "$CAY/target/release/hpfn-final"; in_ma target/release/hpfn-final; goi GOC
dat_do; dung "$BAT"; tia target hpfn-final; co_avx2 "$CAY/target/release/hpfn-final"; in_ma target/release/hpfn-final; goi DO
xong
