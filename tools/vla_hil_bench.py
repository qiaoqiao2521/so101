"""Closed-loop SO-101 evaluator inspired by VLA-HIL (arXiv:2612.13613v1).

The CLI uses an in-memory plant. In Python, supply a Plant adapter to run the
same feedback, policy, and command loop against another plant or transport.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import cycle
import json
import math
import time
from types import MappingProxyType
from typing import Any, Protocol


# Encoder counts from the six-axis reference in tests_win11/test_leader_teleop.py.
DEFAULT_JOINT_LIMITS: Mapping[str, tuple[int, int]] = MappingProxyType({
    "shoulder_pan": (820, 3187),
    "shoulder_lift": (849, 3232),
    "elbow_flex": (921, 3142),
    "wrist_flex": (894, 3216),
    "wrist_roll": (165, 3997),
    "gripper": (1983, 3511),
})


@dataclass(frozen=True, slots=True)
class Feedback:
    """Raw encoder positions and the sample's age when the adapter returns it."""

    positions: Mapping[str, int]
    feedback_age_s: float | None = 0.0


class Plant(Protocol):
    def read_feedback(self) -> Feedback | None:
        """Read joint positions, or return None when the feedback packet is lost."""

    def send_action(self, positions: Mapping[str, int]) -> None:
        """Send a complete set of raw targets for the configured joints."""


class InMemoryPlant:
    """A plant that immediately reflects each accepted command in its next read."""

    def __init__(self, positions: Mapping[str, int]) -> None:
        self._positions = dict(positions)

    def read_feedback(self) -> Feedback:
        return Feedback(dict(self._positions))

    def send_action(self, positions: Mapping[str, int]) -> None:
        self._positions = dict(positions)


