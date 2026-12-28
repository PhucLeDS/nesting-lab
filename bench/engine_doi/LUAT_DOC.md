# Luật đọc: engine của đội trên 1.000 file

Viết trước khi chạy. Sau khi có kết quả thì không sửa cách tính hay ngưỡng ở đây. Muốn xem thêm điều gì thì viết ở mục riêng, ghi rõ là xem thêm sau khi đã có kết quả.

## 1. Chạy gì

| Mã | Chương trình | Dùng để |
|---|---|---|
| **GOC** | Mã của đội ở commit `8abbbc3`, không sửa một byte | Kết quả chính thức |
| **DO** | Cùng mã đó + mốc đo (`moc_do.patch`) | Phân tích |

- Cả hai chạy `hpfn solve <đề> -o <bài> --time 110 --threads 4`. DO thêm `--stats <tệp log>`.
- Cùng bộ dựng `nightly-2026-12-16`, `--features simd`, `x86-64-v3`, không dùng PGO, vì cách dựng của đội cũng không dùng.
- 1.000 file × 2 mã = 2.000 lượt. Hai mã của một file chạy lần lượt trên cùng một máy, file sau đổi thứ tự.
- Cả hai bật `HPFN_DEBUG=1`, biến có sẵn của engine, chỉ để in chu kỳ khối và kết quả nén.

## 2. Mốc đo không được làm đổi engine

`dung.sh` kiểm bốn điều trước khi chạy. Sai một điều thì cả lượt dừng ở bước đầu:
1. Mã gốc đúng từng byte so với `GOC.sha256` (114 tệp).
2. Bỏ mọi mốc đo khỏi mã của DO thì ra đúng mã gốc, từng byte.
3. Tắt đo thì hai mã nguồn dựng ra cùng một chương trình, từng byte.
4. Cùng việc, cùng số ngẫu nhiên: bật đo hay tắt đo cho cùng bài xếp, từng bit.

Sau khi chạy, xem thêm DO − GOC. Lệch quá 3 lần sai số chuẩn về số bộ thì coi là không đạt: phải tìm lý do, và chỉ dùng DO để xem tỉ lệ, không dùng để nói về số bộ. Lệch dưới mức đó là may rủi giữa hai lần chạy, vì engine chạy theo đồng hồ nên không lần nào giống hệt lần nào.

## 3. Hai cuốn sổ phải khép kín

**Sổ giờ.** Mỗi luồng luôn ở đúng một trong 13 việc. Tổng 13 việc phải bằng cả đời của luồng (99,9% đến 100,1%). Cả lượt: đọc đề + từng giai đoạn + giờ trống = 110 giây, lệch dưới 1 ms.

**Sổ vải.** Với chu kỳ `P`, chiều cao tấm `W`, chiều dài tấm `L`, diện tích một bộ `A`, số bộ cuối `N`, dải `N` bộ dài `D(N)`:

| Phần mất | Công thức |
|---|---|
| Lỗ hổng trong khối | `N × (P/2 × W − A)` |
| Hai đầu dải | `(D(N) − N × P/2) × W` |
| Đoạn dư chưa đủ một bộ | `(L − D(N)) × W`, âm nếu nén cứu được bộ cuối |

Ba phần cộng lại phải bằng `L × W − N × A`, lệch dưới 1 mm².

Hai dòng "cả lượt cộng đúng 110 giây" và "sổ vải cộng đúng" đúng sẵn theo cách tính, nên chỉ bắt được lỗi viết công thức. Kiểm được số đo thật là sổ giờ của từng luồng, và phép so chiều dài dải với engine: lệch quá 0,000001 mm thì `phan_tich.py` tự dừng.

Sổ nào không khép thì mọi kết luận dựa trên sổ đó bị bỏ, phải tìm lỗi trước.

## 4. Chấm từng giai đoạn

- **Đem lại:** số bộ tăng thêm khi đi qua giai đoạn đó, theo thứ tự xếp dải → viên → khối (hai đầu cắt thẳng) → vòng ngắn → vòng dài → nén. Cộng lại đúng bằng số bộ cuối. Riêng viên còn tính "bỏ hẳn viên thì mất bao nhiêu", vì khối làm lại gần hết việc của viên.
- **Đoạn cuối:** 20% giờ cuối của tìm khối; vòng dài của hai đầu; nửa giờ sau của nén. Tính ra bộ trên 1.000 file.
- **Trần:** thêm bao nhiêu bộ nếu bớt 10% phần vải mất của chính giai đoạn đó. Với nén: 10% số file còn vượt tới 45 mm.

| Đoạn cuối đem lại (bộ/1.000 file) | Nhận xét |
|---|---|
| từ 10 | còn thiếu giờ: nhanh hơn hoặc lâu hơn thì vẫn lợi |
| 3 đến dưới 10 | gần bão hòa |
| dưới 3 | đã bão hòa: muốn hơn phải đổi cách làm |

- **Yếu nhất, đáng sửa nhất:** giai đoạn có trần lớn nhất.
- **Tốt nhất, kém nhất mỗi giây:** bộ đem lại chia cho số giây dùng. Riêng viên lấy số bộ mất nếu bỏ hẳn viên, vì khối làm lại gần hết việc của viên. Bảng chấm và phần tóm tắt dùng cùng cách tính này.
- **Trong một lần dời mảnh:** lấy phần gỡ được chia cho phần giờ. Trên 1 là lãi, dưới 1 là tốn hơn phần nó đem lại.

20% giờ cuối của tìm khối là bước ép tinh. Bỏ nó khác với chạy ngắn hơn, nên con số này chỉ cho biết đoạn đó có ích hay không, không cho biết thêm giờ thì lợi bao nhiêu.

## 5. Điều không được kết luận

- Đây là phép đo một engine, không phải so hai engine. Không suy ra "đổi X sẽ tốt hơn". Muốn biết thì phải chạy thử.
- Trần là phép tính "giả sử", không phải dự báo.
- Mạnh yếu theo loại file chỉ đọc theo nhóm từ 20 file trở lên.
- Không dùng kết quả từng file của 864 file nhóm `new` để chỉnh mã.
- Bản này không dùng PGO, nên không đặt thẳng cạnh số của KT hay các mã khác trong lab.
