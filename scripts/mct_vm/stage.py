from __future__ import annotations

import csv
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .artifacts import image_artifacts, verify_checksum_sidecar
from .config import AppConfig, REPO_ROOT, SCRIPTS_ROOT
from .csv_model import CsvDocument, CsvRow, require_fields, validate_identities
from .private_devices import PrivateDevice, validate_private_devices
from .selection import select_rows
from .windows_acl import validate_windows_rows


@dataclass(frozen=True)
class StagedImage:
    vm: str
    image: Path
    sidecar: Path
    sha256: str


@dataclass(frozen=True)
class PrivateStagedImage:
    device: PrivateDevice
    student: CsvRow
    arch: str
    image: Path
    sidecar: Path
    sha256: str


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_destination(destination: Path) -> None:
    dest = destination.resolve()
    repo = REPO_ROOT.resolve()
    home = Path.home().resolve()

    if dest == Path(dest.anchor):
        raise ValueError(f"Refusing to stage into filesystem root: {dest}")
    if dest == home:
        raise ValueError(f"Refusing to stage directly into the home directory: {dest}")
    if _is_within(dest, repo) or _is_within(repo, dest):
        raise ValueError(
            "Rollout staging directory must be separate from the NixOS-Bunny working tree: "
            f"{dest}"
        )


# The Windows entry point imports the complete mct_vm package. List its
# modules explicitly, rather than copying the development working tree.
DEPLOYMENT_FILES = (
    "scripts/mct-vm.py",
    "scripts/cleanup-legacy.py",
    "scripts/config/config.toml",
    "scripts/tools/zstd.exe",
    "doc/README_rollout.md",
    "doc/README_cleanup_legacy.md",
    *(f"scripts/mct_vm/{name}" for name in (
        "__init__.py", "artifacts.py", "assignments.py", "cli.py", "config.py",
        "csv_model.py", "emergency_acl.py", "golden.py", "images.py", "learning_path.py",
        "manual_golden.py", "private_devices.py", "reset.py", "rollout.py",
        "runtime.py", "selection.py", "stage.py", "vm_build.py",
        "windows_acl.py", "windows_acl.ps1", "windows_security.cs", "windows_task.ps1",
    )),
)
_STAGED_DIRS = {"scripts", "doc", "images", "private", "logs"}
_STAMP = "ROLLOUT-STAGED.txt"
_IMAGE_NAME = re.compile(r"[a-z][a-z0-9-]*[0-9]{2}(?:-lockdown)?\.(?:vmdk|qcow2)\.zst(?:\.sha256)?")


def _validate_medium_layout(destination: Path) -> None:
    if not destination.exists():
        return
    for entry in destination.iterdir():
        if entry.is_symlink() or not (
            (entry.name in _STAGED_DIRS and entry.is_dir())
            or (entry.name == _STAMP and entry.is_file())
        ):
            raise ValueError(f"Unexpected staging entry: {entry}. Use a clean dedicated staging directory.")
    image_dir = destination / "images"
    if image_dir.exists():
        for entry in image_dir.iterdir():
            if entry.is_symlink() or not entry.is_file() or not _IMAGE_NAME.fullmatch(entry.name):
                raise ValueError(f"Unexpected image entry: {entry}. Use a clean dedicated staging directory.")


def _deployment_sources() -> list[tuple[Path, Path]]:
    sources = []
    for name in DEPLOYMENT_FILES:
        relative = Path(name)
        source = REPO_ROOT / relative
        if not source.is_file() or source.is_symlink() or not _is_within(source.resolve(), REPO_ROOT.resolve()):
            raise ValueError(f"Missing or unsafe deployment file: {source}")
        sources.append((source, relative))
    return sources


