#!/usr/bin/env bash
# Thử ba thư viện mốc đo trên máy GitHub, trước khi dựng engine nào.
set -euo pipefail
cd "$(dirname "$0")"; t=$(mktemp -d)
rustc --edition 2021 -O thu_moc.rs -o "$t/thu_rust"
g++ -std=c++17 -O2 -Wall -Wextra -DMOC_BAT -pthread thu_moc.cpp -o "$t/thu_cpp"
g++ -std=c++17 -O2 -pthread thu_moc.cpp -o "$t/tat"; g++ -std=c++17 -O2 -pthread -DKHONG_MOC thu_moc.cpp -o "$t/khong"
cmp "$t/tat" "$t/khong" && echo "OK: moc.hpp tắt thì giống từng byte bản không có mốc"
python3 thu_moc.py "$t/thu_rust" "$t/thu_cpp"
