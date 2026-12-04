"""Check the exam-only interactive root shell hint."""

import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AdminHelpTests(unittest.TestCase):
    def test_lockdown_profile_only(self):
        flake = (ROOT / "flake.nix").read_text()
        self.assertIn("++ lib.optionals lockdown [\n            ./profiles/lockdown.nix", flake)
        self.assertEqual(flake.count("./profiles/lockdown.nix"), 1)
        self.assertNotIn("Firewall: systemctl", (ROOT / "modules/mct-vm.nix").read_text())

    @unittest.skipUnless(hasattr(os, "geteuid"), "requires POSIX effective UID")
    def test_firewall_hint_matches_effective_uid(self):
        profile = (ROOT / "profiles/lockdown.nix").read_text()
        script = profile.split("programs.bash.interactiveShellInit = lib.mkAfter ''\n", 1)[1].split("  '';", 1)[0]
        result = subprocess.run(["bash", "-c", script], text=True, capture_output=True, check=True)
        expected = "Firewall: systemctl start|stop|status mct-exam-firewall\n" if os.geteuid() == 0 else ""
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
