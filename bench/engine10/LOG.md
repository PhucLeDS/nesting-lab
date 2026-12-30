# Log của mã `DO`: nghĩa từng trường

Chỉ mã `<DOI>_DO` ghi log. Mốc đo chỉ đọc đồng hồ, đọc số có sẵn của engine và cộng bộ đếm riêng; không có gì trong engine đọc lại log.

- Mỗi tiến trình một tệp `<ten>-<pid>.jsonl` trong thư mục `moc/` của lượt. Mỗi dòng một JSON, ghi xong là đẩy ngay xuống hệ điều hành.
- `t`, `t0`, `t1`: mili giây từ lúc khung bấm giờ cho lượt đó (`MOC_T0`). Mọi tiến trình dùng chung một gốc giờ. Giây thì có đuôi `_s`.
- Chiều dài là mm. `vai_mm` là tổng (chiều dài sơ đồ × số lớp).
- Log **không có** tọa độ, kích thước hay diện tích của mảnh. Log vẫn có chiều dài sơ đồ nên nằm trong gói đã khóa.
- Thư viện ghi: `moc/moc.rs`, `moc/moc.hpp`, `moc/moc_do.py`. Người đọc: `doc_moc.py`.

## 1. Dòng chung cho mọi engine

| `k` | Trường | Nghĩa |
|---|---|---|
| `dau` | `t`, `ten`, `pid`, `cha` | Dòng đầu của mỗi tệp. `cha` (tiến trình cha) chỉ có ở Python |
| `mark` | `t`, `ten`, `giai_doan`, `cpu`, `rieng` | Bắt đầu một giai đoạn. `giai_doan`: `read`, `plan`, `nest`, `polish`, `certify`, `write`, `idle`. `cpu`: giây CPU của tiến trình này và các con đã xong. `rieng`: chỉ của tiến trình này, chỉ có ở Python |
| `nest` | `t0`, `t1`, `ai`, `bo`, `phoi`, `xin_s`, `kieu`, `dai0`, `dai1`, `luong` | Một lần giác một sơ đồ. `ai`: lõi nào. `bo`: số bộ. `phoi`: số bộ theo từng cỡ. `xin_s`: số giây được giao. `kieu`: xem dưới. `dai0`, `dai1`: dài trước và sau, để trống nếu chưa có hay không ra bài |
| `plan` | `t`, `from`, `vai_mm`, `hieu_suat`, `ke_hoach` | Có kế hoạch cắt tốt hơn. `ke_hoach`: danh sách [số bộ, số lớp]. `from`: phần nào đem lại |
| `so_do` | `t`, `ai`, `id`, `bo`, `dai`, `cu` | Có bài ngắn hơn cho sơ đồ `id`. `cu`: chiều dài cũ |
| `slots` | `luong`, `t0`, `t1`, `ns` | Giờ của một luồng trong lõi. `ns`: nano giây ở từng việc, khóa là `<lõi>.<việc>` |
| `count` | `ai`, `luong`, `t`, `prices`, `gia`, `gain`, các bộ đếm | Bộ đếm của một luồng trong một lõi |
| `try` | `t0`, `t1`, `ai`, `kieu`, `dai`, `duoc`, `rounds`, `moves`, `con_chong` | Một lần thử ép về chiều dài `dai`. `duoc`: gỡ hết chồng. `con_chong`: chồng còn lại, theo thước riêng của lõi, không so ngang |
| `route` | `ten`, `gia_tri` | Bằng chứng đường chạy thật. Rust và C++ ghi chữ (`"true"`), Python ghi `true`; `doc_moc.py` coi như nhau |
| `viec` | `t0`, `t1`, `ten`, … | Một hàm được đo, ở Python |
| `loi_moc` | `ten`, `loi` | Mốc hỏng. Engine vẫn chạy như không có mốc. Có dòng này thì phải xem |

Mọi dòng có `t0`, `t1` ở Python: `luong` là số luồng của hệ điều hành; `loi` là tên lỗi nếu hàm thoát bằng lỗi.

**`trong`**: chỉ trong lúc hàm này chạy thì luồng điều phối ở giai đoạn đó, xong thì về giai đoạn cũ. Dòng có `trong` có thêm `cpu`: giây CPU của luồng đã gọi hàm.

**Trường hay gặp ở lõi:** `xin_luong`, `luong_xin` số luồng được giao; `seed` hạt giống; `manh` số mảnh; `avx2` lõi dựng có AVX2; `tiep` bắt đầu từ bài cũ; `tu` có từ đâu; `co` có ra kết quả.

**`kieu` của `nest`**: `moi` giác từ đầu; `tiep` ép tiếp bài cũ; `ghep` bắt đầu bằng cách nối hai bài; `doi co` lấy khuôn của phối cỡ khác; `doi` xếp theo đôi quay 180°. Kiểu riêng ghi ở mục 3.

