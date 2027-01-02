"""Virtual mechanics. Only a STEP accepted by this model changes an axis."""
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUN = ROOT / ".run" / "simulation"
AXES = ("circle_x", "circle_y", "circle_z", "triangle_x", "triangle_y", "triangle_z")
NAMES = ("X cắt", "Y cắt", "Z cắt", "X gắp", "Y gắp", "Z gắp")
SWITCHES = [axis + end for axis in AXES for end in ("_min", "_max")] + ["collision"]


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def load_config(saved=True):
    cfg = {"servo_open_deg": 20, "servo_closed_deg": 85, "cutter_ms": 1200,
           "cycle_speed_mm_s": 300, "auto_demo": True,
           **json.loads((HERE / "config.json").read_text(encoding="utf-8"))}
    frame = cfg["frame_m"]
    for key in ("width", "depth", "height"):
        if not number(frame[key], 0.1, 10):
            raise ValueError("Invalid frame_m." + key)
    for axis, dimension in zip("xyz", ("width", "depth", "height")):
        travel = cfg["travel_mm"][axis]
        scale = cfg["steps_per_mm"][axis]
        if not number(travel, .01, frame[dimension] * 1000 - 100):
            raise ValueError("Invalid travel_mm." + axis)
        if not number(scale, .01, 10000) or travel * scale < 2:
            raise ValueError("Invalid steps_per_mm." + axis)
    if not number(cfg["collision_gap_mm"], .01, cfg["travel_mm"]["x"]):
        raise ValueError("Invalid collision gap")
    if len(cfg["initial_mm"]) != 6:
        raise ValueError("Expected six initial positions")
    for axis, value in zip(AXES, cfg["initial_mm"]):
        if not number(value, 0, cfg["travel_mm"][axis[-1]]):
            raise ValueError("Initial position outside travel")
    for key, low, high in (("step_interval_ms", 1, 100), ("cutter_ms", 100, 5000),
                           ("servo_open_deg", 0, 180), ("servo_closed_deg", 0, 180),
                           ("cycle_speed_mm_s", 1, 2000)):
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError("Invalid " + key)
    if cfg["servo_closed_deg"] == cfg["servo_open_deg"] or type(cfg["auto_demo"]) is not bool:
        raise ValueError("Check servo angles and auto_demo")
    if saved:
        from .calibration import PROFILE, resized
        if PROFILE.exists():
            record = json.loads(PROFILE.read_text(encoding="utf-8"))
            cfg["collision_gap_mm"] = max(cfg["collision_gap_mm"], record["collision_gap_mm"])
            cfg = resized(cfg, record["travel_mm"])
            if record.get("axis_steps_per_mm"):
                cfg["axis_steps_per_mm"] = record["axis_steps_per_mm"]
    return cfg


