"""Image boundary regression tests; actual Nix and QEMU validation is separate."""

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mct_vm import golden


class RepartImageTests(unittest.TestCase):
    def test_qcow2_size_is_verified_not_resized(self):
        for size in (63, 64, 65):
            with self.subTest(size=size), patch.object(golden.shutil, "which", return_value="/tool/qemu-img"), \
                 patch.object(golden.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"virtual-size": size * 1024**3}))
                if size == 64:
                    golden.verify_qcow2_capacity(Path("image.qcow2"), size_gib=64)
                else:
                    with self.assertRaisesRegex(RuntimeError, "wrong logical capacity"):
                        golden.verify_qcow2_capacity(Path("image.qcow2"), size_gib=64)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["/tool/qemu-img", "info", "--output=json", "image.qcow2"])

    def test_no_legacy_builder(self):
        flake = (ROOT / "flake.nix").read_text()
        self.assertIn("packages = lib.genAttrs systems packagesFor;", flake)
        self.assertIn("packages: builtins.concatMap", flake)
        self.assertNotIn("qemu-efi", flake)
        self.assertNotIn("qemu-efi", (ROOT / "modules/mct-vm.nix").read_text())
        self.assertFalse((ROOT / "modules/arm-image.nix").exists())
        builder = (ROOT / "modules/repart-image.nix").read_text()
        self.assertIn('guestSystem == "x86_64-linux" then "x64"', builder)
        self.assertIn('guestSystem == "aarch64-linux" then "aa64"', builder)


if __name__ == "__main__":
    unittest.main()
