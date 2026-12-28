import subprocess
import json
from dataclasses import replace
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import stage, csv_model, rollout, config, artifacts, provenance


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
            (destination / "scripts/config/rollout-state.json").write_text(
                json.dumps({"mode":"classroom","classroom_prefix":"bunny","lockdown_prefix":"sharky",
                            "windows_domain":"GBS","windows_root":r"C:\MCT_VMS"}))
            # The copied package derives its own image source, independent of cwd.
            result = subprocess.run(
                [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "sys.path.insert(0, sys.argv[1]); from mct_vm.config import load_config; "
                 "print(load_config(phase=\"staged\").rollout_prepared_images_dir)", str(destination / "scripts")],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(Path(result.stdout.strip()), destination / "images")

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
            for name in ("notes.txt", "sharky00-lockdown.vmdk.zst", "bunny00.qcow2.zst"):
                with self.subTest(name=name):
                    unknown = images / name
                    unknown.touch()
                    with self.assertRaisesRegex(ValueError, "Unexpected image entry"):
                        stage._validate_medium_layout(root)
                    self.assertTrue(unknown.exists())
                    unknown.unlink()

    def test_completion_marker_and_complete_image_set(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            images = root / "images"
            images.mkdir()
            rows = [csv_model.CsvRow(2, {"vm": "sharky00"}, False),
                    csv_model.CsvRow(3, {"vm": "sharky01"}, False),
                    csv_model.CsvRow(4, {"vm": "sharky02"}, False)]
            cfg = replace(config.load_config(), mode="lockdown")
            stamp = root / "ROLLOUT-STAGED.txt"
            valid = ("NixOS-Bunny rollout medium\nmode=lockdown\nschool_arch=amd64\n"
                     "school_images=2\nschool_vms=sharky00,sharky01\n")
            for row in rows[:2]:
                for suffix in (".vmdk.zst", ".vmdk.zst.sha256"):
                    (images / (row.vm + suffix)).touch()
            with patch.object(stage, "REPO_ROOT", root), patch.object(config, "REPO_ROOT", root):
                with self.assertRaisesRegex(ValueError, "Missing rollout completion marker"):
                    stage.validate_staged_medium(cfg, rows, rows[:1])
                for invalid in (valid.replace("lockdown", "classroom"), valid.replace("=2", "=1"),
                                valid.replace("amd64", "arm64"), valid + "mode=lockdown\n",
                                valid.replace("sharky01", "sharky00"),
                                valid.replace("sharky01", "sharky99"),
                                valid.split("school_vms=")[0], valid.replace("sharky00,sharky01", "")):
                    stamp.write_text(invalid)
                    with self.assertRaises(ValueError):
                        stage.validate_staged_medium(cfg, rows, rows[:1])
                stamp.write_text(valid)
                for selected in (rows[:1], rows[:2], rows[1:2], []):
                    stage.validate_staged_medium(cfg, rows, selected)
                for selected in (rows, rows[2:]):
                    with self.assertRaisesRegex(ValueError, "Selected rollout VMs not staged: sharky02"):
                        stage.validate_staged_medium(cfg, rows, selected)
                unexpected = images / "sharky02.vmdk.zst"
                unexpected.touch()
                with self.assertRaisesRegex(ValueError, "Incomplete or unexpected"):
                    stage.validate_staged_medium(cfg, rows, rows[:1])
                unexpected.unlink()
                actual_images = root / "actual-images"
                images.rename(actual_images)
                images.symlink_to(actual_images, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, "Expected the staged school image directory"):
                    stage.validate_staged_medium(cfg, rows, rows[:1])
                images.unlink()
                actual_images.rename(images)
                (images / "sharky01.vmdk.zst.sha256").unlink()
                with self.assertRaisesRegex(ValueError, "Incomplete or unexpected"):
                    stage.validate_staged_medium(cfg, rows, rows[:1])

    def test_selective_stage_and_rollout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            csv_text = ",".join(csv_model.CANONICAL_FIELDS) + "\n" + (
                "PC1,00,I3A,alice,Alice,alice@example.invalid,Alice.Windows\n"
                "PC2,01,I3A,bob,Bob,bob@example.invalid,Bob.Windows\n"
                "PC3,02,E3A,carol,Carol,carol@example.invalid,Carol.Windows\n")
            classroom = root / "bunny.csv"
            lockdown = root / "sharky.csv"
            classroom.write_text(csv_text)
            lockdown.write_text(csv_text)
            base = config.load_config()
            cfg = replace(base, mode="lockdown", arch="amd64", vm_images_root=root / "vms",
                          classroom_assignments=classroom, lockdown_assignments=lockdown,
                          rollout_staging_dir=root / "ssd", rollout_windows_domain="GBS",
                          run=replace(base.run, vms_include=("I3A",), vms_exclude=(),
                                      rollout_include=("00",), rollout_exclude=(), dry_run=False))
            # Actual runs load their mode from the same TOML that is staged.
            # Mirror that contract instead of depending on the semester default.
            cfg.vm_artifacts_dir.mkdir(parents=True)
            provenance.write_record(provenance.golden_record_path(
                cfg.vm_artifacts_dir.with_name(cfg.vm_artifacts_dir.name + ".finalized.qcow2")),
                {"generation": "fixture"})
            rows = csv_model.read_rollout_csv(lockdown, host_prefix="sharky").active_rows()
            for row in rows[:2]:
                vm = row.vm
                image = artifacts.image_artifacts(vm).compressed(cfg.vm_artifacts_dir)
                image.write_bytes(vm.encode())
                sha = artifacts.write_checksum_sidecar(image)
                provenance.write_record(provenance.vm_record_path(cfg.vm_artifacts_dir, vm), {
                    "inputs": {"arch": "amd64", "mode": "lockdown", "student": provenance.identity(row),
                               "golden_generation": "fixture"}, "exports": {image.name: sha}})
            # No E3A artifact exists. Staging must not require it.
            self.assertEqual(stage.stage_rollout(cfg), 0)
            ssd = cfg.rollout_staging_dir
            self.assertEqual((ssd / "scripts/config/rollout-sharky.csv").read_text(), csv_text)
            self.assertIn("school_vms=sharky00,sharky01", (ssd / "ROLLOUT-STAGED.txt").read_text())
            staged_config = ssd / "scripts/config/rollout.toml"
            rollout_table = tomllib.loads(staged_config.read_text())["rollout"]
            self.assertNotIn("prepared_images_dir", rollout_table)
            self.assertEqual(rollout_table["staging_dir"], "")
            staged = replace(config.load_config(staged_config, phase="staged"), logs_dir=ssd / "logs", run=cfg.run)
            self.assertIsNone(staged.rollout_staging_dir)
            self.assertEqual(staged.lockdown_assignments, ssd / "scripts/config/rollout-sharky.csv")
            with patch.object(stage, "REPO_ROOT", ssd), patch.object(config, "REPO_ROOT", ssd), \
                 patch.object(rollout, "deploy_one") as deploy:
                self.assertEqual(staged.rollout_prepared_images_dir, ssd / "images")
                self.assertEqual(rollout.rollout_images(staged), 0)
                self.assertEqual([c.kwargs["vm"] for c in deploy.call_args_list], ["sharky00"])
                deploy.reset_mock()
                # Changing rollout selection must not require staging again.
                full = replace(staged, run=replace(staged.run, rollout_include=("I3A",)))
                self.assertEqual(rollout.rollout_images(full), 0)
                self.assertEqual([c.kwargs["vm"] for c in deploy.call_args_list], ["sharky00", "sharky01"])
                for emergency, dry_run in ((False, False), (True, False), (False, True)):
                    deploy.reset_mock()
                    invalid = replace(staged, run=replace(staged.run, rollout_include=("*",),
                                      rollout_without_verification=emergency, dry_run=dry_run))
                    self.assertEqual(rollout.rollout_images(invalid), 2)
                    deploy.assert_not_called()
            # Failed preflight leaves the previous medium untouched.
            marker = (ssd / "ROLLOUT-STAGED.txt").read_bytes()
            with self.assertRaisesRegex(ValueError, "recorded rollout attempts"):
                stage.stage_rollout(cfg)
            # Restore test fixture to the state before any remote attempt.
            (ssd / "logs/rollout-targets.jsonl").unlink()
            with self.assertRaises(FileNotFoundError):
                stage.stage_rollout(replace(cfg, run=replace(cfg.run, vms_include=("*",))))
            self.assertEqual((ssd / "ROLLOUT-STAGED.txt").read_bytes(), marker)
            with patch.object(stage.shutil, "disk_usage", return_value=Mock(free=0)):
                with self.assertRaisesRegex(OSError, "Insufficient SSD space"):
                    stage.stage_rollout(cfg)
                self.assertEqual((ssd / "ROLLOUT-STAGED.txt").read_bytes(), marker)
            with patch.object(stage, "_copy_verified_image", side_effect=RuntimeError("copy failed")):
                with self.assertRaisesRegex(RuntimeError, "copy failed"):
                    stage.stage_rollout(cfg)
                self.assertFalse((ssd / "ROLLOUT-STAGED.txt").exists())
            # Restaging a smaller selection removes the previously staged pair.
            self.assertEqual(stage.stage_rollout(replace(cfg, run=replace(cfg.run, vms_exclude=("01",)))), 0)
            self.assertEqual({p.name for p in (ssd / "images").iterdir()},
                             {"sharky00.vmdk.zst", "sharky00.vmdk.zst.sha256"})

    def test_private_profiles_follow_staging_selection_across_architectures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            classroom = root / "classroom.csv"
            classroom.write_text(",".join(csv_model.CANONICAL_FIELDS) + "\n"
                                 "PC1,00,I3A,alice,Alice,alice@example.invalid,Alice.Windows\n"
                                 "PC2,01,E3A,bob,Bob,bob@example.invalid,Bob.Windows\n")
            (root / "private-devices.csv").write_text("id,profile\n00,macos-arm64\n00,linux-amd64\n01,windows-amd64\n")
            base = config.load_config()
            cfg = replace(base, mode="classroom", arch="arm64", classroom_assignments=classroom,
                          vm_images_root=root / "vms", run=replace(base.run, vms_include=("I3A",), vms_exclude=()))
            doc = csv_model.read_rollout_csv(classroom, host_prefix=cfg.classroom_prefix)
            with patch.object(config, "CONFIG_DIR", root), patch.object(stage, "require_vm"), patch.object(stage, "require_export"), patch.object(stage, "verify_checksum_sidecar", return_value="a" * 64) as verify:
                school = stage._preflight_school_images(cfg, doc)
                private = stage._preflight_private_images(cfg, doc)
            self.assertEqual([item.vm for item in school], ["bunny00"])
            self.assertEqual(school[0].image.parent, root / "vms" / "amd64" / cfg.golden_image.stem)
            self.assertEqual(cfg.rollout_staging_source_dir, school[0].image.parent)
            self.assertEqual({(item.device.vm, item.arch, item.image.name) for item in private},
                             {("bunny00", "arm64", "bunny00.vmdk.zst"), ("bunny00", "amd64", "bunny00.qcow2.zst")})
            self.assertEqual(verify.call_count, 3)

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
