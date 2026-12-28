from __future__ import annotations

import sys
from contextlib import contextmanager, nullcontext
from functools import cache
from pathlib import Path
import os
import tempfile

from .assignments import edit_assignments
from .cleanup import cleanup_rollout
from .config import CONFIG_DIR, load_golden, load_vms, load_stage, load_staged, print_run_controls, combine_inventory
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
from .stage import export_selection, stage_rollout, validate_staging_destination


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
    print(f"Settings: golden.toml, vms.toml and rollout.toml in {CONFIG_DIR}.")


def _config_check(cfg) -> int:
    # Deliberately the only administrative command checking all three stages.
    golden, rollout = load_golden(), load_stage()
    combine_inventory(golden, cfg)
    classroom, lockdown = validate_identities(cfg)
    doc = classroom if cfg.mode == "classroom" else lockdown
    warnings = validate_windows_rows(
        classroom.active_rows() + lockdown.active_rows(),
        domain=rollout.rollout_windows_domain, root=rollout.rollout_windows_vm_directory,
        command="check-config", required=False,
    )
    devices = validate_private_devices(cfg, classroom) if cfg.mode == "classroom" else None
    print("Phase configs and assignment identities OK")
    print(f"  Golden                  : {golden.golden_image}")
    print(f"  Selected Golden lineages: {cfg.golden_refs}")
    print(f"  SSD source manifests    : {rollout.sources}")
    print(f"  SSD mount point         : {rollout.rollout_mount_point}")
    print(f"  SSD staging root        : {rollout.rollout_staging_dir}")
    print(f"  Windows VM directory    : {rollout.rollout_windows_vm_directory}")
    print(f"  Windows domain          : {rollout.rollout_windows_domain}")
    for ref in cfg.golden_refs:
        lineage = cfg.for_lineage(ref)
        rows = active_build_rows(lineage, doc, devices=devices)
        print(f"  {ref}: Build selection: {len(rows)} VM(s) ({', '.join(row.vm for row in rows) or 'none'})")
    try:
        validate_staging_destination(rollout)
    except ValueError as exc:
        print(f"WARN: {exc}")
    try:
        _, export_doc, exported = export_selection(rollout, documents={
            (classroom.path, cfg.classroom_prefix): classroom,
            (lockdown.path, cfg.lockdown_prefix): lockdown,
        })
    except FileNotFoundError as exc:
        print(f"  Rollout selection       : unavailable ({exc})")
    else:
        deploy = select_rows(export_doc.active_rows(), include=rollout.run.rollout_include,
                             exclude=rollout.run.rollout_exclude)
        names = {row.vm for row in exported}
        missing = {row.vm for row in deploy} - names
        print(f"  SSD export selection    : {len(exported)} VM(s) ({', '.join(row.vm for row in exported)})")
        if missing:
            print(f"  Rollout selection       : invalid; requested VMs not exported: {', '.join(sorted(missing))}")
        else:
            print(f"  Rollout selection       : {len(deploy)} VM(s) ({', '.join(row.vm for row in deploy) or 'none'})")
        if export_doc is not classroom and export_doc is not lockdown:
            warnings.extend(validate_windows_rows(
                exported, domain=rollout.rollout_windows_domain, root=rollout.rollout_windows_vm_directory,
                command="check-config (export)", required=False,
            ))
    for warning in warnings:
        print(f"WARN: {warning}")
    for stage_cfg in (golden, cfg):
        verify_provisioning_key_pair(private_key=stage_cfg.preparation_host_key,
                                     public_key=stage_cfg.provisioning_public_key)
        for repo in stage_cfg.repositories.values():
            if not repo.path.is_dir():
                print(f"WARN: missing repository: {repo.path}")
        print_run_controls(stage_cfg)
    print_run_controls(rollout)
    return 0


def _print_next_step(command: str, cfg) -> None:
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
                 "stage" if command == "stage-rollout" else "vms")
        cfg = {"staged": load_staged, "golden": load_golden, "stage": load_stage, "vms": load_vms}[phase]()

        if command in SSH_SETUP_COMMANDS:
            verify_provisioning_key_pair(
                private_key=cfg.preparation_host_key,
                public_key=cfg.provisioning_public_key,
            )

        if command != "check-config":
            if hasattr(cfg, "mode"):
                print(f"Mode: {cfg.mode}")
            if hasattr(cfg, "arch"):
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
            configs = [cfg.for_lineage(ref) for ref in cfg.golden_refs] if command in {"build-vms", "build-rollout-images", "reset-vms", "reset-rollout-images"} and getattr(cfg, "golden_refs", ()) else [cfg]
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
