"""Controller and local HTTP regression tests against an emulated servo bus."""

from __future__ import annotations

import copy
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1] / "release_win11"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import Runtime, hardware_fingerprint, make_server  # noqa: E402
from so101_serial import JOINT_NAMES, SafetyError, STSBus, load_config  # noqa: E402
from test_regressions import EmulatedSerial  # noqa: E402


class FakeClock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="so101-app-只读-")
        self.addCleanup(self.tempdir.cleanup)
        self.config = load_config(ROOT / "config.yaml")
        self.config["_root"] = str(Path(self.tempdir.name))
        self.config["calibration"]["follower_file"] = None
        self.config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}
        self.clock = FakeClock()
        self.transports = []

        def factory(config, port=None, read_only=False):
            transport = EmulatedSerial()
            self.transports.append(transport)
            return STSBus(transport, read_only=read_only, timeout=0.02, port=port or transport.port)

        self.runtime = Runtime(config=self.config, bus_factory=factory, clock=self.clock, start_worker=False)
        self.addCleanup(self.close_runtime)

    def close_runtime(self):
        if hasattr(self.runtime, "close"):
            self.runtime.close()
        else:
            self.runtime.disconnect()

    def connected(self):
        self.runtime.connect(port="COM17")
        return self.transports[-1]

    def armed(self):
        transport = self.connected()
        self.runtime.arm(confirm=True, client_id="test-owner")
        self.runtime.heartbeat("test-owner")
        return transport

    def tick(self, seconds=0.1, heartbeat=True):
        self.clock.advance(seconds)
        if heartbeat:
            self.runtime.heartbeat("test-owner")
        self.runtime.step()

    @staticmethod
    def goal_writes(transport):
        return [p for p in transport.writes if p[5] == 42]


