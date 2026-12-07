"""Leader read-only bus, safe teleop following, presets and static asset tests.

Every test uses the emulated STS device from test_regressions; no operating
system serial port, no browser and no network access is involved.
"""

from __future__ import annotations

import copy
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "release_win11"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from app import Runtime, make_server, port_key, static_resource  # noqa: E402
from so101_serial import (  # noqa: E402
    ConfigError, JOINT_NAMES, SafetyError, SerialError, STSBus,
    expected_leader_ids, load_config, resolve_leader_port,
)
from test_regressions import EmulatedSerial  # noqa: E402


class FakeClock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class LeaderFixture(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="so101-leader-只读-")
        self.addCleanup(self.tempdir.cleanup)
        self.config = load_config(ROOT / "config.yaml")
        self.config["_root"] = str(Path(self.tempdir.name))
        self.config["calibration"]["follower_file"] = None
        self.config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}
        self.clock = FakeClock()
        self.follower_transports = []
        self.leader_transports = []
        self.leader_read_only = True

        def factory(config, port=None, read_only=False):
            transport = EmulatedSerial()
            transport.port = port or "COM17"
            if read_only:
                self.leader_transports.append(transport)
                return STSBus(transport, read_only=self.leader_read_only,
                              timeout=0.02, port=transport.port)
            self.follower_transports.append(transport)
            return STSBus(transport, read_only=read_only, timeout=0.02, port=transport.port)

        self.factory = factory
        self.runtime = Runtime(config=self.config, bus_factory=factory,
                               clock=self.clock, start_worker=False)
        self.addCleanup(self.close_runtime)

    def close_runtime(self):
        self.runtime.close()

    def connect_follower(self, port="COM17"):
        self.runtime.connect(port=port)
        return self.follower_transports[-1]

    def connect_leader(self, port="COM18"):
        self.runtime.connect_leader(port)
        return self.leader_transports[-1]

    def armed(self):
        transport = self.connect_follower()
        self.runtime.arm(confirm=True, client_id="owner")
        self.runtime.heartbeat("owner")
        return transport

    def following(self):
        follower = self.armed()
        leader = self.connect_leader()
        self.runtime.set_teleop_follow(True, "owner")
        return follower, leader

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

    @staticmethod
    def torque_states(transport):
        return [transport.memory[mid][40] for mid in range(1, 7)]


