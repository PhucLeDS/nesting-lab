# Luật đọc kết quả đợt 8

Viết ngày 29/12/2026, **trước** khi có kết quả. Không sửa sau khi lượt đầu tiên bắt đầu chạy.

`bench/doc_loc8.py` tính và in kết luận đúng theo luật này.

## Lượt chạy

- Bốn plan `plan_loc8a_4cpu`, `plan_loc8b_4cpu`, `plan_loc8c_4cpu`, `plan_loc8d_4cpu`, mỗi plan một seed: 70042, 80042, 90042, 100042. `ref_commit` = `hpfn-orig`, codes `all`.
- Mỗi plan có 130 mã × 128 file = 16.640 lượt, cả bốn là 66.560 lượt. 130 mã của một file chạy trọn trên một máy.
- 128 mã `X...` là mọi tổ hợp của 7 thứ A C F J K L N trên nền mới của đợt 7. `X0` là không thứ nào, `XACFJKLN` là đủ 7 thứ. `KT` và `KF` là hai mốc.
- Mỗi plan chỉ dùng một lượt chạy. Job hỏng do máy hoặc mạng thì chạy lại riêng job đó. Không chạy lại vì kết quả.
- **Chỉ kết luận khi đủ cả 4 seed.** Đọc 1 đến 3 seed thì mọi số chỉ để xem, báo cáo ghi "chưa đủ seed" và không chọn bộ nào.
- Thiếu lượt, thừa lượt, một file nằm trên hai máy, hai tệp cùng seed, hoặc hai tệp khác cấu hình thì script báo lỗi và dừng, không tự bỏ qua.

## Hai thước đo

**Chiều dài (mm), dùng để kết luận.** Với mỗi lượt, tính chiều dài dải m bộ trước khi nén:

    m = số bộ chưa nén của X0 ở seed nhỏ nhất đang đọc + 1
    chiều dài = m × chu kỳ / 2 + phần thừa hai đầu
    lợi của một mã = −(trung bình chiều dài theo các seed)        (lớn hơn là tốt hơn)

Mỗi file một m, dùng chung cho mọi mã và mọi seed.

**Số bộ trên 1.000 file, để đối chiếu.** 1.000 × trung bình số bộ hợp lệ theo các seed.

- File nào có bất kỳ lượt nào của 130 mã không ra khối thì bỏ khỏi thước chiều dài ở mọi seed, và ghi rõ tên file cùng mã. Số bộ vẫn tính trên đủ 128 file.
- Sai số chuẩn luôn tính **theo file**: mỗi file một số, sau khi đã lấy trung bình các seed. Không coi các seed hay các mã là mẫu độc lập.
- "Tỉ lệ" ở dưới là số đo chia cho sai số chuẩn của nó.

## Chặn, xét trước khi chọn bộ

1. Có lượt nào của mã chứa C quá 118 giây: **cấm C**, không bộ nào được có C.
2. Tỉ lệ lượt không ra khối trong mọi lượt của 64 mã chứa N trên 1 phần 1.000: **cấm N**. Từ trên 0 đến 1 phần 1.000 thì chỉ ghi lại. Đủ 4 seed là 32.768 lượt, nên 32 lượt thì chưa cấm, 33 lượt thì cấm.
3. BỘ CHỐT hoặc BỘ CHẮC có lượt lỗi (trạng thái khác `ok` và `empty`): ghi "có lượt lỗi, chưa kết luận", nêu mã và file.
4. Tổng số bộ của `KT` ở một seed nằm ngoài 2.490 đến 2.520: ghi "mốc lệch, cần xem lại máy hoặc bản dựng". Đợt 7 đo 10 lần được 2.504 đến 2.510.

## Câu 1. Từng thứ

Lợi trung bình của một thứ = trung bình 64 mã có nó trừ trung bình 64 mã không có nó, theo chiều dài.

- Tỉ lệ từ 3 trở lên: **giữ**.
- Từ 2 đến dưới 3: **xem thêm**.
- Còn lại, kể cả số âm: **loại**.

## Câu 2. Từng cặp và từng bộ ba

    T của cặp ab = lợi của a khi có b − lợi của a khi không có b
    tác dụng chung của bộ ba abc = T của ab khi có c − T của ab khi không có c

Xét 21 cặp và 35 bộ ba:

- Tỉ lệ từ +3,3 trở lên: **hợp nhau**.
- Từ −3,3 trở xuống: **giẫm chân**.
- Còn lại: **chưa thấy vướng**.

Mức 3,3 là để cả 56 phép thử cộng lại chỉ có khoảng 5% khả năng báo nhầm một cái. T ở đây gấp đôi số trong bảng cặp của báo cáo đợt 7.

## Câu 3. Bộ tốt nhất

1. Lập mô hình: 7 thứ, thêm các cặp và bộ ba có tỉ lệ từ 3,3 trở lên, dương hay âm.
2. Lấy bộ có số đoán cao nhất trong 128 bộ, trừ các bộ có thứ bị cấm.
3. Bỏ dần thứ yếu nhất, tính lại sau mỗi lần bỏ, tới khi thứ nào còn lại cũng có lợi từ **2** lần sai số trở lên khi đặt cạnh các thứ còn lại. Kết quả là **BỘ CHỐT**.
4. Làm lại với mức **3** lần. Kết quả là **BỘ CHẮC**.
5. BỘ CHỐT là câu trả lời, trừ khi số bộ đo thẳng của nó kém BỘ CHẮC từ 2 lần sai số trở lên. Khi đó lấy BỘ CHẮC.

Vì sao mức 2 cho BỘ CHỐT: chủ dự án đã mô phỏng 300 lần với nhiễu của đợt 7 và 4 seed, mức 2 mất trung bình 0,8 mm so với bộ tốt nhất thật, mức 3 mất 2,3 mm. Thêm nhầm một thứ vô ích gần như không mất gì, còn bỏ sót một thứ có ích thì mất thật.

## Câu 4. Đối chiếu với số đo thẳng

Cả 128 bộ đều được chạy thật. Lấy bộ mà câu 3 trả lời, tức BỘ CHỐT, hoặc BỘ CHẮC nếu bước 5 đã chuyển sang nó:

- Theo từng file, lấy lợi đo thẳng của nó so với `X0` trừ lợi mô hình đoán. Tỉ lệ từ 3,3 trở lên, dương hay âm: ghi "mô hình lệch số đo, chưa kết luận" và không đưa ra bộ nào.
- Liệt kê các mã có lợi đo thẳng hơn nó từ 3,5 lần sai số trở lên. Không có thì ghi "không có". Có thì ghi "cần xem lại", không tự đổi bộ.

Không chọn mã theo thứ hạng trong bảng 128 mã.

## Đoán trước, không dùng để kết luận

Ghi lại để sau này so:

- BỘ CHỐT sẽ là `ACFJLN` hoặc `ACFJKLN`.
- J và K giẫm chân: T khoảng −12 mm. K chỉ thêm khoảng 1 mm khi đã có J.
- C và L có thể hợp nhau: T khoảng +5 mm.
- BỘ CHỐT ngắn hơn `KT` khoảng 45 đến 53 mm.

## Lưu ý

Cột "Kết luận" trong `report.md` do workflow tạo tính theo WA với luật cũ. Kết luận của đợt 8 chỉ lấy từ `doc_loc8.py`.
