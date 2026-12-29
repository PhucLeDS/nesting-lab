#!/usr/bin/env bash
# Dựng GOC và DO của E09, với bốn điều kiểm. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e09; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
rust 1.94.1   # rust-toolchain.toml ghi stable, 1.94.x, không dùng nightly
LOI=finals/engine CT=finals/engine/target/release
dung() {  # như finals/run.sh: bản thường không cờ CPU, rồi bản x86-64-v3 đặt cạnh. Lúc chạy engine tự chọn bản v3
  echo "+ RUSTFLAGS='$1' cargo build -p marker; RUSTFLAGS='$CO_CPU $1' cho marker-v3"
  ghi_co marker "$1"; ghi_co marker-v3 "$CO_CPU $1"
  (cd "$CAY/$LOI" &&
   RUSTFLAGS="$1" cargo build --quiet --release --locked -p marker &&
   RUSTFLAGS="$CO_CPU $1" CARGO_TARGET_DIR=$PWD/target-v3 cargo build --quiet --release --locked -p marker &&
   cp target-v3/release/marker target/release/marker-v3) || hong "cargo build ở $LOI"
  tia $LOI/target marker marker-v3; rm -rf "$CAY/$LOI/target-v3"
}
dat_do() { dat_cay do; cp "$MOC/moc.rs" "$CAY/$LOI/crates/sparrow/src/moc.rs"; }
giu() { mkdir "$TAM/$1"; cp "$CAY/$CT"/marker{,-v3} "$TAM/$1/"; }
giac() {  # RA: engine tự chọn lõi, rồi một lần giác 6 giây một bộ của đề gốc 228, cùng seed
  (cd "$CAY/finals" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. "$LIB/bin/python" - "$REPO/de-goc/228.json" > "$1") <<'PY' || hong "marker-v3 không chạy được"
import json, sys
from server import core
assert core.ENGINE.endswith("/marker-v3"), core.ENGINE
o = core.Order.parse(json.load(open(sys.argv[1], encoding="utf-8")))
r = core.MarkerRun(o, core.build_items(o, {o.sizes[0]: 1}, "free"), 6, 1)
r.run()
assert r.best and r.proc.returncode == 0, r.err
print(json.dumps(r.best))
PY
}

echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_goc
dat_do; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_do
for b in marker marker-v3; do giong $b "$TAM/tat_goc/$b" "$TAM/tat_do/$b"; done

echo "== Hai cây để chạy"
dat_cay goc; dung ""; giu goc; co_avx2 "$CAY/$CT/marker-v3"; in_ma $CT/marker{,-v3}
giac "$TAM/a.json"; giac "$TAM/b.json"; goi GOC
echo "== 4. Lõi chỉ nhận giới hạn bằng giây nên không bắt buộc giống. Mã gốc gọi hai lần cùng seed: $(cmp -s "$TAM/a.json" "$TAM/b.json" && echo giống || echo khác). Dựa vào DO so với GOC"
dat_do; dung "$BAT"; giu do; co_avx2 "$CAY/$CT/marker-v3"; in_ma $CT/marker{,-v3}
for b in marker marker-v3; do ! cmp -s "$TAM/goc/$b" "$TAM/do/$b" || hong "bật đo mà $b không đổi"; done
mkdir "$TAM/moc"; MOC_DIR=$TAM/moc giac "$TAM/c.json"
grep -qh '"k":"run".*"avx2":true' "$TAM"/moc/marker-v3-*.jsonl || hong "lõi DO không ghi mốc"
echo "OK: engine tự chọn marker-v3, lõi DO có ghi mốc"
goi DO
xong
