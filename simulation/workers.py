"""Two supervised processes with independent CPU affinity and Unix IPC."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time

from control.supervisor import cpu_groups
from memory_guard import MemoryGuard
from metrics import Metrics
from .controller import Controller
from .plant import HERE, ROOT, RUN
from .text_vision import text_npu_files


@dataclass
class Worker:
    name: str
    cores: list
    process: subprocess.Popen | None = None
    state: str = "offline"
    last_seen: float = 0
    retry_at: float = 0
    restarts: int = 0
    failures: int = 0
    started: float = 0
    error: str = ""


class IOHandler(socketserver.StreamRequestHandler):
    def handle(self):
        runtime = self.server.runtime
        pid, _, _ = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        try:
            while line := self.rfile.readline(128):
                with runtime.lock:
                    worker = runtime.workers["io"]
                    if not worker.process or worker.process.pid != pid:
                        return
                    args = line.decode("ascii").split()
                    worker.last_seen = time.monotonic()
                    accepted = True
                    if args == ["READY"]:
                        runtime.online(worker)
                    elif args != ["PING"]:
                        accepted = runtime.control.feedback(args)
                self.wfile.write(b"OK\n" if accepted else b"BLOCK\n")
        except (OSError, ValueError, IndexError) as exc:
            with runtime.lock:
                runtime.disconnect_io(pid, str(exc))
        finally:
            with runtime.lock:
                runtime.disconnect_io(pid, "Mất kết nối I/O")


class UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def build_firmware():
    source = ROOT / "firmware/main.c"
    backend = ROOT / "firmware/simulation.c"
    binary = RUN / "firmware-simulation"
    if not binary.exists() or max(source.stat().st_mtime_ns, backend.stat().st_mtime_ns) > binary.stat().st_mtime_ns:
        temp = RUN / "firmware-simulation.build"
        subprocess.run(["gcc", "-DWS_SIMULATION", "-std=c11", "-O2", "-Wall", "-Wextra",
                        "-Werror", str(source), "-o", str(temp)], check=True, timeout=30)
        temp.replace(binary)
    return binary


class Runtime:
    def __init__(self, cfg, hardware=False):
        high, low = cpu_groups()
        self.web_cpu = low[1] if len(low) > 1 else low[0]
        os.sched_setaffinity(0, {self.web_cpu})
        self.lock = threading.RLock()
        self.hardware = hardware
        if hardware:
            from .hardware import HardwareController
            self.control = HardwareController(self, cfg)
            self.workers = {"vision": Worker("vision", high)}
        else:
            self.control = Controller(self, cfg)
            self.workers = {"io": Worker("io", low[:1]), "vision": Worker("vision", high)}
        self.metrics = Metrics()
        self.guard = MemoryGuard()
        self.npu_files = (Path("/dev/vipcore"), ROOT / "sam31/SAM 3.1 Quality.nb",
                          ROOT / "sam31/app/native.so")
        self.scanning = False
        self.preview = None
        self.preview_id = 0
        self.vision_channel = None
        self.unix = None
        if not hardware:
            self.binary = build_firmware()
            self.io_path, self.cmd_path = RUN / "io.sock", RUN / "firmware.sock"
            self.io_path.unlink(missing_ok=True)
            self.unix = UnixServer(str(self.io_path), IOHandler)
            self.unix.runtime = self
        self.closed = False

    @property
    def sam_available(self):
        return self.npu_ready and all((ROOT / "sam31/calibration" / name).is_file()
                                      for name in ("example.jpg", "example.json"))

    @property
    def text_available(self):
        return self.npu_ready and text_npu_files() and all(p.is_file() for p in (
            ROOT / ".run/sam-text/bin/python", ROOT / "sam31/sam3.1_multiplex.pt"))

    @property
    def npu_ready(self):
        return not self.guard.active and all(p.exists() for p in self.npu_files)

    def ready(self, name):
        worker = self.workers[name]
        return worker.process is not None and worker.state not in ("starting", "offline")

    def online(self, worker):
        worker.state = "ready"
        worker.error = ""
        self.control.note(f"{worker.name} · PID {worker.process.pid} sẵn sàng")
        if all(self.ready(name) for name in self.workers) and self.control.reason == "disconnected":
            self.control.reason, self.control.error = "ready", ""

    def spawn(self, worker):
        cmd = ["taskset", "-c", ",".join(map(str, worker.cores))]
        if worker.name == "io":
            cmd += [str(self.binary), str(self.io_path), str(self.cmd_path),
                    str(self.control.plant.cfg["step_interval_ms"])]
            worker.process = subprocess.Popen(cmd, cwd=ROOT)
        else:
            local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2")
            try:
                with peer:
                    cmd += [sys.executable, "-B", str(HERE / "vision.py"), str(peer.fileno())]
                    worker.process = subprocess.Popen(cmd, cwd=ROOT, env=env, pass_fds=(peer.fileno(),))
            except BaseException:
                local.close()
                raise
            local.setblocking(False)
            self.vision_channel = local
        worker.state = "starting"
        worker.started = worker.last_seen = time.monotonic()

    def terminate(self, worker):
        process, worker.process = worker.process, None
        worker.state = "offline"
        if worker.name == "vision":
            self.scanning = False
            self.preview = None
            if self.vision_channel:
                self.vision_channel.close()
                self.vision_channel = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=.4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)

    def restart(self, name, error=""):
        worker = self.workers[name]
        worker.restarts += 1
        worker.error = error
        message = f"{name} · {error or 'Reset theo yêu cầu'}"
        self.control.worker_lost(name, message)
        self.terminate(worker)
        worker.failures = min(worker.failures + 1, 6) if error else 0
        worker.retry_at = time.monotonic() + (.25 * 2 ** (worker.failures - 1) if error else 0)

    def disconnect_io(self, pid, error):
        process = self.workers["io"].process
        if not self.closed and process and process.pid == pid:
            self.restart("io", error)

    def send_io(self, command):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
                client.settimeout(.2)
                client.sendto(command.encode("ascii"), str(self.cmd_path))
        except OSError as exc:
            self.restart("io", str(exc))
            raise

    def cancel_scan(self):
        self.terminate(self.workers["vision"])

    def scan(self, source, text_options=None):
        if source == "auto" and not self.npu_ready:
            source = "no_npu"
        try:
            payload = json.dumps(text_options, ensure_ascii=False).encode() if source == "text" else source.encode("ascii")
            self.vision_channel.send(payload)
        except OSError as exc:
            self.restart("vision", str(exc))
            raise
        self.scanning = True
        self.preview = None
        worker = self.workers["vision"]
        worker.state, worker.last_seen = "scanning", time.monotonic()

    def receive_vision(self, worker):
        while True:
            try:
                data = self.vision_channel.recv(180000)
            except BlockingIOError:
                return
            if not data:
                raise OSError("Mất kết nối thị giác")
            worker.last_seen = time.monotonic()
            if data[:1] == b"J":
                if self.control.job == ("scan",):
                    self.preview = data[1:]
                    self.preview_id += 1
                continue
            event = json.loads(data)
            kind = event["kind"]
            if kind == "ready":
                self.online(worker)
            elif kind == "stage":
                worker.state = event["stage"]
                label = {"fixture": "Tọa độ mẫu", "image": "Đọc ảnh", "model_init": "Nạp SAM",
                         "capture": "Chụp camera USB",
                         "inference": "Suy luận NPU", "text_inference": "Suy luận SAM văn bản", "publish": "Đọc mặt nạ"}[worker.state]
                self.control.note("Thị giác · " + label)
            elif kind in ("result", "error"):
                self.scanning, worker.state = False, "ready"
                worker.error = event.get("message", "")
                self.control.vision_result(event.get("result"), worker.error)

    def monitor(self):
        with self.lock:
            if self.hardware:
                self.control.poll()
            now = time.monotonic()
            pids = {"control": os.getpid()}
            for name, worker in self.workers.items():
                try:
                    if worker.process is None:
                        if now >= worker.retry_at:
                            self.spawn(worker)
                        continue
                    code = worker.process.poll()
                    if code is not None:
                        raise OSError(f"Tiến trình thoát ({code})")
                    if name == "vision":
                        self.receive_vision(worker)
                    timeout = {"capture": 12, "model_init": 120, "inference": 120, "text_inference": 300}.get(worker.state, 5)
                    if now - worker.last_seen > timeout:
                        raise OSError("Quá hạn phản hồi")
                    if now - worker.started > 10:
                        worker.failures = 0
                    pids[name] = worker.process.pid
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                    self.restart(name, str(exc))
            previous = self.metrics.sample_at
            try:
                self.metrics.sample(pids)
                if previous != self.metrics.sample_at:
                    mem = self.metrics.current["memory"]
                    if self.guard.update(now, mem["available"], mem["total"]) and self.scanning:
                        self.restart("vision", "RAM khả dụng thấp")
            except (OSError, ValueError, KeyError) as exc:
                self.control.note(f"Đo tài nguyên · {exc}")

    def snapshot(self):
        with self.lock:
            status = self.control.snapshot()
            now = time.monotonic()
            rows = {"control": {"pid": os.getpid(), "cores": [self.web_cpu], "state": "ready"}}
            for name, worker in self.workers.items():
                rows[name] = {"pid": worker.process.pid if worker.process else None,
                              "state": worker.state, "cores": worker.cores, "error": worker.error,
                              "restarts": worker.restarts, "age_ms": int(1000 * (now - worker.last_seen))
                              if worker.last_seen else None}
            current = self.metrics.current
            for name, row in rows.items():
                sample = current.get("processes", {}).get(name, {})
                if row["pid"] == sample.get("pid"):
                    row.update(cpu=sample.get("cpu"), rss=sample.get("rss"))
            status.update(workers=rows, memory=current.get("memory"), sam_available=self.sam_available,
                          text_available=self.text_available, text_npu_available=self.text_available,
                          scanning=self.scanning, preview_id=self.preview_id if self.preview else None)
            return status

    def close(self):
        with self.lock:
            self.closed = True
            session = self.control.session
            if session:
                session.cancel.set()
            for worker in self.workers.values():
                self.terminate(worker)
        if session and session.thread.is_alive():
            session.thread.join()
        if self.hardware:
            self.control.close_inputs()
        if self.unix:
            self.unix.shutdown()
            self.unix.server_close()
            self.io_path.unlink(missing_ok=True)
            self.cmd_path.unlink(missing_ok=True)
