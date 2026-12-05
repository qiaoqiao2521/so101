from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release_win11"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from so101_serial import (
    ConfigError, ProtocolError, SafetyError, SerialError, STSBus,
    decode_sign_magnitude, read_arm_snapshot, resolve_port,
)
from fake_transport import FakeTransport, status_frame


class ProtocolTests(unittest.TestCase):
    def make_bus(self, response_filter=None, fragment=64, read_only=True):
        fake = FakeTransport(fragment, response_filter)
        return STSBus(fake, read_only=read_only, timeout=0.005), fake

    def test_snapshot_without_local_file_reads_all_registers_without_writes(self):
        bus, fake = self.make_bus(fragment=1)
        before = {mid: bytes(bank) for mid, bank in fake.memory.items()}
        snapshot = read_arm_snapshot(bus, {"calibration": {"follower_file": None}})
        self.assertEqual(len(snapshot["motors"]), 6)
        self.assertIsNone(snapshot["calibration_file"])
        self.assertTrue(snapshot["read_only"])
        for row in snapshot["motors"]:
            self.assertEqual(row["model"], 777)
            self.assertEqual(row["homing_offset"], -row["id"])
            self.assertEqual(row["homing_offset_raw"], 0x800 | row["id"])
            self.assertEqual(row["min_angle_limit"], 100)
            self.assertEqual(row["max_angle_limit"], 3900)
            self.assertEqual(row["raw"], 1800 + row["id"] * 20)
            self.assertEqual(row["torque_enabled"], int(row["id"] % 2 == 0))
        bus.close()
        self.assertEqual(before, {mid: bytes(bank) for mid, bank in fake.memory.items()})
        self.assertEqual(fake.register_writes, [])
        self.assertEqual({packet[4] for packet in fake.requests}, {2})

    def test_signed_fields_use_different_sign_bits(self):
        self.assertEqual(decode_sign_magnitude(0x0805, 11), -5)
        self.assertEqual(decode_sign_magnitude(0x8005, 15), -5)
        self.assertEqual(decode_sign_magnitude(2047, 11), 2047)
        self.assertEqual(decode_sign_magnitude(0x0800, 11), 0)

    def test_fragmented_valid_response(self):
        bus, _ = self.make_bus(fragment=1)
        self.assertEqual(bus.read_u16(3, 3), 777)
        bus.ping(1)

    def test_read_request_echo_is_not_a_position(self):
        bus, _ = self.make_bus(lambda request, response: request)
        with self.assertRaises(ProtocolError):
            bus.read_u16(1, 56)

    def test_wrong_id_rejected_even_followed_by_valid_frame(self):
        bus, _ = self.make_bus(lambda request, response: status_frame(2, b"\x00\x08") + response)
        with self.assertRaises(ProtocolError):
            bus.read_u16(1, 56)

    def test_bad_checksum_rejected(self):
        bus, _ = self.make_bus(lambda request, response: response[:-1] + bytes((response[-1] ^ 1,)))
        with self.assertRaises(ProtocolError):
            bus.read_u16(1, 56)

    def test_nonzero_servo_error_rejected(self):
        bus, _ = self.make_bus(lambda request, response: status_frame(request[2], b"\x00\x08", 4))
        with self.assertRaisesRegex(ProtocolError, "错误码"):
            bus.read_u16(1, 56)

    def test_wrong_length_rejected(self):
        bus, _ = self.make_bus(lambda request, response: response[:3] + b"\x02" + response[4:])
        with self.assertRaisesRegex(ProtocolError, "LEN"):
            bus.read_u16(1, 56)

    def test_leading_noise_is_rejected(self):
        bus, _ = self.make_bus(lambda request, response: b"noise" + response)
        with self.assertRaisesRegex(ProtocolError, "帧头"):
            bus.read_u16(1, 56)

    def test_partial_packet_times_out(self):
        bus, _ = self.make_bus(lambda request, response: response[:-1])
        with self.assertRaisesRegex(ProtocolError, "超时"):
            bus.read_u16(1, 56)

    def test_missing_motor_times_out_and_is_not_reported_as_complete(self):
        bus, fake = self.make_bus()
        del fake.memory[4]
        with self.assertRaises(ProtocolError):
            read_arm_snapshot(bus, {})
        self.assertFalse(fake.register_writes)

    def test_unknown_model_stops_before_interpreting_its_control_table(self):
        bus, fake = self.make_bus()
        fake.memory[1][3:5] = (123).to_bytes(2, "little")
        with self.assertRaises(SafetyError):
            read_arm_snapshot(bus, {})
        self.assertEqual(len(fake.requests), 1)

    def test_previous_stale_frame_is_flushed_before_query(self):
        bus, fake = self.make_bus()
        fake.pending.extend(status_frame(1, b"\x01\x00"))
        self.assertEqual(bus.read_u16(1, 3), 777)

    def test_coalesced_extra_frame_cannot_leak_into_next_transaction(self):
        bus, fake = self.make_bus(lambda request, response: response + status_frame(request[2], b"\x01\x00"))
        self.assertEqual(bus.read_u16(1, 3), 777)
        fake.response_filter = None
        self.assertEqual(bus.read_u16(1, 56), 1820)

    def test_concurrent_reads_are_whole_transactions(self):
        bus, fake = self.make_bus(fragment=1)
        failures = []
        def reader(mid):
            try:
                for _ in range(5):
                    if bus.read_u16(mid, 56) != 1800 + mid * 20:
                        failures.append(mid)
            except Exception as exc:
                failures.append(exc)
        threads = [threading.Thread(target=reader, args=(mid,)) for mid in range(1, 7)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])

    def test_readonly_rejects_torque_on_off_and_goals(self):
        bus, fake = self.make_bus()
        for operation in (lambda: bus.set_torque(True), lambda: bus.set_torque(False),
                          lambda: bus.release_torque(), lambda: bus.write_positions({1: 2048})):
            with self.assertRaises(SafetyError):
                operation()
        bus.close()
        self.assertFalse(fake.requests)

    def test_control_only_writes_two_exact_ram_ranges(self):
        bus, fake = self.make_bus(read_only=False)
        bus.write_positions({1: 2000, 6: 1800})
        bus.set_torque(True, [1, 6])
        bus.release_torque([1, 6])
        self.assertEqual({row[1] for row in fake.register_writes}, {40, 42})
        count = len(fake.requests)
        bus.close()
        self.assertEqual(count, len(fake.requests))

    def test_control_cannot_write_eeprom_or_lock_even_through_internal_ram_helper(self):
        bus, fake = self.make_bus(read_only=False)
        for address, width in ((5, 1), (9, 2), (11, 2), (31, 2), (33, 1), (55, 1), (41, 1)):
            with self.assertRaises(SafetyError):
                bus._sync_ram(address, {1: b"\0" * width}, width)
        with self.assertRaises(SafetyError):
            bus._sync_ram(40, {1: b"\x80"}, 1)
        with self.assertRaises(SafetyError):
            bus.set_torque(128)
        self.assertFalse(fake.requests)

    def test_out_of_range_or_unconfigured_goal_cannot_send(self):
        bus, fake = self.make_bus(read_only=False)
        for goals in ({1: -1}, {1: 4096}, {1: float("nan")}, {1: True}, {1: 1.1}, {7: 2048}):
            with self.assertRaises((SafetyError, ConfigError)):
                bus.write_positions(goals)
        self.assertFalse(fake.requests)

    def test_close_is_idempotent_and_queries_after_close_fail(self):
        bus, fake = self.make_bus()
        bus.close()
        bus.close()
        with self.assertRaises(SerialError):
            bus.read_u8(1, 40)
        self.assertFalse(fake.requests)

    def test_no_arbitrary_instruction_can_use_query_method(self):
        bus, fake = self.make_bus(read_only=False)
        for instruction in (3, 4, 5, 6, 0x83):
            with self.assertRaises(SafetyError):
                bus._query(1, instruction, b"\x1f\x00", 0)
        self.assertFalse(fake.requests)

    def test_explicit_com10_does_not_require_file_exists(self):
        self.assertEqual(resolve_port({"serial": {"follower_port": "com10"}}), "COM10")
        self.assertEqual(resolve_port({}, "\\\\.\\COM99"), "COM99")

    def test_auto_port_ambiguity_never_opens_a_device(self):
        ports = [{"device": "COM3", "serial_number": "a"}, {"device": "COM4", "serial_number": "b"}]
        with patch("so101_serial.discover_ports", return_value=ports):
            with self.assertRaises(SerialError):
                resolve_port({})
            self.assertEqual(resolve_port({"serial": {"follower_usb_serial": "b"}}), "COM4")

    def test_non_com_and_remote_serial_urls_rejected(self):
        for value in ("/dev/ttyUSB0", "socket://localhost:9000", "COM0", "COM1 & bad"):
            with self.assertRaises(ConfigError):
                resolve_port({}, value)


if __name__ == "__main__":
    unittest.main()
