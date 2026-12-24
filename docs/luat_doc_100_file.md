# Luật đọc kết quả 100 file mới

Viết ngày 24/12/2026, **trước** khi chạy `plan_final100_4cpu`. Không đổi luật sau khi thấy kết quả.

## Lượt chạy

- Plan `plan_final100_4cpu`, `ref_commit` = `hpfn-orig`, codes `H0,HR,HE,PE,PZ`.
- 100 file này chưa dùng để chọn mã hay chỉnh tham số: không trùng 28 file đo và 8 file phát triển.
- Chỉ dùng một lượt đầy đủ đầu tiên. Chỉ chạy lại job hỏng do máy hoặc mạng, không chạy lại vì kết quả.

## Cách tính

Với mỗi file, `WA` là số m² vải thừa trong `runs.csv` (`wa_mm2` / 10⁶). Mốc của file là trung bình của H0 và HR:

    mốc = (WA của H0 + WA của HR) / 2
    lợi của một mã = mốc − WA của mã đó        (dương là tốt hơn)

- Lượt bị lỗi, quá giờ hoặc không hợp lệ tính là 0 bộ, tức là thừa cả tấm.
- p là p một phía của phép thử đổi dấu, dùng hàm `max_t` trong `bench/hpfn_lab.py`, seed 50, 10 000 lần.

## Câu hỏi chính

**HE có ít vải thừa hơn trung bình H0/HR không?**

    p = max_t({"HE": lợi của HE trên 100 file}, random.Random(50))["HE"]

- p ≤ 0,05: xác nhận HE tốt hơn HPFN gốc.
- p > 0,05: chưa xác nhận được. Không có nghĩa là HE kém hơn.

## Câu hỏi phụ

1. PE so với HE: lợi = WA của HE − WA của PE.
2. PZ so với trung bình H0/HR.

Hai phép so này được hiệu chỉnh cùng nhau, mỗi phép đạt khi p ≤ 0,05:

    p = max_t({"PE": lợi của PE so với HE, "PZ": lợi của PZ so với mốc}, random.Random(50))

Câu hỏi phụ không thay được câu hỏi chính, dù kết quả thế nào.

## Lưu ý

- `report.md` do workflow tạo chỉ so với H0 và hiệu chỉnh cho mọi mã, nên cột p và kết luận trong đó không phải là luật này.
- Mọi phân tích khác (số bộ, từng file, phần CAD thêm vào) chỉ để tham khảo.