def _copy_deployment_files(destination: Path, sources: list[tuple[Path, Path]]) -> None:
    # Replace managed directories, never merge old modules or docs into them.
    for name in ("scripts", "doc"):
        directory = destination / name
        if directory.exists():
            shutil.rmtree(directory)
    for source, relative in sources:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def validate_staged_medium(cfg: AppConfig, active_rows: list[CsvRow], rollout_rows: list[CsvRow]) -> None:
    """Require a completed stage containing the entire requested rollout."""
    stamp = REPO_ROOT / _STAMP
    hint = "Run stage-rollout again on the preparation host."
    if not stamp.is_file() or stamp.is_symlink():
        raise ValueError(f"Missing rollout completion marker: {stamp}. {hint}")
    lines = stamp.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "NixOS-Bunny rollout medium":
        raise ValueError(f"Invalid rollout completion marker: {stamp}. {hint}")
    fields = {}
    for line in lines[1:]:
        if not line:
            continue
        key, sep, value = line.partition("=")
        if not sep or not key or key in fields:
            raise ValueError(f"Invalid rollout completion marker: {stamp}. {hint}")
        fields[key] = value
    names = fields.get("school_vms", "").split(",")
    staged_vms = set(names)
    active_vms = {row.vm for row in active_rows}
    expected = {"mode": cfg.mode, "school_arch": "amd64", "school_images": str(len(names))}
    if (not all(names) or len(names) != len(staged_vms) or not staged_vms <= active_vms
            or any(fields.get(key) != value for key, value in expected.items())):
        raise ValueError(f"Invalid staged school VM set in completion marker: {stamp}. {hint}")
    image_dir = REPO_ROOT / "images"
    if cfg.rollout_prepared_images_dir != image_dir or not image_dir.is_dir() or image_dir.is_symlink():
        raise ValueError(f"Expected the staged school image directory: {image_dir}. {hint}")
    wanted = {name for vm in staged_vms for name in (
        image_artifacts(vm).compressed_name, image_artifacts(vm).checksum_name,
    )}
    entries = list(image_dir.iterdir())
    if {entry.name for entry in entries} != wanted or any(
        not entry.is_file() or entry.is_symlink() for entry in entries
    ):
        raise ValueError(f"Incomplete or unexpected staged school image set: {image_dir}. {hint}")
    missing = {row.vm for row in rollout_rows} - staged_vms
    if missing:
        raise ValueError(f"Selected rollout VMs not staged: {', '.join(sorted(missing))}. {hint}")


def _artifact_dir(cfg: AppConfig, arch: str) -> Path:
    return cfg.vm_images_root / arch / cfg.golden_image.stem


def selected_stage_rows(cfg: AppConfig, rows: list[CsvRow]) -> list[CsvRow]:
    # The school medium is always amd64; build architecture does not narrow it.
    return select_rows(rows, include=cfg.run.vms_include, exclude=cfg.run.vms_exclude)


def _preflight_school_images(cfg: AppConfig, doc: CsvDocument) -> list[StagedImage]:
    rows = selected_stage_rows(cfg, doc.active_rows())
    if not rows:
        raise ValueError(f"No school VMs selected for staging in {cfg.assignments_file}")

    validate_windows_rows(rows, domain=cfg.rollout_windows_domain,
                          root=cfg.rollout_windows_vm_directory,
                          command="stage-rollout", required=True)
    source_dir = _artifact_dir(cfg, "amd64")
    staged: list[StagedImage] = []
    for row in rows:
        artifacts = image_artifacts(row.vm)
        image = artifacts.compressed(source_dir)
        sidecar = artifacts.checksum(source_dir)
        sha = verify_checksum_sidecar(image, sidecar)
        staged.append(StagedImage(row.vm, image, sidecar, sha))
    return staged


def _private_artifact(cfg: AppConfig, device: PrivateDevice) -> tuple[str, Path, Path]:
    artifacts = image_artifacts(device.vm)
    source_dir = _artifact_dir(cfg, device.arch)
    if device.artifact_format == "vmdk":
        return (
            device.arch,
            artifacts.compressed(source_dir),
            artifacts.checksum(source_dir),
        )
    if device.artifact_format == "qcow2":
        return (
            device.arch,
            artifacts.compressed_qcow2(source_dir),
            artifacts.compressed_qcow2_checksum(source_dir),
        )
    raise AssertionError(device.artifact_format)


def _preflight_private_images(cfg: AppConfig, classroom_doc: CsvDocument) -> list[PrivateStagedImage]:
    if cfg.mode != "classroom":
        return []

    devices = validate_private_devices(cfg)
    classroom = selected_stage_rows(cfg, classroom_doc.active_rows())
    rows_by_vm = {row.vm: row for row in classroom}

    result: list[PrivateStagedImage] = []
    for device in devices:
        if device.vm not in rows_by_vm:
            continue
        student = rows_by_vm[device.vm]
        require_fields(
            student,
            ["vm", "course", "forgejo", "full_name"],
            command="stage-rollout private",
        )
        arch, image, sidecar = _private_artifact(cfg, device)
        sha = verify_checksum_sidecar(image, sidecar)
        result.append(
            PrivateStagedImage(
                device=device,
                student=student,
                arch=arch,
                image=image,
                sidecar=sidecar,
                sha256=sha,
            )
        )
    return result


