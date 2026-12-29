#!/usr/bin/env bash
# Chuẩn bị GOC và DO của E08. Lõi là tệp .whl dựng sẵn, chỉ giải nén, không dựng lại. Chạy trong job dung của engine-10.yml.
doi=e08; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
(cd engines/e08/engine/wheels && sha256sum -c --quiet SHA256SUMS)

loi() {  # giải nén lõi bằng chính hàm của engine, rồi hỏi lại engine đang dùng lõi nào
  (cd "$CAY" && PYTHONDONTWRITEBYTECODE=1 "$LIB/bin/python" - <<'PY'
from finals_core.nesting.spyrrow_engine import engine_info
i = engine_info()
print("lõi:", i["module"], i["version"])
assert i["native"] and i["module"].startswith("/e10/cay/engine/native/"), "không nạp được lõi AVX2"
PY
  ) || hong "lõi của E08"
  chmod -R a+rX "$CAY/engine/native"
  ghi_co "lõi dựng sẵn" "$(sha256sum < "$CAY/engine/wheels/SHA256SUMS" | cut -c1-16)"
  co_avx2 "$(find "$CAY/engine/native" -name '*.so' | head -1)"
}
bang_loi() { (cd "$CAY" && find engine/native -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum); }
echo "== 3. Không áp dụng: phần biên dịch không sửa. Thay bằng: lõi của GOC và DO giống từng byte"
dat_cay goc; loi; bang_loi > "$TAM/loi_goc"; goi GOC
dat_cay do; loi; bang_loi > "$TAM/loi_do"; goi DO
giong "lõi spyrrow" "$TAM/loi_goc" "$TAM/loi_do"; grep '\.so' "$TAM/loi_goc"
echo "== 4. Không kiểm được: engine chạy theo đồng hồ. Dựa vào DO so với GOC"
xong
