# Luật đọc kết quả 1000 file (nghiệm thu)

Viết và sửa ngày 24/12/2026, **trước** khi chạy `plan_full1000_4cpu`. Không đổi luật sau khi thấy kết quả.

`bench/read_full1000.py` tính và in kết luận đúng theo luật này. Workflow tự chạy nó ở bước cuối.

## Mục đích

Chốt mức cải thiện cuối cùng của HE, PE, PZ so với HPFN gốc trên toàn bộ 1000 file, và chọn nền cho đợt cải tiến tiếp theo.

**Đây là một đợt mới, độc lập hoàn toàn.** Không đọc, không ghép và không so p với kết quả của các lượt cũ. Mọi con số chỉ lấy từ lượt này.

## Lượt chạy

- Plan `plan_full1000_4cpu`, `ref_commit` = `hpfn-orig`, codes `all` (plan này chỉ có 5 mã H0, HR, HE, PE, PZ).
- Không đổi mã giải và thiết lập của 5 mã.
- Mỗi job chạy lần lượt 4 file; 5 mã của một file luôn trên cùng một máy.
- Chỉ dùng một lượt đầy đủ đầu tiên. Không chạy lại vì kết quả.

## Lỗi và dữ liệu thiếu

- **Lỗi máy hoặc mạng** (job đỏ, thiếu gói kết quả): chạy lại job đó bằng "Re-run failed jobs". Cả 4 file của job được chạy lại từ đầu, vì 5 mã của một file phải ở trên cùng một máy. `summary.md` ghi rõ job nào đã chạy lại.
- **Lỗi do mã giải** (`crash`, `timeout`, `invalid`, `no_output`): không chạy lại. Lượt đó vẫn được coi là **đủ dữ liệu** và tính như sau:
  - HE, PE hoặc PZ lỗi: tính 0 bộ, tức là thừa cả tấm.
  - Một trong hai mã H0, HR lỗi: mốc của file đó chỉ lấy mã còn lại.
  - Cả H0 và HR lỗi: loại file đó khỏi mọi phép tính và ghi rõ tên file.
- `empty` là bản xếp hợp lệ nhưng có 0 bộ, không phải lỗi.
- Chỉ kết luận khi có đủ 5000 lượt (1000 file × 5 mã). Thiếu, trùng hoặc lẫn dữ liệu thì script báo lỗi và dừng, không tự bỏ qua.

## Nhóm file

| Nhóm trong plan | Số file | Đã dùng để làm gì trước đợt này |
|---|---:|---|
| `dev` | 8 | thử khi viết mã |
| `study28` | 28 | so sánh và chọn mã |
| `final100` | 100 | xác nhận mã đã chọn |
| `new` | 864 | chưa dùng lần nào |

Kết quả **từng file** của nhóm `new` chỉ để lưu (`runs.csv`, `files.csv`) và nghiệm thu, **không dùng để chỉnh mã hay tham số**. Vì vậy danh sách file lợi nhất và kém nhất chỉ lấy từ 136 file cũ.

## Cách tính

Với mỗi file, `WA` là số m² vải thừa:

    mốc = (WA của H0 + WA của HR) / 2
    lợi của một mã = mốc − WA của mã đó        (dương là tốt hơn)

- p là p một phía của phép thử đổi dấu, dùng hàm `max_t` trong `bench/hpfn_lab.py`, seed 50, 10 000 lần.
- Khoảng 95% của tổng lợi tính bằng hàm `bootstrap` trong `bench/hpfn_lab.py`, seed 50, 10 000 lần.

## Câu 1. Mức cải thiện cuối cùng

Với cả 5 mã, báo trên 1000 file: tổng số bộ, tổng vải thừa, phần trăm vải thừa giảm, phần trăm vải dùng được, lợi so với mốc và khoảng 95%, số file tốt hơn / bằng / kém mốc, thời gian chạy.

**Con số chính thức là lợi trên cả 1000 file.** Bảng của 864 file `new` và của từng nhóm được báo kèm.

## Câu 2. Mã nào được nghiệm thu

    p = max_t({"HE": lợi của HE, "PE": lợi của PE, "PZ": lợi của PZ}, random.Random(50))

Tính một lần trên cả 1000 file và một lần chỉ trên 864 file `new`. Một mã **được nghiệm thu** khi p ≤ 0,05 ở **cả hai** lần.

Lần tính trên file `new` để chắc rằng cải thiện không đến từ các file đã dùng để chọn mã.

## Câu 3. PE và PZ so với HE

Trên cả 1000 file, xét cả hai chiều:

    p = max_t({"PE>HE": WA của HE − WA của PE, "HE>PE": WA của PE − WA của HE,
               "PZ>HE": WA của HE − WA của PZ, "HE>PZ": WA của PZ − WA của HE}, random.Random(50))

- p ≤ 0,05 ở chiều nào thì mã đứng trước tốt hơn.
- Cả hai chiều đều > 0,05: chưa phân biệt được. Không có nghĩa là hai mã bằng nhau.

## Chọn nền cho đợt sau

1. Không mã nào được nghiệm thu: giữ HPFN gốc.
2. HE được nghiệm thu: lấy HE. PE hoặc PZ chỉ thay HE khi đạt **cả ba** điều kiện:
   - được nghiệm thu ở câu 2;
   - p ≤ 0,05 ở câu 3 theo chiều tốt hơn HE;
   - tổng vải thừa trên cả 1000 file ít hơn HE **ít nhất 1%**.

   Nếu cả PE và PZ đều đạt thì lấy mã có tổng vải thừa ít hơn.
3. HE không được nghiệm thu: trong các mã được nghiệm thu, lấy mã có tổng vải thừa ít nhất.

Khi không đủ ba điều kiện thì giữ HE, vì HE đơn giản hơn: PE và PZ còn dùng thêm thời gian thừa cho CAD.

## Chỉ để tham khảo

- Đóng góp của CAD trong lượt PE = số bộ cuối − `n_hpfn`.
- Bảng theo từng nhóm file, danh sách file lợi nhất và kém nhất.
- Thời gian chạy. Nếu HE lâu hơn H0 và HR thì `summary.md` ghi rõ lâu hơn bao nhiêu.

## Dùng file ở các đợt sau

- Kiểm tra mã mới: chạy 28 file của `plan_w2_4cpu`, cần thêm thì 100 file của `plan_final100_4cpu`. Luôn chạy lại các mã cũ trong **cùng một lượt** với mã mới, không so với số của lượt cũ.
- 1000 file chỉ dùng để nghiệm thu cuối mỗi đợt.
- Tham số chỉ chỉnh trên 8 file `dev`.
