"""Regression tests for camera bridge, workcell trajectories, follow recording,
recording management and looped product work orders.

All tests run against the in-memory STS bus; no camera, serial port or browser
is opened.  cv2 is intentionally absent from the delivery requirements.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "release_win11"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import Runtime  # noqa: E402
from so101_serial import JOINT_NAMES, SafetyError, STSBus, load_config  # noqa: E402
from test_regressions import EmulatedSerial  # noqa: E402


class FakeClock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FeatureFixture(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="so101-features-")
        self.addCleanup(self.tempdir.cleanup)
        self.config = load_config(ROOT / "config.yaml")
        self.config["_root"] = str(Path(self.tempdir.name))
        self.config["calibration"]["follower_file"] = None
        self.config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}
        self.clock = FakeClock()
        self.follower_transports = []
        self.leader_transports = []

        def factory(config, port=None, read_only=False):
            transport = EmulatedSerial()
            transport.port = port or "COM17"
            if read_only:
                self.leader_transports.append(transport)
                return STSBus(transport, read_only=True, timeout=0.02, port=transport.port)
            self.follower_transports.append(transport)
            return STSBus(transport, read_only=read_only, timeout=0.02, port=transport.port)

        self.runtime = Runtime(config=self.config, bus_factory=factory,
                               clock=self.clock, start_worker=False)
        self.addCleanup(self.runtime.close)

    def connect(self):
        self.runtime.connect(port="COM17")
        return self.follower_transports[-1]

    def armed(self):
        transport = self.connect()
        self.runtime.arm(confirm=True, client_id="owner")
        self.runtime.heartbeat("owner")
        return transport

    def following(self):
        follower = self.armed()
        self.runtime.connect_leader("COM18")
        self.runtime.set_teleop_follow(True, "owner")
        return follower, self.leader_transports[-1]

    def tick(self, seconds=0.05, heartbeat=True):
        self.clock.advance(seconds)
        if heartbeat:
            self.runtime.heartbeat("owner")
        self.runtime.step()

    @staticmethod
    def set_raw(transport, values):
        for mid, value in zip(range(1, 7), values):
            transport.memory[mid][56:58] = int(value).to_bytes(2, "little")

    @staticmethod
    def goal(transport, mid=1):
        return int.from_bytes(transport.memory[mid][42:44], "little")

    def record(self, transport, first, second, name="工位动作"):
        self.set_raw(transport, first)
        self.runtime.start_recording(name)
        self.clock.advance(0.25)
        self.set_raw(transport, second)
        result = self.runtime.stop_recording()
        return result, json.loads(Path(result["path"]).read_text(encoding="utf-8"))


class CameraBridgeTests(FeatureFixture):
    def test_optional_cv2_absence_reports_browser_mode_without_blocking(self):
        status = self.runtime.list_cameras()
        self.assertEqual(status["mode"], "browser_webrtc_ready")
        self.assertTrue(status["browser_fallback"])
        self.assertEqual(status["devices"], [])
        configured = self.runtime.configure_camera(index=0, mirror=False, width=640, height=480)
        self.assertEqual(configured["active_index"], 0)
        self.assertFalse(configured["mirror"])
        frame, info = self.runtime.camera_frame()
        self.assertIsNone(frame)
        self.assertFalse(info["frame_ready"])
        self.assertEqual(info["mode"], "browser_webrtc_ready")

    def test_camera_config_rejects_invalid_values(self):
        for kwargs in ({"index": -1}, {"index": 99}, {"index": True},
                       {"mirror": "yes"}, {"width": 10}, {"height": 9999}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.configure_camera(**kwargs)

    def test_status_exposes_camera_mode_without_opening_a_device(self):
        state = self.runtime.status()
        self.assertEqual(state["camera"]["mode"], "browser_webrtc_ready")
        self.assertEqual(state["camera"]["devices"], [])


class RecordingManagementTests(FeatureFixture):
    def test_rename_and_delete_keep_safe_file_names(self):
        transport = self.connect()
        result, payload = self.record(transport, [2000] * 6, [2100] * 6, "旧名称")
        renamed = self.runtime.rename_recording(result["recording_id"], "  新名称  ")
        self.assertEqual(renamed["name"], "新名称")
        reloaded = self.runtime.get_recording(result["recording_id"])
        self.assertEqual(reloaded["name"], "新名称")
        self.assertEqual(len(self.runtime.list_recordings()), 1)
        deleted = self.runtime.delete_recording(result["recording_id"])
        self.assertEqual(deleted["deleted"], result["recording_id"])
        self.assertEqual(self.runtime.list_recordings(), [])
        self.assertFalse(Path(result["path"]).exists())
        self.assertEqual(transport.writes, [])

    def test_rename_and_delete_reject_traversal_and_bad_names(self):
        self.connect()
        for ident in ("../config", "..\\config", "/tmp/recording", "a" * 32, "g" * 32):
            with self.subTest(ident=ident):
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.rename_recording(ident, "x")
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.delete_recording(ident)
        for name in ("", "   ", "\x01bad", "x" * 81):
            with self.subTest(name=name):
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.rename_recording("0" * 32, name)


class TrajectoryTests(FeatureFixture):
    def test_waypoints_are_fully_validated_before_any_goal_write(self):
        transport = self.armed()
        before = len(transport.writes)
        with self.assertRaises((ValueError, SafetyError)):
            self.runtime.run_trajectory([[2048] * 6, [4095] * 6], "owner")
        self.assertEqual(len(transport.writes), before)
        self.assertFalse(self.runtime.status()["playback"]["active"])

    def test_trajectory_requires_explicit_arm(self):
        transport = self.connect()
        with self.assertRaises((ValueError, SafetyError)):
            self.runtime.run_trajectory([[2048] * 6, [2100] * 6], "owner")
        self.assertEqual(transport.writes, [])

    def test_three_segment_pick_transfer_place_reaches_final_point(self):
        transport = self.armed()
        points = [[2200] * 6, [2350] * 6, [2500] * 6, [2400] * 6]
        state = self.runtime.run_trajectory(points, "owner", [0.0, 0.0, 0.0])
        self.assertTrue(state["playback"]["active"])
        self.assertEqual(state["playback"]["total"], 4)
        for _ in range(400):
            if not self.runtime.status()["playback"]["active"]:
                break
            self.tick(0.05)
        state = self.runtime.status()
        self.assertFalse(state["estop_latched"], state["error"])
        self.assertFalse(state["playback"]["active"])
        for memory, target in zip(transport.memory.values(), points[-1]):
            self.assertEqual(int.from_bytes(memory[42:44], "little"), target)
        self.assertEqual(state["playback"]["kind"], "trajectory")


class ProductOrderTests(FeatureFixture):
    def test_preset_and_recording_order_loops_and_reports_summary(self):
        transport = self.connect()
        result, _payload = self.record(transport, [2000] * 6, [2150] * 6, "取料")
        self.set_raw(transport, [2048] * 6)
        self.runtime.arm(confirm=True, client_id="owner")
        self.runtime.heartbeat("owner")
        state = self.runtime.run_product([
            {"type": "preset", "id": "builtin_center"},
            {"type": "recording", "id": result["recording_id"]},
        ], loops=2, client_id="owner")
        self.assertTrue(state["product"]["active"])
        self.assertEqual(state["product"]["loops"], 2)
        self.assertEqual(state["product"]["segments"], 6)
        for _ in range(800):
            if not self.runtime.status()["product"]["active"]:
                break
            self.tick(0.05)
        state = self.runtime.status()
        self.assertFalse(state["estop_latched"], state["error"])
        self.assertFalse(state["product"]["active"])
        summary = state["product"]["summary"]
        self.assertIsNotNone(summary)
        self.assertEqual(summary["segments"], 6)
        self.assertEqual(summary["loops"], 2)
        self.assertFalse(summary["aborted"])
        self.assertGreaterEqual(summary["duration_s"], 0.0)
        self.assertGreaterEqual(summary["max_tracking_error_deg"], 0.0)
        self.assertIsInstance(summary["soft_limit_hit"], bool)

    def test_soft_limit_contact_is_reported_in_summary(self):
        transport = self.connect()
        self.set_raw(transport, [2048] * 6)
        self.runtime.arm(confirm=True, client_id="owner")
        self.runtime.heartbeat("owner")
        self.runtime.save_preset("边界", [512, 512, 512, 512, 512, 512])
        preset_id = self.runtime.list_presets()[-1]["id"]
        self.runtime.run_product([{"type": "preset", "id": preset_id}], 1, "owner")
        for _ in range(200):
            if not self.runtime.status()["product"]["active"]:
                break
            self.tick(0.1)
        summary = self.runtime.status()["product"]["summary"]
        self.assertTrue(summary["soft_limit_hit"])

    def test_product_rejects_bad_actions_and_unknown_ids_without_motion(self):
        transport = self.armed()
        before = len(transport.writes)
        cases = (
            ([], 1),
            ([{"type": "recording", "id": "a" * 32}], 1),
            ([{"type": "preset", "id": "builtin_center"}], 0),
            ([{"type": "preset", "id": "builtin_center"}], 99),
            ([{"type": "other", "id": "x"}], 1),
        )
        for actions, loops in cases:
            with self.subTest(actions=actions, loops=loops):
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.run_product(actions, loops, "owner")
                self.assertEqual(len(transport.writes), before)

    def test_stop_finalizes_aborted_summary(self):
        transport = self.connect()
        self.set_raw(transport, [2048] * 6)
        self.runtime.arm(confirm=True, client_id="owner")
        self.runtime.heartbeat("owner")
        self.runtime.run_product([{"type": "preset", "id": "builtin_rest"}], 3, "owner")
        self.tick(0.1)
        self.runtime.disarm()
        state = self.runtime.status()
        self.assertFalse(state["product"]["active"])
        self.assertTrue(state["product"]["summary"]["aborted"])


class FollowEnhancementTests(FeatureFixture):
    def test_deadband_holds_follower_and_smoothing_config_is_validated(self):
        follower, _leader = self.following()
        self.runtime.set_teleop_config(deadband_raw=40, smoothing=0.4)
        self.assertEqual(self.runtime.settings["follow_deadband_raw"], 40)
        self.assertAlmostEqual(self.runtime.settings["follow_smoothing"], 0.4)
        self.set_raw(self.leader_transports[-1], [2058] * 6)
        self.tick(0.05)
        # 10 raw < 40 raw deadband: the follower command must not move.
        self.assertEqual([round(v) for v in self.runtime._teleop_cmd], [2048] * 6)
        for kwargs in ({"deadband_raw": -1}, {"deadband_raw": 101},
                       {"smoothing": -0.1}, {"smoothing": 1.0}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises((ValueError, SafetyError)):
                    self.runtime.set_teleop_config(**kwargs)
        self.assertEqual(self.leader_transports[-1].writes, [])

    def test_follow_and_record_saves_replayable_action_without_leader_writes(self):
        follower, leader = self.following()
        self.runtime.start_follow_recording("边跟边录")
        self.assertTrue(self.runtime.status()["recording"]["active"])
        for value in (2060, 2100, 2160, 2200):
            self.set_raw(leader, [value] * 6)
            self.tick(0.25)
        saved = self.runtime.stop_recording()
        self.assertGreaterEqual(saved["samples"], 2)
        payload = json.loads(Path(saved["path"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "so101.recording.v1")
        self.assertEqual(payload["name"], "边跟边录")
        self.assertGreaterEqual(len(payload["frames"]), 2)
        self.assertEqual(leader.writes, [])
        self.assertTrue(follower.writes)

    def test_follow_recording_is_saved_when_follow_stops(self):
        _follower, leader = self.following()
        self.runtime.start_follow_recording("跟随结束保存")
        for value in (2060, 2120):
            self.set_raw(leader, [value] * 6)
            self.tick(0.25)
        self.runtime.set_teleop_follow(False, "owner")
        recordings = self.runtime.list_recordings()
        self.assertEqual(len(recordings), 1)
        self.assertEqual(recordings[0]["name"], "跟随结束保存")

    def test_follow_recording_requires_active_follow(self):
        self.armed()
        with self.assertRaises((SafetyError, ValueError)):
            self.runtime.start_follow_recording("未跟随")


    def test_follow_recording_survives_estop_after_torque_release(self):
        follower, leader = self.following()
        self.runtime.start_follow_recording("急停前跟随")
        for value in (2060, 2120, 2180):
            self.set_raw(leader, [value] * 6)
            self.tick(0.25)
        self.runtime.estop("测试急停")
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertEqual([m[40] for m in follower.memory.values()], [0] * 6)
        self.assertEqual(len(self.runtime.list_recordings()), 1)
        self.assertEqual(self.runtime.list_recordings()[0]["name"], "急停前跟随")
        self.assertEqual(leader.writes, [])


class HttpFeatureTests(FeatureFixture):
    def setUp(self):
        super().setUp()
        import http.client
        import threading
        from app import make_server
        self.http = http.client
        self.server = make_server(self.runtime, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.port = self.server.server_address[1]

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, token=None):
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None:
            body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-SO101-Token"] = token
        connection = self.http.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = raw
            return response.status, payload
        finally:
            connection.close()

    def token(self):
        status, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        return payload["csrf_token"]

    def test_camera_routes_fall_back_cleanly_without_cv2(self):
        status, payload = self.request("GET", "/api/cameras")
        self.assertEqual(status, 200)
        self.assertEqual(payload["mode"], "browser_webrtc_ready")
        status, payload = self.request("POST", "/api/camera/config", {"index": 1, "mirror": False}, self.token())
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["active_index"], 1)
        self.assertFalse(payload["result"]["mirror"])
        status, payload = self.request("GET", "/api/camera/frame")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["frame_ready"])

    def test_recording_rename_and_delete_routes(self):
        transport = self.connect()
        result, _payload = self.record(transport, [2000] * 6, [2100] * 6, "路由旧名")
        token = self.token()
        status, payload = self.request("POST", "/api/recordings/rename",
                                       {"recording_id": result["recording_id"], "name": "路由新名"}, token)
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["name"], "路由新名")
        status, payload = self.request("POST", "/api/recordings/delete",
                                       {"recording_id": result["recording_id"]}, token)
        self.assertEqual(status, 200)
        self.assertEqual(self.runtime.list_recordings(), [])

    def test_recording_delete_rejects_path_traversal(self):
        token = self.token()
        status, payload = self.request("POST", "/api/recordings/delete",
                                       {"recording_id": "../config"}, token)
        self.assertIn(status, (400, 409))
        self.assertFalse(payload["ok"])

    def test_ports_route_returns_denoised_order_and_legacy_count(self):
        rows = [
            SimpleNamespace(device="COM1", description="通信端口 (COM1)",
                            hwid=r"ACPI\PNP0501", vid=None, pid=None,
                            serial_number=None, location=None),
            SimpleNamespace(device="COM10", description="FTDI USB Serial Port (COM10)",
                            hwid="USB VID:PID=0403:6001", vid=0x0403, pid=0x6001,
                            serial_number="FTDI-10", location="1-1.3"),
            SimpleNamespace(device="COM4",
                            description="Standard Serial over Bluetooth link (COM4)",
                            hwid="", vid=None, pid=None, serial_number=None, location=None),
            SimpleNamespace(device="COM3", description="USB-SERIAL CH340 (COM3)",
                            hwid="USB VID:PID=1A86:7523", vid=0x1A86, pid=0x7523,
                            serial_number="CH340-3", location="1-1.2"),
            SimpleNamespace(device="/dev/ttyS0", description="n/a", hwid="PNP0501",
                            vid=None, pid=None, serial_number=None, location=None),
        ]
        with patch("serial.tools.list_ports.comports", return_value=rows), \
                patch("serial.Serial") as serial_class:
            status, payload = self.request("GET", "/api/ports")
        serial_class.assert_not_called()
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual([row["device"] for row in payload["ports"]],
                         ["COM3", "COM10", "COM1", "COM4", "/dev/ttyS0"])
        self.assertEqual([row["category"] for row in payload["ports"]],
                         ["usb", "usb", "com", "virtual", "legacy"])
        self.assertEqual([row["preferred"] for row in payload["ports"]],
                         [True, True, False, False, False])
        self.assertEqual([row["legacy"] for row in payload["ports"]],
                         [False, False, False, False, True])
        self.assertEqual(payload["legacy_count"], 1)
        with patch("serial.tools.list_ports.comports", return_value=rows[:4]):
            status, payload = self.request("GET", "/api/ports")
        self.assertEqual(status, 200)
        self.assertEqual(payload["legacy_count"], 0)

