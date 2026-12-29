# Tám luồng tìm, mỗi luồng gọi một lõi marker-v3. Engine không có lệnh cho cả đơn, nên goi.py gọi đúng hàm mà web gọi.
cd finals
PYTHONPATH=. exec /e10/lib/e09/bin/python /e10/bench/e09/goi.py /e10/vao/DE.json /e10/ra/ket_qua.json
