"""Discover USB capture nodes and verify a frame before saving a selection."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
SETTING = ROOT / ".run/motion/camera.json"


def devices():
    aliases = {}
    for kind in ("by-id", "by-path"):
        for link in sorted((Path("/dev/v4l") / kind).glob("*")):
            if link.is_symlink() and link.exists():
                aliases.setdefault(link.resolve(), str(link))
    found = []
    for entry in sorted(Path("/sys/class/video4linux").glob("video*")):
        node = Path("/dev") / entry.name
        if not node.exists() or not any(re.fullmatch(r"usb\d+", p) for p in entry.resolve().parts):
            continue
        path = aliases.get(node, str(node))
        try:
            name = (entry / "name").read_text().strip()
        except FileNotFoundError:
            continue
        found.append({"path": path, "node": str(node), "stable": path != str(node),
                      "name": name})
    return found


def saved_path():
    return json.loads(SETTING.read_text())["path"] if SETTING.is_file() else None


def camera_source():
    if "CAMERA_INDEX" in os.environ:
        return int(os.environ["CAMERA_INDEX"])
    return saved_path() or 0


def capture(path):
    import cv2

    camera = cv2.VideoCapture(path, cv2.CAP_V4L2)
    try:
        if not camera.isOpened():
            raise ValueError("Không mở được camera USB")
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        for _ in range(4):
            ok, frame = camera.read()
            if ok and frame is not None and frame.size:
                encoded, jpeg = cv2.imencode(".jpg", frame)
                if encoded:
                    return jpeg.tobytes()
        raise ValueError("Camera chưa trả về ảnh")
    finally:
        camera.release()


class CameraCheck:
    def __init__(self):
        self.scan = []
        self.selected = saved_path()
        self.state = "idle"
        self.error = ""
        self.preview = None
        self.version = 0

    def refresh(self):
        self.scan = devices()

    def test(self, path, save):
        if self.state == "busy":
            raise ValueError("Đang đọc ảnh")
        self.refresh()
        if path is None:
            choices = [d for d in self.scan if d["path"].endswith("video-index0")]
            if len(self.scan) == 1:
                choices = self.scan
            if len(choices) != 1:
                raise ValueError("Chọn một camera USB trong danh sách")
            path = choices[0]["path"]
        item = next((d for d in self.scan if d["path"] == path), None)
        if item is None:
            raise ValueError("Camera USB đã ngắt kết nối")
        if save and not item["stable"]:
            raise ValueError("Camera thiếu đường dẫn ổn định trong /dev/v4l")
        self.error, self.preview, self.state = "", None, "busy"
        threading.Thread(target=self.run, args=(path, save), daemon=True).start()

    def run(self, path, save):
        from .homing import save_measurement

        try:
            device = Path(path).stat().st_rdev
            result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), path],
                                    capture_output=True, timeout=8, check=True)
            if not result.stdout.startswith(b"\xff\xd8") or Path(path).stat().st_rdev != device:
                raise ValueError("Camera thay đổi hoặc ảnh không hợp lệ")
            if save:
                save_measurement(SETTING, {"path": path})
                self.selected = path
            self.preview = result.stdout
            self.version += 1
            self.state = "ready"
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            details = getattr(exc, "stderr", None)
            if isinstance(details, bytes):
                details = details.decode(errors="replace").strip().splitlines()[-1:]
            self.error = details[0] if details else str(exc)
            self.state = "failed"

    def snapshot(self):
        return {"devices": self.scan, "selected": self.selected, "state": self.state,
                "error": self.error, "preview": self.version if self.preview else None}


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(capture(sys.argv[1]))
    except Exception as exc:
        sys.exit(str(exc))
