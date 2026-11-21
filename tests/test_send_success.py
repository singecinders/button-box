import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

gpiozero = types.ModuleType("gpiozero")
gpiozero.Button = object
gpiozero.LED = object
with mock.patch.dict(sys.modules, {"gpiozero": gpiozero}):
    from messagebox import button_send


class SendSuccessTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.notices = button_send.queue.SimpleQueue()
        for name, value in {
            "send_success_notices": self.notices,
            "OUTBOX_DIR": self.directory.name,
            "TEMP_DIR": self.directory.name,
            "_recording": False,
            "_guided_active": False,
            "button": types.SimpleNamespace(is_pressed=False),
        }.items():
            patcher = mock.patch.object(button_send, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("log", "log_event"):
            patcher = mock.patch.object(button_send, name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_guided_send_delegates_and_logs_pair_scoped_outcome(self):
        job = types.SimpleNamespace(
            pair_id="33" * 16,
            message_id="44" * 16,
            recipient="22" * 16,
            flow_kind="reply",
            duration=2,
        )
        for result, expected in (("sent", True), ("retry", False), ("failed", True)):
            with self.subTest(result=result):
                sender = mock.Mock()
                sender.send.return_value = result
                with mock.patch.object(button_send, "job_sender", sender):
                    self.assertEqual(button_send.send_guided_job(job), expected)
                sender.send.assert_called_once_with(job)

    def test_cue_waits_until_idle_and_is_played_only_once(self):
        self.notices.put(button_send.time.monotonic())
        with mock.patch.object(button_send, "play_send_success_cue") as play:
            for field in ("_recording", "_guided_active"):
                with mock.patch.object(button_send, field, True):
                    self.assertFalse(button_send.maybe_play_send_success())
            with mock.patch.object(button_send.button, "is_pressed", True):
                self.assertFalse(button_send.maybe_play_send_success())
            play.assert_not_called()
            self.assertTrue(button_send.maybe_play_send_success())
            self.assertFalse(button_send.maybe_play_send_success())
            play.assert_called_once_with()

    def test_stale_and_failed_audio_cues_are_not_retried(self):
        self.notices.put(button_send.time.monotonic() - 31)
        with mock.patch.object(button_send, "play_send_success_cue") as play:
            self.assertFalse(button_send.maybe_play_send_success())
            play.assert_not_called()
        self.notices.put(button_send.time.monotonic())
        with mock.patch.object(button_send, "play_send_success_cue", side_effect=subprocess.CalledProcessError(1, "aplay")):
            self.assertFalse(button_send.maybe_play_send_success())
        self.assertTrue(self.notices.empty())

    def test_new_press_interrupts_success_cue_without_being_consumed(self):
        self.notices.put(button_send.time.monotonic())
        process = mock.Mock()
        process.poll.return_value = None

        def press(_seconds):
            button_send.button.is_pressed = True

        with mock.patch.object(button_send.subprocess, "Popen", return_value=process) as spawn, mock.patch.object(button_send.time, "sleep", side_effect=press), mock.patch.object(button_send, "wait_for_stable_open") as discard:
            self.assertTrue(button_send.maybe_play_send_success())
        spawn.assert_called_once_with(["aplay", "-q", "-D", button_send.SPK_DEV, button_send.SEND_SUCCESS_WAV])
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=0.2)
        discard.assert_not_called()
        self.assertTrue(button_send.button.is_pressed)
        self.assertTrue(self.notices.empty())

    def test_success_cue_releases_speaker_even_if_termination_stalls(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("aplay", 0.2), 0]
        button_send.button.is_pressed = True
        with mock.patch.object(button_send.subprocess, "Popen", return_value=process):
            button_send.play_send_success_cue()
        self.assertEqual(process.method_calls, [
            mock.call.poll(), mock.call.poll(), mock.call.terminate(),
            mock.call.wait(timeout=0.2), mock.call.kill(), mock.call.wait(timeout=0.2),
        ])

    def test_success_cue_finishes_normally_without_killing_player(self):
        process = mock.Mock()
        process.poll.side_effect = [None, 0, 0]
        with mock.patch.object(button_send.subprocess, "Popen", return_value=process), mock.patch.object(button_send.time, "sleep"):
            button_send.play_send_success_cue()
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_success_cue_player_failure_or_timeout_does_not_retry_send(self):
        for status in (1, None):
            with self.subTest(status=status):
                self.notices.put(100)
                process = mock.Mock()
                process.poll.return_value = status
                with mock.patch.object(button_send.subprocess, "Popen", return_value=process), mock.patch.object(button_send.time, "monotonic", side_effect=[100, 100, 106]):
                    self.assertFalse(button_send.maybe_play_send_success())
                self.assertTrue(self.notices.empty())
                if status is None:
                    process.terminate.assert_called_once_with()
                    process.wait.assert_called_once_with(timeout=0.2)