def _prepare_staged_config(config_path: Path) -> None:
    text = config_path.read_text(encoding="utf-8")

    text, count = re.subn(
        r'(?m)^staging_dir\s*=.*$',
        'staging_dir = ""',
        text,
    )
    if count != 1:
        raise RuntimeError(
            f"Expected exactly one staging_dir setting in staged config, found {count}: {config_path}"
        )

    text, count = re.subn(r'(?m)^prepared_images_dir\s*=.*$',
                         'prepared_images_dir = "images"', text)
    if count != 1:
        raise RuntimeError("Expected exactly one prepared_images_dir setting in staged config")

    # The root of the SSD is the Windows school rollout. It must always use the
    # amd64 lineage even if stage-rollout was invoked while the build config was
    # temporarily set to arm64.
    text, count = re.subn(
        r'(?m)^arch\s*=\s*"(?:amd64|arm64)"\s*$',
        'arch = "amd64"',
        text,
    )
    if count != 1:
        raise RuntimeError(
            f"Expected exactly one workflow arch setting in staged config, found {count}: {config_path}"
        )

    # On Windows the staged configuration refers to plaintext CSVs. No SOPS
    # binary or key is needed. The preparation-host config is unchanged.
    text, count = re.subn(r'(?m)^assignments\s*=\s*"rollout-(bunny|sharky)\.sops\.csv"\s*$',
                         r'assignments = "rollout-\1.csv"', text)
    if count != 2:
        raise RuntimeError("Expected two canonical encrypted assignment paths in staged config")
    config_path.write_text(text, encoding="utf-8")


def _safe_student_dir(row: CsvRow) -> str:
    forgejo = row.raw["forgejo"].strip()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", forgejo).strip("._-")
    if not slug:
        slug = "student"
    return f"{slug}-{row.vm}"


