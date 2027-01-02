"""Bounded signal tests and GPIO input monitoring using board libraries."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys
from time import monotonic

from .calibrate import HEADER, STEP_TEST_SETTINGS
from .calibration import ROOT
from .homing import Fault


PWM_TESTS = {
    "cutter_pwm": (35, 3, 1_000_000, 250_000),
    "servo_pwm": (37, 4, 20_000_000, 1_500_000),
}
DEVICE_TREE = Path("/sys/firmware/devicetree/base")
VENDOR = ROOT / ".run/motion-lib/vendor"
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))


@contextmanager
def gpio_lines(pins, output):
    import gpiod
    from gpiod.line import Direction

    chips = {}
    addresses = {}
    mode = Direction.OUTPUT if output else Direction.INPUT
    for name, pin in pins.items():
        number = HEADER[abs(pin)]
        chip = int(number >= 352)
        offset = number - 352 * chip
        chips.setdefault(chip, {})[offset] = gpiod.LineSettings(direction=mode, active_low=pin < 0)
        addresses[name] = chip, offset
    with ExitStack() as stack:
        opened = {chip: stack.enter_context(gpiod.request_lines(
            f"/dev/gpiochip{chip}", consumer="inception", config=config)) for chip, config in chips.items()}
        yield {name: (opened[chip], offset) for name, (chip, offset) in addresses.items()}


def read_inputs(lines):
    from gpiod.line import Value

    return {name for name, (request, offset) in lines.items() if request.get_value(offset) == Value.ACTIVE}


def pulse_plan(profile):
    from ruckig import InputParameter, Result, Ruckig, Trajectory

    for name, (_, low, high) in STEP_TEST_SETTINGS.items():
        value = profile.get(name)
        if type(value) is not int or not low <= value <= high:
            raise Fault(f"{name} phải là số nguyên từ {low} đến {high}")
    count = profile["test_steps"]
    inp = InputParameter(1)
    inp.current_position = inp.current_velocity = inp.current_acceleration = [0.0]
    inp.target_position = [float(count)]
    inp.target_velocity = inp.target_acceleration = [0.0]
    inp.max_velocity = [float(profile["test_speed"])]
    inp.max_acceleration = [float(profile["test_accel"])]
    inp.max_jerk = [float(profile["test_jerk"])]
    trajectory = Trajectory(1)
    if Ruckig(1).calculate(inp, trajectory) != Result.Working:
        raise Fault("Ruckig không tính được quỹ đạo STEP")
    duration = trajectory.duration
    if not 0 < duration <= 12:
        raise Fault("Hồ sơ thử vượt 12 giây, giảm số xung hoặc tăng tốc độ đặt")
    times = []
    last = 0.0
    # Quantize the monotonic trajectory at the midpoint of each mechanical step.
    for n in range(count):
        left, right = last, duration
        for _ in range(29):
            middle = (left + right) / 2
            if trajectory.at_time(middle)[0][0] < n + 0.5:
                left = middle
            else:
                right = middle
        last = (left + right) / 2
        times.append(last)
    return times, duration


def step_test(pins, direction, profile, check_live, cancel, on_step):
    from gpiod.line import Value

    times, planned = pulse_plan(profile)
    pulse_width = profile["test_pulse_us"] / 1e6

    def wait_until(deadline):
        while True:
            check_live()
            remaining = deadline - monotonic()
            if remaining <= 0:
                return
            cancel.wait(min(remaining, .05))

    rises = []
    with gpio_lines(dict(zip(("step", "dir"), pins)), output=True) as lines:
        step, step_id = lines["step"]
        dir_line, dir_id = lines["dir"]
        dir_value = Value.ACTIVE if direction > 0 else Value.INACTIVE
        dir_line.set_value(dir_id, dir_value)
        if dir_line.get_value(dir_id) != dir_value:
            raise Fault("Đọc lại DIR sai mức")
        latest = monotonic() + .002
        start = latest
        last_fall = latest - pulse_width
        previous_time = 0.0
        try:
            for target in times:
                wait_until(max(latest + target - previous_time, last_fall + pulse_width))
                step.set_value(step_id, Value.ACTIVE)
                latest = monotonic()
                if step.get_value(step_id) != Value.ACTIVE:
                    raise Fault("Đọc lại STEP sai mức phát")
                on_step()
                rises.append(latest)
                wait_until(latest + pulse_width)
                step.set_value(step_id, Value.INACTIVE)
                last_fall = monotonic()
                if step.get_value(step_id) != Value.INACTIVE:
                    raise Fault("Đọc lại STEP sai mức nghỉ")
                previous_time = target
            wait_until(latest + max(planned - previous_time, .002))
        finally:
            try:
                step.set_value(step_id, Value.INACTIVE)
            finally:
                dir_line.set_value(dir_id, Value.INACTIVE)
    spacing = [b - a for a, b in zip(rises, rises[1:])]
    return {"step": abs(pins[0]), "dir": abs(pins[1]), "direction": direction,
            "dir_level": int((direction > 0) ^ (pins[1] < 0)), "pulses": len(rises),
            "planner": "Ruckig", "driver": "libgpiod", "planned_s": round(planned, 4),
            "elapsed_s": round(monotonic() - start, 4),
            "peak_steps_s": round(1 / min(spacing), 2) if spacing else None}


def pwm_channel(channel):
    chip = next((item for item in Path("/sys/class/pwm").glob("pwmchip*")
                 if item.resolve().parts[-3] == "2527000.pwm"), None)
    symbol = DEVICE_TREE / "__symbols__" / f"pwm0_{channel}"
    node = DEVICE_TREE / symbol.read_bytes().rstrip(b"\0").decode().lstrip("/")
    if (node / "status").read_bytes().rstrip(b"\0") != b"okay":
        raise Fault(f"Chưa bật overlay pwm{channel} trên Pi")
    if chip is None:
        raise Fault("Không thấy bộ điều khiển PWM0")
    return chip


def open_boot_pwm(chip, channel):
    from periphery import PWM

    class PreExportedPWM(PWM):
        def close(self):
            # The boot service owns export and permissions, PWM keeps no open fd.
            pass

    return PreExportedPWM(int(chip.name.removeprefix("pwmchip")), channel)


def pwm_test(target, pin, check_live, cancel, servo_us=1500, on_output=None):
    physical, channel, period, duty = PWM_TESTS[target]
    if pin != physical:
        raise Fault(f"PWM này dùng chân vật lý {physical}")
    if target == "servo_pwm":
        if type(servo_us) is not int or not 1000 <= servo_us <= 2000:
            raise Fault("Độ rộng xung servo phải từ 1000 đến 2000 µs")
        duty = servo_us * 1000
    chip = pwm_channel(channel)
    with open_boot_pwm(chip, channel) as pwm:
        if pwm.enabled:
            raise Fault(f"PWM{channel} đang phát ở tiến trình khác")
        if pwm.duty_cycle_ns > period:
            pwm.duty_cycle_ns = 0
        pwm.period_ns = period
        pwm.duty_cycle_ns = duty
        check_live()
        pwm.enable()
        try:
            if not pwm.enabled or (pwm.period_ns, pwm.duty_cycle_ns) != (period, duty):
                raise Fault(f"Không xác nhận được cấu hình PWM{channel}")
            if on_output:
                on_output(target, duty)
            cancel.wait(.5)
            check_live()
        finally:
            pwm.disable()
            if pwm.enabled:
                raise Fault(f"PWM{channel} chưa về trạng thái tắt")
            if on_output:
                on_output(target, None)
    return {"pin": pin, "channel": channel, "period_ns": period, "duty_ns": duty,
            "driver": "python-periphery"}
