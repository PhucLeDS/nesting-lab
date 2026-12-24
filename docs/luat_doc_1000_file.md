# Luật đọc kết quả 1000 file (nghiệm thu)

Viết ngày 24/12/2026, **trước** khi chạy `plan_full1000_4cpu`. Không đổi luật sau khi thấy kết quả.

`bench/read_full1000.py` tính và in kết luận đúng theo luật này. Workflow tự chạy nó ở bước cuối.

## Mục đích

Chốt mức cải thiện cuối cùng của HE, PE, PZ so với HPFN gốc trên toàn bộ 1000 file, và chọn nền cho đợt cải tiến tiếp theo.

## Lượt chạy

- Plan `plan_full1000_4cpu`, `ref_commit` = `hpfn-orig`, codes `all` (plan này chỉ có 5 mã H0, HR, HE, PE, PZ).
- Thiết lập của 5 mã giống hệt `plan_final100_4cpu`. Mỗi máy chạy lần lượt 4 file; 5 mã của một file luôn trên cùng một máy.
- Chỉ dùng một lượt đầy đủ đầu tiên. Chỉ chạy lại job hỏng do máy hoặc mạng, không chạy lại vì kết quả.
- Chỉ kết luận khi có đủ 5 mã của cả 1000 file.

## Nhóm file

| Nhóm trong plan | Số file | Đã dùng để làm gì |
|---|---:|---|
| `dev` | 8 | thử khi viết mã |
| `study28` | 28 | so sánh và chọn mã |
| `final100` | 100 | xác nhận HE, chọn nền |
| `new` | 864 | chưa dùng lần nào |

## Cách tính

Mốc, lợi, p (`max_t`, seed 50, 10 000 lần) và cách tính lượt lỗi giống `docs/luat_doc_100_file.md`:

    mốc = (WA của H0 + WA của HR) / 2
    lợi của một mã = mốc − WA của mã đó        (dương là tốt hơn)

Khoảng 95% của tổng lợi tính bằng `bootstrap` trong `bench/hpfn_lab.py`, seed 50.

## Câu 1. Mức cải thiện cuối cùng

Với HE, PE, PZ, báo trên cả 1000 file: tổng số bộ, tổng vải thừa, lợi so với mốc và khoảng 95%, phần trăm vải thừa giảm, phần trăm vải dùng được.

**Con số chính thức là lợi trên cả 1000 file.**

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
2. HE được nghiệm thu: lấy HE, trừ khi PE hoặc PZ cũng được nghiệm thu **và** tốt hơn HE ở câu 3. Nếu cả hai đều hơn thì lấy mã có tổng vải thừa ít hơn.
3. HE không được nghiệm thu: trong các mã được nghiệm thu, lấy mã có tổng vải thừa ít nhất.

Khi không phân biệt được thì chọn HE vì HE đơn giản hơn và chạy nhanh hơn (khoảng 60 giây so với 100 giây). Luật này thay cho mục "Chọn nền cho đợt sau" của lượt 100 file.

## Chỉ để tham khảo

- Đóng góp của CAD trong lượt PE = số bộ cuối − `n_hpfn`.
- Kết quả theo từng nhóm file. Nhóm `final100` cho biết lượt 100 file có lặp lại được không.
- `report.md` của workflow chỉ so với H0, nên cột p và kết luận trong đó không phải là luật này.

## Dùng file ở các đợt sau

- Kiểm tra mã mới: chạy 28 file của `plan_w2_4cpu`, cần thêm thì 100 file của `plan_final100_4cpu`. Luôn chạy lại các mã cũ trong **cùng một lượt** với mã mới, không so với số của lượt cũ.
- 1000 file chỉ dùng để nghiệm thu cuối mỗi đợt.
- Sau lượt này không còn file nào chưa dùng. Vì vậy không chỉnh tham số theo kết quả từng file của lượt 1000; tham số chỉ chỉnh trên 8 file `dev`.
