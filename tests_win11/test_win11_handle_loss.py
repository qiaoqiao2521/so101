"""Windows serial lifecycle regressions, using only emulated STS transports."""
from test_app import RuntimeFixture
from test_leader_teleop import LeaderFixture
from so101_serial import NoServoResponse


def lose_handle(*args):
    raise OSError("ClearCommError failed (PermissionError(13, '拒绝访问。', None, 5))")


class FollowerHandleLoss(RuntimeFixture):
    def test_unarmed_drops_dead_handle_without_register_writes_and_reconnects(self):
        for operation in ("write", "read", "reset_input_buffer"):
            with self.subTest(operation=operation):
                transport = self.connected()
                setattr(transport, operation, lose_handle)
                self.tick(0.2, heartbeat=False)
                state = self.runtime.status()
                self.assertFalse(state["connected"])
                self.assertFalse(state["motion_ready"])
                self.assertFalse(state["estop_latched"])
                self.assertEqual(state["motors"], [])
                self.assertTrue(transport.closed)
                self.assertIn("重插", state["error"])
                self.assertNotIn("PermissionError", state["error"])
                self.assertEqual(transport.writes, [])
        self.connected()
        self.assertTrue(self.runtime.status()["connected"])
        self.assertEqual(self.runtime.status()["error"], "")

    def test_armed_fault_is_never_reclassified_as_unarmed_disconnect(self):
        transport = self.armed()
        transport.read = lose_handle
        before = len(self.goal_writes(transport))
        self.tick(self.runtime.settings["record_interval_s"] + 0.01)
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertEqual(state["mode"], "fault")
        self.assertEqual(len(self.goal_writes(transport)), before)

    def test_phantom_com_timeout_has_power_check_and_keeps_protocol_type(self):
        transport = self.connected()
        transport.fail_reads = True
        with self.assertRaisesRegex(NoServoResponse, "DC 供电"):
            self.runtime.bus.read_present_positions(self.runtime.ids)


class LeaderHandleLoss(LeaderFixture):
    def test_unarmed_leader_drops_handle_without_touching_follower(self):
        follower = self.connect_follower()
        leader = self.connect_leader()
        leader.reset_input_buffer = lose_handle
        self.tick(0.2, heartbeat=False)
        state = self.runtime.status()
        self.assertTrue(state["connected"])
        self.assertFalse(state["leader"]["connected"])
        self.assertIn("重插", state["leader"]["error"])
        self.assertTrue(leader.closed)
        self.assertEqual(follower.writes, [])
        self.assertEqual(leader.writes, [])

    def test_following_leader_loss_stops_follower_and_never_writes_leader(self):
        follower, leader = self.following()
        leader.read = lose_handle
        self.tick()
        state = self.runtime.status()
        self.assertTrue(state["estop_latched"])
        self.assertFalse(state["armed"])
        self.assertEqual(self.torque_states(follower), [0] * 6)
        self.assertEqual(leader.writes, [])
        self.tick(0.2, heartbeat=False)
        self.assertTrue(leader.closed)
