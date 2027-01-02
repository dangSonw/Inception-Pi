"""Capture and segment one frame for a simulated cycle or standalone test."""
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SAM = ROOT / "sam31"
sys.path[:0] = [str(SAM), str(ROOT)]

from simulation.text_vision import TextWorker, serve_text


def camera_frame():
    import cv2
    import numpy as np
    from simulation.usb_camera import devices, saved_path

    found = devices()
    path = saved_path()
    if not path:
        choices = [d for d in found if d["path"].endswith("video-index0")] or found
        if len(choices) != 1:
            raise ValueError("Chưa xác định được camera USB")
        path = choices[0]["path"]
    if not any(d["path"] == path for d in found):
        raise ValueError("Camera đã chọn không kết nối")
    raw = subprocess.check_output([sys.executable, "-B", str(ROOT / "simulation/usb_camera.py"), path],
                                  stderr=subprocess.PIPE, timeout=8)
    frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Ảnh USB không hợp lệ")
    return frame


def virtual_frame():
    import cv2
    import numpy as np

    frame = np.full((480, 640, 3), (220, 226, 230), np.uint8)
    for x in range(0, 640, 40):
        cv2.line(frame, (x, 0), (x, 479), (204, 210, 214))
    for y in range(0, 480, 40):
        cv2.line(frame, (0, y), (639, y), (204, 210, 214))
    cv2.ellipse(frame, (320, 240), (96, 66), -20, 0, 360, (43, 97, 205), -1)
    cv2.putText(frame, "SIM", (16, 32), cv2.FONT_HERSHEY_SIMPLEX, .75, (75, 70, 65), 2)
    return frame


def infer():
    # Native VIPLite may print to stdout. Reserve the original pipe for mask data.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    import cv2
    import numpy as np
    from app.quality import QualityWorker
    from model_cache import cached_unpack

    cv2.setNumThreads(2)
    box = json.loads(sys.stdin.buffer.readline())
    frame = cv2.imdecode(np.frombuffer(sys.stdin.buffer.read(), np.uint8), cv2.IMREAD_COLOR)
    model = QualityWorker(SAM / "SAM 3.1 Quality.nb", cached_unpack)
    try:
        start = time.monotonic()
        mask = model.predict_many(frame, [box])[0] > 0
        seconds = time.monotonic() - start
    finally:
        model.close()
    with output:
        output.write(f"{seconds}\n".encode() + mask.astype(np.uint8).tobytes())


def segment(frame, box):
    import cv2
    import numpy as np

    image = cv2.imencode(".png", frame)[1].tobytes()
    data = subprocess.check_output([sys.executable, "-B", __file__, "--infer"],
                                   input=json.dumps(box).encode()+b"\n"+image,
                                   timeout=90, stderr=subprocess.PIPE)
    elapsed, raw = data.split(b"\n", 1)
    return np.frombuffer(raw, np.uint8).reshape(frame.shape[:2]) > 0, float(elapsed)


