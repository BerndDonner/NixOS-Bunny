"""Reboot verification must not depend on observing an SSH outage."""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mct_vm import runtime


OLD = "00000000-0000-4000-8000-000000000001"
NEW = "00000000-0000-4000-8000-000000000002"
PROBE = "cat /proc/sys/kernel/random/boot_id"
REBOOT = "sudo -n systemctl reboot"


def result(command, rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(["ssh", command], rc, stdout, stderr)


class RebootTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.qemu = Mock()
        self.qemu.poll.return_value = None
        self.time = 0.0
        self.messages = []
        self.stack.enter_context(patch.object(runtime, "ssh_base", return_value=["ssh"]))
        self.run = self.stack.enter_context(patch.object(runtime.subprocess, "run"))
        self.stack.enter_context(patch.object(runtime.time, "monotonic", side_effect=lambda: self.time))
        self.stack.enter_context(patch.object(runtime.time, "sleep", side_effect=self.advance))

    def advance(self, seconds):
        self.time += seconds

    def reboot(self, **kwargs):
        runtime.reboot_guest(key=Path("unused"), qemu=self.qemu, log=self.messages.append, **kwargs)

    def commands(self):
        return [call.args[0][-1] for call in self.run.call_args_list]

    def test_already_rebooted_when_ssh_request_returns(self):
        # Regression: no probe ever sees the SSH service down.
        self.run.side_effect = [result(PROBE, stdout=OLD), result(REBOOT), result(PROBE, stdout=NEW)]
        self.reboot()
        self.assertEqual(self.commands(), [PROBE, REBOOT, PROBE])
        self.assertIn(f"{OLD} -> {NEW}", self.messages[-1])
        self.assertEqual(self.time, 0)

    def test_old_id_transient_ssh_failure_timeout_and_invalid_id_then_new(self):
        self.run.side_effect = [
            result(PROBE, stdout=OLD), result(REBOOT, rc=255, stdout="Connection closed"),
            result(PROBE, stdout=OLD), result(PROBE, rc=255, stderr="Connection refused"),
            subprocess.TimeoutExpired(["ssh", PROBE], 10), result(PROBE, stdout="not-a-uuid"),
            result(PROBE, stdout=NEW),
        ]
        self.reboot()
        self.assertEqual(self.commands().count(REBOOT), 1)
        self.assertEqual(self.time, 8)
        self.assertIn("exit 255", self.messages[1])
        self.assertIn(f"{OLD} -> {NEW}", self.messages[-1])

    def test_reboot_request_can_time_out_after_successful_reboot(self):
        def delayed(cmd, **kwargs):
            if cmd[-1] == REBOOT:
                self.advance(kwargs["timeout"])
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=b"partial output")
            return result(PROBE, stdout=NEW if self.time else OLD)

        self.run.side_effect = delayed
        self.reboot()
        self.assertIn("timed out", self.messages[1])
        self.assertIn("partial output", self.messages[1])
        self.assertIn(f"{OLD} -> {NEW}", self.messages[-1])
        self.assertEqual(self.time, 30)

    def test_rejected_reboot_is_not_retried(self):
        self.run.side_effect = [result(PROBE, stdout=OLD), result(REBOOT, rc=1, stdout="sudo: denied")]
        with self.assertRaisesRegex(RuntimeError, r"request failed .*sudo: denied"):
            self.reboot()
        self.assertEqual(self.commands(), [PROBE, REBOOT])
        self.assertIn("sudo: denied", self.messages[-1])

    def test_unchanged_id_times_out_even_with_working_ssh(self):
        def respond(cmd, **kwargs):
            return result(cmd[-1], stdout=OLD if cmd[-1] == PROBE else "")

        self.run.side_effect = respond
        with self.assertRaisesRegex(TimeoutError, "boot ID still"):
            self.reboot(timeout=5)
        self.assertEqual(self.time, 5)
        self.assertEqual(self.commands().count(REBOOT), 1)
        self.assertEqual([call.kwargs["timeout"] for call in self.run.call_args_list], [10, 5, 5, 3, 1])

    def test_qemu_exit_is_a_hard_failure(self):
        self.qemu.poll.side_effect = [None, 1]
        self.run.side_effect = [result(PROBE, stdout=OLD), result(REBOOT)]
        with self.assertRaisesRegex(RuntimeError, "QEMU exited .*exit 1"):
            self.reboot()
        self.assertEqual(self.commands(), [PROBE, REBOOT])

    def test_request_duration_counts_towards_deadline(self):
        def delayed(cmd, **kwargs):
            if cmd[-1] == REBOOT:
                self.advance(kwargs["timeout"])
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return result(PROBE, stdout=OLD)

        self.run.side_effect = delayed
        with self.assertRaisesRegex(TimeoutError, "not verified within 5s"):
            self.reboot(timeout=5)
        self.assertEqual(self.time, 5)
        self.assertEqual(self.commands(), [PROBE, REBOOT])

    def test_qemu_exit_after_boot_id_change_is_not_success(self):
        self.qemu.poll.side_effect = [None, None, 1]
        self.run.side_effect = [result(PROBE, stdout=OLD), result(REBOOT), result(PROBE, stdout=NEW)]
        with self.assertRaisesRegex(RuntimeError, "QEMU exited .*exit 1"):
            self.reboot()
        self.assertFalse(any("reboot verified" in message for message in self.messages))

    def test_invalid_initial_id_refuses_to_trigger_reboot(self):
        self.run.return_value = result(PROBE, stdout="not-a-uuid")
        with self.assertRaisesRegex(RuntimeError, "invalid boot ID"):
            self.reboot()
        self.assertEqual(self.commands(), [PROBE])


if __name__ == "__main__":
    unittest.main()
