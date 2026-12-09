"""Offline checks for versioned scene memory and the SO-101 HIL evaluator."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import math
from pathlib import Path
import subprocess
import sys

import pytest

from fake_transport import FakeTransport


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from release_win11.so101_serial import ADDR_GOAL_POSITION, ADDR_PRESENT_POSITION, JOINT_NAMES, STSBus
from tools.scene_graph_memory import SceneGraphInvariantError, SceneGraphMemory
from tools.vla_hil_bench import DEFAULT_JOINT_LIMITS, Feedback, InMemoryPlant, run_benchmark


@pytest.fixture
def scene():
    graph = SceneGraphMemory()
    graph.add_entity("cube", "object")
    graph.add_entity("table", "surface")
    graph.add_entity("box", "container")
    graph.add_entity("hand", "gripper")
    return graph


def test_scene_checkout_keeps_history_and_diffs_both_branches(scene):
    scene.add_relation("cube", "on", "table")
    start = scene.commit("observe", "Cube on the table")
    assert not scene.precondition_check("pick", "cube")
    assert scene.postcondition_check("pick", "cube")[0]["code"] == "pick_not_confirmed"

    scene.remove_relation("cube", "on", "table")
    scene.add_relation("cube", "held_by", "hand")
    assert not scene.postcondition_check("pick", "cube")
    picked = scene.commit("pick", "Grasp verified")
    assert scene.diff(start, picked) == {
        "added_entities": {}, "removed_entities": {}, "changed_entities": {},
        "added_relations": [{"source": "cube", "kind": "held_by", "target": "hand"}],
        "removed_relations": [{"source": "cube", "kind": "on", "target": "table"}],
    }

    scene.set_container_closed("box", True)  # An uncommitted edit is discarded.
    scene.checkout(start)
    assert scene.head == start
    assert not scene.entities["box"].closed
    scene.remove_entity("cube")
    scene.add_entity("ball", "object")
    branch = scene.commit("observe", "Different object")
    first, second, third = scene.history()
    assert [commit.commit_id for commit in (first, second, third)] == [start, picked, branch]
    assert (first.parent_id, second.parent_id, third.parent_id) == (None, start, start)
    assert (second.action, second.note) == ("pick", "Grasp verified")
    assert set(scene.diff(start, branch)["removed_entities"]) == {"cube"}
    assert set(scene.diff(start, branch)["added_entities"]) == {"ball"}
    assert not scene.diff(start, branch)["added_relations"]
    scene.checkout(picked)
    assert not scene.postcondition_check("pick", "cube")


def test_scene_snapshots_are_immutable_and_exported_data_is_detached(scene):
    scene.add_relation("cube", "inside", "box")
    opened = scene.commit("observe")
    scene.set_container_closed("box", True)
    closed = scene.commit("close")
    assert scene.diff(opened, closed)["changed_entities"]["cube"]["after"]["visibility"] == "occluded"
    snapshot = scene.history()[0]
    with pytest.raises(TypeError):
        snapshot.entities["cube"] = snapshot.entities["box"]
    with pytest.raises(FrozenInstanceError):
        snapshot.entities["box"].closed = True
    exported = scene.to_dict()
    exported["commits"][0]["entities"]["box"]["closed"] = True
    exported["commits"][0]["relations"].clear()
    scene.checkout(opened)
    assert not scene.entities["box"].closed
    assert scene.entities["cube"].visibility == "visible"
    assert len(scene.relations) == 1


def test_scene_closed_outer_container_preserves_unseen_contents_and_blocks_pick(scene):
    scene.add_entity("inner", "container")
    scene.add_relation("cube", "inside", "inner")
    scene.add_relation("inner", "inside", "box")
    scene.set_container_closed("box", True)
    scene.observe(["table", "box", "camera-only-id"])

    assert scene.entities["cube"].visibility == scene.entities["inner"].visibility == "occluded"
    assert "camera-only-id" not in scene.entities
    assert not scene.validate()
    violation, = scene.precondition_check("pick", "cube")
    assert violation["code"] == "closed_container"
    assert violation["entities"] == ["cube", "box"]
    assert "Open" in violation["message"]

    scene.set_container_closed("box", False)
    assert scene.entities["cube"].visibility == "unknown"
    scene.observe(["cube", "inner", "box", "table"])
    assert scene.entities["cube"].visibility == "visible"
    assert not scene.precondition_check("pick", "cube")


def test_scene_explicit_occlusion_blocks_pick_until_relation_is_removed(scene):
    scene.add_relation("cube", "occluded_by", "box")
    assert scene.entities["cube"].visibility == "occluded"
    assert scene.precondition_check("pick", "cube")[0]["code"] == "occluded_pick"
    scene.remove_relation("cube", "occluded_by", "box")
    assert not scene.precondition_check("pick", "cube")
    assert scene.precondition_check("pick", "missing")[0]["code"] == "unknown_entity"


@pytest.mark.parametrize(("kind", "target"), [("on", "table"), ("inside", "box")])
def test_scene_dual_locations_prevent_commit(scene, kind, target):
    scene.add_relation("cube", kind, target)
    previous = scene.commit("observe")
    scene.add_relation("cube", "held_by", "hand")
    violations = scene.validate()
    assert [issue["code"] for issue in violations] == ["multiple_locations"]
    with pytest.raises(SceneGraphInvariantError) as error:
        scene.commit("pick")
    assert error.value.violations == violations
    assert scene.head == previous
    assert len(scene.history()) == 1


def test_scene_gripper_capacity_is_checked_after_an_update(scene):
    scene.add_entity("ball", "object")
    scene.add_relation("cube", "held_by", "hand")
    scene.add_relation("ball", "held_by", "hand")
    violation, = scene.postcondition_check("pick", "cube")
    assert violation["code"] == "gripper_capacity"
    assert violation["entities"] == ["hand", "ball", "cube"]


@pytest.mark.parametrize("self_cycle", [False, True])
def test_scene_detects_containment_cycles(scene, self_cycle):
    scene.add_entity("inner", "container")
    if self_cycle:
        scene.add_relation("box", "inside", "box")
    else:
        scene.add_relation("inner", "inside", "box")
        scene.add_relation("box", "inside", "inner")
    violation, = scene.validate()
    assert violation["code"] == "containment_cycle"
    assert set(violation["entities"]) == ({"box"} if self_cycle else {"box", "inner"})
    with pytest.raises(SceneGraphInvariantError):
        scene.commit("observe")
    assert scene.head is None


def test_scene_json_round_trip_replays_commit_history_and_working_state(scene):
    scene.add_relation("cube", "inside", "box")
    opened = scene.commit("observe")
    scene.set_container_closed("box", True)
    scene.observe(["box"])
    closed = scene.commit("close", "Cube no longer visible")
    scene.checkout(opened)
    scene.observe(["box"])

    payload = json.loads(json.dumps(scene.to_dict(), allow_nan=False))
    replay = SceneGraphMemory.from_dict(payload)
    assert replay.to_dict() == payload
    assert replay.head == opened
    assert replay.entities["cube"].visibility == "unknown"
    replay.checkout(closed)
    assert replay.entities["cube"].visibility == "occluded"
    assert replay.precondition_check("pick", "cube")[0]["code"] == "closed_container"
    assert replay.commit("observe") not in {opened, closed}

    payload["commits"][1]["entities"]["cube"]["visibility"] = "visible"
    with pytest.raises(ValueError, match="Visibility disagrees"):
        SceneGraphMemory.from_dict(payload)


@pytest.fixture
def raw_positions():
    return {joint: (low + high) // 2 for joint, (low, high) in DEFAULT_JOINT_LIMITS.items()}


def frozen_clock():
    return 0.0


def hold_position(feedback):
    return feedback.positions


def test_hil_clean_run_closes_policy_loop_and_uses_six_calibrated_limits(raw_positions):
    assert tuple(DEFAULT_JOINT_LIMITS) == JOINT_NAMES
    assert DEFAULT_JOINT_LIMITS["gripper"] == (1983, 3511)
    plant = InMemoryPlant(raw_positions)
    observations = []

    def policy(feedback):
        observations.append(feedback.positions["gripper"])
        return {**feedback.positions, "gripper": observations[-1] + 1}

    report = run_benchmark(policy, plant, ticks=4, latency_ms_samples=(4, 5, 6, 7), clock=frozen_clock)
    initial = raw_positions["gripper"]
    assert observations == [initial, initial + 1, initial + 2, initial + 3]
    assert plant.read_feedback().positions["gripper"] == initial + 4
    assert report["pass_gate"] is True
    assert report["commands_sent"] == 4
    assert report["p50_latency_ms"] == 5
    assert report["p95_latency_ms"] == report["p99_latency_ms"] == 7
    assert report["max_feedback_age_s"] == pytest.approx(0.007)
    assert report["deadline_miss_rate"] == report["limit_violation_count"] == 0


def test_hil_high_jitter_tallies_misses_and_holds_late_commands(raw_positions):
    samples = (2,) * 12 + (6,) * 6 + (30, 45)
    report = run_benchmark(hold_position, InMemoryPlant(raw_positions), ticks=len(samples),
                           latency_ms_samples=samples, clock=frozen_clock)
    assert report["deadline_miss_rate"] == 0.1
    assert (report["p50_latency_ms"], report["p95_latency_ms"], report["p99_latency_ms"]) == (2, 30, 45)
    assert report["commands_sent"] == 18
    assert report["pass_gate"] is False


def test_hil_validates_latency_samples_before_sending_any_command(raw_positions):
    def unexpected_policy(feedback):
        pytest.fail(f"Invalid fault setup reached policy: {feedback}")

    with pytest.raises(ValueError, match="latency_ms_samples"):
        run_benchmark(unexpected_policy, InMemoryPlant(raw_positions), ticks=1,
                      latency_ms_samples=(1, math.inf), clock=frozen_clock)


@pytest.mark.parametrize("bad_age", [math.inf, -math.inf, math.nan])
def test_hil_adapter_non_finite_feedback_is_sanitized_and_alerted(raw_positions, bad_age):
    class BadAgePlant(InMemoryPlant):
        def read_feedback(self):
            return Feedback(super().read_feedback().positions, bad_age)

    def unexpected_policy(feedback):
        pytest.fail(f"Invalid feedback reached policy: {feedback}")

    report = run_benchmark(unexpected_policy, BadAgePlant(raw_positions), ticks=1, clock=frozen_clock)
    assert report["non_finite_feedback_count"] == 1
    assert report["max_feedback_age_s"] is None
    assert report["issues"] == [{"code": "non_finite_feedback_age", "tick": 0, "feedback_age_s": None}]
    assert report["commands_sent"] == 0
    assert report["pass_gate"] is False
    json.dumps(report, allow_nan=False)


def test_hil_invalid_age_samples_do_not_pollute_finite_max_or_block_later_feedback(raw_positions):
    report = run_benchmark(hold_position, InMemoryPlant(raw_positions), ticks=3, clock=frozen_clock,
                           feedback_age_s_samples=(math.inf, math.nan, 0.020), latency_ms_samples=(3,))
    assert report["non_finite_feedback_count"] == 2
    assert report["max_feedback_age_s"] == pytest.approx(0.023)
    assert report["commands_sent"] == 1
    assert report["pass_gate"] is False
    json.dumps(report, allow_nan=False)


def test_hil_dropped_packets_reuse_last_read_until_feedback_is_stale(raw_positions):
    seen = []
    plant = InMemoryPlant(raw_positions)

    def policy(feedback):
        seen.append((feedback.positions["gripper"], feedback.feedback_age_s))
        return {**feedback.positions, "gripper": feedback.positions["gripper"] + 1}

    report = run_benchmark(policy, plant, ticks=4, packet_drop_ticks=(1, 2), clock=frozen_clock,
                           max_feedback_age_s=0.035)
    start = raw_positions["gripper"]
    assert [position for position, _ in seen] == [start, start, start + 1]
    assert [age for _, age in seen] == pytest.approx([0, 0.02, 0])
    assert report["packet_drop_count"] == 2
    assert report["stale_feedback_count"] == 1
    assert report["max_feedback_age_s"] == pytest.approx(0.04)
    assert report["commands_sent"] == 3
    assert report["pass_gate"] is False


def test_hil_loss_before_first_sample_cannot_be_mistaken_for_a_clean_run(raw_positions):
    report = run_benchmark(hold_position, InMemoryPlant(raw_positions), ticks=2,
                           packet_drop_ticks=(0,), clock=frozen_clock)
    assert report["issues"] == [{"code": "missing_feedback_age", "tick": 0, "feedback_age_s": None}]
    assert report["packet_drop_count"] == report["commands_sent"] == 1
    assert report["pass_gate"] is False


def test_hil_measures_policy_time_and_rechecks_feedback_at_dispatch(raw_positions):
    now = 0.0

    def clock():
        return now

    def slow_policy(feedback):
        nonlocal now
        now += 0.025
        return feedback.positions

    report = run_benchmark(slow_policy, InMemoryPlant(raw_positions), ticks=1, clock=clock,
                           feedback_age_s_samples=(0.015,), max_feedback_age_s=0.030)
    assert report["p50_latency_ms"] == 25
    assert report["deadline_miss_rate"] == 1
    assert report["max_feedback_age_s"] == pytest.approx(0.04)
    assert report["stale_feedback_count"] == 1
    assert report["commands_sent"] == 0
    assert report["pass_gate"] is False


@pytest.mark.parametrize(("source", "bad_raw"), [
    ("feedback", 1982), ("feedback", 3512), ("command", 1982), ("command", 3512),
])
def test_hil_detects_calibrated_gripper_limit_exceedance(raw_positions, source, bad_raw):
    bad_positions = {**raw_positions, "gripper": bad_raw}
    plant = InMemoryPlant(bad_positions if source == "feedback" else raw_positions)
    report = run_benchmark(lambda feedback: bad_positions, plant, ticks=1, clock=frozen_clock)
    assert report["limit_violation_count"] == 1
    assert report["issues"] == [{"code": "joint_limit_violation", "tick": 0, "source": source,
                                 "joint": "gripper", "raw": bad_raw, "min": 1983, "max": 3511}]
    assert report["commands_sent"] == 0
    assert report["pass_gate"] is False
    if source == "command":
        assert plant.read_feedback().positions == raw_positions


def test_hil_custom_limits_allow_exact_endpoints_and_reject_unconfigured_joints():
    plant = InMemoryPlant({"gripper": 150})
    report = run_benchmark(lambda feedback: {"gripper": 160}, plant, ticks=2,
                           limits={"gripper": (150, 160)}, clock=frozen_clock)
    assert report["pass_gate"] is True
    assert plant.read_feedback().positions == {"gripper": 160}

    report = run_benchmark(lambda feedback: {"gripper": 160, "other": 160}, plant, ticks=1,
                           limits={"gripper": (150, 160)}, clock=frozen_clock)
    assert report["pass_gate"] is False
    assert report["limit_violation_count"] == 1
    assert report["issues"][0]["reason"] == "unconfigured_joint"


def test_hil_works_through_win11_fake_serial_adapter(raw_positions):
    fake = FakeTransport(fragment=1)
    motor_ids = dict(zip(JOINT_NAMES, range(1, 7)))
    for joint, motor_id in motor_ids.items():
        encoded = raw_positions[joint].to_bytes(2, "little")
        fake.memory[motor_id][ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2] = encoded

    with STSBus(fake, read_only=False) as bus:
        class FakeBusPlant:
            def read_feedback(self):
                raw = bus.read_present_positions()
                return Feedback({name: raw[motor_id] for name, motor_id in motor_ids.items()})

            def send_action(self, positions):
                bus.write_positions({motor_ids[name]: value for name, value in positions.items()})
                for bank in fake.memory.values():
                    goal = bank[ADDR_GOAL_POSITION:ADDR_GOAL_POSITION + 2]
                    bank[ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2] = goal

        def policy(feedback):
            return {**feedback.positions, "gripper": feedback.positions["gripper"] + 1}

        plant = FakeBusPlant()
        report = run_benchmark(policy, plant, ticks=3, latency_ms_samples=(2, 6), clock=frozen_clock)
        assert plant.read_feedback().positions["gripper"] == raw_positions["gripper"] + 3

    assert report["pass_gate"] is True
    assert report["commands_sent"] == 3
    assert len(fake.register_writes) == 3 * len(motor_ids)
    assert {address for _, address, _ in fake.register_writes} == {ADDR_GOAL_POSITION}


def test_hil_smoke_cli_emits_strict_json_and_exits_zero(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / "tools/vla_hil_bench.py"), "--smoke"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=5, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    report = json.loads(result.stdout)
    json.dumps(report, allow_nan=False)
    assert report["pass_gate"] is True
    assert report["commands_sent"] == report["ticks"] == 8
