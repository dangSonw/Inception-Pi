"""Sensor traces for the identical virtual and physical homing algorithm."""
from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from .calibrate import HEADER, pin_map, real_config
from .calibration import VirtualRig, apply_profile, simulation_settings
from .commissioning import Session
from .homing import AXES, HOME, INPUTS, Calibrator, Fault, step_period
from .plant import load_config


class CalibrationTest(unittest.TestCase):
    def setUp(self):
        self.base = load_config(saved=False)
        self.cfg = simulation_settings(self.base)
        self.span = {"x":1186, "y":566, "z":106}
        self.io = VirtualRig(self.cfg,self.span)

    def test_stop_reaches_native_gate_while_status_lock_is_held(self):
        from .main import Handler, TOKEN
        session = Session("virtual", "a"*32, self.base)
        lock = threading.Lock()
        commands = []
        runtime = SimpleNamespace(control=SimpleNamespace(session=session, command=commands.append),
                                  lock=lock, closed=False)
        body = b'{"action":"stop"}'
        handler = SimpleNamespace(server=SimpleNamespace(runtime=runtime), path="/api/action",
                                  valid_host=lambda: True, reply=lambda *_: None, rfile=BytesIO(body),
                                  headers={"Content-Length": str(len(body)), "X-Simulation-Token": TOKEN})
        with ExitStack() as stack:
            fd = session.cancel.attach(stack)
            thread = threading.Thread(target=Handler.do_POST, args=(handler,))
            with lock:
                thread.start()
                self.assertTrue(select.select([fd], [], [], 1)[0])
                self.assertFalse(commands)
            thread.join(1)
            self.assertEqual(commands, [{"action":"stop"}])

    def test_native_step_interlock(self):
        # Only ioctl is mocked; poll, timestamps and edge reads use real Linux fds.
        source = r'''
#include "gpio_lines.c"
#include <assert.h>
static int input, high, low, fail_low;
int __wrap_ioctl(int fd, unsigned long op, struct gpio_v2_line_values *data) {
    if (op == GPIO_V2_LINE_GET_VALUES_IOCTL) {
        data->bits = input;
        return 0;
    }
    assert(fd == 42 && op == GPIO_V2_LINE_SET_VALUES_IOCTL);
    if (data->bits) high++;
    else if (fail_low) { fail_low = 0; errno = EIO; return -1; }
    else low++;
    return 0;
}
int main(void) {
    int line[2], stop[2], raised;
    assert(!pipe2(line, O_NONBLOCK) && !pipe2(stop, O_NONBLOCK));
    struct gpio_v2_line_event edge = {.id=GPIO_V2_LINE_EVENT_RISING_EDGE};
    #define pulse(mask,until) guarded_output(42,line,1,mask,stop[0],until,1,&raised)
    assert(!pulse(0, INT64_MAX) && raised && high == 1 && low == 1);
    input = 1;
    assert(pulse(0, INT64_MAX) == 1 && !raised && high == 1);
    assert(!pulse(1, INT64_MAX) && high == 2 && low == 2);
    input = 0;
    assert(write(line[1], &edge, sizeof(edge)) == sizeof(edge));
    assert(pulse(0, INT64_MAX) == 1 && !raised);
    assert(contact(line[0]) == 2 && high == 2);
    assert(pulse(0, 1) == 3 && !raised && high == 2);
    fail_low = 1;
    assert(pulse(0, INT64_MAX) < 0 && raised && high == 3 && low == 3);
    assert(write(stop[1], "!", 1) == 1);
    assert(pulse(0, INT64_MAX) == 2 && !raised && high == 3);
}
'''
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder)/"check"
            subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I",
                            Path(__file__).resolve().parents[1]/"firmware", "-x", "c", "-",
                            "-Wl,--wrap=ioctl", "-o", binary], input=source, text=True, check=True)
            subprocess.run([binary], check=True, timeout=3, cwd=folder)

    def test_commissioning_jog_and_lease(self):
        owner = "a"*32
        session = Session("virtual", owner, self.base)
        session.rig.speedup = 0

        def wait_for(state):
            end = time.monotonic() + 3
            while session.state != state and time.monotonic() < end:
                time.sleep(.01)
            self.assertEqual(session.state, state, session.error)

        session.thread.start()
        self.addCleanup(session.thread.join, 2)
        self.addCleanup(session.cancel.set)
        wait_for("ready")
        self.assertEqual(session.report["travel_mm"], self.base["travel_mm"])
        start = session.pulses["circle_y"]
        with self.assertRaises(Fault):
            session.jog("circle_y", 1, "pulse", "b"*32)
        session.jog("circle_y", -1, "pulse", owner)
        wait_for("ready")
        self.assertEqual(session.pulses["circle_y"], start)
        session.jog("circle_y", 1, "pulse", owner)
        wait_for("ready")
        self.assertEqual(session.snapshot()["positions"]["circle_y"], .2)
        session.deadline = time.monotonic() - 1
        session.renew(owner)
        wait_for("stopped")
        self.assertFalse(session.thread.is_alive())
        self.assertFalse(session.snapshot()["enabled"])
        self.assertIsNone(session.snapshot()["positions"]["circle_y"])
        trace = session.snapshot()["trace"]
        self.assertTrue(any(" ON" in item["reason"] for item in trace))
        self.assertEqual(trace[-1]["reason"], session.error)
        self.assertEqual(trace[-1]["pulses"], start + 1)

    def test_gpio_session_uses_measured_profile_and_releases_enable(self):
        source = self.base
        cfg = simulation_settings(source)
        rig = VirtualRig(cfg, {axis: value+6 for axis,value in source["travel_mm"].items()})
        levels = []

        class MockGPIO:
            def __init__(self, pins, stack):
                stack.callback(self.write, "enable", False)

            def write(self, key, value):
                levels.append((key, value))

            def __getattr__(self, name):
                return getattr(rig, name)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/".run").mkdir()
            measurement = root/"measurement.json"
            with patch.dict(os.environ, {"WS_REAL_MOTION":"1"}), \
                patch("simulation.commissioning.ROOT", root), \
                patch("simulation.commissioning.MEASURED", measurement), \
                patch("simulation.commissioning.real_config", return_value=cfg), \
                patch("simulation.commissioning.pin_map", return_value={}), \
                patch("simulation.commissioning.GPIO", MockGPIO):
                session = Session("gpio", "a"*32, source)
                session.thread.start()
                try:
                    deadline = time.monotonic() + 3
                    while session.state != "ready" and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertEqual(session.state, "ready", session.error)
                    self.assertEqual(levels, [("enable", True)])
                    saved = json.loads(measurement.read_text())
                    self.assertEqual(saved["source"], "gpio")
                    self.assertEqual(saved["travel_mm"], source["travel_mm"])
                finally:
                    session.cancel.set()
                    session.thread.join(2)
                self.assertEqual(levels, [("enable", True), ("enable", False)])

    def test_changed_size_two_independent_heads_and_targets(self):
        cal = Calibrator(self.io,self.cfg)
        report = cal.run()
        self.assertEqual(report["travel_mm"], {"x":1180, "y":560, "z":100})
        self.assertEqual(len(report["axes"]), 6)
        self.assertTrue(all(row["error_steps"] == 0 for row in report["axes"].values()))
        self.assertEqual(self.io.pos, [15,15,15,5915,15,15])
        for i,name in enumerate(AXES):
            target = 700.2 if i == 3 else 25.4
            cal.move_to(name,target)
            self.assertAlmostEqual((self.io.pos[i]-15)/5, target, places=6)
        with self.assertRaises(Fault):
            cal.move_to("circle_x",550)
        with self.assertRaises(Fault):
            cal.move_to("circle_y",2)

    def test_retract_from_live_switch(self):
        self.io.pos[2] = 0
        self.io.pos[5] = self.io.stops[5]
        self.assertEqual(Calibrator(self.io,self.cfg).run()["travel_mm"]["z"],100)

    def test_repeat_disagreement(self):
        original = self.io.read
        def shifted():
            bits = original()
            if self.io.counts[2] > 280 and self.io.pos[2] <= 4:
                bits.add(HOME[2])
            return bits
        self.io.read = shifted
        with self.assertRaisesRegex(Fault,"lặp"):
            Calibrator(self.io,self.cfg).run()

    def test_estop_collision_and_double_switch(self):
        for forced in ({"estop"},{"collision"},{"circle_z_min","circle_z_max"}):
            io = VirtualRig(self.cfg,self.span,forced)
            with self.assertRaises(Fault):
                Calibrator(io,self.cfg).run()
            self.assertFalse(any(io.counts))

    def test_stuck_contact(self):
        self.io.forced = {"circle_z_min"}
        with self.assertRaisesRegex(Fault,"kẹt"):
            Calibrator(self.io,self.cfg).run()
        self.assertEqual(self.io.counts[2],15)

    def test_missing_contact_limited(self):
        self.cfg["seek_cap_mm"]["z"] = 20
        with self.assertRaisesRegex(Fault,"100 xung"):
            Calibrator(self.io,self.cfg).run()
        self.assertEqual(sum(self.io.counts),100)

    def test_bounce_stops_without_an_extra_step(self):
        sample = self.io.read
        calls = 0
        def unstable():
            nonlocal calls
            states = sample()
            if HOME[2] in states:
                calls += 1
                if calls==3:
                    states.remove(HOME[2])
            return states
        self.io.read = unstable
        with self.assertRaisesRegex(Fault,"ổn định"):
            Calibrator(self.io,self.cfg).run()
        self.assertEqual(self.io.pos[2],0)

    def test_lost_reference_trips_guard(self):
        sample = self.io.read
        self.io.read = lambda: sample()-{"x_reference"}
        with self.assertRaisesRegex(Fault,"va chạm"):
            Calibrator(self.io,self.cfg).run()
        self.assertEqual(self.io.pos[3] - self.io.pos[0],700)

    def test_axis_specific_scales_and_shorter_rail(self):
        self.cfg["steps_per_mm"]["triangle_y"]=8
        self.io = VirtualRig(self.cfg,self.span)
        self.io.stops[4] -= 80
        report = Calibrator(self.io,self.cfg).run()
        self.assertEqual(report["travel_mm"]["y"],550)
        self.assertEqual(report["axes"]["circle_y"]["usable_mm"],560)

    def test_ramp_is_symmetric_and_bounded(self):
        curve = [step_period(1500,8000,i,600-i) for i in range(600)]
        self.assertGreater(curve[0],curve[300])
        self.assertEqual(curve,curve[::-1])
        self.assertGreaterEqual(min(curve),1/1500)

    def test_config_rejects_missing_and_duplicate_lines(self):
        cfg=real_config(Path(__file__).resolve().parents[1]/"firmware"/"axis_io.json")
        cfg["inputs"]["estop"]=None
        with self.assertRaises(Fault):
            pin_map(cfg)
        cfg["inputs"]=dict(zip(INPUTS,HEADER))
        self.assertEqual(len(pin_map(cfg,True)),13)
        cfg["inputs"]["collision"] = -cfg["inputs"]["estop"]
        with self.assertRaisesRegex(Fault,"Trùng"):
            pin_map(cfg,True)

    def test_atomic_profile_and_reload(self):
        measured = Calibrator(self.io,self.cfg).run()
        with tempfile.TemporaryDirectory() as folder:
            profile=Path(folder)/"profile.json"
            with patch("simulation.calibration.PROFILE",profile):
                model=apply_profile(self.base,measured,"fixture")
                self.assertEqual(load_config(),model.cfg)
                self.assertEqual(model.maximum,[5900,2800,500]*2)
                contents=profile.read_bytes()
                with self.assertRaises(Fault):
                    apply_profile(self.base,{"travel_mm":{"x":1}},"fixture")
                self.assertEqual(profile.read_bytes(),contents)
                self.assertEqual(json.loads(contents)["source"],"fixture")