def _non_negative(value: float, name: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise ValueError(f"{name} must be finite and nonnegative")
    return float(value)


def _checked_limits(limits: Mapping[str, Sequence[int]]) -> dict[str, tuple[int, int]]:
    checked = {}
    for name, bounds in limits.items():
        if (not isinstance(name, str) or not name or not isinstance(bounds, Sequence) or len(bounds) != 2
                or any(type(value) is not int for value in bounds)):
            raise ValueError(f"Expected two integer encoder bounds for joint {name!r}")
        low, high = bounds
        if not 0 <= low < high <= 4095:
            raise ValueError(f"Invalid encoder bounds for joint {name!r}")
        checked[name] = (low, high)
    if not checked:
        raise ValueError("At least one joint limit is required")
    return checked


def _joint_issues(positions: Mapping[str, int], limits: Mapping[str, tuple[int, int]],
                  tick: int, source: str) -> list[dict[str, Any]]:
    issues = []
    for name, (low, high) in limits.items():
        value = positions.get(name)
        if type(value) is int and low <= value <= high:
            continue
        issues.append({
            "code": "joint_limit_violation", "tick": tick, "source": source, "joint": name,
            "raw": value if type(value) is int else None, "min": low, "max": high,
        })
    if source == "command":
        for name in sorted(str(joint) for joint in positions if joint not in limits):
            issues.append({"code": "joint_limit_violation", "tick": tick, "source": source,
                           "joint": name, "reason": "unconfigured_joint"})
    return issues


def _check_age(age: float | None, maximum: float, tick: int, issues: list[dict[str, Any]]) -> bool:
    if age is None:
        code = "missing_feedback_age"
    elif not math.isfinite(age):
        code, age = "non_finite_feedback_age", None
    elif age < 0:
        code = "invalid_feedback_age"
    elif age > maximum:
        code = "stale_feedback"
    else:
        return True
    issues.append({"code": code, "tick": tick, "feedback_age_s": age})
    return False


def _elapsed_s(clock: Callable[[], float], started: float) -> float:
    elapsed = clock() - started
    if not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError("The benchmark clock must be finite and monotonic")
    return elapsed


def _percentile(sorted_samples: list[float], percent: int) -> float:
    rank = math.ceil(len(sorted_samples) * percent / 100)
    return sorted_samples[rank - 1]


def run_benchmark(
    policy: Callable[[Feedback], Mapping[str, int]],
    plant: Plant,
    *,
    ticks: int = 20,
    latency_ms_samples: Sequence[float] = (0.0,),
    packet_drop_ticks: Iterable[int] = (),
    feedback_age_s_samples: Sequence[float | None] | None = None,
    limits: Mapping[str, Sequence[int]] = DEFAULT_JOINT_LIMITS,
    deadline_ms: float = 20.0,
    max_feedback_age_s: float = 0.1,
    max_deadline_miss_rate: float = 0.0,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Run one policy tick per feedback attempt and return a strict JSON-ready report.

    Fault sample lists repeat in tick order. Latency is a virtual feedback delay
    added to the measured I/O and policy time. Injected ages override the age
    on new feedback. Dropped reads reuse the last packet, aging it by elapsed
    virtual time. The deadline is also the nominal tick period. Late, stale, or
    invalid ticks suppress commands, and late writes still count as misses.

    Percentiles use nearest rank. A deadline miss is a tick strictly over budget.
    The gate requires a command, no feedback or limit issues, and a miss rate
    within budget. max_feedback_age_s is null when no finite nonnegative age is observed.
    """
    if type(ticks) is not int or ticks < 1:
        raise ValueError("ticks must be a positive integer")
    deadline_ms = _non_negative(deadline_ms, "deadline_ms")
    max_feedback_age_s = _non_negative(max_feedback_age_s, "max_feedback_age_s")
    max_deadline_miss_rate = _non_negative(max_deadline_miss_rate, "max_deadline_miss_rate")
    if deadline_ms == 0 or max_deadline_miss_rate > 1:
        raise ValueError("Expected a positive deadline and a deadline miss rate in [0, 1]")
    limits = _checked_limits(limits)
    latency_samples = tuple(_non_negative(value, "latency_ms_samples") for value in latency_ms_samples)
    if not latency_samples or (feedback_age_s_samples is not None and not feedback_age_s_samples):
        raise ValueError("Fault sample lists must contain at least one value")
    injected_ms = cycle(latency_samples)
    injected_ages = None if feedback_age_s_samples is None else cycle(feedback_age_s_samples)
    drop_schedule = tuple(packet_drop_ticks)
    if any(type(tick) is not int or not 0 <= tick < ticks for tick in drop_schedule):
        raise ValueError("packet_drop_ticks must contain zero-based tick indices in range")
    drops = frozenset(drop_schedule)

    last_packet: Feedback | None = None
    last_read_time_s = 0.0
    virtual_time_s = 0.0
    latencies: list[float] = []
    issues: list[dict[str, Any]] = []
    max_age: float | None = None
    commands_sent = packet_drop_count = 0

    for tick in range(ticks):
        started = clock()
        delay_ms = next(injected_ms)
        age_override = None if injected_ages is None else next(injected_ages)
        packet = None if tick in drops else plant.read_feedback()
        read_elapsed_s = _elapsed_s(clock, started)
        read_time_s = virtual_time_s + read_elapsed_s
        if packet is None:
            packet_drop_count += 1
        else:
            reported_age = packet.feedback_age_s if injected_ages is None else age_override
            last_packet = Feedback(dict(packet.positions), reported_age)
            last_read_time_s = read_time_s

        age = None if last_packet is None else last_packet.feedback_age_s
        if age is not None and age >= 0:
            age += read_time_s - last_read_time_s + delay_ms / 1000
        age_ok = _check_age(age, max_feedback_age_s, tick, issues)

        if last_packet is not None:
            feedback_issues = _joint_issues(last_packet.positions, limits, tick, "feedback")
            issues.extend(feedback_issues)
            if age_ok and age is not None and not feedback_issues:
                positions = dict(policy(Feedback(dict(last_packet.positions), age)))
                command_issues = _joint_issues(positions, limits, tick, "command")
                issues.extend(command_issues)
                action_elapsed_s = _elapsed_s(clock, started)
                age += action_elapsed_s - read_elapsed_s
                age_ok = _check_age(age, max_feedback_age_s, tick, issues)
                if age_ok and not command_issues and action_elapsed_s * 1000 + delay_ms <= deadline_ms:
                    plant.send_action(positions)
                    commands_sent += 1

        if age is not None and math.isfinite(age) and age >= 0:
            max_age = age if max_age is None else max(max_age, age)
        elapsed_ms = _elapsed_s(clock, started) * 1000 + delay_ms
        if not math.isfinite(elapsed_ms):
            raise ValueError("Total tick latency must be finite")
        latencies.append(elapsed_ms)
        virtual_time_s += max(deadline_ms, elapsed_ms) / 1000

    latencies.sort()
    miss_rate = sum(latency > deadline_ms for latency in latencies) / ticks
    counts = Counter(issue["code"] for issue in issues)
    return {
        "ticks": ticks,
        "commands_sent": commands_sent,
        "packet_drop_count": packet_drop_count,
        "p50_latency_ms": _percentile(latencies, 50),
        "p95_latency_ms": _percentile(latencies, 95),
        "p99_latency_ms": _percentile(latencies, 99),
        "deadline_miss_rate": miss_rate,
        "max_feedback_age_s": max_age,
        "non_finite_feedback_count": counts["non_finite_feedback_age"],
        "stale_feedback_count": counts["stale_feedback"],
        "limit_violation_count": counts["joint_limit_violation"],
        "issues": issues,
        "pass_gate": commands_sent > 0 and not issues and miss_rate <= max_deadline_miss_rate,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="Run a deterministic in-memory benchmark")
    if not parser.parse_args(argv).smoke:
        parser.error("choose --smoke")

    plant = InMemoryPlant({name: (low + high) // 2 for name, (low, high) in DEFAULT_JOINT_LIMITS.items()})

    def policy(feedback: Feedback) -> Mapping[str, int]:
        return {**feedback.positions, "gripper": feedback.positions["gripper"] + 1}

    report = run_benchmark(policy, plant, ticks=8, latency_ms_samples=(4, 5, 6, 7), clock=lambda: 0.0)
    print(json.dumps(report, allow_nan=False, sort_keys=True))
    return 0 if report["pass_gate"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
