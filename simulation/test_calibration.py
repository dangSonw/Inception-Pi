"""Sensor traces for the identical virtual and physical homing algorithm."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .calibrate import HEADER, pin_map, real_config
from .calibration import VirtualRig, apply_profile, simulation_settings
from .homing import AXES, HOME, INPUTS, Calibrator, Fault, step_period
from .plant import load_config


class CalibrationTest(unittest.TestCase):
    def setUp(self):
        self.base = load_config(saved=False)
        self.cfg = simulation_settings(self.base)
        self.span = {"x":1186, "y":566, "z":106}
        self.io = VirtualRig(self.cfg,self.span)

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
