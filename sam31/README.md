# SAM 3.1 và YOLO trên Orange Pi

- `run_sam31.py`: chạy SAM 3.1 Quality với ảnh và hộp gợi ý được chỉnh trong file.
- `SAM 3.1 Quality.nb`: gói SAM gồm 12 NBG và metadata, không phải một NBG đơn.
- `app/`: loader SAM và thư viện VIPLite; `sam3.1_multiplex.pt` là checkpoint gốc.
- `export.py`, `exporter/`, `calibration/export_images/`: xuất lại SAM Quality.
- `exportyolo.py`: tạo YOLO detection INT16 NBG khi có môi trường Pegasus phù hợp.
- `run_yolo.py`: chạy YOLO NBG đơn sau khi đã đặt model và metadata trong `yolo_export/`.

Trước khi chạy, sửa đường dẫn ảnh và hộp trong `run_sam31.py`, hoặc sửa `IMAGE`
trong `run_yolo.py`. Cần NumPy, OpenCV và VIPLite/driver tương thích. Hai file
YOLO mới và các thay đổi trong đợt dọn này chưa được thử trên NPU thật.

