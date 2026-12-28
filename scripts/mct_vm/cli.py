from __future__ import annotations

import sys
from contextlib import contextmanager, nullcontext
from functools import cache
from pathlib import Path
import os
import tempfile

from .assignments import edit_assignments
from .cleanup import cleanup_rollout
from .config import CONFIG_PATH, AppConfig, load_config, print_run_controls
from .csv_model import validate_identities
from .golden import build_golden, finalize_golden
from .images import build_rollout_images
from .manual_golden import manual_golden
from .vm_build import build_vms, _prompt_lockdown_password
from .vm_smoke import vm_smoke_test
from .reset import (
    reset_finalized_golden,
    reset_golden,
    reset_rollout_images,
    reset_vms,
)
from .rollout import rollout_images
from .private_devices import active_build_rows, validate_private_devices
from .selection import select_rows
from .windows_acl import validate_windows_rows
from .runtime import verify_provisioning_key_pair
from .stage import selected_stage_rows, stage_rollout


SSH_SETUP_COMMANDS = {"build-golden", "manual-golden", "finalize-golden", "build-vms"}


@contextmanager
def build_lock():
    # A single host forwarding port is shared even across repository checkouts.
    import fcntl

    path = Path(tempfile.gettempdir()) / f"mct-vm-{os.getuid()}-2222.lock"
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another MCT VM build command is running.") from exc
        yield



PIPELINE = (
    "check-config",
    "build-golden",
    "manual-golden",
    "finalize-golden",
    "build-vms",
    "build-rollout-images",
    "stage-rollout",
    "rollout",
)

RESET_COMMANDS = (
    "reset-golden",
    "reset-finalized-golden",
    "reset-vms",
    "reset-rollout-images",
)
COMMANDS = set(PIPELINE) | set(RESET_COMMANDS) | {"edit-assignments", "cleanup-rollout", "vm-smoke-test"}


def _short_usage() -> None:
    print("Usage: ./scripts/mct-vm.py <command>")
    print("\nConfiguration:\n  edit-assignments\n  check-config")
    print("\nImage tests:\n  vm-smoke-test")
    print("\nBuild and deployment pipeline:\n  " + "\n  ".join(PIPELINE[1:]))
    print("\nWindows exam cleanup:\n  cleanup-rollout")
    print("\nReset commands:\n  " + "\n  ".join(RESET_COMMANDS))
    print(f"Settings: golden.toml, vms.toml and rollout.toml in {CONFIG_PATH.parent}.")


def _config_check(cfg: AppConfig) -> int:
    classroom, lockdown = validate_identities(cfg)
    doc = classroom if cfg.mode == "classroom" else lockdown
    active = doc.active_rows()
    warnings = validate_windows_rows(
        classroom.active_rows() + lockdown.active_rows(),
        domain=cfg.rollout_windows_domain, root=cfg.rollout_windows_vm_directory,
        command="check-config", required=False,
    )
    devices = validate_private_devices(cfg, classroom) if cfg.mode == "classroom" else None
    build = active_build_rows(cfg, doc, devices=devices)
    deploy = select_rows(active, include=cfg.run.rollout_include, exclude=cfg.run.rollout_exclude)
    print("Phase configs and assignment identities OK")
    print(f"  mode                    : {cfg.mode}")
    print(f"  architecture            : {cfg.arch}")
    print(f"  VM assignments          : {cfg.assignments_file}")
    print(f"  classroom assignments   : {cfg.classroom_assignments}")
    print(f"  lockdown assignments    : {cfg.lockdown_assignments}")
    print(f"  private devices         : {cfg.private_devices_file}")
    print(f"  VM image root           : {cfg.vm_images_root}")
    print(f"  architecture image dir  : {cfg.vm_images_dir}")
    print(f"  derived VM artifacts    : {cfg.vm_artifacts_dir}")
    print(f"  manual golden           : {cfg.golden_image}")
    print(f"  finalized golden        : {cfg.golden_finalized_image}")
    print(f"  logs                    : {cfg.logs_dir}")
    print(f"  Bunny bootstrap repo    : {cfg.nixos_bunny_bootstrap_repo}")
    print(f"  preparation host key    : {cfg.preparation_host_key}")
    print(f"  Bunny setup public key  : {cfg.provisioning_public_key}")
    print(f"  browser start page      : {cfg.browser_start_page}")
    print(f"  active host prefix      : {cfg.host_prefix}")
    print(f"  Selected Golden lineages: {cfg.golden_refs or (cfg.arch + '/' + cfg.golden_image.stem,)}")
    if not cfg.golden_refs or any(ref.startswith("amd64/") for ref in cfg.golden_refs):
        print(f"  SSD staging source      : {cfg.rollout_staging_source_dir}")
    print(f"  SSD staging root        : {cfg.rollout_staging_dir or '(not configured)'}")
    if cfg.rollout_staging_dir is not None:
        print(f"  SSD staging target      : {cfg.rollout_staging_dir / 'images'}")
    print(f"  Windows VM directory    : {cfg.rollout_windows_vm_directory}")
    print(f"  Windows domain          : {cfg.rollout_windows_domain}")

    staged = selected_stage_rows(cfg, active)
    print(f"  Active school VMs       : {len(active)}")
    for label, rows in (("Build selection", build), ("SSD staging selection", staged), ("Rollout selection", deploy)):
        print(f"  {label:24}: {len(rows)} VM(s) ({', '.join(row.vm for row in rows) or 'none'})")
    missing = {row.vm for row in deploy} - {row.vm for row in staged}
    if missing:
        print(f"WARN: rollout selection outside staging selection: {', '.join(sorted(missing))}")
    if warnings:
        for warning in warnings:
            print(f"WARN: {warning}")
    else:
        print("  Windows assignments     : syntax OK (SID resolution at rollout)")
    if not build:
        print("WARN: no VMs selected for build")
    if not deploy:
        print("WARN: no VMs selected for rollout")
    if devices is not None:
        counts: dict[str, int] = {}
        staged_vms = {row.vm for row in staged}
        for device in devices:
            if device.vm not in staged_vms:
                continue
            counts[device.profile] = counts.get(device.profile, 0) + 1
        if counts:
            rendered = ", ".join(f"{profile}={counts[profile]}" for profile in sorted(counts))
            print(f"  private device profiles : {rendered}")
        else:
            print("  private device profiles : none")
    verify_provisioning_key_pair(
        private_key=cfg.preparation_host_key,
        public_key=cfg.provisioning_public_key,
    )
    print("  setup key pair          : OK")
    for repo in cfg.selected_repositories("golden"):
        print(f"  golden overlay          : {repo.name} <- {repo.path}")
        if not repo.path.is_dir():
            print(f"WARN: missing golden overlay: {repo.path}")
    for course in sorted({row.raw["course"].strip() for row in build}):
        for repo in cfg.selected_repositories(cfg.mode, course):
            print(f"  {course:24}: {repo.name} <- {repo.path} -> {repo.origin}")
            if not (repo.path / ".git").exists():
                print(f"WARN: configured repo is not currently available: {repo.path}")

    print_run_controls(cfg)
    return 0


