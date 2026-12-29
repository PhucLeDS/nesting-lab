# 10 luồng: đúng cấu hình của engine, ghi trong yeu_cau.json. Hỏng giữa chừng thì engine chạy tiếp bằng bộ giải nhanh tới hết giờ.
cd backend/nesting
exec python plan_order.py ../rust/target/release/nesting-cli /e10/nha/yeu_cau.json /e10/ra/tho.json cluster
