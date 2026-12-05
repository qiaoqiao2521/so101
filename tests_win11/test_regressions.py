"""Independent wire-level regressions; no operating-system serial ports are used."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "release_win11"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from so101_serial import (  # noqa: E402
    JOINT_NAMES,
    ProtocolError,
    SafetyError,
    STSBus,
    export_snapshot,
    load_config,
    read_arm_snapshot,
)


def status_frame(motor_id: int, payload: bytes = b"", error: int = 0) -> bytes:
    body = bytes((motor_id, len(payload) + 2, error)) + payload
    return b"\xff\xff" + body + bytes((255 - (sum(body) % 256),))


class EmulatedSerial:
    """Minimal independent STS device model, including volatile register updates.

    It intentionally implements its own framing, rather than calling the product
    encoder. EEPROM bytes are copied at construction for invariant assertions.
    """

    def __init__(self, chunk_size: int = 64, reply_transform=None):
        self.port = "COM17"
        self.timeout = 0.01
        self.write_timeout = 0.01
        self.chunk_size = chunk_size
        self.reply_transform = reply_transform
        self.rx = bytearray()
        self.packets: list[bytes] = []
        self.closed = False
        self.fail_reads = False
        self.memory = {mid: bytearray(100) for mid in range(1, 7)}
        for mid, registers in self.memory.items():
            registers[3:5] = (777).to_bytes(2, "little")
            registers[9:11] = (512).to_bytes(2, "little")
            registers[11:13] = (3584).to_bytes(2, "little")
            registers[31:33] = (0).to_bytes(2, "little")
            registers[33] = 0
            registers[40] = 0
            registers[42:44] = (2048).to_bytes(2, "little")
            registers[56:58] = (2048).to_bytes(2, "little")
        self.eeprom_before = {mid: bytes(regs[:40]) for mid, regs in self.memory.items()}

    @property
    def in_waiting(self):
        return len(self.rx)

    @property
    def writes(self):
        return [packet for packet in self.packets if packet[4] in (3, 4, 5, 6, 131)]

    def reset_input_buffer(self):
        self.rx.clear()

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def read(self, size=1):
        if self.fail_reads:
            return b""
        count = min(size, self.chunk_size, len(self.rx))
        result = bytes(self.rx[:count])
        del self.rx[:count]
        return result

    def _write_registers(self, mid, address, data):
        self.memory[mid][address:address + len(data)] = data
        if address == 42 and len(data) >= 2:
            self.memory[mid][56:58] = data[:2]

    def write(self, packet):
        packet = bytes(packet)
        self.packets.append(packet)
        if packet[:2] != b"\xff\xff" or len(packet) != packet[3] + 4:
            raise AssertionError("Product transmitted an invalid frame shape")
        if sum(packet[2:]) % 256 != 255:
            raise AssertionError("Product transmitted an invalid checksum")
        mid, instruction = packet[2], packet[4]
        parameters = packet[5:-1]
        response = b""
        if instruction == 1:
            response = status_frame(mid)
        elif instruction == 2:
            address, size = parameters
            response = status_frame(mid, self.memory[mid][address:address + size])
        elif instruction == 3:
            address = parameters[0]
            self._write_registers(mid, address, parameters[1:])
            response = status_frame(mid)
        elif instruction == 131:
            address, size = parameters[:2]
            for index in range(2, len(parameters), size + 1):
                target = parameters[index]
                self._write_registers(target, address, parameters[index + 1:index + 1 + size])
        else:
            raise AssertionError("Unexpected instruction emitted by product")
        if response:
            if self.reply_transform:
                response = self.reply_transform(packet, response)
            self.rx.extend(response)
        return len(packet)


class IndependentProtocolRegressions(unittest.TestCase):
    def make_bus(self, **kwargs):
        transport = EmulatedSerial(**kwargs)
        bus = STSBus(transport, read_only=True, timeout=0.02, port=transport.port)
        self.addCleanup(bus.close)
        return bus, transport

    def test_fragmented_single_byte_reads_are_reassembled(self):
        bus, transport = self.make_bus(chunk_size=1)
        self.assertEqual(bus.read_u16(1, 56), 2048)
        self.assertEqual(transport.writes, [])

    def test_five_legacy_invalid_frame_cases_are_rejected(self):
        def replace_body(frame, index, value):
            result = bytearray(frame)
            result[index] = value
            result[-1] = (255 - sum(result[2:-1])) & 255
            return bytes(result)

        cases = {
            "wrong motor ID": lambda request, response: replace_body(response, 2, 2),
            "servo error flag": lambda request, response: replace_body(response, 4, 1),
            "invalid LEN": lambda request, response: replace_body(response, 3, 2),
            "checksum corruption": lambda request, response: response[:-1] + bytes((response[-1] ^ 1,)),
            "READ request echo": lambda request, response: request,
        }
        for name, corrupt in cases.items():
            with self.subTest(name=name):
                bus, transport = self.make_bus(reply_transform=corrupt)
                with self.assertRaises(ProtocolError):
                    bus.read_u16(1, 56)
                self.assertEqual(transport.writes, [])

    def test_invalid_frame_before_good_frame_is_not_silently_accepted(self):
        bus, _ = self.make_bus(
            reply_transform=lambda request, response: status_frame(2, b"\x00\x08") + response
        )
        with self.assertRaises(ProtocolError):
            bus.read_u16(1, 56)

    def test_stale_input_is_discarded_before_the_next_transaction(self):
        bus, transport = self.make_bus()
        transport.rx.extend(status_frame(1, b"\x63\x00"))
        self.assertEqual(bus.read_u16(1, 56), 2048)

    def test_read_only_rejects_enable_disable_and_position_writes(self):
        bus, transport = self.make_bus()
        for operation in (
            lambda: bus.set_torque(True),
            lambda: bus.set_torque(False),
            lambda: bus.release_torque(),
            lambda: bus.write_positions({mid: 2100 for mid in range(1, 7)}),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(SafetyError):
                    operation()
        self.assertEqual(transport.packets, [])
        bus.close()
        self.assertEqual(transport.packets, [])

    def test_null_calibration_reads_six_motors_and_existing_torque_without_writes(self):
        config = load_config(ROOT / "config.yaml")
        config["calibration"]["follower_file"] = None
        bus, transport = self.make_bus(chunk_size=3)
        transport.memory[1][31:33] = (0x800 + 37).to_bytes(2, "little")
        transport.memory[2][31:33] = (37).to_bytes(2, "little")
        transport.memory[3][40] = 1
        expected_eeprom = {mid: bytes(reg[:40]) for mid, reg in transport.memory.items()}
        snapshot = read_arm_snapshot(bus, config)
        self.assertEqual(len(snapshot["motors"]), 6)
        by_id = {motor["id"]: motor for motor in snapshot["motors"]}
        self.assertEqual(set(by_id), set(range(1, 7)))
        self.assertEqual(by_id[1]["homing_offset"], -37)
        self.assertEqual(by_id[2]["homing_offset"], 37)
        self.assertTrue(by_id[3]["torque_enabled"])
        for motor in by_id.values():
            self.assertEqual(motor["model"], 777)
            self.assertEqual(motor["raw"], 2048)
            self.assertEqual(motor["min_angle_limit"], 512)
            self.assertEqual(motor["max_angle_limit"], 3584)
        self.assertEqual(transport.writes, [])
        self.assertEqual({mid: bytes(reg[:40]) for mid, reg in transport.memory.items()}, expected_eeprom)

    def test_snapshot_export_is_new_file_only_not_a_calibration_overwrite(self):
        config = load_config(ROOT / "config.yaml")
        config["calibration"]["follower_file"] = None
        bus, transport = self.make_bus()
        snapshot = read_arm_snapshot(bus, config)
        original = copy.deepcopy(snapshot)
        with tempfile.TemporaryDirectory(prefix="so101-只读-") as directory:
            path = Path(directory) / "当前 基准.json"
            export_snapshot(snapshot, path)
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            parsed = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["schema"], "so101.read_only_snapshot.v1")
            with self.assertRaises((FileExistsError, SafetyError, ValueError)):
                export_snapshot(snapshot, path)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertEqual(snapshot, original)
        self.assertEqual(transport.writes, [])


if __name__ == "__main__":
    unittest.main()
