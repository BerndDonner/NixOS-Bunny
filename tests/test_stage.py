import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import stage, csv_model, rollout


class StageTests(unittest.TestCase):
    def test_allowlist_is_self_contained_and_does_not_copy_local_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            destination = root / "ssd"
            for name in stage.DEPLOYMENT_FILES:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((ROOT / name).read_bytes())
            for name in ("trash/private.csv", "scripts/mct_vm/local.py",
                         "scripts/config/rollout-bunny.csv.sops", "scripts/config/rollout-bunny.sops.csv"):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("must not be copied")
            stale = destination / "scripts/mct_vm/obsolete.py"
            stale.parent.mkdir(parents=True)
            stale.touch()
            with patch.object(stage, "REPO_ROOT", source):
                stage._copy_deployment_files(destination, stage._deployment_sources())
            self.assertEqual({p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()},
                             set(stage.DEPLOYMENT_FILES))
            result = subprocess.run([sys.executable, str(destination / "scripts/mct-vm.py"), "--help"],
                                    cwd=destination, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("stage-rollout", result.stdout)

    def test_unknown_existing_entries_are_rejected_without_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            unknown = root / "trash"
            unknown.mkdir()
            with self.assertRaisesRegex(ValueError, "Unexpected staging entry"):
                stage._validate_medium_layout(root)
            self.assertTrue(unknown.is_dir())
            unknown.rmdir()
            images = root / "images"
            images.mkdir()
            (images / "sharky00.vmdk.zst").touch()
            stage._validate_medium_layout(root)
            (images / "notes.txt").touch()
            with self.assertRaisesRegex(ValueError, "Unexpected image entry"):
                stage._validate_medium_layout(root)
            self.assertTrue((images / "notes.txt").exists())

    def test_completion_marker_and_complete_image_set(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            images = root / "images"
            images.mkdir()
            rows = [csv_model.CsvRow(2, {"vm": "sharky00"}, False),
                    csv_model.CsvRow(3, {"vm": "sharky01"}, False)]
            cfg = Mock(mode="lockdown", rollout_prepared_images_dir=images)
            stamp = root / "ROLLOUT-STAGED.txt"
            valid = "NixOS-Bunny rollout medium\nmode=lockdown\nschool_arch=amd64\nschool_images=2\n"
            for row in rows:
                for suffix in (".vmdk.zst", ".vmdk.zst.sha256"):
                    (images / (row.vm + suffix)).touch()
            with patch.object(stage, "REPO_ROOT", root):
                with self.assertRaisesRegex(ValueError, "Missing rollout completion marker"):
                    stage.validate_staged_medium(cfg, rows)
                for invalid in (valid.replace("lockdown", "classroom"), valid.replace("=2", "=1"),
                                valid.replace("amd64", "arm64"), valid + "mode=lockdown\n"):
                    stamp.write_text(invalid)
                    with self.assertRaises(ValueError):
                        stage.validate_staged_medium(cfg, rows)
                stamp.write_text(valid)
                stage.validate_staged_medium(cfg, rows)
                (images / "sharky01.vmdk.zst.sha256").unlink()
                with self.assertRaisesRegex(ValueError, "Incomplete or unexpected"):
                    stage.validate_staged_medium(cfg, rows)

    def test_rollout_checks_marker_before_deploy_even_in_emergency(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            images = root / "images"
            images.mkdir()
            source = root / "rollout-sharky.csv"
            source.write_text(",".join(csv_model.CANONICAL_FIELDS) + "\nPC1,00,I3A,test,Test,test@example.invalid,Test.User\n")
            cfg = Mock(mode="lockdown", arch="amd64", host_prefix="sharky",
                       rollout_windows_vm_directory=r"C:\MCT_VMS", assignments_file=source,
                       rollout_prepared_images_dir=images, logs_dir=root)
            cfg.run.rollout_include = ("00",)
            cfg.run.rollout_exclude = ()
            for emergency, dry_run in ((False, False), (True, False), (False, True)):
                cfg.run.rollout_without_verification = emergency
                cfg.run.dry_run = dry_run
                cfg.run.extra_diagnostics = False
                with patch.object(stage, "REPO_ROOT", root), patch.object(rollout, "deploy_one") as deploy:
                    self.assertEqual(rollout.rollout_images(cfg), 2)
                    deploy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
