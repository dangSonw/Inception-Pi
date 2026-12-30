"""Read-only Linux memory and block-device monitoring."""
from collections import deque
import os
from pathlib import Path
import shutil
import time

from protocol import ROOT

MIB = 1024 ** 2
GIB = 1024 ** 3


def numbers(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        key, sep, value = line.partition(":")
        if sep:
            try:
                out[key] = int(value.split()[0])
            except (IndexError, ValueError):
                pass
    return out


def disk_device():
    try:
        dev = os.stat(ROOT).st_dev
        path = Path(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
        return path.parent if (path / "partition").exists() else path
    except OSError:
        return None


def process_sample(pid):
    try:
        status = numbers(f"/proc/{pid}/status")
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        io = None
        try:
            values = numbers(f"/proc/{pid}/io")
            io = {k: values[k] for k in ("read_bytes", "write_bytes") if k in values}
        except OSError:
            pass
        return {"rss": status.get("VmRSS", 0) * 1024,
                "swap": status.get("VmSwap", 0) * 1024,
                "ticks": int(stat[11]) + int(stat[12]), "start": int(stat[19]), "io": io}
    except (OSError, ValueError, IndexError):
        return None


class Metrics:
    def __init__(self):
        self.disk = disk_device()
        self.hz = os.sysconf("SC_CLK_TCK")
        self.previous = {}
        self.disk_previous = None
        self.health_at = 0
        self.health = {}
        self.history = deque(maxlen=90)
        self.current = {}
        self.sample_at = 0
        self.total_read = self.total_write = 0

    def read_health(self):
        if not self.disk:
            return {}
        result = {}
        for key in ("life_time", "pre_eol_info", "type"):
            try:
                result[key] = (self.disk / "device" / key).read_text().strip()
            except OSError:
                result[key] = None
        return result

    def sample(self, pids):
        now = time.monotonic()
        if now - self.sample_at < 2:
            return
        self.sample_at = now
        mem = numbers("/proc/meminfo")
        total = mem["MemTotal"] * 1024
        available = mem.get("MemAvailable", mem.get("MemFree", 0)) * 1024
        swap = (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) * 1024
        processes = {}
        previous = {}
        for name, pid in pids.items():
            row = process_sample(pid)
            if row is None:
                continue
            key = (pid, row["start"])
            old = self.previous.get(key)
            cpu = None if not old or now <= old[0] else max(0, (row["ticks"] - old[1]) / self.hz / (now - old[0]) * 100)
            previous[key] = (now, row["ticks"])
            processes[name] = {"pid": pid, "rss": row["rss"], "swap": row["swap"],
                               "cpu": round(cpu, 1) if cpu is not None else None, "io": row["io"]}
        self.previous = previous
        read_rate = write_rate = None
        if self.disk:
            try:
                stat = list(map(int, (self.disk / "stat").read_text().split()))
                read, write = stat[2] * 512, stat[6] * 512
                if self.disk_previous:
                    t, r, w = self.disk_previous
                    if read >= r and write >= w and now > t:
                        read_rate, write_rate = (read-r)/(now-t), (write-w)/(now-t)
                        self.total_read += read-r
                        self.total_write += write-w
                self.disk_previous = (now, read, write)
            except (OSError, ValueError, IndexError):
                self.disk_previous = None
        usage = shutil.disk_usage(ROOT)
        if now - self.health_at >= 60 or not self.health:
            self.health = self.read_health()
            self.health_at = now
        warnings = []
        if available < max(512*MIB, total*0.10):
            warnings.append("RAM khả dụng thấp")
        if usage.free < max(GIB, usage.total*0.10):
            warnings.append("Dung lượng lưu trữ thấp")
        try:
            life = [int(x, 16) for x in (self.health.get("life_time") or "").split()]
            if any(x >= 9 for x in life):
                warnings.append("Ước tính tuổi thọ lưu trữ ở mức cao")
            if int(self.health.get("pre_eol_info") or "0", 16) in (2, 3):
                warnings.append("Thiết bị báo dự phòng khối thấp")
        except ValueError:
            pass
        self.history.append({"time": int(time.time()), "memory": total-available,
                             "read": read_rate, "write": write_rate})
        self.current = {"memory": {"total": total, "available": available, "used": total-available,
                                   "swap": swap, "cached": mem.get("Cached", 0)*1024,
                                   "dirty": mem.get("Dirty", 0)*1024},
                        "disk": {"device": self.disk.name if self.disk else None,
                                 "total": usage.total, "free": usage.free,
                                 "read_rate": read_rate, "write_rate": write_rate,
                                 "read_total": self.total_read, "write_total": self.total_write,
                                 "health": self.health},
                        "processes": processes, "warnings": warnings}

    def snapshot(self):
        return {**self.current, "history": list(self.history)}
