"""Run the text detector in its own Python environment."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TEXT_NPU = ROOT / "sam31/text-npu"
TEXT_STAGES = tuple(f"text{start:02d}_{start+4:02d}" for start in range(0, 24, 4))
SEMANTIC_NPU = ROOT / "sam31/semantic-npu"


def text_npu_files():
    return all((TEXT_NPU / (stage + suffix)).is_file()
               for stage in TEXT_STAGES for suffix in (".nb", ".json"))


def semantic_available(*stages):
    return all((SEMANTIC_NPU / (stage + suffix)).is_file()
               for stage in stages for suffix in (".nb", ".json"))


class TextWorker:
    def __init__(self):
        self.process = None

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        process.stdin.close()
        if process.poll() is None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()

    def predict(self, frame, options):
        import cv2
        import numpy as np

        if self.process is None or self.process.poll() is not None:
            self.close()
            python = ROOT / ".run/sam-text/bin/python"
            self.process = subprocess.Popen(
                [str(python), "-B", str(Path(__file__).with_name("vision.py")), "--text-worker"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT,
            )
        ok, encoded = cv2.imencode(".png", frame)
        if not ok:
            raise ValueError("Không mã hóa được ảnh SAM")
        process = self.process
        try:
            process.stdin.write(json.dumps({**options, "bytes": encoded.nbytes}).encode() + b"\n")
            process.stdin.write(encoded.tobytes())
            process.stdin.flush()
            reply = process.stdout.readline()
            if not reply:
                raise ValueError("Tiến trình SAM văn bản đã thoát")
            info = json.loads(reply)
            if "error" in info:
                raise ValueError(info["error"])
            detections = info.pop("detections")
            height, width = frame.shape[:2]
            stride = (height * width + 7) // 8
            size = stride * len(detections)
            raw = process.stdout.read(size)
            if len(raw) != size:
                raise ValueError("Mặt nạ SAM văn bản bị thiếu")
        except (OSError, ValueError):
            self.close()
            raise
        packed = np.frombuffer(raw, np.uint8).reshape(len(detections), stride)
        masks = np.unpackbits(packed, axis=1, count=height * width).reshape(-1, height, width).view(np.bool_)
        return list(zip(detections, masks)), info


def serve_text():
    # Keep model logs on stderr and reserve the pipe for reply metadata and masks.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    from simulation.text_sam import Segmenter, cv2, np

    model = None
    profile = None
    try:
        for line in sys.stdin.buffer:
            data = json.loads(line)
            try:
                raw = sys.stdin.buffer.read(data["bytes"])
                frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    raise ValueError("Ảnh SAM văn bản không hợp lệ")
                if model is None:
                    stages = ()
                    if semantic_available("neck", "ground", "mask"):
                        stages = ("neck", "ground", "mask")
                    elif semantic_available("neck", "fusion", "decoder", "mask"):
                        stages = ("neck", "fusion", "decoder", "mask")
                    elif semantic_available("neck"):
                        stages = ("neck",) + tuple(stage for stage in ("fusion", "mask") if semantic_available(stage))
                    model = Segmenter(size=336, npu=True, text_npu=True,
                                      semantic_folder=SEMANTIC_NPU if stages else None,
                                      semantic_stages=stages)
                    profile = "vip_" + ("_".join(stages) if stages else "encoders")
                instances, info = model.predict_instances(frame, data["prompts"], data["conf"])
                info["profile"] = profile
                info["detections"] = [{"score": score, "label": label} for score, label, _ in instances]
                output.write(json.dumps(info, allow_nan=False).encode() + b"\n")
                for _, _, mask in instances:
                    output.write(np.packbits(mask).tobytes())
            except Exception as exc:
                output.write(json.dumps({"error": str(exc)[:300]}).encode() + b"\n")
            output.flush()
    finally:
        if model is not None:
            model.close()
        output.close()