def _print_next_step(command: str, cfg: AppConfig) -> None:
    if command not in PIPELINE or command == PIPELINE[-1]:
        return
    next_step = PIPELINE[PIPELINE.index(command) + 1]
    if command == "build-golden" and cfg.golden_image.is_file():
        # build-golden may have skipped an already protected manual golden.
        next_step = "finalize-golden"
    if command == "stage-rollout":
        print("\nNext step (on the Windows teacher PC, from the staged directory):")
        print(r"  python scripts\mct-vm.py rollout")
        return
    context = {
        "manual-golden": " (after completing the manual work and shutting down the VM)",
    }.get(command, "")
    print(f"\nNext step{context}:")
    print(f"  ./scripts/mct-vm.py {next_step}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args in (["--help"], ["-h"]):
        _short_usage()
        return 0
    if len(args) != 1 or args[0] not in COMMANDS:
        _short_usage()
        return 2

    try:
        command = args[0]
        phase = ("staged" if command in {"rollout", "cleanup-rollout"} else
                 "golden" if command in {"build-golden", "manual-golden", "finalize-golden", "reset-golden", "reset-finalized-golden", "vm-smoke-test"} else
                 "vms" if command in {"build-vms", "build-rollout-images", "reset-vms", "reset-rollout-images"} else
                 "rollout" if command == "stage-rollout" else "vms" if command == "check-config" else "all")
        cfg = load_config(phase=phase)

        if command in SSH_SETUP_COMMANDS:
            verify_provisioning_key_pair(
                private_key=cfg.preparation_host_key,
                public_key=cfg.provisioning_public_key,
            )

        if command != "check-config":
            print(f"Mode: {cfg.mode}")
            print(f"Architecture: {cfg.arch}")
            print_run_controls(cfg)

        handlers = {
            "edit-assignments": edit_assignments,
            "check-config": _config_check,
            "build-golden": build_golden,
            "vm-smoke-test": vm_smoke_test,
            "manual-golden": manual_golden,
            "finalize-golden": finalize_golden,
            "build-vms": build_vms,
            "build-rollout-images": build_rollout_images,
            "stage-rollout": stage_rollout,
            "rollout": rollout_images,
            "cleanup-rollout": cleanup_rollout,
            "reset-golden": reset_golden,
            "reset-finalized-golden": reset_finalized_golden,
            "reset-vms": reset_vms,
            "reset-rollout-images": reset_rollout_images,
        }
        needs_lock = command in (set(PIPELINE[1:-1]) | set(RESET_COMMANDS) | {"vm-smoke-test"})
        with build_lock() if needs_lock and sys.platform == "linux" and not cfg.run.dry_run else nullcontext():
            result = 0
            configs = [cfg.for_lineage(ref) for ref in cfg.golden_refs] if phase == "vms" and getattr(cfg, "golden_refs", ()) else [cfg]
            password_provider = cache(_prompt_lockdown_password)
            for active_cfg in configs:
                result = (build_vms(active_cfg, password_provider=password_provider)
                          if command == "build-vms" else handlers[command](active_cfg))
                if result:
                    break
        if result == 0 and not cfg.run.dry_run:
            _print_next_step(command, cfg)
        return result

    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
