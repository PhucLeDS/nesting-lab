#!/usr/bin/env bash
# Dựng GOC và DO của E03 bằng chính engine/build.py có sẵn. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e03; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
python3.12 -m venv "$TAM/zig"   # trình dựng chỉ cần lúc này, không gói theo
"$TAM/zig/bin/pip" install --quiet --only-binary=:all: --no-deps ziglang==0.17.1
echo "trình dựng: ziglang $("$TAM/zig/bin/python" -m ziglang version)"

dung() {  # chỗ đệm trống mỗi lần. build.py chỉ in cảnh báo khi nest2 hỏng, nên phải tự kiểm đủ ba chương trình
  rm -rf "$TAM/zc"; ghi_co engine/build.py "ziglang 0.17.1, build.py $(sha256sum < "$CAY/engine/build.py" | cut -c1-16)"
  (cd "$CAY" && PYTHONDONTWRITEBYTECODE=1 ZIG_LOCAL_CACHE_DIR="$TAM/zc" ZIG_GLOBAL_CACHE_DIR="$TAM/zig-dem" "$TAM/zig/bin/python" engine/build.py) || hong "engine/build.py"
  for b in nest plan nest2; do [ -x "$CAY/engine/build/$b" ] || hong "thiếu engine/build/$b"; done
  in_ma engine/build/{nest,plan,nest2}
}
dat_do() { dat_cay do; { [ "$1" = tat ] || echo '#define MOC_BAT'; cat "$MOC/moc.hpp"; } > "$CAY/engine/src2/moc.hpp"; }   # build.py không nhận thêm cờ

echo "== Dựng GOC"; dat_cay goc; dung; co_avx2 "$CAY/engine/build/nest2"
mkdir "$TAM/goc"; cp "$CAY"/engine/build/{nest,plan,nest2} "$TAM/goc/"; goi GOC
echo "== 3. Tắt đo thì giống từng byte"; dat_do tat; dung
for b in nest plan nest2; do giong "$b" "$TAM/goc/$b" "$CAY/engine/build/$b"; done
echo "== 4. Không kiểm được: nest2 chạy theo đồng hồ, nhiều luồng. Dựa vào DO so với GOC"
echo "== Dựng DO"; dat_do bat; dung
for b in nest plan; do giong "$b" "$TAM/goc/$b" "$CAY/engine/build/$b"; done   # hai chương trình này không có mốc
! cmp -s "$TAM/goc/nest2" "$CAY/engine/build/nest2" || hong "bật đo mà nest2 không đổi"
co_avx2 "$CAY/engine/build/nest2"
goi DO
xong
