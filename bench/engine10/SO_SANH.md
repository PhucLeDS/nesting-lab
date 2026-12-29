# So sánh 10 engine: cách tính và luật đọc

Viết ngày 29/12/2026, **trước khi có kết quả**. Có kết quả rồi thì không sửa cách tính hay ngưỡng ở đây. Muốn xem thêm điều gì thì viết mục riêng, ghi rõ "xem thêm sau khi đã có kết quả".

Tệp này đặt ở `bench/engine10/SO_SANH.md`. Script `bench/engine10/phan_tich.py` làm đúng theo nó.

## 1. Chạy gì, để trả lời câu gì

**Câu hỏi:** logic và thuật toán của engine nào tốt hơn, khi mọi engine có cùng tài nguyên và đều được chạy đủ mọi phần của mình. Máy mạnh hay nhiều nhân không được là lợi thế.

| Mục | Giá trị |
|---|---|
| Mã | 10 engine × 2: `<DOI>_GOC` là kết quả chính thức, `<DOI>_DO` chỉ để phân tích |
| Bảng A | 1.000 file train đã đổi sang dạng đề chung kết: một cỡ M, 840 sản phẩm, khổ 1.500 mm. **Xếp hạng theo bảng này** |
| Bảng B | 11 đề gốc của ban tổ chức, 10 đề có 4 cỡ. Báo cáo riêng, không cộng vào Bảng A |
| Tài nguyên | 4 vCPU × 110 giây thật cho mỗi lượt, trần 120 giây, như nhau cho cả 10 engine |
| Số giây báo cho engine | `giay.json`, lúc đầu là 110 cho mọi engine. Chỉnh đúng một lần, sau lượt thử và trước lượt 1.000 file, để phần lớn lượt của mỗi engine xong trong 120 giây ngay lần đầu mà vẫn dùng hết 110 giây. Sau đó không đổi |
| Luồng báo cho engine | Đúng cấu hình đầy đủ của từng engine, chia nhau 4 vCPU. Để mọi phần logic đều được bật, không để thêm sức |
| Chế độ | Tự do 0° và 180°, không nhập giới hạn, một seed |
| So ngang | 20 mã của một file chạy lần lượt trên **cùng một máy**, thứ tự đổi theo file |


### Hai giới hạn, luôn ghi cạnh kết luận

1. **Ở Bảng A mỗi đơn chỉ có một cỡ.** Phần phối cỡ gần như không được thử. Bảng B có thử, nhưng chỉ 11 đề, và là đề công khai nên có thể đã được dùng để chỉnh engine. Đọc Bảng B để tham khảo, không để kết luận mạnh.
2. **Điểm ở đây chỉ đúng với 4 vCPU × 110 giây.** Không so với điểm đo ở đề khác, giờ khác hay máy khác.

### Bảng 0: đủ logic

Đặt trước mọi bảng khác. Mỗi dòng là một phần trong "danh mục phần phải chạy" của một engine: phần đó có chạy ở bao nhiêu phần trăm số lượt `DO`, ở Bảng A và Bảng B. Phần nào bằng 0 phải có lý do, kèm tệp và dòng. Engine nào mất một phần logic vì khung thì kết quả của nó **không được dùng để so**.

## 2. Một lượt được tính thế nào

| Trạng thái | Nghĩa | Tính vào hạng |
|---|---|---|
| `dat` | Có tệp, đúng mọi luật của đề | Có, dùng để tính hiệu suất |
| `khong_hop_le` | Có tệp nhưng sai luật | Không đạt |
| `qua_gio` | Quá 120 giây, chạy lại một lần với 5/6 số giây vẫn quá | Không đạt |
| `hong`, `khong_co_bai` | Engine tự chết, hoặc không ra tệp | Không đạt |
| `loi_khung` | Lỗi của khung hay của máy GitHub | Không tính. Chạy lại cả file, đủ 20 mã, trên máy mới |

- **Không bao giờ chạy lại vì điểm thấp.** Trong một lượt, engine chỉ được chạy lại vì hai lý do dưới đây, và **không bao giờ quá hai lần chạy**, dù lần đầu gặp cả hai. Luôn lấy kết quả của lần sau, kể cả khi nó kém hơn. Bảng 2 có cột đếm.
  1. Vượt trần 120 giây: chạy lại với 5/6 số giây. Luật chung cho cả 10 engine.
  2. `E06` có bài đạt nhưng chỉ một trong hai bộ giải của nó có kết quả: chạy lại với cùng số giây. Lần sau vẫn thiếu thì giữ nguyên trạng thái như mọi engine, vẫn tính vào hạng, và đếm riêng ở phần "Kiểm trước khi đọc".
