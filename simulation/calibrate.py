"""Local Orange Pi 4 Pro sensor calibration. Default command validates only."""
import argparse
from contextlib import ExitStack
import ctypes
import json
import math
import os
from pathlib import Path
import select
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
SAVED_WIRING = ROOT / "axis_io.json"
LEGACY_WIRING = ROOT / ".run/motion/axis_io.json"
STEP_TEST_SETTINGS = {
    "test_steps": (64, 1, 1000),
    "test_speed": (80, 5, 500),
    "test_accel": (160, 10, 5000),
    "test_jerk": (800, 100, 50000),
    "test_pulse_us": (50, 10, 500),
}
SERVO_TEST_SETTINGS = {"servo_us": (1500, 1000, 2000)}


def wiring_path():
    for path in (SAVED_WIRING, LEGACY_WIRING):
        if path.is_file():
            return path
    return ROOT / "firmware/axis_io.json"


def pin_map(cfg, inputs_only=False):
    pins = {name:cfg["inputs"][name] for name in INPUTS}
    if inputs_only:
        pins = {name: pin for name, pin in pins.items() if pin is not None}
        if not pins:
            raise Fault("Lưu ít nhất một chân cảm biến trước")
    else:
        pins["enable"] = cfg["enable"]
        for a in AXES:
            for sig in ("step","dir"):
                pins[a + "_" + sig] = cfg["axes"][a][sig]
    missing = [k for k,p in pins.items() if type(p) is not int or abs(p) not in HEADER]
    if missing:
        raise Fault("Thiếu hoặc sai chân vật lý · " + ", ".join(missing))
    if len(set(map(abs,pins.values()))) != len(pins):
        raise Fault("Trùng chân vật lý")
    if not inputs_only and 15 in map(abs, pins.values()) and not cfg.get("pin15_verified"):
        raise Fault("Cần xác nhận tín hiệu tại chân vật lý 15 trước khi chạy trục có tải")
    return pins


def real_config(path):
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for output in ("cutter_pwm", "servo_pwm"):
        cfg.setdefault(output, None)
    for axis in cfg["axes"].values():
        axis.setdefault("driver_pulses_rev", None)
        axis.setdefault("driver_current_a", None)
        for name, (default, _, _) in STEP_TEST_SETTINGS.items():
            axis.setdefault(name, default)
    for name, (default, _, _) in SERVO_TEST_SETTINGS.items():
        cfg.setdefault(name, default)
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
        self.motion = "enable" in pins
        self.cancel_fd = -1
        self.lease = lambda: math.inf
        self.axis_deadline = lambda: math.inf
        self.active = None
        self.raised = ctypes.c_int()
        for name, count in (("claim",4), ("level",1), ("output_level",2)):
            func = getattr(self.lib, name)
            func.argtypes = [ctypes.c_int]*count
            func.errcheck = checked
        if self.motion:
            if not hasattr(self.lib, "guarded_output"):
                raise Fault("Cần biên dịch lại gpio_lines.so trước khi bật driver")
            integer = ctypes.c_int
            pointer = ctypes.POINTER(integer)
            self.lib.watch_input.argtypes = [integer]*3
            self.lib.contact.argtypes = [integer]
            self.lib.guarded_output.argtypes = [integer, pointer, integer, ctypes.c_uint,
                                                integer, ctypes.c_int64, integer, pointer]
            for func in (self.lib.watch_input, self.lib.contact, self.lib.guarded_output):
                func.errcheck = checked
        self.lines = {}
        self.dir = {}
        for key, pin in pins.items():
            number = HEADER[abs(pin)]
            chip = int(number >= 352)
            try:
                if self.motion and key in INPUTS:
                    fd = self.lib.watch_input(chip, number-352*chip, int(pin < 0))
                else:
                    fd = self.lib.claim(chip, number-352*chip, int(key not in INPUTS), int(pin < 0))
            except OSError as exc:
                raise Fault(f"{key} · chân {abs(pin)} · {exc}") from exc
            stack.callback(os.close, fd)
            self.lines[key] = fd
        if "enable" in self.lines:
            stack.callback(self.write, "enable", False)
            self.inputs = (ctypes.c_int * len(INPUTS))(*(self.lines[k] for k in INPUTS))

    def read(self):
        sample = self.lib.contact if self.motion else self.lib.level
        self.active = None
        active = set()
        for key in INPUTS:
            if key not in self.lines:
                continue
            value = sample(self.lines[key])
            if value == 2:
                raise Fault("Cạnh ngắn hoặc dội tiếp điểm · " + key)
            if value:
                active.add(key)
        self.active = active
        return active

    def guarded(self, key, target=None):
        active, self.active = self.active, None
        if active is None:
            raise Fault("Thiếu mẫu cảm biến mới")
        forbidden = {"collision", "estop", target}
        if active & forbidden:
            raise Fault("Bảo vệ tác động · " + ", ".join(sorted(active & forbidden)))
        # Only previously observed contacts may remain active during retraction.
        allowed = sum(1 << i for i, name in enumerate(INPUTS) if name in active)
        deadline = self.lease()
        if target:
            deadline = min(deadline, self.axis_deadline())
        limit = int(deadline * 1e9) if math.isfinite(deadline) else 2**63-1
        reason = self.lib.guarded_output(self.lines[key], self.inputs, len(INPUTS), allowed,
                                         self.cancel_fd, limit, int(target is not None),
                                         ctypes.byref(self.raised))
        if reason:
            source = (*INPUTS, "Dừng", "Hết hạn phiên hoặc trục")[reason-1]
            raise Fault(f"Đã chặn {key} · {source}")

    def write(self, key, value):
        if value and key == "enable":
            return self.guarded(key)
        self.lib.output_level(self.lines[key], int(value))

    def select(self, i):
        self.dir.pop(i, None)

    def wait(self, seconds, target=None):
        wake = [self.lines["estop"], self.lines["collision"]]
        if self.cancel_fd >= 0:
            wake.append(self.cancel_fd)
        if target:
            wake.append(self.lines[target])
        end = time.monotonic() + seconds
        if target:
            end = min(end, self.axis_deadline())
        # Renewing a short web lease must never shorten a slow step period.
        while True:
            timeout = min(end, self.lease()) - time.monotonic()
            if timeout <= 0 or select.select(wake, [], [], timeout)[0]:
                return

    def pulse(self, i, direction, period):
        self.raised.value = 0
        axis = AXES[i]
        if self.dir.get(i) != direction:
            self.write(axis+"_dir", direction > 0)
            self.dir[i] = direction
            self.wait(.0001)
        toward_home = direction == (1 if i == 3 else -1)
        target = HOME[i] if toward_home else FAR[i]
        start = time.monotonic()
        self.guarded(axis+"_step", target)
        # Any late cycle extends time rather than causing a catch-up burst.
        delay = max(.00005, start + max(.0005,period) - time.monotonic())
        self.wait(delay, target)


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
        io.axis_deadline = lambda: cal.deadline
        io.cancel_fd, notify = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        stack.callback(os.close, io.cancel_fd)
        stack.callback(os.close, notify)
        stack.callback(signal.set_wakeup_fd, signal.set_wakeup_fd(notify))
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
    ap.add_argument("--config",type=Path,default=wiring_path())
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