### Cách đọc `slots`, `count`, `try`

- `slots` và `count` là **số cộng dồn từ đầu luồng**, ghi lại sau chừng 0,8 giây. Lấy dòng cuối của mỗi luồng; cộng mọi dòng là sai.
- Mỗi luồng luôn ở đúng một việc, nên tổng `ns` bằng `t1 − t0`, lệch không quá 0,1 %.
- Giờ trong `slots` là **giờ đồng hồ**, không phải giờ CPU. 16 hay 32 luồng chia nhau 4 vCPU thì tổng lớn hơn giây CPU. Chỉ đọc **tỷ lệ**.
- Lõi bị giết đột ngột thì mất phần từ lần ghi cuối: tới 0,8 giây; `E09`, ba lõi của `E06` chừng 0,4 giây; lõi `place` của `E04` chừng 0,16 giây.
- `try`: quá mức thì gộp, không ghi riêng. Mức là 20.000 dòng một tiến trình; các lõi sống ngắn (`E01`, `E04`, `E02`, `E09`, `E06`) là 300. Phần gộp nằm ở `thu_gop` (số lần) và `thu_gop_ms`.

### 13 việc chung và việc riêng

| Việc | Nghĩa |
|---|---|
| `setup` | Đọc bài, dựng bảng, dựng thế đầu |
| `measure_all` | Tính lại mọi chỗ chồng |
| `round` | Việc chung của một vòng gỡ chồng |
| `order` | Chọn và xếp thứ tự mảnh sẽ dời |
| `near`, `anywhere` | Thử chỗ quanh mảnh, thử chỗ khắp sơ đồ |
| `coarse`, `fine` | Dò xuống bước lớn, dò tinh |
| `place` | Đặt mảnh vào chỗ mới, cập nhật chồng |
| `reweigh` | Tăng trọng số chỗ còn chồng |
| `real_edges` | Kiểm hay ép trên cạnh thật |
| `restore` | Lấy lại bài cũ, chép bài |
| `plan` | Trong lõi: giữa hai lần thử, chọn chiều dài mới. **Khác** `plan` ở phía điều phối (chọn kế hoạch cắt); không cộng chung |
| `cho` | Ngoài mọi đoạn được đo, hoặc chờ. Báo cáo bỏ ra khi tính tỷ lệ |

Việc riêng: `lp` quy hoạch tuyến tính; `nfp` dựng vùng cấm; `sync` chia sẻ bài và chờ giữa các luồng; `pairs` cặp mảnh cài nhau; `disrupt` phá thế kẹt; `push` đẩy mọi mảnh cùng lúc; `gravity` dồn về một phía; `slide` trượt mảnh; `fuse` trộn hai thế hỏng; `symmetry` giữ hay trả lại đối xứng; `smooth`, `patch`, `polish` làm mềm, tháo một ô xếp lại, đánh bóng; `whole` ép cả sơ đồ; `qp` quy hoạch bậc hai; `anneal` luyện kim; `segment` ép từng đoạn; `rows` xếp theo hàng; `build` dựng bài; `other` ghi ở mục 3.

### Bộ đếm

| Tên | Nghĩa |
|---|---|
| `prices`, `gia` | Số lần tính giá một chỗ đặt; `gia` chia theo việc đang làm |
| `cut_short` | Lần tính giá dừng sớm vì đã thấy không đáng |
| `moves`, `moved` | Lần dời mảnh, và lần tìm được chỗ tốt hơn |
| `gain` | Bốn số: phần đóng góp của `near`, `anywhere`, `coarse`, `fine`. Chia cho `moved` thì cộng lại bằng 1 |
| `rounds` | Vòng gỡ chồng |
| `real_checks`, `real_failed` | Lần kiểm cạnh thật, và lần không qua |
| `pairs_built`, `lines` | Vùng cấm đã dựng; lần quét trên lưới |
| `qp`, `qp_ok` | Lần giải bậc hai, và lần được nhận |
| `whole`, `swaps`, `lns`, `shrinks`, `cleared` | Lần ép cả sơ đồ; đổi chỗ hai mảnh lớn; bốc cụm xếp lại; rút ngắn; lần tìm chỗ dừng sớm vì đã hết chồng |

Dòng `mau` (chỉ lõi Rust): cứ 1.021 lần tính giá thì bấm giờ một lần; `lan` số lần đã bấm, `ns` ba phần của phép tính.

## 2. Báo cáo dùng log thế nào

**Sổ giờ.** Tiến trình điều phối là tiến trình có mốc `read`.

