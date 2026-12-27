"""Shared shell checks for the regular NixOS boot entry."""

from .config import REPO_ROOT


def single_boot_entry_script() -> str:
    return (REPO_ROOT / "modules/scripts/mct-verify-boot-entry.sh").read_text(
        encoding="utf-8"
    ) + "\n"


def repart_ready_script() -> str:
    return single_boot_entry_script() + r'''
set -euo pipefail
test ! -e /nix-path-registration
test -L /nix/var/nix/profiles/system
system=$(readlink -f /run/current-system)
test -x "$system/init"
test "$(readlink -f /nix/var/nix/profiles/system)" = "$system"
verify_single_boot_entry /boot "$system"
'''
