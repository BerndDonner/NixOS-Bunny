"""Local Git and password regression tests; run with python -m unittest discover -s tests."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mct_vm import vm_build


class ProvisioningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "guest"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home),
                        GIT_CONFIG_GLOBAL=str(self.home / ".gitconfig"), GIT_CONFIG_NOSYSTEM="1")
        for key, value in (("user.name", "Test Student"), ("user.email", "test@example.invalid")):
            self.git("config", "--global", key, value)
        self.source = self.root / "source"
        self.git("init", "-b", "master", self.source)
        (self.source / "README.md").write_text("base\n")
        self.commit("base")
        self.git("config", "--global", "include.path", str(self.home / ".config/mct/identity.gitconfig"))
        self.remote = self.root / "remote.git"
        self.git("init", "--bare", self.remote)

    def git(self, *args):
        result = subprocess.run(["git", *map(str, args)], env=self.env,
                                capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def commit(self, message):
        self.git("-C", self.source, "add", ".")
        self.git("-C", self.source, "commit", "-m", message)

    def setup_script(self):
        (self.source / "_config").mkdir()
        (self.source / "_config/setup.sh").write_text('if [[ "$1" == --student ]]; then git config --local mct.student "$2"; fi\nprintf "%s\\n" "$(git branch --show-current)" > "$HOME/setup-ran"\n')
        self.commit("setup")

    def provision(self, mode, branch, *, success=True, shared=()):
        bundle = self.root / "repo.bundle"
        self.git("-C", self.source, "bundle", "create", bundle, "--all")
        name = "MCT_I3A" if mode == "classroom" else "SA1_I3A"
        workspace = {"folders": [{"path": path} for path in (name, *shared)]}
        # Build fixtures need an author, but the provisioned guest must get
        # its author exclusively from the runtime include.
        for key in ("user.name", "user.email"):
            subprocess.run(["git", "config", "--global", "--unset-all", key], env=self.env, check=False)
        result = subprocess.run(
            ["bash", "-s", "--", mode, name, branch, "I3A", "student", "Test Student",
             "test@example.invalid", str(bundle), str(self.remote), json.dumps(workspace)],
            input=vm_build._provision_repo_script(), env=self.env, capture_output=True, text=True,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(bundle.exists())
            self.assertEqual(self.git("config", "--global", "--includes", "--get", "user.name"), "Test Student")
            self.assertEqual(self.git("config", "--global", "--includes", "--get", "user.email"), "test@example.invalid")
            self.assertEqual((self.home / ".config/mct/identity.gitconfig").stat().st_mode & 0o777, 0o600)
            if mode == "classroom":
                self.assertEqual(self.git("-C", self.home / name, "config", "--local", "--get", "mct.student"), "student")
            self.assertEqual(json.loads((self.home / "MCT.code-workspace").read_text()),
                             workspace)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.home / name

    def test_configuration_sync_pins_revision_and_preserves_tracking_branch(self):
        self.git("-C", self.source, "push", self.remote, "master")
        checkout = self.home / "NixOS-Bunny"
        self.git("clone", "--branch", "master", self.remote, checkout)
        initial = self.git("-C", checkout, "rev-parse", "HEAD")
        (self.source / "README.md").write_text("update\n")
        self.commit("update")
        pinned = self.git("-C", self.source, "rev-parse", "HEAD")
        (self.source / "README.md").write_text("later\n")
        self.commit("later")
        latest = self.git("-C", self.source, "rev-parse", "HEAD")
        self.git("-C", self.source, "push", self.remote, "master")

        def sync(revision):
            return subprocess.run(
                ["bash", "-s", "--", revision], input=vm_build._sync_configuration_script(),
                env=self.env, capture_output=True, text=True,
            )

        # A newer remote HEAD must not change the pinned build revision.
        for revision in (initial, pinned, pinned):
            with self.subTest(revision=revision):
                result = sync(revision)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.git("-C", checkout, "rev-parse", "HEAD"), revision)
                self.assertEqual(self.git("-C", checkout, "branch", "--show-current"), "master")
                self.assertEqual(self.git("-C", checkout, "rev-parse", "--abbrev-ref", "@{upstream}"),
                                 "origin/master")
        self.assertNotEqual(sync(initial).returncode, 0)
        self.git("-C", checkout, "pull", "--ff-only")
        self.assertEqual(self.git("-C", checkout, "rev-parse", "HEAD"), latest)
        (checkout / "README.md").write_text("local edits\n")
        self.assertNotEqual(sync(latest).returncode, 0)

    def test_exam_branches_tags_and_plain_push(self):
        self.git("-C", self.source, "switch", "-c", "extra")
        (self.source / "extra.txt").write_text("other branch\n")
        self.commit("extra")
        self.git("-C", self.source, "tag", "exam-tag")
        self.git("-C", self.source, "switch", "master")
        checkout = self.provision("lockdown", "master")
        for ref in ("refs/heads/master", "refs/heads/extra", "refs/tags/exam-tag"):
            self.assertEqual(self.git("-C", self.source, "rev-parse", ref),
                             self.git("-C", checkout, "rev-parse", ref))
        for branch in ("master", "extra"):
            self.git("-C", checkout, "switch", branch)
            self.git("-C", checkout, "push")
            self.assertEqual(self.git("-C", checkout, "rev-parse", "HEAD"),
                             self.git("-C", self.remote, "rev-parse", branch))
        self.assertEqual(self.git("-C", checkout, "remote"), "origin")
        self.assertFalse((self.home / "setup-ran").exists())

    def test_optional_exam_setup_runs_on_selected_branch(self):
        self.setup_script()
        self.git("-C", self.source, "branch", "task")
        self.provision("lockdown", "task")
        self.assertEqual((self.home / "setup-ran").read_text().strip(), "task")

    def test_classroom_existing_student_branch(self):
        self.setup_script()
        self.git("-C", self.source, "switch", "-c", "student")
        (self.source / "student").mkdir()
        (self.source / "student/work.txt").write_text("prior work\n")
        self.commit("student work")
        self.git("-C", self.source, "switch", "master")
        checkout = self.provision("classroom", "student")
        self.assertEqual(self.git("-C", self.source, "rev-parse", "refs/heads/student"),
                         self.git("-C", checkout, "rev-parse", "HEAD"))

    def test_classroom_tracking_only_student_branch(self):
        self.setup_script()
        self.git("-C", self.source, "switch", "-c", "student")
        (self.source / "student").mkdir()
        (self.source / "student/work.txt").write_text("prior work\n")
        self.commit("student work")
        commit = self.git("-C", self.source, "rev-parse", "HEAD")
        self.git("-C", self.source, "update-ref", "refs/remotes/origin/student", commit)
        self.git("-C", self.source, "switch", "master")
        self.git("-C", self.source, "branch", "-D", "student")
        checkout = self.provision("classroom", "student")
        self.assertEqual(commit, self.git("-C", checkout, "rev-parse", "HEAD"))

    def test_classroom_new_student_branch(self):
        self.setup_script()
        checkout = self.provision("classroom", "student")
        self.assertEqual(self.git("-C", self.source, "rev-parse", "master"),
                         self.git("-C", checkout, "rev-parse", "HEAD"))
        self.git("-C", checkout, "push")
        self.assertEqual((self.home / "setup-ran").read_text().strip(), "student")

    def test_workspace_preserves_shared_repositories(self):
        self.provision("lockdown", "master", shared=("reference", "shared"))

    def test_classroom_requires_setup(self):
        self.provision("classroom", "student", success=False)

    def test_setup_failure_stops_provisioning(self):
        (self.source / "_config").mkdir()
        (self.source / "_config/setup.sh").write_text("exit 1\n")
        self.commit("broken setup")
        self.provision("lockdown", "master", success=False)


class LockdownBootEntryTests(unittest.TestCase):
    def test_boot_entries_select_only_the_current_system(self):
        current = "/nix/store/test-current-lockdown"
        old = "/nix/store/test-golden"
        hashed_entry = "nixos-" + "a" * 64 + ".conf"
        valid = f"title NixOS\noptions init={current}/init quiet\n"
        outdated = f"title NixOS\noptions init={old}/init quiet\n"
        cases = (
            ("hashed", {hashed_entry: valid}, False, True),
            ("boot counter", {hashed_entry.removesuffix(".conf") + "+3-1.conf": valid}, False, True),
            ("missing", {}, False, False),
            ("old generation", {hashed_entry: outdated}, False, False),
            ("ambiguous init", {hashed_entry: valid.rstrip() + f" init={old}/init\n"}, False, False),
            ("extra entry", {hashed_entry: valid, "nixos-" + "b" * 64 + ".conf": outdated}, False, False),
            ("bootstrap", {"nixos-bootstrap.conf": valid}, False, False),
            ("UKI", {hashed_entry: valid}, True, False),
        )
        for name, entries, uki, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                esp = Path(directory)
                (esp / "loader/entries").mkdir(parents=True)
                for filename, contents in entries.items():
                    (esp / "loader/entries" / filename).write_text(contents)
                if uki:
                    (esp / "EFI/Linux").mkdir(parents=True)
                    (esp / "EFI/Linux/old.EFI").touch()
                result = subprocess.run(
                    ["bash", "-s", "--", str(esp), current],
                    input=("set -euo pipefail\nfail() { echo \"$*\" >&2; exit 1; }\n"
                           + vm_build._lockdown_boot_validation_script()
                           + 'verify_lockdown_boot_entries "$1" "$2"\n'),
                    text=True, capture_output=True,
                )
                self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)


class PasswordTests(unittest.TestCase):
    def test_confirmation(self):
        password = "test-'\"-$password"
        with patch.object(vm_build.getpass, "getpass", side_effect=[password, password]) as prompt:
            self.assertEqual(vm_build._prompt_lockdown_password(), password)
            self.assertEqual(prompt.call_count, 2)
        script = vm_build._lockdown_finalize_script(password)
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)

        # Exercise the actual password-setting command, without modifying
        # real accounts or requiring root privileges on the test host.
        commands = [line for line in script.splitlines() if "| chpasswd" in line]
        self.assertEqual(len(commands), 1)
        result = subprocess.run(
            ["bash", "-s"], input="chpasswd() { cat; }\n" + commands[0] + "\n",
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(result.stdout, f"root:{password}\n")

    def test_invalid_or_mismatched_password(self):
        for pair in (("a", "b"), ("", ""), ("mct", "mct"),
                     ("a\nb", "a\nb"), ("a\x00b", "a\x00b")):
            with self.subTest(pair=pair), patch.object(vm_build.getpass, "getpass", side_effect=pair):
                with self.assertRaises(ValueError):
                    vm_build._prompt_lockdown_password()


if __name__ == "__main__":
    unittest.main()