class ControllerSafetyTests(RuntimeFixture):
    def test_startup_and_unarmed_connect_disconnect_do_not_write(self):
        self.assertEqual(self.transports, [])
        transport = self.connected()
        state = self.runtime.status()
        self.assertTrue(state["connected"])
        self.assertFalse(state["armed"])
        self.assertEqual(transport.writes, [])
        self.runtime.disconnect()
        self.assertTrue(transport.closed)
        self.assertEqual(transport.writes, [])

    def test_target_before_explicit_arm_is_rejected_without_hardware_writes(self):
        transport = self.connected()
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.set_target([2100] * 6, client_id="test-owner")
        self.assertEqual(transport.writes, [])

    def test_arm_requires_confirmation_and_preserves_eeprom(self):
        transport = self.connected()
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.arm(confirm=False, client_id="test-owner")
        self.assertEqual(transport.writes, [])
        self.runtime.arm(confirm=True, client_id="test-owner")
        self.assertTrue(self.runtime.status()["armed"])
        self.assertTrue(transport.writes)
        for mid, before in transport.eeprom_before.items():
            self.assertEqual(bytes(transport.memory[mid][:40]), before)
            self.assertEqual(int.from_bytes(transport.memory[mid][42:44], "little"), 2048)

    def test_arm_cannot_enable_torque_until_written_hold_goal_is_read_back(self):
        transport = self.connected()
        for memory in transport.memory.values():
            memory[42:44] = (1000).to_bytes(2, "little")
        original_write = transport._write_registers

        def drop_goal_write(mid, address, data):
            # Five axes accept the hold; the last axis silently retains a stale
            # target. Reading back just one successful axis must not be enough.
            if address != 42 or mid != 6:
                original_write(mid, address, data)

        transport._write_registers = drop_goal_write
        with self.assertRaises((SafetyError, ValueError, RuntimeError, OSError)):
            self.runtime.arm(confirm=True, client_id="test-owner")
        self.assertFalse(self.runtime.status()["armed"])
        self.assertTrue(self.runtime.status()["estop_latched"])
        torque_packets = [p for p in transport.writes if p[5] == 40]
        self.assertFalse(any(1 in packet[8:-1:2] for packet in torque_packets), "a stale Goal must never be followed by Torque_Enable=1")
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))
        for mid, before in transport.eeprom_before.items():
            self.assertEqual(bytes(transport.memory[mid][:40]), before)

    def test_unknown_homing_offset_bits_are_readable_but_block_arm(self):
        transport = self.connected()
        transport.memory[1][31:33] = (0x1000).to_bytes(2, "little")
        self.tick(0.25, heartbeat=False)
        motor = self.runtime.status()["motors"][0]
        self.assertEqual(motor["homing_offset_raw"], 0x1000)
        self.assertEqual(motor["homing_offset"], 0)
        self.assertTrue(motor["warnings"])
        self.assertFalse(self.runtime.status()["motion_ready"])
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.arm(confirm=True, client_id="test-owner")
        self.assertEqual(transport.writes, [])

    def test_hardware_fingerprint_includes_undecoded_offset_register(self):
        self.connected()
        original = {"port": "COM17", "motors": self.runtime.status()["motors"]}
        changed = copy.deepcopy(original)
        changed["motors"][0]["homing_offset_raw"] = 0x1000
        self.assertEqual(original["motors"][0]["homing_offset"], changed["motors"][0]["homing_offset"])
        self.assertNotEqual(hardware_fingerprint(original), hardware_fingerprint(changed))

    def test_missing_software_limits_does_not_block_reading_but_blocks_arm(self):
        self.close_runtime()
        self.config["motion"]["soft_limits"] = {}
        self.runtime = Runtime(
            config=self.config,
            bus_factory=lambda config, port=None, read_only=False: STSBus(
                EmulatedSerial(), read_only=read_only, timeout=0.02, port=port or "COM17"
            ),
            clock=self.clock,
            start_worker=False,
        )
        self.runtime.connect(port="COM17")
        self.assertEqual(len(self.runtime.status()["motors"]), 6)
        self.assertFalse(self.runtime.status()["motion_ready"])
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.arm(confirm=True, client_id="test-owner")

    def test_target_validation_is_atomic_and_rejects_nonfinite_or_out_of_bounds(self):
        transport = self.armed()
        before = len(transport.writes)
        bad_targets = (
            [2100] * 5,
            [2100] * 5 + [4095],
            [2100] * 5 + [float("nan")],
            [2100] * 5 + [float("inf")],
        )
        for target in bad_targets:
            with self.subTest(target=target):
                with self.assertRaises((SafetyError, ValueError, TypeError, RuntimeError)):
                    self.runtime.set_target(target, client_id="test-owner")
                self.assertEqual(len(transport.writes), before)

    def test_first_command_eases_in_from_present_position(self):
        transport = self.armed()
        self.runtime.set_target([2600] * 6, client_id="test-owner")
        self.tick(0.05)
        for motor in transport.memory.values():
            goal = int.from_bytes(motor[42:44], "little")
            self.assertGreaterEqual(goal, 2048)
            self.assertLess(goal, 2060)

    def test_estop_latches_releases_and_prevents_old_queue_revival(self):
        transport = self.armed()
        self.runtime.set_target([2500] * 6, client_id="test-owner")
        self.tick(0.1)
        self.runtime.estop("independent regression")
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertTrue(all(memory[40] == 0 for memory in transport.memory.values()))
        goal_count = len(self.goal_writes(transport))
        self.tick(1.0, heartbeat=False)
        self.assertEqual(len(self.goal_writes(transport)), goal_count)
        self.runtime.reset_estop()
        self.assertFalse(self.runtime.status()["armed"])
        self.tick(1.0, heartbeat=False)
        self.assertEqual(len(self.goal_writes(transport)), goal_count)

    def test_heartbeat_timeout_stops_motion_and_does_not_auto_resume(self):
        transport = self.armed()
        self.runtime.set_target([2400] * 6, client_id="test-owner")
        self.tick(0.1)
        self.tick(5.0, heartbeat=False)
        state = self.runtime.status()
        self.assertFalse(state["armed"])
        self.assertTrue(state["estop_latched"])
        self.assertTrue(all(memory[40] == 0 for memory in transport.memory.values()))
        goal_count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.heartbeat("test-owner")
        self.tick(0.1, heartbeat=False)
        self.assertEqual(len(self.goal_writes(transport)), goal_count)

    def test_another_tab_cannot_take_over_an_armed_controller(self):
        transport = self.armed()
        before = len(transport.writes)
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.set_target([2200] * 6, client_id="another-tab")
        self.assertEqual(len(transport.writes), before)

    def test_usb_read_failure_cannot_become_a_successful_motion_step(self):
        transport = self.armed()
        self.runtime.set_target([2400] * 6, client_id="test-owner")
        transport.fail_reads = True
        try:
            self.tick(0.2)
        except (SafetyError, RuntimeError, OSError):
            pass
        self.assertFalse(self.runtime.status()["armed"])
        self.assertTrue(self.runtime.status()["error"])

    def test_preexisting_torque_is_observed_without_automatic_release(self):
        transport = self.connected()
        transport.memory[1][40] = 1
        self.tick(0.25, heartbeat=False)
        self.assertEqual(self.runtime.status()["motors"][0]["torque_enabled"], 1)
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.arm(confirm=True, client_id="test-owner")
        self.runtime.disconnect()
        self.assertEqual(transport.writes, [])
        self.assertEqual(transport.memory[1][40], 1)

    def test_readonly_feedback_failure_does_not_release_preexisting_torque(self):
        transport = self.connected()
        transport.memory[1][40] = 1
        transport.fail_reads = True
        self.tick(0.25, heartbeat=False)
        self.assertFalse(self.runtime.status()["armed"])
        self.assertTrue(self.runtime.status()["error"])
        self.assertEqual(transport.writes, [])
        self.runtime.disconnect()
        self.assertEqual(transport.memory[1][40], 1)
        self.assertEqual(transport.writes, [])

    def test_control_loop_gap_is_not_repaid_by_jumping_to_late_position(self):
        transport = self.armed()
        self.runtime.set_target([2600] * 6, client_id="test-owner")
        self.tick(0.05)
        count = len(self.goal_writes(transport))
        self.tick(0.5)  # Fresh page heartbeat does not excuse a stalled controller.
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertEqual(len(self.goal_writes(transport)), count)

    def test_changed_homing_offset_cannot_authorize_a_new_target(self):
        transport = self.armed()
        transport.memory[1][31:33] = (8).to_bytes(2, "little")
        goal_count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.set_target([2500] * 6, client_id="test-owner")
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.tick(0.05, heartbeat=False)
        self.assertEqual(len(self.goal_writes(transport)), goal_count)

    def test_serial_failure_during_target_request_latches_and_cancels_motion(self):
        transport = self.armed()
        transport.fail_reads = True
        goal_count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError, OSError)):
            self.runtime.set_target([2500] * 6, client_id="test-owner")
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.tick(0.05, heartbeat=False)
        self.assertEqual(len(self.goal_writes(transport)), goal_count)

    def test_jog_refresh_failure_latches_before_any_new_goal(self):
        transport = self.armed()
        transport.fail_reads = True
        count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError, OSError)):
            self.runtime.jog(0, 1.0, client_id="test-owner")
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.assertEqual(len(self.goal_writes(transport)), count)

    def test_estop_fences_a_control_step_already_waiting_for_serial_feedback(self):
        transport = self.armed()
        self.runtime.set_target([2500] * 6, client_id="test-owner")
        before = len(self.goal_writes(transport))
        entered = threading.Event()
        unblock = threading.Event()
        original_read = transport.read

        def blocked_read(size=1):
            if not entered.is_set():
                entered.set()
                if not unblock.wait(timeout=2):
                    raise OSError("test feedback block timed out")
            return original_read(size)

        transport.read = blocked_read
        self.clock.advance(0.21)
        self.runtime.heartbeat("test-owner")
        control_thread = threading.Thread(target=self.runtime.step, daemon=True)
        estop_thread = threading.Thread(target=self.runtime.estop, daemon=True)
        control_thread.start()
        try:
            self.assertTrue(entered.wait(timeout=1), "control step must reach feedback read")
            estop_thread.start()
            self.assertTrue(self.runtime.emergency_event.wait(timeout=1), "estop must signal before obtaining the serial/runtime locks")
        finally:
            unblock.set()
            control_thread.join(timeout=2)
            if estop_thread.ident is not None:
                estop_thread.join(timeout=2)
        self.assertFalse(control_thread.is_alive())
        self.assertFalse(estop_thread.is_alive())
        self.assertEqual(len(self.goal_writes(transport)), before)
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))


