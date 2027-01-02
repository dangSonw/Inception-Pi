# Mô phỏng I/O máy phân loại rác

## Pi Control cho GPIO

Chế độ GPIO chạy giao diện điều khiển sáu trục, dao, servo và camera USB.
Cài đặt lưu tại `/home/orangepi/ws/axis_io.json`. Nếu mới chuyển từ bản cũ,
hãy sao chép `/home/orangepi/ws/.run/motion/axis_io.json` sang vị trí mới.
Khi chưa có tệp cục bộ, chương trình dùng mẫu `firmware/axis_io.json`.
Cài các thư viện trong `simulation/requirements-motion.txt` vào
`.run/motion-lib/vendor` hoặc môi trường Python hệ thống.

Dịch vụ người dùng được định nghĩa tại `control/pi-control.service`.
Tài khoản `orangepi` cần bật linger để dịch vụ chạy ngay khi Pi khởi động.
Cài bằng `systemctl --user enable --now /home/orangepi/ws/control/pi-control.service`
sau khi dừng Pi Control đang mở thủ công, nếu có. Giao diện nghe trên
`127.0.0.1:8080` của Pi. Dịch vụ khởi động ở trạng thái chờ lệnh, không tự
phát STEP hay PWM.

Tại terminal Zed của Orange Pi, chạy một phiên trong thư mục dự án.

```sh
cd /home/orangepi/ws
WS_SIM_ONLY=1 WEB_IPV4= WEB_IPV6= python3 -B control/main.py
```

