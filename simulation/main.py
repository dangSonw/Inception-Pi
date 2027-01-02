"""HTTP entry point shared by standalone tests and WS_SIM_ONLY Pi Control."""
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import threading
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulation.plant import HERE, RUN, load_config
from simulation.workers import Runtime

TOKEN = secrets.token_urlsafe(32)
STATIC = {"/" + p.name: (p, "text/javascript; charset=utf-8") for p in HERE.glob("*.js")}
STATIC.update({"/parts/" + p.name: (p, "model/stl") for p in (HERE / "parts").glob("*.STL")})
STATIC.update({"/fonts/" + p.name: (p, "font/woff2") for p in (HERE / "fonts").glob("*.woff2")})
STATIC["/style.css"] = (HERE / "style.css", "text/css; charset=utf-8")
STATIC["/hardware.css"] = (HERE / "hardware.css", "text/css; charset=utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, code, body, content_type="text/plain; charset=utf-8"):
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def reply(self, data, code=200):
        self.send_body(code, json.dumps(data, ensure_ascii=False, allow_nan=False,
                                        separators=(",", ":")).encode(), "application/json")

    def valid_host(self):
        allowed = getattr(self.server, "allowed_hosts", {"127.0.0.1", "localhost"})
        try:
            host = urlsplit("//" + self.headers.get("Host", "")).hostname
            return bool(host) and host.split("%")[0] in allowed
        except ValueError:
            return False

    def do_GET(self):
        if not self.valid_host():
            self.send_body(403, b"Forbidden")
            return
        path = urlsplit(self.path).path
        runtime = self.server.runtime
        if path == "/api/status":
            self.reply(runtime.snapshot())
        elif path in ("/", "/index.html"):
            page = (HERE / ("hardware.html" if getattr(runtime, "hardware", False) else "index.html")).read_text(encoding="utf-8")
            self.send_body(200, page.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
        elif path in ("/preview.jpg", "/usb-preview.jpg") and self.server.server_address[0] != "127.0.0.1":
            self.send_body(403, b"Local preview only")
        elif path == "/preview.jpg" and (jpeg := runtime.preview):
            self.send_body(200, jpeg, "image/jpeg")
        elif path == "/usb-preview.jpg" and (jpeg := runtime.control.camera.preview):
            self.send_body(200, jpeg, "image/jpeg")
        elif path in STATIC and STATIC[path][0].is_file():
            file, mime = STATIC[path]
            self.send_body(200, file.read_bytes(), mime)
        else:
            self.send_body(404, b"Not found")

    def do_POST(self):
        if (not self.valid_host() or self.path != "/api/action" or not secrets.compare_digest(
                self.headers.get("X-Simulation-Token", "").encode(), TOKEN.encode())):
            self.reply({"error": "Hãy tải lại trang để kết nối phiên mới"}, 403)
            return
        runtime = self.server.runtime
        if getattr(runtime, "hardware", False) and self.server.server_address[0] != "127.0.0.1":
            self.reply({"error": "Điều khiển GPIO qua cổng loopback của Pi"}, 403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError("Kích thước lệnh không hợp lệ")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict) or not isinstance(data.get("action"), str):
                raise ValueError("Thiếu lệnh")
            if (data["action"] in ("scan", "cycle", "step") and data.get("source", "auto") in ("auto", "text")
                    and self.server.server_address[0] != "127.0.0.1"):
                raise ValueError("Dùng cổng loopback của Pi để chụp camera")
            if (data["action"].startswith(("commission_", "usb_")) or data["action"] == "configure_io"
                ) and self.server.server_address[0] != "127.0.0.1":
                raise ValueError("Dùng trang cổng loopback của Pi để hiệu chuẩn")
            # Metrics, camera and status requests can hold runtime.lock.
            if data["action"] == "stop":
                session = runtime.control.session
                if session is not None:
                    session.cancel.set()
            with runtime.lock:
                if runtime.closed:
                    raise ValueError("Đang dừng máy chủ")
                runtime.control.command(data)
            self.reply({"ok": True})
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.reply({"error": str(exc)}, 400)


def main(control_server_factory=None, hardware=False):
    RUN.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUN / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stopped = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stopped.set())
        runtime = Runtime(load_config(), hardware=hardware)
        if runtime.unix:
            threading.Thread(target=runtime.unix.serve_forever, daemon=True).start()
        active = []
        try:
            if control_server_factory:
                servers = control_server_factory()
            else:
                port = int(os.environ.get("SIM_PORT", "8081"))
                servers = [ThreadingHTTPServer(("127.0.0.1", port), Handler)]
            runtime.monitor()
            for server in servers:
                server.runtime = runtime
                threading.Thread(target=server.serve_forever, daemon=True).start()
                active.append(server)
                print("GPIO" if hardware else "Simulation", "listening on", server.server_address, flush=True)
            while not stopped.wait(.05):
                runtime.monitor()
        finally:
            runtime.close()
            for server in active:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    main()
