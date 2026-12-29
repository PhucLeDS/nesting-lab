#!/usr/bin/env bash
# mo_goi.sh THU_MUC: mở mọi gói engine-<doi>.tar.zst vào /e10, chủ là root, rồi kiểm lại mã băm từng tệp.
set -euo pipefail
shopt -s nullglob
E=${E10:-/e10}   # E10 chỉ đặt khi thử script này
CAC_ENGINE=$(cd "$(dirname "$0")/../engines" && pwd)
for g in "$1"/engine-*.tar.zst; do
  doi=$(basename "$g" .tar.zst); doi=${doi#engine-}
  zstd -qdc "$g" | sudo tar -C "$E" --no-same-owner -xpf -
  for t in "goi/${doi^^}_GOC" "goi/${doi^^}_DO" "lib/$doi"; do
    if [ -s "$E/$t.bang" ]; then
      (cd "$E/$t" && sudo sha256sum --quiet -c "$E/$t.bang")
    elif [ "$t" != "lib/$doi" ] || grep -qsv '^#' "$CAC_ENGINE/$doi/thu_vien.txt"; then   # chỉ engine không khai thư viện nào mới được có bảng trống
      echo "HỎNG: bảng mã băm của $t trống"; exit 1
    fi
    [ "$(find "$E/$t" -type f | wc -l)" = "$(wc -l < "$E/$t.bang")" ]
    [ "$(sha256sum < "$E/$t.bang")" = "$(cat "$E/$t.sha256")" ]
  done
  echo "OK: engine $doi, đúng mã băm"
done
