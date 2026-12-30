"""Separate vision worker. Only the bundled still image can reach VIPLite."""
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SAM = ROOT / "sam31"
sys.path[:0] = [str(SAM), str(ROOT)]


def sample(channel, send):
    send("stage", stage="image")
    import cv2
    import numpy as np
    from app.quality import QualityWorker
    from model_cache import cached_unpack

    cv2.setNumThreads(2)
    frame = cv2.imread(str(SAM / "calibration/example.jpg"))
    if frame is None:
        raise ValueError("Không đọc được ảnh mẫu SAM")
    metadata = json.loads((SAM / "calibration/example.json").read_text())
    box = metadata["box"]
    send("stage", stage="model_init")
    model = QualityWorker(SAM / "SAM 3.1 Quality.nb", cached_unpack)
    try:
        send("stage", stage="inference")
        start = time.monotonic()
        mask = model.predict_many(frame, [box])[0] > 0
        seconds = time.monotonic() - start
    finally:
        model.close()
    send("stage", stage="publish")
    ys, xs = np.nonzero(mask)
    if not len(xs):
        raise ValueError("SAM trả về mặt nạ rỗng")
    h, w = frame.shape[:2]
    cx, cy = float(xs.mean()), float(ys.mean())
    frame[mask] = frame[mask] * .5 + np.array([75, 110, 0])
    cv2.rectangle(frame, tuple(map(round, box[:2])), tuple(map(round, box[2:])), (0, 184, 255), 2)
    cv2.drawMarker(frame, (round(cx), round(cy)), (255, 255, 255), cv2.MARKER_CROSS, 20, 2)
    ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if ok and jpeg.nbytes < 160000:
        channel.sendall(b"J" + jpeg.tobytes())
    return {"source": "sam", "label": metadata.get("label", ""),
            "cx": round(cx, 1), "cy": round(cy, 1), "width": w, "height": h,
            "pixels": len(xs), "seconds": round(seconds, 3),
            "x": .35 + .3 * cx / w, "y": .14 + .22 * cy / h}


def main():
    if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() == 1:
        return
    channel = socket.socket(fileno=int(sys.argv[1]))
    channel.settimeout(.75)

    def send(kind, **fields):
        packet = json.dumps({"kind": kind, **fields}, allow_nan=False).encode()
        channel.sendall(packet)

    send("ready")
    while True:
        try:
            message = channel.recv(128)
        except socket.timeout:
            send("ping")
            continue
        if not message:
            return
        try:
            if message == b"sam":
                result = sample(channel, send)
            elif message == b"fixture":
                send("stage", stage="fixture")
                time.sleep(.35)
                result = {"source": "fixture", "x": .5, "y": .25}
            else:
                raise ValueError("Nguồn ảnh không hợp lệ")
            send("result", result=result)
        except Exception as exc:
            send("error", message=f"{type(exc).__name__}: {exc}"[:320])


if __name__ == "__main__":
    main()
