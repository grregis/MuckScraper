import unittest
from datetime import datetime, timezone
from unittest.mock import patch

try:
    from news_fetcher import scheduler
except ModuleNotFoundError as exc:
    scheduler = None
    IMPORT_ERROR = exc
else:
    IMPORT_ERROR = None


class SchedulerStartupTests(unittest.TestCase):
    # The schedule these assertions are written against. The real hours became
    # DB-backed and admin-editable with the PipelineSchedule model, so reading
    # them here would need a Flask app context AND make every assertion depend
    # on whatever an admin last saved in /admin/pipeline-schedule. Pinning them
    # keeps these as what they have always been: tests of the scheduling
    # arithmetic (timezone handling, day rollover, missed-slot detection),
    # not of the stored configuration.
    SCHEDULED_HOURS = [7, 12, 17, 22]
    FULL_PIPELINE_HOURS = [7, 17]

    @classmethod
    def setUpClass(cls):
        if IMPORT_ERROR is not None:
            raise unittest.SkipTest(f"Project dependencies are not installed: {IMPORT_ERROR}")

    def setUp(self):
        for name, hours in (
            ("_scheduled_hours", self.SCHEDULED_HOURS),
            ("_full_pipeline_hours", self.FULL_PIPELINE_HOURS),
        ):
            patcher = patch.object(scheduler, name, return_value=list(hours))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_startup_fetch_runs_when_scheduled_slot_was_missed(self):
        now = datetime(2026, 5, 14, 16, 30, tzinfo=timezone.utc)  # 12:30 ET
        last_fetch = datetime(2026, 5, 14, 15, 0, tzinfo=timezone.utc)  # 11:00 ET

        self.assertTrue(scheduler.should_fetch_now(now=now, last_fetch=last_fetch))

    def test_startup_fetch_waits_for_next_slot_when_none_missed(self):
        now = datetime(2026, 5, 14, 15, 30, tzinfo=timezone.utc)  # 11:30 ET
        last_fetch = datetime(2026, 5, 14, 15, 0, tzinfo=timezone.utc)  # 11:00 ET

        self.assertFalse(scheduler.should_fetch_now(now=now, last_fetch=last_fetch))

    def test_latest_scheduled_run_before_uses_timezone_schedule(self):
        now = datetime(2026, 5, 14, 3, 30, tzinfo=timezone.utc)  # 23:30 ET on 5/13
        latest = scheduler._latest_scheduled_run_before(now=now)

        self.assertEqual(latest, datetime(2026, 5, 14, 2, 0, tzinfo=timezone.utc))  # 22:00 ET on 5/13

    def test_full_pipeline_schedule_uses_separate_hours(self):
        morning_run = datetime(2026, 5, 14, 11, 0, tzinfo=timezone.utc)  # 07:00 ET
        noon_run = datetime(2026, 5, 14, 16, 0, tzinfo=timezone.utc)  # 12:00 ET

        self.assertTrue(scheduler.should_run_full_pipeline(now=morning_run))
        self.assertFalse(scheduler.should_run_full_pipeline(now=noon_run))

    def test_startup_full_pipeline_runs_when_morning_full_slot_was_missed(self):
        now = datetime(2026, 5, 14, 16, 30, tzinfo=timezone.utc)  # 12:30 ET
        last_fetch = datetime(2026, 5, 14, 10, 0, tzinfo=timezone.utc)  # 06:00 ET

        self.assertTrue(scheduler.should_run_full_pipeline(now=now, last_fetch=last_fetch))


class OneRunAtATimeTests(unittest.TestCase):
    """The startup run is a scheduler job, so it no longer blocks the other jobs.
    Pipeline runs must still never overlap."""

    @classmethod
    def setUpClass(cls):
        if IMPORT_ERROR is not None:
            raise unittest.SkipTest(f"Project dependencies are not installed: {IMPORT_ERROR}")

    def test_a_call_during_a_run_is_skipped(self):
        import threading
        started, release, runs = threading.Event(), threading.Event(), []

        def slow(full):
            runs.append(full)
            started.set()
            release.wait(5)
            return "done"

        guarded = scheduler.one_run_at_a_time(slow)
        first = []
        worker = threading.Thread(target=lambda: first.append(guarded(True)))
        worker.start()
        self.assertTrue(started.wait(5))
        self.assertIsNone(guarded(False))  # skipped, not queued
        release.set()
        worker.join(5)
        self.assertEqual(first, ["done"])
        self.assertEqual(runs, [True])

    def test_the_next_run_goes_ahead_after_one_finishes(self):
        runs = []
        guarded = scheduler.one_run_at_a_time(lambda full: runs.append(full))
        guarded(True)
        guarded(False)
        self.assertEqual(runs, [True, False])

    def test_a_failed_run_does_not_block_the_next(self):
        calls = []

        def run(full):
            calls.append(full)
            if len(calls) == 1:
                raise RuntimeError("boom")

        guarded = scheduler.one_run_at_a_time(run)
        with self.assertRaises(RuntimeError):
            guarded(True)
        guarded(False)
        self.assertEqual(calls, [True, False])


if __name__ == "__main__":
    unittest.main()


class WakeBeforeStartupRunTests(unittest.TestCase):
    """2026-12-04: a catch-up run after a restart ran with the model box off."""

    @classmethod
    def setUpClass(cls):
        if IMPORT_ERROR is not None:
            raise unittest.SkipTest(f"Project dependencies are not installed: {IMPORT_ERROR}")

    def _run(self, statuses, mac="aa:bb:cc:dd:ee:ff", wait=60):
        sent, slept, now = [], [], [0.0]

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        fake_wol = type("W", (), {"send_magic_packet": staticmethod(lambda m: sent.append(m))})
        with patch.dict("os.environ", {"OLLAMA_MAC": mac}), \
                patch.dict("sys.modules", {"wakeonlan": fake_wol}), \
                patch.object(scheduler.llm_client, "check_llm_status", side_effect=statuses):
            result = scheduler.wake_model_box_for_startup_run(wait_seconds=wait, sleep=sleep, clock=lambda: now[0])
        return result, sent, slept

    def test_box_already_up_sends_nothing(self):
        result, sent, _ = self._run([True])
        self.assertTrue(result)
        self.assertEqual(sent, [])

    def test_wakes_and_waits_until_the_model_answers(self):
        result, sent, slept = self._run([False, False, False, True])
        self.assertTrue(result)
        self.assertEqual(len(sent), 3)
        self.assertEqual(slept, [15, 15])

    def test_gives_up_after_the_wait_and_lets_the_run_go(self):
        result, sent, _ = self._run([False] * 50, wait=60)
        self.assertFalse(result)
        self.assertGreaterEqual(len(sent), 4)

    def test_no_mac_configured_does_nothing(self):
        with patch.dict("os.environ", {"OLLAMA_MAC": ""}):
            self.assertIsNone(scheduler.wake_model_box_for_startup_run())
