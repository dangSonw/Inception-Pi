"""Local Orange Pi 4 Pro sensor calibration. Default command validates only."""
import argparse
from contextlib import ExitStack
import ctypes
import json
import math
import os
from pathlib import Path
import signal
import sys
import time

from .calibration import ROOT, MEASURED, VirtualRig, simulation_settings
from .homing import AXES, INPUTS, HOME, FAR, Calibrator, Fault, save_measurement
from .plant import load_config

# Physical header -> Linux GPIO bank number from this Orange Pi 4 Pro.
# GPIO 352 is the base of the secondary PL bank, not a character-device offset.
HEADER = {3:35, 5:34, 7:356, 8:358, 10:359, 11:361, 12:360, 13:364, 15:329,
          16:357, 18:354, 19:130, 21:131, 22:119, 23:129, 24:140, 26:132,
          27:37, 28:36, 29:96, 31:97, 32:101, 33:98, 35:99, 36:102, 37:100,
          38:103, 40:365}


def pin_map(cfg, inputs_only=False):
    pins = {name:cfg["inputs"][name] for name in INPUTS}
    if not inputs_only:
        pins["enable"] = cfg["enable"]
        for a in AXES:
            for sig in ("step","dir"):
                pins[a + "_" + sig] = cfg["axes"][a][sig]
    missing = [k for k,p in pins.items() if type(p) is not int or abs(p) not in HEADER]
    if missing:
        raise Fault("Thiếu hoặc sai chân vật lý · " + ", ".join(missing))
    if len(set(map(abs,pins.values()))) != len(pins):
        raise Fault("Trùng chân vật lý")
    return pins


def real_config(path):
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["steps_per_mm"] = {a:cfg["axes"][a]["steps_per_mm"] for a in AXES}
    return cfg


def checked(result, func, args):
    if result < 0:
        err = ctypes.get_errno()
        raise OSError(err, func.__name__ + " · " + os.strerror(err))
    return result


class GPIO:
    def __init__(self, pins, stack):
        if b"xunlong,orangepi-4-pro" not in Path("/proc/device-tree/compatible").read_bytes().split(b"\0"):
            raise Fault("Cần Orange Pi 4 Pro")
        self.lib = ctypes.CDLL(str(ROOT/".run/motion/gpio_lines.so"), use_errno=True)
        for name, count in (("claim",4), ("level",1), ("output_level",2)):
            func = getattr(self.lib, name)
            func.argtypes = [ctypes.c_int]*count
            func.errcheck = checked
        self.lines = {}
        self.dir = {}
        for key, pin in pins.items():
            number = HEADER[abs(pin)]
            chip = int(number >= 352)
            try:
                fd = self.lib.claim(chip, number-352*chip, int(key not in INPUTS), int(pin < 0))
            except OSError as exc:
                raise Fault(f"{key} · chân {abs(pin)} · {exc}") from exc
            stack.callback(os.close, fd)
            self.lines[key] = fd
        if "enable" in self.lines:
            stack.callback(self.write, "enable", False)

    def read(self):
        return {key for key in INPUTS if self.lib.level(self.lines[key])}

    def write(self, key, value):
        self.lib.output_level(self.lines[key], int(value))

    def select(self, i):
        self.dir.pop(i, None)

    def wait(self, seconds):
        time.sleep(seconds)

    def pulse(self, i, direction, period):
        axis = AXES[i]
        if self.dir.get(i) != direction:
            self.write(axis+"_dir", direction > 0)
            self.dir[i] = direction
            time.sleep(.0001)
        inputs = self.read()
        if inputs & {"estop","collision"}:
            raise Fault("Bảo vệ tác động")
        toward_home = direction == (1 if i == 3 else -1)
        if (HOME[i] if toward_home else FAR[i]) in inputs:
            raise Fault("Cảm biến đổi mức ngay trước xung")
        pin = axis+"_step"
        start = time.monotonic()
        try:
            self.write(pin, True)
            time.sleep(.00002)
        finally:
            self.write(pin, False)
        # Any late cycle extends time rather than causing a catch-up burst.
        delay = max(.00005, start + max(.0005,period) - time.monotonic())
        time.sleep(delay)


def stop(signum, frame):
    raise Fault("Đã dừng theo tín hiệu " + str(signum))


def hardware(args, cfg):
    import fcntl
    pins = pin_map(cfg, args.inputs)
    if not args.inputs:
        Calibrator(None, cfg)
        if args.check:
            print("Sơ đồ hợp lệ. Chưa mở GPIO.")
            return
    with ExitStack() as stack:
        lock = stack.enter_context((ROOT/".run/supervisor.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        io = GPIO(pins, stack)
        if args.inputs:
            for k in range(30):
                print(", ".join(sorted(io.read())) or "OFF", flush=True)
                time.sleep(.25)
            return
        cal = Calibrator(io, cfg)
        if io.read() & {"estop","collision"}:
            raise Fault("Bảo vệ đang tác động")
        io.write("enable",True)
        io.wait(.05)
        result = cal.run()
        if args.target:
            axis, distance = args.target
            cal.move_to(axis,float(distance))
        io.write("enable",False)
        result.update(source="gpio", time=time.time())
        save_measurement(MEASURED, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="validate, no GPIO")
    group.add_argument("--virtual", action="store_true", help="simulated switches, no GPIO")
    group.add_argument("--inputs", action="store_true", help="sample only input pins")
    group.add_argument("--measure",action="store_true", help="enable drivers and seek hardware sensors")
    ap.add_argument("--config",type=Path,default=ROOT/"firmware/axis_io.json")
    ap.add_argument("--target", nargs=2, metavar=("AXIS","MM"))
    args = ap.parse_args()
    if args.target and not (args.measure or args.virtual):
        ap.error("--target requires --measure or --virtual")
    if args.target and (args.target[0] not in AXES or not math.isfinite(float(args.target[1]))):
        ap.error("Invalid target")
    if args.virtual:
        cfg = load_config()
        span = {a:v+6 for a,v in cfg["travel_mm"].items()}
        params = simulation_settings(cfg)
        io = VirtualRig(params,span)
        cal = Calibrator(io, params)
        result = cal.run()
        if args.target:
            cal.move_to(args.target[0],float(args.target[1]))
        print(json.dumps({"mode":"virtual","measurement":result,"position_steps":cal.pos},indent=2))
        return
    args.check = not (args.inputs or args.measure)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    if hasattr(signal,"SIGHUP"):
        signal.signal(signal.SIGHUP,stop)
    hardware(args,real_config(args.config))


if __name__ == "__main__":
    try:
        main()
    except (Fault, KeyError, TypeError, ValueError, OSError) as exc:
        sys.exit("Dừng · " + str(exc))