class BackgroundWatchdogTests(RuntimeFixture):
    def start_background_runtime(self):
        factory = self.runtime.bus_factory
        self.runtime.close()
        self.runtime = Runtime(
            config=self.config, bus_factory=factory,
            clock=self.clock, start_worker=True,
        )
        self.assertTrue(self.runtime._thread.is_alive())

    def test_unhandled_step_error_releases_owned_torque_and_worker_continues(self):
        self.start_background_runtime()
        transport = self.armed()
        continued = threading.Event()
        original_step = self.runtime.step
        attempts = 0

        def fail_once(now=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("injected background failure")
            original_step(now)
            continued.set()

        self.runtime.step = fail_once
        self.assertTrue(continued.wait(timeout=2), "worker must run another iteration after an unhandled step error")
        self.assertTrue(self.runtime._thread.is_alive())
        state = self.runtime.status()
        self.assertFalse(state["armed"])
        self.assertTrue(state["estop_latched"])
        self.assertIn("injected background failure", state["error"])
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))
        self.assertTrue(state["last_unload_verified"])

    def test_dead_background_worker_prevents_arm_without_torque_enable_write(self):
        transport = self.connected()
        dead_worker = threading.Thread(target=lambda: None, daemon=True)
        dead_worker.start()
        dead_worker.join(timeout=1)
        self.assertFalse(dead_worker.is_alive())
        self.runtime._thread = dead_worker
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.arm(confirm=True, client_id="test-owner")
        self.assertFalse(self.runtime.status()["armed"])
        torque_packets = [p for p in transport.writes if p[5] == 40]
        self.assertFalse(any(1 in p[8:-1:2] for p in torque_packets))
        self.assertEqual(transport.writes, [])

    def test_readonly_save_failure_keeps_worker_alive_without_touching_existing_torque(self):
        self.start_background_runtime()
        transport = self.connected()
        transport.memory[1][40] = 1
        self.runtime.start_recording("只读录制磁盘故障")
        original_save = self.runtime._save_recording
        original_step = self.runtime.step
        save_failed = threading.Event()
        continued = threading.Event()

        def fail_save_once(note=""):
            if not save_failed.is_set():
                save_failed.set()
                transport.fail_reads = False
                raise OSError("injected recording disk full")
            return original_save(note)

        def observe_recovery(now=None):
            original_step(now)
            if save_failed.is_set():
                continued.set()

        with self.runtime.lock:
            self.runtime._save_recording = fail_save_once
            self.runtime.step = observe_recovery
            transport.fail_reads = True
            self.clock.advance(0.25)
        self.assertTrue(save_failed.wait(timeout=2), "test must exercise secondary save failure inside read-error handling")
        self.assertTrue(continued.wait(timeout=2), "worker must survive the secondary recording-save exception")
        self.assertTrue(self.runtime._thread.is_alive())
        state = self.runtime.status()
        self.assertFalse(state["armed"])
        self.assertTrue(state["estop_latched"])
        self.assertIn("injected recording disk full", state["error"])
        self.assertEqual(transport.writes, [])
        self.assertEqual(transport.memory[1][40], 1)


