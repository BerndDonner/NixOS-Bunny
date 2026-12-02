"""Exercise learning-path Git installation and the Nix preparation contract."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mct_vm import learning_path
from mct_vm.config import load_config


# Simulate the Nix CLI, not its evaluator or store. The real Git commands,
# shell script, jq, and resulting checkout and links are exercised below.
FAKE_NIX = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["NIX_TRACE"], "a") as trace:
    trace.write(json.dumps([Path(sys.argv[0]).name, args, os.getcwd()]) + "\n")
viewer = Path(os.environ["FAKE_VIEWER"])
if Path(sys.argv[0]).name == "nix-store":
    assert args[:1] == ["--add-root"] and args[2] == "--realise"
    Path(args[1]).symlink_to(args[3])
elif args[:2] == ["flake", "archive"]:
    assert "--no-update-lock-file" in args and "--json" in args
    print(json.dumps({"path": "/nix/store/source", "inputs": {
        "one": {"path": "/nix/store/one", "inputs": {"two": {"path": "/nix/store/two"}}},
        "two": {"path": "/nix/store/two"}}}))
elif args[:1] == ["build"] and "--out-link" in args:
    assert "--no-update-lock-file" in args and args[-1] == ".#mct-viewer"
    Path(args[args.index("--out-link") + 1]).symlink_to(viewer)
elif args[:1] == ["build"] and "--offline" in args:
    assert "--no-link" in args and "--no-update-lock-file" in args
    assert args[args.index("max-jobs") + 1] == "0"
    assert args[args.index("builders") + 1] == ""
    assert args[-1] == ".#mct-viewer"
    changed = "offline provisioning probe" in Path("mct-lernpfad.md").read_text()
    if changed and os.environ.get("NIX_PROBE_FAIL") == "1":
        sys.exit(1)
    print(str(viewer) + ("-changed" if changed and os.environ.get("NIX_PROBE_FAIL") == "2" else ""))
elif args[:1] == ["eval"] and "--offline" in args:
    assert "--no-update-lock-file" in args and "--raw" in args
    assert args[-1] in (".#apps.x86_64-linux.default.program", ".#apps.aarch64-linux.default.program")
    print(viewer / "bin/mct-viewer", end="")
else:
    raise AssertionError(args)
'''


class LearningPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "guest"
        self.home.mkdir()
        self.source = self.root / "MCT-Lernpfad"
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), TMPDIR=str(self.tmp),
                        GIT_CONFIG_GLOBAL=str(self.home / ".gitconfig"), GIT_CONFIG_NOSYSTEM="1")
        self.git("config", "--global", "user.name", "Test Teacher")
        self.git("config", "--global", "user.email", "test@example.invalid")
        self.git("init", "-b", "master", self.source)
        (self.source / "flake.nix").write_text("{}\n")
        (self.source / "flake.lock").write_text("{}\n")
        (self.source / "mct-lernpfad.md").write_text("# Lesson\n")
        (self.source / "app").mkdir()
        (self.source / "app/main.c").write_text("/* test */\n")
        self.git("-C", self.source, "add", ".")
        self.git("-C", self.source, "commit", "-m", "initial")
        self.git("-C", self.source, "branch", "extra")
        self.git("-C", self.source, "tag", "lesson")
        self.git("-C", self.source, "remote", "add", "origin", "https://github.com/example/MCT-Lernpfad.git")
        self.host = "forgejo.example.invalid"
        self.url = f"https://{self.host}/course/MCT-Lernpfad.git"
        self.git("-C", self.source, "remote", "add", "mirror", self.url)
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        for name in ("nix", "nix-store"):
            path = self.fake_bin / name
            path.write_text(FAKE_NIX)
            path.chmod(0o755)
        self.viewer = self.root / "viewer"
        (self.viewer / "bin").mkdir(parents=True)
        executable = self.viewer / "bin/mct-viewer"
        executable.touch(mode=0o755)
        self.trace = self.root / "nix-trace.jsonl"
        self.env.update(PATH=f"{self.fake_bin}:{self.env['PATH']}",
                        FAKE_VIEWER=str(self.viewer), NIX_TRACE=str(self.trace))

    def git(self, *args):
        return subprocess.run(["git", *map(str, args)], env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()

    def test_config(self):
        self.assertEqual(load_config().learning_path.name, "MCT-Lernpfad")

    def test_forgejo_origin_and_duplicate_url(self):
        self.assertEqual(learning_path.forgejo_origin(self.source, self.host), self.url)
        self.git("-C", self.source, "remote", "add", "duplicate", self.url)
        self.assertEqual(learning_path.forgejo_origin(self.source, self.host), self.url)

    def test_missing_and_ambiguous_mirror(self):
        self.git("-C", self.source, "remote", "remove", "mirror")
        with self.assertRaisesRegex(ValueError, "found 0"):
            learning_path.forgejo_origin(self.source, self.host)
        self.git("-C", self.source, "remote", "add", "mirror", self.url)
        self.git("-C", self.source, "remote", "add", "other", f"https://{self.host}/other/repo.git")
        with self.assertRaisesRegex(ValueError, "found 2"):
            learning_path.forgejo_origin(self.source, self.host)

    def test_unsafe_remote_urls_rejected(self):
        for url in (f"http://{self.host}/repo.git", f"https://token@{self.host}/repo.git",
                    f"https://{self.host}:8443/repo.git", f"https://{self.host}/repo.git?token=secret",
                    f"https://{self.host}.evil.invalid/repo.git", f"git@{self.host}:repo.git"):
            with self.subTest(url=url):
                self.git("-C", self.source, "remote", "set-url", "mirror", url)
                with self.assertRaisesRegex(ValueError, "found 0"):
                    learning_path.forgejo_origin(self.source, self.host)

    def provision(self, *, system="x86_64-linux", failure="0"):
        bundle = self.root / "learning.bundle"
        self.git("-C", self.source, "bundle", "create", bundle, "--all")
        result = subprocess.run(["bash", "-s", "--", str(bundle), "master", self.url, system],
                                input=learning_path.provision_script(), text=True,
                                env=dict(self.env, NIX_PROBE_FAIL=failure), capture_output=True)
        return result, bundle

    def test_checkout_and_offline_probe(self):
        result, bundle = self.provision(system="aarch64-linux")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        checkout = self.home / "MCT-Lernpfad"
        self.assertFalse(bundle.exists())
        self.assertEqual(self.git("-C", checkout, "remote", "get-url", "origin"), self.url)
        self.assertEqual(self.git("-C", checkout, "config", "branch.master.remote"), "origin")
        self.assertEqual(self.git("-C", checkout, "config", "branch.master.merge"), "refs/heads/master")
        self.assertEqual(self.git("-C", checkout, "status", "--porcelain"), "")
        for ref in ("master", "extra", "lesson"):
            self.assertEqual(self.git("-C", checkout, "rev-parse", ref),
                             self.git("-C", self.source, "rev-parse", ref))
        roots = self.home / ".local/share/mct-lernpfad/gc-roots"
        self.assertEqual(os.readlink(roots / "viewer"), str(self.viewer))
        self.assertEqual({os.readlink(p) for p in roots.glob("input-*")},
                         {"/nix/store/one", "/nix/store/two"})
        trace = [json.loads(line) for line in self.trace.read_text().splitlines()]
        offline = [(args, cwd) for _, args, cwd in trace if "--offline" in args]
        self.assertEqual(len(offline), 4)
        self.assertEqual(offline[0][1], str(checkout))
        self.assertNotEqual(offline[2][1], str(checkout))
        self.assertFalse(Path(offline[2][1]).exists())

    def test_offline_build_failure_is_fatal(self):
        result, bundle = self.provision(failure="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(bundle.exists())
        self.assertNotIn("offline viewer verified", result.stdout)

    def test_different_viewer_after_content_update_is_fatal(self):
        result, bundle = self.provision(failure="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a different viewer build", result.stderr)
        self.assertTrue(bundle.exists())


if __name__ == "__main__":
    unittest.main()
