# 16 luồng: đúng cấu hình của engine. Báo 4 thì ba phần của thuật toán tắt hẳn.
cd cutting-plan-solver
exec /e10/lib/e05/bin/python solver/run.py /e10/vao/DE.json --mode free_180 --time "$GIAY" --threads 16 --out /e10/ra/pa
