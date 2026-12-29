#!/usr/bin/env bash
# Dựng GOC và DO của E04. Engine tự biên dịch bằng -march=native khi chạy lần đầu; ở đây dựng sẵn vào .cache/ với x86-64-v3.
# Chạy trên máy GitHub, trong job dung của engine-10.yml.
doi=e04; . "$(dirname "$0")/../../engine10/chung.sh"
cd "$REPO"
echo "== 1, 2. Mã gốc, và bỏ mốc ra đúng mã gốc"; kiem_ma
echo "== Thư viện"; thu_vien
c++ --version | head -1

T=algorithms/main_solver LOI=(.cache/main/place .cache/main/nest) DU=(baseline/{one,two}_way/.cache/{nest,nest-lane})
V3=-march=x86-64-v3
bien() { mkdir -p "$(dirname "$CAY/$2")"; ghi_co "$1" "-std=c++17 -O3 -ffast-math ${*:3} $V3"; (cd "$CAY" && c++ -std=c++17 -O3 -ffast-math "${@:3}" $V3 "$1" -o "$2") || hong "biên dịch $1"; }
dung() {  # CỜ_THÊM: hai lõi chính. Lõi place hay bị engine giết sau một hai giây nên ghi log dày hơn
  bien $T/place.cpp ${LOI[0]} -Wall -Wextra $1 ${1:+-DMOC_NHIP_GHI=400000000} & local a=$!
  bien $T/engine/nest.cpp ${LOI[1]} -Wall -Wextra $1 ${1:+-DMOC_TOI_DA_THU=300} & local b=$!
  wait $a; wait $b
}
du() {  # bộ giải dự phòng trong baseline/, không có mốc nào
  local n o=(); for n in one_way two_way; do
    bien baseline/$n/engine/nest.cpp baseline/$n/.cache/nest & o+=($!)
    bien baseline/$n/engine/lane/nest.cpp baseline/$n/.cache/nest-lane & o+=($!)
  done
  for n in "${o[@]}"; do wait "$n"; done
}
dat_do() { dat_cay do; for d in $T $T/engine; do cp "$MOC/moc.hpp" "$CAY/$d/"; touch -r "$CAY/$T/place.cpp" "$CAY/$d/moc.hpp"; done; }
san_sang() {  # hỏi chính mã của engine: đủ chương trình, mới hơn mã nguồn, nên lượt chạy không biên dịch gì nữa
  (cd "$CAY" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. "$LIB/bin/python" -c '
from algorithms.main_solver import algorithm as a
import core.jobs
assert set(a.programs()) == {"place", "nest"} and all(map(a.settled, a.sources())) and a.start_is_built()') || hong "engine sẽ tự biên dịch lại trong giờ chạy"
  in_ma "${LOI[@]}" "${DU[@]}"
}

echo "== Dựng GOC"; dat_cay goc; dung ""; du; san_sang; for b in "${LOI[@]}"; do co_avx2 "$CAY/$b"; done
mkdir "$TAM/goc"; cp "$CAY"/.cache/main/{place,nest} "$TAM/goc/"; (cd "$CAY" && cp --parents "${DU[@]}" "$TAM/goc/"); goi GOC
echo "== 3. Tắt đo thì giống từng byte"; dat_do; dung ""
for b in place nest; do giong $b "$TAM/goc/$b" "$CAY/.cache/main/$b"; done
echo "== 4. Không kiểm được: hai lõi chạy theo đồng hồ. Dựa vào DO so với GOC"
echo "== Dựng DO"; dung -DMOC_BAT; du; san_sang
for b in place nest; do ! cmp -s "$TAM/goc/$b" "$CAY/.cache/main/$b" || hong "bật đo mà $b không đổi"; done
for b in "${DU[@]}"; do giong "$b" "$TAM/goc/$b" "$CAY/$b"; done
for b in "${LOI[@]}"; do co_avx2 "$CAY/$b"; done
goi DO
xong
