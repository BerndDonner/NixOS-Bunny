"""Exercise the actual first-boot shell sequence with a fake store and ESP.

This is not a Nix evaluation, a Repart build, or a boot test.
"""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RepartFirstBootTests(unittest.TestCase):
    def test_registration_and_bootloader_must_both_succeed(self):
        source = (ROOT / "modules/repart-first-boot.nix").read_text()
        original = source.split("script = ''\n", 1)[1].split("\n    '';", 1)[0]
        for failure, expected in (
            ("", ["register", "profile", "bootloader"]),
            ("register", ["register"]),
            ("profile", ["register", "profile"]),
            ("bootloader", ["register", "profile", "bootloader"]),
            ("bootstrap", ["register", "profile", "bootloader"]),
        ):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                manifest = root / "nix-path-registration"
                bootstrap = root / "nixos-bootstrap.conf"
                marker = root / "NIXOS"
                profile = root / "system-profile"
                current = root / "current-system"
                trace = root / "trace"
                manifest.write_text("fake closure metadata\n")
                bootstrap.touch()
                current.mkdir()
                replacements = {
                    '${lib.getExe\' config.nix.package.out "nix-store"}': "fake_nix_store",
                    '${lib.getExe\' config.nix.package.out "nix-env"}': "fake_nix_env",
                    "${config.system.build.installBootLoader}": "fake_bootloader",
                    "/nix-path-registration": shlex.quote(str(manifest)),
                    "/etc/NIXOS": shlex.quote(str(marker)),
                    "/nix/var/nix/profiles/system": shlex.quote(str(profile)),
                    "/run/current-system": shlex.quote(str(current)),
                    "/boot/loader/entries/nixos-bootstrap.conf": shlex.quote(str(bootstrap)),
                }
                script = original
                for old, new in replacements.items():
                    script = script.replace(old, new)
                stub = r'''
                    fake_nix_store() {
                        [[ "$1" == --load-db ]]
                        [[ "$(cat)" == "fake closure metadata" ]]
                        echo register >> "$TRACE"
                        [[ "$FAIL" != register ]]
                    }
                    fake_nix_env() {
                        [[ "$1" == -p && "$2" == "$PROFILE" && "$3" == --set && "$4" == "$CURRENT" ]]
                        test -e "$MARKER"
                        echo profile >> "$TRACE"
                        [[ "$FAIL" != profile ]] || return 1
                        ln -s "$CURRENT" "$PROFILE"
                    }
                    fake_bootloader() {
                        [[ "$NIXOS_INSTALL_BOOTLOADER" == 1 && "$1" == "$CURRENT" ]]
                        [[ "$(readlink -f "$PROFILE")" == "$CURRENT" ]]
                        echo bootloader >> "$TRACE"
                        [[ "$FAIL" != bootloader ]] || return 1
                        if [[ "$FAIL" != bootstrap ]]; then rm "$BOOTSTRAP"; fi
                    }
                '''
                result = subprocess.run(
                    ["bash", "-s"], input=stub + "\n" + script + "\n", text=True,
                    capture_output=True, env=dict(os.environ, FAIL=failure, TRACE=str(trace),
                                                  PROFILE=str(profile), CURRENT=str(current),
                                                  MARKER=str(marker), BOOTSTRAP=str(bootstrap)),
                )
                self.assertEqual(result.returncode == 0, not failure, result.stderr)
                self.assertEqual(trace.read_text().splitlines(), expected)
                self.assertEqual(manifest.exists(), bool(failure))
                if not failure:
                    self.assertFalse(bootstrap.exists())


if __name__ == "__main__":
    unittest.main()
