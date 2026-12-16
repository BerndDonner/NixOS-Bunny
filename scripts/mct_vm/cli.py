from __future__ import annotations

import sys

from .assignments import edit_assignments
from .cleanup import cleanup_rollout
from .config import CONFIG_PATH, AppConfig, load_config, print_run_controls
from .csv_model import validate_identities
from .golden import build_golden, finalize_golden
from .images import build_rollout_images
from .manual_golden import manual_golden
from .vm_build import build_vms
from .learning_path import forgejo_origin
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


SSH_SETUP_COMMANDS = {"build-golden", "finalize-golden", "build-vms"}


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
COMMANDS = set(PIPELINE) | set(RESET_COMMANDS) | {"edit-assignments", "cleanup-rollout"}


def _short_usage() -> None:
    print("Usage: ./scripts/mct-vm.py <command>")
    print("\nConfiguration:\n  edit-assignments\n  check-config")
    print("\nBuild and deployment pipeline:\n  " + "\n  ".join(PIPELINE[1:]))
    print("\nWindows exam cleanup:\n  cleanup-rollout")
    print("\nReset commands:\n  " + "\n  ".join(RESET_COMMANDS))
    print(f"All settings and command documentation are in {CONFIG_PATH}.")


def _config_check(cfg: AppConfig) -> int:
    classroom, lockdown = validate_identities(cfg)
    active = (classroom if cfg.mode == "classroom" else lockdown).active_rows()
    warnings = validate_windows_rows(
        classroom.active_rows() + lockdown.active_rows(),
        domain=cfg.rollout_windows_domain, root=cfg.rollout_windows_vm_directory,
        command="check-config", required=False,
    )
    build = active_build_rows(cfg)
    deploy = select_rows(active, include=cfg.run.rollout_include, exclude=cfg.run.rollout_exclude)
    print("config.toml and assignment identities OK")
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
    print(f"  student home content    : {cfg.student_home_content or '(none)'}")
    print(f"  Bunny bootstrap repo    : {cfg.nixos_bunny_bootstrap_repo}")
    print(f"  preparation host key    : {cfg.preparation_host_key}")
    print(f"  Bunny setup public key  : {cfg.provisioning_public_key}")
    print(f"  browser start page      : {cfg.browser_start_page}")
    print(f"  active host prefix      : {cfg.host_prefix}")
    print(f"  lockdown source         : {cfg.lockdown_source}")
    print(f"  learning path            : {cfg.learning_path}")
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
    if cfg.mode == "classroom":
        devices = validate_private_devices(cfg)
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
    if cfg.student_home_content is not None and not cfg.student_home_content.is_dir():
        print(f"WARN: student_home_content is not a directory: {cfg.student_home_content}")
    if cfg.mode == "lockdown":
        for course in sorted({row.raw["course"] for row in build}):
            repo = cfg.exam_source(course)
            if not (repo / ".git").exists():
                print(f"WARN: configured lockdown repo is not currently available: {repo}")

    try:
        print(f"  learning path origin     : {forgejo_origin(cfg.learning_path, cfg.forgejo_host)}")
    except (FileNotFoundError, ValueError) as exc:
        print(f"WARN: {exc}")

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
        cfg = load_config()
        command = args[0]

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
        result = handlers[command](cfg)
        if result == 0 and not cfg.run.dry_run:
            _print_next_step(command, cfg)
        return result

    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
