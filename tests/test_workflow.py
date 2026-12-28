"""Configuration, assignment and Forgejo regression tests with synthetic data."""

from dataclasses import replace
from contextlib import redirect_stdout
from io import StringIO
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import artifacts, cli, config, csv_model, private_devices, provenance, reset, runtime, stage, windows_acl

spec = importlib.util.spec_from_file_location("exam", ROOT / "scripts/forgejo-exam.py")
exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exam)

HEADER = ",".join(csv_model.CANONICAL_FIELDS) + "\n"
ROWS = (
    "PC1,01,I3A,alice,Alice,alice@example.invalid,Alice.Windows\n"
    "PC2,02,E3A,bob,Bob,bob@example.invalid,Bob.Windows\n"
)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        classroom = self.root / "classroom.csv"
        lockdown = self.root / "exam.csv"
        classroom.write_text(HEADER + ROWS)
        lockdown.write_text(HEADER + ROWS.replace("PC1", "EXAM1"))
        (self.root / "private-devices.csv").write_text("id,profile\n02,macos-arm64\n")
        base = config.load_vms()
        self.cfg = replace(base, classroom_assignments=classroom,
                           lockdown_assignments=lockdown, classroom_prefix="bunny",
                           lockdown_prefix="sharky",
                           forgejo_exam_owner="teacher",
                           repositories={**base.repositories, **{
                               name: config.Repository(name, self.root / name, "git",
                                   f"https://{base.forgejo_host}/teacher/{name}_{{student}}.git", "source-branch")
                               for name in ("SA1_I3A", "SA1_E3A")}},
                           deployment={**base.deployment, "lockdown": {
                               "shared": ("MCT-Lernpfad",), "I3A": ("SA1_I3A",), "E3A": ("SA1_E3A",)}},
                           run=replace(base.run, vms_include=("*",), vms_exclude=(), dry_run=False))

    def test_strict_csv_and_disabled_rows(self):
        path = self.cfg.lockdown_assignments
        original = HEADER + ROWS.replace("PC2", "#PC2")
        path.write_text(original)
        doc = csv_model.read_rollout_csv(path, host_prefix="sharky")
        self.assertEqual([r.vm for r in doc.active_rows()], ["sharky01"])
        self.assertEqual([r.id for r in doc.all_vm_rows()], ["01", "02"])
        self.assertEqual(path.read_text(), original)
        for invalid in (ROWS, HEADER.replace(",id,", ",vm,") + ROWS,
                        HEADER + ROWS.replace(",01,", ",1,"),
                        HEADER + ROWS.rstrip() + ",extra\n", ""):
            with self.subTest(invalid=invalid):
                path.write_text(invalid)
                with self.assertRaises(ValueError):
                    csv_model.read_rollout_csv(path, host_prefix="sharky")

    def test_duplicate_ids(self):
        path = self.cfg.lockdown_assignments
        path.write_text(HEADER + ROWS + ROWS)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            csv_model.read_rollout_csv(path, host_prefix="sharky").active_rows()

    def test_identity_validation_and_prefix_change(self):
        classroom, lockdown = csv_model.validate_identities(self.cfg)
        self.assertEqual(classroom.active_rows()[0].vm, "bunny01")
        self.assertEqual(lockdown.active_rows()[0].vm, "sharky01")
        _, renamed = csv_model.validate_identities(replace(self.cfg, lockdown_prefix="harpy"))
        self.assertEqual(renamed.active_rows()[0].vm, "harpy01")

    def test_identity_conflict(self):
        self.cfg.lockdown_assignments.write_text(HEADER + ROWS.replace("Alice", "Other"))
        with self.assertRaisesRegex(ValueError, "Identity mismatch"):
            csv_model.validate_identities(self.cfg)

    def test_windows_mapping_validation_optional_for_builds(self):
        rows = csv_model.read_rollout_csv(self.cfg.lockdown_assignments, host_prefix="sharky").active_rows()
        opts = dict(domain="GBS", root=r"C:\MCT_VMS", command="test")
        self.assertEqual(windows_acl.validate_windows_rows(rows, required=True, **opts), [])
        rows[0].raw["windows_user"] = ""
        self.assertEqual(len(windows_acl.validate_windows_rows(rows, required=False, **opts)), 1)
        with self.assertRaisesRegex(ValueError, "missing required field"):
            windows_acl.validate_windows_rows(rows, required=True, **opts)
        for field, value in (("pcname", "PC/1"), ("windows_user", r"GBS\Alice")):
            with self.subTest(field=field):
                original = rows[0].raw[field]
                rows[0].raw[field] = value
                with self.assertRaisesRegex(ValueError, "sharky01"):
                    windows_acl.validate_windows_rows(rows, required=False, **opts)
                rows[0].raw[field] = original
        with self.assertRaisesRegex(ValueError, "domain"):
            windows_acl.validate_windows_rows([], required=False, **dict(opts, domain="GBS/invalid"))

    def _check_config_output(self, cfg, rollout_cfg):
        output = StringIO()
        with patch.object(cli, "verify_provisioning_key_pair"), \
             patch.object(cli, "load_stage", return_value=rollout_cfg), redirect_stdout(output):
            self.assertEqual(cli._config_check(cfg), 0)
        return output.getvalue()

    def test_check_config_reports_effective_selections(self):
        cfg = replace(self.cfg, mode="lockdown", golden_refs=("arm64/golden-test",),
                      vm_images_root=self.root / "vms", run=replace(self.cfg.run, vms_include=("01",)))
        # Export is from a different mode, prefix and assignment file.
        export = self.root / "amd64" / "golden-old" / "classroom.rollout.json"
        export.parent.mkdir(parents=True)
        assignment = self.root / "old-assignment.csv"
        assignment.write_text(HEADER + ROWS)
        provenance.write_record(export, {"arch": "amd64", "mode": "classroom",
            "host_prefix": "rabbit", "assignments": str(assignment), "images": {"rabbit02": {}}})
        rollout_cfg = replace(config.load_stage(), sources=(export,),
                              rollout_mount_point=self.root / "ssd", rollout_staging_dir=self.root / "ssd" / "rollout",
                              run=replace(config.RunConfig(), rollout_include=("02",)))
        with patch.object(stage, "verify_checksum_sidecar", side_effect=AssertionError("image rehash")):
            output = self._check_config_output(cfg, rollout_cfg)
            self.assertRegex(output, r"Build selection: 1 VM\(s\) \(sharky01\)")
            self.assertRegex(output, r"SSD export selection\s*: 1 VM\(s\) \(rabbit02\)")
            self.assertRegex(output, r"Rollout selection\s*: 1 VM\(s\) \(rabbit02\)")
            self.assertIn("SSD is not mounted", output)
            self.assertIn("SSD source manifests", output)
            for include, expected in (("*", "invalid; requested VMs not exported: rabbit01"),
                                      ("01", "invalid; requested VMs not exported: rabbit01"),
                                      ("none", "0 VM(s) (none)")):
                with self.subTest(include=include):
                    output = self._check_config_output(cfg, replace(rollout_cfg, run=replace(
                        rollout_cfg.run, rollout_include=(include,))))
                    self.assertIn(expected, output)
            filtered = replace(rollout_cfg, run=replace(rollout_cfg.run,
                               rollout_include=("*",), rollout_exclude=("rabbit01",)))
            self.assertIn("Rollout selection       : 1 VM(s) (rabbit02)", self._check_config_output(cfg, filtered))
            # If no export exists, do not manufacture a selection from the live VM config.
            export.unlink()
            output = self._check_config_output(cfg, rollout_cfg)
            self.assertIn("Rollout selection       : unavailable (Missing export manifest", output)
            self.assertNotIn("SSD export selection", output)

    def test_check_config_reuses_assignment_snapshot_for_same_export(self):
        cfg = replace(self.cfg, mode="lockdown", golden_refs=("amd64/golden-test",))
        export = self.root / "amd64" / "golden-test" / "lockdown.rollout.json"
        export.parent.mkdir(parents=True)
        provenance.write_record(export, {"arch": "amd64", "mode": "lockdown",
            "host_prefix": cfg.lockdown_prefix, "assignments": str(cfg.lockdown_assignments),
            "images": {"sharky01": {}}})
        rollout_cfg = replace(config.load_stage(), sources=(export,),
                              run=config.RunConfig(rollout_include=("01",)))
        with patch.object(stage, "read_rollout_csv", side_effect=AssertionError("CSV re-read")):
            self.assertIn("Rollout selection       : 1 VM(s) (sharky01)", self._check_config_output(cfg, rollout_cfg))

    def test_rollout_image_path_is_derived_not_configured(self):
        self.assertFalse(hasattr(config.load_vms(), "rollout_prepared_images_dir"))
        text = (config.CONFIG_DIR / "rollout.toml").read_text()
        for name in ("golden.toml", "vms.toml"):
            (self.root / name).write_bytes((config.CONFIG_DIR / name).read_bytes())
        old_config = self.root / "rollout.toml"
        old_config.write_text(text.replace("[rollout]", '[rollout]\nprepared_images_dir = "images"'))
        with self.assertRaisesRegex(ValueError, r"unknown key\(s\) in \[rollout\]: prepared_images_dir"):
            config.load_stage(old_config.parent)

    def test_arm_selection_reuses_validated_classroom_snapshot(self):
        cfg = replace(self.cfg, mode="classroom", arch="arm64")
        classroom, _ = csv_model.validate_identities(cfg)
        with patch.object(config, "CONFIG_DIR", self.root), \
             patch.object(private_devices, "read_rollout_csv", side_effect=AssertionError("re-read")):
            devices = private_devices.validate_private_devices(cfg, classroom)
            self.assertEqual([r.vm for r in private_devices.active_build_rows(cfg, classroom)], ["bunny02"])
            with patch.object(private_devices, "validate_private_devices", side_effect=AssertionError("re-read")):
                self.assertEqual([r.vm for r in private_devices.active_build_rows(cfg, classroom, devices=devices)],
                                 ["bunny02"])

    def test_selection_and_reset_isolation(self):
        with patch.object(config, "CONFIG_DIR", self.root):
            for mode, arch, wanted in (("classroom", "amd64", ["bunny01", "bunny02"]),
                                       ("classroom", "arm64", ["bunny02"]),
                                       ("lockdown", "arm64", ["sharky01", "sharky02"])):
                cfg = replace(self.cfg, mode=mode, arch=arch)
                self.assertEqual([r.vm for r in private_devices.active_build_rows(cfg)], wanted)
        cfg = replace(self.cfg, mode="lockdown", arch="amd64", vm_images_root=self.root,
                      run=replace(self.cfg.run, vms_include=("01",), vms_exclude=(), dry_run=False))
        cfg.vm_artifacts_dir.mkdir(parents=True)
        for vm in ("sharky01", "sharky02", "bunny01"):
            artifacts.image_artifacts(vm).qcow2(cfg.vm_artifacts_dir).touch()
        reset.reset_vms(cfg)
        self.assertFalse(artifacts.image_artifacts("sharky01").qcow2(cfg.vm_artifacts_dir).exists())
        for vm in ("sharky02", "bunny01"):
            self.assertTrue(artifacts.image_artifacts(vm).qcow2(cfg.vm_artifacts_dir).exists())

    def test_forgejo_main_and_command_help_list_shared_options(self):
        for command in (None, "create-repos", "grant", "revoke"):
            with self.subTest(command=command):
                output = StringIO()
                argv = ([command] if command else []) + ["--help"]
                with redirect_stdout(output), self.assertRaises(SystemExit) as exc:
                    exam.build_parser().parse_args(argv)
                self.assertEqual(exc.exception.code, 0)
                self.assertIn("-i, --interactive", output.getvalue())
                self.assertIn("--dry-run", output.getvalue())

    def test_forgejo_shared_options_still_parse_after_each_command(self):
        for command in ("create-repos", "grant", "revoke"):
            for flag in ("-i", "--interactive"):
                with self.subTest(command=command, flag=flag):
                    args = exam.build_parser().parse_args([command, flag, "--dry-run"])
                    self.assertEqual(args.command, command)
                    self.assertTrue(args.interactive)
                    self.assertTrue(args.dry_run)

    def test_forgejo_creates_empty_placeholders_without_local_sources(self):
        cfg = self.cfg
        # Exercise the real create_repo method with a mocked HTTP request.
        real_client = exam.ForgejoClient("https://example.invalid", "test-token")
        with patch.object(config, "REPO_ROOT", self.root), \
             patch.object(real_client, "get_repo", return_value=None), \
             patch.object(real_client, "_request", return_value=(201, {})) as request, \
             patch.object(real_client, "add_collaborator") as grant, \
             patch.object(exam, "load_vms", return_value=cfg), \
             patch.object(exam, "_checked_client", return_value=real_client):
            self.assertFalse(cfg.exam_source("I3A").exists())
            self.assertFalse(cfg.exam_source("E3A").exists())
            self.assertEqual(exam.run_action(action="create-repos", dry_run=False, interactive=False), 0)
            self.assertEqual(request.call_args_list, [
                call("POST", "/api/v1/user/repos", {
                    "name": name, "description": f"{source} - Prüfungsrepo für {full_name} ({login})",
                    "private": True, "auto_init": False, "has_issues": False,
                    "has_projects": False, "has_wiki": False,
                }) for source, login, full_name, name in (
                    ("SA1_I3A", "alice", "Alice", "SA1_I3A_alice"),
                    ("SA1_E3A", "bob", "Bob", "SA1_E3A_bob"),
                )
            ])
            grant.assert_not_called()
            self.assertEqual(cfg.exam_origin("I3A", "alice"),
                             f"https://{cfg.forgejo_host}/teacher/SA1_I3A_alice.git")
            self.assertEqual(cfg.exam_origin("E3A", "bob"),
                             f"https://{cfg.forgejo_host}/teacher/SA1_E3A_bob.git")
            self.assertFalse((self.root / "repos").exists())

    def test_joint_exam_uses_one_source_and_distinct_student_targets(self):
        name = "SA1_E3A-SA1N_I3A"
        repo = config.Repository(name, self.root / name, "git",
            f"https://{self.cfg.forgejo_host}/teacher/{name}_{{student}}.git", "source-branch")
        cfg = replace(self.cfg, repositories={**self.cfg.repositories, name: repo},
            deployment={**self.cfg.deployment, "lockdown": {
                "shared": ("MCT-Lernpfad",), "I3A": (name,), "E3A": (name,)}},
            run=replace(self.cfg.run, vms_include=("I3A",)))
        self.assertEqual(cfg.exam_source("I3A"), cfg.exam_source("E3A"))
        output = StringIO()
        with patch.object(exam, "load_vms", return_value=cfg), redirect_stdout(output):
            self.assertEqual(exam.run_action(action="grant", dry_run=True, interactive=False), 0)
        self.assertIn(f"{name}_alice", output.getvalue())
        self.assertIn(f"{name}_bob", output.getvalue())
        self.assertFalse(repo.path.exists())

    def test_forgejo_existing_repositories_are_left_unchanged(self):
        client = Mock()
        client.get_repo.return_value = {"private": True, "permissions": {"admin": True}}
        with patch.object(exam, "load_vms", return_value=self.cfg), \
             patch.object(exam, "_checked_client", return_value=client):
            self.assertEqual(exam.run_action(action="create-repos", dry_run=False, interactive=False), 0)
        client.create_repo.assert_not_called()
        client.is_collaborator.assert_not_called()
        client.add_collaborator.assert_not_called()
        client.remove_collaborator.assert_not_called()

    def test_forgejo_failure_does_not_stop_later_students(self):
        client = Mock()
        client.get_repo.side_effect = [exam.ForgejoError(503, "test failure"),
                                      {"private": True, "permissions": {"admin": True}}]
        client.is_collaborator.return_value = False
        with patch.object(exam, "load_vms", return_value=self.cfg), \
             patch.object(exam, "_checked_client", return_value=client):
            self.assertEqual(exam.run_action(action="grant", dry_run=False, interactive=False), 1)
        client.add_collaborator.assert_called_once_with(self.cfg.forgejo_exam_owner, "SA1_E3A_bob", "bob")

    def test_forgejo_missing_repos_are_skipped(self):
        client = Mock()
        client.get_repo.return_value = None
        with patch.object(exam, "load_vms", return_value=self.cfg), \
             patch.object(exam, "_checked_client", return_value=client):
            self.assertEqual(exam.run_action(action="grant", dry_run=False, interactive=False), 0)
        client.add_collaborator.assert_not_called()
        client.is_collaborator.assert_not_called()

    def test_shared_image_copy_restores_owner_write(self):
        source = self.root / "source"
        source.write_bytes(b"image contents")
        source.chmod(0o444)
        for copy in (runtime.copy_qcow2, runtime.copy_plain):
            dest = self.root / copy.__name__
            copy(source, dest)
            self.assertEqual(dest.read_bytes(), source.read_bytes())
            self.assertTrue(dest.stat().st_mode & 0o200)
        self.assertFalse(source.stat().st_mode & 0o200)

    def firewall_script(self):
        # Nix interpolation is limited to these two constructs in the shell.
        source = (ROOT / "profiles/lockdown.nix").read_text()
        script = source.split("    script = ''\n", 1)[1].rsplit("    '';", 1)[0]
        script = "\n".join(line[6:] for line in script.splitlines())
        script = script.replace("${lib.escapeShellArg forgejoHost}", "forgejo.example.invalid")
        return script.replace("''${", "${")

    def test_firewall_script_syntax_and_atomic_update(self):
        script = self.firewall_script()
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        self.assertIn('nft -f - <<NFT_EOF\nflush ruleset\ntable inet mct_exam', script)
        self.assertNotIn("nft flush ruleset", script)
        self.assertIn('AI_HOST="ai.donner-lab.org"', script)
        self.assertIn('AI_PORT="11434"', script)
        self.assertIn('FORGEJO_PORT="443"', script)


    def test_firewall_generated_endpoint_rules(self):
        resolv = self.root / "resolv.conf"
        resolv.write_text("nameserver 192.0.2.53\n")
        script = self.firewall_script().replace("/etc/resolv.conf", str(resolv))
        bindir = self.root / "bin"
        bindir.mkdir()
        capture = self.root / "nft-rules"
        commands = {
            "nft": '#!/bin/sh\n[ "$*" = "-f -" ] || exit 1\ncat >> "$CAPTURE"\n',
            "sleep": "#!/bin/sh\nexit 0\n",
            "getent": '''#!/bin/sh
[ "$#" -eq 3 ] && [ "$1" = --no-addrconfig ] && [ "$2" = ahosts ] || exit 2
case "$3" in
  ai.donner-lab.org)
    [ "$AI" = yes ] || exit 2
    if [ "$MAPPED_ONLY" = yes ]; then
      echo "::ffff:192.0.2.10 STREAM"
      exit 0
    fi
    printf '%s\n' "192.0.2.10 STREAM" "192.0.2.10 DGRAM" \
      "::ffff:192.0.2.10 STREAM"
    ;;
  forgejo.example.invalid)
    [ "$FORGEJO" = yes ] || exit 2
    # No plain IPv4 result; also exercise mapped-only answers for both hosts.
    if [ "$MAPPED_ONLY" = yes ]; then
      echo "::ffff:192.0.2.20 STREAM"
      exit 0
    fi
    printf '%s\n' "::ffff:192.0.2.20 STREAM" "2001:db8::20 STREAM" \
      "::ffff:192.0.2.20 RAW" "2001:db8::20 DGRAM"
    ;;
  *) exit 2 ;;
esac
''',
        }
        for name, body in commands.items():
            path = bindir / name
            path.write_text(body)
            path.chmod(0o755)
        ai_rules = ["ip daddr 192.0.2.10 tcp dport 11434 accept"]
        forgejo_rules = ["ip daddr 192.0.2.20 tcp dport 443 accept",
                         "ip6 daddr 2001:db8::20 tcp dport 443 accept"]
        for ai, forgejo, mapped_only in ((True, True, False), (True, False, False),
                                         (False, True, False), (False, False, False),
                                         (True, True, True)):
            with self.subTest(ai=ai, forgejo=forgejo, mapped_only=mapped_only):
                capture.write_text("")
                env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", CAPTURE=str(capture),
                           AI="yes" if ai else "no", FORGEJO="yes" if forgejo else "no",
                           MAPPED_ONLY="yes" if mapped_only else "no")
                result = subprocess.run(["bash", "-s"], input=script, env=env,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                empty, base, final = capture.read_text().split("flush ruleset\n")
                self.assertEqual(empty, "")
                for rules in (base, final):
                    self.assertIn("policy drop;", rules)
                    self.assertIn("ip daddr 192.0.2.53 udp dport 53 accept", rules)
                def endpoints(rules):
                    return [line.strip() for line in rules.splitlines()
                            if "tcp dport 11434" in line or "tcp dport 443" in line]
                self.assertEqual(endpoints(base), [])
                expected_forgejo = forgejo_rules[:1] if mapped_only else forgejo_rules
                self.assertEqual(endpoints(final),
                                 (ai_rules if ai else []) + (expected_forgejo if forgejo else []))


if __name__ == "__main__":
    unittest.main()