class RecordingPlaybackTests(RuntimeFixture):
    @staticmethod
    def set_observed_raw(transport, raw):
        for memory, value in zip(transport.memory.values(), raw):
            memory[56:58] = int(value).to_bytes(2, "little")

    def record(self, transport, first=None, second=None):
        first = first if first is not None else [2600] * 6
        second = second if second is not None else [2650] * 6
        self.set_observed_raw(transport, first)
        self.runtime.start_recording("客户动作：握手")
        self.clock.advance(0.25)
        self.set_observed_raw(transport, second)
        result = self.runtime.stop_recording()
        return result, json.loads(Path(result["path"]).read_text(encoding="utf-8"))

    def prepared_replay(self):
        transport = self.connected()
        result, payload = self.record(transport)
        self.set_observed_raw(transport, [2048] * 6)
        self.runtime.arm(confirm=True, client_id="test-owner")
        return transport, result, payload

    def test_recording_captures_observed_raw_and_preserves_unicode_without_writes(self):
        transport = self.connected()
        first = [1800 + i for i in range(6)]
        second = [1900 + 2 * i for i in range(6)]
        result, payload = self.record(transport, first, second)
        self.assertEqual(payload["schema"], "so101.recording.v1")
        self.assertEqual(payload["name"], "客户动作：握手")
        self.assertEqual(payload["frames"][0]["raw"], first)
        self.assertEqual(payload["frames"][-1]["raw"], second)
        self.assertEqual(payload["units"], "encoder_raw")
        self.assertGreater(payload["frames"][-1]["t"], payload["frames"][0]["t"])
        self.assertEqual(transport.writes, [])
        self.assertEqual(len(self.runtime.list_recordings()), 1)
        self.assertIn(Path(self.tempdir.name), Path(result["path"]).parents)

    def test_console_snapshot_has_six_motors_and_is_separate_from_calibration(self):
        transport = self.connected()
        result = self.runtime.export_snapshot()
        payload = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "so101.read_only_snapshot.v1")
        self.assertTrue(payload["read_only"])
        self.assertEqual(len(payload["motors"]), 6)
        self.assertIsNone(payload["calibration_file"])
        self.assertEqual(transport.writes, [])
        self.assertEqual(list(Path(self.tempdir.name).rglob("calibration.*")), [])
        result2 = self.runtime.export_snapshot()
        self.assertNotEqual(result["path"], result2["path"])
        self.assertTrue(Path(result["path"]).is_file())

    def test_replay_eases_from_fresh_actual_pose_and_finishes_all_frames(self):
        transport, result, payload = self.prepared_replay()
        before = len(self.goal_writes(transport))
        self.runtime.play(result["recording_id"], client_id="test-owner")
        self.assertEqual(len(self.goal_writes(transport)), before)
        self.tick(0.05)
        self.assertLess(int.from_bytes(transport.memory[1][42:44], "little"), 2060)
        for _ in range(400):
            if not self.runtime.status()["playback"]["active"]:
                break
            self.tick(0.05)
        state = self.runtime.status()
        self.assertFalse(state["estop_latched"], state["error"])
        self.assertFalse(state["playback"]["active"])
        self.assertEqual(state["playback"]["index"], len(payload["frames"]))
        for memory, target in zip(transport.memory.values(), payload["frames"][-1]["raw"]):
            self.assertEqual(int.from_bytes(memory[42:44], "little"), target)

    def test_pause_releases_and_resume_requires_explicit_arm_from_new_observed_pose(self):
        transport, result, _payload = self.prepared_replay()
        self.runtime.play(result["recording_id"], client_id="test-owner")
        self.tick(0.1)
        self.runtime.pause()
        state = self.runtime.status()
        self.assertTrue(state["playback"]["paused"])
        self.assertFalse(state["armed"])
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))
        before = len(transport.writes)
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.resume(client_id="test-owner")
        self.assertEqual(len(transport.writes), before)
        self.clock.advance(60.0)
        self.set_observed_raw(transport, [2200] * 6)
        self.runtime.arm(confirm=True, client_id="test-owner")
        self.runtime.resume(client_id="test-owner")
        self.tick(0.05)
        goal = int.from_bytes(transport.memory[1][42:44], "little")
        self.assertGreaterEqual(goal, 2200)
        self.assertLess(goal, 2210)
        self.assertFalse(self.runtime.status()["estop_latched"])

    def test_estop_discards_paused_replay_and_reset_does_not_restore_it(self):
        transport, result, _payload = self.prepared_replay()
        self.runtime.play(result["recording_id"], client_id="test-owner")
        self.tick(0.1)
        self.runtime.pause()
        self.runtime.estop()
        self.runtime.reset_estop()
        self.assertFalse(self.runtime.status()["armed"])
        self.assertFalse(self.runtime.status()["playback"]["paused"])
        self.runtime.arm(confirm=True, client_id="test-owner")
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.resume(client_id="test-owner")
        count = len(self.goal_writes(transport))
        self.tick(0.1)
        self.assertEqual(len(self.goal_writes(transport)), count)

    def test_entire_recording_is_validated_before_first_playback_command(self):
        transport, result, payload = self.prepared_replay()
        payload["frames"][-1]["raw"][-1] = 4095
        Path(result["path"]).write_text(json.dumps(payload), encoding="utf-8")
        count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.play(result["recording_id"], client_id="test-owner")
        self.assertEqual(len(self.goal_writes(transport)), count)
        self.assertFalse(self.runtime.status()["playback"]["active"])

    def test_recording_with_different_baseline_is_rejected_before_motion(self):
        transport, result, payload = self.prepared_replay()
        payload["hardware_fingerprint"] = "0" * 64
        Path(result["path"]).write_text(json.dumps(payload), encoding="utf-8")
        count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.play(result["recording_id"], client_id="test-owner")
        self.assertEqual(len(self.goal_writes(transport)), count)
        self.assertFalse(self.runtime.status()["playback"]["active"])

    def test_play_refresh_checks_torque_before_scheduling_any_goal(self):
        transport, result, _payload = self.prepared_replay()
        transport.memory[1][40] = 0
        count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.play(result["recording_id"], client_id="test-owner")
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.assertEqual(len(self.goal_writes(transport)), count)
        self.assertFalse(self.runtime.status()["playback"]["active"])
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))

    def test_resume_refresh_checks_current_baseline_and_cancels_remaining_queue(self):
        transport, result, _payload = self.prepared_replay()
        self.runtime.play(result["recording_id"], client_id="test-owner")
        self.tick(0.1)
        self.runtime.pause()
        self.runtime.arm(confirm=True, client_id="test-owner")
        transport.memory[1][31:33] = (8).to_bytes(2, "little")
        count = len(self.goal_writes(transport))
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            self.runtime.resume(client_id="test-owner")
        self.assertTrue(self.runtime.status()["estop_latched"])
        self.assertFalse(self.runtime.status()["armed"])
        self.assertFalse(self.runtime.status()["playback"]["paused"])
        self.assertEqual(len(self.goal_writes(transport)), count)
        self.assertTrue(all(m[40] == 0 for m in transport.memory.values()))

    def test_recording_path_cannot_escape_data_directory(self):
        self.connected()
        for name in ("../config", "..\\config", "/tmp/recording", "a" * 31, "g" * 32):
            with self.subTest(name=name):
                with self.assertRaises((SafetyError, ValueError, RuntimeError)):
                    self.runtime.get_recording(name)


