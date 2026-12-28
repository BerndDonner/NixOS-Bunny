"""Synthetic real filesystem exports, staged media and rollout preflights."""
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
from mct_vm import stage, csv_model, rollout, config, artifacts, provenance, images

CSV = ",".join(csv_model.CANONICAL_FIELDS) + "\n" + (
    "PC1,00,I3A,alice,Alice,alice@example.invalid,Alice.Windows\n"
    "PC2,01,I3A,bob,Bob,bob@example.invalid,Bob.Windows\n"
    "PC3,02,E3A,carol,Carol,carol@example.invalid,Carol.Windows\n")


class StageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_allowlist_is_self_contained_and_does_not_copy_local_files(self):
        source, destination = self.root / "source", self.root / "ssd"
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
        (destination / "scripts/config").mkdir(parents=True)
        stage._write_staged_config(destination / "scripts/config/rollout.toml", config.load_stage())
        (destination / "scripts/config/rollout-state.json").write_text(json.dumps(
            {"mode":"classroom","host_prefix":"bunny","windows_domain":"GBS","windows_root":r"C:\MCT_VMS"}))
        result = subprocess.run(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
             "from mct_vm.config import load_staged; print(load_staged().rollout_prepared_images_dir)",
             str(destination / "scripts")], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), destination / "images")

    def test_unknown_existing_entries_are_rejected_without_deletion(self):
        unknown = self.root / "trash"
        unknown.mkdir()
        with self.assertRaisesRegex(ValueError, "Unexpected staging entry"):
            stage._validate_medium_layout(self.root)
        self.assertTrue(unknown.is_dir())
        unknown.rmdir()
        folder = self.root / "images"
        folder.mkdir()
        (folder / "sharky00.vmdk.zst").touch()
        stage._validate_medium_layout(self.root)
        for name in ("notes.txt", "sharky00-lockdown.vmdk.zst", "bunny00.qcow2.zst"):
            with self.subTest(name=name):
                unknown = folder / name
                unknown.touch()
                with self.assertRaisesRegex(ValueError, "Unexpected image entry"):
                    stage._validate_medium_layout(self.root)
                self.assertTrue(unknown.exists())
                unknown.unlink()

    def fixture(self, mode="lockdown", arch="amd64", private=()):
        """Prepare finalized VM records, real compressed pairs and run the actual export."""
        path = self.root / "assignments.csv"
        path.write_text(CSV)
        (self.root / "private-devices.csv").write_text("id,profile\n" + "".join(private))
        cfg = replace(config.load_vms(), mode=mode, vm_images_root=self.root / "vms",
                      classroom_assignments=path, lockdown_assignments=path,
                      run=config.RunConfig(vms_include=("I3A",))).for_lineage(arch + "/golden-test")
        directory = cfg.vm_artifacts_dir
        directory.mkdir(parents=True, exist_ok=True)
        provenance.write_record(provenance.golden_record_path(cfg.golden_finalized_image),
                                {"generation": "fixture-" + arch})
        doc = csv_model.read_rollout_csv(path, host_prefix=cfg.host_prefix)
        for row in doc.active_rows()[:2]:
            a = artifacts.image_artifacts(row.vm)
            a.qcow2(directory).touch(); a.vars(directory).touch()
            exported = {}
            for image in (a.compressed(directory), a.compressed_qcow2(directory)):
                image.write_bytes((arch + row.vm + image.suffix).encode())
                exported[image.name] = artifacts.write_checksum_sidecar(image)
            provenance.write_record(provenance.vm_record_path(directory, row.vm), {
                "inputs": {"arch": arch, "mode": mode, "student": provenance.identity(row),
                           "golden_generation": "fixture-" + arch}, "exports": exported})
        with patch.object(config, "CONFIG_DIR", self.root), patch.object(images, "need_cmd"), \
             patch.object(images, "check_ssh_port_free"), patch.object(images, "verify_checksum_sidecar", wraps=artifacts.verify_checksum_sidecar) as verify:
            self.assertEqual(images.build_rollout_images(cfg), 0)
            self.assertEqual(len([c.args[0] for c in verify.call_args_list]), len(set(c.args[0] for c in verify.call_args_list)))
        return directory / f"{mode}.rollout.json"

    def stage_cfg(self, *sources):
        return replace(config.load_stage(), sources=sources, rollout_mount_point=self.root / "ssd",
                       rollout_staging_dir=self.root / "ssd" / "rollout",
                       run=config.RunConfig(rollout_include=("00",)))

    def test_missing_mount_refused_before_any_preflight_or_write(self):
        cfg = self.stage_cfg()
        # A leftover directory on the system disk is not an SSD mount.
        for exists in (False, True):
            if exists:
                cfg.rollout_mount_point.mkdir()
            for dry_run in (False, True):
                with self.subTest(exists=exists, dry_run=dry_run), \
                     patch.object(stage, "_preflight_images") as preflight, \
                     patch.object(stage, "_check_free_space") as free_space:
                    with self.assertRaisesRegex(ValueError, "SSD is not mounted"):
                        stage.stage_rollout(replace(cfg, run=replace(cfg.run, dry_run=dry_run)))
                    preflight.assert_not_called()
                    free_space.assert_not_called()
                    self.assertFalse(cfg.rollout_staging_dir.exists())

    def test_staging_must_be_inside_dedicated_mount_directory(self):
        cfg = self.stage_cfg()
        for destination in (cfg.rollout_mount_point, self.root / "elsewhere"):
            with self.subTest(destination=destination), patch.object(stage, "_is_mountpoint", return_value=True):
                with self.assertRaisesRegex(ValueError, "dedicated directory"):
                    stage.validate_staging_destination(replace(cfg, rollout_staging_dir=destination))
        with self.assertRaisesRegex(ValueError, "dedicated directory"):
            stage.validate_staging_destination(replace(cfg, rollout_mount_point=Path("/")))
        cfg.rollout_mount_point.mkdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        cfg.rollout_staging_dir.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "dedicated directory"):
            stage.validate_staging_destination(cfg)

    def test_mount_is_checked_again_after_checksum_preflight(self):
        cfg = self.stage_cfg(self.fixture())
        with patch.object(stage, "_is_mountpoint", side_effect=[True, False]) as mount, \
             patch.object(stage, "_check_free_space") as free_space:
            with self.assertRaisesRegex(ValueError, "SSD is not mounted"):
                stage.stage_rollout(cfg)
            self.assertEqual(mount.call_count, 2)
            free_space.assert_not_called()
        self.assertFalse(cfg.rollout_staging_dir.exists())

    @patch.object(stage, "_is_mountpoint", return_value=True)
    def test_selective_stage_and_rollout(self, _mounted):
        source = self.fixture()
        cfg = self.stage_cfg(source)
        self.assertEqual(stage.stage_rollout(cfg), 0)
        ssd = cfg.rollout_staging_dir
        state = ssd / "scripts/config/rollout-state.json"
        self.assertEqual((ssd / "scripts/config/rollout-sharky.csv").read_text(), CSV)
        staged = config.load_staged(state.parent)
        self.assertEqual([item["vm"] for item in staged.baked["school_targets"]], ["sharky00", "sharky01"])
        self.assertNotIn("sources", tomllib.loads((state.parent / "rollout.toml").read_text())["rollout"])
        self.assertFalse(hasattr(staged, "golden_image"))
        with patch.object(config, "REPO_ROOT", ssd), patch.object(rollout, "deploy_one") as deploy:
            self.assertEqual(rollout.rollout_images(staged), 0)
            self.assertEqual([c.kwargs["vm"] for c in deploy.call_args_list], ["sharky00"])
            deploy.reset_mock()
            full = replace(staged, run=replace(staged.run, rollout_include=("I3A",)))
            self.assertEqual(rollout.rollout_images(full), 0)
            self.assertEqual([c.kwargs["vm"] for c in deploy.call_args_list], ["sharky00", "sharky01"])
            for emergency, dry_run in ((False, False), (True, False), (False, True)):
                deploy.reset_mock()
                invalid = replace(staged, run=replace(staged.run, rollout_include=("*",),
                                  rollout_without_verification=emergency, dry_run=dry_run))
                self.assertEqual(rollout.rollout_images(invalid), 2)
                deploy.assert_not_called()
        marker = state.read_bytes()
        with self.assertRaisesRegex(ValueError, "recorded rollout attempts"):
            stage.stage_rollout(cfg)
        (ssd / "logs/rollout-targets.jsonl").unlink()
        with patch.object(stage.shutil, "disk_usage", return_value=Mock(free=0)):
            with self.assertRaisesRegex(OSError, "Insufficient SSD space"):
                stage.stage_rollout(cfg)
            self.assertEqual(state.read_bytes(), marker)
        with patch.object(stage, "_copy_verified_image", side_effect=RuntimeError("copy failed")):
            with self.assertRaisesRegex(RuntimeError, "copy failed"):
                stage.stage_rollout(cfg)
            self.assertFalse(state.exists())
        manifest = provenance.read_record(source)
        del manifest["images"]["sharky01"]
        provenance.write_record(source, manifest)
        self.assertEqual(stage.stage_rollout(cfg), 0)
        self.assertEqual({p.name for p in (ssd / "images").iterdir()},
                         {"sharky00.vmdk.zst", "sharky00.vmdk.zst.sha256"})

    @patch.object(stage, "_is_mountpoint", return_value=True)
    def test_completion_manifest_and_complete_image_set(self, _mounted):
        cfg = self.stage_cfg(self.fixture())
        stage.stage_rollout(cfg)
        ssd = cfg.rollout_staging_dir
        staged = config.load_staged(ssd / "scripts/config")
        rows = csv_model.read_rollout_csv(staged.assignments_file, host_prefix=staged.host_prefix).active_rows()
        with patch.object(config, "REPO_ROOT", ssd):
            for selected in (rows[:1], rows[:2], rows[1:2], []):
                stage.validate_staged_medium(staged, rows, selected)
            with self.assertRaisesRegex(ValueError, "not staged"):
                stage.validate_staged_medium(staged, rows, rows)
            # Duplicate or foreign VM in the committed selection is rejected.
            for names in (["sharky00", "sharky00"], ["sharky00", "bunny01"], []):
                invalid = replace(staged, baked={"school_targets": [{"vm": v} for v in names]})
                with self.assertRaises(ValueError):
                    stage.validate_staged_medium(invalid, rows, rows[:1])
            folder = ssd / "images"
            extra = folder / "sharky02.vmdk.zst"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "Incomplete or unexpected"):
                stage.validate_staged_medium(staged, rows, rows[:1])
            extra.unlink()
            target = ssd / "real-images"
            folder.rename(target); folder.symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "Expected the staged school image directory"):
                stage.validate_staged_medium(staged, rows, rows[:1])
            folder.unlink(); target.rename(folder)
            (folder / "sharky01.vmdk.zst.sha256").unlink()
            with self.assertRaisesRegex(ValueError, "Incomplete or unexpected"):
                stage.validate_staged_medium(staged, rows, rows[:1])
        (ssd / "scripts/config/rollout-state.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing provenance"):
            config.load_staged(ssd / "scripts/config")

    def test_private_profiles_follow_export_selection_across_architectures(self):
        private = ("00,macos-arm64\n", "00,linux-amd64\n", "00,windows-amd64\n")
        amd = self.fixture("classroom", "amd64", private)
        arm = self.fixture("classroom", "arm64", private)
        cfg = self.stage_cfg(amd, arm)
        with patch.object(stage, "verify_checksum_sidecar", wraps=artifacts.verify_checksum_sidecar) as verify:
            _, _, school, selected = stage._preflight_images(cfg)
        self.assertEqual([item.vm for item in school], ["bunny00", "bunny01"])
        self.assertEqual({(item.device.vm, item.arch, item.image.name) for item in selected},
                         {("bunny00", "arm64", "bunny00.vmdk.zst"), ("bunny00", "amd64", "bunny00.qcow2.zst"),
                          ("bunny00", "amd64", "bunny00.vmdk.zst")})
        self.assertEqual(verify.call_count, 4)  # two school + two additional private; no duplicate source scan
        with self.assertRaisesRegex(ValueError, "Missing matching exported private"):
            stage._preflight_images(self.stage_cfg(amd))

    @patch.object(stage, "_is_mountpoint", return_value=True)
    def test_stale_manifest_and_changed_identity_refused(self, _mounted):
        source = self.fixture()
        cfg = self.stage_cfg(source)
        manifest = provenance.read_record(source)
        manifest["images"]["sharky00"]["sharky00.vmdk.zst"] = "b" * 64
        provenance.write_record(source, manifest)
        with self.assertRaisesRegex(ValueError, "Export differs"):
            stage.stage_rollout(cfg)
        self.assertFalse(cfg.rollout_staging_dir.exists())
        # PC mapping is not part of baked VM identity.
        source = self.fixture()
        mapping = Path(provenance.read_record(source)["assignments"])
        mapping.write_text(CSV.replace("PC1", "PC9"))
        self.assertEqual(stage.stage_rollout(cfg), 0)
        mapping.write_text(CSV.replace("Alice,","Other,"))
        with self.assertRaisesRegex(ValueError, "student"):
            stage.stage_rollout(cfg)


if __name__ == "__main__":
    unittest.main()