- **Đường dự phòng chỉ là nhãn.** Bài hợp lệ, đúng giờ thì vẫn là `dat`, dù engine đã lùi về cách giải dự phòng của nó. Nhãn không đổi trạng thái, hạng, 45 cặp hay việc chạy lại. Báo cáo đếm riêng; engine nào khung chưa thấy được thì ghi "chưa theo dõi", không ghi 0.
- Mã thoát khác 0 mà có tệp hợp lệ thì vẫn là `dat`. Ghi mã thoát vào bảng.
- Engine ra nhiều phương án thì chấm phương án nó tự chọn là tốn ít vải nhất.

## 3. Xếp hạng theo đề

Với mỗi engine, dùng mã `GOC`:

- `A` = 840 × diện tích một bộ. `F` = tổng (chiều dài sơ đồ × số lớp). Chiều dài đo từ `x = 0` tới điểm xa nhất.
- **Hiệu suất chung = Σ A ÷ Σ (F × W) × 100**, cộng trên mọi file đạt.

Thứ tự xếp:
1. Ít file không đạt hơn thì xếp trên.
2. Rồi tới hiệu suất chung cao hơn.
3. Hai engine có tổng vải chênh không quá 1 cm thì ai tổng giờ ít hơn xếp trên.

**Bảng 1** (đặt ở đầu báo cáo, liền với Bảng 2):

| Hạng | Engine | File không đạt | Hiệu suất chung | Khoảng 95 % | Tổng vải (m) | Tổng giờ (phút) | % máy đã dùng |
|--:|---|--:|--:|---|--:|--:|--:|

- Khoảng 95 %: bốc lại 1.000 file có trả lại, 10.000 lần, hạt giống 20261229.
- Thêm một dòng cho mỗi engine: phần trăm số lần bốc mà nó giữ đúng hạng này. Dưới 80 % thì viết "hạng chưa chắc".
- Khi số file không đạt khác nhau, hiệu suất chung được tính trên các tập file khác nhau. Vì vậy có thêm cột phụ: hiệu suất chung trên **các file mà cả 10 engine cùng đạt**. Cột này để hiểu, không để xếp hạng.

## 4. Máy có được dùng hết không

**Bảng 2:** mỗi engine một dòng, trung bình trên mọi lượt `GOC`.

| Engine | Luồng báo | % máy đã dùng | Thấp nhất | RAM nhiều nhất (GB) | Tiến trình và luồng nhiều nhất | Giờ thật (giây) | Lượt phải chạy lại | `steal` (%) | Đủ logic |
|---|--:|--:|--:|--:|--:|--:|--:|--:|---|

- % máy = giây CPU của cả cgroup ÷ (giờ thật × 4).
- Từ 90 % là đạt. Dưới mức đó phải có một câu lý do: do khung (đã sửa), hoặc "không dùng hết máy vì thiết kế" kèm tệp và dòng.
- **Độ bền:** xếp hạng lại sau khi bỏ các file có `steal` trung bình trên 2 %, và xếp riêng theo từng loại CPU có từ 100 file. Hạng đổi thì ghi rõ.

## 5. Đối đầu từng cặp, 45 cặp

Mỗi cặp so trên từng file mà cả hai cùng đạt.

- **Thắng, hòa, thua:** tốn ít vải hơn quá 1 cm là thắng. Trong 1 cm là hòa. Một bên không đạt thì bên đó thua; hai bên cùng không đạt thì bỏ file.
- **Chênh trung bình:** hiệu suất của engine này trừ engine kia, tính bằng điểm phần trăm, kèm sai số chuẩn.
- **So 45 cặp cùng lúc thì dễ thấy khác biệt giả.** Vì vậy dùng phép đổi dấu với trị lớn nhất: đổi dấu ngẫu nhiên theo từng file, **cùng một dấu cho cả 45 cặp**, 10.000 lần, mỗi lần giữ |t| lớn nhất. p đã chỉnh = tỷ lệ lần có trị đó lớn hơn hoặc bằng |t| thật.
- p đã chỉnh dưới 0,05: viết "A hơn B". Còn lại: viết "chưa phân biệt được". Không viết "bằng nhau".