def _write_private_area(destination: Path, items: list[PrivateStagedImage]) -> None:
    private_root = destination / "private"
    if private_root.exists():
        shutil.rmtree(private_root)
    (private_root / "images" / "amd64").mkdir(parents=True, exist_ok=True)
    (private_root / "images" / "arm64").mkdir(parents=True, exist_ok=True)
    (private_root / "students").mkdir(parents=True, exist_ok=True)

    # The private area is deliberately self-contained, even if that duplicates
    # a Windows VMDK already present in the school rollout's root images/ dir.
    copied: dict[tuple[str, str], tuple[Path, Path]] = {}
    for index, item in enumerate(items, start=1):
        key = (item.arch, item.image.name)
        image_dir = private_root / "images" / item.arch
        dst_image = image_dir / item.image.name
        dst_sidecar = image_dir / item.sidecar.name

        if key not in copied:
            print(f"[private {index}/{len(items)}] Copy {item.arch}/{item.image.name}")
            shutil.copyfile(item.image, dst_image)
            shutil.copy2(item.sidecar, dst_sidecar)
            copied_sha = verify_checksum_sidecar(dst_image, dst_sidecar)
            if copied_sha != item.sha256:
                raise RuntimeError(
                    f"Internal private staging verification mismatch for {dst_image}: "
                    f"source={item.sha256} destination={copied_sha}"
                )
            copied[key] = (dst_image, dst_sidecar)

    manifest_path = private_root / "manifest.csv"
    with manifest_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "vm",
                "full_name",
                "forgejo",
                "course",
                "profile",
                "arch",
                "image",
                "sha256",
            ]
        )
        for item in items:
            writer.writerow(
                [
                    item.device.vm,
                    item.student.raw["full_name"].strip(),
                    item.student.raw["forgejo"].strip(),
                    item.student.raw["course"].strip(),
                    item.device.profile,
                    item.arch,
                    f"images/{item.arch}/{item.image.name}",
                    item.sha256,
                ]
            )

    by_vm: dict[str, list[PrivateStagedImage]] = {}
    for item in items:
        by_vm.setdefault(item.device.vm, []).append(item)

    for vm, vm_items in sorted(by_vm.items()):
        row = vm_items[0].student
        student_dir = private_root / "students" / _safe_student_dir(row)
        student_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            f"Schüler: {row.raw['full_name'].strip()}",
            f"Forgejo: {row.raw['forgejo'].strip()}",
            f"VM: {vm}",
            f"Kurs: {row.raw['course'].strip()}",
            "",
            "Private Geräte:",
        ]
        for item in vm_items:
            rel_image = Path("..") / ".." / "images" / item.arch / item.image.name
            rel_sidecar = Path(str(rel_image) + ".sha256")
            lines.extend(
                [
                    f"- Profil: {item.device.profile}",
                    f"  Architektur: {item.arch}",
                    f"  Image: {rel_image.as_posix()}",
                    f"  SHA256-Datei: {rel_sidecar.as_posix()}",
                    f"  SHA256: {item.sha256}",
                ]
            )
        (student_dir / "INFO.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    (private_root / "README.txt").write_text(
        "\n".join(
            [
                "NixOS-Bunny private device images",
                "",
                "All images in this directory are compressed with zstd.",
                "The .sha256 files belong to the compressed .zst files.",
                "",
                "Profiles:",
                "  windows-amd64 -> VMDK.ZST",
                "  linux-amd64   -> QCOW2.ZST",
                "  macos-arm64   -> VMDK.ZST (VMware Fusion)",
                "",
                "Use students/<forgejo>-<bunnyXX>/INFO.txt to find the correct image.",
                "VM/hypervisor configuration is intentionally still done manually.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def stage_rollout(cfg: AppConfig) -> int:
    if cfg.rollout_staging_dir is None:
        raise ValueError(
            "[rollout].staging_dir is empty. Set it to a dedicated directory on the mounted rollout SSD."
        )

    destination = cfg.rollout_staging_dir
    _validate_destination(destination)
    _validate_medium_layout(destination)
    sources = _deployment_sources()

    zstd_source = SCRIPTS_ROOT / "tools" / "zstd.exe"
    if not zstd_source.is_file():
        raise FileNotFoundError(
            f"Missing Windows rollout tool: {zstd_source}. "
            "Place zstd.exe there before staging the SSD."
        )

    print("Preflight: verifying selected school deployment images and sidecar checksums...")
    classroom_doc, lockdown_doc = validate_identities(cfg)
    school_images = _preflight_school_images(cfg, classroom_doc if cfg.mode == "classroom" else lockdown_doc)
    print(f"School preflight OK: {len(school_images)} image(s)")

    private_images = _preflight_private_images(cfg, classroom_doc)
    if cfg.mode == "classroom":
        print(f"Private preflight OK: {len(private_images)} device profile(s)")

    print(f"Rollout staging destination: {destination}")
    print(
        "SSD staging selection: " + ", ".join(item.vm for item in school_images)
    )

    if cfg.run.dry_run:
        for item in school_images:
            print(
                f"Would stage school {item.image.name} + {item.sidecar.name} "
                f"(sha256={item.sha256})"
            )
        for item in private_images:
            print(
                f"Would stage private {item.device.profile}: "
                f"{item.arch}/{item.image.name} (sha256={item.sha256})"
            )
        print(f"Would copy {len(sources)} deployment files to {destination}")
        print(f"Would include {zstd_source} as {destination / 'scripts' / 'tools' / 'zstd.exe'}")
        return 0

    destination.mkdir(parents=True, exist_ok=True)
    stamp = destination / _STAMP
    stamp.unlink(missing_ok=True)

    _copy_deployment_files(destination, sources)
    staged_config = destination / "scripts" / "config"
    _prepare_staged_config(staged_config / "config.toml")
    for doc, family in ((classroom_doc, "bunny"), (lockdown_doc, "sharky")):
        (staged_config / f"rollout-{family}.csv").write_text(doc.text, encoding="utf-8", newline="")

    image_dir = destination / "images"
    image_dir.mkdir(parents=True, exist_ok=True)

    # The staging directory holds exactly one selected deployment set.
    # Remove generated image files for any prior host prefix.
    for stale in image_dir.iterdir():
        if stale.is_file() and _IMAGE_NAME.fullmatch(stale.name):
            stale.unlink()

    for index, item in enumerate(school_images, start=1):
        dst_image = image_dir / item.image.name
        dst_sidecar = image_dir / item.sidecar.name
        print(f"[school {index}/{len(school_images)}] Copy {item.image.name}")
        shutil.copyfile(item.image, dst_image)
        shutil.copy2(item.sidecar, dst_sidecar)
        copied_sha = verify_checksum_sidecar(dst_image, dst_sidecar)
        if copied_sha != item.sha256:
            raise RuntimeError(
                f"Internal staging verification mismatch for {dst_image}: "
                f"source={item.sha256} destination={copied_sha}"
            )

    if cfg.mode == "classroom":
        _write_private_area(destination, private_images)
    else:
        private_root = destination / "private"
        if private_root.exists():
            shutil.rmtree(private_root)

    stamp.write_text(
        "\n".join(
            [
                "NixOS-Bunny rollout medium",
                f"staged={datetime.now().isoformat(timespec='seconds')}",
                f"mode={cfg.mode}",
                "school_arch=amd64",
                f"school_images={len(school_images)}",
                "school_vms=" + ",".join(sorted(item.vm for item in school_images)),
                f"private_profiles={len(private_images)}",
                "run=python scripts\\mct-vm.py rollout",
                "",
            ]
        ),
        encoding="utf-8",
    )

    print(f"Rollout SSD staged and verified: {destination}")
    print(r"Windows command: python scripts\mct-vm.py rollout")
    return 0
