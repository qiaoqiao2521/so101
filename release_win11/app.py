"""SO-101 single-arm local console, derived from mint_follower_demo.

This release retains local HTTP/static UI, six-channel observation and action
record/playback. No ROS, model, camera, calibration maintenance or login flow is
loaded. Connecting is read-only. Motion needs a separate explicit arm operation.
The emergency release is software over the same USB link, not a hardware E-stop.
"""

from __future__ import annotations

import argparse
from collections import deque
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import uuid
import webbrowser

from so101_serial import (
    JOINT_NAMES, RESOLUTION, SafetyError, SerialError, calibration_path,
    discover_ports, expected_ids, export_snapshot as save_snapshot, file_sha256,
    load_calibration, load_config, open_bus, read_arm_snapshot,
)

ROOT = Path(__file__).resolve().parent
TICKS_PER_DEG = RESOLUTION / 360.0
RECORDING_SCHEMA = "so101.recording.v1"
MAX_RECORDING_FRAMES = 5000
MAX_RECORDING_SECONDS = 600.0
MAX_BODY = 64 * 1024


def finite_number(value: Any, label: str, low=None, high=None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是有限数值")
    number = float(value)
    if not math.isfinite(number) or (low is not None and number < low) or (high is not None and number > high):
        raise ValueError(f"{label} 超出允许范围")
    return number


def six_positions(values, *, integer=False) -> tuple:
    if not isinstance(values, (list, tuple)) or len(values) != 6:
        raise ValueError("需要五个关节和夹爪共 6 个 raw 位置")
    result = tuple(finite_number(v, "raw 位置", 0, 4095) for v in values)
    if integer and any(isinstance(v, bool) or not isinstance(v, int) for v in values):
        raise ValueError("raw 位置必须为整数")
    return tuple(int(v) for v in result) if integer else result


@dataclass(frozen=True)
class QuinticSegment:
    start: tuple[float, ...]
    target: tuple[float, ...]
    duration: float

    def _u(self, elapsed):
        return min(1.0, max(0.0, finite_number(elapsed, "轨迹时间") / self.duration))

    def position_at(self, elapsed):
        u = self._u(elapsed)
        s = u ** 3 * (10.0 + u * (-15.0 + 6.0 * u))
        return tuple(a + (b - a) * s for a, b in zip(self.start, self.target))

    def velocity_at(self, elapsed):
        u = self._u(elapsed)
        ds = 30.0 * u * u * (1.0 - u) ** 2 / self.duration
        return tuple((b - a) * ds for a, b in zip(self.start, self.target))

    def acceleration_at(self, elapsed):
        u = self._u(elapsed)
        dds = 60.0 * u * (1.0 - u) * (1.0 - 2.0 * u) / self.duration ** 2
        return tuple((b - a) * dds for a, b in zip(self.start, self.target))


def plan_segment(start, target, max_velocity_deg_s=15.0,
                 max_acceleration_deg_s2=30.0, min_duration=3.0):
    """Bound continuous target velocity/acceleration; encoder rounding is <=1 tick.

    Quintic smoothstep has max |s'|=15/8 and max |s''|=10/sqrt(3).
    Endpoints have zero velocity and acceleration, including replay boundaries.
    These are commanded trajectory limits, not measured physical acceleration.
    """
    start, target = six_positions(start), six_positions(target)
    velocity = finite_number(max_velocity_deg_s, "速度", 0.01, 30.0) * TICKS_PER_DEG
    acceleration = finite_number(max_acceleration_deg_s2, "加速度", 0.01, 60.0) * TICKS_PER_DEG
    minimum = finite_number(min_duration, "最短段时长", 0.001, 600.0)
    distance = max(abs(b - a) for a, b in zip(start, target))
    duration = max(minimum, 1.875 * distance / velocity,
                   math.sqrt((10.0 / math.sqrt(3.0)) * distance / acceleration))
    return QuinticSegment(start, target, duration)


def hardware_fingerprint(snapshot):
    keys = ("name", "id", "model", "homing_offset", "homing_offset_raw", "min_angle_limit",
            "max_angle_limit", "operating_mode")
    data = {"port": snapshot.get("port", ""), "motors": [
        {key: motor.get(key) for key in keys} for motor in snapshot.get("motors", [])
    ]}
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class Runtime:
    def __init__(self, config_path=None, *, config=None, bus_factory=None,
                 clock=time.monotonic, start_worker=True):
        self.config = copy.deepcopy(config) if config is not None else load_config(config_path or ROOT / "config.yaml")
        runtime = self.config.get("runtime", {})
        if runtime.get("host", "127.0.0.1") != "127.0.0.1":
            raise ValueError("免密控制台只能监听 127.0.0.1")
        if runtime.get("auto_connect", False) or runtime.get("auto_reconnect", False):
            raise ValueError("禁止自动连接或自动恢复动作")
        self.ids = expected_ids(self.config)
        self.root = Path(self.config.get("_root", ROOT)).resolve()
        # Runtime data is never written beside a customer's calibration file.
        self.data_dir = self.root / "data"
        self.recordings_dir = self.data_dir / "recordings"
        self.snapshots_dir = self.data_dir / "snapshots"
        self.bus_factory = bus_factory or open_bus
        self.clock = clock
        self.lock = threading.RLock()
        self.emergency_event = threading.Event()
        self.shutdown_event = threading.Event()
        self.csrf_token = secrets.token_urlsafe(32)
        self.bus = None
        self.snapshot = None
        self.connected = False
        self.armed = False
        self.owns_torque = False
        self.estop_latched = False
        self.mode = "disconnected"
        self.error = ""
        self.port = ""
        self.owner = ""
        self.last_unload_verified = None
        self.last_unload_error = ""
        self._last_heartbeat = 0.0
        self._last_feedback = -math.inf
        self._last_step = None
        self._last_send = None
        self._last_sent = None
        self._arm_fingerprint = None
        self._active_segment = None
        self._segment_started = 0.0
        self._queue = deque()
        self._playback = {"active": False, "paused": False, "index": 0, "total": 0, "recording_id": ""}
        self._paused_targets = []
        self._recording = None
        self._calibration = None
        self._calibration_hash = None
        self._calibration_error = ""
        self.limits = {"ready": False, "reason": "尚未连接", "joints": []}
        motion = self.config.get("motion", {})
        self.settings = {
            "max_velocity_deg_s": finite_number(motion.get("max_velocity_deg_s", 15), "速度", 0.1, 30),
            "max_acceleration_deg_s2": finite_number(motion.get("max_acceleration_deg_s2", 30), "加速度", 0.1, 60),
            "soft_start_s": finite_number(motion.get("soft_start_s", 3), "缓入时长", 3, 30),
            "min_segment_s": finite_number(motion.get("min_segment_s", 0.35), "最短轨迹段", 0.1, 10),
            "update_hz": finite_number(motion.get("update_hz", 20), "控制频率", 5, 30),
            "heartbeat_timeout_s": finite_number(motion.get("heartbeat_timeout_s", 1), "心跳超时", 0.5, 2),
            "feedback_timeout_s": finite_number(motion.get("feedback_timeout_s", 0.6), "读数超时", 0.2, 1),
            "max_tracking_error_deg": finite_number(motion.get("max_tracking_error_deg", 8), "跟踪误差", 1, 10),
            "max_control_gap_s": finite_number(motion.get("max_control_gap_s", 0.25), "控制循环间隔", 0.15, 0.5),
            "record_interval_s": 0.2,
        }
        self._read_calibration()
        self._thread = None
        if start_worker:
            self._thread = threading.Thread(target=self._worker, name="so101-runtime", daemon=True)
            self._thread.start()

    def _read_calibration(self):
        try:
            self._calibration = load_calibration(self.config)
            path = calibration_path(self.config)
            self._calibration_hash = file_sha256(path) if path else None
            self._calibration_error = ""
        except (OSError, ValueError) as exc:
            # Invalid optional files block motion, not pure readback or recording.
            self._calibration = None
            self._calibration_hash = None
            self._calibration_error = str(exc)

    def _update_limits(self):
        reason, result = "", []
        if not self.snapshot or len(self.snapshot.get("motors", [])) != 6:
            reason = "尚未获得完整的六轴有效读数"
        elif self._calibration_error:
            reason = self._calibration_error
        else:
            explicit = self.config.get("motion", {}).get("soft_limits")
            if explicit is not None and not isinstance(explicit, dict):
                reason = "motion.soft_limits 必须是六关节 raw 范围映射"
            elif explicit is None and self._calibration is None:
                reason = "没有已确认的软件限位；读取、快照和录制可用。请提供客户校准或 motion.soft_limits。"
            if not reason:
                try:
                    for name, motor_id, motor in zip(JOINT_NAMES, self.ids, self.snapshot["motors"]):
                        if motor.get("id") != motor_id or motor.get("model") != 777:
                            raise SafetyError("舵机身份与配置不一致")
                        if motor.get("warnings"):
                            raise SafetyError(f"{name} 读回存在异常：{'；'.join(motor['warnings'])}")
                        if motor.get("operating_mode") != 0:
                            raise SafetyError(f"{name} 不在位置控制模式；本包不会修改模式")
                        if self._calibration is not None:
                            cal = self._calibration[name]
                            if cal["homing_offset"] != motor["homing_offset"]:
                                raise SafetyError(f"{name} 的文件零偏与电机读回不一致")
                        if explicit is not None:
                            pair = explicit.get(name)
                        else:
                            pair = [self._calibration[name]["range_min"], self._calibration[name]["range_max"]]
                        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                            raise SafetyError(f"{name} 缺少软件 raw 下限／上限")
                        if any(isinstance(v, bool) or not isinstance(v, int) for v in pair):
                            raise SafetyError(f"{name} 软件限位必须为整数")
                        low, high = pair
                        if not 0 <= low < high <= 4095:
                            raise SafetyError(f"{name} 软件限位无效")
                        if low == 0 and high == 4095:
                            raise SafetyError(f"{name} 的 0..4095 全量程不能直接当作机械安全范围")
                        hw_low, hw_high = motor["min_angle_limit"], motor["max_angle_limit"]
                        if not 0 <= hw_low < hw_high <= 4095:
                            raise SafetyError(f"{name} 电机限位无效；只读保留，不自动修改")
                        if low < hw_low or high > hw_high:
                            raise SafetyError(f"{name} 软件限位超出电机读回限位")
                        if self._calibration is not None:
                            if low < cal["range_min"] or high > cal["range_max"]:
                                raise SafetyError(f"{name} 软件限位超出客户文件范围")
                        if not low <= motor["raw"] <= high:
                            raise SafetyError(f"{name} 当前 raw 超出软件范围，禁止自动拉回")
                        result.append({"name": name, "id": motor_id, "min": low, "max": high})
                except (KeyError, TypeError, SafetyError) as exc:
                    reason = str(exc)
        self.limits = {"ready": not bool(reason), "reason": reason, "joints": result}

    def _observe(self, now=None):
        if self.bus is None or not self.connected:
            raise SafetyError("尚未连接机械臂")
        was_armed = self.armed
        started = self.clock()
        try:
            snapshot = read_arm_snapshot(self.bus, self.config)
            if len(snapshot.get("motors", [])) != 6:
                raise SerialError("没有完整六轴读数")
            snapshot["port"] = self.port
            self.snapshot = snapshot
            self._last_feedback = started if now is None else now
            self._update_limits()
            if was_armed:
                # Every fresh read, including an HTTP action/recording request,
                # must pass the same guard before it can authorize new goals.
                self._check_feedback()
                if self.emergency_event.is_set():
                    raise SafetyError("紧急卸力请求已到达")
                finished = self.clock()
                if finished - self._last_heartbeat > self.settings["heartbeat_timeout_s"]:
                    raise SafetyError("串口查询后控制页心跳已超时")
                if finished - started > self.settings["max_control_gap_s"]:
                    raise SafetyError("串口读回耗时超限")
            return snapshot
        except Exception as exc:
            if was_armed:
                self._fault(f"动作反馈异常：{exc}")
            raise

    def status(self):
        with self.lock:
            record = self._recording
            return {
                "connected": self.connected, "armed": self.armed,
                "estop_latched": self.estop_latched, "mode": self.mode,
                "busy": self._active_segment is not None,
                "error": self.error, "port": self.port,
                "motors": copy.deepcopy((self.snapshot or {}).get("motors", [])),
                "limits": copy.deepcopy(self.limits),
                "motion_ready": bool(self.connected and self.limits["ready"] and not self.estop_latched),
                "motion_block_reason": self.limits["reason"] if not self.estop_latched else "紧急卸力已锁存；检查后先解除锁存，再明确启用动作",
                "settings": dict(self.settings),
                "recording": {"active": record is not None, "name": record["name"] if record else "",
                              "samples": len(record["frames"]) if record else 0},
                "playback": dict(self._playback),
                "last_unload_verified": self.last_unload_verified,
                "last_unload_error": self.last_unload_error,
                "calibration_present": self._calibration is not None,
                "calibration_warning": self._calibration_error,
                "feedback_age_s": None if not self.snapshot else max(0.0, self.clock() - self._last_feedback),
            }

    def connect(self, port=None):
        with self.lock:
            if self.connected:
                raise SafetyError("已经连接；请先断开后再选择其他设备")
            # The console has explicit control methods; opening never writes.
            bus = self.bus_factory(self.config, port=port, read_only=False)
            self.bus = bus
            self.port = str(getattr(bus, "port", port or ""))
            self.connected = True
            try:
                self._read_calibration()
                self._observe()
            except Exception:
                bus.close()
                self.bus = None
                self.connected = False
                self.mode = "disconnected"
                raise
            self.mode = "fault" if self.estop_latched else "observing"
            self.error = "" if not self.estop_latched else self.error
            return self.status()

    def _clear_motion(self, keep_paused=False):
        self._active_segment = None
        self._queue.clear()
        if not keep_paused:
            self._paused_targets = []
            self._playback = {"active": False, "paused": False, "index": 0, "total": 0, "recording_id": ""}

    def _release(self):
        """Only called by an explicit release or after this process owned torque."""
        self.armed = False
        self.owner = ""
        self.last_unload_verified = False
        self.last_unload_error = ""
        if not self.bus or not self.connected:
            self.last_unload_error = "未连接，无法确认卸力；请在现场检查供电"
            return
        try:
            self.bus.release_torque(self.ids)
            states = [self.bus.read_u8(motor_id, 40) for motor_id in self.ids]
            self.last_unload_verified = all(value == 0 for value in states)
            if not self.last_unload_verified:
                self.last_unload_error = "卸力命令已发送，但并非六轴均回读为 0；请现场断电确认"
            if self.snapshot:
                for row, state in zip(self.snapshot["motors"], states):
                    row["torque_enabled"] = state
        except Exception as exc:
            self.last_unload_error = f"无法确认卸力：{exc}；请现场断电确认"
        self.owns_torque = not bool(self.last_unload_verified)

    def disconnect(self):
        with self.lock:
            self._clear_motion()
            if self.armed or self.owns_torque:
                self._release()
            if self._recording:
                self._save_recording("连接已断开")
            if self.bus:
                self.bus.close()  # A read-only connection closes without torque writes.
            self.bus = None
            self.connected = False
            self.armed = False
            self.owner = ""
            self.mode = "disconnected"
            return self.status()

    def _client(self, client_id):
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 128 or not re.fullmatch(r"[a-zA-Z0-9_-]+", client_id):
            raise SafetyError("需要有效的本地控制页标识")
        return client_id

    def _require_owner(self, client_id):
        if not self.armed:
            raise SafetyError("请先明确启用动作")
        if self._client(client_id) != self.owner:
            raise SafetyError("当前机械臂由另一控制页持有；任何页面仍可紧急卸力")
        if self.estop_latched or self.emergency_event.is_set():
            raise SafetyError("紧急卸力已锁存")

    def arm(self, confirm=False, client_id=""):
        with self.lock:
            if confirm is not True:
                raise SafetyError("启用动作需要明确确认")
            owner = self._client(client_id)
            if self.estop_latched or self.emergency_event.is_set():
                raise SafetyError("请先检查并解除紧急卸力锁存")
            if self._thread is not None and not self._thread.is_alive():
                raise SafetyError("后台控制循环未运行，禁止使能；请重启本机服务")
            if self.armed:
                self._require_owner(owner)
                return self.status()
            self._read_calibration()
            snapshot = self._observe()
            if not self.limits["ready"]:
                raise SafetyError(self.limits["reason"])
            if any(motor["torque_enabled"] != 0 for motor in snapshot["motors"]):
                raise SafetyError("检测到已有力矩；请先明确点击卸力，支撑机械臂后再启用")
            current = [motor["raw"] for motor in snapshot["motors"]]
            self._validate_target(current)
            # Preserve paused replay, but no stale active trajectory can survive arming.
            self._active_segment = None
            self._queue.clear()
            try:
                if self.emergency_event.is_set():
                    raise SafetyError("紧急卸力请求已到达")
                self.bus.write_positions(dict(zip(self.ids, current)))
                # SYNC_WRITE has no ACK: verify all goal RAM registers before
                # torque-on so a lost write cannot activate an old destination.
                for motor_id, position in zip(self.ids, current):
                    if self.emergency_event.is_set():
                        raise SafetyError("紧急卸力请求已到达")
                    if self.bus.read_u16(motor_id, 42) != position:
                        raise SerialError(f"ID {motor_id} 未确认当前位置目标，禁止使能力矩")
                if self.emergency_event.is_set():
                    raise SafetyError("紧急卸力请求已到达")
                self.owns_torque = True
                self.bus.set_torque(True, self.ids)
                if any(self.bus.read_u8(motor_id, 40) != 1 for motor_id in self.ids):
                    raise SerialError("并非六个舵机都确认使能")
                if self.emergency_event.is_set():
                    raise SafetyError("紧急卸力请求已到达")
            except Exception as exc:
                self._fault(f"启用失败：{exc}")
                raise
            now = self.clock()
            self.owner = owner
            self.armed = True
            self.mode = "armed"
            self.error = ""
            self.last_unload_verified = None
            self.last_unload_error = ""
            self._last_heartbeat = now
            self._last_step = now
            self._last_send = now
            self._last_sent = tuple(current)
            self._arm_fingerprint = hardware_fingerprint(snapshot)
            for motor in self.snapshot["motors"]:
                motor["torque_enabled"] = 1
            return self.status()

    def heartbeat(self, client_id):
        with self.lock:
            self._require_owner(client_id)
            self._last_heartbeat = self.clock()
            return {"accepted": True}

    def _fault(self, reason):
        self.emergency_event.set()
        self.estop_latched = True
        self.error = reason
        self._clear_motion()
        self._release()
        self.mode = "fault"

    def estop(self, reason="操作员紧急卸力"):
        # Signal before waiting for the runtime/serial locks; queued goals are fenced.
        self.emergency_event.set()
        with self.lock:
            self._fault(reason)
            return self.status()

    def reset_estop(self):
        with self.lock:
            if self.armed:
                raise SafetyError("仍处于动作使能状态")
            if self.connected:
                snapshot = self._observe()
                if any(motor["torque_enabled"] != 0 for motor in snapshot["motors"]):
                    raise SafetyError("尚未确认全部卸力，不能解除锁存")
            elif self.owns_torque:
                raise SafetyError("卸力尚未确认；请恢复连接并确认状态，或现场断电")
            self.emergency_event.clear()
            self.estop_latched = False
            self.error = ""
            self._clear_motion()
            self.mode = "observing" if self.connected else "disconnected"
            return self.status()

    def disarm(self):
        with self.lock:
            self._clear_motion()
            self._release()
            self.mode = "fault" if self.estop_latched else ("observing" if self.connected else "disconnected")
            return self.status()

    def _validate_target(self, values):
        result = six_positions(values, integer=True)
        if not self.limits["ready"]:
            raise SafetyError(self.limits["reason"])
        for name, value, limit in zip(JOINT_NAMES, result, self.limits["joints"]):
            if not limit["min"] <= value <= limit["max"]:
                raise SafetyError(f"{name} 目标 {value} 超出软件范围 {limit['min']}..{limit['max']}")
        return result

    def _make_segment(self, start, target, minimum):
        return plan_segment(start, target, self.settings["max_velocity_deg_s"],
                            self.settings["max_acceleration_deg_s2"], minimum)

    def _begin_segment(self, target, minimum, *, start=None):
        if start is None:
            start = [motor["raw"] for motor in self.snapshot["motors"]]
        self._active_segment = self._make_segment(start, target, minimum)
        self._segment_started = self.clock()
        self.mode = "playing" if self._playback["active"] else "moving"

    def set_target(self, positions, client_id=""):
        with self.lock:
            self._require_owner(client_id)
            # Validate the complete request before any serial IO.
            target = self._validate_target(positions)
            if self._active_segment or self._playback["active"] or self._playback["paused"]:
                raise SafetyError("已有动作或暂停的回放；请等待完成或停止并卸力")
            self._observe()
            self._validate_target(target)
            self._begin_segment(target, self.settings["soft_start_s"])
            return self.status()

    def jog(self, joint, delta_deg, client_id=""):
        with self.lock:
            self._require_owner(client_id)
            if isinstance(joint, bool) or not isinstance(joint, int) or not 0 <= joint < 6:
                raise ValueError("关节序号应为 0..5")
            delta = finite_number(delta_deg, "点动角度", -2, 2)
            if delta == 0:
                raise ValueError("点动角度不能为 0")
            if self._active_segment or self._playback["active"] or self._playback["paused"]:
                raise SafetyError("已有动作，请等待完成或停止并卸力")
            self._observe()
            target = [motor["raw"] for motor in self.snapshot["motors"]]
            target[joint] += round(delta * TICKS_PER_DEG)
            self._validate_target(target)
            self._begin_segment(target, self.settings["soft_start_s"])
            return self.status()

    def export_snapshot(self):
        with self.lock:
            if self.armed:
                raise SafetyError("请先停止并卸力，再导出基准快照")
            snapshot = self._observe()
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            path = self.snapshots_dir / ("snapshot_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8] + ".json")
            save_snapshot(snapshot, path)
            return {"path": str(path), "name": path.name, "snapshot": snapshot}

    def _append_recording(self, now):
        if not self._recording or not self.snapshot:
            return
        record = self._recording
        if hardware_fingerprint(self.snapshot) != record["hardware_fingerprint"]:
            self._save_recording("基准参数发生变化，录制已停止")
            return
        elapsed = max(0.0, now - record["_started"])
        if record["frames"] and elapsed <= record["frames"][-1]["t"]:
            return
        record["frames"].append({"t": round(elapsed, 6), "raw": [motor["raw"] for motor in self.snapshot["motors"]]})
        if len(record["frames"]) >= MAX_RECORDING_FRAMES or elapsed >= MAX_RECORDING_SECONDS:
            self._save_recording("达到单次录制上限")

    def start_recording(self, name):
        with self.lock:
            if self._recording:
                raise SafetyError("已经在录制")
            if self._playback["active"] or self._playback["paused"]:
                raise SafetyError("请先结束回放再录制")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
                raise ValueError("动作名称需为 1..80 个字符")
            if any(ord(char) < 32 for char in name):
                raise ValueError("动作名称不能包含控制字符")
            snapshot = self._observe()
            now = self.clock()
            self._recording = {
                "schema": RECORDING_SCHEMA, "id": uuid.uuid4().hex,
                "name": name.strip(), "created_at": datetime.now(timezone.utc).isoformat(),
                "joint_names": list(JOINT_NAMES), "ids": list(self.ids), "units": "encoder_raw",
                "hardware_fingerprint": hardware_fingerprint(snapshot),
                "hardware": {"port": self.port, "motors": [{k: m[k] for k in ("name", "id", "model", "homing_offset", "homing_offset_raw", "min_angle_limit", "max_angle_limit", "operating_mode")} for m in snapshot["motors"]]},
                "frames": [], "_started": now,
            }
            self._append_recording(now)
            return self.status()

    def _save_recording(self, note=""):
        record = self._recording
        if record is None:
            raise SafetyError("当前没有录制")
        payload = {key: value for key, value in record.items() if not key.startswith("_")}
        payload["note"] = note
        payload["duration_s"] = payload["frames"][-1]["t"] if payload["frames"] else 0
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        path = self.recordings_dir / (payload["id"] + ".json")
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
        self._recording = None
        return {"recording_id": payload["id"], "name": payload["name"], "path": str(path), "samples": len(payload["frames"])}

    def stop_recording(self):
        with self.lock:
            if self._recording is None:
                raise SafetyError("当前没有录制")
            self._observe()
            self._append_recording(self.clock())
            if self._recording is None:
                return {"saved": True, "message": "录制已达到上限并保存"}
            return self._save_recording()

    def _record_path(self, recording_id):
        if not isinstance(recording_id, str) or not re.fullmatch(r"[0-9a-f]{32}", recording_id):
            raise ValueError("无效动作 ID")
        path = self.recordings_dir / (recording_id + ".json")
        if path.is_symlink() or path.resolve().parent != self.recordings_dir.resolve():
            raise ValueError("无效动作文件位置")
        return path

    def get_recording(self, recording_id):
        path = self._record_path(recording_id)
        if path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("动作文件超过 4 MiB")
        with path.open("r", encoding="utf-8-sig") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict) or payload.get("schema") != RECORDING_SCHEMA or payload.get("id") != recording_id:
            raise ValueError("动作格式或 ID 不匹配")
        return payload

    def list_recordings(self):
        rows = []
        if self.recordings_dir.is_dir():
            for path in sorted(self.recordings_dir.glob("*.json"), reverse=True):
                try:
                    item = self.get_recording(path.stem)
                    rows.append({"id": item["id"], "name": item.get("name", path.stem),
                                 "created_at": item.get("created_at", ""),
                                 "samples": len(item.get("frames", [])),
                                 "duration_s": item.get("duration_s", 0)})
                except (ValueError, OSError, TypeError):
                    continue
        return rows

    def _replay_targets(self, payload):
        if payload.get("joint_names") != list(JOINT_NAMES) or payload.get("ids") != list(self.ids) or payload.get("units") != "encoder_raw":
            raise SafetyError("动作的关节、ID 或单位不匹配")
        frames = payload.get("frames")
        if not isinstance(frames, list) or not 2 <= len(frames) <= MAX_RECORDING_FRAMES:
            raise ValueError("回放动作需要至少两帧，且不超过录制上限")
        previous_t = -1.0
        result = []
        for index, frame in enumerate(frames):
            if not isinstance(frame, dict):
                raise ValueError("动作帧必须为对象")
            stamp = finite_number(frame.get("t"), "动作时间", 0, MAX_RECORDING_SECONDS + 1)
            if stamp <= previous_t:
                raise ValueError("动作时间必须严格递增")
            values = self._validate_target(frame.get("raw"))
            minimum = self.settings["soft_start_s"] if index == 0 else max(self.settings["min_segment_s"], stamp - previous_t)
            result.append((values, minimum))
            previous_t = stamp
        return result

    def play(self, recording_id, client_id=""):
        with self.lock:
            self._require_owner(client_id)
            if self._active_segment or self._playback["active"] or self._playback["paused"] or self._recording:
                raise SafetyError("请先结束当前动作或录制")
            payload = self.get_recording(recording_id)
            targets = self._replay_targets(payload)  # Validate every frame before IO/motion.
            snapshot = self._observe()
            if payload.get("hardware_fingerprint") != hardware_fingerprint(snapshot):
                raise SafetyError("动作与当前端口／舵机零偏／限位／模式不匹配；请重新确认并录制")
            # Revalidate after fresh hardware limits before scheduling even the first point.
            targets = self._replay_targets(payload)
            self._playback = {"active": True, "paused": False, "index": 0, "total": len(targets), "recording_id": recording_id}
            self._queue = deque(targets[1:])
            self._begin_segment(*targets[0])
            return self.status()

    def pause(self):
        with self.lock:
            if not self._playback["active"] or self._active_segment is None:
                raise SafetyError("没有正在回放的动作")
            pending = [(tuple(round(v) for v in self._active_segment.target), self.settings["soft_start_s"])] + list(self._queue)
            self._active_segment = None
            self._queue.clear()
            self._paused_targets = pending
            self._playback["active"] = False
            self._playback["paused"] = True
            self._release()
            self.mode = "paused_released"
            return self.status()

    def resume(self, client_id=""):
        with self.lock:
            self._require_owner(client_id)
            if not self._playback["paused"] or not self._paused_targets:
                raise SafetyError("没有暂停的回放")
            payload = self.get_recording(self._playback["recording_id"])
            snapshot = self._observe()
            if payload.get("hardware_fingerprint") != hardware_fingerprint(snapshot):
                raise SafetyError("暂停期间基准参数发生变化，禁止继续")
            for target, _duration in self._paused_targets:
                self._validate_target(list(target))
            first = self._paused_targets[0][0]
            self._queue = deque(self._paused_targets[1:])
            self._paused_targets = []
            self._playback["active"] = True
            self._playback["paused"] = False
            self._begin_segment(first, self.settings["soft_start_s"])
            return self.status()

    def stop(self):
        return self.disarm()

    def _check_feedback(self):
        if hardware_fingerprint(self.snapshot) != self._arm_fingerprint:
            raise SafetyError("动作期间舵机基准发生变化")
        if not self.limits["ready"]:
            raise SafetyError(self.limits["reason"])
        if any(motor["torque_enabled"] != 1 for motor in self.snapshot["motors"]):
            raise SafetyError("动作期间检测到力矩状态异常")
        if self._last_sent:
            maximum = self.settings["max_tracking_error_deg"] * TICKS_PER_DEG
            if any(abs(m["raw"] - target) > maximum for m, target in zip(self.snapshot["motors"], self._last_sent)):
                raise SafetyError("位置跟踪误差超限")

    def step(self, now=None):
        with self.lock:
            now = self.clock() if now is None else float(now)
            if not self.connected:
                return
            try:
                if self.armed:
                    if self.emergency_event.is_set():
                        raise SafetyError("紧急卸力请求")
                    if now - self._last_heartbeat > self.settings["heartbeat_timeout_s"]:
                        raise SafetyError("控制页心跳超时，已停止并请求卸力")
                    if self._last_step is not None and now - self._last_step > self.settings["max_control_gap_s"]:
                        raise SafetyError("控制循环延迟超限，禁止追赶旧轨迹")
                    self._last_step = now
                if now - self._last_feedback >= self.settings["record_interval_s"]:
                    self._observe(now)
                    self._append_recording(now)
                if not self.armed:
                    return
                # Re-check time after serial IO; stale feedback never authorizes motion.
                live_now = max(now, self.clock())
                if live_now - self._last_heartbeat > self.settings["heartbeat_timeout_s"]:
                    raise SafetyError("串口查询后控制页心跳已超时")
                if live_now - self._last_feedback > self.settings["feedback_timeout_s"]:
                    raise SafetyError("有效位置反馈已超时")
                if live_now - now > self.settings["max_control_gap_s"]:
                    raise SafetyError("串口读回耗时超限")
                if self._active_segment is None:
                    return
                segment = self._active_segment
                elapsed = live_now - self._segment_started
                values = tuple(int(round(v)) for v in segment.position_at(elapsed))
                self._validate_target(list(values))
                since_send = max(0.0, live_now - (self._last_send if self._last_send is not None else live_now))
                if self._last_sent is not None:
                    budget = self.settings["max_velocity_deg_s"] * TICKS_PER_DEG * since_send + 1.000001
                    if any(abs(v - old) > budget for v, old in zip(values, self._last_sent)):
                        raise SafetyError("离散目标步长超限")
                if self.emergency_event.is_set():
                    raise SafetyError("紧急卸力请求")
                self.bus.write_positions(dict(zip(self.ids, values)))
                self._last_sent = values
                self._last_send = live_now
                if elapsed >= segment.duration:
                    self._active_segment = None
                    if self._playback["active"]:
                        self._playback["index"] += 1
                    if self._queue:
                        target, minimum = self._queue.popleft()
                        self._begin_segment(target, minimum, start=values)
                    else:
                        self._playback["active"] = False
                        self.mode = "armed"
            except Exception as exc:
                if self.armed or self.owns_torque:
                    self._fault(str(exc))
                elif self.estop_latched:
                    # _observe already latched and attempted release; retain
                    # its cause and unload verification, never relabel as read-only.
                    self.mode = "fault"
                else:
                    self.error = f"只读反馈失败：{exc}"
                    self.mode = "read_error"
                    # Never issue torque writes to recover a purely read-only connection.
                    if self._recording:
                        self._save_recording(self.error)

    def _worker(self):
        period = 1.0 / self.settings["update_hz"]
        while not self.shutdown_event.wait(period):
            try:
                self.step()
            except Exception as exc:
                # For example, saving a recording can fail while handling an
                # earlier read error. Never silently lose the watchdog thread.
                with self.lock:
                    reason = f"后台执行异常：{exc}"
                    if self.armed or self.owns_torque:
                        self._fault(reason)
                    else:
                        self.emergency_event.set()
                        self.estop_latched = True
                        self._clear_motion()
                        self.error = reason
                        self.mode = "fault"

    def close(self):
        self.shutdown_event.set()
        # An owned motion session must not wait for another scheduled goal to stop.
        if self.armed or self.owns_torque:
            self.emergency_event.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self.disconnect()


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, runtime, port):
        self.runtime = runtime
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "SO101Local/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(5.0)

    def _send(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _same_origin(self, write=False):
        port = self.server.server_address[1]
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        if host not in allowed_hosts:
            raise PermissionError("仅允许本机控制台地址")
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + host:
            raise PermissionError("拒绝跨站控制请求")
        if self.headers.get("Sec-Fetch-Site", "") not in ("", "none", "same-origin"):
            raise PermissionError("拒绝跨站请求")
        if write:
            token = self.headers.get("X-SO101-Token", "")
            if not hmac.compare_digest(token, self.server.runtime.csrf_token):
                raise PermissionError("控制页已失效，请刷新本机页面")

    def do_GET(self):
        try:
            self._same_origin()
            path = urlsplit(self.path).path
            runtime = self.server.runtime
            if path == "/api/status":
                self._send({"ok": True, "state": runtime.status(), "csrf_token": runtime.csrf_token})
            elif path == "/api/ports":
                self._send({"ok": True, "ports": discover_ports()})
            elif path == "/api/recordings":
                self._send({"ok": True, "recordings": runtime.list_recordings()})
            elif re.fullmatch(r"/api/recordings/[0-9a-f]{32}", path):
                self._send({"ok": True, "recording": runtime.get_recording(path.rsplit("/", 1)[-1])})
            elif path in ("/", "/index.html", "/static/index.html", "/app.js", "/static/app.js", "/style.css", "/static/style.css"):
                name = "index.html" if path == "/" else path.rsplit("/", 1)[-1]
                resource = ROOT / "static" / name
                raw = resource.read_bytes()
                mime = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}[name]
                self.send_response(200)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._send({"ok": False, "error": "not found"}, 404)
        except PermissionError as exc:
            self._send({"ok": False, "error": str(exc)}, 403)
        except (OSError, ValueError, SerialError) as exc:
            self._send({"ok": False, "error": str(exc)}, 400)

    def do_POST(self):
        try:
            self._same_origin(write=True)
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise ValueError("请求需使用 application/json")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BODY:
                raise ValueError("请求正文超过限制")
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("请求正文必须为对象")
            path = urlsplit(self.path).path
            runtime = self.server.runtime
            routes = {
                "/api/connect": lambda: runtime.connect(body.get("port")),
                "/api/disconnect": runtime.disconnect,
                "/api/snapshot": runtime.export_snapshot,
                "/api/arm": lambda: runtime.arm(body.get("confirm", False), body.get("client_id", "")),
                "/api/disarm": runtime.disarm,
                "/api/estop": runtime.estop,
                "/api/reset-estop": runtime.reset_estop,
                "/api/heartbeat": lambda: runtime.heartbeat(body.get("client_id", "")),
                "/api/target": lambda: runtime.set_target(body.get("positions"), body.get("client_id", "")),
                "/api/jog": lambda: runtime.jog(body.get("joint"), body.get("delta_deg"), body.get("client_id", "")),
                "/api/record/start": lambda: runtime.start_recording(body.get("name", "")),
                "/api/record/stop": runtime.stop_recording,
                "/api/play": lambda: runtime.play(body.get("recording_id", ""), body.get("client_id", "")),
                "/api/pause": runtime.pause,
                "/api/resume": lambda: runtime.resume(body.get("client_id", "")),
                "/api/stop": runtime.stop,
            }
            action = routes.get(path)
            if action is None:
                self._send({"ok": False, "error": "not found"}, 404)
                return
            result = action()
            payload = {"ok": True, "result": result, "state": runtime.status()}
            # Convenient top-level fields for downloads/snapshot labels.
            if isinstance(result, dict):
                for key in ("path", "name", "recording_id", "samples"):
                    if key in result:
                        payload[key] = result[key]
            self._send(payload)
        except PermissionError as exc:
            self._send({"ok": False, "error": str(exc)}, 403)
        except (SafetyError, SerialError) as exc:
            self._send({"ok": False, "error": str(exc)}, 409)
        except (ValueError, OSError, TypeError) as exc:
            self._send({"ok": False, "error": str(exc)}, 400)

    def do_OPTIONS(self):
        self._send({"ok": False, "error": "不接受跨站预检"}, 403)

    def log_message(self, fmt, *args):
        # No credentials, calibration body or hardware dumps are written to logs.
        print("[%s] %s" % (time.strftime("%H:%M:%S"), fmt % args))


def make_server(runtime, port=0):
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("HTTP 端口无效")
    return ConsoleServer(runtime, port)


def main(argv=None):
    parser = argparse.ArgumentParser(description="SO-101 Windows 单臂本机控制台")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"))
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    runtime = Runtime(args.config)
    server = None
    try:
        server = make_server(runtime, int(runtime.config["runtime"].get("port", 8765)))
        url = f"http://127.0.0.1:{server.server_address[1]}"
        print(f"SO-101 单臂控制台：{url}")
        print("本机免登录；启动尚未连接机械臂。无校准文件可只读验机、导出和录制。")
        if args.open_browser:
            webbrowser.open(url)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("正在停止本地服务。")
    except OSError as exc:
        print(f"无法启动本地服务（可能端口被占用）：{exc}")
        return 2
    finally:
        runtime.close()
        if server:
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