**Bảng 3:** ma trận 10 × 10. Nửa trên: chênh trung bình, in đậm nếu đã phân biệt được. Nửa dưới: thắng–hòa–thua.

**Nhiễu của một lượt.** `GOC` và `DO` là hai lượt của cùng một engine, nên độ lệch chuẩn của (`DO` − `GOC`) trên từng file, chia √2, là nhiễu của một lượt. Ghi số này cho mỗi engine. Ở một file riêng lẻ, chênh dưới 3 lần nhiễu thì không nói gì về file đó.

## 6. Mạnh yếu theo loại file

Loại file chỉ tính từ **đầu vào**, trước khi xem kết quả. Cắt mỗi thước đo thành 4 nhóm theo tứ phân vị, mỗi nhóm khoảng 250 file.

| Thước đo | Mốc cắt |
|---|---|
| Số mảnh một bộ | 19, 25, 30 |
| Số loại mảnh | tứ phân vị |
| Diện tích một bộ | tứ phân vị |
| Mảnh lớn nhất chiếm bao nhiêu phần của bộ | 9,8 %; 12,9 %; 16,4 % |
| Độ lõm: diện tích mảnh ÷ diện tích bao lồi | tứ phân vị |
| Độ thon: bề hẹp nhất ÷ bề dài nhất, tính theo diện tích | tứ phân vị |
| Số đỉnh trung bình một mảnh | tứ phân vị |

- Số của một nhóm: trung bình (hiệu suất của engine − hiệu suất trung bình của cả 10 engine ở file đó). Cách này bỏ đi phần khó dễ của file.
- **Chỉ đọc nhóm từ 20 file trở lên.**
- Chỉ viết "mạnh hơn ở loại này" khi tương quan hạng giữa thước đo và số trên còn dưới 0,05 sau khi chỉnh Holm cho cả bảng (7 thước đo × 10 engine = 70 phép thử).
- Không dùng kết quả từng file của nhóm `new` trong lab để chỉnh mã của engine nào.

**Bảng 4:** mỗi engine một dòng: hai loại mạnh nhất, hai loại yếu nhất, kèm số và số file.

## 7. Mỗi file lấy engine tốt nhất

- **Trần khi gộp:** ở mỗi file lấy bài ít vải nhất trong 10 bài `GOC`, rồi tính hiệu suất chung. So với engine đứng đầu.
- **Ai đóng góp:** bỏ lần lượt từng engine, xem trần giảm bao nhiêu.
- Số lần mỗi engine là tốt nhất, và tốt nhất một mình (hơn người thứ hai quá 1 cm).
- **Cảnh báo:** lấy tốt nhất trong 10 bài thì luôn được lợi nhờ may rủi. Vì vậy tính thêm một số để đối chiếu: lấy tốt nhất trong `GOC` và `DO` của **cùng** engine đứng đầu. Phần hơn nhờ "khác engine" là chênh giữa hai số, không phải cả con số.

## 7B. Hạng có đổi khi tài nguyên đổi không

Ý ban đầu: thuật toán tốt hơn thì ít hay nhiều tài nguyên cũng tốt hơn. Điều này **thường đúng nhưng không chắc**: có thuật toán nhanh lúc đầu rồi đứng, có thuật toán chậm mà về sau vượt. Vì vậy đo thẳng, hai cách.

**Cách 1, có sẵn trong mọi lượt:** Bảng 7 (đường hội tụ). Xếp hạng lại ở giây 30, 60, 90, 110. Chỉ gồm engine có số giữa chừng.

**Cách 2, `plan_engine10_muc`:** 100 file, 10 mã `GOC`, ba mức 55, 110, 220 giây. Đây là chạy thật ở từng mức, nên engine chia giờ đúng theo mức đó.

| Thấy gì | Viết thế nào |
|---|---|
| Hạng giữ nguyên ở cả ba mức | "Hơn nhờ thuật toán, không phụ thuộc mức tài nguyên trong khoảng đã đo" |
| Hai engine đổi chỗ, và chênh ở cả hai mức đều phân biệt được | "Tùy tài nguyên: A hơn khi ít giờ, B hơn khi nhiều giờ" |
| Đổi chỗ nhưng chênh chưa phân biệt được | "Hai engine này ngang nhau trong mức đo được" |