- **Giờ thật:** mỗi khoảng giữa hai mốc thuộc giai đoạn của mốc trước. Trước mốc đầu là `read`; sau mốc cuối là giai đoạn của mốc cuối, tới hết lượt. Dòng có `trong` đè lên; lồng nhau thì hàm mở sau thắng. Mốc `nest2` của `E03` và `giac90` của `E07` được chia nhỏ theo mốc của tiến trình `nest2-…` và `py-fresh-…`.
- **Giây CPU, theo từng tiến trình:** khung đo cả cgroup mỗi giây. Hàm có `trong` lấy `cpu` của nó. Phần còn lại của tiến trình điều phối (`rieng`) tính cho mốc nó đang ở. Phần của các tiến trình khác tính cho mốc của những tiến trình đang sống lúc đó, chia đều; không có mốc thì là `nest`.
- `5NPC` và `E08` giác ngay trong tiến trình điều phối, không tách được CPU của từng luồng. Ở đó lúc có dòng `nest` đang mở thì CPU tính cho `nest`, kể cả phần nhỏ luồng điều phối dùng để chọn kế hoạch.
- Giờ thật cộng lại bằng giờ của lượt là do cách tính, không phải bằng chứng. Các kiểm có nghĩa: có log điều phối; mốc cuối là `exit` hay `write`; mốc không lùi, không nằm ngoài lượt; không có giai đoạn lạ; tiến trình điều phối không khai nhiều CPU hơn cả engine quá 3 %; tổng `ns` khớp giờ từng luồng. Sai một điều thì lượt đó "không khép".

**Đường hội tụ.** Lấy các dòng `plan` là kế hoạch thật (`that` không phải `false`). Ở đơn một cỡ, tám engine công bố ít kế hoạch giữa chừng, nên ghép thêm: từ các sơ đồ đã có tới lúc đó, tìm cách cắt đủ 840 bộ tốn ít vải nhất.

| Engine | Ghép từ |
|---|---|
| `E01`, `E04`, `E07`, `E02`, `E09` | `so_do` |
| `E03` | `best` của `nest2` |
| `E06` | `so_do` của `rust` |
| `E05` | `so_do`, theo các kế hoạch ứng viên ở `ung_vien` |
| `E08`, `5NPC` | Không ghép, chỉ dùng `plan` |

Đây là "đã có trong tay", engine có thể chưa chọn tới. Các bài này cũng chưa qua kiểm cuối của engine. Số được chặn để không bao giờ tốt hơn bài cuối.

**Phần đem lại** của một lần cải tiến thuộc giai đoạn mà luồng điều phối đang ở lúc đó, không tính `trong`.

**Danh mục phần phải chạy** (Bảng 0): `cac_phan` trong `doc_moc.py`. Một dòng gồm nhiều phần thì lấy phần ít nhất. Lõi cũ của `E06` có ba phần khác hẳn nhau nên tách thành ba dòng.

## 3. Riêng từng engine

Mốc ghi dạng `ten`(giai đoạn).

### `E01`

- **Mốc điều phối:** `read`(read), `search`(nest), `short`(nest), `short_end`(plan), `focus`(nest), `focus_end`(plan), `long`(plan), `long_end`(plan), `press`(nest), `last_plan`(plan), `search_end`(certify), `certify`(certify), `write`(write), `exit`(idle).
- **Mốc trong lõi `so_do`:** `built`(nest), `windows`(nest), `windows_end`(nest), `write`(nest).
- `nest`: `ai` là `so_do` hoặc `nester`; `xin_luong`, `xoay`, `co` (cờ thêm), `loi`.
- `turn`: một lượt của một sơ đồ (`cach`, `luot` lượt thứ mấy). `batch`: một mẻ xếp mới (`so`). `press_kind`: `loai` là `ngan` hay `dai`. `breed`: nhân giống, từ phối cỡ `tu` sang `sang`. `learn`: học kiểu hợp (`so_do`, `hai_kieu` số sơ đồ thử cả hai kiểu, `xin_s`). `lean`: kết quả học (`diem`, `cap` số cặp).
- `pick`: `chon_cuoi`, `chon_so_do`, `chon_mo_hinh`, `chon_cot`, `chon_lai`; `so_cot` số cột của bài toán chọn. Lượt giác chen chạy ở luồng riêng nên `chon_so_do` ở đó không có `trong`.
- `built`, `windows` (ép từng đoạn: `luot`, `duoc`, `trung`, `rut` mm), `stage` (`anneal`, `shrink`, `compress`).
- `anneal`: `phep` = sáu phép xáo, mỗi phép [thử, nhận, kỷ lục, giây]; `xao`, `go`, `qp_duoc`, `qp_hong` là giây của từng phần, theo sổ có sẵn của lõi.
- `try`: `co`, `khung` ở `so_do`; `co`, `nen` ở `nester`.
- Ở `so_do`: `other` = phần của luồng con không thuộc việc nào được đo riêng.
- Ở `nester`: `other` = dời mảnh, không tách được từng bước; `fine` = bắt dính; `round` = gom và xáo.
- `route`: `ml` có mô hình; `nester` có AVX2 và FMA3; `crashed` một phần của engine văng lỗi.
- Bảng 0, dòng "dựng theo hàng và theo khối, học kiểu hợp": đơn 4 cỡ có ít nhất 34 sơ đồ ngắn, mỗi sơ đồ thường được dưới 4 giây, nên engine không so hai kiểu dựng (`chung_ket/app/plan.py:306`, `PROBE`). Bằng 0 ở Bảng B là theo mã của engine.
- `plan` từ `search`, `certify`.

