"""Test-only in-memory STS device; never imports pyserial or opens hardware."""

from collections import deque


def status_frame(motor_id, data=b"", error=0):
    tail = bytes((motor_id, len(data) + 2, error)) + bytes(data)
    return b"\xff\xff" + tail + bytes(((~sum(tail)) & 255,))


class FakeTransport:
    def __init__(self, fragment=64, response_filter=None):
        self.port = "COM_FAKE"
        self.timeout = 0.01
        self.fragment = fragment
        self.response_filter = response_filter
        self.requests = []
        self.register_writes = []
        self.pending = bytearray()
        self.closed = False
        self.memory = {}
        for motor_id in range(1, 7):
            bank = bytearray(256)
            for address, value in ((3, 777), (9, 100), (11, 3900),
                                   (31, 0x0800 | motor_id), (56, 1800 + motor_id * 20)):
                bank[address:address + 2] = value.to_bytes(2, "little")
            bank[33] = 0
            bank[40] = int(motor_id % 2 == 0)
            self.memory[motor_id] = bank

    def reset_input_buffer(self):
        self.pending.clear()

    def write(self, packet):
        if self.closed:
            raise OSError("fake transport closed")
        packet = bytes(packet)
        self.requests.append(packet)
        assert packet[:2] == b"\xff\xff"
        assert (sum(packet[2:]) & 255) == 255
        assert len(packet) == packet[3] + 4
        motor_id, instruction = packet[2], packet[4]
        params = packet[5:-1]
        response = b""
        if instruction == 2:
            address, length = params
            if motor_id in self.memory:
                response = status_frame(motor_id, self.memory[motor_id][address:address + length])
        elif instruction == 1:
            if motor_id in self.memory:
                response = status_frame(motor_id)
        elif instruction == 0x83:
            address, width = params[:2]
            offset = 2
            while offset < len(params):
                target = params[offset]
                value = params[offset + 1:offset + 1 + width]
                self.memory[target][address:address + width] = value
                self.register_writes.append((target, address, bytes(value)))
                offset += 1 + width
        else:
            raise AssertionError(f"Unexpected instruction {instruction}")
        if self.response_filter is not None:
            response = self.response_filter(packet, response)
        self.pending.extend(response)
        return len(packet)

    def read(self, size):
        count = min(size, self.fragment, len(self.pending))
        data = bytes(self.pending[:count])
        del self.pending[:count]
        return data

    def close(self):
        self.closed = True
