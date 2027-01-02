"""Pulse-counted homing, shared by the sensor fixture and the six-axis GPIO rig."""
import json
import math
import os
import tempfile
import time

AXES = ("circle_x", "circle_y", "circle_z", "triangle_x", "triangle_y", "triangle_z")
LABELS = ("X cắt", "Y cắt", "Z cắt", "X gắp", "Y gắp", "Z gắp")
HOME = ("circle_x_min", "circle_y_min", "circle_z_min",
        "triangle_x_max", "triangle_y_min", "triangle_z_min")
FAR = ("x_reference", "circle_y_max", "circle_z_max",
       "x_reference", "triangle_y_max", "triangle_z_max")
INPUTS = tuple(dict.fromkeys((*HOME, *FAR, "collision", "estop")))
ORDER = (2, 5, 0, 3, 1, 4)


class Fault(ValueError):
    pass


def positive(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise Fault(f"{label} ngoài khoảng {low}–{high}")
    return value


def save_measurement(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with temp:
            json.dump(data, temp, indent=2, allow_nan=False, ensure_ascii=False)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        if os.path.exists(temp.name):
            os.unlink(temp.name)


def step_period(rate, acceleration, steps, remaining=None):
    # Midpoint velocity of a trapezoid. Short moves form a triangle instead.
    ramp = steps if remaining is None else min(steps, remaining - 1)
    return 1 / min(rate, math.sqrt(acceleration * (2*ramp + 1)))


class Calibrator:
    def __init__(self, io, cfg):
        self.io = io
        self.cfg = cfg
        self.scale = [positive(cfg["steps_per_mm"][a], .1, 10000, a) for a in AXES]
        self.margin = [math.ceil(positive(cfg["clearance_mm"], .5, 20, "Lùi") * s)
                       for s in self.scale]
        self.cap = [math.floor(positive(cfg["seek_cap_mm"][a[-1]], 10, 5000, a) * s)
                    for a, s in zip(AXES, self.scale)]
        if any(cap <= margin*2 for cap,margin in zip(self.cap,self.margin)):
            raise Fault("Giới hạn dò ngắn hơn khoảng lùi hai đầu")
        self.gap = positive(cfg["collision_gap_mm"], 10, 1000, "Chống va chạm")
        self.reference = positive(cfg["reference_gap_mm"], self.gap+5, 2000, "Mốc X")
        self.latch = positive(cfg["latch_mm_s"], .1, 20, "Tốc độ dò chậm")
        self.speed = positive(cfg["search_mm_s"], self.latch, 200, "Tốc độ dò")
        self.accel = positive(cfg["accel_mm_s2"], 1, 2000, "Gia tốc")
        self.tolerance = positive(cfg["repeat_mm"], 0, 1, "Sai lệch lặp")
        positive(cfg["axis_timeout_s"], 1, 900, "Thời gian tối đa")
        self.pos = [0]*6
        self.deadline = 0
        self.result = None
        self.index = 0
        self.stage = "Chờ"
        self.finished = 0
        self.homed = set()

    def inputs(self):
        if time.monotonic() >= self.deadline:
            raise Fault("Hết thời gian dò")
        active = self.io.read()
        if "estop" in active or "collision" in active:
            raise Fault("Dừng khẩn hoặc bảo vệ va chạm")
        for i in range(6):
            if HOME[i] in active and FAR[i] in active and i not in (0,3):
                raise Fault(LABELS[i] + " · hai công tắc cùng tác động")
        return active

    def stable(self, sensor, target):
        # Stop sending pulses on the first edge. Never advance through chatter.
        for _ in range(4):
            self.io.wait(.003)
            if (sensor in self.inputs()) != target:
                raise Fault(f"Tín hiệu {sensor} không ổn định")

    def pulse(self, direction, step, speed, remaining=None):
        i = self.index
        period = step_period(self.scale[i]*speed, self.scale[i]*self.accel, step, remaining)
        self.io.pulse(i, direction, period)
        self.pos[i] += direction

    def back_off(self, sensor, direction):
        i = self.index
        self.stage = "Lùi khỏi cảm biến"
        other = HOME[i] if sensor == FAR[i] else FAR[i]
        for step in range(self.margin[i]):
            if other in self.inputs():
                raise Fault("Gặp giới hạn đối diện khi lùi")
            self.pulse(-direction, step, self.latch, self.margin[i]-step)
        if sensor in self.inputs():
            raise Fault("Cảm biến kẹt hoặc khoảng lùi thiếu · " + sensor)
        self.stable(sensor, False)

    def seek(self, sensor, direction, limit, speed):
        i = self.index
        start = self.pos[i]
        other = HOME[i] if sensor == FAR[i] else FAR[i]
        departing = other in self.inputs()
        for step in range(limit+1):
            active = self.inputs()
            if other in active and (not departing or step >= self.margin[i]):
                raise Fault("Sai hướng hoặc kẹt · " + other)
            departing = other in active
            if sensor in active:
                self.stable(sensor, True)
                return self.pos[i]
            if step == limit:
                break
            self.pulse(direction, step, speed)
        raise Fault(f"Chưa thấy {sensor} sau {abs(self.pos[i]-start)} xung")

    def touch(self, home):
        i = self.index
        direction = 1 if i == 3 else -1
        if not home:
            direction = -direction
        sensor = HOME[i] if home else FAR[i]
        self.stage = "Tìm gốc" if home else "Dò hành trình"
        if sensor in self.inputs():
            if not home:
                raise Fault("Mốc đo đã tác động trước khi dò · " + sensor)
            self.back_off(sensor, direction)
        first = self.seek(sensor, direction, self.cap[i], self.speed)
        self.back_off(sensor, direction)
        self.stage = "Chạm lại chậm"
        second = self.seek(sensor, direction, self.margin[i]*2, self.latch)
        if abs(second-first) > self.tolerance * self.scale[i] + 1e-8:
            raise Fault("Sai lệch lặp quá lớn · " + sensor)
        self.back_off(sensor, direction)
        return second, abs(second-first)

    def begin_axis(self, i):
        self.index = i
        self.deadline = time.monotonic() + self.cfg["axis_timeout_s"]
        self.io.select(i)

    def run(self):
        self.result = None
        self.finished = 0
        self.homed.clear()
        # Retract Z first. Park the two X bridges at opposite outer stops.
        for i in ORDER:
            self.begin_axis(i)
            self.touch(True)
            self.pos[i] = 0
            self.homed.add(i)
            self.finished += 1
        rows = {}
        for i in (0, 3, 1, 4, 2, 5):
            self.begin_axis(i)
            far, repeat = self.touch(False)
            home, home_repeat = self.touch(True)
            error = abs(abs(home) - self.margin[i])
            if error > self.tolerance * self.scale[i] + 1e-8:
                raise Fault(LABELS[i] + " · sai lệch khi quay về gốc")
            self.pos[i] = 0
            # One X bridge is parked at its backed-off zero while the other
            # approaches the independent reference flag, never the hard guard.
            counted = abs(far) if i in (0,3) else abs(far)-self.margin[i]
            span = counted/self.scale[i] + (self.reference if i in (0,3) else 0)
            if counted <= 0 or span > self.cfg["seek_cap_mm"][AXES[i][-1]]:
                raise Fault(LABELS[i] + " · hành trình không hợp lệ")
            rows[AXES[i]] = {"pulses": abs(far), "usable_mm": round(span, 6),
                             "steps_per_mm": self.scale[i],
                             "error_steps": max(repeat,home_repeat,error)}
            self.finished += 1
        if abs(rows[AXES[0]]["usable_mm"]-rows[AXES[3]]["usable_mm"]) > self.tolerance + 1e-6:
            raise Fault("Hai phép đo khoảng X không khớp")
        common = {key: min(rows[AXES[i]]["usable_mm"], rows[AXES[i+3]]["usable_mm"])
                  for i, key in enumerate("xyz")}
        if common["x"] <= self.gap*2.1:
            raise Fault("Không đủ vùng làm việc chung")
        self.inputs()
        self.stage = "Đã đo"
        self.result = {"travel_mm":common, "axes":rows, "reference_gap_mm":self.reference,
                       "clearance_mm":self.cfg["clearance_mm"], "collision_gap_mm":self.gap}
        return self.result

    def move_to(self, name, mm):
        """Position a single axis in the same powered, referenced session."""
        if self.result is None:
            raise Fault("Cần dò lại gốc")
        i = AXES.index(name)
        length = self.result["travel_mm"][name[-1]]
        positive(mm, 0, length, name)
        target = math.floor((length-mm if i == 3 else mm) * self.scale[i] + 1e-8)
        try:
            self.move_steps(i, -target if i == 3 else target)
        except Fault:
            self.result = None
            raise

    def move_steps(self, i, target):
        if self.result is None:
            raise Fault("Cần dò lại gốc")
        length = self.result["travel_mm"][AXES[i][-1]]
        maximum = math.floor(length * self.scale[i] + 1e-8)
        if not (-maximum <= target <= 0 if i == 3 else 0 <= target <= maximum):
            raise Fault("Đích ngoài hành trình đã đo")
        if i in (0, 3):
            left = (target if i == 0 else self.pos[0])/self.scale[0]
            right = length + (target if i == 3 else self.pos[3])/self.scale[3]
            if right-left <= self.reference:
                raise Fault("Đích vi phạm khoảng cách hai dầm")
        delta = target - self.pos[i]
        direction = 1 if delta > 0 else -1
        try:
            self.begin_axis(i)
            for step in range(abs(delta)):
                active = self.inputs()
                if HOME[i] in active or FAR[i] in active:
                    raise Fault("Đụng giới hạn ngoài dự kiến")
                if i in (0,3):
                    gap = length + self.pos[3]/self.scale[3] - self.pos[0]/self.scale[0]
                    if gap + direction * (-1 if i == 0 else 1)/self.scale[i] <= self.reference:
                        raise Fault("Vượt khoảng cách cho phép giữa hai dầm")
                self.pulse(direction, step, self.speed, abs(delta)-step)
            active = self.inputs()
            if HOME[i] in active or FAR[i] in active:
                raise Fault("Tác động giới hạn tại đích")
        except BaseException:
            self.result = None
            raise
