"""Host orchestration and shell syntax tests, not actual QEMU/Nix execution."""
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import config, vm_smoke


class VMSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "materialized-source"
        self.cfg = config.load_golden()
        for name in ("flake.nix", "flake.lock", "scripts/config/golden.toml", "scripts/config/vms.toml"):
            destination = self.source / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, destination)

    def test_explicit_archive_materializes_locked_git_source(self):
        with patch.object(vm_smoke.subprocess, "check_output",
                          return_value=json.dumps({"path": str(self.source), "inputs": {}})) as archive:
            self.assertEqual(vm_smoke._snapshot(self.cfg), self.source)
        archive.assert_called_once_with(
            ["nix", "flake", "archive", "--no-update-lock-file", "--json", "."],
            cwd=ROOT, text=True,
        )

    def test_archive_missing_source_path(self):
        with patch.object(vm_smoke.subprocess, "check_output", return_value='{"inputs": {}}'):
            with self.assertRaisesRegex(RuntimeError, "did not return a source path"):
                vm_smoke._snapshot(self.cfg)

    def test_archive_rejects_incomplete_source(self):
        (self.source / "flake.lock").unlink()
        with patch.object(vm_smoke.subprocess, "check_output",
                          return_value=json.dumps({"path": str(self.source)})):
            with self.assertRaisesRegex(RuntimeError, "missing flake.lock"):
                vm_smoke._snapshot(self.cfg)

    def test_archive_rejects_changed_workflow(self):
        other_arch = "arm64" if self.cfg.arch == "amd64" else "amd64"
        with patch.object(vm_smoke.subprocess, "check_output",
                          return_value=json.dumps({"path": str(self.source)})):
            with self.assertRaisesRegex(RuntimeError, "configuration changed"):
                vm_smoke._snapshot(replace(self.cfg, arch=other_arch))


class VMSmokeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        cfg = config.load_golden()
        self.cfg = replace(cfg, vm_images_root=self.root / "images",
                           logs_dir=self.root / "logs")
        self.base = self.root / "immutable-base.qcow2"
        self.base.write_bytes(b"immutable image")
        # No host Nix or QEMU, and no actual SSH or private key access.
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.source = self.stack.enter_context(patch.object(vm_smoke, "_snapshot", return_value=ROOT))
        self.build = self.stack.enter_context(patch.object(vm_smoke, "_nix_build_generic_qcow2", return_value=self.base))
        self.capacity = self.stack.enter_context(patch.object(vm_smoke, "verify_qcow2_capacity"))
        self.key = self.stack.enter_context(patch.object(vm_smoke, "verify_provisioning_key_pair"))
        self.stack.enter_context(patch.object(vm_smoke, "need_cmd"))
        self.stack.enter_context(patch.object(vm_smoke, "check_ssh_port_free"))
        self.run = self.stack.enter_context(patch.object(vm_smoke.subprocess, "run"))
        self.processes = [Mock(returncode=0, **{"poll.return_value": None}) for _ in range(4)]
        self.start = self.stack.enter_context(patch.object(vm_smoke, "start_qemu", side_effect=self.processes))
        self.stack.enter_context(patch.object(vm_smoke, "wait_for_ssh_service"))
        self.stack.enter_context(patch.object(vm_smoke, "verify_ssh_login"))
        self.poweroff = self.stack.enter_context(patch.object(vm_smoke, "poweroff_guest"))
        self.stop = self.stack.enter_context(patch.object(vm_smoke, "stop_qemu"))
        self.guest = self.stack.enter_context(patch.object(vm_smoke, "_guest"))
        self.send = self.stack.enter_context(patch.object(vm_smoke, "_send_snapshot", return_value="/tmp/test-snapshot"))

    def test_four_cold_boots_same_disposable_overlay_and_source(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(vm_smoke.vm_smoke_test(self.cfg), 0)
        self.build.assert_called_once()
        self.assertEqual(self.build.call_args.kwargs["flake_ref"], f"path:{ROOT}")
        work = self.build.call_args.kwargs["out_link"].parent
        self.assertFalse(work.exists())
        self.capacity.assert_called_once_with(self.base, size_gib=self.cfg.image_disk_size_gib)
        expected_overlay = work / "smoke.qcow2"
        self.assertIn(
            ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(self.base), str(expected_overlay)],
            [c.args[0] for c in self.run.call_args_list],
        )
        self.assertEqual(self.start.call_count, 4)
        self.assertEqual(self.poweroff.call_count, 4)
        self.stop.assert_not_called()
        for call in self.start.call_args_list:
            self.assertEqual(call.kwargs["disk"], expected_overlay)
            self.assertEqual(call.kwargs["vars_file"], work / "smoke.OVMF_VARS.fd")
            self.assertTrue(call.kwargs["headless"])
            self.assertEqual(call.kwargs["arch"], self.cfg.arch)
        calls = self.guest.call_args_list
        self.assertEqual(len(calls), 6)
        self.assertEqual(calls[0].args[2], "golden")
        self.assertEqual(calls[0].args[3], "1")
        self.assertEqual(calls[0].args[5], "active")
        self.assertEqual(calls[1].args[5], "inactive")
        self.assertIn("nixos-rebuild switch", calls[2].args[1])
        self.assertEqual(calls[2].args[2], "/tmp/test-snapshot")
        self.assertEqual(calls[2].args[3:], (config.load_vms().classroom_prefix + "00-" + self.cfg.arch,
                                           config.load_vms().classroom_prefix + "00"))
        self.assertEqual(calls[3].args[3], "2")
        self.assertIn("nix-collect-garbage", calls[4].args[1])
        self.assertEqual(calls[5].args[3], "1")
        self.assertEqual(self.base.read_bytes(), b"immutable image")
        self.assertEqual(len(list(self.cfg.logs_dir.glob("*.log"))), 1)

    def test_arm_uses_the_same_runner_with_longer_boot_timeout(self):
        cfg = replace(self.cfg, arch="arm64")
        with redirect_stdout(StringIO()):
            self.assertEqual(vm_smoke.vm_smoke_test(cfg), 0)
        self.assertEqual(self.start.call_count, 4)
        self.assertTrue(all(call.kwargs["arch"] == "arm64" for call in self.start.call_args_list))
        self.assertEqual(self.guest.call_args_list[0].args[4], "aarch64")
        self.assertEqual(self.guest.call_args_list[0].kwargs["timeout"], 600)
        self.assertEqual(self.guest.call_args_list[2].args[3:],
                         (config.load_vms().classroom_prefix + "00-arm64", config.load_vms().classroom_prefix + "00"))

    def test_failure_diagnoses_stops_and_removes_only_test_image(self):
        self.cfg.vm_images_dir.mkdir(parents=True)
        existing = self.cfg.vm_images_dir / "golden.qcow2"
        existing.write_bytes(b"protected")
        self.guest.side_effect = [subprocess.CalledProcessError(1, ["ssh"]), None]
        with redirect_stdout(StringIO()), self.assertRaises(subprocess.CalledProcessError):
            vm_smoke.vm_smoke_test(self.cfg)
        self.start.assert_called_once()
        self.stop.assert_called_once_with(self.processes[0])
        self.assertEqual(self.guest.call_args_list[-1].args[1], vm_smoke._DIAGNOSE)
        self.assertEqual(list(self.cfg.vm_images_dir.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"protected")
        self.assertEqual(len(list(self.cfg.logs_dir.glob("*.log"))), 1)

    def test_dry_run_does_not_read_keys_build_or_touch_files(self):
        cfg = replace(self.cfg, run=replace(self.cfg.run, dry_run=True))
        with redirect_stdout(StringIO()):
            self.assertEqual(vm_smoke.vm_smoke_test(cfg), 0)
        self.key.assert_not_called()
        self.build.assert_not_called()
        self.start.assert_not_called()
        self.guest.assert_not_called()
        self.assertFalse(cfg.vm_images_dir.exists())
        self.assertFalse(cfg.logs_dir.exists())


class VMSmokeShellTests(unittest.TestCase):
    def test_rebuild_uses_qualified_selector_but_unqualified_hostname(self):
        # Execute the real guest script with controlled shell functions.
        # Merely mocking _guest would miss a wrong hostname comparison.
        stubs = r'''
current=/nix/store/before
nixos-rebuild() {
    test "$*" = "switch --flake path:/tmp/source#$EXPECTED_SELECTOR --no-update-lock-file" || return 1
    current=/nix/store/after
}
readlink() { printf '%s\n' "$current"; }
nix-env() { printf '1\n2\n'; }
cat() { test "$1" = /etc/hostname && printf 'bunny00\n'; }
'''
        for arch in ("amd64", "arm64"):
            selector = "bunny00-" + arch
            script = f"EXPECTED_SELECTOR={selector}\n" + stubs + vm_smoke._REBUILD
            cmd = ["bash", "-s", "--", "/tmp/source", selector]
            with self.subTest(arch=arch):
                subprocess.run([*cmd, "bunny00"], input=script, text=True, check=True)
                result = subprocess.run([*cmd, selector], input=script, text=True)
                self.assertNotEqual(result.returncode, 0)

    def test_all_remote_shell_scripts_have_valid_syntax(self):
        for script in (vm_smoke._GENERATIONS + vm_smoke._BOOT_CHECK,
                       vm_smoke._REBUILD, vm_smoke._CLEANUP,
                       vm_smoke._DIAGNOSE, vm_smoke.repart_ready_script()):
            with self.subTest(script=script[:65]):
                subprocess.run(["bash", "-n"], input=script, text=True, check=True)


if __name__ == "__main__":
    unittest.main()