def sample(channel, send, mode="sam"):
    import cv2
    import numpy as np

    cv2.setNumThreads(2)
    notes = []
    if mode == "sam":
        send("stage", stage="image")
        frame = cv2.imread(str(SAM / "calibration/example.jpg"))
        if frame is None:
            raise ValueError("Không đọc được ảnh mẫu SAM")
        metadata = json.loads((SAM / "calibration/example.json").read_text())
        camera, box = "sample", metadata["box"]
    else:
        send("stage", stage="capture")
        try:
            frame = camera_frame()
            camera = "usb"
        except (OSError, ValueError, subprocess.SubprocessError, cv2.error) as exc:
            notes.append("Camera ảo: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
            frame, camera = virtual_frame(), "virtual"
        h, w = frame.shape[:2]
        box = [w*.2, h*.2, w*.8, h*.8]
    h, w = frame.shape[:2]
    seconds = 0
    processor = "simulation"
    try:
        if mode == "no_npu":
            raise ValueError("Thiếu NPU, mô hình hoặc RAM")
        send("stage", stage="inference")
        mask, seconds = segment(frame, box)
        processor = "npu"
        if not mask.any():
            raise ValueError("SAM trả về mặt nạ rỗng")
        coords = "mask"
    except (OSError, ValueError, subprocess.SubprocessError, cv2.error) as exc:
        if mode == "sam":
            raise
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        notes.append("Tọa độ mô phỏng: " + reason)
        coords = "fixture"
        mask = np.zeros((h, w), dtype=bool)
    send("stage", stage="publish")
    ys, xs = np.nonzero(mask)
    cx, cy = (float(xs.mean()), float(ys.mean())) if len(xs) else (w/2, h/2)
    frame[mask] = frame[mask] * .5 + np.array([75, 110, 0])
    cv2.rectangle(frame, tuple(map(round, box[:2])), tuple(map(round, box[2:])), (0, 184, 255), 2)
    if len(xs):
        cv2.drawMarker(frame, (round(cx), round(cy)), (255, 255, 255), cv2.MARKER_CROSS, 20, 2)
    publish_preview(channel, frame)
    return {"source": "sam" if mode == "sam" else "auto", "camera": camera,
            "processor": processor, "coordinates": coords, "fallback": notes,
            "label": metadata.get("label", "") if mode == "sam" else "",
            "cx": round(cx, 1), "cy": round(cy, 1), "width": w, "height": h,
            "pixels": len(xs), "seconds": round(seconds, 3),
            "x": .35 + .3 * cx / w, "y": .14 + .22 * cy / h}


def publish_preview(channel, frame):
    import cv2

    for quality in (78, 55, 35):
        ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and jpeg.nbytes < 160000:
            channel.sendall(b"J" + jpeg.tobytes())
            break


def text_sample(channel, send, worker, options):
    import cv2
    import numpy as np
    from simulation.mask_postprocess import fill_enclosed

    camera = options["camera"]
    send("stage", stage="capture" if camera == "usb" else "image")
    frame = camera_frame() if camera == "usb" else cv2.imread(str(SAM / "calibration/example.jpg"))
    if frame is None:
        raise ValueError("Không đọc được ảnh mẫu SAM")
    send("stage", stage="text_inference")
    instances, info = worker.predict(frame, options)
    send("stage", stage="publish")
    h, w = frame.shape[:2]
    fill = options.get("fill_holes", False)
    limit = options.get("max_hole_area", 1024)
    occupied = np.zeros((h, w), dtype=np.uint16)
    if fill:
        for _, mask in instances:
            occupied += mask
    palette = [(70, 220, 85), (248, 178, 55), (44, 160, 255), (212, 115, 235),
               (220, 218, 40), (117, 130, 255), (66, 221, 227), (241, 125, 105)]
    colors = dict(zip(options["prompts"], palette))
    detections = []
    tags = []
    primary_center = None
    for detection, mask in instances:
        holes, added = 0, 0
        if fill:
            mask, holes, added = fill_enclosed(mask, limit, occupied > mask)
        ys, xs = np.nonzero(mask)
        if not len(xs):
            continue
        cx, cy = float(xs.mean()), float(ys.mean())
        if primary_center is None:
            primary_center = cx, cy
        color = colors[detection["label"]]
        frame[mask] = frame[mask] * .55 + np.asarray(color) * .45
        outlines, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(frame, outlines, -1, color, 1)
        index = len(detections) + 1
        name = detection["label"]
        ascii_label = name.encode("ascii", "ignore").decode().strip()
        caption = f"{index} {ascii_label}" if ascii_label else str(index)
        tags.append((caption, (int(xs.min()), max(14, int(ys.min()) - 4)), color))
        detections.append({**detection, "id": index, "pixels": len(xs), "cx": round(cx, 1), "cy": round(cy, 1),
                           "filled_holes": holes, "filled_pixels": added,
                           "color": "#%02x%02x%02x" % tuple(reversed(color))})
    for caption, (x, y), color in tags:
        size, _ = cv2.getTextSize(caption, cv2.FONT_HERSHEY_SIMPLEX, .45, 1)
        corner = (max(0, min(x, w - size[0] - 2)), y)
        cv2.putText(frame, caption, corner, cv2.FONT_HERSHEY_SIMPLEX, .45, (12, 12, 12), 3, cv2.LINE_AA)
        cv2.putText(frame, caption, corner, cv2.FONT_HERSHEY_SIMPLEX, .45, color, 1, cv2.LINE_AA)
    publish_preview(channel, frame)
    primary = detections[0] if detections else {}
    hits = primary.get("pixels", 0)
    cx, cy = primary_center if primary_center else (None, None)
    return {"source": "text", "camera": camera, "processor": "npu", "model_size": 336,
            "coordinates": "mask" if hits else None, "fallback": [], **info,
            "conf": options["conf"], "pixels": hits, "width": w, "height": h,
            "label": primary.get("label", info["label"]), "score": primary.get("score", info["score"]),
            "detections": detections, "fill_holes": fill, "max_hole_area": limit,
            "cx": primary.get("cx"), "cy": primary.get("cy"),
            "x": .35 + .3 * cx / w if hits else None, "y": .14 + .22 * cy / h if hits else None}


def main():
    if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() == 1:
        return
    if sys.argv[1] == "--infer":
        return infer()
    if sys.argv[1] == "--text-worker":
        return serve_text()
    worker = TextWorker()
    channel = socket.socket(fileno=int(sys.argv[1]))
    channel.settimeout(.75)

    def send(kind, **fields):
        packet = json.dumps({"kind": kind, **fields}, allow_nan=False).encode()
        channel.sendall(packet)

    send("ready")
    while True:
        try:
            message = channel.recv(4096)
        except socket.timeout:
            send("ping")
            continue
        if not message:
            worker.close()
            return
        try:
            if message.startswith(b"{"):
                result = text_sample(channel, send, worker, json.loads(message))
            elif message in (b"sam", b"auto", b"no_npu"):
                worker.close()
                result = sample(channel, send, message.decode("ascii"))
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