class LocalHTTPTests(RuntimeFixture):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.runtime, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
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
                decoded = content.decode("utf-8", errors="replace")
            return response.status, dict(response.getheaders()), decoded
        finally:
            connection.close()

    def get_token(self):
        status, _, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        return payload["csrf_token"]

    def test_local_status_is_passwordless_and_has_session_request_token(self):
        status, headers, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["csrf_token"])
        self.assertFalse(payload["state"]["connected"])
        self.assertNotEqual(headers.get("Access-Control-Allow-Origin"), "*")

    def test_mutating_request_without_token_is_rejected(self):
        status, _, _ = self.request("POST", "/api/connect", {"port": "COM17"}, {"Origin": self.origin})
        self.assertIn(status, (400, 403))
        self.assertEqual(self.transports, [])

    def test_cross_origin_request_with_a_valid_token_is_rejected(self):
        status, _, _ = self.request(
            "POST", "/api/connect", {"port": "COM17"},
            {"Origin": "https://outside.invalid", "X-SO101-Token": self.get_token()},
        )
        self.assertIn(status, (400, 403))
        self.assertEqual(self.transports, [])

    def test_dns_rebinding_host_is_rejected(self):
        status, _, _ = self.request("GET", "/api/status", headers={"Host": f"outside.invalid:{self.port}"})
        self.assertIn(status, (400, 403))

    def test_server_is_bound_to_ipv4_loopback_and_refuses_wider_config(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        config = copy.deepcopy(self.config)
        config["runtime"]["host"] = "0.0.0.0"
        with self.assertRaises((SafetyError, ValueError, RuntimeError)):
            Runtime(config=config, start_worker=False)
        self.assertEqual(self.transports, [])

    def test_cross_site_fetch_without_origin_is_rejected(self):
        status, _, _ = self.request(
            "POST", "/api/connect", {"port": "COM17"},
            {"Sec-Fetch-Site": "cross-site", "X-SO101-Token": self.get_token()},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.transports, [])

    def test_request_token_is_random_per_runtime_and_wrong_token_cannot_control(self):
        first = self.get_token()
        other = Runtime(config=self.config, start_worker=False)
        self.addCleanup(other.close)
        self.assertGreaterEqual(len(first), 32)
        self.assertNotEqual(first, other.csrf_token)
        status, _, _ = self.request(
            "POST", "/api/connect", {"port": "COM17"},
            {"Origin": self.origin, "X-SO101-Token": other.csrf_token},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.transports, [])

    def test_host_with_wrong_port_and_null_origin_cannot_read_request_token(self):
        for headers in ({"Host": "127.0.0.1:1"}, {"Origin": "null"}):
            with self.subTest(headers=headers):
                status, _, payload = self.request("GET", "/api/status", headers=headers)
                self.assertEqual(status, 403)
                self.assertNotIn("csrf_token", payload)

    def test_post_non_object_body_is_rejected_before_hardware_connection(self):
        status, _, _ = self.request(
            "POST", "/api/connect", ["COM17"],
            {"Origin": self.origin, "X-SO101-Token": self.get_token()},
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.transports, [])

    def test_valid_local_connect_needs_no_login_and_does_not_write(self):
        status, _, payload = self.request(
            "POST", "/api/connect", {"port": "COM17"},
            {"Origin": self.origin, "X-SO101-Token": self.get_token()},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(self.transports[-1].writes, [])

    def test_get_request_cannot_execute_an_action(self):
        self.connected()
        status, _, _ = self.request("GET", "/api/estop")
        self.assertIn(status, (404, 405))
        self.assertEqual(self.transports[-1].writes, [])

    def test_connect_disconnect_keeps_status_json_valid(self):
        headers = {"Origin": self.origin, "X-SO101-Token": self.get_token()}
        status, _, payload = self.request("POST", "/api/connect", {"port": "COM17"}, headers)
        self.assertEqual(status, 200)
        self.assertTrue(payload["state"]["connected"])
        status, _, payload = self.request("POST", "/api/disconnect", {}, headers)
        self.assertEqual(status, 200)
        self.assertFalse(payload["state"]["connected"])
        self.assertIsNone(payload["state"]["feedback_age_s"])
        status, _, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertFalse(payload["state"]["connected"])
        self.assertIsNone(payload["state"]["feedback_age_s"])

    def test_http_keepalive_reuses_single_socket_across_polls_and_static_assets(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        self.addCleanup(connection.close)
        client_ports = set()
        for index in range(24):
            path = "/api/status" if index % 2 == 0 else "/static/meshes/base_so101_v2.stl"
            connection.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}"})
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(int(response.getheader("Content-Length")), len(raw))
            if connection.sock is not None:
                client_ports.add(connection.sock.getsockname()[1])
        self.assertEqual(len(client_ports), 1)

    def test_unarmed_read_error_backs_off_and_recovers_when_reads_resume(self):
        transport = self.connected()
        transport.fail_reads = True
        self.tick(0.25, heartbeat=False)
        state = self.runtime.status()
        self.assertEqual(state["mode"], "read_error")
        self.assertTrue(state["error"])
        packets_after_failure = len(transport.packets)
        self.tick(0.05, heartbeat=False)
        self.assertEqual(len(transport.packets), packets_after_failure)
        transport.fail_reads = False
        self.tick(0.20, heartbeat=False)
        recovered = self.runtime.status()
        self.assertEqual(recovered["mode"], "observing")
        self.assertEqual(recovered["error"], "")


if __name__ == "__main__":
    unittest.main()
