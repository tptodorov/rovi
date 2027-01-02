import asyncio
import unittest

from apps.relay.observe import Driver, motion_scores, onset_latency, release_latency, threshold, video_stats


class AnalysisTests(unittest.TestCase):
    def series(self, still_until, moving_until, n=60, dt=0.05):
        """(t, score): quiet, then motion, then quiet again."""
        out = []
        for i in range(n):
            t = i * dt
            out.append((t, 8.0 if still_until <= t < moving_until else 0.2 + (i % 3) * 0.05))
        return out

    def test_threshold_sits_above_the_quiet_noise(self):
        quiet = [0.2, 0.25, 0.3, 0.2, 0.25]
        thr = threshold(quiet)
        self.assertGreater(thr, max(quiet))
        self.assertLess(thr, 2.0)

    def test_threshold_has_a_floor_for_a_perfectly_still_scene(self):
        self.assertGreater(threshold([0.0, 0.0, 0.0]), 0.0)

    def test_threshold_ignores_a_lone_glitch_frame_in_the_baseline(self):
        quiet = [0.4, 0.4, 0.3, 33.5, 33.4, 0.4, 0.3, 0.4, 0.4, 0.3]
        self.assertLess(threshold(quiet), 2.0)

    def test_a_two_frame_glitch_is_not_motion(self):
        s = [(i * 0.08, 0.4) for i in range(20)]
        s[8] = (s[8][0], 33.5)
        s[9] = (s[9][0], 33.4)
        self.assertIsNone(onset_latency(s, t_cmd=0.0, thr=1.0))

    def test_onset_latency_is_the_first_moving_frame_after_the_command(self):
        s = self.series(1.0, 2.0)
        self.assertAlmostEqual(onset_latency(s, t_cmd=0.9, thr=1.0), 0.1, places=6)  # frame at t=1.0

    def test_motion_before_the_command_is_not_counted(self):
        s = self.series(0.2, 0.5)
        self.assertIsNone(onset_latency(s, t_cmd=1.0, thr=1.0))

    def test_release_latency_is_the_first_of_two_quiet_frames_after_the_stop(self):
        s = self.series(1.0, 2.0)
        self.assertAlmostEqual(release_latency(s, t_stop=1.9, thr=1.0), 0.1, places=6)  # quiet from t=2.0

    def test_release_is_none_if_it_never_settles(self):
        s = self.series(0.0, 99.0)
        self.assertIsNone(release_latency(s, t_stop=1.0, thr=1.0))

    def test_motion_scores_of_a_uniform_change_is_its_size(self):
        import numpy as np
        a, b = np.zeros((48, 64)), np.full((48, 64), 4.0)
        self.assertEqual(motion_scores([a, a, b]), [0.0, 0.0, 4.0])

    def test_a_small_moving_patch_is_not_diluted_by_the_still_scene(self):
        import numpy as np
        a = np.zeros((48, 64))
        b = a.copy()
        b[8:16, 8:16] = 100.0  # 2% of the frame, one grid block
        self.assertGreater(motion_scores([a, b])[1], 50.0)


if __name__ == "__main__":
    unittest.main()


class VideoStatsTests(unittest.TestCase):
    def test_a_steady_stream_reports_its_rate_and_gaps(self):
        stats = video_stats([i * 0.04 for i in range(26)], duration=1.0)
        self.assertAlmostEqual(stats["fps"], 26.0)
        self.assertAlmostEqual(stats["gap_p50_ms"], 40.0)
        self.assertAlmostEqual(stats["gap_max_ms"], 40.0)

    def test_one_stall_shows_in_the_tail_not_the_median(self):
        times = [i * 0.04 for i in range(20)] + [0.76 + 0.3 + i * 0.04 for i in range(20)]
        stats = video_stats(times, duration=2.0)
        self.assertAlmostEqual(stats["gap_p50_ms"], 40.0)
        self.assertAlmostEqual(stats["gap_max_ms"], 300.0)

    def test_fewer_than_two_frames_has_no_gaps(self):
        self.assertEqual(video_stats([0.0], duration=1.0), {"fps": 1.0})
        self.assertEqual(video_stats([], duration=1.0), {"fps": 0.0})


class ClosedSession(unittest.IsolatedAsyncioTestCase):
    async def test_close_survives_a_session_the_relay_already_ended(self):
        class DeadChannel:
            def send(self, _):
                raise RuntimeError("InvalidStateError: channel is not open")

        class Pc:
            closed = False
            async def close(self):
                self.closed = True

        d = Driver("http://x", "me")
        d.pc, d.cmd = Pc(), DeadChannel()
        d._tick = asyncio.create_task(asyncio.sleep(60))
        d._ping = asyncio.create_task(asyncio.sleep(60))
        await d.close()  # must not raise
        self.assertTrue(d.pc.closed)
        await asyncio.sleep(0)  # let the cancellations land
        self.assertTrue(d._tick.cancelled() or d._tick.done())
        self.assertTrue(d._ping.cancelled() or d._ping.done())


class StandVerdictTests(unittest.TestCase):
    def test_a_scenario_passes_when_the_wheels_settle_within_the_limit(self):
        from apps.relay.stand import verdict
        self.assertEqual(verdict(motion_before=True, settle_s=0.4, limit_s=1.0)[0], "PASS")

    def test_slow_settling_fails_and_says_how_slow(self):
        from apps.relay.stand import verdict
        result, why = verdict(motion_before=True, settle_s=1.6, limit_s=1.0)
        self.assertEqual(result, "FAIL")
        self.assertIn("1600", why)

    def test_never_settling_fails(self):
        from apps.relay.stand import verdict
        self.assertEqual(verdict(motion_before=True, settle_s=None, limit_s=1.0)[0], "FAIL")

    def test_no_motion_before_the_trigger_means_the_run_proves_nothing(self):
        from apps.relay.stand import verdict
        self.assertEqual(verdict(motion_before=False, settle_s=0.1, limit_s=1.0)[0], "INVALID")


class FreezeVerdictTests(unittest.TestCase):
    def test_disarming_for_no_video_within_the_limit_passes(self):
        from apps.relay.stand import freeze_verdict
        self.assertEqual(freeze_verdict(1.139, "no-video", 1.5)[0], "PASS")

    def test_disarming_too_late_fails(self):
        from apps.relay.stand import freeze_verdict
        self.assertEqual(freeze_verdict(2.4, "no-video", 1.5)[0], "FAIL")

    def test_never_disarming_fails(self):
        from apps.relay.stand import freeze_verdict
        self.assertEqual(freeze_verdict(None, None, 1.5)[0], "FAIL")

    def test_disarming_for_another_reason_does_not_prove_the_video_gate(self):
        from apps.relay.stand import freeze_verdict
        self.assertEqual(freeze_verdict(0.4, "stop", 1.5)[0], "FAIL")
