"""Artifact lineage and process safety without real images or Nix."""
from dataclasses import replace
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import config, provenance, runtime, vm_build
from mct_vm.csv_model import CsvRow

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
