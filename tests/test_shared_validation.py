"""Common validation rules and the different handling at each boundary."""

from dataclasses import fields
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import artifacts, config, golden, images, rollout, stage
from repo_common import assert_git_repo_root


class SharedValidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_artifact_pair_states(self):
        first, second = self.root / "disk", self.root / "vars"
        self.assertEqual(artifacts.pair_state(first, second), "missing")
        first.touch()
        self.assertEqual(artifacts.pair_state(first, second), "partial")
        second.touch()
        self.assertEqual(artifacts.pair_state(first, second), "complete")
        first.unlink()
        self.assertEqual(artifacts.pair_state(first, second), "partial")
        first.mkdir()
        self.assertEqual(artifacts.pair_state(first, second), "partial")
        first.rmdir()
        for target in (second, self.root / "missing"):
            first.symlink_to(target)
            self.assertEqual(artifacts.pair_state(first, second), "partial")
            first.unlink()
        second.unlink()
        first.mkdir()
        self.assertEqual(artifacts.pair_state(first, second), "partial")

    def test_partial_golden_refused_but_partial_export_recoverable(self):
        image, sidecar = self.root / "image", self.root / "image.sha256"
        image.write_bytes(b"data")
        with self.assertRaisesRegex(RuntimeError, "Inconsistent"):
            golden._require_no_partial_pair(image, sidecar, label="golden")
        self.assertFalse(images._prepare_output_pair(image=image, sidecar=sidecar, label="test", dry_run=True))
        self.assertTrue(image.is_file())
        self.assertFalse(images._prepare_output_pair(image=image, sidecar=sidecar, label="test", dry_run=False))
        self.assertFalse(image.exists())
        image.write_bytes(b"data")
        artifacts.write_checksum_sidecar(image)
        self.assertTrue(images._prepare_output_pair(image=image, sidecar=sidecar, label="test", dry_run=False))
        sidecar.unlink()
        sidecar.symlink_to(self.root / "absent")
        with self.assertRaisesRegex(RuntimeError, "regular compressed output"):
            images._prepare_output_pair(image=image, sidecar=sidecar, label="test", dry_run=False)
        self.assertTrue(image.is_file())
        self.assertTrue(sidecar.is_symlink())

    def test_staged_copy_matches_preflight_digest(self):
        source = self.root / "bunny01.vmdk.zst"
        sidecar = source.with_suffix(".zst.sha256")
        destination = self.root / "ssd"
        destination.mkdir()
        source.write_bytes(b"original")
        digest = artifacts.write_checksum_sidecar(source)
        staged = stage._copy_verified_image(source, sidecar, destination, digest)
        self.assertEqual(artifacts.verify_checksum_sidecar(*staged), digest)
        # A new valid source pair must not silently change the preflight selection.
        source.write_bytes(b"changed")
        artifacts.write_checksum_sidecar(source)
        with self.assertRaisesRegex(RuntimeError, "Staging verification mismatch"):
            stage._copy_verified_image(source, sidecar, destination, digest)
        source.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            stage._copy_verified_image(source, sidecar, destination, digest)

    def test_digest_output_parser(self):
        digest = "AB" * 32
        self.assertEqual(rollout._hash_from_output("SHA256:\n" + digest + "\nOK"), digest.lower())
        self.assertEqual(rollout._hash_from_output(" ".join([digest[i:i+2] for i in range(0, 64, 2)])), digest.lower())
        for invalid in ("[" + digest + "]", digest[:-1], digest + "0", "?" * 64):
            self.assertIsNone(rollout._hash_from_output(invalid))
            self.assertFalse(artifacts.is_sha256(invalid))

    def test_run_defaults_and_strict_types(self):
        defaults = config.RunConfig()
        headings = {name: (config.CONFIG_DIR / name).read_text().split("[run]")[0] + "[run]\n"
                    for name in ("golden.toml", "vms.toml", "rollout.toml")}
        for name, heading in headings.items():
            (self.root / name).write_text(heading)
        fixture = self.root / "vms.toml"
        self.assertEqual(config.load_vms(fixture.parent).run, defaults)
        self.assertEqual(defaults.non_default_items(), [])
        fixture.write_text(headings["vms.toml"] + 'vms_include = [" I3A "]\ndry_run = true\n')
        self.assertEqual(config.load_vms(fixture.parent).run.non_default_items(),
                         [("vms_include", ("I3A",)), ("dry_run", True)])
        for field in fields(defaults):
            name = "rollout.toml" if field.name.startswith("rollout_") or field.name in (
                "redeploy_even_if_current", "extra_diagnostics") else "vms.toml"
            invalid = '"true"' if isinstance(field.default, bool) else '[" "]'
            (self.root / name).write_text(headings[name] + f"{field.name} = {invalid}\n")
            with self.subTest(field=field.name), self.assertRaisesRegex(ValueError, field.name):
                (config.load_stage if name == "rollout.toml" else config.load_vms)(fixture.parent)
            (self.root / name).write_text(headings[name])
        fixture.write_text(headings["vms.toml"] + "unknown = true\n")
        with self.assertRaisesRegex(ValueError, "unknown key"):
            config.load_vms(fixture.parent)

    def test_phase_config_files_are_independent(self):
        for name, load in (("golden.toml", config.load_golden), ("vms.toml", config.load_vms),
                           ("rollout.toml", config.load_stage)):
            with self.subTest(name=name):
                (self.root / name).write_bytes((config.CONFIG_DIR / name).read_bytes())
                cfg = load(self.root)
                (self.root / name).unlink()
                self.assertIsNotNone(cfg)
        # Golden and VM configs do not expose upper-stage settings.
        self.assertFalse(hasattr(config.load_golden(), "mode"))
        self.assertFalse(hasattr(config.load_vms(), "rollout_staging_dir"))

    def test_explicit_ssd_mount_and_relative_staging_path(self):
        source = (config.CONFIG_DIR / "rollout.toml").read_text()
        path = self.root / "rollout.toml"
        path.write_text(source)
        cfg = config.load_stage(self.root)
        self.assertEqual(cfg.rollout_staging_dir, cfg.rollout_mount_point / "rollout_Bunny_26.11")
        path.write_text(source.replace('staging_dir = "rollout_Bunny_26.11"',
                                       f'staging_dir = "{cfg.rollout_staging_dir}"'))
        self.assertEqual(config.load_stage(self.root).rollout_staging_dir, cfg.rollout_staging_dir)
        path.write_text("\n".join(line for line in source.splitlines() if not line.startswith("mount_point")))
        with self.assertRaisesRegex(ValueError, "mount_point"):
            config.load_stage(self.root)

    def test_new_compressed_output_scans_once(self):
        source, building, final = self.root / "source", self.root / "temp", self.root / "disk.zst"
        source.write_bytes(b"synthetic disk")
        def compress(args, **kw):
            building.write_bytes(b"compressed")
        with patch.object(images.subprocess, "run", side_effect=compress), \
             patch.object(artifacts, "sha256_file", wraps=artifacts.sha256_file) as digest:
            sha = images._publish_zstd(source=source, building=building, final=final, label="test")
            self.assertEqual(digest.call_count, 1)
        self.assertEqual(artifacts.verify_checksum_sidecar(final, Path(str(final) + ".sha256")), sha)

    def test_git_root_requires_independent_checkout(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        child = self.root / "subdir"
        child.mkdir()
        assert_git_repo_root(self.root)
        with self.assertRaisesRegex(ValueError, "Not the root"):
            assert_git_repo_root(child)

    def test_qemu_uefi_vars_for_both_architectures(self):
        # Fake only the external executables/firmware, run the real Bash runner.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        ovmf = self.root / "FV"
        ovmf.mkdir()
        arm = self.root / "share/qemu"
        arm.mkdir(parents=True)
        for directory, code, variables in (
            (ovmf, "OVMF_CODE.fd", "OVMF_VARS.fd"),
            (arm, "edk2-aarch64-code.fd", "edk2-arm-vars.fd"),
        ):
            (directory / code).write_bytes(b"firmware")
            (directory / variables).write_bytes(b"template")
        for name, body in (
            ("nix", 'printf "%s" "$MOCK_NIX_ROOT"'),
            ("qemu-system-x86_64", 'exit 99'),
            ("qemu-system-aarch64", 'exit 99'),
        ):
            binary = bin_dir / name
            binary.write_text("#!/bin/sh\n" + body + "\n")
            binary.chmod(0o755)
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   MOCK_NIX_ROOT=str(self.root), VARS_FD="")
        for arch, suffix in (("amd64", "OVMF_VARS"), ("arm64", "AARCH64_VARS")):
            with self.subTest(arch=arch):
                disk = self.root / f"{arch}.qcow2"
                disk.touch()
                default_vars = disk.with_suffix(f".{suffix}.fd")
                def run(*options):
                    return subprocess.run(
                        ["bash", str(ROOT / "scripts/run-qemu.sh"), "--arch", arch,
                         "--headless", "--dry-run", *options, str(disk)],
                        env=env, text=True, capture_output=True, check=True,
                    ).stdout
                self.assertIn("snapshot=on", run("--snapshot"))
                self.assertFalse(default_vars.exists())
                self.assertIn(f"file={default_vars}", run())
                self.assertEqual(default_vars.read_bytes(), b"template")
                default_vars.write_bytes(b"persisted")
                run()
                self.assertEqual(default_vars.read_bytes(), b"persisted")
                custom = self.root / f"{arch}-custom.fd"
                self.assertIn(f"file={custom}", run("--vars", str(custom)))
                self.assertEqual(custom.read_bytes(), b"template")
