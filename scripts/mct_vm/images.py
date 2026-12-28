from __future__ import annotations

import subprocess
from pathlib import Path

from .artifacts import image_artifacts, pair_state, verify_checksum_sidecar, write_checksum_sidecar
from .config import AppConfig
from .csv_model import CsvRow, read_rollout_csv, require_fields
from .private_devices import active_build_rows, validate_private_devices
from .runtime import need_cmd, check_ssh_port_free
from .provenance import require_vm, require_export, vm_record_path, write_record


def warn(message: str) -> None:
    print(f"WARN:  {message}")


def _prepare_output_pair(*, image: Path, sidecar: Path, label: str, dry_run: bool) -> bool:
    """Return True when a valid finished compressed artifact already exists."""
    state = pair_state(image, sidecar)
    if state == "complete":
        sha = verify_checksum_sidecar(image, sidecar)
        print(f"{label} already complete; skip (sha256={sha})")
        return True

    # The checksum sidecar is the commit record. A lone image or sidecar is an
    # interrupted build and must not be mistaken for a finished artifact.
    if state == "partial":
        if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in (image, sidecar)):
            raise RuntimeError(f"{label}: expected regular compressed output files")
        print(f"{label} removing incomplete compressed output")
        if not dry_run:
            image.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
    return False


def _publish_zstd(*, source: Path, building: Path, final: Path, sidecar: Path, label: str) -> None:
    building.unlink(missing_ok=True)
    print(f"{label} compressing {source.name} -> {final.name}")
    subprocess.run(["zstd", "-T0", str(source), "-o", str(building)], check=True)
    if not building.is_file():
        raise FileNotFoundError(f"Compression did not create {building}")

    building.replace(final)
    sha = write_checksum_sidecar(final)
    verify_checksum_sidecar(final, sidecar)
    print(f"{label} complete (sha256={sha})")


def _build_vmdk_zst(cfg: AppConfig, row: CsvRow) -> None:
    artifacts = image_artifacts(row.vm)
    qcow2 = artifacts.qcow2(cfg.vm_artifacts_dir)
    vmdk_tmp = artifacts.building_vmdk(cfg.vm_artifacts_dir)
    zst_tmp = artifacts.building_compressed(cfg.vm_artifacts_dir)
    zst = artifacts.compressed(cfg.vm_artifacts_dir)
    sidecar = artifacts.checksum(cfg.vm_artifacts_dir)
    label = f"[{row.vm}] VMDK.ZST"

    if _prepare_output_pair(
        image=zst,
        sidecar=sidecar,
        label=label,
        dry_run=cfg.run.dry_run,
    ):
        return

    print(f"[{row.vm}] {qcow2.name} -> {zst.name} + {sidecar.name}")
    if cfg.run.dry_run:
        return

    vmdk_tmp.unlink(missing_ok=True)
    zst_tmp.unlink(missing_ok=True)
    print(f"[{row.vm}] converting QCOW2 -> temporary VMDK")
    subprocess.run(
        [
            "qemu-img",
            "convert",
            "-p",
            "-f",
            "qcow2",
            "-O",
            "vmdk",
            "-o",
            "subformat=monolithicSparse",
            str(qcow2),
            str(vmdk_tmp),
        ],
        check=True,
    )
    _publish_zstd(
        source=vmdk_tmp,
        building=zst_tmp,
        final=zst,
        sidecar=sidecar,
        label=label,
    )
    vmdk_tmp.unlink(missing_ok=True)


def _build_qcow2_zst(cfg: AppConfig, row: CsvRow) -> None:
    artifacts = image_artifacts(row.vm)
    qcow2 = artifacts.qcow2(cfg.vm_artifacts_dir)
    zst_tmp = artifacts.building_compressed_qcow2(cfg.vm_artifacts_dir)
    zst = artifacts.compressed_qcow2(cfg.vm_artifacts_dir)
    sidecar = artifacts.compressed_qcow2_checksum(cfg.vm_artifacts_dir)
    label = f"[{row.vm}] QCOW2.ZST"

    if _prepare_output_pair(
        image=zst,
        sidecar=sidecar,
        label=label,
        dry_run=cfg.run.dry_run,
    ):
        return

    print(f"[{row.vm}] {qcow2.name} -> {zst.name} + {sidecar.name}")
    if cfg.run.dry_run:
        return

    _publish_zstd(
        source=qcow2,
        building=zst_tmp,
        final=zst,
        sidecar=sidecar,
        label=label,
    )


def build_rollout_images(cfg: AppConfig) -> int:
    doc = read_rollout_csv(cfg.assignments_file, host_prefix=cfg.host_prefix)
    devices = validate_private_devices(cfg, doc) if cfg.mode == "classroom" else []
    rows = active_build_rows(cfg, doc, devices=devices)
    if not rows:
        source = cfg.build_selection_file
        warn(f"No VMs selected from {source}")
        return 0

    records = {}
    for row in rows:
        require_fields(row, ["vm"], command="build-rollout-images")
        artifacts = image_artifacts(row.vm)
        qcow2 = artifacts.qcow2(cfg.vm_artifacts_dir)
        vars_file = artifacts.vars(cfg.vm_artifacts_dir)

        state = pair_state(qcow2, vars_file)
        if state == "partial":
            raise RuntimeError(
                f"Inconsistent finished VM artifacts for {row.vm}: expected QCOW2 and UEFI state together. "
                "Run reset-vms to rebuild this VM cleanly."
            )
        if state == "missing":
            raise FileNotFoundError(
                f"Missing finished VM for {row.vm}: {qcow2}. Run build-vms first."
            )
        records[row.vm] = require_vm(cfg, row)


    if not cfg.run.dry_run:
        check_ssh_port_free()
        need_cmd("zstd")
        need_cmd("qemu-img")

    def export(row, image, sidecar, build):
        record = records[row.vm]
        previous = pair_state(image, sidecar)
        if previous == "complete":
            require_export(record, image, verify_checksum_sidecar(image, sidecar))
        build(cfg, row)
        if not cfg.run.dry_run:
            record.setdefault("exports", {})[image.name] = verify_checksum_sidecar(image, sidecar)
            write_record(vm_record_path(cfg.vm_artifacts_dir, row.vm), record)

    # Export every selected VM as VMDK.ZST on its configured architecture.
    for row in rows:
        artifact = image_artifacts(row.vm)
        export(row, artifact.compressed(cfg.vm_artifacts_dir), artifact.checksum(cfg.vm_artifacts_dir), _build_vmdk_zst)

    # Private Linux machines use QCOW2 directly. Build the additional packed
    # QCOW2 only for students whose private-device profile asks for it.
    if cfg.mode == "classroom" and cfg.arch == "amd64":
        linux_private_vms = {
            device.vm
            for device in devices
            if device.profile == "linux-amd64"
        }
        for row in rows:
            if row.vm in linux_private_vms:
                artifact = image_artifacts(row.vm)
                export(row, artifact.compressed_qcow2(cfg.vm_artifacts_dir), artifact.compressed_qcow2_checksum(cfg.vm_artifacts_dir), _build_qcow2_zst)

    return 0