### `E02`

- **Mốc điều phối:** `read`(read), `search`(nest), `phase_1`(nest), `phase_2`(nest), `phase_3`(nest), `search_end`(plan), `plan`(plan), `check`(certify), `certify`(certify), `exit`(idle).
- **Mốc trong lõi `finals-nest`:** `setup`(nest), `built`(nest), `done`(nest).
- `queue`: hàng đợi lúc đầu (`so` việc, `base_s` giây cơ bản mỗi việc, `phoi_co` số phối cỡ). `task`: một việc vừa giao (`ho_so` tên bộ tham số, `dang_chay` số việc đang chạy). `nest`: `ai` = `finals-nest`, có `seed`, `tho` dài trước khi nén, `lp_mm` số mm nén rút được, `chong` chỗ chồng sâu nhất, `giay` lõi tự báo.
- `viec`: `price`, `milp`. `options`: các phương án cuối (`cac`), `dat` có hợp lệ không.
- `run`: `simd` dựng có đường nhanh, `bang` có bảng vùng cấm. `built`: `sym` thế đầu đối xứng, `tiep`. `start`. `lp`: `tu` là `sparrow` hoặc `start`.
- `try`: `explore`, `compress`.
- `route`: `slots` phải là 4; `flat` đi đường nhanh hay đường thường; `shelf` (phía điều phối), `core_shelf` (trong lõi) thay bằng sơ đồ xếp kệ, giá trị là lý do. Có một dòng thì lượt đó tính là sai đường chạy.
- **`flat` = false không phải lúc nào cũng là lỗi.** Việc ngắn hơn ngưỡng của engine thì lõi không dựng bảng và đi đường thường. Chỉ là lỗi khi `simd` = false, khi có bảng mà chỉ đi đường thường, hay khi cả lượt không có lần nào đi đường nhanh.
- `plan` từ `live`, `final`.

### `E03`

- **Mốc điều phối:** `read`(read), `read_end`(plan), `nest_open`(nest), `nest2`(nest), `nest2_end`(plan), `try_mixes`(nest), `polish`(polish), `settle`(polish), `certify`(certify), `write`(write), `exit`(idle).
- **Mốc trong `nest2`:** `plan`(plan), `hold`(nest), `blocks`(plan), `main`(nest), `join`(nest).
- `nest`: `ai` là `nest` (`cong`: số việc đã làm theo cách đếm của engine) hoặc `nest2` (`id`, `lop` số lớp, `kieu` có thêm `khoi` = đo khối; `patch_tries`, `patch_ok`: lần vá cải tiến từ luồng khác, lấy từ bộ đếm có sẵn).
- `plan_call`: gọi hàm lập kế hoạch, `so` số kế hoạch. `choice`: kế hoạch `nest2` chọn (`chon`, `gia_m`, `gia_dau_m`, `ke_hoach` số kế hoạch, `khoi` số khối, `lan_do`). `best`: có sơ đồ ngắn hơn. `settle`: kiểm lại bằng `nest`, `nhan` có nhận không.
- `try`: `moi`, `co` co dải, `tu be` bốc lại từ bể.
- `plan` từ `search`, `certify`.

### `E04`