- So từng cặp như mục 5, riêng ở mỗi mức. 100 file nên chỉ thấy được chênh lớn hơn ở Bảng A.
- Ghi thêm: từ 55 lên 220 giây, mỗi engine được thêm bao nhiêu điểm. Được thêm ít nghĩa là đã gần hết sức của cách tìm đó.

## 8. Giờ và phần đem lại của từng giai đoạn

Dùng mã `DO`. Tên giai đoạn chung: `read`, `plan`, `nest`, `polish`, `certify`, `write`, `idle`.

**Bảng 5, sổ giờ:** mỗi engine một dòng, mỗi giai đoạn hai số: giây thật và giây CPU.
- Các giai đoạn cộng lại phải bằng giờ của cả lượt, lệch dưới 0,1 giây. Không khép thì bỏ mọi kết luận về giờ của engine đó, tìm lỗi trước.
- Giây CPU của các giai đoạn cộng lại phải bằng giây CPU của cgroup, lệch dưới 3 %.
- Giai đoạn chạy chồng nhau (vừa chọn kế hoạch vừa giác) thì giờ thật tính theo việc của luồng điều phối; giây CPU tính theo từng tiến trình.

**Bảng 6, phần đem lại:** kế hoạch tốt nhất ngắn đi bao nhiêu mét, do giai đoạn nào.
- Cộng mọi lần cải tiến trong `plans[]` theo trường `from`. Tổng phải bằng (kế hoạch đầu tiên − kế hoạch cuối).
- Đổi ra điểm hiệu suất chung để so ngang.
- **Mỗi giây được bao nhiêu** = phần đem lại ÷ giây CPU.
- **20 % giờ cuối đem lại bao nhiêu:** từ 0,10 điểm trở lên là còn thiếu giờ; 0,03 tới dưới 0,10 là gần bão hòa; dưới 0,03 là đã bão hòa.

**Bảng 7, đường hội tụ:** hiệu suất chung nếu dừng ở giây 10, 20, …, 110. Engine chỉ công bố kế hoạch ở cuối thì ghi "không có số giữa chừng", không nối đường.

**Bảng 8, trong lõi:** với engine có việc khớp, tỷ lệ giờ của 13 việc. **Chỉ đặt cạnh nhau những ô không có dấu sao.** Dấu sao là việc chỉ gần khớp (`KHOP` trong `phan_tich.py`). Engine không có việc đó thì để trống. Lõi dựng sẵn của `E08` không có số.

## 9. Vải mất ở đâu

Một script cho cả 10 engine, chỉ đọc bài cuối và đề. Không dùng số nào do engine tự báo.

Với mỗi sơ đồ `m`: dài `L`, `s` bộ, `n` lớp. Vải cho một bộ: `f = L ÷ s`. Gọi `m*` là sơ đồ có `f` nhỏ nhất trong bài, tức sơ đồ chính.

| Phần mất | Công thức | Nghĩa |
|---|---|---|
| Sơ đồ phụ | `W × Σ n × (L − s × f*)` | Mất thêm vì phải dùng sơ đồ kém hơn để cắt cho đủ 840 |
| Hai đầu | `840 ÷ s* × E(m*)` | Vải trống ở đầu trái và đầu phải của sơ đồ chính |
| Khe hở | phần còn lại | Kẽ giữa các mảnh trong sơ đồ chính |

- `E(m)` là vải trống ở hai đầu: tại mỗi độ cao `y`, lấy khoảng từ `x = 0` tới mảnh đầu tiên, cộng khoảng từ mảnh cuối cùng tới `x = L`. Lấy mẫu mỗi 1 mm theo khổ vải. Hàng nào không có mảnh thì tính vào khe hở.
- Ba phần cộng lại đúng bằng `F × W − A`. Khép sẵn theo cách tính, nên phải thử script trên bài làm tay có đáp số biết trước.

**Bảng 9:** mỗi engine một dòng: ba phần mất, tính bằng điểm hiệu suất; số bộ giữa của sơ đồ chính; chiều dài giữa của sơ đồ chính; số sơ đồ khác nhau trong bài.

Cần bảng này vì các engine tự đặt trần khác nhau: `E03` 12 bộ và bàn 12 m, `E01` bàn 10 m, `E07` bàn 8 m và chừng 8 bộ. Trần thấp thì phần "hai đầu" lớn hơn.

