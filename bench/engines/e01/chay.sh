# --mode free: mỗi mảnh tự chọn 0 hay 180 độ. Bỏ đi là về set_way, cả bộ cùng chiều. Số luồng tự lấy số nhân, ra 4.
cd chung_ket
exec /e10/lib/e01/bin/python tools/solve.py /e10/vao/DE.json --time "$GIAY" --mode free --out /e10/ra/pa