- **Mốc điều phối:** `read`(read), `planned`(plan), `search`(plan), `queue`(plan), `tries`(nest), `tries_end`(plan), `press`(nest), `press_end`(plan), `seams`(nest), `seams_end`(plan), `press_more`(nest), `certify`(certify), `search_end`(certify), `extra`(nest), `extra_end`(certify), `exit`(idle).
- **Mốc trong lõi:** `place` có `first`(nest), `first_end`(nest); `nest` có `setup`(nest), `skeleton`(nest), `race`(nest), `race_end`(idle).
- `budget`: chia giờ (`giay_100_manh`, `doi` người một đội, `so_doi`, `tien_trinh`, `hang`, `so_cot`, `noi` giây thứ mấy, tính từ lúc lập kế hoạch, thì hết chặng thử sơ đồ mới).
- `nest`: `ai` = `race` là cả một đội giác một sơ đồ; `lan`, `luc_s` lúc có bài tốt nhất. `run`: một tiến trình `place` hay `nest` trong đội (`tho`, `so_dau`, `duoc` số bài có ích, `hong` số bài hỏng).
- `refused`: bài lõi đưa ra mà kiểm không qua. `check`: tổng số lần kiểm, ms, số lần hỏng của một sơ đồ. `pick`: `milp`.
- `best`: có bài ngắn hơn, `tu` là việc đang làm. `target`: chiều dài nhắm tới (`dai`, `cat` tỷ lệ rút so với bài tốt nhất).
- `try`: `press`, `patch`, `polish`, `large`, `all`. Không có `duoc` nghĩa là không được.
- `route`: `own` đi đường chính; `fallback` có một sơ đồ mà sau 45 % giờ của nó, cả `place` lẫn `nest` chưa ra bài nào, nên engine nhờ bộ giải ở `baseline/`. Mỗi dòng là một lần như vậy. Đây là dấu hiệu quá nhiều tiến trình chia nhau 4 vCPU.
- `plan` từ `kept`, `certify`.

### `E05`

- **Mốc:** `read`(read), `read_end`(plan), `search`(plan), `tables`(plan), `measure`(nest), `plan`(plan), `race`(nest), `race_end`(certify), `certify`(certify), `search_end`(certify), `write`(write), `exit`(idle).
- `nest`: `ai` là `nest` (tìm) hoặc `nen` (nén cuối); `kieu` có thêm `thu` = giác thử để đo mã hàng, `nen`.
- `fabric_model`: mô hình chiều dài theo số bộ (`he_so`, `hai_dau_mm`, `bo` khoảng số bộ). `de_xuat`: số kế hoạch CP-SAT đề xuất. `ung_vien`: các kế hoạch vào đua, mỗi sơ đồ là [số hiệu, số bộ, số lớp, số cỡ]. `phuong_an`: các phương án cuối, `hop_le`.
- `race`: `vong`, `ke_hoach` = [số hiệu, mét vải] sau mỗi vòng đua. `tables`: số bảng vùng cấm (`bang`), bộ nhớ (`mb`). `bat_dau`: `luong` lõi dùng. `dem_san`: bộ đếm có sẵn của lõi: `evals` lần tính giá; `push_ok`, `gravity_ok`, `skeleton_ok` lần thành công của từng cách; `khong_dat_hinh_that` bài bị cạnh thật loại.
- `try`: `explore`, `khung` ở `nest`; `push`, `gls`, `pha manh` ở `nen`.
- `route`: `skeleton` (`co bai`, hoặc đảo và luồng nào chạy "khung trước, lấp sau"); `compress_role` (`thuong`, `pha manh`); `islands` (mấy đảo, chặng mấy trên mấy).
- `plan` từ `certify`.

### `E06`

- **Mốc điều phối:** `read`(read), `setup`(plan), `race`(nest), `race_end`(certify), `write`(write), `exit`(idle).
- **Mốc của hai bộ giải:** `b911`(nest), `b911_end`(idle), `workers`(nest); `rust`(nest), `rust_plan`(plan), `rust_end`(idle).
- **Mốc trong lõi:** `setup`(nest), `ready`(nest), `search`(nest), `done`(nest); lõi cũ: `rows`(nest), `fill`(nest), `fill_end`(nest), `grow`(nest), `grow_end`(nest), `again`(nest), `hard_stop`(nest).
- `solver`: bộ giải nào nhận vCPU nào (`vcpu`). `winner`: ai thắng, đã kiểm những ai (`checked`), lỗi (`errors`). `stats`: bộ đếm có sẵn.
- `nest`: `ai` là `b911` (có `dai_lp`), `nfp`, `rust` (`lan` làn, `lan_thu` lần thử thứ mấy, `mat_do` mật độ nhắm tới, `dich` chiều dài giao cho lõi, không phải bài cũ; `rc` mã thoát, `xong_luc` lúc lõi thoát, `n` số bộ xếp được). `build`: dựng một bài. `lane`: cả đời một làn (`lam`: `nfp`, `nen`, `dung`). `viec`: `check`, `price`, `milp`.
- `lp`: `ai` = `b911` (`ep_mm`, `doi_cho_mm`, `dem`) hoặc `old`. `so_do` của `b911` chưa qua kiểm đủ nên không dùng để ghép kế hoạch.
- `run`; ở lõi cũ có `manh_mot_bo`, và `tran` số bộ nhiều nhất tính theo diện tích. `tables`: số bảng (`bang`), mili giây (`ms`). `start`. `best` (`cach` cách có được). `fuse` (`co` trộn được, `hon` bản trộn ít chồng hơn cả hai thế cũ).
- `stage`: một chặng của `strip`. Lúc xong từng bước: `luc_explore`, `luc_compress`, `luc_lp`, `luc_xong`. `buoc_co` mỗi lần rút bao nhiêu; `dai_truoc_lp`; `dai_tho` dài theo lõi trước khi làm chặt.
- `try`: `explore`, `compress` ở `strip` và `nfp`; `rows`, `strip` ở `old`.
- Bảng 0, dòng "trộn hai thế hỏng": chỉ chạy khi lõi kẹt hai lần ở cùng một chiều dài trong một lần chạy (`old/solver/src/engine.rs:3185`). Ở 4 vCPU mỗi lần chạy hiếm khi kẹt, nên có thể bằng 0.
- `plan` từ `b911`, `rustification` (đã qua kiểm), `rust` (đang chạy). `route`: `solvers`.