class Plant:
    def __init__(self, config):
        self.cfg = config
        self.scale = [config.get("axis_steps_per_mm", {}).get(axis, config["steps_per_mm"][axis[-1]]) for axis in AXES]
        self.maximum = [math.floor(config["travel_mm"][name[-1]] * scale + 1e-8)
                        for name, scale in zip(AXES, self.scale)]
        self.gap = math.ceil(config["collision_gap_mm"] * self.scale[0] - 1e-8)
        self.initial = [min(limit, round(v * s)) for v, s, limit in zip(config["initial_mm"], self.scale, self.maximum)]
        if any(p > limit for p, limit in zip(self.initial, self.maximum)):
            raise ValueError("Initial position exceeds the last whole step")
        if self.bridge_gap(self.initial) < self.cfg["collision_gap_mm"] - 1e-8 or self.maximum[0] - self.gap < 3:
            raise ValueError("Check initial spacing and collision gap")
        # The knife parks left of every drop point. Quantise everything to pulses.
        self.park = min(round(self.maximum[0] * .03), (self.maximum[0] - self.gap) // 8)
        self.bins = [max(self.gap + self.park, round(self.maximum[0] * factor))
                     for factor in (.16, .50, .84)]
        if len(set(self.bins)) < 3:
            span = self.maximum[0] - self.gap - self.park
            self.bins = [self.gap + self.park + round(span * t) for t in (0, .5, 1)]
        self.bin_y = round(self.maximum[1] * .8)
        self.depth = round(self.maximum[2] * .82)
        # Leave clearance below the cutter hub. The jaws can travel further down.
        self.cut_depth = self.depth - min(self.depth // 3, round(29 * self.scale[2]))
        feed = min(self.cut_depth // 2, round(42 * self.scale[2]))
        self.approach = self.cut_depth - max(1, feed)
        self.reset()

    def reset(self):
        self.pos = self.initial.copy()
        self.pulses = [0] * 6
        self.directions = [0] * 6
        self.forced = set()
        self.dc = False
        self.angle = self.cfg["servo_open_deg"]
        self.counts = [0, 0, 0]
        self.set_item(.5, .25)

    def set_item(self, x, y):
        # The sample image covers only the reachable strip at the back of the frame.
        safe_left = self.gap + self.park
        safe_right = self.maximum[0] - self.gap
        if safe_right < safe_left:
            raise ValueError("Hai đầu không có vùng làm việc chung")
        self.pick_x = max(safe_left, min(safe_right, round(x * self.maximum[0])))
        self.pick_y = max(0, min(self.maximum[1], round(y * self.maximum[1])))
        self.item = "tray"
        self.cut = False
        self.dropped_bin = None

    def switches(self):
        states = {}
        for i, axis in enumerate(AXES):
            states[axis + "_min"] = self.pos[i] <= 0
            states[axis + "_max"] = self.pos[i] >= self.maximum[i]
        states["collision"] = self.bridge_gap(self.pos) <= self.cfg["collision_gap_mm"] + 1e-8
        for key in self.forced:
            states[key] = True
        return states

    def bridge_gap(self, positions):
        return positions[3]/self.scale[3] - positions[0]/self.scale[0]

    def grip_steps(self, steps, coordinate):
        return min(self.maximum[coordinate+3], round(steps*self.scale[coordinate+3]/self.scale[coordinate]))

    def step(self, index, direction):
        target = self.pos[index] + direction
        switch = AXES[index] + ("_max" if direction > 0 else "_min")
        if not 0 <= target <= self.maximum[index] or switch in self.forced:
            return "limit"
        if (index == 0 and direction > 0) or (index == 3 and direction < 0):
            next_gap = self.bridge_gap(self.pos) - 1/self.scale[index]
            if next_gap < self.cfg["collision_gap_mm"] - 1e-8 or "collision" in self.forced:
                return "collision"
        self.pos[index] = target
        self.pulses[index] += 1
        self.directions[index] = direction
        return None

    def finish_tool(self, kind):
        if (kind in ("cut", "plunge") and self.item == "tray" and
                self.pos[:3] == [self.pick_x, self.pick_y, self.cut_depth]):
            self.cut = True
        if kind != "servo":
            return
        if self.angle == self.cfg["servo_closed_deg"]:
            if self.item == "tray" and self.pos[3:] == [
                self.grip_steps(self.pick_x, 0), self.grip_steps(self.pick_y, 1), self.grip_steps(self.depth, 2)
            ]:
                self.item = "held"
        elif self.item == "held":
            bins = [self.grip_steps(value, 0) for value in self.bins]
            if self.pos[3] in bins and self.pos[4] == self.grip_steps(self.bin_y, 1):
                index = bins.index(self.pos[3])
                self.counts[index] += 1
                self.dropped_bin = index + 1
                self.item = "bin"
            else:
                self.item = "released"

    def snapshot(self):
        return {
            "positions_mm": {name: self.pos[i] / self.scale[i] for i, name in enumerate(AXES)},
            "pulses": dict(zip(AXES, self.pulses)),
            "directions": dict(zip(AXES, self.directions)),
            "switches": self.switches(), "forced": sorted(self.forced),
            "gap_mm": self.bridge_gap(self.pos),
            "dc_on": self.dc, "servo_deg": self.angle,
            "piece": {"state": self.item, "cut": self.cut, "bin": self.dropped_bin,
                      "x": self.pick_x / self.scale[0], "y": self.pick_y / self.scale[1]},
            "layout": {"bins_x": [v / self.scale[0] for v in self.bins],
                       "bins_y": self.bin_y / self.scale[1], "work_z": self.depth / self.scale[2],
                       "cut_z": self.cut_depth / self.scale[2]},
            "counts": list(self.counts), "config": self.cfg, "mode": "simulation",
        }
