"""End-to-end test of C firmware pulses, socket feedback and HTTP controls."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

HERE = Path(__file__).resolve().parent


class SignalTest(unittest.TestCase):
    def test_profile_has_ordered_intervals_and_respects_velocity(self):
        from simulation.calibrate import STEP_TEST_SETTINGS
        from simulation import signal_test

        try:
            import ruckig
        except ImportError:
            self.skipTest("Optional Pi motion libraries are not installed")
        profile = {name: limits[0] for name, limits in STEP_TEST_SETTINGS.items()}
        times, duration = signal_test.pulse_plan(profile)
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        self.assertEqual(len(times), profile["test_steps"])
        self.assertGreaterEqual(min(gaps), 1 / profile["test_speed"] - 1e-7)
        self.assertGreater(gaps[0], gaps[len(gaps) // 2])
        self.assertLess(times[-1], duration)

    def test_step_releases_both_outputs_if_stopped(self):
        from contextlib import nullcontext
        from threading import Event
        from simulation import signal_test

        try:
            from gpiod.line import Value
        except ImportError:
            self.skipTest("Optional Pi motion libraries are not installed")
        step, direction = Mock(), Mock()
        step.get_value.return_value = Value.ACTIVE
        direction.get_value.return_value = Value.ACTIVE
        lines = {"step": (step, 35), "dir": (direction, 34)}
        cancel = Event()
        def check():
            if cancel.is_set():
                raise ValueError("stopped")
        with patch.object(signal_test, "pulse_plan", return_value=([0.001], .01)), \
                patch.object(signal_test, "gpio_lines", return_value=nullcontext(lines)):
            with self.assertRaises(ValueError):
                signal_test.step_test((3, 5), 1, {"test_pulse_us": 50}, check, cancel, cancel.set)
        step.set_value.assert_called_with(35, Value.INACTIVE)
        direction.set_value.assert_called_with(34, Value.INACTIVE)

    def test_pwm_disables_after_readback(self):
        from simulation import signal_test

        class PWM:
            enabled = False
            duty_cycle_ns = 0

            def enable(self):
                self.enabled = True

            def disable(self):
                self.enabled = False

        from contextlib import nullcontext
        pwm = PWM()
        with patch.object(signal_test, "pwm_channel"), \
                patch.object(signal_test, "open_boot_pwm", return_value=nullcontext(pwm)):
            result = signal_test.pwm_test("servo_pwm", 37, Mock(), Mock(), 1600)
        self.assertEqual(result["duty_ns"], 1600000)
        self.assertEqual(result["period_ns"], 20000000)
        self.assertFalse(pwm.enabled)


class MaskFill(unittest.TestCase):
    def test_limits_fill_and_respects_other_masks(self):
        import numpy as np
        from simulation.mask_postprocess import fill_enclosed

        mask = np.zeros((28, 28), dtype=bool)
        mask[4:24, 3:25] = True
        mask[7:9, 5:7] = False
        mask[12:17, 10:15] = False
        mask[20:22, 3:8] = False  # Connected to the outside.
        limited, holes, pixels = fill_enclosed(mask, 4)
        self.assertEqual((holes, pixels), (1, 4))
        self.assertTrue(limited[7:9, 5:7].all())
        filled, holes, pixels = fill_enclosed(mask, 0)
        self.assertEqual((holes, pixels), (2, 29))
        self.assertFalse(filled[20:22, 3:8].any())
        occupied = np.zeros_like(mask)
        occupied[8, 6] = True
        protected, holes, pixels = fill_enclosed(mask, 0, occupied)
        self.assertEqual((holes, pixels), (1, 25))
        self.assertFalse(protected[7:9, 5:7].any())


class CameraFallback(unittest.TestCase):
    def test_missing_usb_keeps_segmentation(self):
        from simulation import vision
        import numpy as np

        mask = np.zeros((480, 640), dtype=bool)
        mask[100:110, 140:150] = True
        channel = Mock()
        with patch.object(vision, 'camera_frame', side_effect=ValueError('missing')), \
                patch.object(vision, 'segment', return_value=(mask, .5)):
            result = vision.sample(channel, Mock(), 'auto')
        self.assertEqual(result['camera'], 'virtual')
        self.assertEqual(result['coordinates'], 'mask')
        self.assertEqual(result['cx'], 144.5)
        self.assertTrue(channel.sendall.call_args.args[0].startswith(b'J\xff\xd8'))

    def test_npu_error_preserves_usb_frame(self):
        from simulation import vision
        frame = vision.virtual_frame()
        with patch.object(vision, 'camera_frame', return_value=frame), \
                patch.object(vision, 'segment', side_effect=OSError('unavailable')):
            result = vision.sample(Mock(), Mock(), 'auto')
        self.assertEqual(result['camera'], 'usb')
        self.assertEqual(result['coordinates'], 'fixture')
        self.assertEqual(result['pixels'], 0)
        self.assertTrue(result['fallback'])

    def test_no_hardware_still_returns_preview(self):
        from simulation import vision
        channel = Mock()
        with patch.object(vision, 'camera_frame', side_effect=ValueError('missing')):
            result = vision.sample(channel, Mock(), 'no_npu')
        self.assertEqual(result['camera'], 'virtual')
        self.assertEqual(result['processor'], 'simulation')
        self.assertEqual(len(result['fallback']), 2)
        self.assertTrue(channel.sendall.called)


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='simulation-test-')
        root = Path(cls.temp.name)
        shutil.copytree(HERE, root / 'simulation', ignore=shutil.ignore_patterns('__pycache__'))
        (root / 'control').mkdir()
        for name in ('control/supervisor.py', 'metrics.py', 'protocol.py', 'memory_guard.py'):
            shutil.copy2(HERE.parent / name, root / name)
        (root / 'firmware').mkdir()
        shutil.copy2(HERE.parent / 'firmware/simulation.c', root / 'firmware/simulation.c')
        shutil.copy2(HERE.parent / 'firmware/main.c', root / 'firmware/main.c')
        shutil.copy2(HERE.parent / 'firmware/axis_io.json', root / 'firmware/axis_io.json')
        config = json.loads((root / 'simulation/config.json').read_text())
        config.update({'travel_mm': {'x': 30, 'y': 20, 'z': 10},
                       'steps_per_mm': {'x': 1, 'y': 1, 'z': 1},
                       'collision_gap_mm': 4, 'initial_mm': [1, 10, 1, 5, 10, 1],
                       'step_interval_ms': 15, 'cutter_ms': 240, 'auto_demo': False})
        cls.root = root
        (root / 'simulation/config.json').write_text(json.dumps(config))
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0)); port = s.getsockname()[1]
        cls.base = f'http://127.0.0.1:{port}'
        entry = ('from simulation.workers import Runtime; from simulation.main import main; '
                 'Runtime.npu_ready = property(lambda self: not self.guard.active and '
                 'all(p.exists() for p in self.npu_files[1:])); main()')
        cls.proc = subprocess.Popen(['python3', '-B', '-c', entry], cwd=root,
                                    env={**os.environ, 'SIM_PORT': str(port)},
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            if cls.proc.poll() is not None:
                raise RuntimeError(cls.proc.stdout.read())
            try:
                html = urlopen(cls.base + '/', timeout=.2).read().decode()
                cls.token = re.search(r"window.SIM_TOKEN='([^']+)'", html).group(1)
                status = cls.status()
                if status['connected'] and status['workers']['vision']['state'] == 'ready':
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.05)
        else:
            raise RuntimeError('Simulation startup timed out')

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(timeout=5); cls.proc.stdout.close(); cls.temp.cleanup()

    @classmethod
    def status(cls):
        return json.load(urlopen(cls.base + '/api/status', timeout=2))

    def action(self, **data):
        if data.get('action') in ('step', 'cycle'):
            data.setdefault('source', 'fixture')
        request = Request(self.base + '/api/action', data=json.dumps(data).encode(),
                          headers={'Content-Type': 'application/json', 'X-Simulation-Token': self.token})
        return json.load(urlopen(request, timeout=2))

    def setUp(self):
        self.action(action='reset')
        self.idle()

    def idle(self):
        for _ in range(100):
            state = self.status()
            if not state['moving']:
                return state
            time.sleep(.025)
        self.fail('Movement did not finish')

    def move(self, axis, delta):
        self.action(action='move', axis=axis, delta=delta)
        return self.idle()

    def test_01_socket_motion_limits_and_stop(self):
        s = self.status()
        self.assertEqual(len(s['switches']), 13)
        self.assertTrue(s['switches']['collision'])
        s = self.move('circle_x', 1)
        self.assertEqual(s['reason'], 'collision')
        self.assertEqual(s['positions_mm']['circle_x'], 1)
        s = self.move('triangle_x', -1)
        self.assertEqual(s['reason'], 'collision')
        self.assertEqual(s['positions_mm']['triangle_x'], 5)
        s = self.move('triangle_x', 5)
        self.assertEqual(s['positions_mm']['triangle_x'], 10)
        self.assertFalse(s['switches']['collision'])
        for axis in ['circle_x', 'circle_y', 'circle_z', 'triangle_x', 'triangle_y', 'triangle_z']:
            before = self.status()['positions_mm'][axis]
            s = self.move(axis, 1)
            self.assertEqual(s['positions_mm'][axis], before + 1, axis)
            self.assertGreaterEqual(s['pulses'][axis], 1)
        s = self.move('circle_z', -10)
        self.assertEqual(s['positions_mm']['circle_z'], 0)
        self.assertTrue(s['switches']['circle_z_min'])
        self.assertEqual(s['reason'], 'limit')
        s = self.move('circle_z', 20)
        self.assertEqual(s['positions_mm']['circle_z'], 10)
        self.assertTrue(s['switches']['circle_z_max'])
        self.assertEqual(s['reason'], 'limit')
        self.action(action='move', axis='triangle_y', delta=-10)
        time.sleep(.04)
        self.action(action='stop')
        s = self.idle()
        self.assertEqual(s['reason'], 'stopped')
        self.assertGreater(s['positions_mm']['triangle_y'], 1)
        stopped = s['positions_mm']['triangle_y']
        time.sleep(.1)
        self.assertEqual(self.status()['positions_mm']['triangle_y'], stopped)

    def test_02_reject_untrusted_and_invalid_control(self):
        data = json.dumps({'action': 'move', 'axis': 'circle_x', 'delta': 1}).encode()
        request = Request(self.base + '/api/action', data=data, headers={'Content-Type': 'application/json'})
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=2)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        with self.assertRaises(HTTPError) as error:
            self.action(action='move', axis='circle_x', delta=101)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def wait_for(self, predicate, timeout=5):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            s = self.status()
            if predicate(s):
                return s
            time.sleep(.025)
        self.fail(str((s['cycle'], s['reason'], s['workers'], s['events'][-4:])))

    def test_03_manual_tools_and_switches(self):
        self.action(action='cut')
        self.wait_for(lambda s: s['dc_on'])
        self.action(action='stop')
        self.assertFalse(self.idle()['dc_on'])
        self.action(action='cut')
        self.wait_for(lambda s: s['dc_on'])
        self.assertFalse(self.idle()['dc_on'])
        self.action(action='servo', state='closed')
        self.assertEqual(self.idle()['servo_deg'], 85)
        self.action(action='servo', state='open')
        self.assertEqual(self.idle()['servo_deg'], 20)
        self.action(action='switch', name='circle_y_max', enabled=True)
        blocked = self.move('circle_y', 1)
        self.assertEqual(blocked['reason'], 'limit')
        self.assertEqual(blocked['pulses']['circle_y'], 0)
        self.assertEqual(self.move('circle_y', -1)['positions_mm']['circle_y'], 9)
        self.action(action='switch', name='circle_y_max', enabled=False)
        self.action(action='pulse', axis='circle_y', delta=1)
        self.assertEqual(self.idle()['positions_mm']['circle_y'], 10)

    def test_04_step_through_and_resume(self):
        self.action(action='step', bin=3)
        for i in range(4):
            s = self.wait_for(lambda s: s['cycle']['phase'] == 'paused')
            self.assertEqual(s['cycle']['index'], i)
            if i < 3:
                self.action(action='step')
        self.assertTrue(s['piece']['cut'])
        self.assertFalse(s['dc_on'])
        self.action(action='cycle')
        held = self.wait_for(lambda s: s['piece']['state'] == 'held')
        self.assertEqual(held['servo_deg'], 85)
        end = self.wait_for(lambda s: s['cycle']['phase'] == 'done')
        self.assertEqual(end['counts'], [0, 0, 1])
        self.assertEqual(end['piece']['state'], 'bin')
        self.assertEqual(end['servo_deg'], 20)
        self.assertTrue(all(end['pulses'].values()))
        self.assertFalse((self.root / '.run/fw.sock').exists())

    def test_05_cycle_limit_stop_and_manual_override(self):
        self.action(action='switch', name='circle_x_max', enabled=True)
        self.action(action='cycle')
        s = self.wait_for(lambda s: s['cycle']['phase'] == 'aborted')
        self.assertEqual(s['reason'], 'limit')
        self.assertFalse(s['dc_on'])
        self.action(action='switch', name='circle_x_max', enabled=False)
        self.action(action='cycle')
        self.wait_for(lambda s: s['dc_on'])
        with self.assertRaises(HTTPError) as error:
            self.action(action='move', axis='circle_x', delta=1)
        error.exception.close()
        self.action(action='stop')
        s = self.idle()
        self.assertFalse(s['dc_on'])
        self.assertEqual(s['counts'], [0, 0, 0])
        self.assertEqual(s['cycle']['phase'], 'aborted')
        self.assertEqual(self.move('circle_z', -1)['reason'], 'done')

    def test_06_isolated_restarts_and_crashes(self):
        for name, other in [('vision', 'io'), ('io', 'vision')]:
            for crash in (False, True):
                workers = self.status()['workers']
                old = workers[name]['pid']
                self.assertEqual(workers['control']['pid'], self.proc.pid)
                self.assertEqual(os.sched_getaffinity(old), set(workers[name]['cores']))
                self.action(action='cut')
                self.wait_for(lambda s: s['dc_on'])
                if crash:
                    # Only terminate a verified child of this temporary test process.
                    status = Path(f'/proc/{old}/status').read_text()
                    self.assertIn(f'PPid:\t{self.proc.pid}\n', status)
                    os.kill(old, signal.SIGKILL)
                else:
                    self.action(action='reset_' + name)
                s = self.wait_for(lambda s: s['workers'][name]['pid'] != old and
                                  s['workers'][name]['state'] == 'ready' and not s['moving'])
                self.assertFalse(s['dc_on'])
                self.assertEqual(s['workers'][other]['pid'], workers[other]['pid'])
                self.assertEqual(s['workers'][name]['restarts'], workers[name]['restarts'] + 1)
                self.assertEqual(self.move('circle_y', 1)['reason'], 'done')

    def test_07_reset_mid_move(self):
        initial = self.status()
        self.action(action='seek', axis='triangle_x', delta=1)
        self.wait_for(lambda s: s['pulses']['triangle_x'] >= 2)
        self.action(action='reset')
        s = self.idle()
        self.assertEqual(s['positions_mm'], initial['positions_mm'])
        self.assertEqual(s['pulses'], initial['pulses'])
        self.assertEqual(s['workers']['io']['pid'], initial['workers']['io']['pid'])
        self.assertEqual(s['reason'], 'ready')

    def test_08_all_destinations(self):
        for dest in (1, 2, 3):
            self.action(action='cycle', bin=dest)
            s = self.wait_for(lambda s: s['cycle']['phase'] == 'done')
            self.assertEqual(s['counts'], [int(i <= dest) for i in (1, 2, 3)])
            self.assertEqual(s['piece']['bin'], dest)
            self.assertTrue(s['piece']['cut'])
            self.assertFalse(s['moving'])

    def test_09_cut_stops_on_z_switch(self):
        self.action(action='cycle')
        start = self.wait_for(lambda s: s['dc_on'])
        self.assertEqual(start['operation'], 'plunge')
        self.action(action='switch', name='circle_z_max', enabled=True)
        end = self.wait_for(lambda s: s['cycle']['phase'] == 'aborted')
        self.assertFalse(end['dc_on'])
        self.assertFalse(end['piece']['cut'])
        self.assertEqual(end['reason'], 'limit')
        self.assertLess(end['positions_mm']['circle_z'], start['layout']['cut_z'])
        self.assertEqual(self.move('circle_z', -1)['reason'], 'done')

    def test_10_frozen_firmware_watchdog(self):
        before = self.status()
        pid = before['workers']['io']['pid']
        self.assertIn(f'PPid:\t{self.proc.pid}\n', Path(f'/proc/{pid}/status').read_text())
        self.action(action='seek', axis='triangle_x', delta=1)
        self.wait_for(lambda s: s['pulses']['triangle_x'] > 0)
        os.kill(pid, signal.SIGSTOP)
        stopped = self.status()
        recovered = self.wait_for(lambda s: s['workers']['io']['pid'] != pid and s['connected'], 9)
        self.assertFalse(recovered['moving'])
        self.assertFalse(recovered['dc_on'])
        self.assertEqual(recovered['workers']['vision']['pid'], before['workers']['vision']['pid'])
        self.assertEqual(recovered['positions_mm'], stopped['positions_mm'])
        self.assertEqual(self.move('triangle_x', 1)['reason'], 'done')

    def test_11_cancel_scan_and_reject_stale_result(self):
        self.action(action='cycle')
        self.wait_for(lambda s: s['scanning'])
        self.action(action='stop')
        s = self.wait_for(lambda s: not s['scanning'])
        self.assertIsNone(s['vision'])
        self.assertEqual(s['cycle']['phase'], 'aborted')
        self.assertFalse(s['moving'])
        self.assertFalse(any(s['pulses'].values()))

    def test_13_text_prompt_reports_no_match_before_io(self):
        import cv2
        import numpy as np

        # An isolated worker exercises the text protocol without installing PyTorch in the test runtime.
        folder = self.root / "sam31"
        (folder/"calibration").mkdir(parents=True)
        (folder/"sam3.1_multiplex.pt").touch()
        cv2.imwrite(str(folder/"calibration/example.jpg"), np.zeros((24, 32, 3), np.uint8))
        executable = self.root/".run/sam-text/bin/python"
        executable.parent.mkdir(parents=True)
        executable.write_text("""#!/usr/bin/env python3
