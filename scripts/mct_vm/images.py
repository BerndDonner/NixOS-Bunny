from __future__ import annotations

import subprocess
from pathlib import Path

from .artifacts import image_artifacts, pair_state, verify_checksum_sidecar, write_checksum_sidecar
from .config import VmConfig
from .csv_model import CsvRow, read_rollout_csv, require_fields
from .private_devices import active_build_rows, validate_private_devices
from .runtime import need_cmd, check_ssh_port_free
from .provenance import require_vm, require_export, vm_record_path, write_record


def warn(message: str) -> None:
    print(f"WARN:  {message}")


def _prepare_output_pair(*, image: Path, sidecar: Path, label: str, dry_run: bool) -> str | None:
    """Return the verified digest of an existing complete pair, or None."""
    state = pair_state(image, sidecar)
    if state == "complete":
        sha = verify_checksum_sidecar(image, sidecar)
        print(f"{label} already complete; skip (sha256={sha})")
        return sha

    # The checksum sidecar is the commit record. A lone image or sidecar is an
    # interrupted build and must not be mistaken for a finished artifact.
    if state == "partial":
        if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in (image, sidecar)):
            raise RuntimeError(f"{label}: expected regular compressed output files")
        print(f"{label} removing incomplete compressed output")
        if not dry_run:
            image.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
    return None


def _publish_zstd(*, source: Path, building: Path, final: Path, label: str) -> str:
    building.unlink(missing_ok=True)
    print(f"{label} compressing {source.name} -> {final.name}")
    subprocess.run(["zstd", "-T0", str(source), "-o", str(building)], check=True)
    if not building.is_file():
        raise FileNotFoundError(f"Compression did not create {building}")

    building.replace(final)
    sha = write_checksum_sidecar(final)
    print(f"{label} complete (sha256={sha})")
    return sha


def _build_vmdk_zst(cfg: VmConfig, row: CsvRow, record: dict) -> str | None:
    artifacts = image_artifacts(row.vm)
    qcow2 = artifacts.qcow2(cfg.vm_artifacts_dir)
    vmdk_tmp = artifacts.building_vmdk(cfg.vm_artifacts_dir)
    zst_tmp = artifacts.building_compressed(cfg.vm_artifacts_dir)
    zst = artifacts.compressed(cfg.vm_artifacts_dir)
    sidecar = artifacts.checksum(cfg.vm_artifacts_dir)
    label = f"[{row.vm}] VMDK.ZST"

    sha = _prepare_output_pair(
        image=zst,
        sidecar=sidecar,
        label=label,
        dry_run=cfg.run.dry_run,
    )
    if sha is not None:
        require_export(record, zst, sha)
        return sha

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
    sha = _publish_zstd(
        source=vmdk_tmp,
        building=zst_tmp,
        final=zst,
        label=label,
    )
    vmdk_tmp.unlink(missing_ok=True)
    return sha


def _build_qcow2_zst(cfg: VmConfig, row: CsvRow, record: dict) -> str | None:
    artifacts = image_artifacts(row.vm)
    qcow2 = artifacts.qcow2(cfg.vm_artifacts_dir)
    zst_tmp = artifacts.building_compressed_qcow2(cfg.vm_artifacts_dir)
    zst = artifacts.compressed_qcow2(cfg.vm_artifacts_dir)
    sidecar = artifacts.compressed_qcow2_checksum(cfg.vm_artifacts_dir)
    label = f"[{row.vm}] QCOW2.ZST"

    sha = _prepare_output_pair(
        image=zst,
        sidecar=sidecar,
        label=label,
        dry_run=cfg.run.dry_run,
    )
    if sha is not None:
        require_export(record, zst, sha)
        return sha

    print(f"[{row.vm}] {qcow2.name} -> {zst.name} + {sidecar.name}")
    if cfg.run.dry_run:
        return

    sha = _publish_zstd(
        source=qcow2,
        building=zst_tmp,
        final=zst,
        label=label,
    )
    return sha


def build_rollout_images(cfg: VmConfig) -> int:
    doc = read_rollout_csv(cfg.assignments_file, host_prefix=cfg.host_prefix)
    devices = validate_private_devices(cfg, doc) if cfg.mode == "classroom" else []
    rows = active_build_rows(cfg, doc, devices=devices)
    manifest = cfg.vm_artifacts_dir / f"{cfg.mode}.rollout.json"
    if not rows:
        source = cfg.build_selection_file
        warn(f"No VMs selected from {source}; no export selection")
        if not cfg.run.dry_run:
            manifest.unlink(missing_ok=True)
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
        records[row.vm] = require_vm(cfg.vm_artifacts_dir, row, arch=cfg.arch, mode=cfg.mode)


    if not cfg.run.dry_run:
        check_ssh_port_free()
        need_cmd("zstd")
        need_cmd("qemu-img")
        manifest.unlink(missing_ok=True)

    exported = {}

    def export(row, image, build):
        record = records[row.vm]
        sha = build(cfg, row, record)
        if not cfg.run.dry_run:
            record.setdefault("exports", {})[image.name] = sha
            write_record(vm_record_path(cfg.vm_artifacts_dir, row.vm), record)
            exported.setdefault(row.vm, {})[image.name] = sha

    # Export every selected VM as VMDK.ZST on its configured architecture.
    for row in rows:
        artifact = image_artifacts(row.vm)
        export(row, artifact.compressed(cfg.vm_artifacts_dir), _build_vmdk_zst)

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
                export(row, artifact.compressed_qcow2(cfg.vm_artifacts_dir), _build_qcow2_zst)

    if not cfg.run.dry_run:
        # Publish one selected, complete export set. PC mappings can still be
        # edited in the encrypted assignment document or the staged SSD CSV.
        write_record(manifest, {
            "arch": cfg.arch, "mode": cfg.mode, "host_prefix": cfg.host_prefix,
            "assignments": str(cfg.assignments_file),
            "golden_generation": records[rows[0].vm]["inputs"]["golden_generation"],
            "images": exported,
            "private": [{"vm": device.vm, "profile": device.profile}
                        for device in devices if device.vm in exported],
        })
        print(f"Completed export selection: {manifest}")
    return 0
