"""Local status, firmware and in-memory preview transport."""
import json
import os
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN = ROOT / ".run"
EVENTS = str(RUN / "events.sock")
FIRMWARE = str(RUN / "fw.sock")
PREVIEW_CONTROL = str(RUN / "preview-control.sock")
SESSION = os.environ.get("WS_SESSION", "")


def event(source, kind, **fields):
    if source == "main":
        fields["session"] = SESSION
    data = json.dumps({"source": source, "kind": kind, **fields},
                      separators=(",", ":"), allow_nan=False).encode()
    return send_event(data)


def send_event(data):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(data, EVENTS)
    except OSError:
        return False
    return True


def preview(jpeg):
    if len(SESSION) != 32 or len(jpeg) > 180000:
        return False
    return send_event(b"J" + SESSION.encode("ascii") + jpeg)


def set_preview_demand(session, enabled):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.sendto((session + str(int(enabled))).encode("ascii"), PREVIEW_CONTROL)


def send_firmware(message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.25)
        sock.sendto(message.encode("ascii"), FIRMWARE)


def replace_file(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, path)
