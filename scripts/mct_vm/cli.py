from __future__ import annotations

import sys

from .config import CONFIG_PATH, AppConfig, load_config, print_run_controls
from .csv_model import read_rollout_csv
from .golden import build_golden, finalize_golden
from .images import build_rollout_images
from .manual_golden import manual_golden
from .vm_build import build_vms
from .learning_path import forgejo_origin
from .nixgen import generate_hosts
from .reset import (
    reset_finalized_golden,
    reset_golden,
    reset_rollout_images,
    reset_vms,
)
from .rollout import rollout_images
from .private_devices import validate_private_devices
from .runtime import verify_provisioning_key_pair
from .stage import stage_rollout


SSH_SETUP_COMMANDS = {"build-golden", "finalize-golden", "build-vms"}


PIPELINE = (
    "config-check",
    "generate-hosts",
    "build-golden",
    "manual-golden",
    "finalize-golden",
    "build-vms",
    "build-rollout-images",
    "stage-rollout",
    "rollout",
)

COMMANDS = set(PIPELINE) | {
    "reset-golden",
    "reset-finalized-golden",
    "reset-vms",
    "reset-rollout-images",
}


def _short_usage() -> None:
    print("Usage: ./scripts/mct-vm.py <command>")
    print("Commands: " + ", ".join(sorted(COMMANDS)))
    print(f"All settings and command documentation are in {CONFIG_PATH}.")


def _config_check(cfg: AppConfig) -> int:
    print("config.toml OK")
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
    print(f"  generated hosts         : {cfg.generated_hosts_dir}")
    print(f"  logs                    : {cfg.logs_dir}")
    print(f"  student home content    : {cfg.student_home_content or '(none)'}")
    print(f"  Bunny bootstrap repo    : {cfg.nixos_bunny_bootstrap_repo}")
    print(f"  preparation host key    : {cfg.preparation_host_key}")
    print(f"  Bunny setup public key  : {cfg.provisioning_public_key}")
    print(f"  browser start page      : {cfg.browser_start_page}")
    print(f"  active host prefix      : {cfg.host_prefix}")
    print(f"  lockdown source         : {cfg.lockdown_source}")
    print(f"  learning path            : {cfg.learning_path}")
    print(f"  rollout image source    : {cfg.rollout_prepared_images_dir}")
    print(f"  rollout staging dir     : {cfg.rollout_staging_dir or '(not configured)'}")
    print(f"  Windows VM directory    : {cfg.rollout_windows_vm_directory}")

    if not cfg.assignments_file.is_file():
        print(f"WARN: active assignments file does not exist: {cfg.assignments_file}")
    if not cfg.classroom_assignments.is_file():
        print(f"WARN: classroom host identity source does not exist: {cfg.classroom_assignments}")
    if cfg.mode == "classroom":
        devices = validate_private_devices(cfg)
        counts: dict[str, int] = {}
        for device in devices:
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
        rows = read_rollout_csv(cfg.lockdown_assignments, host_prefix=cfg.lockdown_prefix).active_rows()
        for course in sorted({row.raw["course"] for row in rows}):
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
        "generate-hosts": " (after committing and publishing any changes)",
        "manual-golden": " (after completing the manual work and shutting down the VM)",
    }.get(command, "")
    print(f"\nNext step{context}:")
    print(f"  ./scripts/mct-vm.py {next_step}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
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

        if command != "config-check":
            print(f"Mode: {cfg.mode}")
            print(f"Architecture: {cfg.arch}")
            print_run_controls(cfg)

        handlers = {
            "config-check": _config_check,
            "generate-hosts": generate_hosts,
            "build-golden": build_golden,
            "manual-golden": manual_golden,
            "finalize-golden": finalize_golden,
            "build-vms": build_vms,
            "build-rollout-images": build_rollout_images,
            "stage-rollout": stage_rollout,
            "rollout": rollout_images,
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
