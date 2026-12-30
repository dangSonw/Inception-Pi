"""Process supervision, demand-driven camera and bounded in-memory telemetry."""
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque

from protocol import ROOT, RUN, EVENTS, FIRMWARE, PREVIEW_CONTROL, replace_file, send_firmware, set_preview_demand
from metrics import Metrics
from memory_guard import MemoryGuard

TEMP_ROOT = RUN / "tmp"
MARKER = "ws-sam31-worker-v1"
VIEW_TTL = 8


def clean_worker_dirs():
    TEMP_ROOT.mkdir(mode=0o700, exist_ok=True)
    for path in TEMP_ROOT.iterdir():
        marker = path / ".owned-by-ws"
        if (path.name.startswith("worker-") and not path.is_symlink() and path.is_dir()
                and path.stat().st_uid == os.getuid() and not marker.is_symlink()
                and marker.is_file() and marker.read_text() == MARKER):
            shutil.rmtree(path)


def worker_temp():
    clean_worker_dirs()
    path = Path(tempfile.mkdtemp(prefix="worker-", dir=TEMP_ROOT))
    (path / ".owned-by-ws").write_text(MARKER)
    return path


def cpu_groups():
    allowed = sorted(os.sched_getaffinity(0))
    def capacity(cpu):
        try:
            return int(Path(f"/sys/devices/system/cpu/cpu{cpu}/cpu_capacity").read_text())
        except (OSError, ValueError):
            return 0
    values = [capacity(cpu) for cpu in allowed]
    high = [cpu for cpu, value in zip(allowed, values) if value == max(values)]
    low = [cpu for cpu in allowed if cpu not in high]
    if not low:
        low, high = allowed[:1], allowed[1:] or allowed
    return high, low


