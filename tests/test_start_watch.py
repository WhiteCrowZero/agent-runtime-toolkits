import subprocess
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.runtimes.start_watch import StartWatch


@patch("subprocess.Popen")
class StartWatchTests(unittest.TestCase):
    def test_event_or_eof_triggers_query_without_reading_or_trusting_id(self, spawn):
        listener = spawn.return_value
        listener.poll.return_value = None
        with patch("select.select", side_effect=[([], [], []), ([listener.stdout], [], [])]):
            with StartWatch("run-12", 123, 1, 121) as watch:
                self.assertFalse(watch.due(1))
                self.assertTrue(watch.due(1.1))
                self.assertFalse(watch.due(1.2))
                self.assertTrue(watch.due(1.3))
        command = spawn.call_args.args[0]
        self.assertEqual(command[:4], ["docker", "events", "--since", "123"])
        for value in ("type=container", "event=start", "label=agent-runtime-toolkits.run=run-12", "{{.Actor.ID}}"):
            self.assertIn(value, command)
        listener.stdout.readline.assert_not_called()
        listener.stdout.close.assert_called_once()
        listener.terminate.assert_called_once()
        listener.wait.assert_called_once()

    def test_silent_stream_and_cancellation(self, spawn):
        listener = spawn.return_value
        listener.poll.return_value = None
        listener.wait.side_effect = [subprocess.TimeoutExpired("docker", 1), 0]
        with patch("select.select", return_value=([], [], [])), self.assertRaises(KeyboardInterrupt):
            with StartWatch("r", 1, 10, 14) as watch:
                self.assertFalse(watch.due(10.9))
                self.assertTrue(watch.due(11))
                self.assertFalse(watch.due(11.1))
                self.assertTrue(watch.due(12))
                raise KeyboardInterrupt
        listener.kill.assert_called_once()
        self.assertEqual(listener.wait.call_count, 2)
        listener.stdout.close.assert_called_once()

    def test_failed_launch_uses_bounded_backoff(self, spawn):
        spawn.side_effect = OSError
        with StartWatch("r", 1, 1, 120) as watch:
            self.assertTrue(watch.due(1))
            self.assertFalse(watch.due(1.1))
            self.assertTrue(watch.due(1.2))
            self.assertFalse(watch.due(1.4))
            for now in (2, 3, 5, 7, 9):
                self.assertTrue(watch.due(now))
            self.assertFalse(watch.due(10))
            self.assertTrue(watch.due(11))
