# 16 luồng: đúng cấu hình của engine. Ít hơn 8 thì lượt giác đầu ăn gần hết giờ.
exec target/release/hpfn-final plan /e10/vao/DE.json --mode free --seconds "$GIAY" --threads 16 --out /e10/ra/pa