class Supervisor:
    def __init__(self):
        RUN.mkdir(mode=0o700, exist_ok=True)
        RUN.chmod(0o700)
        self.lockfile = (RUN / "supervisor.lock").open("a")
        fcntl.flock(self.lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        clean_worker_dirs()
        for name in (EVENTS, FIRMWARE):
            Path(name).unlink(missing_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(EVENTS)
        self.sock.settimeout(0.1)
        self.high, self.low = cpu_groups()
        self.web_cpu = self.low[1] if len(self.low) > 1 else self.low[0]
        os.sched_setaffinity(0, {self.web_cpu})
        self.commands = queue.Queue()
        self.lock = threading.RLock()
        self.lines, self.events = deque(maxlen=250), deque(maxlen=160)
        self.viewers = {}
        self.processes = {}
        self.metrics = Metrics()
        self.guard = MemoryGuard()
        self.guard_sample = 0
        self.desired, self.requested, self.stopping = True, True, False
        self.state, self.stage = "starting", "camera_idle"
        self.result, self.firmware = {}, {}
        self.preview_data, self.preview_seq, self.preview_bytes = None, 0, 0
        self.session = None
        self.last_main = self.last_fw = self.last_ping = self.last_result = 0.0
        self.last_error = ""
        self.restarts = 0
        self.next_fw = self.next_main = self.last_demand = 0.0
        self.log = logging.getLogger("ws")
        self.log.setLevel(logging.INFO)
        handler = RotatingFileHandler(RUN / "control.log", maxBytes=1_000_000, backupCount=3)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.log.addHandler(handler)
        camera_config = RUN / "camera.json"
        if camera_config.exists():
            try:
                enabled = json.loads(camera_config.read_text())["enabled"]
                if type(enabled) is not bool:
                    raise ValueError("Invalid camera setting")
                self.requested = enabled
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.requested = False
                self.fail(f"Camera setting invalid; camera remains off: {exc}")

    def write_log(self, message):
        with self.lock:
            self.lines.append(time.strftime("%H:%M:%S ") + message)
            self.log.info(message)

    def fail(self, message):
        self.last_error = message
        self.write_log("ERROR " + message)

    def read_output(self, name, pipe):
        try:
            for line in pipe:
                self.write_log(f"{name}: {line.rstrip()}")
        finally:
            pipe.close()

    def spawn(self, name, cmd, env=None):
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1,
                             start_new_session=True)
        with self.lock:
            self.processes[name] = p
        threading.Thread(target=self.read_output, args=(name, p.stdout), daemon=True).start()
        self.write_log(f"Started {name} PID {p.pid}")

    def start_fw(self):
        binary, source = ROOT / "firmware/main", ROOT / "firmware/main.c"
        if not binary.exists() or binary.stat().st_mtime < source.stat().st_mtime:
            self.write_log("Building firmware")
            temp = binary.with_name("main.build")
            subprocess.run(["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                            str(source), "-o", str(temp)], check=True, timeout=30)
            temp.replace(binary)
        Path(FIRMWARE).unlink(missing_ok=True)
        self.last_fw = time.monotonic()
        self.spawn("firmware", ["taskset", "-c", str(self.low[0]), str(binary)])
        self.state, self.stage = "running", "camera_idle"

    def start_main(self):
        self.session = secrets.token_hex(16)
        self.last_demand, self.preview_seq, self.preview_data = 0.0, 0, None
        env = os.environ.copy()
        env.update({"TMPDIR": str(worker_temp()), "WS_SESSION": self.session,
                    "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1",
                    "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        self.last_main = time.monotonic()
        self.stage = "model_init"
        self.spawn("main", ["taskset", "-c", ",".join(map(str, self.high)),
                            sys.executable, "-u", str(ROOT / "main.py")], env)

    def terminate(self, name):
        with self.lock:
            p = self.processes.pop(name, None)
        if not p:
            return
        if p.poll() is None:
            p.terminate()
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.write_log(f"{name} did not stop; killing PID {p.pid}")
            p.kill()
            p.wait()

    def stop_main(self):
        self.session = None
        try:
            send_firmware("STOP")
        except OSError:
            pass
        self.terminate("main")
        Path(PREVIEW_CONTROL).unlink(missing_ok=True)
        with self.lock:
            self.result, self.preview_data = {}, None
            self.last_result = 0
        clean_worker_dirs()
        self.stage = "camera_idle"

    def stop_all(self):
        self.stop_main()
        self.terminate("firmware")
        Path(FIRMWARE).unlink(missing_ok=True)
        self.firmware = {}

    def viewer(self, ident, visible):
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident) or type(visible) is not bool:
            raise ValueError("Invalid viewer")
        with self.lock:
            if visible:
                if ident not in self.viewers and len(self.viewers) >= 32:
                    raise ValueError("Too many viewers")
                self.viewers[ident] = time.monotonic()
            else:
                self.viewers.pop(ident, None)

    def viewer_count(self):
        with self.lock:
            now = time.monotonic()
            self.viewers = {k: t for k, t in self.viewers.items() if now-t < VIEW_TTL}
            return len(self.viewers)

    def preview_for(self, ident):
        with self.lock:
            t = self.viewers.get(ident, 0)
            if (time.monotonic()-t < VIEW_TTL and self.requested
                    and self.desired and self.session and self.preview_data):
                return self.preview_data
        return None

    def receive(self, packet):
        if packet[:1] == b"J":
            if len(packet) < 36:
                return
            session = packet[1:33].decode("ascii", errors="ignore")
            with self.lock:
                if session == self.session and self.requested and self.viewer_count():
                    self.preview_data = packet[33:]
                    self.preview_seq += 1
                    self.preview_bytes += len(packet)-33
            return
        data = json.loads(packet)
        if not isinstance(data, dict):
            return
        source, kind = data.get("source"), data.get("kind")
        if source == "main" and data.pop("session", None) != self.session:
            return
        now = time.monotonic()
        with self.lock:
            if not (source == "firmware" and kind == "status"):
                self.events.append({"time": time.strftime("%H:%M:%S"), **data})
            if source == "main":
                self.last_main = now
                if kind == "stage":
                    self.stage = data.get("stage", "?")
                elif kind == "result":
                    self.result, self.stage, self.last_result = data, "published", now
                    self.restarts = 0
                elif kind == "error":
                    self.fail("main: " + str(data.get("message", "unknown error")))
            elif source == "firmware":
                self.last_fw, self.firmware = now, data
                if kind == "error":
                    self.fail("firmware: " + str(data.get("message", "unknown error")))
                elif kind not in ("status", "frame", "step_start", "step_done", "direction"):
                    self.write_log("firmware: " + str(data.get("message", kind)))

    def action(self, action):
        if action == "stop":
            self.desired = False
            self.stop_all()
            self.state, self.stage = "stopped", "stopped"
            self.write_log("Stopped by operator")
        elif action in ("start", "restart"):
            if action == "restart":
                self.stop_all()
            self.desired = True
            self.next_fw = self.next_main = 0
            self.write_log("Operator requested " + action)
        elif action in ("camera_on", "camera_off"):
            enabled = action == "camera_on"
            if enabled != self.requested:
                self.requested = enabled
                try:
                    replace_file(RUN / "camera.json", json.dumps({"enabled": enabled}).encode())
                except OSError as exc:
                    self.fail(f"Could not save camera setting: {exc}")
            self.next_main = 0
            self.write_log("Camera enabled" if self.requested else "Camera disabled")
            if not self.requested and "main" in self.processes:
                self.stop_main()
        elif action in ("test", "arm", "disarm"):
            if action == "arm" and (self.guard.active or not self.requested
                    or "main" not in self.processes or not self.result
                    or time.monotonic()-self.last_result > 15):
                self.fail("Cần kết quả camera mới trước khi cho phép chạy")
                return
            try:
                send_firmware({"test": "TEST", "arm": "ARM", "disarm": "STOP"}[action])
                self.write_log("Requested " + action)
            except OSError as exc:
                self.fail(f"Firmware command failed: {exc}")

    def main_failure(self, reason):
        self.fail(reason)
        self.stop_main()
        self.restarts += 1
        delay = min(30, 2 ** min(self.restarts-1, 5))
        self.next_main = time.monotonic() + delay
        self.stage = "retrying"
        self.write_log(f"Camera retry in {delay}s")

    def fw_failure(self, reason):
        self.fail(reason)
        self.stop_all()
        self.restarts += 1
        self.next_fw = time.monotonic() + min(30, 2 ** min(self.restarts-1, 5))
        self.state = "retrying"

    def tick(self):
        now = time.monotonic()
        viewers = self.viewer_count()
        if self.desired and "firmware" not in self.processes and now >= self.next_fw:
            try:
                self.start_fw()
            except (OSError, subprocess.SubprocessError) as exc:
                self.fw_failure(f"Firmware launch failed: {exc}")
        if "firmware" in self.processes:
            fw = self.processes["firmware"]
            if fw.poll() is not None:
                self.fw_failure(f"Firmware exited {fw.returncode}")
                return
            if now-self.last_ping >= 1:
                try:
                    send_firmware("PING")
                except OSError:
                    pass
                self.last_ping = now
            if now-self.last_fw > 8:
                self.fw_failure("Firmware heartbeat lost")
                return
        want = self.desired and self.requested and not self.guard.active and "firmware" in self.processes
        if not want and "main" in self.processes:
            self.stop_main()
            self.write_log("Camera idle, worker stopped")
        if self.guard.active and self.desired and self.requested:
            self.stage = "memory_hold"
        if want and "main" not in self.processes and now >= self.next_main:
            try:
                self.start_main()
            except (OSError, subprocess.SubprocessError) as exc:
                self.main_failure(f"Camera launch failed: {exc}")
        if "main" in self.processes:
            if now - self.last_demand >= 1 and self.session:
                try:
                    set_preview_demand(self.session, viewers > 0)
                except OSError:
                    pass
                self.last_demand = now
            p = self.processes["main"]
            limit = 300 if self.stage == "model_init" else 180 if self.stage == "inference" else 25
            if p.poll() is not None:
                self.main_failure(f"main exited with code {p.returncode}")
            elif now-self.last_main > limit:
                self.main_failure(f"main stalled in {self.stage}")
        pids = {"control": os.getpid(), **{k: p.pid for k, p in list(self.processes.items())}}
        with self.lock:
            try:
                self.metrics.sample(pids)
                if self.metrics.current and self.metrics.sample_at != self.guard_sample:
                    self.guard_sample = self.metrics.sample_at
                    mem = self.metrics.current["memory"]
                    change = self.guard.update(self.guard_sample, mem["available"], mem["total"])
                    if change is True:
                        self.write_log("Low memory: pausing vision")
                    elif change is False:
                        self.write_log("Memory recovered: vision may resume")
            except (OSError, ValueError, KeyError) as exc:
                if not self.metrics.current:
                    self.fail(f"Metrics unavailable: {exc}")

    def run(self):
        try:
            while not self.stopping:
                while True:
                    try:
                        self.action(self.commands.get_nowait())
                    except queue.Empty:
                        break
                self.tick()
                try:
                    self.receive(self.sock.recv(262144))
                except socket.timeout:
                    pass
                except (ValueError, UnicodeError) as exc:
                    self.write_log(f"Invalid event: {exc}")
        finally:
            self.desired = False
            self.stop_all()
            self.sock.close()
            Path(EVENTS).unlink(missing_ok=True)
            self.lockfile.close()

    def status(self):
        with self.lock:
            count = self.viewer_count()
            return {"state": self.state, "stage": self.stage, "main": self.result,
                    "firmware": self.firmware, "error": self.last_error, "restarts": self.restarts,
                    "cores": {"main": self.high, "firmware": self.low[0], "control": self.web_cpu},
                    "pids": {k: p.pid for k, p in list(self.processes.items())},
                    "camera": {"requested": self.requested, "active": "main" in self.processes,
                               "viewers": count, "paused_memory": self.guard.active and self.requested,
                               "preview_seq": self.preview_seq,
                               "preview_bytes": self.preview_bytes},
                    "metrics": self.metrics.snapshot(), "box": self.box(),
                    "log": list(self.lines), "events": list(self.events)}

    @staticmethod
    def box():
        path = RUN / "config.json"
        return json.loads(path.read_text())["box"] if path.exists() else [0.2, 0.2, 0.8, 0.8]

    @staticmethod
    def set_box(box):
        if (not isinstance(box, list) or len(box) != 4
            or not all(type(x) in (int, float) and math.isfinite(x) for x in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
            raise ValueError("Box must be [x1,y1,x2,y2] within 0..1")
        replace_file(RUN / "config.json", json.dumps({"box": box}).encode())