### `E07`

- **Mốc điều phối:** `read`(read), `asked`(plan), `quick`(nest), `quick_end`(plan), `giac90`(nest), `giac90_end`(write), `exit`(idle).
- **Mốc của `py-fresh`:** `start`(read), `tables`(nest), `tables_end`(plan), `fresh`(nest), `fresh_end`(plan), `move`(plan), `move_nest`(nest), `warm`(plan), `warm_nest`(nest), `certify`(certify), `write`(write), `exit`(idle).
- **Mốc trong lõi:** `bin1` có `setup`(nest), `built`(nest), `shrink`(nest), `compress`(nest), `exit`(nest); `bin6` có `setup`(nest), `search`(nest).
- `nest`: `ten` = `xep`, `ai` = `giac90`, `nhiet` nhiệt đầu và cuối, `seed`. `buoc`: trong một lần đó `bin1` và `bin6` mất mấy giây (`bin1_s`, `bin6_s`), `ra` dòng tóm tắt lõi in ra, `ma` mã thoát. `go_them`: phải chạy thêm để gỡ chồng.
- `hope`: chọn việc cho `move` hay `warm` (`doan` số ý tưởng, `chon`, `ghep`). `dropped`: số sơ đồ bị bỏ ở lần kiểm chặt.
- `prepare`: dựng bảng. `run`, `best`, `force` (`luc` lực kéo cho sơ đồ ngắn lại, đổi từng nấc; `phan` lúc đó đã qua mấy phần giờ).
- `kinds`: bảy kiểu xáo, mỗi kiểu [thử, qua cửa đầu, nhận, kỷ lục]; `qua2`, `qua3` qua cửa hai và ba; `tries`, `takes` tổng số; `bot` tổng mm bớt được; `quanh` số mảnh lân cận đã xét.
- `try`: `co` ở `bin1`.
- `viec`: `write`. `route`: `fallback` = `giac90` hỏng, dùng kế hoạch nhanh.
- `plan` từ `quick`, `giac90`; `nhanh` = true là bài cuối vẫn là kế hoạch nhanh.

### `E08`

- **Mốc:** `read`(read), `read_end`(plan), `plan_setup`(plan), `search`(plan), `first_plan`(nest), `last_plan`(plan), `search_end`(certify), `certify`(certify), `polish`(polish), `polish_end`(certify), `write`(write), `exit`(idle).
- Lõi dựng sẵn nên **không có** `slots`, `count`, `try`. Chỉ đo từ bên ngoài.
- `nest`: `ten` = `giac`, `ai` = `sparrow`, `bien_the` (`free`, `bundle`, `one`), `loi_giay` số giây lõi tự báo. `core`: một lần gọi thẳng vào lõi. `tiep`: chọn ép tiếp, `da_giac` số lần sơ đồ này đã giác.
- `pick`: `chon_ke_hoach`, `chon_so_do`. `early_stop`: hàm `converged()`, `dung` là cho dừng sớm.
- `polish`: ba bước `lp`, `core`, `lp2`. `polish_step`: chiều dài sau mỗi bước, `nhan`.
- `route`: `loi` = tệp lõi đã nạp; `fallback` = dùng bộ giải dự phòng.
- `plan` từ `search`, `polish`; `luot` là số lần đã giác tới lúc đó.

### `E09`

- **Mốc điều phối:** `read`(read), `plan_setup`(plan), `search`(nest), `workers_end`(plan), `endgame`(nest), `endgame_end`(plan), `search_end`(plan), `layers`(plan), `layers_end`(plan), `polish`(polish), `layers_again`(plan), `certify`(certify), `write`(write). Không có `exit`.
- **Mốc trong lõi `marker`:** `setup`(nest), `explore`(nest), `compress`(nest), `done`(nest).
- `nest`: `ai` = `marker`; `cach` là `plain`, `pair` (cặp cài nhau), `borrow` (mượn bài), `endgame`; `cat` bị cắt giữa chừng; `cap` số cặp đã dùng.
- `plan` từ `fresh`, `merge`, `cont`, `end`, `final`. **`that` = false** là lời giải có số lớp lẻ, không cắt được: không tính là kế hoạch.
- `trace`: hiệu suất engine tự công bố. `pick`: `choose`. `viec`: `accept` (`ok` có nhận bài không), `milp`, `pairs`. `refused`: bài bị từ chối (`chong`, `ra_mep`). `polish`: `slp` (`so`, `ngan_hon`).
- `run`, `built`, `start`, `best`: một lần chạy lõi, thế đầu, có bài ngắn hơn. `avx2` phải là true.
- `route`: `engine` phải là `marker-v3`; `endgame` có chặng cuối.
- Có thêm một tệp log rất ngắn (`xin_s` 0,4): engine tự thử lõi lúc nạp.