class LeaderConfigTests(unittest.TestCase):
    def test_old_config_without_leader_keys_still_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "配置.yaml"
            path.write_text("serial:\n  follower_port: COM10\ncalibration:\n  follower_file: null\n",
                            encoding="utf-8")
            config = load_config(path)
        self.assertIsNone(config["serial"]["leader_port"])
        self.assertIsNone(config["serial"]["leader_usb_serial"])
        self.assertEqual(config["serial"]["leader_expected_ids"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(expected_leader_ids(config), (1, 2, 3, 4, 5, 6))
        self.assertEqual(expected_leader_ids({}), (1, 2, 3, 4, 5, 6))

    def test_leader_config_rejects_auto_duplicates_and_bad_types(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "配置.yaml"
            for text in ("serial:\n  leader_port: auto\n",
                         "serial:\n  leader_port: /dev/ttyUSB0\n",
                         "serial:\n  leader_port: 18\n",
                         "serial:\n  leader_usb_serial: 7\n",
                         "serial:\n  leader_expected_ids: [1, 1, 3, 4, 5, 6]\n",
                         "serial:\n  leader_expected_ids: [1, 2, 3, 4, 5]\n",
                         "serial:\n  leader_expected_ids: [1, 2, 3, 4, 5, 300]\n"):
                with self.subTest(text=text):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(ConfigError):
                        load_config(path)

    def test_leader_port_is_never_scanned_without_configuration(self):
        with patch("so101_serial.discover_ports") as discover:
            for override in (None, "", "auto", "  AUTO "):
                with self.subTest(override=override):
                    with self.assertRaises(ConfigError):
                        resolve_leader_port({}, override)
            discover.assert_not_called()

    def test_leader_port_accepts_only_standard_com_names(self):
        self.assertEqual(resolve_leader_port({}, "COM18"), "COM18")
        self.assertEqual(resolve_leader_port({}, "com18"), "COM18")
        self.assertEqual(resolve_leader_port({}, "\\\\.\\COM18"), "COM18")
        self.assertEqual(resolve_leader_port({"serial": {"leader_port": "COM21"}}), "COM21")
        self.assertEqual(resolve_leader_port({"serial": {"leader_port": "COM21"}}, "auto"), "COM21")
        self.assertEqual(resolve_leader_port({"serial": {"leader_port": "COM21"}}, "COM22"), "COM22")
        for value in ("/dev/ttyUSB0", "socket://localhost:9000", "COM0", "COM1 & bad", 18):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    resolve_leader_port({}, value)

    def test_leader_usb_serial_matches_exactly_one_port(self):
        ports = [{"device": "COM5", "serial_number": "abc"},
                 {"device": "COM6", "serial_number": "xyz"}]
        with patch("so101_serial.discover_ports", return_value=ports):
            self.assertEqual(resolve_leader_port({"serial": {"leader_usb_serial": "abc"}}), "COM5")
            with self.assertRaises(SerialError):
                resolve_leader_port({"serial": {"leader_usb_serial": "missing"}})
        duplicated = ports + [{"device": "COM7", "serial_number": "abc"}]
        with patch("so101_serial.discover_ports", return_value=duplicated):
            with self.assertRaises(SerialError):
                resolve_leader_port({"serial": {"leader_usb_serial": "abc"}})


class LeaderReadOnlyTests(LeaderFixture):
    def test_leader_bus_is_read_only_and_never_receives_a_write(self):
        leader = self.connect_leader()
        state = self.runtime.status()
        self.assertTrue(state["leader"]["connected"])
        self.assertTrue(state["leader"]["read_only"])
        self.assertEqual(state["leader"]["port"], "COM18")
        self.assertEqual(len(state["leader"]["motors"]), 6)
        self.assertEqual(state["leader"]["error"], "")
        self.assertIsNone(state["leader"]["feedback_age_s"] if not state["leader"]["motors"] else None)
        self.assertEqual(leader.writes, [])
        self.assertEqual({packet[4] for packet in leader.packets} - {1, 2}, set())
        self.assertTrue(self.runtime.leader_bus.read_only)
        for operation in (lambda: self.runtime.leader_bus.set_torque(True),
                          lambda: self.runtime.leader_bus.release_torque(),
                          lambda: self.runtime.leader_bus.write_positions({1: 2048})):
            with self.assertRaises(SafetyError):
                operation()
        self.assertEqual(leader.writes, [])

    def test_writable_leader_bus_injection_is_rejected_and_closed(self):
        self.leader_read_only = False
        with self.assertRaises(SafetyError):
            self.runtime.connect_leader("COM18")
        self.assertFalse(self.runtime.status()["leader"]["connected"])
        self.assertTrue(self.leader_transports[-1].closed)
        self.assertEqual(self.leader_transports[-1].writes, [])

    def test_leader_cannot_reuse_the_follower_port(self):
        self.connect_follower("COM17")
        for port in ("COM17", "com17", "\\\\.\\COM17"):
            with self.subTest(port=port):
                with self.assertRaises(SafetyError):
                    self.runtime.connect_leader(port)
                self.assertEqual(len(self.leader_transports), 0)

    def test_follower_cannot_reuse_the_leader_port(self):
        self.connect_leader("COM18")
        for port in ("COM18", "com18", "\\\\.\\COM18"):
            with self.subTest(port=port):
                with self.assertRaises(SafetyError):
                    self.runtime.connect(port)
                self.assertEqual(len(self.follower_transports), 0)
        self.assertFalse(self.runtime.status()["connected"])

    def test_double_leader_mount_is_rejected(self):
        self.connect_leader("COM18")
        with self.assertRaises(SafetyError):
            self.runtime.connect_leader("COM19")
        self.assertEqual(len(self.leader_transports), 1)

    def test_leader_only_polling_reads_without_any_write(self):
        leader = self.connect_leader()
        self.assertFalse(self.runtime.status()["connected"])
        self.tick(0.25, heartbeat=False)
        self.tick(0.25, heartbeat=False)
        state = self.runtime.status()
        self.assertEqual(len(state["leader"]["motors"]), 6)
        self.assertEqual(state["leader"]["error"], "")
        self.assertIsNotNone(state["leader"]["feedback_age_s"])
        self.assertEqual(leader.writes, [])
        self.assertEqual(self.follower_transports, [])
        self.assertFalse(state["estop_latched"])

    def test_leader_read_failure_while_observing_never_touches_the_follower(self):
        follower = self.connect_follower()
        leader = self.connect_leader()
        leader.fail_reads = True
        self.tick(0.25, heartbeat=False)
        state = self.runtime.status()
        self.assertNotEqual(state["leader"]["error"], "")
        self.assertTrue(state["connected"])
        self.assertFalse(state["estop_latched"])
        self.assertEqual(follower.writes, [])
        self.assertEqual(leader.writes, [])

    def test_leader_read_failure_while_observing_backs_off_to_record_interval(self):
        follower = self.armed()
        leader = self.connect_leader()
        leader.fail_reads = True
        packets_before = len(leader.packets)
        for _ in range(3):
            self.tick(0.05)
        self.assertEqual(len(leader.packets), packets_before)
        # First failing observation poll fires once record_interval_s (0.2s) elapses.
        self.tick(0.06)
        self.assertNotEqual(self.runtime.status()["leader"]["error"], "")
        packets_after_failure = len(leader.packets)
        self.assertGreater(packets_after_failure, packets_before)
        # Subsequent 50ms ticks within record_interval_s must back off and not re-poll.
        for _ in range(3):
            self.tick(0.05)
        self.assertEqual(len(leader.packets), packets_after_failure)
        # Next retry fires only after another record_interval_s elapses.
        self.tick(0.06)
        self.assertGreater(len(leader.packets), packets_after_failure)
        state = self.runtime.status()
        self.assertTrue(state["armed"])
        self.assertFalse(state["estop_latched"])
        self.assertEqual(self.torque_states(follower), [1] * 6)
        self.assertEqual(leader.writes, [])

    def test_disconnect_leader_closes_without_writes_and_keeps_follower(self):
        follower = self.armed()
        leader = self.connect_leader()
        self.runtime.disconnect_leader()
        state = self.runtime.status()
        self.assertFalse(state["leader"]["connected"])
        self.assertEqual(state["leader"]["port"], "")
        self.assertEqual(state["leader"]["motors"], [])
        self.assertTrue(leader.closed)
        self.assertEqual(leader.writes, [])
        self.assertTrue(state["connected"])
        self.assertEqual(self.torque_states(follower), [1] * 6)

    def test_close_shuts_the_leader_port_down(self):
        leader = self.connect_leader()
        self.runtime.close()
        self.assertTrue(leader.closed)
        self.assertEqual(leader.writes, [])
        self.assertIsNone(self.runtime.leader_bus)


class TeleopFollowTests(LeaderFixture):
    def test_follow_requires_leader_owner_and_no_conflicting_activity(self):
        self.armed()
        with self.assertRaises(SafetyError):
            self.runtime.set_teleop_follow(True, "owner")
        self.connect_leader()
        with self.assertRaises(SafetyError):
            self.runtime.set_teleop_follow(True, "another-tab")
        with self.assertRaises(ValueError):
            self.runtime.set_teleop_follow("yes", "owner")
        self.runtime.set_target([2100] * 6, client_id="owner")
        with self.assertRaises(SafetyError):
            self.runtime.set_teleop_follow(True, "owner")
        self.assertFalse(self.runtime.status()["teleop"]["follow_enabled"])

    def test_follow_starts_from_the_current_pose_without_a_jump(self):
        follower, leader = self.following()
        state = self.runtime.status()
        self.assertTrue(state["teleop"]["follow_enabled"])
        self.assertTrue(state["teleop"]["ready"])
        self.assertEqual(state["teleop"]["offset_raw"], [0] * 6)
        self.assertEqual(state["mode"], "following")
        self.assertEqual(self.goal(follower), 2048)
        self.set_raw(leader, [2448] * 6)
        self.tick(0.05)
        self.assertEqual(self.goal(follower), 2048, "the first command must equal the anchored pose")
        self.tick(0.05)
        self.assertLessEqual(abs(self.goal(follower) - 2048), 1)
        self.assertEqual(leader.writes, [])

    def test_follow_offsets_are_relative_to_the_leader(self):
        follower = self.armed()
        self.set_raw(follower, [2000] * 6)
        self.runtime._observe()
        leader = self.connect_leader()
        self.set_raw(leader, [1900] * 6)
        self.runtime.set_teleop_follow(True, "owner")
        self.assertEqual(self.runtime.status()["teleop"]["offset_raw"], [100] * 6)
        self.set_raw(leader, [2000] * 6)
        for _ in range(120):
            self.tick(0.05)
        self.assertEqual(self.goal(follower), 2100)
        self.assertEqual(leader.writes, [])

    def test_follow_eases_in_and_respects_the_velocity_cap(self):
        follower, leader = self.following()
        self.set_raw(leader, [2448] * 6)
        goals = [self.goal(follower)]
        for _ in range(200):
            self.tick(0.05)
            goals.append(self.goal(follower))
        deltas = [abs(b - a) for a, b in zip(goals, goals[1:])]
        self.assertLessEqual(max(deltas[:3]), 1, "soft start must ease in")
        self.assertLessEqual(max(deltas), 11, "per-tick step must stay under 15 deg/s")
        self.assertEqual(goals[-1], 2448)
        self.assertEqual(self.runtime.status()["teleop"]["clamped_joints"], [2448] * 6)
        self.assertEqual(self.runtime.status()["teleop"]["clamped_joint_names"], [])
        self.assertEqual(leader.writes, [])

    def test_follow_deceleration_respects_acceleration_cap_to_arrival(self):
        dt = 0.05
        acceleration_cap = self.runtime.settings["max_acceleration_deg_s2"] * app_module.TICKS_PER_DEG
        for target in (2100, 2448, 3000):
            with self.subTest(target=target):
                self.runtime.close()
                self.runtime = Runtime(config=self.config, bus_factory=self.factory,
                                       clock=self.clock, start_worker=False)
                follower, leader = self.following()
                self.set_raw(leader, [target] * 6)
                prev_vel = tuple(self.runtime._teleop_vel)
                arrived = False
                for _ in range(300):
                    self.tick(dt)
                    cur_vel = tuple(self.runtime._teleop_vel)
                    for prev_v, cur_v in zip(prev_vel, cur_vel):
                        self.assertLessEqual(
                            abs(cur_v - prev_v) / dt,
                            acceleration_cap + 1e-6,
                            f"velocity jump {prev_v} -> {cur_v} exceeded acceleration_cap {acceleration_cap}",
                        )
                    prev_vel = cur_vel
                    if all(abs(c - target) < 1e-9 for c in self.runtime._teleop_cmd) and cur_vel == (0.0,) * 6:
                        arrived = True
                        break
                self.assertTrue(arrived, f"follow move did not settle to {target}")
                self.assertEqual(self.goal(follower), target)
                self.assertEqual(leader.writes, [])

    def test_follow_clamps_to_software_limits(self):
        follower, leader = self.following()
        self.set_raw(leader, [4000] * 6)
        for _ in range(400):
            self.tick(0.05)
        state = self.runtime.status()
        self.assertEqual(state["teleop"]["clamped_joints"], [3584] * 6)
        self.assertEqual(state["teleop"]["clamped_joint_names"], list(JOINT_NAMES))
        for mid in range(1, 7):
            self.assertEqual(self.goal(follower, mid), 3584)
        self.assertFalse(state["estop_latched"], state["error"])

    def test_leader_dropout_releases_the_follower_and_stops_following(self):
        follower, leader = self.following()
        self.set_raw(leader, [2300] * 6)
        self.tick(0.05)
        leader.fail_reads = True
        self.tick(0.05)
        state = self.runtime.status()
        self.assertFalse(state["teleop"]["follow_enabled"])
        self.assertIsNone(state["teleop"]["offset_raw"])
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertEqual(self.torque_states(follower), [0] * 6)
        self.assertEqual(leader.writes, [])

    def test_leader_single_turn_jump_stops_following(self):
        follower, leader = self.following()
        self.set_raw(leader, [3000] * 6)
        self.tick(0.05)
        self.set_raw(leader, [10] * 6)
        self.tick(0.05)
        state = self.runtime.status()
        self.assertFalse(state["teleop"]["follow_enabled"])
        self.assertTrue(state["estop_latched"])
        self.assertEqual(self.torque_states(follower), [0] * 6)
        self.assertEqual(leader.writes, [])

    def test_estop_stops_following_and_releases_the_follower(self):
        follower, leader = self.following()
        self.tick(0.05)
        self.runtime.estop("测试急停")
        state = self.runtime.status()
        self.assertFalse(state["teleop"]["follow_enabled"])
        self.assertIsNone(state["teleop"]["offset_raw"])
        self.assertEqual(state["teleop"]["clamped_joints"], [])
        self.assertEqual(state["teleop"]["clamped_joint_names"], [])
        self.assertEqual(self.torque_states(follower), [0] * 6)
        self.assertEqual(leader.writes, [])

    def test_heartbeat_timeout_stops_following(self):
        follower, leader = self.following()
        for _ in range(40):
            self.tick(0.05, heartbeat=False)
            if self.runtime.status()["estop_latched"]:
                break
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["teleop"]["follow_enabled"])
        self.assertEqual(self.torque_states(follower), [0] * 6)
        self.assertEqual(leader.writes, [])

    def test_disabling_follow_keeps_follower_torque_and_writes_nothing(self):
        follower, leader = self.following()
        self.tick(0.05)
        before = len(follower.writes)
        self.runtime.set_teleop_follow(False, "owner")
        state = self.runtime.status()
        self.assertFalse(state["teleop"]["follow_enabled"])
        self.assertTrue(state["armed"])
        self.assertEqual(state["mode"], "armed")
        self.assertEqual(self.torque_states(follower), [1] * 6)
        self.assertEqual(len(follower.writes), before)
        self.assertEqual(leader.writes, [])

    def test_motion_and_recording_are_refused_while_following(self):
        follower, leader = self.following()
        before = len(follower.writes)
        for call in (lambda: self.runtime.set_target([2200] * 6, client_id="owner"),
                     lambda: self.runtime.jog(0, 1.0, client_id="owner"),
                     lambda: self.runtime.start_recording("跟随中录制")):
            with self.subTest(call=call):
                with self.assertRaises(SafetyError):
                    call()
        self.assertEqual(len(follower.writes), before)
        self.assertEqual(leader.writes, [])

    def test_status_keeps_legacy_fields_and_adds_contract_fields(self):
        state = self.runtime.status()
        for key in ("connected", "armed", "estop_latched", "mode", "busy", "error", "port",
                    "motors", "limits", "motion_ready", "motion_block_reason", "settings",
                    "recording", "playback", "last_unload_verified", "last_unload_error",
                    "calibration_present", "calibration_warning", "feedback_age_s"):
            self.assertIn(key, state)
        self.assertEqual(set(state["leader"]), {"connected", "read_only", "port", "error",
                                                "motors", "feedback_age_s"})
        self.assertEqual(set(state["teleop"]), {"follow_enabled", "ready", "block_reason",
                                                "offset_raw", "clamped_joints", "clamped_joint_names"})
        self.assertEqual(len(state["presets"]), 5)
        self.assertEqual(state["teleop"]["block_reason"],
                         "请先挂载 7.4V 只读主臂并使能 12V 从臂")


class PresetTests(LeaderFixture):
    def test_builtin_presets_match_the_contract(self):
        rows = self.runtime.list_presets()
        self.assertEqual([row["id"] for row in rows],
                         ["builtin_center", "builtin_rest", "builtin_inspect",
                          "builtin_grip_open", "builtin_grip_close"])
        self.assertTrue(all(row["builtin"] for row in rows))
        self.assertEqual(rows[0]["raw"], [2048] * 6)
        self.assertEqual(rows[1]["raw"], [2048, 1600, 2600, 2200, 2048, 1950])
        self.assertEqual(rows[2]["raw"], [2048, 2320, 1780, 1920, 2048, 2300])
        self.assertEqual(rows[3]["raw"], [2048, 2048, 2048, 2048, 2048, 2500])
        self.assertEqual(rows[4]["raw"], [2048, 2048, 2048, 2048, 2048, 1850])

    def use_wider_emulated_device(self):
        from so101_serial import JOINT_NAMES
        self.runtime.config["motion"]["soft_limits"] = dict(zip(
            JOINT_NAMES, [(820, 3187), (849, 3232), (921, 3142),
                          (894, 3216), (165, 3997), (1983, 3511)]
        ))
        factory = self.runtime.bus_factory

        def bus_factory(config, **kwargs):
            bus = factory(config, **kwargs)
            for registers in bus.transport.memory.values():
                registers[9:11] = (100).to_bytes(2, "little")
                registers[11:13] = (4000).to_bytes(2, "little")
            return bus

        self.runtime.bus_factory = bus_factory

    def test_builtin_templates_adapt_for_a_connected_device_and_plan_without_motion(self):
        self.use_wider_emulated_device()
        from app import BUILTIN_PRESETS
        for ident, _, template in BUILTIN_PRESETS:
            with self.subTest(preset=ident):
                transport = self.armed()
                rows = {row["id"]: row for row in self.runtime.list_presets()}
                actual = rows[ident]["raw"]
                self.assertEqual(actual, self.runtime._preset_raw(ident))
                for value, axis in zip(actual, self.runtime.limits["joints"]):
                    self.assertTrue(axis["min"] <= value <= axis["max"])
                goal_writes = [p for p in transport.writes if p[5] == 42]
                self.assertTrue(self.runtime.set_target(actual, client_id="owner")["busy"])
                self.assertEqual(goal_writes, [p for p in transport.writes if p[5] == 42])
                self.assertEqual(rows["builtin_rest"]["raw"][-1], 1983)
                self.assertEqual(rows["builtin_grip_close"]["raw"][-1], 1983)
                self.assertEqual(rows["builtin_grip_open"]["raw"][-1], 3511)
                self.runtime.disconnect()
                self.assertEqual(self.runtime._preset_raw(ident), list(template))

    def test_manual_and_existing_custom_outside_limits_are_not_adapted(self):
        self.use_wider_emulated_device()
        original = [2048] * 5 + [1950]
        preset = self.runtime.save_preset("旧设备点位", original)["preset"]
        transport = self.armed()
        before = list(transport.packets)
        with self.assertRaisesRegex(SafetyError, "gripper.*1950.*1983"):
            self.runtime.set_target(original, client_id="owner")
        with self.assertRaisesRegex(SafetyError, "gripper.*1950.*1983"):
            self.runtime.run_product([{"type": "preset", "id": preset["id"]}], client_id="owner")
        with self.assertRaisesRegex(SafetyError, "gripper.*1950.*1983"):
            self.runtime.save_preset("仍超限", original)
        self.assertEqual(self.runtime._preset_raw(preset["id"]), original)
        self.assertEqual(self.runtime.list_presets()[-1]["raw"], original)
        self.assertEqual(before, transport.packets)

    def test_custom_preset_is_saved_persisted_and_deleted(self):
        result = self.runtime.save_preset("  工位 A  ", [2048, 2100, 2200, 2300, 2400, 2500])
        preset_id = result["preset"]["id"]
        self.assertEqual(result["preset"]["name"], "工位 A")
        self.assertFalse(result["preset"]["builtin"])
        path = Path(self.tempdir.name) / "data" / "presets.json"
        self.assertTrue(path.is_file())
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "so101.presets.v1")
        self.assertEqual(payload["presets"][0]["raw"], [2048, 2100, 2200, 2300, 2400, 2500])
        self.assertEqual(list(Path(self.tempdir.name).rglob("calibration.*")), [])
        other = Runtime(config=self.config, bus_factory=self.factory,
                        clock=self.clock, start_worker=False)
        self.addCleanup(other.close)
        self.assertIn(preset_id, [row["id"] for row in other.list_presets()])
        self.runtime.delete_preset(preset_id)
        self.assertNotIn(preset_id, [row["id"] for row in self.runtime.list_presets()])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["presets"], [])

    def test_preset_validation_rejects_bad_names_and_positions(self):
        path = Path(self.tempdir.name) / "data" / "presets.json"
        for name in ("", "   ", "x" * 41, "bad\x07name", 7, None):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.runtime.save_preset(name, [2048] * 6)
        for positions in ([2048] * 5, [2048] * 7, [4096] * 6, [-1] * 6,
                          [2048.5] * 6, [True] * 6, "2048", None):
            with self.subTest(positions=positions):
                with self.assertRaises((ValueError, TypeError)):
                    self.runtime.save_preset("合法名称", positions)
        self.assertFalse(path.exists())
        self.assertEqual(len(self.runtime.list_presets()), 5)

    def test_builtin_and_unknown_presets_cannot_be_deleted(self):
        for preset_id in ("builtin_center", "builtin_rest", "not-a-real-id"):
            with self.subTest(preset_id=preset_id):
                with self.assertRaises((SafetyError, ValueError)):
                    self.runtime.delete_preset(preset_id)
        self.assertEqual(len(self.runtime.list_presets()), 5)

    def test_custom_preset_count_is_capped(self):
        for index in range(50):
            self.runtime.save_preset(f"预设 {index}", [2048] * 6)
        with self.assertRaises(SafetyError):
            self.runtime.save_preset("第 51 条", [2048] * 6)
        self.assertEqual(len(self.runtime.list_presets()), 55)


