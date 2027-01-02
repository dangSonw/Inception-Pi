"""Live Pi Control. The geometry is a display and never acknowledges GPIO."""
from contextlib import ExitStack
import os
from time import monotonic

from .calibrate import pin_map, real_config, wiring_path
from .commissioning import Session, configure
from .controller import Controller
from .homing import INPUTS
from .plant import AXES, number
from .signal_test import PWM_TESTS, gpio_lines, read_inputs


class HardwareController(Controller):
    def __init__(self, runtime, cfg):
        super().__init__(runtime, cfg)
        self.log.clear()
        self.note("Pi Control · GPIO")
        self.demo_pending = False
        self.signed_counts = dict.fromkeys(AXES, 0)
        self.total_counts = dict.fromkeys(AXES, 0)
        self.last_dir = dict.fromkeys(AXES, 0)
        self.references = {}
        self.probe = None
        self.input_stack = ExitStack()
        self.input_request = None
        self.input_error = ""
        self.inputs = dict.fromkeys(INPUTS)
        self.last_input = 0.0
        self.next_input = 0.0
        self.pwm = dict.fromkeys(PWM_TESTS)
        self.outputs_allowed = os.environ.get("WS_GPIO_OUTPUTS") == "1"

    def poll(self):
        session = self.session
        if session and not session.thread.is_alive():
            if session.target in AXES:
                count = session.pulses[session.target]
                self.total_counts[session.target] += count
                self.signed_counts[session.target] += session.direction * count
                if count:
                    self.last_dir[session.target] = session.direction
            self.probe = session.probe
            self.error = session.error if session.state == "failed" else ""
            self.note(self.error or ("Đã dừng GPIO" if session.state == "stopped" else "GPIO đã đọc lại"))
            self.session = None
        now = monotonic()
        if now < self.next_input:
            return
        self.next_input = now + .05
        try:
            if self.input_request is None:
                pins = pin_map(self.wiring, inputs_only=True)
                self.input_request = self.input_stack.enter_context(gpio_lines(pins, output=False))
            active = read_inputs(self.input_request)
            self.inputs = {key: key in active if key in self.input_request else None for key in INPUTS}
            self.last_input = now
            self.input_error = ""
        except (OSError, ValueError, ImportError) as exc:
            self.close_inputs()
            self.input_error = str(exc)
            self.next_input = now + 1

    def close_inputs(self):
        self.input_stack.close()
        self.input_request = None
        self.inputs = dict.fromkeys(INPUTS)
        self.last_input = self.next_input = 0.0

    def counters(self):
        signed, totals, directions = self.signed_counts.copy(), self.total_counts.copy(), self.last_dir.copy()
        session = self.session
        if session and session.target in AXES:
            axis = session.target
            count = session.pulses[axis]
            signed[axis] += count * session.direction
            totals[axis] += count
            if count:
                directions[axis] = session.direction
        return signed, totals, directions

    def snapshot(self):
        geometry = self.plant.snapshot()
        state = {key: geometry[key] for key in ("layout", "config")}
        signed, totals, directions = self.counters()
        positions = dict.fromkeys(AXES)
        for axis, (anchor, count) in self.references.items():
            scale = self.wiring["axes"][axis]["steps_per_mm"]
            if scale:
                positions[axis] = round(anchor + (signed[axis] - count) / scale, 4)
        state.update(mode="hardware", connected=True, moving=self.session is not None,
                     gpio_ready=bool(self.last_input and monotonic() - self.last_input < .4),
                     gpio_error=self.input_error, outputs_allowed=self.outputs_allowed,
                     positions_mm=positions, pulses=totals, pulse_positions=signed, directions=directions,
                     switches=self.inputs, wiring=self.wiring, pwm=self.pwm.copy(),
                     dc_on=self.pwm["cutter_pwm"] is not None,
                     active_axis=self.session.target if self.session else None,
                     vision=self.result, events=list(self.log)[-8:], error=self.error,
                     probe=self.probe)
        return state

    def guard_outputs(self, target, direction):
        if monotonic() - self.last_input >= .4:
            raise ValueError("Mất tín hiệu GPIO vào")
        limits = ["estop", "collision"]
        if target in AXES:
            limits.append(target + ("_max" if direction > 0 else "_min"))
        for name in limits:
            if self.inputs.get(name):
                raise ValueError(f"Tín hiệu giới hạn đang ON · {name}")

    def worker_lost(self, name, message):
        self.job = None
        self.result = None
        self.error = message
        self.note(message)

    def interrupt(self, reason, message, send_stop=True):
        if self.session:
            self.session.cancel.set()
        self.job = None
        self.note(message)

    def advance(self):
        # Image capture is independent of actuator commands.
        pass

    def command(self, data):
        action = data["action"]
        if action == "stop":
            self.interrupt("stopped", "Đã yêu cầu dừng")
            if self.workers.scanning:
                self.workers.cancel_scan()
            return
        if action == "commission_keepalive":
            if self.session:
                self.session.renew(data.get("owner"))
            return
        if self.session or self.workers.scanning:
            raise ValueError("Chờ thao tác hiện tại kết thúc")
        self.error = ""
        if action == "configure_io":
            old_scales = self.wiring["steps_per_mm"]
            old_inputs = self.wiring["inputs"]
            configure(data["changes"])
            self.wiring = real_config(wiring_path())
            for axis in AXES:
                if old_scales[axis] != self.wiring["steps_per_mm"][axis]:
                    self.references.pop(axis, None)
            if old_inputs != self.wiring["inputs"]:
                self.close_inputs()
            return
        if action == "reference":
            axis, position = data["axis"], data["position"]
            if axis not in AXES or not self.wiring["steps_per_mm"][axis]:
                raise ValueError("Nhập xung/mm trước khi đặt mốc")
            if not number(position, 0, self.plant.cfg["travel_mm"][axis[-1]]):
                raise ValueError("Tọa độ mốc ngoài khung máy")
            self.references[axis] = (position, self.signed_counts[axis])
            return
        if action == "scan":
            if data.get("source") != "text" or data.get("text_camera") != "usb":
                raise ValueError("Chọn nhận diện bằng camera USB")
            self.text_options = self.check_scan("text", data)
            self.source = "text"
            self.workers.scan(self.source, self.text_options)
            self.result, self.job = None, ("scan",)
            return
        if action != "output":
            raise ValueError("Lệnh không hợp lệ")
        if not self.outputs_allowed:
            raise ValueError("GPIO ngõ ra đang khóa")
        target, direction = data["target"], data.get("direction")
        if not isinstance(target, str):
            raise ValueError("Thiếu trục hoặc ngõ PWM")
        session = Session("signal", data["owner"], self.plant.cfg, target, direction)
        self.guard_outputs(target, direction)
        if target in self.references:
            anchor, origin = self.references[target]
            scale = self.wiring["steps_per_mm"][target]
            after = anchor + (self.signed_counts[target] - origin +
                              direction * self.wiring["axes"][target]["test_steps"]) / scale
            if not number(after, 0, self.plant.cfg["travel_mm"][target[-1]]):
                raise ValueError("Lệnh vượt hành trình đã cấu hình")
        session.guard = lambda: self.guard_outputs(target, direction)
        session.on_output = self.pwm.__setitem__
        self.session = session
        self.probe = None
        session.thread.start()
