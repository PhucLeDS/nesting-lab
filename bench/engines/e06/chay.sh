# Hai bộ giải cùng đua, 16 làn mỗi bên. Còn IU_NEST_BIN hay IU_ORDER_ENGINE thì engine chỉ chạy một nửa.
unset IU_NEST_BIN IU_ORDER_ENGINE
exec python -m solver.cutting /e10/vao/DE.json /e10/ra/ket_qua.json --seconds "$GIAY" --report /e10/ra/BC.json
