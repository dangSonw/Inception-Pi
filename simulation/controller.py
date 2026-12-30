"""Monitored demo and jog commands. Runtime serializes all events with one lock."""
from collections import deque
import time

from .plant import AXES, NAMES, SWITCHES, Plant, number, load_config
from .calibration import MEASURED, PROFILE, Trial, apply_profile
from .sequence import STAGES, cycle


class Controller:
    def __init__(self, workers, cfg):
        self.workers = workers
        self.plant = Plant(cfg)
        self.trial = None
        self.has_profile = PROFILE.exists()
        self.demo_pending = cfg["auto_demo"]
        self.log = deque(maxlen=80)
        self.serial = 0
        self.job = None
        self.stopping = False
        self.axis = None
        self.direction = 0
        self.reason = "ready"
        self.phase = "idle"
        self.index = 0
        self.queue = deque()
        self.single = False
        self.destination = 2
        self.source = "fixture"
        self.result = None
        self.error = ""
        self.note("Khởi tạo I/O mô phỏng")

    def note(self, text):
        self.serial += 1
        self.log.append({"id": self.serial, "time": time.strftime("%H:%M:%S"), "text": text})

    @property
    def measuring(self):
        return self.trial is not None and self.trial.status == "running"

    def snapshot(self):
        return {
            **self.plant.snapshot(), "connected": self.workers.ready("io"),
            "moving": bool(self.job or self.stopping or self.measuring),
            "calibration": self.trial.snapshot() if self.trial else None,
            "has_profile": self.has_profile, "has_hardware_measurement": MEASURED.is_file(),
            "axis": self.axis, "direction": self.direction,
            "operation": "stop" if self.stopping else self.job[0] if self.job else None,
            "target_steps": self.job[2] if self.job and self.job[0] in ("move", "plunge") else None,
            "reason": self.reason, "error": self.error,
            "demo_pending": self.demo_pending,
            "cycle": {"phase": self.phase, "index": self.index, "stages": STAGES,
                      "single": self.single, "bin": self.destination, "source": self.source},
            "vision": self.result, "events": list(self.log)[-30:],
        }

    def interrupt(self, reason, message, send_stop=True):
        if self.measuring:
            self.trial.rig.cancel.set()
        active_io = self.job and self.job[0] != "scan"
        self.job = None
        self.queue.clear()
        if self.phase in ("running", "paused"):
            self.phase = "aborted"
        self.single = False
        self.plant.dc = False
        self.reason = reason
        self.note(message)
        if send_stop and active_io and self.workers.ready("io"):
            # Reject in-flight STEP packets until the C worker confirms STOP.
            self.stopping = True
            self.workers.send_io("STOP")

    def worker_lost(self, name, message):
        if name == "io":
            self.stopping = False
        else:
            self.result = None
        self.error = message
        self.interrupt("disconnected", message, name != "io")

    def command(self, data):
        action = data["action"]
        if action == "demo":
            if not self.demo_pending:
                return
            if not self.workers.ready("io") or not self.workers.ready("vision"):
                raise ValueError("Đang khởi động tiến trình")
            action = "cycle"
            data = {"bin": 2, "source": "fixture"}
        self.demo_pending = False
        if action == "stop":
            self.interrupt("stopped", "Dừng theo yêu cầu")
            return
        if self.measuring:
            raise ValueError("Đang đo cảm biến · dùng Dừng để hủy")
        if action in ("reset_io", "reset_vision"):
            self.workers.restart("io" if action == "reset_io" else "vision")
            return
        if action == "reset":
            self.interrupt("ready", "Đặt lại vị trí, xung và công tắc ảo")
            self.plant.reset()
            self.phase, self.index, self.axis, self.direction = "idle", 0, None, 0
            self.error, self.result = "", None
            return
        if action == "switch":
            self.set_switch(data["name"], data["enabled"])
            return
        if action == "pause":
            if self.phase != "running":
                raise ValueError("Chưa chạy chu trình")
            self.single = True
            self.note("Sẽ tạm dừng khi hết bước")
            return
        if self.job or self.stopping:
            raise ValueError("Đang thực hiện lệnh")
        if action in ("cycle", "step"):
            self.start_cycle(data, action == "step")
            return
        if self.phase == "paused":
            raise ValueError("Dừng chu trình trước khi điều khiển tay")
        self.error = ""
        if action == "scan":
            self.check_scan("sam")
            self.source = "sam"
            self.begin(("scan",))
            return
        self.require_io()
        if action in ("calibrate", "use_trial", "use_hardware", "restore_dimensions"):
            self.calibration_command(action, data)
            return
        if action in ("move", "pulse", "seek"):
            job = self.jog(action, data)
        elif action == "cut":
            job = ("cut",)
        elif action == "servo" and data["state"] in ("open", "closed"):
            job = ("servo", self.plant.cfg["servo_" + data["state"] + "_deg"])
        else:
            raise ValueError("Lệnh không hợp lệ")
        self.phase, self.index = "idle", 0
        if not self.begin(job):
            self.reason = "done"

    def calibration_command(self, action, data):
        if self.plant.forced or self.plant.item == "held" or self.workers.scanning:
            raise ValueError("Bỏ ép công tắc, thả vật và chờ hoàn tất lệnh trước khi đo")
        if action == "calibrate":
            if not isinstance(data.get("distances"), dict):
                raise ValueError("Thiếu khoảng cách cảm biến")
            self.trial = Trial(self.plant.cfg, data["distances"])
            self.trial.thread.start()
            self.note("Đang đo trên bộ cảm biến ảo độc lập")
            return
        base = load_config(saved=False)
        if action == "restore_dimensions":
            model = Plant(base)
            PROFILE.unlink(missing_ok=True)
        elif action == "use_hardware":
            model = apply_profile(base, None, "hardware")
        else:
            if not self.trial or self.trial.status != "ready":
                raise ValueError("Chưa đo xong")
            model = apply_profile(base, self.trial.report, "fixture")
        self.plant, self.trial = model, None
        self.has_profile = PROFILE.is_file()
        self.phase, self.index, self.reason = "idle", 0, "ready"
        self.error, self.result, self.axis = "", None, None
        self.note("Đã cập nhật hành trình và đặt lại mô hình")

    def set_switch(self, name, enabled):
        if name not in SWITCHES or type(enabled) is not bool:
            raise ValueError("Công tắc không hợp lệ")
        if enabled:
            self.plant.forced.add(name)
        else:
            self.plant.forced.discard(name)
            if self.reason in ("limit", "collision") and not self.plant.switches()[name]:
                self.reason = "ready"
        self.note(("Ép ON " if enabled else "Bỏ ép ") + name)

    def require_io(self):
        if not self.workers.ready("io"):
            raise ValueError("Mất kết nối firmware ảo")

    def check_scan(self, source):
        if source not in ("fixture", "sam"):
            raise ValueError("Nguồn ảnh không hợp lệ")
        if not self.workers.ready("vision") or self.workers.scanning:
            raise ValueError("Thị giác đang bận hoặc mất kết nối")
        if source == "sam" and not self.workers.sam_available:
            raise ValueError("Cần bộ SAM, ảnh mẫu, NPU và đủ RAM để chạy")

    def jog(self, action, data):
        if data["axis"] not in AXES:
            raise ValueError("Trục không hợp lệ")
        i = AXES.index(data["axis"])
        delta = data["delta"]
        if not number(delta, -100, 100) or not delta:
            raise ValueError("Quãng đường phải khác 0 và tối đa 100 mm")
        if action == "seek":
            return ("move", i, self.plant.maximum[i] if delta > 0 else 0)
        steps = round(delta * self.plant.scale[i]) if action == "move" else (1 if delta > 0 else -1)
        if not steps:
            raise ValueError("Quãng đường nhỏ hơn một xung")
        return ("move", i, self.plant.pos[i] + steps)

    def start_cycle(self, data, single):
        self.require_io()
        if self.phase != "paused":
            if self.plant.item == "held":
                raise ValueError("Cần mở kẹp hoặc đặt lại mô hình")
            destination, source = data.get("bin", 2), data.get("source", "fixture")
            if type(destination) is not int or destination not in (1, 2, 3):
                raise ValueError("Chọn thùng từ 1 đến 3")
            self.check_scan(source)
            self.destination, self.source = destination, source
            self.plant.set_item(.5, .25)
            self.index = 0
            self.note(f"Bắt đầu chu trình → thùng {destination}")
        else:
            self.index += 1
        self.phase, self.single, self.error = "running", single, ""
        self.start_stage()

    def start_stage(self):
        self.note(f"Bước {self.index + 1} · {STAGES[self.index]}")
        self.queue = deque(cycle(self.plant, self.destination)[self.index])
        self.advance()

    def advance(self):
        while self.queue:
            if self.begin(self.queue.popleft()):
                return
        if self.phase != "running":
            return
        if self.index == len(STAGES) - 1:
            if self.plant.dropped_bin != self.destination:
                self.interrupt("error", "Chưa thả đúng thùng")
                return
            self.phase = "done"
            self.note(f"Hoàn thành · thùng {self.destination}")
        elif self.single:
            self.phase = "paused"
            self.note("Tạm dừng sau bước")
        else:
            self.index += 1
            self.start_stage()

    def begin(self, job):
        plant = self.plant
        kind = job[0]
        if kind == "scan":
            self.workers.scan(self.source)
            self.job, self.reason, self.result = job, "scanning", None
            self.note("SAM 3.1 · ảnh mẫu" if self.source == "sam" else "Đọc tọa độ giả lập")
            return True
        if kind == "move":
            _, i, target = job
            delta = target - plant.pos[i]
            if not delta:
                return False
            interval = plant.cfg["step_interval_ms"] * 1000
            if self.phase == "running":
                interval = round(1e6 / (plant.cfg["cycle_speed_mm_s"] * plant.scale[i]))
                interval = min(100000, max(100, interval))
            self.axis, self.direction = i, 1 if delta > 0 else -1
            message = f"MOVE {i} {delta} {interval}"
            desc = f"{NAMES[i]} · {delta:+d} xung"
        elif kind == "plunge":
            if "circle_z_max" in plant.forced:
                self.interrupt("limit", "Z cắt · Công tắc hành trình", False)
                return False
            delta = job[2] - plant.pos[2]
            ms = plant.cfg["cutter_ms"]
            self.axis, self.direction = 2, 1
            message = f"PLUNGE {delta} {ms}"
            desc = f"Dao DC · {ms} ms · Z cắt +{delta} xung"
        elif kind == "cut":
            ms = plant.cfg["cutter_ms"]
            message, desc = f"CUT {ms}", f"Dao DC · {ms} ms"
        else:
            if plant.angle == job[1]:
                return False
            message = f"SERVO {plant.angle} {job[1]}"
            desc = f"Servo · {plant.angle}° → {job[1]}°"
        self.workers.send_io(message)
        self.job, self.reason = job, "queued"
        self.note(desc)
        return True

    def vision_result(self, result, error=""):
        if self.job != ("scan",):
            return
        if error:
            self.error = error
            self.interrupt("error", error)
            return
        self.result = result
        if self.phase == "running":
            self.plant.set_item(result["x"], result["y"])
        self.note("Đã nhận tọa độ" if self.source == "fixture" else
                  f"SAM · {result['pixels']} px · {result['seconds']} s")
        self.job, self.reason = None, "done"
        self.advance()

    def feedback(self, args):
        """Return False to inhibit this pulse and cancel the remaining travel."""
        if args == ["STOP"]:
            self.stopping = False
            return True
        if self.stopping:
            return False
        if not self.job or self.job[0] == "scan":
            raise ValueError("Unexpected I/O feedback")
        kind = self.job[0]
        if args == ["DONE"]:
            if kind in ("move", "plunge") and self.plant.pos[self.axis] != self.job[2]:
                raise ValueError("Short STEP count")
            if self.plant.dc or (kind == "servo" and self.plant.angle != self.job[1]):
                raise ValueError("Incomplete tool motion")
            self.plant.finish_tool(kind)
            self.job, self.reason = None, "done"
            self.note("Hoàn tất lệnh")
            self.advance()
            return True
        if kind == "plunge" and args == ["CUT_TIMEOUT"]:
            self.error = "Hết thời gian chạy dao trước khi đạt độ sâu"
            self.interrupt("error", self.error, False)
            return False
        if kind in ("cut", "plunge") and args in (["DC", "1"], ["DC", "0"]):
            self.plant.dc = args[1] == "1"
        elif kind in ("move", "plunge"):
            i = self.axis
            remaining = self.job[2] - self.plant.pos[i]
            if int(args[1]) != i or int(args[2]) != self.direction or remaining * self.direction <= 0:
                raise ValueError("STEP/DIR mismatch")
            if args[0] == "STEP":
                block = self.plant.step(i, self.direction)
                if block:
                    message = "Khoảng cách chống va chạm" if block == "collision" else "Công tắc hành trình"
                    self.interrupt(block, NAMES[i] + " · " + message, False)
                    return False
            elif args[0] != "START" or int(args[3]) != abs(remaining):
                raise ValueError("Invalid START")
        elif kind == "servo" and args[0] == "ANGLE":
            angle = int(args[1])
            if not 0 <= angle <= 180 or abs(self.plant.angle - angle) > 3:
                raise ValueError("Invalid servo feedback")
            self.plant.angle = angle
        else:
            raise ValueError("Invalid output")
        self.reason = "moving"
        return True
