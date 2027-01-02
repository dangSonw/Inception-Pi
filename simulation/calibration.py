"""Switch fixture and persisted mechanical profiles."""
import json
from pathlib import Path
import threading
import time

from .homing import AXES, HOME, FAR, LABELS, Calibrator, Fault, positive, save_measurement

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".run/simulation/travel.json"
MEASURED = ROOT / ".run/motion/measurement.json"
RANGES = {"x": (500, 3600), "y": (280, 2000), "z": (85, 450)}
MARGIN = 3


def travel_values(data):
    if not isinstance(data, dict) or set(data) != set("xyz"):
        raise Fault("Cần hành trình X, Y và Z")
    return {a: positive(data[a], lo, hi, a.upper()) for a,(lo,hi) in RANGES.items()}


def resized(base, travel):
    # Retain the clearances between end stops and frame. These dimensions
    # are visual estimates and never become search bounds for the real rig.
    travel = travel_values(travel)
    before = base["travel_mm"]
    delta = {k: travel[k]-before[k] for k in "xyz"}
    frame = dict(base["frame_m"])
    frame["width"] += delta["x"]/1000
    frame["depth"] += delta["y"]/1000
    frame["height"] += max(0,delta["z"])*2/1000
    initial = [round(v * travel[a[-1]]/before[a[-1]], 4)
               for a, v in zip(AXES, base["initial_mm"])]
    if initial[3]-initial[0] < base["collision_gap_mm"]:
        initial[0], initial[3] = 0, travel["x"]
    return {**base, "frame_m":frame, "travel_mm":travel, "initial_mm":initial,
            "rail_height_mm":base.get("rail_height_mm",580) + max(0,delta["z"]),
            "auto_demo":False}


def simulation_settings(cfg):
    return {"steps_per_mm":{a:cfg.get("axis_steps_per_mm", {}).get(a, cfg["steps_per_mm"][a[-1]]) for a in AXES},
            "seek_cap_mm":{k:hi + 40 for k,(_,hi) in RANGES.items()},
            "axis_timeout_s":60, "clearance_mm":MARGIN, "repeat_mm":.5,
            "reference_gap_mm":cfg["collision_gap_mm"]+30, "collision_gap_mm":cfg["collision_gap_mm"],
            "search_mm_s":100, "latch_mm_s":8, "accel_mm_s2":400}


class VirtualRig:
    """The switch locations are independent of the controller's soft limits."""
    def __init__(self, cfg, span, forced=(), speedup=0):
        self.scales = [cfg["steps_per_mm"][a] for a in AXES]
        self.stops = [round(span[a[-1]]*s) for a,s in zip(AXES,self.scales)]
        self.pos = [n//2 for n in self.stops]
        self.pos[0] = self.stops[0]//6
        self.pos[3] = self.stops[3]*5//6
        self.counts = [0]*6
        self.direction = [0]*6
        self.gap = cfg["collision_gap_mm"]
        self.reference = cfg["reference_gap_mm"]
        self.forced = frozenset(forced)
        self.cancel = threading.Event()
        self.speedup = speedup
        self.due = time.monotonic()

    def select(self, i):
        self.due = time.monotonic()

    def read(self):
        if self.cancel.is_set():
            raise Fault("Đã dừng đo")
        active = set(self.forced)
        for i, (pos, stop) in enumerate(zip(self.pos,self.stops)):
            if pos <= 0 and i != 3:
                active.add(HOME[i])
            if pos >= stop and i != 0:
                active.add(HOME[i] if i == 3 else FAR[i])
        gap = self.pos[3]/self.scales[3] - self.pos[0]/self.scales[0]
        if gap <= self.reference+1e-7:
            active.add("x_reference")
        if gap <= self.gap:
            active.add("collision")
        return active

    def wait(self, seconds):
        if not self.speedup:
            return
        self.due += seconds/self.speedup
        delay = self.due - time.monotonic()
        if delay > .006 and self.cancel.wait(delay):
            raise Fault("Đã dừng đo")

    def pulse(self, i, direction, period):
        self.pos[i] += direction
        self.counts[i] += 1
        self.direction[i] = direction
        self.wait(period)


class Trial:
    def __init__(self, cfg, distances):
        span = travel_values({axis:positive(distances[axis], lo+2*MARGIN, hi+2*MARGIN, axis)-2*MARGIN
                              for axis,(lo,hi) in RANGES.items()})
        if span["x"] <= cfg["collision_gap_mm"]*2.1:
            raise Fault("Khoảng X quá ngắn")
        settings = simulation_settings(cfg)
        self.rig = VirtualRig(settings, distances, speedup=10)
        self.cal = Calibrator(self.rig, settings)
        self.status, self.error, self.report = "running", "", None
        self.thread = threading.Thread(target=self.run, daemon=True, name="sensor-fixture")

    def run(self):
        try:
            result = self.cal.run()
            travel_values(result["travel_mm"])
            if self.rig.cancel.is_set():
                raise Fault("Đã hủy đo")
            self.report = result
            self.status = "ready"
        except Exception as exc:
            self.error = str(exc)
            self.status = "stopped" if self.rig.cancel.is_set() else "failed"

    def snapshot(self):
        return {"state":self.status, "axis":LABELS[self.cal.index], "step":self.cal.stage,
                "finished":self.cal.finished, "error":self.error, "report":self.report,
                "gap_mm": self.rig.pos[3]/self.rig.scales[3] - self.rig.pos[0]/self.rig.scales[0],
                "pulses":list(self.rig.counts), "positions":[v/n for v,n in zip(self.rig.pos,self.rig.stops)]}


def apply_profile(base, report, source):
    from .plant import Plant
    if source == "hardware":
        if not hardware_measurement_current():
            raise Fault("Cần đo lại sau khi đổi thông số I/O")
        report = json.loads(MEASURED.read_text(encoding="utf-8"))
        if report.get("source") != "gpio" or set(report["axes"]) != set(AXES):
            raise Fault("Thiếu phép đo đầy đủ từ máy")
    if report is None:
        raise Fault("Chưa có kết quả")
    cfg = resized(base, report["travel_mm"])
    if source == "hardware":
        cfg["axis_steps_per_mm"] = {
            axis: positive(report["axes"][axis]["steps_per_mm"], .1, 10000, axis) for axis in AXES
        }
        cfg["collision_gap_mm"] = max(cfg["collision_gap_mm"],positive(report["reference_gap_mm"],10,2000,"Mốc X"))
        if cfg["initial_mm"][3]-cfg["initial_mm"][0] < cfg["collision_gap_mm"]:
            cfg["initial_mm"][0], cfg["initial_mm"][3] = 0,cfg["travel_mm"]["x"]
        if cfg["travel_mm"]["x"] <= 2.1*cfg["collision_gap_mm"]:
            raise Fault("Khoảng X quá ngắn cho hai dầm")
    model = Plant(cfg)
    save_measurement(PROFILE, {"travel_mm":cfg["travel_mm"],"source":source,
                               "axis_steps_per_mm":cfg.get("axis_steps_per_mm", {}),
                               "collision_gap_mm":cfg["collision_gap_mm"]})
    return model


def hardware_measurement_current():
    from .calibrate import wiring_path
    return MEASURED.is_file() and MEASURED.stat().st_mtime_ns >= wiring_path().stat().st_mtime_ns
