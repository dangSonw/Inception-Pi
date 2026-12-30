# Orange Pi 4 Pro · SAM 3.1

## Mô phỏng 3D I/O trên web

Chạy `WS_SIM_ONLY=1 python3 control/main.py` tại `/home/orangepi/ws`, rồi mở [Pi Control](http://fe80--cc26-2b64-ee56-f7ccs4.ipv6-literal.net:8080/). Web cho chạy tay và từng bước với sáu động cơ bước, dao DC của cụm tròn, servo gắp của cụm tam giác và 13 công tắc ảo. Nguồn mặc định là tọa độ mẫu. Có thể chọn ảnh SAM để thử NPU. Xem [hướng dẫn mô phỏng](simulation/README.md).

## Chế độ camera và firmware GPIO

Mã chạy tại `/home/orangepi/ws`. Mở thư mục này bằng Zed qua SSH.

## Luồng xử lý

- `main.py` đọc USB camera, tiền xử lý và chạy SAM 3.1 Quality trên NPU. Kết quả tâm và diện tích mask được gửi qua Unix Domain Socket tới firmware.
- `firmware/main.c` nhận kết quả và điều khiển STEP/DIR khi được cho phép. Chân vật lý 11 là STEP, chân 12 là DIR.
- `control/main.py` phục vụ web. `control/supervisor.py` giám sát heartbeat, khởi động lại tiến trình lỗi và ngắt chuyển động khi dừng camera. `protocol.py` định nghĩa đường truyền socket.
- SAM dùng CPU 6–7, firmware dùng CPU 0 và web giám sát dùng CPU 1 trên máy hiện tại. Control chọn theo `cpu_capacity` khi khởi động.
- Khi không có tab hiển thị, SAM vẫn xử lý nếu camera được bật. Ảnh JPEG chỉ được tạo và truyền trong RAM khi có người xem. Tắt camera trên web dừng tiến trình thị giác và ngắt cho phép chạy động cơ. Công tắc được lưu trong `.run/camera.json` để giữ trạng thái qua lần khởi động lại control. Firmware và control tiếp tục giám sát.

## Web và vận hành

Mở [Pi Control](http://fe80--cc26-2b64-ee56-f7ccs4.ipv6-literal.net:8080/) trên Windows. Tải lại trang để nhận giao diện mới. Địa chỉ IPv6 và danh sách máy được phép nằm trong `control/network.json`. Nếu địa chỉ giao diện thay đổi, cập nhật cấu hình và khởi động lại control.

Chạy `python3 control/main.py` tại thư mục dự án khi chưa có supervisor khác. Bản hiện tại chạy nền qua SSH. Nhật ký chuyển trạng thái nằm trong `.run/control.log` và các bản xoay vòng, đầu ra khởi động nằm trong `control/launch.log`.

Web hiển thị RAM hệ thống, RSS/CPU/swap từng tiến trình, tốc độ I/O toàn thiết bị, dung lượng trống và tình trạng eMMC do kernel cung cấp. I/O từng tiến trình chỉ hiện khi có `/proc/PID/io`. Các bộ đếm toàn thiết bị bao gồm hoạt động của hệ điều hành và ứng dụng khác. Tuổi thọ eMMC là khoảng ước tính của thiết bị.

Khi RAM khả dụng thấp hơn mức lớn hơn giữa 512 MiB và 10% tổng RAM, control dừng thị giác và ngắt chuyển động. Control cho phép chạy lại khi RAM đạt mức lớn hơn giữa 768 MiB và 15% tổng RAM liên tục 10 giây. Giám sát định kỳ không bảo đảm ngăn mọi tình huống thiếu RAM đột ngột.

## Lưu trữ

Bộ nhớ đệm SAM tại `.run/model-cache` chiếm khoảng 535 MiB và được tái sử dụng qua các lần khởi động. Lần tạo mới kiểm tra SHA-256 của từng tệp. Các lần sau kiểm tra kích thước và thời gian sửa đổi. Ảnh xem trước không được ghi thành tệp. Nhật ký chỉ ghi các chuyển trạng thái và lỗi, xoay vòng khoảng 4 MB.

Nếu cache báo thay đổi, kiểm tra tệp trong thư mục cache trước khi xóa để tạo lại từ bundle. Sao lưu dữ liệu quan trọng khi eMMC báo tuổi thọ đã dùng cao.

## IO và sửa mã

Firmware khởi động ở trạng thái ngắt. Nút Test IO thay đổi mức chân, chỉ dùng khi chưa nối tải. Trước khi cho phép chạy, xác định gốc, chiều, giới hạn hành trình và mức logic của driver. GPIO 3,3 V, nối GND chung theo yêu cầu driver. Chưa có dò gốc, công tắc hành trình hoặc chân EN. Xung tạo từ Linux userspace, cần đo trước khi nối driver.

Chỉnh mã trong Zed. Reset từ web để nạp thay đổi Python. Control biên dịch lại C khi nguồn mới hơn binary. Kiểm tra cú pháp với `python3 -m py_compile main.py protocol.py metrics.py memory_guard.py control/main.py control/supervisor.py`.

Tham khảo [hướng dẫn Orange Pi 4 Pro](https://orangepi.net/wp-content/uploads/2026/01/OrangePi_4_Pro_A733_User-Manual_v1.4.pdf#page=122).
