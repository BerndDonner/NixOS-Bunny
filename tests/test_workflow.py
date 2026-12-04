"""Configuration, assignment and Forgejo regression tests with synthetic data."""

from dataclasses import replace
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import artifacts, config, csv_model, nixgen, private_devices, reset, runtime

spec = importlib.util.spec_from_file_location("exam", ROOT / "scripts/forgejo-exam.py")
exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exam)

HEADER = ",".join(csv_model.CANONICAL_FIELDS) + "\n"
ROWS = (
    "PC1,01,I3A,alice,Alice,alice@example.invalid\n"
    "PC2,02,E3A,bob,Bob,bob@example.invalid\n"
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
        base = config.load_config()
        self.cfg = replace(base, classroom_assignments=classroom,
                           lockdown_assignments=lockdown, classroom_prefix="bunny",
                           lockdown_prefix="sharky", lockdown_source="repos/SA1_{course}",
                           forgejo_exam_owner="teacher",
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

    def test_generate_both_modes_and_prefix_change(self):
        with patch.object(config, "REPO_ROOT", self.root):
            nixgen.generate_hosts(self.cfg)
            classroom = self.cfg.generated_hosts_dir / "classroom/bunny01.nix"
            self.assertTrue(classroom.exists())
            self.assertTrue((self.cfg.generated_hosts_dir / "lockdown/sharky01.nix").exists())
            renamed = replace(self.cfg, lockdown_prefix="harpy")
            nixgen.generate_hosts(renamed)
            self.assertTrue(classroom.exists())
            self.assertFalse((self.cfg.generated_hosts_dir / "lockdown/sharky01.nix").exists())
            self.assertTrue((self.cfg.generated_hosts_dir / "lockdown/harpy01.nix").exists())

    def test_identity_conflict_does_not_modify_hosts(self):
        with patch.object(config, "REPO_ROOT", self.root):
            nixgen.generate_hosts(self.cfg)
            before = {p: p.read_bytes() for p in self.cfg.generated_hosts_dir.rglob("*.nix")}
            self.cfg.lockdown_assignments.write_text(HEADER + ROWS.replace("Alice", "Other"))
            with self.assertRaisesRegex(ValueError, "Identity mismatch"):
                nixgen.generate_hosts(self.cfg)
            self.assertEqual(before, {p: p.read_bytes() for p in self.cfg.generated_hosts_dir.rglob("*.nix")})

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

    def test_forgejo_failure_does_not_stop_later_students(self):
        client = Mock()
        client.get_repo.side_effect = [exam.ForgejoError(503, "test failure"),
                                      {"private": True, "permissions": {"admin": True}}]
        client.is_collaborator.return_value = False
        with patch.object(exam, "load_config", return_value=self.cfg), \
             patch.object(exam, "_checked_client", return_value=client):
            self.assertEqual(exam.run_action(action="grant", dry_run=False, interactive=False), 1)
        client.add_collaborator.assert_called_once_with(self.cfg.forgejo_exam_owner, "SA1_E3A_bob", "bob")

    def test_forgejo_missing_repos_are_skipped(self):
        client = Mock()
        client.get_repo.return_value = None
        with patch.object(exam, "load_config", return_value=self.cfg), \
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
