"""HTTP interface for the Pi supervisor."""
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor import Supervisor

PORT = int(os.environ.get("WEB_PORT", "8080"))
TOKEN = secrets.token_urlsafe(32)
INDEX = Path(__file__).with_name("index.html")


def handler(supervisor):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, content_type):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def valid_host(self):
            try:
                host = urlsplit("//" + self.headers.get("Host", "")).hostname
                return bool(host) and host.split("%")[0] in self.server.allowed_hosts
            except ValueError:
                return False

        def do_GET(self):
            if not self.valid_host():
                self.reply(403, b"Forbidden", "text/plain")
                return
            path = urlsplit(self.path).path
            if path == "/":
                self.reply(200, INDEX.read_text().replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
            elif path == "/api/session":
                self.reply(200, json.dumps({"token": TOKEN}).encode(), "application/json")
            elif path == "/api/status":
                self.reply(200, json.dumps(supervisor.status()).encode(), "application/json")
            elif path == "/preview.jpg":
                ident = parse_qs(urlsplit(self.path).query).get("viewer", [""])[0]
                image = supervisor.preview_for(ident)
                if image is None:
                    self.reply(404, b"No active preview", "text/plain")
                else:
                    self.reply(200, image, "image/jpeg")
            else:
                self.reply(404, b"Not found", "text/plain")

        def do_POST(self):
            if (not self.valid_host() or self.path != "/api/action"
                    or not secrets.compare_digest(self.headers.get("X-Local-Token", ""), TOKEN)):
                self.reply(403, b"Forbidden", "text/plain")
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError("Invalid request size")
                data = json.loads(self.rfile.read(size))
                action = data["action"]
                if action == "viewer":
                    supervisor.viewer(data["id"], data["visible"])
                elif action == "box":
                    supervisor.set_box(data["box"])
                elif action in ("start", "stop", "restart", "test", "arm", "disarm", "camera_on", "camera_off"):
                    supervisor.commands.put(action)
                else:
                    raise ValueError("Unknown action")
                self.reply(200, b'{"ok":true}', "application/json")
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(400, json.dumps({"error": str(exc)}).encode(), "application/json")
    return Handler


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def verify_request(self, request, client_address):
        try:
            peer = ipaddress.ip_address(client_address[0].split("%")[0])
            return peer.is_loopback or any(peer in net for net in self.peers)
        except ValueError:
            return False


class WebServer6(WebServer):
    address_family = socket.AF_INET6


def web_servers(supervisor, handler_factory=handler):
    config_path = Path(__file__).with_name("network.json")
    config = json.loads(config_path.read_text()) if config_path.exists() else {}
    peers = [ipaddress.ip_network(x.strip(), strict=False)
             for x in os.environ.get("WEB_PEERS", ",".join(config.get("peers", []))).split(",") if x.strip()]
    configs = [(WebServer, ("127.0.0.1", PORT), {"localhost", "127.0.0.1"})]
    ipv4 = os.environ.get("WEB_IPV4", config.get("ipv4"))
    if ipv4:
        configs.append((WebServer, (ipv4, PORT), {ipv4}))
    ipv6 = os.environ.get("WEB_IPV6", config.get("ipv6"))
    if ipv6:
        address, interface = ipv6.rsplit("%", 1)
        hosts = {address}
        if config.get("literal_host"):
            hosts.add(config["literal_host"].lower())
        configs.append((WebServer6, (address, PORT, 0, socket.if_nametoindex(interface)), hosts))
    servers = []
    try:
        for cls, address, hosts in configs:
            server = cls(address, handler_factory(supervisor))
            server.peers, server.allowed_hosts = peers, hosts
            servers.append(server)
        return servers
    except BaseException:
        for server in servers:
            server.server_close()
        raise


def main():
    hardware = os.environ.get("WS_GPIO_ONLY") == "1"
    if hardware or os.environ.get("WS_SIM_ONLY") == "1":
        from simulation.main import main as simulation_main, Handler as SimulationHandler
        simulation_main(control_server_factory=lambda: web_servers(None, lambda _: SimulationHandler),
                        hardware=hardware)
        return
    supervisor = Supervisor()
    servers = web_servers(supervisor)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: setattr(supervisor, "stopping", True))
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Control UI listening on {server.server_address}", flush=True)
    try:
        supervisor.run()
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
