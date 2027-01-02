"""One referenced test session for fixture switches or Orange Pi GPIO."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
import fcntl
import os
import queue
import re
import threading
import time

from .calibrate import (GPIO, HEADER, SAVED_WIRING, SERVO_TEST_SETTINGS, STEP_TEST_SETTINGS,
                        pin_map, real_config, wiring_path)
from .calibration import MEASURED, ROOT, VirtualRig, simulation_settings, travel_values
from .homing import AXES, INPUTS, LABELS, Calibrator, Fault, save_measurement
from .signal_test import PWM_TESTS, gpio_lines, pwm_test, read_inputs, step_test

TUNING = {
    "reference_gap_mm": (15, 2000), "collision_gap_mm": (10, 1000),
    "clearance_mm": (.5, 20), "search_mm_s": (.1, 200), "latch_mm_s": (.1, 20),
    "accel_mm_s2": (1, 2000), "repeat_mm": (0, 1), "axis_timeout_s": (1, 900),
}
LEASE_SECONDS = 5


class StopEvent(threading.Event):
    """Sticky wakeup shared with the native GPIO gate for one session only."""
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()
        self.fd = None

    def attach(self, stack):
        with self.lock:
            self.fd = os.eventfd(int(self.is_set()), os.EFD_NONBLOCK | os.EFD_CLOEXEC)
            stack.callback(self.close)
            return self.fd

    def close(self):
        with self.lock:
            os.close(self.fd)
            self.fd = None

    def set(self):
        with self.lock:
            if self.fd is not None and not self.is_set():
                os.eventfd_write(self.fd, 1)
            super().set()


def configure(changes):
    if not isinstance(changes, dict) or not changes:
        raise Fault("Thiếu thông số I/O")
    cfg = real_config(wiring_path())
    cfg.pop("steps_per_mm")
    before = deepcopy(cfg)
    for key, value in changes.items():
        group, _, name = key.partition(".")
        if group in AXES and name in ("step", "dir", "steps_per_mm", "driver_pulses_rev",
                                     "driver_current_a", *STEP_TEST_SETTINGS):
            fields = cfg["axes"][group]
        elif group == "seek_cap_mm" and name in ("x", "y", "z"):
            fields = cfg[group]
        elif not name and group in (*INPUTS, "enable", *TUNING, *PWM_TESTS, *SERVO_TEST_SETTINGS):
            fields = cfg["inputs"] if group in INPUTS else cfg
            name = group
        else:
            raise Fault("Thông số không hợp lệ")
        limits = STEP_TEST_SETTINGS.get(name) or SERVO_TEST_SETTINGS.get(name)
        if limits:
            _, low, high = limits
            if type(value) is not int or not low <= value <= high:
                raise Fault(f"{key} phải là số nguyên từ {low} đến {high}")
        elif value is not None:
            if name == "driver_pulses_rev":
                if type(value) is not int or not 1 <= value <= 100000:
                    raise Fault("Số xung/vòng driver phải là số nguyên từ 1 đến 100000")
            elif name == "driver_current_a":
                if type(value) not in (int, float) or not .01 <= value <= 20:
                    raise Fault("Dòng driver phải từ 0,01 đến 20 A")
            elif name in PWM_TESTS:
                if type(value) is not int or value != PWM_TESTS[name][0]:
                    raise Fault(f"{name} dùng chân vật lý {PWM_TESTS[name][0]}")
            elif name in (*INPUTS, "enable", "step", "dir"):
                if type(value) is not int or abs(value) not in HEADER:
                    raise Fault("Chân vật lý không khả dụng · " + key)
            else:
                low, high = TUNING.get(name, (.1, 10000) if name == "steps_per_mm" else (10, 5000))
                if type(value) not in (int, float) or not low <= value <= high:
                    raise Fault(f"{key} ngoài khoảng {low}–{high}")
        fields[name] = value
    assigned = [cfg["enable"], *cfg["inputs"].values(), *(cfg[name] for name in PWM_TESTS)]
    assigned.extend(row[key] for row in cfg["axes"].values() for key in ("step", "dir"))
    used = [abs(pin) for pin in assigned if pin is not None]
    if len(set(used)) != len(used):
        raise Fault("Trùng chân vật lý")
    if cfg != before:
        save_measurement(SAVED_WIRING, cfg)


class Session:
    def __init__(self, mode, owner, model, target=None, direction=None):
        if not isinstance(owner, str) or not re.fullmatch(r"[a-f0-9]{32}", owner):
            raise Fault("Phiên hiệu chuẩn không hợp lệ")
        self.mode, self.owner = mode, owner
        self.started = time.monotonic()
        self.deadline = self.started + LEASE_SECONDS
        self.cancel = StopEvent()
        self.trace = deque(maxlen=32)
        self.event_count = 0
        self.last_inputs = None
        self.commands = queue.Queue(maxsize=1)
        self.cal = None
        self.active = {}
        self.pulses = dict.fromkeys(AXES, 0)
        self.directions = dict.fromkeys(AXES, 0)
        self.enabled = False
        self.report = None
        self.state = "starting"
        self.error = ""
        self.probe = None
        self.guard = None
        self.on_output = None
        if mode == "signal":
            self.cfg = real_config(wiring_path())
            self.target, self.direction = target, direction
            if target in AXES:
                if type(direction) is not int or direction not in (-1, 1):
                    raise Fault("Chọn chiều phát xung STEP")
                row = self.cfg["axes"][target]
                self.signal_profile = row
                self.output_pins = (row["step"], row["dir"])
                if any(type(pin) is not int or abs(pin) not in HEADER for pin in self.output_pins):
                    raise Fault("Lưu chân STEP và DIR trước")
                if abs(self.output_pins[0]) == abs(self.output_pins[1]):
                    raise Fault("STEP và DIR trùng chân")
            elif target not in PWM_TESTS or self.cfg.get(target) != PWM_TESTS[target][0]:
                raise Fault("Chưa cấu hình ngõ PWM yêu cầu")
        elif mode == "virtual":
            self.cfg = simulation_settings(model)
            span = {k: v + 2*self.cfg["clearance_mm"] for k, v in model["travel_mm"].items()}
            self.rig = VirtualRig(self.cfg, span, speedup=10)
            self.rig.cancel = self.cancel
        else:
            self.cfg = real_config(wiring_path())
            if mode == "inputs":
                self.pins = pin_map(self.cfg, inputs_only=True)
            else:
                if os.environ.get("WS_REAL_MOTION") != "1":
                    raise Fault("Bật WS_REAL_MOTION=1 tại Pi sau khi kiểm tra máy")
                self.pins = pin_map(self.cfg)
                Calibrator(None, self.cfg)
        self.signal_names = INPUTS if mode != "inputs" else tuple(self.pins)
        self.thread = threading.Thread(target=self.run, daemon=True, name="commissioning")

    def check_live(self):
        if self.cancel.is_set() or (self.mode != "inputs" and time.monotonic() >= self.deadline):
            self.cancel.set()
            raise Fault("Đã dừng phiên hoặc mất kết nối trình duyệt")
        if self.guard:
            self.guard()

    def renew(self, owner):
        if owner == self.owner and not self.cancel.is_set() and time.monotonic() < self.deadline:
            self.deadline = time.monotonic() + LEASE_SECONDS

    def record(self, reason):
        axis = AXES[self.cal.index] if self.cal else None
        self.event_count += 1
        self.trace.append({"seq": self.event_count,
                           "ms": round((time.monotonic()-self.started)*1000, 2),
                           "axis": axis, "stage": self.cal.stage if self.cal else "",
                           "pulses": self.pulses.get(axis), "reason": reason})

    def read(self):
        self.check_live()
        active = self.rig.read()
        if active != self.last_inputs:
            previous = self.last_inputs or set()
            self.last_inputs = set(active)
            self.active = {key: key in active for key in self.signal_names}
            self.record(", ".join(f"{k} {'ON' if k in active else 'OFF'}"
                                  for k in sorted(active ^ previous)) or "OFF")
        return active

    def select(self, index):
        self.rig.select(index)

    def wait(self, seconds):
        self.rig.wait(seconds)
        self.check_live()

    def pulse(self, index, direction, period):
        self.check_live()
        axis = AXES[index]
        try:
            self.rig.pulse(index, direction, period)
        except Exception:
            # A failed falling edge must not hide a successful rising edge.
            if self.mode == "gpio" and getattr(self.rig, "raised", None) and self.rig.raised.value:
                self.pulses[axis] += 1
                self.directions[axis] = direction
            raise
        else:
            self.pulses[axis] += 1
            self.directions[axis] = direction

    def check_protection(self):
        if self.read() & {"collision", "estop"}:
            raise Fault("Dừng khẩn hoặc bảo vệ va chạm")

    def jog(self, axis, delta, unit, owner):
        if owner != self.owner or self.state != "ready":
            raise Fault("Chờ dò xong trong tab đã mở phiên")
        self.check_live()
        if axis not in AXES or type(delta) not in (int, float) or not 0 < abs(delta) <= 50:
            raise Fault("Lệnh thử trục không hợp lệ")
        i = AXES.index(axis)
        if unit == "pulse" and abs(delta) == 1:
            pulses = int(delta)
        elif unit == "mm":
            pulses = round(delta*self.cal.scale[i])
        else:
            raise Fault("Đơn vị thử trục không hợp lệ")
        target = self.cal.pos[i] + pulses
        if not pulses:
            raise Fault("Quãng đường nhỏ hơn một xung")
        self.error = ""
        self.state = "jog"
        self.commands.put_nowait((i, target))

    def run(self):
        try:
            with ExitStack() as stack:
                if self.mode != "virtual":
                    lock = stack.enter_context((ROOT/".run/supervisor.lock").open("a"))
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.check_live()
                    if self.mode == "signal":
                        self.state = "jog"
                        if self.target in AXES:
                            self.directions[self.target] = self.direction
                            def add_step():
                                self.pulses[self.target] += 1
                            result = step_test(self.output_pins, self.direction, self.signal_profile,
                                               self.check_live, self.cancel, add_step)
                            self.record(f"STEP chân {result['step']} và DIR chân {result['dir']} · "
                                        f"{result['pulses']} xung đã đọc lại")
                        else:
                            result = pwm_test(self.target, self.cfg[self.target], self.check_live, self.cancel,
                                              self.cfg["servo_us"], self.on_output)
                            self.record(f"PWM chân {result['pin']} · Đọc lại cấu hình kernel đạt")
                        self.probe = {"target": self.target, **result}
                        self.state = "done"
                        return
                    if self.mode == "gpio":
                        # ExitStack releases ENABLE before joining a slow disk task.
                        storage = stack.enter_context(ThreadPoolExecutor(max_workers=1))
                    if self.mode == "gpio":
                        self.rig = GPIO(self.pins, stack)
                        self.rig.cancel_fd = self.cancel.attach(stack)
                        self.rig.lease = lambda: self.deadline
                        self.rig.axis_deadline = lambda: self.cal.deadline
                if self.mode == "inputs":
                    lines = stack.enter_context(gpio_lines(self.pins, output=False))
                    self.state = "inputs"
                    while True:
                        self.check_live()
                        active = read_inputs(lines)
                        self.active = {name: name in active for name in lines}
                        self.cancel.wait(.15)
                self.cal = Calibrator(self, self.cfg)
                self.check_protection()
                if self.mode == "gpio":
                    self.rig.write("enable", True)
                self.enabled = True
                self.wait(.05)
                self.state = "homing"
                report = self.cal.run()
                self.check_live()
                travel_values(report["travel_mm"])
                if self.mode == "gpio":
                    saved = storage.submit(save_measurement, MEASURED,
                                           {**report, "source": "gpio", "time": time.time()})
                    while not saved.done():
                        self.check_protection()
                        self.wait(.005)
                    saved.result()
                    self.check_protection()
                self.report = report
                self.state = "ready"
                while True:
                    self.check_protection()
                    try:
                        i, target = self.commands.get(timeout=0 if self.mode == "gpio" else .035)
                    except queue.Empty:
                        if self.mode == "gpio":
                            self.wait(.005)
                        continue
                    try:
                        self.cal.stage = "Dịch thử"
                        self.cal.move_steps(i, target)
                    except Fault as exc:
                        if self.cal.result is None:
                            raise
                        self.error = str(exc)
                        self.record(self.error)
                    self.state = "ready"
        except Exception as exc:
            self.error = str(exc)
            self.record(self.error)
            self.state = "stopped" if self.cancel.is_set() else "failed"
        finally:
            self.enabled = False

    def snapshot(self):
        cal = self.cal
        valid = self.state in ("homing", "ready", "jog")
        travel = self.report["travel_mm"] if self.report else None
        position = dict.fromkeys(AXES)
        if cal and valid:
            for i, name in enumerate(AXES):
                if i not in cal.homed or (i == 3 and not travel):
                    continue
                position[name] = cal.pos[i]/cal.scale[i] + (travel["x"] if i == 3 else 0)
        return {"mode": self.mode, "state": self.state, "error": self.error,
                "enabled": self.enabled, "signals": self.active if valid or self.state == "inputs" else {},
                "probe": self.probe,
                "positions": position, "pulses": dict(self.pulses), "directions": dict(self.directions),
                "trace": list(self.trace),
                "axis": LABELS[cal.index] if cal else None, "stage": cal.stage if cal else "",
                "finished": cal.finished if cal else 0, "report": self.report}