import json, struct, sys
import numpy as np
for line in sys.stdin.buffer:
    data = json.loads(line)
    img = sys.stdin.buffer.read(data["bytes"])
    w, h = struct.unpack(">II", img[16:24])
    prompts = data["prompts"] if data["conf"] <= .5 else []
    detections = [{"label": name, "score": .5} for name in prompts]
    print(json.dumps({"label": data["prompts"][0], "score": .5, "seconds": .1,
                      "detections": detections}), flush=True)
    for index, name in enumerate(prompts):
        mask = np.zeros((h, w), dtype=np.uint8)
        if len(prompts) == 1:
            mask[0,:10] = 1
        else:
            x = 2 + 12 * index
            mask[3:11, x:x+8] = 1
            mask[6:8, x+3:x+5] = 0
        sys.stdout.buffer.write(np.packbits(mask).tobytes())
    sys.stdout.buffer.flush()
""")
        executable.chmod(0o700)

        args = dict(source="text", prompts=["drink carton"], text_camera="sample")
        with self.assertRaises(HTTPError) as error:
            self.action(action="scan", conf=.3, text_engine="npu", **args)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()
        (folder/"app").mkdir()
        (folder/"app/native.so").touch()
        (folder/"SAM 3.1 Quality.nb").touch()
        (folder/"text-npu").mkdir()
        for stage in range(0, 24, 4):
            for suffix in (".nb", ".json"):
                (folder / "text-npu" / f"text{stage:02d}_{stage+4:02d}{suffix}").touch()
        with self.assertRaises(HTTPError) as error:
            self.action(action="scan", conf=.3, text_engine="cpu", **args)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()
        self.action(action="scan", conf=.3, **args)
        result = self.wait_for(lambda state: state["vision"] and not state["scanning"])
        self.assertEqual(result["vision"]["label"], "drink carton")
        self.assertEqual(result["vision"]["pixels"], 10)
        self.assertEqual(result["vision"]["processor"], "npu")
        with urlopen(self.base + "/preview.jpg") as response:
            self.assertEqual(response.read(2), bytes((255, 216)))

        args_many = {**args, "prompts": ["paper wrapper", "foil packet"]}
        self.action(action="scan", conf=.3, fill_holes=True, max_hole_area=4, **args_many)
        multiple = self.wait_for(lambda state: not state["scanning"] and state["vision"]["fill_holes"])
        detections = multiple["vision"]["detections"]
        self.assertEqual([d["label"] for d in detections], args_many["prompts"])
        self.assertEqual([d["pixels"] for d in detections], [64, 64])
        self.assertEqual([d["filled_pixels"] for d in detections], [4, 4])
        self.assertEqual(multiple["vision"]["seconds"], .1)

        self.action(action="cycle", conf=.9, **args)
        rejected = self.wait_for(lambda state: state["cycle"]["phase"] == "aborted")
        self.assertEqual(rejected["vision"]["pixels"], 0)
        self.assertIsNone(rejected["vision"]["x"])
        self.assertFalse(any(rejected["pulses"].values()))
        self.assertFalse(rejected["dc_on"])

    def test_12_concurrent_move_and_reset(self):
        self.action(action='move', axis='triangle_x', delta=20)
        with self.assertRaises(HTTPError) as error:
            self.action(action='move', axis='circle_y', delta=1)
        error.exception.close()
        self.action(action='reset_io')
        s = self.wait_for(lambda s: s['connected'] and not s['moving'])
        self.assertEqual(s['pulses']['circle_y'], 0)
        self.assertEqual(self.move('circle_y', 1)['reason'], 'done')


if __name__ == '__main__':
    unittest.main(verbosity=2)
