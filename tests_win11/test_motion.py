"""Independent analytical and sampled tests of the bounded motion planner."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / "release_win11"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import plan_segment  # noqa: E402


TICKS_PER_DEGREE = 4096 / 360


class QuinticMotionTests(unittest.TestCase):
    def test_endpoints_are_exact_and_rest_to_rest(self):
        start = [2048, 2048, 2048, 2048, 2048, 2048]
        target = [2200, 2000, 2048, 1800, 2100, 2050]
        segment = plan_segment(start, target)
        self.assertEqual(list(segment.position_at(0)), start)
        self.assertEqual(list(segment.position_at(segment.duration)), target)
        for time in (0, segment.duration):
            for value in segment.velocity_at(time):
                self.assertAlmostEqual(value, 0, places=9)
            for value in segment.acceleration_at(time):
                self.assertAlmostEqual(value, 0, places=9)
        self.assertGreaterEqual(segment.duration, 3.0)

    def test_analytical_velocity_and_acceleration_extrema_respect_limits(self):
        start = [512, 3584, 2048, 2048, 2048, 2048]
        target = [3584, 512, 2050, 2048, 3000, 1800]
        # Quintic smoothstep acceleration extrema are (3 +/- sqrt(3)) / 6.
        extrema = [(3 - math.sqrt(3)) / 6, (3 + math.sqrt(3)) / 6]
        for velocity_limit, acceleration_limit in ((15, 30), (15, 0.5), (1, 30)):
            with self.subTest(velocity=velocity_limit, acceleration=acceleration_limit):
                segment = plan_segment(
                    start, target,
                    max_velocity_deg_s=velocity_limit,
                    max_acceleration_deg_s2=acceleration_limit,
                )
                velocity = segment.velocity_at(segment.duration / 2)
                for value in velocity:
                    self.assertLessEqual(abs(value), velocity_limit * TICKS_PER_DEGREE + 1e-8)
                for fraction in extrema:
                    for value in segment.acceleration_at(segment.duration * fraction):
                        self.assertLessEqual(abs(value), acceleration_limit * TICKS_PER_DEGREE + 1e-8)

    def test_trajectory_stays_inside_segment_and_is_monotonic_per_axis(self):
        start = [512, 3584, 1024, 2048, 2500, 2700]
        target = [3500, 600, 1024, 2050, 1800, 2600]
        segment = plan_segment(start, target)
        previous = list(start)
        for sample in range(1001):
            position = segment.position_at(segment.duration * sample / 1000)
            for index, value in enumerate(position):
                self.assertGreaterEqual(value, min(start[index], target[index]) - 1e-8)
                self.assertLessEqual(value, max(start[index], target[index]) + 1e-8)
                if target[index] >= start[index]:
                    self.assertGreaterEqual(value, previous[index] - 1e-8)
                else:
                    self.assertLessEqual(value, previous[index] + 1e-8)
            previous = list(position)

    def test_slow_limits_and_large_displacement_extend_duration(self):
        fast = plan_segment([2048] * 6, [2200] * 6, max_velocity_deg_s=15, max_acceleration_deg_s2=30)
        slow = plan_segment([2048] * 6, [2200] * 6, max_velocity_deg_s=1, max_acceleration_deg_s2=2)
        self.assertGreater(slow.duration, fast.duration)
        self.assertGreaterEqual(slow.duration, 1.875 * 152 / TICKS_PER_DEGREE)

    def test_zero_distance_does_not_divide_by_zero_or_drift(self):
        segment = plan_segment([2048] * 6, [2048] * 6)
        for time in (0, segment.duration / 2, segment.duration):
            self.assertEqual(list(segment.position_at(time)), [2048] * 6)
            self.assertEqual(list(segment.velocity_at(time)), [0] * 6)
            self.assertEqual(list(segment.acceleration_at(time)), [0] * 6)

    def test_quantized_command_error_never_exceeds_one_encoder_tick(self):
        segment = plan_segment([2048] * 6, [2200, 1700, 2048, 2100, 2300, 2200])
        for sample in range(201):
            position = segment.position_at(segment.duration * sample / 200)
            for value in position:
                self.assertLessEqual(abs(round(value) - value), 0.5 + 1e-12)

    def test_nonfinite_inputs_and_nonpositive_limits_are_rejected(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(nonfinite=value):
                with self.assertRaises((ValueError, TypeError)):
                    plan_segment([2048] * 6, [value] + [2048] * 5)
        for options in (
            {"max_velocity_deg_s": 0},
            {"max_velocity_deg_s": -1},
            {"max_acceleration_deg_s2": 0},
            {"max_acceleration_deg_s2": -1},
            {"min_duration": -1},
        ):
            with self.subTest(options=options):
                with self.assertRaises((ValueError, TypeError)):
                    plan_segment([2048] * 6, [2100] * 6, **options)


if __name__ == "__main__":
    unittest.main()
