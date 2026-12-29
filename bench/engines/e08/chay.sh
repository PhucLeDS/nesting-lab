# 4 CPU: 2 lần giác cùng lúc, mỗi lần 2 luồng. Góc 0 độ vì đề chỉ cho 0 và 180.
exec /e10/lib/e08/bin/python -m finals_core.pipeline /e10/vao/DE.json --mode free_180 --profile max --theta 0 \
  --time-budget "$GIAY" --workers 4 --out /e10/ra/ket_qua.json --report /e10/ra/BC.json
