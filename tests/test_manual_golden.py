"""Exercise the checklist and CLI guidance without touching VM artifacts."""

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import cli, golden, manual_golden, provenance
from mct_vm.config import load_golden
from dataclasses import replace


class ChecklistTests(unittest.TestCase):
    def test_read_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checklist.md"
            path.write_text("# Title\n\nText\n## Group\n- [ ] First\n- [ ] Second\n", encoding="utf-8")
            self.assertEqual(manual_golden.read_checklist(path),
                             [(False, "Title"), (False, "Group"), (True, "First"), (True, "Second")])
            path.write_text("# No tasks\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                manual_golden.read_checklist(path)
        self.assertTrue(any(checkable for checkable, _ in manual_golden.read_checklist(manual_golden.CHECKLIST)))

    def test_toggle_out_of_order_and_quit(self):
        curses = SimpleNamespace(KEY_UP=259, KEY_DOWN=258, A_REVERSE=1, A_NORMAL=0, A_BOLD=2)
        screen = Mock()
        screen.getmaxyx.return_value = (10, 80)
        screen.getch.side_effect = [curses.KEY_DOWN, curses.KEY_DOWN, ord(" "),
                                    curses.KEY_UP, curses.KEY_UP, ord(" "),
                                    curses.KEY_DOWN, curses.KEY_DOWN, ord(" "), ord("q")]
        frames = []
        lines = []
        screen.erase.side_effect = lines.clear
        screen.addnstr.side_effect = lambda y, x, line, n, *attr: lines.append(line[:n])
        screen.refresh.side_effect = lambda: frames.append(list(lines))
        entries = [(False, "Heading"), (True, "First"), (True, "Second"), (True, "Third")]
        manual_golden._show(screen, entries, curses)
        self.assertIn("[x] Third", frames[3])
        self.assertIn("[x] First", frames[6])
        self.assertIn("[ ] Second", frames[6])
        self.assertIn("[ ] Third", frames[-1])
        self.assertIn("[x] First", frames[-1])
        self.assertTrue(frames[-1][-1].startswith("1/3"))
        screen.getch.side_effect = [ord("q")]
        manual_golden._show(screen, entries, curses)
        self.assertTrue(frames[-1][-1].startswith("0/3"))

    def test_small_terminal_scroll_and_resize(self):
        curses = SimpleNamespace(KEY_UP=259, KEY_DOWN=258, A_REVERSE=1, A_NORMAL=0, A_BOLD=2)
        screen = Mock()
        screen.getmaxyx.side_effect = [(2, 8), (4, 20), (4, 20), (4, 20)]
        screen.getch.side_effect = [410, curses.KEY_DOWN, ord(" "), ord("q")]
        entries = [(True, "First task"), (True, "A very long second task that wraps")]
        manual_golden._show(screen, entries, curses)
        self.assertTrue(any("[x] A very long" in call.args[2] for call in screen.addnstr.call_args_list))

    def test_reopen_only_prepared_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "golden.qcow2"
            cfg = replace(load_golden(), golden_image=image, golden_vars=image.with_suffix(".OVMF_VARS.fd"))
            with patch.object(golden, "_read_live_session", return_value=None), \
                 patch.object(golden, "start_qemu") as start, \
                 patch.object(golden, "_write_session"), patch.object(golden, "wait_for_ssh_service"):
                with self.assertRaises(RuntimeError):
                    golden.open_manual_golden(cfg)
                cfg.golden_building_image.touch()
                cfg.golden_building_vars.touch()
                cfg.golden_preparing_image.touch()
                with self.assertRaises(RuntimeError):
                    golden.open_manual_golden(cfg)
                start.assert_not_called()
                cfg.golden_preparing_image.unlink()
                provenance.write_record(provenance.golden_record_path(image), {"arch": cfg.arch})
                golden.open_manual_golden(cfg)
                start.assert_called_once()
            with patch.object(golden, "_read_live_session", return_value=(
                    123, cfg.golden_building_image, cfg.golden_building_vars)), \
                 patch.object(golden, "start_qemu") as start:
                golden.open_manual_golden(cfg)
                start.assert_not_called()

    def test_dry_run_and_noninteractive(self):
        cfg = SimpleNamespace(run=SimpleNamespace(dry_run=True))
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(manual_golden.manual_golden(cfg), 0)
        self.assertIn("Dry run", output.getvalue())
        cfg.run.dry_run = False
        with patch.object(sys.stdin, "isatty", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "interactive terminal"):
                manual_golden.manual_golden(cfg)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.cfg = SimpleNamespace(mode="lockdown", arch="amd64", run=SimpleNamespace(dry_run=False),
                                   golden_image=Path(temporary.name) / "golden.qcow2",
                                   preparation_host_key=None, provisioning_public_key=None)
        self.handlers = {name: Mock(return_value=0) for name in (
            "_config_check", "edit_assignments", "build_golden", "vm_smoke_test", "manual_golden", "finalize_golden",
            "build_vms", "build_rollout_images", "stage_rollout", "rollout_images", "cleanup_rollout",
            "reset_golden", "reset_finalized_golden", "reset_vms", "reset_rollout_images")}

    def run_command(self, command):
        output = StringIO()
        with patch.multiple(cli, **self.handlers), patch.multiple(cli, load_golden=Mock(return_value=self.cfg), load_vms=Mock(return_value=self.cfg), load_stage=Mock(return_value=self.cfg), load_staged=Mock(return_value=self.cfg)), \
             patch.object(cli, "verify_provisioning_key_pair"), patch.object(cli, "print_run_controls"), \
             redirect_stdout(output), redirect_stderr(StringIO()):
            result = cli.main([command])
        return result, output.getvalue()

    def test_next_steps(self):
        expected = {
            "check-config": "build-golden",
            "build-golden": "manual-golden", "manual-golden": "finalize-golden",
            "finalize-golden": "build-vms", "build-vms": "build-rollout-images",
            "build-rollout-images": "stage-rollout",
        }
        for command, next_step in expected.items():
            with self.subTest(command=command):
                result, output = self.run_command(command)
                self.assertEqual(result, 0)
                self.assertIn(f"./scripts/mct-vm.py {next_step}\n", output)
        result, output = self.run_command("stage-rollout")
        self.assertEqual(result, 0)
        self.assertIn(r"python scripts\mct-vm.py rollout", output)
        self.assertIn("Windows teacher PC", output)

    def test_existing_protected_golden(self):
        self.cfg.golden_image.touch()
        result, output = self.run_command("build-golden")
        self.assertEqual(result, 0)
        self.assertIn("./scripts/mct-vm.py finalize-golden", output)
        self.assertNotIn("./scripts/mct-vm.py manual-golden", output)

    def test_no_hint_after_failure_dry_run_reset_or_rollout(self):
        self.handlers["build_golden"].return_value = 1
        result, output = self.run_command("build-golden")
        self.assertEqual(result, 1)
        self.assertNotIn("Next step", output)
        self.handlers["build_golden"].side_effect = RuntimeError("failed")
        self.assertNotIn("Next step", self.run_command("build-golden")[1])
        self.cfg.run.dry_run = True
        self.assertNotIn("Next step", self.run_command("build-vms")[1])
        self.cfg.run.dry_run = False
        for command in cli.COMMANDS - set(cli.PIPELINE) | {"rollout"}:
            with self.subTest(command=command):
                result, output = self.run_command(command)
                self.assertEqual(result, 0)
                self.assertNotIn("Next step", output)


if __name__ == "__main__":
    unittest.main()
