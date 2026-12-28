"""Registry and actual Git-bundle smoke/regression tests."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mct_vm import config, vm_build


class RepositoryRegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = config.load_vms()

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def make_source(self, name):
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "-b", "master")
        (repo / "README.md").write_text("base\n")
        self.git(repo, "add", ".")
        self.git(repo, "-c", "user.name=Teacher", "-c", "user.email=t@example.invalid",
                 "commit", "-m", "base")
        return repo

    def test_inventory_and_selection(self):
        self.assertEqual(len(self.cfg.repositories), 6)
        for repo in self.cfg.repositories.values():
            self.assertEqual(repo.path.parent, config.REPO_ROOT.parent)
        self.assertEqual([r.name for r in config.load_golden().selected_repositories("golden")],
                         ["golden-files-to-copy"])
        self.assertEqual([r.name for r in self.cfg.selected_repositories("classroom", "E3A")],
                         ["MCT-Lernpfad", "MCT_E3A"])
        with self.assertRaisesRegex(ValueError, "No .* entry"):
            self.cfg.selected_repositories("lockdown", "E3A")

    def test_invalid_configuration(self):
        original = (config.CONFIG_DIR / "vms.toml").read_text()
        cfgfile = self.root / "vms.toml"
        for name in ("golden.toml", "rollout.toml"):
            (self.root / name).write_bytes((config.CONFIG_DIR / name).read_bytes())
        for before, after in (
            ('I3A = ["MCT_I3A"]', 'I3A = ["UNKNOWN"]'),
            ('I3A = ["MCT_I3A"]', 'I3A = ["MCT_I3A", "MCT_E3A"]'),
            ('I3A = ["MCT_I3A"]', 'I3A = ["golden-files-to-copy"]'),
            ('path = "../MCT_E3A"', 'path = "../MCT_I3A"'),
            ('https://forgejo.meisterk.de/Microcontrollertechnik/MCT-Lernpfad.git',
             'https://token@forgejo.meisterk.de/Microcontrollertechnik/MCT-Lernpfad.git'),
            ('https://forgejo.meisterk.de/Microcontrollertechnik/MCT-Lernpfad.git',
             'https://github.com/Microcontrollertechnik/MCT-Lernpfad.git'),
            ('SA1_I3A_{student}.git', 'SA1_I3A.git'),
        ):
            with self.subTest(after=after):
                cfgfile.write_text(original.replace(before, after))
                with self.assertRaises(ValueError):
                    config.load_vms(cfgfile.parent)

    def test_joint_exam_bundle_once_and_mirror_only_selected_branch(self):
        lp = self.make_source("MCT-Lernpfad")
        self.git(lp, "remote", "add", "origin", "https://github.com/teacher/MCT-Lernpfad.git")
        self.git(lp, "branch", "private-draft")
        exam = self.make_source("SA1_E3A-SA1N_I3A")
        self.git(exam, "branch", "extra")
        lp_spec = replace(self.cfg.repositories["MCT-Lernpfad"], path=lp)
        exam_spec = replace(self.cfg.repositories["SA1_I3A"], name=exam.name, path=exam,
                           origin=f"https://{self.cfg.forgejo_host}/donner/{exam.name}_{{student}}.git")
        cfg = replace(self.cfg, mode="lockdown",
                      repositories={lp.name: lp_spec, exam.name: exam_spec},
                      deployment={"lockdown": {"shared": (lp.name,), "I3A": (exam.name,),
                                               "E3A": (exam.name,)}})
        rows = [type("Row", (), {"raw": {"course": c}})() for c in ("I3A", "E3A")]
        bundle_dir = self.root / "bundles"
        bundle_dir.mkdir()
        with patch.object(vm_build, "require_matching_mirror") as verify:
            result = vm_build._prepare_bundles(cfg, rows, bundle_dir)
        self.assertEqual(result["I3A"], result["E3A"])
        self.assertEqual(len(list(bundle_dir.glob("*.bundle"))), 2)
        verify.assert_called_once()
        refs = self.git(lp, "bundle", "list-heads", str(bundle_dir / f"{lp.name}.bundle"))
        self.assertIn("refs/heads/master", refs)
        self.assertNotIn("private-draft", refs)
        self.assertEqual(vm_build._workspace([lp_spec, exam_spec]),
                         '{"folders": [{"path": "SA1_E3A-SA1N_I3A"}]}')
        self.assertEqual(cfg.exam_repo_name("I3A", "alice"), exam.name + "_alice")
        self.assertEqual(cfg.exam_repo_name("E3A", "bob"), exam.name + "_bob")


if __name__ == "__main__":
    unittest.main()
