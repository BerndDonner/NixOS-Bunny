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
VERIFIER = ROOT / "modules/scripts/mct-verify-boot-entry.sh"


class RepartFirstBootTests(unittest.TestCase):
    def test_registration_bootloader_and_retry(self):
        source = (ROOT / "modules/repart-first-boot.nix").read_text()
        original = source.split("script = ''\n", 1)[1].split("\n    '';", 1)[0]
        cases = (
            ("", ["register", "profile", "bootloader"], []),
            ("register", ["register"], ["register", "profile", "bootloader"]),
            ("profile", ["register", "profile"], ["register", "profile", "bootloader"]),
            ("bootloader", ["register", "profile", "bootloader"], ["register", "bootloader"]),
            ("bootstrap", ["register", "profile", "bootloader"], ["register", "bootloader"]),
            ("missing-entry", ["register", "profile", "bootloader"], ["register", "bootloader"]),
            ("wrong-init", ["register", "profile", "bootloader"], ["register", "bootloader"]),
            ("extra-entry", ["register", "profile", "bootloader"], ["register", "bootloader"]),
            ("uki", ["register", "profile", "bootloader"], ["register", "bootloader"]),
        )
        for failure, expected, retry in cases:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                manifest = root / "nix-path-registration"
                esp = root / "esp"
                entries = esp / "loader/entries"
                entries.mkdir(parents=True)
                ukis = esp / "EFI/Linux"
                ukis.mkdir(parents=True)
                bootstrap = entries / "nixos-bootstrap.conf"
                marker = root / "NIXOS"
                profile = root / "system-profile"
                current = root / "current-system"
                trace = root / "trace"
                manifest.write_text("fake closure metadata\n")
                bootstrap.touch()
                current.mkdir()
                (current / "init").touch(mode=0o755)
                replacements = {
                    '${lib.getExe\' config.nix.package.out "nix-store"}': "fake_nix_store",
                    '${lib.getExe\' config.nix.package.out "nix-env"}': "fake_nix_env",
                    "${config.system.build.installBootLoader}": "fake_bootloader",
                    "${./scripts/mct-verify-boot-entry.sh}": shlex.quote(str(VERIFIER)),
                    "/nix-path-registration": shlex.quote(str(manifest)),
                    "/etc/NIXOS": shlex.quote(str(marker)),
                    "/nix/var/nix/profiles/system": shlex.quote(str(profile)),
                    "/run/current-system": shlex.quote(str(current)),
                    "/boot": shlex.quote(str(esp)),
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
                        rm -f "$ENTRIES/"*.conf "$UKIS/"*.efi
                        [[ "$FAIL" != bootstrap ]] || touch "$ENTRIES/nixos-bootstrap.conf"
                        [[ "$FAIL" != extra-entry ]] || touch "$ENTRIES/old.conf"
                        [[ "$FAIL" != uki ]] || touch "$UKIS/old.efi"
                        if [[ "$FAIL" != missing-entry ]]; then
                            init="$CURRENT/init"
                            [[ "$FAIL" != wrong-init ]] || init="/obsolete/init"
                            printf 'title NixOS\noptions init=%s quiet\n' "$init" > "$ENTRIES/nixos-hash.conf"
                        fi
                    }
                '''
                def run(fail):
                    return subprocess.run(
                        ["bash", "-s"], input=stub + "\n" + script + "\n", text=True,
                        capture_output=True, env=dict(os.environ, FAIL=fail, TRACE=str(trace),
                            PROFILE=str(profile), CURRENT=str(current), MARKER=str(marker),
                            ENTRIES=str(entries), UKIS=str(ukis)),
                    )
                result = run(failure)
                self.assertEqual(result.returncode == 0, not failure, result.stderr)
                self.assertEqual(trace.read_text().splitlines(), expected)
                self.assertEqual(manifest.exists(), bool(failure))
                if failure:
                    trace.unlink()
                    result = run("")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(trace.read_text().splitlines(), retry)
                self.assertFalse(manifest.exists())
                self.assertFalse(bootstrap.exists())
                self.assertEqual(profile.resolve(), current)
                self.assertEqual(list(entries.glob("*.conf")), [entries / "nixos-hash.conf"])

    def test_manifest_is_the_systemd_condition_for_both_architectures(self):
        source = (ROOT / "modules/repart-first-boot.nix").read_text()
        self.assertIn('ConditionPathExists = "/nix-path-registration";', source)
        flake = (ROOT / "flake.nix").read_text()
        self.assertIn("./modules/repart-first-boot.nix", flake)
        self.assertNotIn("targetSystem == armSystem", flake)


if __name__ == "__main__":
    unittest.main()
