# Từ điển log của mã DO

Log của một lượt nằm trong `row.json`, trường `stats`. Giờ tính bằng ms từ lúc chương trình bắt đầu, độ dài tính bằng mm.

## Phần đầu

| Trường | Nghĩa |
|---|---|
| `schema` | `measure-1` |
| `slots` | Tên 13 việc của một luồng, theo thứ tự các mảng 13 số bên dưới |
| `peak_mb` | Bộ nhớ nhiều nhất |
| `outcome` | `n` số bộ cuối, `shelf_n` sau xếp dải, `tile_n` sau viên, `best_ms` lúc có bài cuối, `trace` các mốc sẵn có của engine |

## `log`

| Trường | Nghĩa |
|---|---|
| `pieces` | Mỗi loại mảnh một dòng: số lượng, số đỉnh (0 là hình tròn), diện tích, diện tích bao lồi, bề dài nhất, bề hẹp nhất. Không có đường viền. Đây là số đo của đề, nên trong `report/logs.tar.gz` mục này để trống; bản đủ nằm trong các gói `runs-*.enc`. Chạy lại `phan_tich.py` từ bản công khai thì mục 13 thiếu các bảng về mảnh, nên đừng ghi đè `PHAN_TICH.md` |
| `marks` | Tên giai đoạn bắt đầu, giờ, tổng giây CPU của mọi luồng tới lúc đó |
| `tiles` | Mỗi viên một dòng: số bộ `k`, chiều dài, số giây đã tìm, giây cải thiện cuối |
| `period[0]` | Khối cuối: `period_mm`, khối của từng luồng, số bộ mỗi đầu, hai mép đầu, chiều cao tấm, diện tích một bộ |
| `period[1]` | `fit` số bộ vừa tấm, `lengths` chiều dài dải `fit` đến `fit + 3` bộ |
| `jobs` | Mỗi việc tìm kiếm một mục, xem dưới |
| `ends` | Mỗi lần xếp đầu dải: vòng ngắn hay dài, nửa nào, mép lúc đầu, mép tìm được |
| `squeeze` | Mỗi lần nén: chiều dài đầu và cuối, đích, có tới đích không, số bước, và `curve` (giờ, chiều dài, số vòng) |

Các mốc trong `marks`, theo thứ tự: `read` đọc đề, `shelf` xếp dải, `tiles` viên, `period` và `fields` chuẩn bị khối, `cell_search` tìm khối, `ends` hai đầu vòng ngắn, `ends_long` vòng dài, `ends_done` và `certify` dựng và kiểm dải, `period_end`, `squeeze` nén, `squeeze_end`, `search_end`, `write` ghi bài, `exit`.

## Một mục trong `jobs`

| Trường | Nghĩa |
|---|---|
| `kind` | `cell` tìm khối, `end` xếp đầu dải |
| `seed`, `free`, `pieces` | Số ngẫu nhiên, số mảnh được dời, tổng số mảnh |
| `from_ms`, `until_ms` | Lúc bắt đầu và kết thúc |
| `ns` | Số nano giây ở từng việc. Cộng lại bằng cả đời của việc tìm kiếm |
| `prices`, `cut_short` | Số lần tính giá một chỗ đặt, và số lần dừng sớm vì đã thấy không đáng |
| `near`, `hits` | Tổng số mảnh lân cận đã xét, và số mảnh thật sự chồng lấn |
| `looks` | Số lần lập lại danh sách mảnh lân cận |
| `timed`, `parts_ns` | Cứ 1.021 lần tính giá thì đo một lần, tách ba phần: mép tấm, tìm lân cận, tính chồng lấn. Lần nào dừng ngay ở mép tấm thì không ghi được giờ, nên phần mép tấm hơi thấp hơn thật |
| `moves`, `moved` | Số lần dời mảnh, và số lần tìm được chỗ tốt hơn |
| `gain` | Tổng phần đóng góp của bốn bước: thử gần, thử khắp nơi, dò xuống, dò tinh. Chia cho `moved` thì cộng lại bằng 1 |
| `rounds` | Số vòng gỡ chồng lấn |
| `real_checks`, `real_failed` | Số lần kiểm cạnh thật, và số lần phải gỡ lại |
| `tries` | Mỗi lần thử một chiều dài: bắt đầu, kết thúc, chiều dài, chế độ, kết quả, số vòng, số lần dời, chồng lấn còn lại |
| `best` | Mỗi lần có khối ngắn hơn: giờ, chiều dài, cách có được |

Chế độ: 0 mở đầu, 1 rút nhanh 1%, 2 tìm rộng 0,1%, 3 ép tinh. Trong `best`, 9 là lấy khối của luồng khác.
Kết quả: 0 gỡ sạch, 1 hết giờ, 2 luồng khác đã ngắn hơn, 3 bị kẹt.

## Cột chính trong `tung_file.csv`

| Cột | Nghĩa |
|---|---|
| `n`, `goc_n` | Số bộ của DO và của GOC |
| `source` | Bài cuối lấy từ giai đoạn nào |
| `s_…`, `cpu_…` | Giây thực và giây CPU của từng giai đoạn; `s_idle` là giờ trống tới giây 110 |
| `density` | Độ dày của khối, từ 0 đến 1 |
| `lost_holes`, `lost_ends`, `lost_rest` | Ba phần vải mất, mm² |
| `sets_…` | Số bộ mỗi giai đoạn đem lại |
| `if_…` | Thêm bao nhiêu bộ nếu cải thiện phần đó |
| `mm_after_50`, `mm_after_80` | Dải còn dài hơn kết quả cuối bao nhiêu mm nếu dừng tìm khối ở 50%, 80% giờ |
| `mm_mode0` đến `mm_mode3` | Dải ngắn đi nhờ từng chế độ |
| `mm_threads` | Luồng tốt nhất hơn trung bình các luồng bao nhiêu mm, ngay trước lúc chia sẻ |
| `next_over` | Dải thêm một bộ nữa dài hơn tấm bao nhiêu mm |
| `squeeze_…` | Vượt bao nhiêu, ép được bao nhiêu, có được không |
