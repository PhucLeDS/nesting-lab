# 14 luồng: đúng cấu hình của engine. Lệnh trả mã 1 khi có dưới 3 phương án; có tệp thì vẫn chấm.
exec /e10/lib/e03/bin/python -m backend.run /e10/vao/DE.json --giay "$GIAY" --luong 14 --ra /e10/ra/ket_qua.json
