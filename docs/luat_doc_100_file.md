# Luật đọc kết quả 100 file mới

Viết và sửa ngày 24/12/2026, **trước** khi chạy `plan_final100_4cpu`. Không đổi luật sau khi thấy kết quả.

`bench/read_final100.py` tính và in kết luận đúng theo luật này.

## Lượt chạy

- Plan `plan_final100_4cpu`, `ref_commit` = `hpfn-orig`, codes `H0,HR,HE,PE,PZ`.
- 100 file này chưa dùng để chọn mã hay chỉnh tham số: không trùng 28 file đo và 8 file phát triển.
- Chỉ dùng một lượt đầy đủ đầu tiên. Chỉ chạy lại job hỏng do máy hoặc mạng, không chạy lại vì kết quả.
- Chỉ kết luận khi có đủ 5 mã của cả 100 file.

## Cách tính

Với mỗi file, `WA` là số m² vải thừa (`wa_mm2` / 10⁶). Mốc của file là trung bình của H0 và HR:

    mốc = (WA của H0 + WA của HR) / 2
    lợi của một mã = mốc − WA của mã đó        (dương là tốt hơn)

p là p một phía của phép thử đổi dấu, dùng hàm `max_t` trong `bench/hpfn_lab.py`, seed 50, 10 000 lần.

**Lượt lỗi** là lượt có trạng thái khác `ok` và `empty` (`empty` là bản xếp hợp lệ nhưng có 0 bộ):

- HE, PE hoặc PZ lỗi: tính 0 bộ, tức là thừa cả tấm.
- Một trong hai mã H0, HR lỗi: mốc của file đó chỉ lấy mã còn lại.
- Cả H0 và HR lỗi: loại file đó khỏi mọi phép tính và ghi rõ tên file.

## Câu hỏi chính

**HE có ít vải thừa hơn mốc không?**

    p = max_t({"HE": lợi của HE}, random.Random(50))["HE"]

- p ≤ 0,05: xác nhận HE tốt hơn HPFN gốc.
- p > 0,05: chưa xác nhận được. Không có nghĩa là HE kém hơn.

## Câu hỏi phụ

1. PE so với mốc.
2. PE so với HE: lợi = WA của HE − WA của PE.
3. PZ so với mốc.

Ba phép so được hiệu chỉnh cùng nhau trong một lần gọi, mỗi phép đạt khi p ≤ 0,05:

    p = max_t({"PE": lợi của PE so với mốc,
               "PE-HE": lợi của PE so với HE,
               "PZ": lợi của PZ so với mốc}, random.Random(50))

- PE so với HE ít khả năng phát hiện khác biệt, vì đó là hai lần chạy riêng: nhiễu giữa hai lần chạy có thể che mất phần CAD thêm vào.
- p > 0,05 ở phép so này **không** có nghĩa là phần CAD vô ích. Phần CAD được đo riêng ở mục dưới.
- Câu hỏi phụ không thay được câu hỏi chính, dù kết quả thế nào.

## Đóng góp của CAD

Tính ngay trong từng lượt PE, nên không bị nhiễu giữa hai lần chạy:

    CAD thêm = số bộ cuối − n_hpfn        (n_hpfn là số bộ ngay sau phần HPFN)

Báo tổng số bộ và số file tăng, không tính p. Lượt PE lỗi không tính vào mục này và được ghi rõ.

## Chọn nền cho đợt sau

Xét lần lượt, dừng ở nhánh đầu tiên đúng:

1. **PE hoặc PZ đạt** ở phép so với mốc: lấy mã đạt. Cả hai đạt thì lấy mã có tổng vải thừa ít hơn.
2. **Chỉ HE đạt** (câu hỏi chính): dùng PE, vì PE = HE + CAD trong giờ thừa. Điều kiện, xét trên cả 100 file: PE không có lượt lỗi và không có file nào số bộ cuối < `n_hpfn`. Không thỏa điều kiện thì dùng HE.
3. **Cả HE, PE, PZ đều không đạt**: dùng PA.

- Chọn PE ở nhánh 2 **không** có nghĩa là PE đã được xác nhận tốt hơn mốc.
- Dù chọn nhánh nào, nền vẫn phải nghiệm thu lại một lần trên 100 file khác chưa dùng.

## Lưu ý

- `report.md` do workflow tạo chỉ so với H0 và hiệu chỉnh cho mọi mã, nên cột p và kết luận trong đó không phải là luật này.
- Mọi phân tích khác (số bộ, từng file) chỉ để tham khảo.