Mở `ssh://orange-pi-4-pro/home/orangepi/ws` trong Zed qua Tailscale, sau đó mở [Pi Control](http://127.0.0.1:18080/). Zed chuyển cổng 18080 trên Windows tới 8080 trên Pi. Phiên mô phỏng chỉ nghe trên loopback với lệnh trên. Khi đã có phiên ở 8080, chỉ cần mở liên kết.

## Thao tác

**Camera tự động** là nguồn mặc định của một lượt chạy và từng bước. **Giám sát → Chụp thử** dùng cùng luồng nhưng không chạy trục. Mỗi lần chụp ưu tiên camera USB đã lưu hoặc một camera USB duy nhất. Nếu thiếu camera, không mở được hoặc quá 8 giây, máy tạo khung hình ảo. Cả hai nguồn đều thử SAM 3.1 trên NPU khi đủ tài nguyên. Nếu thiếu NPU, lỗi, quá 90 giây hoặc mặt nạ rỗng, phần mô phỏng dùng tọa độ mẫu. Giám sát ghi rõ nguồn, xử lý và lý do dự phòng. Ảnh xem trước chỉ lưu trong RAM, xem qua cổng loopback.

SAM tách vùng trong khung giữa ảnh (20–80% mỗi chiều). Tâm được quy đổi sang vùng gắp ảo, không phải tọa độ máy đã hiệu chuẩn. Thùng vẫn do người vận hành chọn. **Ảnh SAM · NPU** là bài thử riêng bằng ảnh mẫu, **Tọa độ mẫu** không chụp ảnh.

- Khởi động ở trạng thái chờ. Toàn cảnh thể hiện khung đang lắp theo 5 ảnh. Chọn **Cụm Z**, **Đai Y** hoặc **Từ trên** để kiểm tra. Lớp dao, kẹp, vật mẫu, bàn và thùng có thể bật riêng và tự hiện khi chạy chu trình.
- **Dừng** hoặc **Esc** hủy chu trình, dừng phát xung, tắt dao và giữ góc kẹp. **Đặt lại mô hình** trả các trục về vị trí giả lập ban đầu, mở kẹp, xóa bộ đếm và tín hiệu ép.
- **Điều khiển** cho chọn một trong sáu trục XYZ của hai dầm. Nút dịch từng xung, 1, 10 hoặc 50 mm gửi lệnh đến firmware C. Cụm tròn có dao DC. Cụm tam giác có servo đóng/mở kẹp.
- **Công tắc** cho phép ép tín hiệu MIN, MAX hoặc chống va chạm để thử liên động. Trạng thái ON tự nhiên được tính theo vị trí. Khi chạm giới hạn, trục chỉ có thể rời giới hạn. Hai dầm cùng dùng khoảng cách X tối thiểu.
- Chọn nguồn và thùng đích, dùng **Từng bước** để dừng ở từng mốc. **Bước tiếp** chạy thêm một mốc. **Chạy tiếp** hoàn tất lượt. **Dừng sau bước** chờ hết mốc hiện tại trước khi tạm dừng.
- **Giám sát** hiển thị PID, nhân CPU, CPU/RAM, trạng thái, nhật ký và Reset riêng I/O hoặc thị giác. Khi một tiến trình lỗi, hết hạn phản hồi hoặc được reset, bộ giám sát hủy lệnh, tắt dao, giữ tọa độ và khởi động lại riêng tiến trình đó. Chỉ chạy tiếp khi người vận hành ra lệnh mới.

## Nguồn tọa độ và chu trình

**Tọa độ mẫu** dùng một điểm cố định để thử cơ khí. **Ảnh SAM · NPU** dùng `sam31/calibration/example.jpg`, hộp gợi ý trong `example.json` và mô hình SAM 3.1 Quality trên VIPLite. Nút **Thử NPU** chỉ kiểm tra thị giác. Mặt nạ và ảnh xem trước nằm trong RAM. Nhãn vật lấy từ dữ liệu mẫu, người vận hành chọn thùng đích. Tâm mặt nạ được quy đổi tuyến tính vào vùng làm việc giả lập. Phép đổi này cần hiệu chuẩn với camera thực tế trước khi áp dụng cho máy.

Chín mốc gồm đọc mẫu, chuẩn bị, định vị dao, quay dao đồng thời hạ Z, rút dao, định vị gắp, kẹp và nâng, chuyển đến thùng, mở kẹp và nâng về. Bộ đếm tăng khi kẹp thực sự mở trên thùng trong mô hình. Mỗi lần chỉ một trục phát xung. Chạm giới hạn trong lúc hạ dao sẽ ngắt dao và hủy lượt.

### SAM 3.1 theo văn bản

- Trong **Giám sát**, chọn **Camera USB** hoặc **Ảnh mẫu**. Nhập tối đa 8 prompt tiếng Anh, ngăn cách bằng dấu phẩy hoặc xuống dòng, rồi đặt ngưỡng conf từ 0 đến 1. Bấm **Chụp và nhận diện** để xem các mặt nạ kèm nhãn và điểm tin cậy. Nguồn **SAM · Văn bản (NPU 336 px)** dùng kết quả trong chu trình mô phỏng.
- Mỗi ảnh được mã hóa một lần cho cả danh sách. Khi prompt giữ nguyên, lượt tiếp theo dùng lại đặc trưng chữ. Cấu hình đã thử trên Orange Pi 4 Pro dùng VIPLite cho bộ mã hóa hình ảnh và văn bản, neck, fusion và mặt nạ. CPU giải mã truy vấn. Giám sát hiển thị thời gian suy luận của SAM.
- **Lấp lỗ bên trong mặt nạ** xử lý các vùng nền kín sau suy luận. Giới hạn mặc định là 1.024 px² mỗi lỗ. Nhập `0` để lấp mọi lỗ kín. Phần hở nối ra ngoài và vùng đã thuộc một mặt nạ khác được giữ nguyên.
- Nếu không có mặt nạ đạt ngưỡng hoặc camera đã chọn báo lỗi, lượt mô phỏng dừng ở bước nhận diện. Chu trình chọn mặt nạ có điểm cao nhất và dùng phép ánh xạ tọa độ mẫu của mô phỏng.
- Cài dependencies từ `sam31/requirements-text.txt` trong môi trường `.run/sam-text`. Pi cần checkpoint `sam31/sam3.1_multiplex.pt`, bundle `sam31/SAM 3.1 Quality.nb`, các graph VIPLite văn bản dưới `sam31/text-npu/` và các graph `neck`, `fusion`, `mask` dưới `sam31/semantic-npu/`. Các graph cần tệp `.nb` và JSON cùng tên. Các tệp mô hình được lưu riêng khỏi repo.

## Tham số và cấu trúc

Trong mô hình 3D, gá Xmin nằm ở đầu trái của thanh nhôm phía sau (Y nhỏ), gá Xmax ở đầu phải của thanh nhôm phía trước (Y lớn).

- `config.json` chứa ước lượng khung 1.500 × 840 × 900 mm, tâm ray X cao 580 mm, hành trình XYZ 1.260 × 640 × 110 mm, 5 xung/mm, khoảng cách dầm 140 mm, góc mở/đóng 20°/85°, xung chạy dao 1.200 ms. X tăng từ trái qua phải, Y tăng từ sau ra trước, Z tăng khi hạ đầu công tác. Mốc 0 là tọa độ trong mô hình. Khởi động lại máy chủ sau khi sửa.
- CPU 0 chạy `firmware/main.c` với cờ `WS_SIMULATION`, dùng `firmware/simulation.c`. CPU 1 chạy web, giám sát và mô hình. CPU 6–7 chạy `simulation/vision.py`. Việc chọn nhóm dựa trên `cpu_capacity`. NPU được dùng khi chọn ảnh SAM.
- `controller.py` điều phối các mốc trong `sequence.py`. Lệnh đi qua Unix datagram `.run/simulation/firmware.sock`. Firmware gửi STEP, DIR, DC và góc servo về `plant.py` qua Unix stream `.run/simulation/io.sock`. Từng xung được xác nhận sau khi kiểm tra giới hạn. `workers.py` dùng một cặp socket Unix riêng cho thị giác.
- Thư mục `parts/` chứa 6 STL gốc theo mm. Gá DOP2 dùng lỗ Ø25 tại (39.5, 20.5), DOP3 dùng lỗ Ø30 tại (69.5, 26). Cả hai có lưới vít 31 × 31 mm. Hệ trục Three.js là X sang phải, Y lên, Z về phía trước. Khung 2020, dầm 2040, cột Z dài 200 mm, đai bước 2 mm và puly 20 răng là các giả thiết lắp theo ảnh. Hai truyền động X dùng hai ray chung. Mỗi dầm có động cơ Y ở phía trước và puly hồi ở phía sau. Mô hình đặt động cơ Z phía dưới, puly hồi trên, gá kẹp đai cố định trên xe Y và cột trượt theo Z. Cần đối chiếu chiều lắp và vị trí tiếp điểm trên máy.
- Toàn bộ tín hiệu I/O của phiên này là tín hiệu ảo. Firmware GPIO trong chế độ thường có phạm vi thử STEP/DIR riêng. Số xung và góc hiển thị thuộc mô hình.

## Hiệu chuẩn

Trong **Hiệu chuẩn**, nhập khoảng cách cảm biến ngoài X, Y, Z của bộ thử ảo. Nhấn **Đo 6 trục**. Hai đầu lùi 3 mm, nên 1.186 × 566 × 106 cho hành trình 1.180 × 560 × 100 mm. Cột lệch lặp là sai lệch số xung lớn nhất giữa các lần chạm và khi về lại gốc, quy đổi sang mm. Chỉ **Áp dụng** khi kết quả hợp lệ. Khi áp dụng, mô hình và bộ đếm được đặt lại. Hồ sơ lưu trong `.run/simulation/travel.json`. **Khôi phục kích thước ban đầu** đọc lại `simulation/config.json`.

Bộ thử ảo tách khỏi bộ đếm của lượt phân loại. Có thể dừng khi đang đo. Bỏ ép ON tại **Công tắc** trước khi đo. Hành trình chung dùng số đo ngắn hơn của từng cặp. Phần nhôm ngoài được suy ra từ phần chênh giữa khung và hành trình ban đầu. Hiệu chuẩn giới hạn chỉ đo khoảng chạy theo xung. Hệ số xung/mm, tọa độ vật, độ lệch TCP, hành trình servo và khoảng hở cần số đo riêng.

### Hiệu chuẩn từ mô hình 3D

- Bấm trực tiếp lên động cơ hoặc công tắc trong mô hình. Trang **Hiệu chuẩn** mở đúng thành phần. Hộp chọn còn có STOP, mốc X và thiết lập chung. Điền STEP, DIR và xung/mm cho từng trục. Có thể tính xung/mm bằng số xung chia quãng đo thực tế. Pin âm chọn mức tích cực thấp.
- **Đọc GPIO** mở riêng các chân cảm biến đã khai báo. Tác động từng công tắc để kiểm tra tên và mức ON/OFF. Dùng **Dừng** để đóng phiên trước khi đổi chân. Web lưu cấu hình ở `axis_io.json` tại thư mục dự án. Nếu chưa lưu, nó đọc sơ đồ mẫu trong `firmware/axis_io.json`.
- **Thử 6 trục ảo** và **Dò gốc và đo 6 trục thật** dùng cùng thuật toán, thứ tự dò, kiểm tra độ lặp và lệnh dịch từng xung hoặc mm. Màu đèn 3D trong phiên lấy từ bộ I/O đã chọn. Trục hiện tọa độ tính theo xung sau khi có mốc, riêng X gắp cần thêm hành trình X đã đo. Tắt phiên hoặc mất liên lạc trình duyệt sẽ ngắt phát xung và nhả ENABLE. Phiên sau tự dò lại gốc.
- Khi thử thật xong, chọn **Kết thúc thử và đồng bộ mô hình**. Mô hình nhận hành trình chung và xung/mm riêng của từng động cơ. Bảng đo vẫn cho thấy hành trình riêng của mỗi trục và số xung lệch lặp. Việc quy đổi hình học dựa trên số đo hành trình. Tọa độ trực tiếp từ encoder, lệch TCP, camera–bàn, dao DC và servo cần cấu hình hoặc phép đo riêng.
- Nút **Camera USB** mở danh sách thiết bị trên Pi. **Chụp kiểm tra và lưu camera** chỉ lưu sau khi đọc được ảnh qua đường dẫn ổn định `/dev/v4l/by-id` hoặc `by-path`. Lần mở camera sau ở chế độ SAM trực tiếp sẽ dùng địa chỉ đó, trừ khi đang đặt `CAMERA_INDEX`.

Phiên web cho máy thật sử dụng cổng loopback. Khởi động như lệnh trên và thêm `WS_REAL_MOTION=1` sau khi xác nhận sơ đồ chân, quyền mở `/dev/gpiochip*` và liên động dừng tại máy. Với trục Z chịu tải, cần kiểm tra cách giữ tải khi driver nhả ENABLE. Không cần bật biến này để đọc cảm biến hoặc chạy thử ảo. **Dừng** trên web là lệnh phần mềm. Quy trình máy thật cần nút dừng khẩn độc lập tại máy.

### Giao tiếp máy thật trên Orange Pi 4 Pro bằng dòng lệnh

### Liên động STEP và nhật ký

Khi dò hoặc dịch thử sáu trục, thư viện C kiểm tra mức GPIO, cạnh kích hoạt đang chờ, yêu cầu dừng và thời hạn ngay trước ENABLE và mỗi xung STEP. Cạnh đã nhả giữa hai lần đọc, tín hiệu dội hoặc lỗi I/O làm hủy phiên. Chỉ lùi ra khỏi công tắc đã biết theo quy trình dò. Driver không được bật nếu GPIO không hỗ trợ bắt cạnh. Biên dịch lại thư viện theo bước 4 sau khi cập nhật mã. Chế độ chỉ đọc không kiểm tra khả năng bắt cạnh của máy.

Trong **Hiệu chuẩn → Nhật ký I/O**, 32 sự kiện gần nhất của phiên được giữ trong RAM, mới nhất ở trên. Thời gian tính từ khi mở phiên đến lúc phần mềm ghi nhận, không phải độ trễ điện. Số xung là cạnh STEP được ghi thành công, không xác nhận động cơ đã quay. Web không xác nhận từng xung. Dừng/Esc ngừng gia hạn và báo hủy phiên trước khi lấy khóa giám sát. Nếu mất mạng, thời hạn phiên là 5 giây kể từ lần gia hạn cuối.

Linux không bảo đảm thời gian thực. Cạnh đến sau lần kiểm tra cuối vẫn có thể trùng một xung. Không dùng web làm dừng khẩn. Cần liên động phần cứng độc lập phù hợp với driver, phanh giữ tải Z và kiểm tra đồng thời tín hiệu cảm biến, STEP, ENABLE bằng máy đo khi ngắt tải trước khi vận hành. Liên động này không áp dụng cho firmware camera thử một trục.

`python3 -B -m simulation.calibrate` là điểm vào dòng lệnh cho bộ dò sáu trục. Chế độ camera gốc dùng firmware thử một cặp chân. Bộ dò giữ khóa `.run/supervisor.lock` để tránh chạy chung với firmware đó. Chạy lệnh trong `/home/orangepi/ws`.

1. Khai báo sơ đồ chân trong web hoặc đưa tệp riêng cho `--config`. Các số pin là số **vật lý 1–40**, số âm cho mức tích cực thấp. Với DIR, mức tích cực biểu thị chiều tọa độ tăng. Mỗi chân chỉ dùng một lần. Khai báo STEP, DIR, hệ số xung/mm từng trục, chân cho phép chung, tín hiệu dừng, bảo vệ va chạm, hai gốc ngoài X, mốc khoảng cách X và MIN/MAX của bốn trục Y/Z. Tệp mẫu để trống các thông số chưa xác minh. Cần quyền truy cập hai thiết bị GPIO, đúng bộ điều khiển và liên động dừng độc lập, đặc biệt với tải treo trục Z.
2. Đặt `steps_per_mm` bằng số xung đã đếm chia cho quãng đường thực đo. Đặt `seek_cap_mm` theo khoảng dò tối đa xác nhận an toàn khi mất tín hiệu, `clearance_mm` theo quãng lùi đủ nhả công tắc, `repeat_mm` theo giới hạn lệch lặp. Kiểm tra tốc độ, khả năng dừng và giữ tải trước khi có tải.
3. X cắt về trái, X gắp về phải. Mốc `x_reference` là cảm biến khoảng cách riêng tác động trước `collision`. Đo khoảng cách tâm hai dầm khi mốc tác động và nhập `reference_gap_mm`. Khi một dầm đỗ sau khi lùi, dầm kia đi tới mốc. Tổng hành trình X hữu ích bằng quãng đi đó cộng khoảng cách ở mốc. Đo hai chiều độc lập. Nếu chưa có mốc riêng thì chưa đủ tín hiệu cho quy trình tự đo X này.
4. Kiểm tra cấu hình bằng `python3 -B -m simulation.calibrate --check`. Kiểm tra ảo bằng `python3 -B -m simulation.calibrate --virtual`. Thư viện I/O được tạo bằng `gcc -std=c11 -O2 -fPIC -shared -Wall -Wextra -Werror firmware/gpio_lines.c -o .run/motion/gpio_lines.so` trong thư mục đã chuẩn bị trên Pi. Dùng `--inputs` để chỉ đọc và thử từng cảm biến ở trạng thái ngắt tải.
5. Chỉ vận hành tại máy sau khi kiểm tra chiều, giới hạn, điện và vùng quét trống. Lệnh `python3 -B -m simulation.calibrate --measure` bật driver, dò gốc theo thứ tự Z, X, Y rồi đo X, Y, Z. Dò có gia tốc, chờ tiếp điểm ổn định, lùi, chạm lại chậm và kiểm tra khi về. Ngắt nếu quá thời gian, quá số xung, tín hiệu mâu thuẫn, sai độ lặp, kẹt hoặc bảo vệ tác động. Ctrl+C hủy lệnh. Chỉ lưu `.run/motion/measurement.json` sau khi thành công. Có thể áp dụng số đo vào mô hình tại **Hiệu chuẩn**. Mỗi phiên chuyển động thật phải xác lập gốc mới. Tham số tùy chọn `--target TÊN_TRỤC MM` dùng trong cùng phiên đo để thử một đích tuyệt đối, có kiểm tra khoảng chạy.
6. Thử ảo và thử thư viện giả lập chỉ kiểm tra thuật toán. Xung từ Linux userspace có thể dao động theo tải. Đo thời gian thực, khoảng cách và độ lặp với cơ cấu thật trước khi chốt thông số.

Tham khảo [trình tự dò gốc LinuxCNC](https://linuxcnc.org/docs/stable/html/config/ini-homing.html) và [GPIO v2 của Linux](https://docs.kernel.org/userspace-api/gpio/chardev.html).

## Kiểm thử

```sh
python3 -B simulation/test_simulation.py
python3 -B -m unittest simulation.test_calibration -v
python3 -B -m unittest discover tests -v
```

Bộ kiểm thử tạo bản sao tạm, chạy firmware mô phỏng, thử sáu trục, dao, kẹp, công tắc, ba thùng, dừng giữa lệnh, mất tiến trình và treo phản hồi. Bài thử NPU dùng nút riêng trên web của Pi.
