import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release_win11"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from so101_serial import (ConfigError, SafetyError, STSBus, JOINT_NAMES,
                          export_snapshot, file_sha256, load_calibration, load_config)
from read_only_check import main, preflight, run_check
from fake_transport import FakeTransport


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="so101_utf8_")
        self.root = Path(self.temp.name) / "客户 空格目录"
        self.root.mkdir()
        self.config_file = self.root / "配置.yaml"
        self.config_file.write_text("serial:\n  follower_port: COM10\ncalibration:\n  follower_file: null\n", encoding="utf-8")
        self.config = load_config(self.config_file)
        self.fake = FakeTransport(fragment=2)

    def tearDown(self):
        self.temp.cleanup()

    def factory(self, config, port=None, read_only=True):
        self.assertTrue(read_only)
        return STSBus(self.fake, read_only=read_only, timeout=0.005, port=port or "COM10")

    def calibration(self):
        return {name: {"id": i, "homing_offset": -i, "range_min": 100,
                       "range_max": 3900, "drive_mode": 0}
                for i, name in enumerate(JOINT_NAMES, 1)}

    def test_preflight_without_file_is_success_and_no_hardware(self):
        result = preflight(self.config)
        self.assertTrue(result["ok"])
        self.assertFalse(result["hardware_contacted"])
        self.assertFalse(result["calibration_loaded"])
        self.assertEqual(self.fake.requests, [])

    def test_no_file_readback_exports_new_snapshot_with_torque_preserved(self):
        before = {mid: bytes(bank) for mid, bank in self.fake.memory.items()}
        out = []
        destination = self.root / "快照.json"
        snapshot = run_check(self.config, export_path=destination, bus_factory=self.factory, output=out.append)
        self.assertEqual(len(snapshot["motors"]), 6)
        self.assertTrue(self.fake.closed)
        self.assertTrue(destination.is_file())
        self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), snapshot)
        self.assertEqual(before, {mid: bytes(bank) for mid, bank in self.fake.memory.items()})
        self.assertFalse(self.fake.register_writes)
        self.assertTrue(any("非零力矩状态" in message for message in out))

    def test_existing_calibration_hash_unchanged(self):
        path = self.root / "客户标定.json"
        path.write_text(json.dumps(self.calibration(), ensure_ascii=False), encoding="utf-8")
        self.config["calibration"]["follower_file"] = path.name
        before = file_sha256(path)
        run_check(self.config, bus_factory=self.factory, output=lambda _: None)
        self.assertEqual(before, file_sha256(path))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["客户标定.json", "配置.yaml"])

    def test_yaml_calibration_supported_without_conversion(self):
        import yaml
        path = self.root / "标定.yaml"
        path.write_text(yaml.safe_dump(self.calibration(), allow_unicode=True), encoding="utf-8")
        self.config["calibration"]["follower_file"] = path.name
        self.assertEqual(load_calibration(self.config), self.calibration())

    def test_existing_export_destination_never_overwritten_or_opened_bus(self):
        target = self.root / "保持.json"
        target.write_text("原数据", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            run_check(self.config, export_path=target, bus_factory=self.factory, output=lambda _: None)
        self.assertEqual(target.read_text(encoding="utf-8"), "原数据")
        self.assertFalse(self.fake.requests)

    def test_export_cannot_overwrite_after_time_of_check_race(self):
        target = self.root / "保持.json"
        target.write_text("客户原件", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            export_snapshot({"schema": "so101.read_only_snapshot.v1", "motors": []}, target)
        self.assertEqual(target.read_text(encoding="utf-8"), "客户原件")

    def test_snapshot_is_not_accepted_as_motion_calibration(self):
        path = self.root / "快照.json"
        export_snapshot({"schema": "so101.read_only_snapshot.v1", "motors": []}, path)
        self.config["calibration"]["follower_file"] = path.name
        with self.assertRaises(ConfigError):
            load_calibration(self.config)

    def test_missing_explicit_file_errors_instead_of_generating_calibration(self):
        self.config["calibration"]["follower_file"] = "不存在.json"
        with self.assertRaises(ConfigError):
            run_check(self.config, bus_factory=self.factory, output=lambda _: None)
        self.assertFalse(self.fake.requests)
        self.assertFalse((self.root / "不存在.json").exists())

    def test_invalid_ranges_and_ids_rejected(self):
        payload = self.calibration()
        path = self.root / "校准.json"
        self.config["calibration"]["follower_file"] = path.name
        for key, value in (("range_max", 99), ("id", 2), ("homing_offset", 2048), ("drive_mode", 2)):
            broken = self.calibration()
            broken["shoulder_pan"][key] = value
            path.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_calibration(self.config)

    def test_failure_or_keyboard_interrupt_closes_without_torque_writes(self):
        for error in (RuntimeError("sample failed"), KeyboardInterrupt()):
            self.fake = FakeTransport()
            with patch("read_only_check.read_arm_snapshot", side_effect=error):
                with self.assertRaises(type(error)):
                    run_check(self.config, bus_factory=self.factory, output=lambda _: None)
            self.assertTrue(self.fake.closed)
            self.assertFalse(self.fake.register_writes)

    def test_writable_bus_injection_is_refused(self):
        def writable(config, port=None, read_only=True):
            return STSBus(self.fake, read_only=False)
        with self.assertRaises(SafetyError):
            run_check(self.config, bus_factory=writable, output=lambda _: None)
        self.assertTrue(self.fake.closed)
        self.assertFalse(self.fake.requests)

    def test_cli_preflight_does_not_connect(self):
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            code = main(["--config", str(self.config_file), "--preflight"])
        self.assertEqual(code, 0)
        self.assertIn("register_readback_without_local_file", captured.getvalue())

    def test_config_rejects_remote_listener_and_auto_connect(self):
        for text in ("runtime:\n  host: 0.0.0.0\n", "runtime:\n  auto_connect: true\n",
                     "serial:\n  expected_ids: [1, 1, 3, 4, 5, 6]\n"):
            self.config_file.write_text(text, encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(self.config_file)

    def test_malformed_yaml_is_reported_without_hardware_or_traceback(self):
        self.config_file.write_text("serial: [broken", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as captured:
            result = main(["--config", str(self.config_file), "--preflight"])
        self.assertEqual(result, 2)
        self.assertIn("YAML", captured.getvalue())
        self.assertNotIn("Traceback", captured.getvalue())
        self.assertFalse(self.fake.requests)
        calibration = self.root / "坏标定.yaml"
        calibration.write_text("shoulder_pan: [broken", encoding="utf-8")
        self.config["calibration"]["follower_file"] = calibration.name
        with self.assertRaises(ConfigError):
            load_calibration(self.config)


if __name__ == "__main__":
    unittest.main()