### `5NPC`

- **Mốc:** `read`(read), `search`(plan), `search_end`(certify), `certify`(certify), `exit`(idle). Các luồng giác trong lúc `search`, nên giờ thật của `nest` là 0, giây CPU thì không.
- `nest`: `ai` là `period` hoặc `sparrow`. `core`: một lần gọi lõi. `lp`: ép tuyến tính. `big_first`: xếp mảnh lớn trước, `nho` số mảnh nhỏ để sau.
- `try`: `period` có bốn kiểu, `0` mở đầu, `1` co nhanh, `2` co kỹ, `3` ép tinh; `sparrow` có `co`.
- Lõi `nen` chỉ là phần ép tuyến tính.
- `kieu` là `doi` cho mọi lần giác theo thế đôi, kể cả lần giác đầu và lần ép tiếp đầu của sơ đồ có số bộ chẵn. Có `dai0` là có bài cũ để ép tiếp. Bảng 0 đếm lượt giác đầu và ép tiếp theo cả hai điều này.
- Engine đợi mọi việc của lượt giác đầu xong rồi mới giao việc tiếp (`planner/src/search.rs:754`). Việc cuối xong muộn thì các luồng khác nghỉ, nên % máy ở đơn một cỡ có thể dưới 90.
- `nest` theo thế đôi có `dai1` trống: bước dựng thế đầu thử 64 lần đều chạm nhau nên việc đó hỏng (`vendor/sparrow/src/optimizer/lbf.rs:78`). Có cả ở `GOC`. Đây là cách chạy của engine, khung không sửa.
- Sơ đồ 1 bộ mà bài xếp nhanh đã ngắn bằng mảnh dài nhất thì engine không giác nữa, nên Bảng 0 chỉ đòi từ 2 bộ.
- `plan` từ `search`.

## 4. `gon.json`: một lượt sau khi rút gọn

`phan_tich.py gon` viết ngay trên máy chạy, cạnh `luot.json`.

| Trường | Có ở | Nghĩa |
|---|---|---|
| `vai` | Mọi lượt đạt | Ba phần vải mất, mm²: `phu` sơ đồ phụ, `dau` hai đầu, `khe` khe hở; `tong`, `A` diện tích mảnh, `W` khổ; `bo`, `dai` của sơ đồ chính; `so_do` số sơ đồ |
| `tep`, `dong_hong`, `loi_moc` | `DO` | Số tệp log; dòng đứt vì tiến trình bị giết; số mốc hỏng |
| `so_gio` | `DO` | `gio`, `cpu`: giây theo giai đoạn. `loi`: vì sao không khép, trống là khép |
| `loi`, `luong_lech` | `DO` | Theo từng lõi: `ns` và `dem`. Số luồng có tổng `ns` không khớp giờ |
| `giac` | `DO` | `<lõi>\|<kiểu>`: [số lần, giây, số lần ngắn hơn, mm rút được] |
| `thu` | `DO` | `<lõi>\|<kiểu>`: [số lần, số lần được, giây]. Không gồm phần đã gộp |
| `duong` | `DO` | Chỗ sai của đường chạy, trống là đúng |
| `phan` | `DO` | Danh mục phần phải chạy: [tên, số lần thấy, lý do được phép bằng 0] |
| `hoi_tu` | `DO` đạt | Các lần tốt hơn: [mili giây, vải mm, từ đâu, giai đoạn] |
| `tu_dau` | `DO` đạt | Mỗi sơ đồ của bài cuối: [số bộ, số lớp, lõi, kiểu, giây có bài]. So số bộ, và chiều dài lệch không quá 1 mm. Để trống là không tìm thấy lần giác tương ứng |
| `dung_som` | `E08_DO` | Số lần `converged()` cho dừng |
| `doc_hong` | Khi đọc log bị lỗi | Loại lỗi. Báo cáo đếm và nêu lượt đó |

## 5. `luot.json`: khung ghi

