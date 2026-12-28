"""Artifact lineage and process safety without real images or Nix."""
from dataclasses import replace
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import config, provenance, runtime
from mct_vm.csv_model import CsvRow

class ProvenanceTests(unittest.TestCase):
    def test_artifact_identity_ignores_pc_but_not_student_or_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = replace(config.load_config(), vm_images_root=root)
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
                provenance.require_vm(cfg, row)
            provenance.write_record(manifest, data)
            row.raw["pcname"] = "PC2"
            self.assertEqual(provenance.require_vm(cfg, row), data)
            provenance.require_export(data, root / "disk.zst", "a"*64)
            with self.assertRaisesRegex(ValueError, "Export provenance"):
                provenance.require_export(data, root / "disk.zst", "b"*64)
            row.raw["email"] = "b@example.invalid"
            with self.assertRaisesRegex(ValueError, "student"):
                provenance.require_vm(cfg, row)
            row.raw["email"] = "a@example.invalid"
            provenance.write_record(source, {"generation": "two"})
            with self.assertRaisesRegex(ValueError, "Golden generation"):
                provenance.require_vm(cfg, row)

    def test_distinct_lineages_choose_arch_not_current_golden(self):
        cfg = replace(config.load_config(), golden_refs=("amd64/first", "arm64/other"))
        arm = cfg.for_lineage("arm64/other")
        self.assertEqual(arm.arch, "arm64")
        self.assertEqual(arm.vm_artifacts_dir.name, "other")
        self.assertEqual(arm.rollout_staging_source_dir.name, "first")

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
