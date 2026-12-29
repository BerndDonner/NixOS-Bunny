"""Artifact lineage and process safety without real images or Nix."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import config, provenance, runtime, vm_build
from mct_vm.csv_model import CsvRow

class SystemIdentityTests(unittest.TestCase):
    def test_system_identities_retains_both_paths_for_classroom_and_lockdown(self):
        for mode, vm in (("classroom", "bunny00"), ("lockdown", "sharky00")):
            with self.subTest(mode=mode):
                cfg = SimpleNamespace(arch="amd64", mode=mode)
                row = CsvRow(1, {"vm": vm}, False)
                targets = [f"{vm}-amd64"]
                if mode == "lockdown":
                    targets.append(f"{vm}-prepare-amd64")
                payload = {target: {"drvPath": f"{target}.drv", "outputPath": target}
                           for target in targets}
                with patch.object(vm_build.subprocess, "check_output",
                                  return_value=json.dumps(payload)) as evaluate:
                    actual = vm_build._system_identities(cfg, [row], "revision")
                self.assertEqual(actual, {
                    target: {"drvPath": f"{target}.drv", "outPath": target}
                    for target in targets})
                expression = evaluate.call_args.args[0][-1]
                self.assertIn("outputPath = system.outPath", expression)
                for target in targets:
                    self.assertIn(target, expression)

    def test_system_identities_rejects_collapsed_or_incomplete_json(self):
        cfg = SimpleNamespace(arch="amd64", mode="classroom")
        row = CsvRow(1, {"vm": "bunny00"}, False)
        target = "bunny00-amd64"
        for payload in ("invalid", {}, {target: "output"},
                        {target: {"outputPath": "output"}},
                        {target: {"drvPath": "drv", "outputPath": ""}},
                        {target: {"drvPath": 42, "outputPath": "output"}}):
            with self.subTest(payload=payload):
                with patch.object(vm_build.subprocess, "check_output",
                                  return_value=json.dumps(payload)):
                    with self.assertRaisesRegex(ValueError, "Nix system identit"):
                        vm_build._system_identities(cfg, [row], "revision")

    @unittest.skipUnless(shutil.which("nix"), "Nix not installed")
    def test_system_identities_real_nix_json_does_not_collapse_outpath(self):
        # Exercise the actual --apply expression against synthetic systems, not
        # a mock of Nix's special JSON coercion for an attrset with outPath.
        cfg = SimpleNamespace(arch="amd64", mode="lockdown")
        row = CsvRow(1, {"vm": "sharky00"}, False)
        fixture = '''{
          "sharky00-amd64".config.system.build.toplevel = {
            drvPath = "final-drv"; outPath = "final-output";
          };
          "sharky00-prepare-amd64".config.system.build.toplevel = {
            drvPath = "prepare-drv"; outPath = "prepare-output";
          };
        }'''
        real_check_output = subprocess.check_output

        def eval_fixture(cmd, **kwargs):
            return real_check_output([
                "nix", "--extra-experimental-features", "nix-command", "eval", "--json",
                "--expr", fixture, "--apply", cmd[-1]], **kwargs)

        with patch.object(vm_build.subprocess, "check_output", side_effect=eval_fixture):
            self.assertEqual(vm_build._system_identities(cfg, [row], "revision"), {
                "sharky00-amd64": {"drvPath": "final-drv", "outPath": "final-output"},
                "sharky00-prepare-amd64": {"drvPath": "prepare-drv", "outPath": "prepare-output"},
            })


class ProvenanceTests(unittest.TestCase):
    def test_artifact_identity_ignores_pc_but_not_student_or_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = replace(config.load_vms(), vm_images_root=root)
            directory = cfg.vm_artifacts_dir
            directory.mkdir(parents=True)
            row = CsvRow(1, {"vm": "bunny01", "course": "I3A", "forgejo": "alice",
                             "full_name": "Alice", "email": "a@example.invalid", "pcname": "PC1",
                             "windows_user": "Alice.Windows"}, False)
            source = provenance.golden_record_path(directory.with_name(directory.name + ".finalized.qcow2"))
            provenance.write_record(source, {"generation": "one"})
            manifest = provenance.vm_record_path(directory, row.vm)
            data = {"inputs": {"student": provenance.identity(row), "arch": cfg.arch,
                               "mode": cfg.mode, "golden_generation": "one"}, "exports": {"disk.zst": "a"*64}}
            with self.assertRaisesRegex(ValueError, "Missing provenance"):
                provenance.require_vm(directory, row, arch=cfg.arch, mode=cfg.mode)
            provenance.write_record(manifest, data)
            row.raw["pcname"] = "PC2"
            self.assertEqual(provenance.require_vm(directory, row, arch=cfg.arch, mode=cfg.mode), data)
            provenance.require_export(data, root / "disk.zst", "a"*64)
            with self.assertRaisesRegex(ValueError, "Export provenance"):
                provenance.require_export(data, root / "disk.zst", "b"*64)
            row.raw["email"] = "b@example.invalid"
            with self.assertRaisesRegex(ValueError, "student"):
                provenance.require_vm(directory, row, arch=cfg.arch, mode=cfg.mode)
            row.raw["email"] = "a@example.invalid"
            provenance.write_record(source, {"generation": "two"})
            with self.assertRaisesRegex(ValueError, "Golden generation"):
                provenance.require_vm(directory, row, arch=cfg.arch, mode=cfg.mode)

    def test_distinct_lineages_choose_arch_not_current_golden(self):
        cfg = replace(config.load_vms(), golden_refs=("amd64/first", "arm64/other"))
        arm = cfg.for_lineage("arm64/other")
        self.assertEqual(arm.arch, "arm64")
        self.assertEqual(arm.vm_artifacts_dir.name, "other")
        self.assertEqual(cfg.for_lineage("amd64/first").vm_artifacts_dir.name, "first")

    def test_host_provisioning_git_blob_ids_ignore_docs_and_detect_dirty_code(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            files = ("scripts/mct_vm/vm_build.py", "scripts/mct_vm/learning_path.py",
                     "scripts/mct_vm/boot.py", "scripts/mct_vm/runtime.py", "scripts/run-qemu.sh")
            for name in files:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            old = vm_build._provisioning_identities(root)
            (root / "README.md").write_text("documentation")
            self.assertEqual(vm_build._provisioning_identities(root), old)
            (root / files[0]).write_text("modified provisioner")
            new = vm_build._provisioning_identities(root)
            self.assertEqual({name for name in old if old[name] != new[name]}, {files[0]})

    def test_poweroff_requires_successful_qemu_exit(self):
        qemu = Mock()
        qemu.poll.return_value = None
        qemu.wait.return_value = 1
        with patch.object(runtime, "ssh_base", return_value=["ssh"]), patch.object(runtime.subprocess, "run"):
            with self.assertRaisesRegex(RuntimeError, "status 1"):
                runtime.poweroff_guest(key=Path("unused"), qemu=qemu)
            qemu.wait.return_value = 0
            runtime.poweroff_guest(key=Path("unused"), qemu=qemu)
            qemu.poll.return_value = 0
            with self.assertRaisesRegex(RuntimeError, "before guest poweroff"):
                runtime.poweroff_guest(key=Path("unused"), qemu=qemu)

if __name__ == "__main__":
    unittest.main()
