"""USB camera -> SAM 3.1 Quality -> firmware and in-memory preview."""
import ctypes
import json
import math
import os
import resource
import signal
import socket
import sys
import time

ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
if os.getppid() == 1:
    raise SystemExit(1)
sys.dont_write_bytecode = True
from protocol import ROOT, RUN, SESSION, PREVIEW_CONTROL, event, preview, send_firmware
sys.path.insert(0, str(ROOT / "sam31"))
import cv2
import numpy as np
from app.quality import QualityWorker
from model_cache import cached_unpack

MODEL = ROOT / "sam31" / "SAM 3.1 Quality.nb"
from simulation.usb_camera import camera_source
DEFAULT_BOX = [0.2, 0.2, 0.8, 0.8]


def stage(name, **data):
    event("main", "stage", stage=name, **data)


def get_box():
    path = RUN / "config.json"
    box = json.loads(path.read_text())["box"] if path.exists() else DEFAULT_BOX
    if (not isinstance(box, list) or len(box) != 4
            or not all(type(x) in (float, int) and math.isfinite(x) for x in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
        raise ValueError("Box must be [x1,y1,x2,y2] within 0..1")
    return box


def send_preview(frame, mask, box, xs, ys):
    h, w = frame.shape[:2]
    view = frame.copy()
    view[mask] = (view[mask].astype(np.float32) * 0.55
                  + np.array([30, 220, 40]) * 0.45).astype(np.uint8)
    x1, y1, x2, y2 = box.astype(int)
    cv2.rectangle(view, (x1, y1), (min(x2, w-1), min(y2, h-1)), (0, 200, 255), 2)
    if len(xs):
        cv2.circle(view, (int(xs.mean()), int(ys.mean())), 5, (0, 0, 255), -1)
    for quality in (75, 60, 45):
        ok, jpeg = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and jpeg.nbytes <= 180000:
            preview(jpeg.tobytes())
            return


class PreviewDemand:
    def __init__(self):
        from pathlib import Path
        self.path = Path(PREVIEW_CONTROL)
        self.path.unlink(missing_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(str(self.path))
        self.sock.setblocking(False)
        self.enabled, self.updated = False, 0.0

    def poll(self):
        while True:
            try:
                data = self.sock.recv(128).decode("ascii", errors="ignore")
            except BlockingIOError:
                break
            if len(data) == 33 and data[:32] == SESSION and data[32] in "01":
                self.enabled, self.updated = data[32] == "1", time.monotonic()
        return self.enabled and time.monotonic() - self.updated < 4

    def close(self):
        self.sock.close()
        self.path.unlink(missing_ok=True)


def main():
    cv2.setNumThreads(2)
    camera = model = None
    demand = PreviewDemand()
    try:
        stage("model_init")
        model = QualityWorker(MODEL, cached_unpack)
        stage("camera_open")
        source = camera_source()
        camera = cv2.VideoCapture(source, cv2.CAP_V4L2)
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        if not camera.isOpened():
            raise RuntimeError(f"Cannot open USB camera {source}")
        seq = 0
        while True:
            stage("capture", seq=seq)
            ok, frame = camera.read()
            if not ok or frame is None:
                raise RuntimeError("USB camera read failed")
            stage("preprocess", seq=seq)
            h, w = frame.shape[:2]
            box = np.array(get_box(), dtype=np.float32) * np.array([w, h, w, h], np.float32)
            stage("inference", seq=seq)
            start = time.monotonic()
            logits = model.predict_many(frame, [box.tolist()])[0]
            elapsed = time.monotonic() - start
            stage("publish", seq=seq)
            mask = np.asarray(logits) > 0
            ys, xs = np.nonzero(mask)
            if len(xs):
                cx = int(round(float(xs.mean()) / max(w - 1, 1) * 10000))
                cy = int(round(float(ys.mean()) / max(h - 1, 1) * 10000))
                area = int(round(len(xs) / (w * h) * 10000))
            else:
                cx = cy = area = 0
            send_firmware(f"F {seq} {cx} {cy} {area}")
            if demand.poll():
                send_preview(frame, mask, box, xs, ys)
            usage = resource.getrusage(resource.RUSAGE_SELF)
            event("main", "result", seq=seq, cx=cx, cy=cy, area=area,
                  seconds=round(elapsed, 3), width=w, height=h,
                  input_blocks=usage.ru_inblock, output_blocks=usage.ru_oublock)
            seq += 1
    except Exception as exc:
        event("main", "error", message=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if camera is not None:
            camera.release()
        if model is not None:
            model.close()
        demand.close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    main()
