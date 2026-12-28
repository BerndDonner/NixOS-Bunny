"""Disposable, architecture-selected image lifecycle test (no rollout)."""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import tomllib
from pathlib import Path

from .boot import repart_ready_script
from .config import GoldenConfig, REPO_ROOT, load_vms
from .golden import _nix_build_generic_qcow2, verify_qcow2_capacity
from .runtime import (
    check_ssh_port_free,
    need_cmd,
    poweroff_guest,
    ssh_base,
    start_qemu,
    stop_qemu,
    verify_provisioning_key_pair,
    verify_ssh_login,
    wait_for_ssh_service,
)


def _snapshot(cfg: GoldenConfig, classroom_prefix: str | None = None) -> Path:
    # Nix's Git flake snapshot includes tracked dirty tracked configuration changes, not
    # ignored assignment CSVs or arbitrary files from the teacher's checkout.
    # Metadata alone can report a path without materializing the source tree.
    # Archive explicitly copies the locked flake and its inputs into the store.
    output = subprocess.check_output(
        ["nix", "flake", "archive", "--no-update-lock-file", "--json", "."],
        cwd=REPO_ROOT, text=True,
    )
    path = json.loads(output).get("path")
    if not isinstance(path, str) or not path:
        raise RuntimeError("Nix flake archive did not return a source path.")
    source = Path(path)
    required = ("flake.nix", "flake.lock", "scripts/config/golden.toml", "scripts/config/vms.toml")
    missing = [name for name in required if not (source / name).is_file()]
    if missing:
        raise RuntimeError(f"Incomplete Nix flake archive at {source}: missing {', '.join(missing)}")
    config = tomllib.loads((source / "scripts/config/golden.toml").read_text(encoding="utf-8"))
    vms = tomllib.loads((source / "scripts/config/vms.toml").read_text(encoding="utf-8"))
    if (config["workflow"]["arch"] != cfg.arch
            or config["images"]["disk_size_gib"] != cfg.image_disk_size_gib
            or vms["classroom"]["host_prefix"] != (classroom_prefix or load_vms().classroom_prefix)):
        raise RuntimeError("The workflow configuration changed during smoke-test preparation.")
    return source


def _guest(cfg: GoldenConfig, script: str, *args: str, timeout: int = 600) -> None:
    command = shlex.join(["sudo", "-n", "bash", "-s", "--", *args])
    subprocess.run(
        [*ssh_base(cfg.preparation_host_key), command],
        input=script, text=True, timeout=timeout, check=True,
    )


_GENERATIONS = r'''
generation_count() {
    nix-env -p /nix/var/nix/profiles/system --list-generations | awk 'NF { n++ } END { print n+0 }'
}
'''

# Ready checks use the same ESP verifier as first boot and Sharky finalization.
# Generation 2 before cleanup legitimately has two boot entries.
_BOOT_CHECK = r'''
set -euo pipefail
expected_host=$1
expected_count=$2
expected_arch=$3
expected_first_boot_state=$4
systemctl is-system-running --wait
test "$(hostname)" = "$expected_host"
test "$(uname -m)" = "$expected_arch"
current=$(readlink -f /run/current-system)
test "$(readlink -f /run/booted-system)" = "$current"
test "$(readlink -f /nix/var/nix/profiles/system)" = "$current"
test ! -e /nix-path-registration
test ! -e /boot/loader/entries/nixos-bootstrap.conf
test "$(findmnt -no FSTYPE /)" = ext4
test "$(findmnt -no FSTYPE /boot)" = vfat
test "$(readlink -f "$(findmnt -no SOURCE /)")" = "$(readlink -f /dev/disk/by-label/nixos)"
test "$(readlink -f "$(findmnt -no SOURCE /boot)")" = "$(readlink -f /dev/disk/by-label/ESP)"
options=$(findmnt -no OPTIONS /boot)
[[ ",$options," == *,fmask=0077,* && ",$options," == *,dmask=0077,* ]]
test "$(systemctl show -p ActiveState --value mct-repart-first-boot.service)" = "$expected_first_boot_state"
systemctl is-active home-manager-student.service
systemctl --failed --no-pager
bootctl list --no-pager
test "$(generation_count)" -eq "$expected_count"
nix-store -qR "$current" | xargs -r nix-store --check-validity
'''

_REBUILD = _GENERATIONS + r'''
set -euo pipefail
source=$1
selector=$2
expected_host=$3
before=$(readlink -f /run/current-system)
nixos-rebuild switch --flake "path:$source#$selector" --no-update-lock-file
current=$(readlink -f /run/current-system)
test "$current" != "$before"
test "$(readlink -f /nix/var/nix/profiles/system)" = "$current"
test "$(generation_count)" -eq 2
test "$(cat /etc/hostname)" = "$expected_host"
'''

_CLEANUP = _GENERATIONS + r'''
set -euo pipefail
current=$(readlink -f /run/current-system)
test "$(readlink -f /run/booted-system)" = "$current"
nix-env -p /nix/var/nix/profiles/system --delete-generations old
"$current/bin/switch-to-configuration" boot
test "$(generation_count)" -eq 1
nix-collect-garbage
nix-store -qR "$current" | xargs -r nix-store --check-validity
'''

_DIAGNOSE = r'''
systemctl --failed --no-pager || true
systemctl status mct-repart-first-boot.service home-manager-student.service --no-pager || true
journalctl -b -u mct-repart-first-boot.service -u home-manager-student.service -n 40 --no-pager || true
bootctl list --no-pager || true
nix-env -p /nix/var/nix/profiles/system --list-generations || true
'''


