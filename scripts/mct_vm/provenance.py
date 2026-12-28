"""Small commit records for mutable image artifacts, using Nix and Git identities."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from .config import AppConfig
from .csv_model import CsvRow


def write_record(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=path.name + ".", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def read_record(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing provenance record: {path}. Create a new image lineage or explicitly reset the affected artifacts.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid provenance record: {path}")
    return data


def golden_record_path(image: Path) -> Path:
    return image.with_suffix(".build.json")


def new_golden_record(cfg: AppConfig, revision: str, build: dict) -> dict:
    return {
        "generation": str(uuid4()), "arch": cfg.arch, "revision": revision,
        "image": build, "bootstrap_repo": cfg.nixos_bunny_bootstrap_repo,
        "disk_size_gib": cfg.image_disk_size_gib,
        "overlays": [repo.name for repo in cfg.selected_repositories("golden")],
    }


def finalized_golden(cfg: AppConfig) -> dict:
    record = read_record(golden_record_path(cfg.golden_finalized_image))
    if (record.get("arch") != cfg.arch or not record.get("generation")
            or record.get("bootstrap_repo") != cfg.nixos_bunny_bootstrap_repo):
        raise ValueError(f"Golden architecture or bootstrap source differs: {cfg.golden_finalized_image}")
    return record


def vm_record_path(directory: Path, vm: str) -> Path:
    return directory / f"{vm}.build.json"


def identity(row: CsvRow) -> dict:
    return {key: row.raw[key].strip() for key in ("vm", "course", "forgejo", "full_name", "email")}


def require_same(actual: dict, expected: dict, *, label: str) -> None:
    changed = sorted(key for key in set(actual) | set(expected)
                     if actual.get(key) != expected.get(key))
    if changed:
        raise ValueError(f"{label}: provenance differs ({', '.join(changed)}); explicitly reset/rebuild the affected artifacts.")


def require_vm(cfg: AppConfig, row: CsvRow, *, arch: str | None = None) -> dict:
    arch = arch or cfg.arch
    directory = cfg.vm_artifacts_dir_for(arch)
    record = read_record(vm_record_path(directory, row.vm))
    inputs = record["inputs"]
    require_same({key: inputs[key] for key in ("arch", "mode", "student")},
                 {"arch": arch, "mode": cfg.mode, "student": identity(row)}, label=row.vm)
    # A reset of the finalized Golden must never make outputs from the old generation current.
    golden = read_record(golden_record_path(directory.with_name(directory.name + ".finalized.qcow2")))
    if inputs["golden_generation"] != golden["generation"]:
        raise ValueError(f"{row.vm}: Golden generation differs; reset-vms")
    return record


def require_export(record: dict, image: Path, sha: str) -> None:
    if record.get("exports", {}).get(image.name) != sha:
        raise ValueError(f"Export provenance differs for {image}; reset-rollout-images and rebuild")