## 10. Mốc đo có làm đổi engine không

Trên từng file, tính hiệu suất `DO` − `GOC`, lấy trung bình và sai số chuẩn.

- |trung bình| dưới 3 lần sai số chuẩn: đạt.
- Từ 3 lần trở lên: **không đạt**. Phải tìm lý do. Trong lúc chưa rõ, chỉ dùng `DO` của engine đó để xem tỷ lệ, không dùng để nói về hiệu suất.
- `E01` dựng bằng PGO nên hai chương trình khác nhau sẵn. Lệch thì dựng lại cả hai trước khi nghi mốc.
- So thêm % máy của `DO` và `GOC`. Chênh quá 2 điểm phần trăm thì mốc đo quá nặng.

**Bảng 10:** mỗi engine một dòng: chênh, sai số chuẩn, tỷ số, chênh % máy, đạt hay không, và điều kiểm 4 có làm được không.

## 11. Tách đo được và suy đoán

Mỗi câu kết luận trong báo cáo mang một trong hai nhãn:

- **[ĐO ĐƯỢC]**: có số trong bảng, ghi số bảng.
- **[SUY ĐOÁN]**: lý do, giải thích "vì sao", mọi câu "nếu… thì". Ghi thêm cách thử để biết đúng hay sai.

### Suy đoán viết trước, để sau đối chiếu

Rút từ việc đọc mã, chưa có số nào.

| # | Suy đoán | Dựa vào | Đúng nếu |
|--:|---|---|---|
| 1 | Engine báo nhiều luồng có nhiều hướng tìm hơn nhưng mỗi hướng nông hơn, nên còn lên điểm nhiều khi thêm giờ | Mỗi luồng được 1/2 tới 1/8 nhân | Mục 7B: phần thêm từ 55 lên 220 giây lớn hơn nhóm 4 luồng |
| 2 | `E08` có lượt dùng dưới 90 % máy | Hàm `converged()` cho dừng sớm | Bảng 2 và mốc `early_stop` |
| 3 | `E07` và `E03` mất nhiều hơn ở "hai đầu" với file có bộ nhỏ | Trần số bộ một sơ đồ | Bảng 9, theo nhóm diện tích một bộ |
| 4 | `E04` là engine có nhiều lượt phải chạy lại nhất | Chạy thêm khi thiếu 3 phương án | Bảng 2, cột lượt phải chạy lại |
| 5 | Trần khi gộp hơn engine đứng đầu nhiều hơn mức may rủi | 10 engine dùng cách tìm khác nhau | Mục 7 |

## 12. Điều không được kết luận

- "Đổi bước X của engine này sang cách của engine kia sẽ tốt hơn." Muốn biết thì phải chạy thử.
- "Engine này mạnh hơn ở đơn nhiều cỡ", nếu chỉ dựa vào Bảng A. Bảng B có 11 đề, chỉ đủ để gợi ý.
- "Engine này mạnh hơn trên máy nhiều nhân", nếu mức đó nằm ngoài khoảng đã đo ở mục 7B.
- Mạnh yếu từ nhóm dưới 20 file, hay từ một file riêng lẻ.
- Tỷ lệ giờ của một việc lớn nghĩa là việc đó đáng sửa. Đó mới là suy đoán.
- Không chép ý tưởng hay mã từ engine này sang engine khác.

## 13. Khung báo cáo cuối

Câu ngắn, theo thứ tự:

1. Trả lời thẳng: ai đứng đầu, hơn người thứ hai bao nhiêu, có chắc không. Hai giới hạn ở mục 1.
2. Bảng 0, rồi Bảng 1 và Bảng 2 cạnh nhau. Bảng B ngay sau đó.
3. Bảng 3 và ba câu đáng nói nhất.
4. Mỗi engine năm dòng: mạnh ở đâu, yếu ở đâu, giờ đi đâu, vải mất ở đâu, có gì bất thường.
5. Hạng có đổi theo tài nguyên không (mục 7B). Bảng 4 tới Bảng 10.
6. Từng engine so với engine đứng đầu: thua ở loại file nào, mất vải ở phần nào.
7. Đối chiếu bảng suy đoán viết trước: đúng, sai, chưa biết.
8. Những gì chưa kiểm được, và các vướng mắc còn mở.