class StaticResourceTests(LeaderFixture):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.runtime, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None:
            body = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            content = response.read()
            try:
                decoded = json.loads(content)
            except ValueError:
                decoded = content
            return response.status, dict(response.getheaders()), decoded
        finally:
            connection.close()

    def get_token(self):
        status, _, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        return payload["csrf_token"]

    def test_local_three_assets_are_served_without_a_cdn(self):
        status, headers, body = self.request("GET", "/static/vendor/three.module.js")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertIn(b"REVISION = '170'", body)
        status, _, body = self.request("GET", "/static/vendor/OrbitControls.js")
        self.assertEqual(status, 200)
        self.assertIn(b"from './three.module.js';", body)
        self.assertNotIn(b"from 'three';", body)
        status, headers, body = self.request("GET", "/static/meshes/base_so101_v2.stl")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "model/stl")
        self.assertEqual(len(body), (ROOT / "static" / "meshes" / "base_so101_v2.stl").stat().st_size)
        stl_files = sorted((ROOT / "static" / "meshes").glob("*.stl"))
        self.assertEqual(len(stl_files), 16)
        for stl_path in stl_files:
            status, headers, body = self.request("GET", f"/static/meshes/{stl_path.name}")
            self.assertEqual(status, 200, stl_path.name)
            self.assertEqual(headers["Content-Type"], "model/stl")
            self.assertEqual(len(body), stl_path.stat().st_size)

    def test_original_page_paths_still_work(self):
        for path, marker in (("/", b"<html"), ("/index.html", b"<html"),
                             ("/static/index.html", b"<html"), ("/app.js", b"jog"),
                             ("/static/app.js", b"jog"), ("/style.css", b"{")):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertIn(marker, body.lower() if isinstance(body, bytes) else body)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_viewer_script_path_is_served_when_present(self):
        path = ROOT / "static" / "so101_viewer.js"
        for request_path in ("/static/so101_viewer.js", "/so101_viewer.js"):
            status, _, _ = self.request("GET", request_path)
            self.assertEqual(status, 200 if path.is_file() else 404)

    def test_favicon_returns_204_without_error(self):
        status, headers, body = self.request("GET", "/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        self.assertEqual(headers["Content-Length"], "0")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_path_traversal_and_hidden_files_are_refused(self):
        for path in ("/static/../config.yaml", "/static/%2e%2e/config.yaml",
                     "/static/..%2fconfig.yaml", "/static/vendor/../../app.py",
                     "/static/./../../so101_serial.py", "/static/.hidden.js",
                     "/config.yaml", "/static/meshes/../meshes/../../config.yaml",
                     "/static/%2e%2e%2f%2e%2e%2fconfig.yaml"):
            with self.subTest(path=path):
                status, _, body = self.request("GET", path)
                self.assertIn(status, (403, 404))
                self.assertNotIn(b"follower_port", body if isinstance(body, bytes) else b"")
                self.assertNotIn(b"leader_port", body if isinstance(body, bytes) else b"")

    def test_static_reader_rejects_symlinks_and_unlisted_extensions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "allowed.js").write_text("ok", encoding="utf-8")
            (root / "secret.txt").write_text("nope", encoding="utf-8")
            (root / ".hidden.js").write_text("nope", encoding="utf-8")
            outside = root.parent / (root.name + "-outside.js")
            outside.write_text("outside", encoding="utf-8")
            (root / "link.js").symlink_to(outside)
            with patch.object(app_module, "STATIC_ROOT", root.resolve()):
                self.assertEqual(static_resource("/allowed.js")[0], b"ok")
                self.assertEqual(static_resource("/static/allowed.js")[0], b"ok")
                for path in ("/secret.txt", "/.hidden.js", "/link.js",
                             "/../" + outside.name, "/%2e%2e/" + outside.name):
                    with self.subTest(path=path):
                        with self.assertRaises(PermissionError):
                            static_resource(path)
                with self.assertRaises(FileNotFoundError):
                    static_resource("/missing.js")

    def test_new_write_routes_require_the_request_token(self):
        for path, body in (("/api/leader/connect", {"port": "COM18"}),
                           ("/api/leader/disconnect", {}),
                           ("/api/teleop/follow", {"enabled": False}),
                           ("/api/presets/save", {"name": "x", "positions": [2048] * 6}),
                           ("/api/presets/delete", {"preset_id": "builtin_center"})):
            with self.subTest(path=path):
                status, _, _ = self.request("POST", path, body, {"Origin": self.origin})
                self.assertIn(status, (400, 403))
        self.assertEqual(self.leader_transports, [])

    def test_leader_and_preset_routes_work_with_a_valid_token(self):
        headers = {"Origin": self.origin, "X-SO101-Token": self.get_token()}
        status, _, payload = self.request("POST", "/api/leader/connect", {"port": "COM18"}, headers)
        self.assertEqual(status, 200)
        self.assertTrue(payload["state"]["leader"]["connected"])
        self.assertEqual(self.leader_transports[-1].writes, [])
        status, _, payload = self.request("POST", "/api/presets/save",
                                          {"name": "网页预设", "positions": [2048] * 6}, headers)
        self.assertEqual(status, 200)
        preset_id = payload["result"]["preset"]["id"]
        status, _, payload = self.request("POST", "/api/presets/delete",
                                          {"preset_id": preset_id}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["state"]["presets"]), 5)
        status, _, payload = self.request("POST", "/api/teleop/follow",
                                          {"enabled": False, "client_id": "owner"}, headers)
        self.assertEqual(status, 200)
        self.assertFalse(payload["state"]["teleop"]["follow_enabled"])
        status, _, payload = self.request("POST", "/api/leader/disconnect", {}, headers)
        self.assertEqual(status, 200)
        self.assertFalse(payload["state"]["leader"]["connected"])
        self.assertTrue(self.leader_transports[-1].closed)
        self.assertEqual(self.leader_transports[-1].writes, [])


class PortKeyTests(unittest.TestCase):
    def test_port_key_ignores_case_and_device_prefix(self):
        self.assertEqual(port_key("com17"), "COM17")
        self.assertEqual(port_key("\\\\.\\COM17"), "COM17")
        self.assertEqual(port_key(" COM17 "), "COM17")
        self.assertEqual(port_key(None), "")
        self.assertEqual(port_key(17), "")


if __name__ == "__main__":
    unittest.main()
