import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import stage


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


if __name__ == "__main__":
    unittest.main()