def _send_snapshot(cfg: GoldenConfig, archive: Path) -> str:
    """Upload only the exact frozen source used to construct the image."""
    ssh = ssh_base(cfg.preparation_host_key)
    destination = subprocess.check_output(
        [*ssh, "mktemp -d /tmp/mct-vm-smoke-source.XXXXXXXX"], text=True, timeout=60,
    ).strip()
    if not destination.startswith("/tmp/mct-vm-smoke-source.") or any(c.isspace() for c in destination):
        raise RuntimeError("Unexpected temporary guest source path")
    with archive.open("rb") as payload:
        subprocess.run(
            [*ssh, shlex.join(["tar", "-xf", "-", "-C", destination])],
            stdin=payload, timeout=120, check=True,
        )
    return destination


def vm_smoke_test(cfg: GoldenConfig) -> int:
    """Test a fresh Golden -> generic Bunny generation on an isolated disk.

    No student assignments, production image names, reset commands or published
    HEAD requirement. The regular repo-bootstrap service runs independently,
    while the rebuild uses the exact local image source sent over SSH.
    """
    target = load_vms().classroom_prefix + "00"
    print(f"VM lifecycle smoke test ({cfg.arch}): golden -> {target}")
    print("New temporary QCOW2 overlay and EFI vars; no Golden or rollout changes.")
    if cfg.run.dry_run:
        print("Dry run: build image, boot, reboot, rebuild, boot, clean/GC, boot, poweroff.")
        return 0

    verify_provisioning_key_pair(
        private_key=cfg.preparation_host_key, public_key=cfg.provisioning_public_key
    )
    for tool in ("nix", "qemu-img", "tar", "ssh"):
        need_cmd(tool)
    check_ssh_port_free()
    cfg.vm_images_dir.mkdir(parents=True, exist_ok=True)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)

    # Logs survive failures; all VM writes, including UEFI state, are isolated.
    # A base out-link in the temporary directory holds the Nix-store backing
    # image against a concurrent GC until the last VM process is stopped.
    boot_timeout = 600 if cfg.arch == "arm64" else 240
    expected_arch = "aarch64" if cfg.arch == "arm64" else "x86_64"
    ready = repart_ready_script()

    with tempfile.TemporaryDirectory(prefix="mct-vm-smoke-", dir=cfg.vm_images_dir) as directory:
        work = Path(directory)
        source = _snapshot(cfg, target[:-2])
        archive = work / "source.tar"
        subprocess.run(["tar", "-C", str(source), "-cf", str(archive), "."], check=True)

        built = _nix_build_generic_qcow2(
            cfg, flake_ref=f"path:{source}", out_link=work / "base"
        )
        verify_qcow2_capacity(built, size_gib=cfg.image_disk_size_gib)
        disk = work / "smoke.qcow2"
        vars_file = work / "smoke.OVMF_VARS.fd"
        # A QCOW2 backing overlay avoids copying the large base image at all.
        subprocess.run(
            ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(built), str(disk)],
            check=True,
        )
        log_path = cfg.logs_dir / f"{work.name}-{cfg.arch}.log"
        print(f"QEMU log: {log_path}")
        with log_path.open("wb") as qemu_log:
            qemu = None

            def boot(phase: str):
                nonlocal qemu
                print(f"\n=== {phase} ===", flush=True)
                qemu = start_qemu(
                    arch=cfg.arch, disk=disk, vars_file=vars_file,
                    headless=True, discard=True, stdout=qemu_log,
                )
                wait_for_ssh_service(qemu=qemu, timeout=boot_timeout)
                verify_ssh_login(cfg.preparation_host_key)

            def shutdown():
                nonlocal qemu
                assert qemu is not None
                poweroff_guest(key=cfg.preparation_host_key, qemu=qemu, timeout=boot_timeout)
                if qemu.returncode != 0:
                    raise RuntimeError(f"QEMU exited during poweroff with status {qemu.returncode}")
                qemu = None

            def check(host: str, count: int, state: str):
                # Before cleanup two entries are legitimate, afterwards use
                # exactly the same one-entry check as first boot/provisioning.
                script = (_GENERATIONS + _BOOT_CHECK + "\n" + ready
                          if count == 1 else _GENERATIONS + _BOOT_CHECK)
                _guest(cfg, script, host, str(count), expected_arch, state, timeout=boot_timeout)

            try:
                boot("1/4: first boot, registration, generation 1 and Home Manager")
                check("golden", 1, "active")
                shutdown()

                boot("2/4: regular boot without initialization, then nixos-rebuild")
                check("golden", 1, "inactive")
                guest_source = _send_snapshot(cfg, archive)
                _guest(cfg, _REBUILD, guest_source, target + "-" + cfg.arch, target, timeout=3600)
                shutdown()

                boot("3/4: generation 2, delete old generations and garbage collect")
                check(target, 2, "inactive")
                _guest(cfg, _CLEANUP + "\n" + ready, timeout=1800)
                shutdown()

                boot("4/4: cold boot after garbage collection")
                check(target, 1, "inactive")
                shutdown()
            except (Exception, KeyboardInterrupt):
                if qemu is not None and qemu.poll() is None:
                    try:
                        _guest(cfg, _DIAGNOSE, timeout=60)
                    except (OSError, subprocess.SubprocessError):
                        pass
                print(f"VM lifecycle smoke test failed; see {log_path}.", flush=True)
                raise
            finally:
                # A smoke test must never keep port 2222 or its temporary
                # overlay busy, even if keep_failed_vm_running is configured
                # for normal production builds or the user interrupts the test.
                if qemu is not None:
                    stop_qemu(qemu)

    print("VM lifecycle smoke test passed (Repart, rebuild, GC, four boots).")
    return 0