| Trường | Nghĩa |
|---|---|
| `file`, `bang`, `ma`, `doi`, `ban`, `muc`, `vi_tri`, `cpu` | File, Bảng A hay B, mã, engine, `GOC` hay `DO`, mức giây, thứ tự chạy trong file, loại CPU |
| `trang_thai`, `ly_do` | `SO_SANH.md`, mục 2. `ly_do` chỉ có khi `loi_khung` |
| `giay_bao`, `lan_chay`, `lan_truoc` | Số giây báo cho engine; lần 1 hay 2; trạng thái và số đo của lần đầu. `trang_thai` ở đó là `qua_gio` thì chạy lại vì quá giờ, là `dat` thì vì `E06` thiếu một bộ giải |
| `giay`, `qua`, `ma_thoat` | Giờ thật; có quá trần không; mã thoát |
| `cpu_s`, `phan_tram_may`, `cpu_giay` | Giây CPU của cả cgroup; phần của 4 vCPU; các lần đọc [giây, giây CPU] |
| `ram_gb`, `het_ram`, `tien_trinh`, `ten_tien_trinh`, `sot`, `steal` | RAM nhiều nhất; số tiến trình bị hệ thống tắt vì hết RAM, lớn hơn 0 thì phải dừng lại tìm lý do; số tiến trình và luồng nhiều nhất; tên các chương trình đã chạy; tiến trình còn sót; % máy ảo bị lấy mất |
| `vai_mm`, `hieu_suat`, `so_do`, `loi`, `so_loi` | Kết quả của bộ kiểm `kiem_ck.py` |
| `duong` | Đường chạy nhìn từ ngoài, chỉ là nhãn. `dat`, `thieu`: chỗ khác với đường chính. `du_phong`: có dùng đường dự phòng, chỉ có ở `E04`, `E06`, `E07`, `E08`; ở `E08` không tính sơ đồ xếp kệ mỗi cỡ một bộ mà engine luôn dựng lúc đầu, trừ khi nó còn nằm trong bài cuối. `thieu_bo_giai`: `E06` thiếu một bộ giải |
| `ma_sau`, `giay_sau`, `bam_cay` | Mã thoát và số giây của `sau.sh`, chạy ngoài giờ đo, để trống nếu engine không có; mã băm của gói engine đã chạy. Hai job cùng mã mà khác mã băm thì báo cáo nêu tên |

## 6. Chỗ khung tự chọn

Không có trong luật của `SO_SANH.md`, nên ghi ở đây.

| Chọn gì | Ở đâu | Ảnh hưởng |
|---|---|---|
| Mọi tệp nguồn có cùng giờ sửa là 29/12/2025 | `chung.sh`, `dat_cay` | Chương trình luôn mới hơn mã nguồn, nên `E04` không biên dịch lại trong giờ chạy |
| Biên dịch sẵn `.pyc` cho cây mã và thư viện | `chung.sh`, `goi` và `them_moc_py` | Engine Python khởi động nhanh hơn lần chạy đầu một chút |
| Đọc hết cây mã và thư viện một lần trước khi bấm giờ | `chay.py`, `lam_nong` | Không engine nào phải chờ đĩa |
| Lần chạy lại dùng cùng trần 120 giây | `chay.py`, `chay_va_cham` | Như nhau cho mọi engine |
| Trần 600 giây cho bộ kiểm, 120 giây cho `truoc.sh` và `sau.sh` | `chay.py` | Quá thì là `loi_khung` |
| Tệp dòng ra trên 2 MB chỉ giữ 1 MB đầu và 1 MB cuối | `chay.py`, `cat_ket_qua` | Chỉ stdout và stderr; log của mốc không bị cắt |
| Chỉ đòi CPU có AVX2, FMA, BMI2, không đòi cùng đời máy | `chay.py`, `chay` | 20 lượt của một file vẫn luôn trên cùng một máy |
| Nhịp ghi và số dòng `try` tối đa của từng lõi | `dung.sh` của `E01`, `E04`, `E06` | Chỉ mã `DO` |
| `RUSTC_BOOTSTRAP=1`, `-Zlocation-detail=none` ở lần dựng để so từng byte | `chung.sh`; `dung.sh` của `E06`, `E07`, `E09` | Bản đem chạy không có |
| Python 3.13 cho `E01` lấy bằng `uv` 0.14.0, không ghim số cuối | `dung.sh` của `E01` | Hai lần dựng có thể ra hai bản 3.13.x khác nhau |
| `E07` không có phương án "Ít vải nhất" thì lấy phương án đầu | `doi.py` của `E07` | Hiếm |
| Job quá 330 phút thì mất kết quả của job đó | `engine-10.yml` | Chỉ khi gần như mọi lượt đều quá giờ |
| Trình dựng và thư viện không ghim số bản thì lấy bản mới nhất ngày 29/12/2026 | `dung.sh`, `thu_vien.txt` | Có thể nhanh hay chậm hơn bản khác |
