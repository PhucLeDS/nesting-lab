#!/usr/bin/env bash
# Dựng GOC và DO của E07: ba chương trình Rust, chỉ bin1 và bin6 có mốc đo. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e07; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
rust 1.101.0
R=backend/rust C9=$R/vendor/giac90/cc90
# Mất tệp .cargo của cutplan thì sparrow không dựng được trên bản ổn định, hoặc ra bản không có AVX2.
for f in $R/.cargo/config.toml $C9/cutplan/.cargo/config.toml; do [ -f "$TAM/cay/goc/$f" ] || hong "thiếu $f"; done

dung() {  # CỜ_THÊM cho bin1 và bin6, CỜ_THÊM cho nesting-cli. Cùng các bước như cc90/build.sh
  dung_rust "$1" $C9/cutplan; dung_rust "$1" $C9/travel; dung_rust "${2-$1}" $R -p nesting-cli
  cp "$CAY/$C9/cutplan/target/release/cutplan" "$CAY/$C9/bin1"; cp "$CAY/$C9/travel/target/release/travel" "$CAY/$C9/bin6"
  rm -rf "$CAY/$C9"/{cutplan,travel}/target; tia $R/target nesting-cli
}
dat_do() { dat_cay do; for d in cutplan/vendor/sparrow travel; do cp "$MOC/moc.rs" "$CAY/$C9/$d/src/"; done; }
CT=($R/target/release/nesting-cli $C9/bin1 $C9/bin6)
giu() { mkdir "$TAM/$1"; for b in "${CT[@]}"; do cp "$CAY/$b" "$TAM/$1/"; done; }

echo "== 3. Tắt đo thì giống từng byte"
dat_cay goc; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_goc
dat_do; (export RUSTC_BOOTSTRAP=1; dung "$KHONG_DONG"); giu tat_do
for b in nesting-cli bin1 bin6; do giong $b "$TAM/tat_goc/$b" "$TAM/tat_do/$b"; done
echo "== 4. Không kiểm được: bin1 và bin6 dừng theo đồng hồ. Dựa vào DO so với GOC"

echo "== Hai cây để chạy"
san_sang() {  # thiếu một trong các thứ này thì engine bỏ lần kiểm chặt cuối, không báo gì
  (cd "$CAY/$C9" && PYTHONDONTWRITEBYTECODE=1 "$LIB/bin/python" -c 'import scipy.optimize, shapely, strict, plans') || hong "thiếu thư viện Python"
  in_ma "${CT[@]}"
}
dat_cay goc; dung ""; giu goc; for b in "${CT[@]}"; do co_avx2 "$CAY/$b"; done; san_sang; goi GOC
dat_do; dung "$BAT" ""; giu do; for b in "${CT[@]}"; do co_avx2 "$CAY/$b"; done; san_sang
giong nesting-cli "$TAM/goc/nesting-cli" "$TAM/do/nesting-cli"
for b in bin1 bin6; do ! cmp -s "$TAM/goc/$b" "$TAM/do/$b" || hong "bật đo mà $b không đổi"; done
goi DO
xong
