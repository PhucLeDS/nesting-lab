#!/usr/bin/env bash
# Dựng GOC và DO của E01 bằng chính chung_ket/build.sh có sẵn. Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e01; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"   # engine cần Python 3.13, máy GitHub chỉ có sẵn 3.12: để hẳn một bản 3.13 trong thư mục thư viện
python3.12 -m venv "$TAM/uv"; "$TAM/uv/bin/pip" install --quiet --only-binary=:all: --no-deps uv==0.14.0
export UV_PYTHON_INSTALL_DIR=$LIB/py UV_CACHE_DIR=$TAM/uv-dem
"$TAM/uv/bin/uv" python install --quiet --no-bin 3.13
thu_vien "$("$TAM/uv/bin/uv" python find --managed-python 3.13)"
"$LIB/bin/python" -VV; g++ --version | head -1

LOI=(solver_cpp/bin/nest_pgo chung_ket/engine/nester)
dung() {  # PGO CỜ_THÊM. Bỏ lõi cũ trước: lõi cũ hơn mã thì engine chỉ in một dòng LƯU Ý rồi hỏng mọi lượt giác
  rm -rf "$CAY/solver_cpp/bin" "$CAY/chung_ket/engine/nester"
  ghi_co chung_ket/build.sh "PGO=$1 CXX=g++ $V3 $2"
  (cd "$CAY" && PGO=$1 CXX="g++ $V3 $2" bash chung_ket/build.sh) || hong "chung_ket/build.sh"
  for b in "${LOI[@]}"; do [ -x "$CAY/$b" ] || hong "thiếu $b"; done
  in_ma "${LOI[@]}"
}
V3=-march=x86-64-v3
dat_do() { dat_cay do; cp "$MOC/moc.hpp" "$CAY/solver_cpp/src/"; cp "$MOC/moc.hpp" "$CAY/chung_ket/engine/"; }
[ -s "$REPO/engines/e01/ke_hoach/doan_dai.json" ] || hong "thiếu mô hình ke_hoach/doan_dai.json"

echo "== 3. Tắt đo thì giống từng byte. Dựng không PGO, vì PGO học theo giờ nên hai lần dựng không bao giờ trùng"
dat_cay goc; dung 0 ""; mkdir "$TAM/tat"; for b in "${LOI[@]}"; do cp "$CAY/$b" "$TAM/tat/"; done
dat_do; dung 0 ""; for b in "${LOI[@]}"; do giong "$b" "$TAM/tat/$(basename "$b")" "$CAY/$b"; done
echo "== 4. Không kiểm được: hai lõi chạy theo đồng hồ. Dựa vào DO so với GOC"
echo "== Hai cây để chạy, có PGO, dựng lần lượt trong cùng job này"
dat_cay goc; dung 1 ""; for b in "${LOI[@]}"; do co_avx2 "$CAY/$b"; done; goi GOC
dat_do; dung 1 "-DMOC_BAT -DMOC_TOI_DA_THU=300"; for b in "${LOI[@]}"; do co_avx2 "$CAY/$b"; done; goi DO   # lõi sống vài giây, mỗi lượt có vài trăm tiến trình
xong
