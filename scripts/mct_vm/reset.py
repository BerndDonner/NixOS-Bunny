from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

from .artifacts import image_artifacts, pair_state
from .config import GoldenConfig, VmConfig, ImageConfig
from .csv_model import require_fields
from .golden import ensure_no_live_golden_session
from .private_devices import active_build_rows
from .provenance import golden_record_path, vm_record_path, read_record, write_record


def _selected_vms(cfg: VmConfig) -> list[str]:
    rows = active_build_rows(cfg)
    for row in rows:
        require_fields(row, ["vm"], command="reset")
    return [row.vm for row in rows]


def _remove(paths: list[Path] | tuple[Path, ...], *, dry_run: bool) -> None:
    for path in paths:
        if not path.exists():
            continue
        if dry_run:
            print(f"Would remove {path}")
        else:
            path.unlink()
            print(f"Removed {path}")


def _remove_vm_family(cfg: VmConfig, *, vms: list[str], include_vm: bool) -> None:
    if not cfg.run.dry_run:
        (cfg.vm_artifacts_dir / f"{cfg.mode}.rollout.json").unlink(missing_ok=True)
    for vm in vms:
        artifacts = image_artifacts(vm)
        paths: list[Path] = []
        if include_vm:
            paths.extend(artifacts.vm_paths(cfg.vm_artifacts_dir))
            paths.append(vm_record_path(cfg.vm_artifacts_dir, vm))
        elif not cfg.run.dry_run:
            record_path = vm_record_path(cfg.vm_artifacts_dir, vm)
            if record_path.is_file():
                record = read_record(record_path)
                record.pop("exports", None)
                write_record(record_path, record)
        paths.extend(artifacts.rollout_paths(cfg.vm_artifacts_dir))
        _remove(paths, dry_run=cfg.run.dry_run)


def _remove_all_downstream(cfg: ImageConfig) -> None:
    # Every derived VM artifact for one golden lineage lives below one
    # dedicated directory. Resetting that golden must never touch another
    # lineage that happens to contain VMs with the same hostnames.
    tree = cfg.vm_artifacts_dir
    if not tree.exists():
        return
    if cfg.run.dry_run:
        print(f"Would remove derived VM artifact tree {tree}")
    else:
        shutil.rmtree(tree)
        print(f"Removed derived VM artifact tree {tree}")


def reset_rollout_images(cfg: VmConfig) -> int:
    ensure_no_live_golden_session()
    vms = _selected_vms(cfg)
    if not vms:
        source = cfg.build_selection_file
        print(f"WARN: no VMs selected from {source}")
        return 0
    print(f"Reset rollout images for mode={cfg.mode}: {', '.join(vms)}")
    _remove_vm_family(cfg, vms=vms, include_vm=False)
    print("Nothing was rebuilt. Run `./scripts/mct-vm.py build-rollout-images` when ready.")
    return 0


def reset_vms(cfg: VmConfig) -> int:
    ensure_no_live_golden_session()
    vms = _selected_vms(cfg)
    if not vms:
        source = cfg.build_selection_file
        print(f"WARN: no VMs selected from {source}")
        return 0
    print(f"Reset built VMs for mode={cfg.mode}: {', '.join(vms)}")
    _remove_vm_family(cfg, vms=vms, include_vm=True)
    print("Nothing was rebuilt. Run `./scripts/mct-vm.py build-vms` when ready.")
    return 0


def reset_finalized_golden(cfg: GoldenConfig) -> int:
    ensure_no_live_golden_session()
    if pair_state(cfg.golden_image, cfg.golden_vars) != "complete":
        raise RuntimeError(
            "reset-finalized-golden requires the protected manual golden image + UEFI state to exist. "
            "Refusing to delete the finalized fallback when its source is missing."
        )
    print("Reset finalized golden and all derived VM/rollout artifacts.")
    _remove(
        [
            cfg.golden_preparing_image,
            cfg.golden_preparing_vars,
            cfg.golden_finalizing_image,
            cfg.golden_finalizing_vars,
            cfg.golden_finalized_image,
            cfg.golden_finalized_vars,
            golden_record_path(cfg.golden_finalized_image),
        ],
        dry_run=cfg.run.dry_run,
    )
    _remove_all_downstream(cfg)
    print("Protected manual golden was kept.")
    print("Nothing was rebuilt. Run `./scripts/mct-vm.py finalize-golden` when ready.")
    return 0


def reset_golden(cfg: GoldenConfig) -> int:
    ensure_no_live_golden_session()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = cfg.vm_images_dir / "backups" / cfg.golden_image.stem / stamp

    valuable = [
        cfg.golden_image,
        cfg.golden_vars,
        cfg.golden_building_image,
        cfg.golden_building_vars,
        golden_record_path(cfg.golden_image),
    ]
    existing_valuable = [path for path in valuable if path.exists()]
    if not existing_valuable:
        # If the protected manual source was lost, keep the finalized image as a
        # last-resort recovery point instead of deleting the only usable golden.
        existing_valuable = [
            path for path in (cfg.golden_finalized_image, cfg.golden_finalized_vars) if path.exists()
        ]

    print("Reset complete golden workflow.")
    if existing_valuable:
        print(f"Manual/in-progress golden artifacts will be backed up to: {backup_dir}")
        for path in existing_valuable:
            print(f"  {path.name}")
    else:
        print("No manual/in-progress golden artifact exists to back up.")

    if cfg.run.dry_run:
        for path in existing_valuable:
            print(f"Would move {path} -> {backup_dir / path.name}")
    else:
        if existing_valuable:
            backup_dir.mkdir(parents=True, exist_ok=False)
            for path in existing_valuable:
                shutil.move(str(path), str(backup_dir / path.name))
                print(f"Backed up {path.name}")

    _remove(
        [
            cfg.golden_preparing_image,
            cfg.golden_preparing_vars,
            cfg.golden_finalizing_image,
            cfg.golden_finalizing_vars,
            cfg.golden_finalized_image,
            cfg.golden_finalized_vars,
            golden_record_path(cfg.golden_finalized_image),
        ],
        dry_run=cfg.run.dry_run,
    )
    _remove_all_downstream(cfg)
    print("Nothing was rebuilt. Run `./scripts/mct-vm.py build-golden` when ready.")
    return 0
