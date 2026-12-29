#!/usr/bin/env bash
# Chuẩn bị máy GitHub cho khung: người dùng engine10, thư mục /e10, và môi trường Python riêng của khung và bộ kiểm.
set -euo pipefail
id engine10 >/dev/null 2>&1 || sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin engine10
sudo install -d -m 755 /e10
sudo install -d -m 755 -o "$(id -un)" -g "$(id -gn)" /e10/goi /e10/lib /e10/bench
sudo install -d -m 700 /e10/de /e10/run   # đề, log và kết quả các lượt: engine không được đọc
python3 -m venv /e10/lib/khung
/e10/lib/khung/bin/pip install --quiet --disable-pip-version-check --only-binary=:all: --no-deps numpy==2.6.0 shapely==2.2.0
# Phần của mình ở từng engine mà lúc chạy cần tới: script gọi và biến môi trường.
for d in bench/engines/*/; do
  doi=$(basename "$d"); mkdir -p "/e10/bench/$doi"
  find "$d" -maxdepth 1 -type f \( -name chay.sh -o -name truoc.sh -o -name sau.sh -o -name moi_truong.txt -o -name '*.py' \) -exec cp -t "/e10/bench/$doi" {} +
done
echo "ảnh máy: ${ImageOS:-?} ${ImageVersion:-?}, nhân $(uname -r), $(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2 | xargs), $(nproc) vCPU"
