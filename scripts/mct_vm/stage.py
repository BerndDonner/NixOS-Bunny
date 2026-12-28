from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .artifacts import image_artifacts, verify_checksum_sidecar
from .config import StageConfig, RolloutConfig, REPO_ROOT, SCRIPTS_ROOT, ROLLOUT_RUN_FIELDS
from .csv_model import CsvDocument, CsvRow, read_rollout_csv
from .private_devices import PrivateDevice, PROFILE_SPECS
from .provenance import identity, require_vm, require_export, read_record, write_record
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


def _is_mountpoint(path: Path) -> bool:
    # Linux util-linux checks the actual mount table (including bind mounts).
    return subprocess.run(["mountpoint", "-q", "--", str(path)]).returncode == 0


def validate_staging_destination(cfg: StageConfig) -> None:
    mount = cfg.rollout_mount_point.resolve()
    destination = cfg.rollout_staging_dir.resolve()
    _validate_destination(destination)
    if mount == Path(mount.anchor) or destination == mount or not _is_within(destination, mount):
        raise ValueError(f"Staging requires a dedicated directory below the SSD mount point: {mount}")
    if not _is_mountpoint(mount):
        raise ValueError(f"Rollout SSD is not mounted at {mount}. Mount it before stage-rollout.")


# The Windows entry point imports the complete mct_vm package. List its
# modules explicitly, rather than copying the development working tree.
DEPLOYMENT_FILES = (
    "scripts/mct-vm.py",
    "scripts/repo_common.py",
    "scripts/tools/zstd.exe",
    "doc/README_rollout.md",
    *(f"scripts/mct_vm/{name}" for name in (
        "__init__.py", "artifacts.py", "assignments.py", "boot.py", "cleanup.py", "cli.py", "config.py",
        "csv_model.py", "golden.py", "images.py", "learning_path.py",
        "manual_golden.py", "private_devices.py", "provenance.py", "reset.py", "rollout.py",
        "runtime.py", "selection.py", "stage.py", "vm_build.py", "vm_smoke.py",
        "windows_acl.py", "windows_acl.ps1", "windows_security.cs", "windows_task.ps1",
    )),
)
_STAGED_DIRS = {"scripts", "doc", "images", "private", "logs"}
_IMAGE_NAME = re.compile(r"[a-z][a-z0-9-]*[0-9]{2}\.vmdk\.zst(?:\.sha256)?")


def _validate_medium_layout(destination: Path) -> None:
    if not destination.exists():
        return
    for entry in destination.iterdir():
        if entry.is_symlink() or not (
            entry.name in _STAGED_DIRS and entry.is_dir()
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


def validate_staged_medium(cfg: RolloutConfig, active_rows: list[CsvRow], rollout_rows: list[CsvRow]) -> None:
    """The atomically published SSD manifest is the only completion record."""
    names = [item["vm"] for item in cfg.baked["school_targets"]]
    staged_vms = set(names)
    active_vms = {row.vm for row in active_rows}
    hint = "Run stage-rollout again on the preparation host."
    if (not names or len(names) != len(staged_vms) or not staged_vms <= active_vms
            or any(not re.fullmatch(re.escape(cfg.host_prefix) + r"[0-9]{2}", vm) for vm in names)):
        raise ValueError(f"Invalid staged school VM set. {hint}")
    image_dir = cfg.rollout_prepared_images_dir
    if not image_dir.is_dir() or image_dir.is_symlink():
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


def _export_sources(cfg: StageConfig) -> dict[str, tuple[Path, dict]]:
    sources = {}
    for path in cfg.sources:
        if not path.is_file():
            raise FileNotFoundError(f"Missing export manifest: {path}. Run build-rollout-images first.")
        manifest = read_record(path)
        arch, mode = manifest["arch"], manifest["mode"]
        if (arch not in ("amd64", "arm64") or arch in sources
                or mode not in ("classroom", "lockdown")
                or path.name != f"{mode}.rollout.json"
                or path.parent.parent.name != arch
                or not re.fullmatch(r"[a-z][a-z0-9-]{0,60}", manifest["host_prefix"])):
            raise ValueError(f"Invalid or duplicate export source: {path}")
        sources[arch] = (path.parent, manifest)
    if "amd64" not in sources:
        raise ValueError("School staging requires an AMD64 export manifest")
    school = sources["amd64"][1]
    for _, manifest in sources.values():
        if any(manifest[key] != school[key] for key in ("mode", "host_prefix", "assignments")):
            raise ValueError("Selected export manifests have different deployment identities")
    return sources


def export_selection(cfg: StageConfig, *, documents: dict[tuple[Path, str], CsvDocument] | None = None):
    sources = _export_sources(cfg)
    _, school = sources["amd64"]
    path, prefix = Path(school["assignments"]), school["host_prefix"]
    doc = (documents or {}).get((path, prefix))
    if doc is None:
        doc = read_rollout_csv(path, host_prefix=prefix)
    active = {row.vm: row for row in doc.active_rows()}
    if not school["images"] or not school["images"].keys() <= active.keys():
        raise ValueError("The exported VM selection no longer matches the active assignments")
    return sources, doc, [active[vm] for vm in school["images"]]


def _preflight_images(cfg: StageConfig):
    sources, doc, rows = export_selection(cfg)
    _, school = sources["amd64"]
    active = {row.vm: row for row in rows}
    validate_windows_rows(rows, domain=cfg.rollout_windows_domain, root=cfg.rollout_windows_vm_directory,
                          command="stage-rollout", required=True)

    # Reuse only identities verified in this preflight; every destination
    # (including a private duplicate) is independently checked after copying.
    verified = {}
    def get(row: CsvRow, arch: str, fmt: str):
        if arch not in sources:
            raise ValueError(f"Missing {arch} export manifest for {row.vm}")
        directory, manifest = sources[arch]
        artifact = image_artifacts(row.vm)
        image, sidecar = ((artifact.compressed(directory), artifact.checksum(directory)) if fmt == "vmdk"
                          else (artifact.compressed_qcow2(directory), artifact.compressed_qcow2_checksum(directory)))
        if image not in verified:
            record = require_vm(directory, row, arch=arch, mode=school["mode"])
            if record["inputs"]["golden_generation"] != manifest["golden_generation"]:
                raise ValueError(f"Export generation differs for {row.vm}")
            sha = verify_checksum_sidecar(image, sidecar)
            require_export(record, image, sha)
            if manifest["images"].get(row.vm, {}).get(image.name) != sha:
                raise ValueError(f"Export differs from selected manifest: {image}")
            verified[image] = sha
        return image, sidecar, verified[image]

    staged = [StagedImage(row.vm, *get(row, "amd64", "vmdk")) for row in rows]
    private = []
    seen = set()
    for item in school["private"]:
        vm, profile = item["vm"], item["profile"]
        if school["mode"] != "classroom" or vm not in school["images"] or (vm, profile) in seen:
            raise ValueError("Invalid baked private device selection")
        seen.add((vm, profile))
        arch, fmt = PROFILE_SPECS[profile]
        if arch not in sources or item not in sources[arch][1]["private"]:
            raise ValueError(f"Missing matching exported private profile: {vm}/{profile}")
        private.append(PrivateStagedImage(PrivateDevice(0, vm, profile, arch, fmt), active[vm], arch,
                                          *get(active[vm], arch, fmt)))
    return school, doc, staged, private


def _write_staged_config(path: Path, cfg: StageConfig) -> None:
    windows = {"windows_vm_directory": cfg.rollout_windows_vm_directory,
               "windows_domain": cfg.rollout_windows_domain}
    controls = {key: getattr(cfg.run, key) for key in ROLLOUT_RUN_FIELDS}
    path.write_text("[rollout]\n" + "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in windows.items())
                    + "\n[run]\n" + "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in controls.items()),
                    encoding="utf-8")


def _safe_student_dir(row: CsvRow) -> str:
    forgejo = row.raw["forgejo"].strip()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", forgejo).strip("._-")
    if not slug:
        slug = "student"
    return f"{slug}-{row.vm}"


def _copy_verified_image(image: Path, sidecar: Path, directory: Path, expected: str) -> tuple[Path, Path]:
    dst_image, dst_sidecar = directory / image.name, directory / sidecar.name
    shutil.copyfile(image, dst_image)
    shutil.copy2(sidecar, dst_sidecar)
    copied_sha = verify_checksum_sidecar(dst_image, dst_sidecar)
    if copied_sha != expected:
        raise RuntimeError(
            f"Staging verification mismatch for {dst_image}: source={expected} destination={copied_sha}"
        )
    return dst_image, dst_sidecar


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
        if key not in copied:
            print(f"[private {index}/{len(items)}] Copy {item.arch}/{item.image.name}")
            copied[key] = _copy_verified_image(item.image, item.sidecar, image_dir, item.sha256)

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


def _check_free_space(destination: Path, school: list[StagedImage],
                      private: list[PrivateStagedImage], sources: list[tuple[Path, Path]],
                      csv_bytes: int) -> None:
    # Private copies are deduplicated by architecture and filename, exactly as
    # _write_private_area does. Count school and private separately.
    unique = {(item.arch, item.image.name): item for item in private}
    required = sum(item.image.stat().st_size + item.sidecar.stat().st_size
                   for item in school + list(unique.values()))
    required += sum(source.stat().st_size for source, _ in sources) + csv_bytes
    # Conservative reserve for manifests, directory allocation and log overhead.
    required += 16 * 1024 * 1024
    existing = destination
    while not existing.exists():
        existing = existing.parent
    free = shutil.disk_usage(existing).free
    if free < required:
        raise OSError(f"Insufficient SSD space: need {required:,} bytes, free {free:,}; existing stage unchanged")
    print(f"SSD space preflight: {required:,} bytes required, {free:,} bytes available")


def stage_rollout(cfg: StageConfig) -> int:
    destination = cfg.rollout_staging_dir
    validate_staging_destination(cfg)
    _validate_medium_layout(destination)
    if (destination / "logs" / "rollout-targets.jsonl").exists():
        raise ValueError("This medium has recorded rollout attempts. Use a new dedicated staging directory.")
    sources = _deployment_sources()

    zstd_source = SCRIPTS_ROOT / "tools" / "zstd.exe"
    if not zstd_source.is_file():
        raise FileNotFoundError(
            f"Missing Windows rollout tool: {zstd_source}. "
            "Place zstd.exe there before staging the SSD."
        )

    print("Preflight: verifying selected school deployment images and sidecar checksums...")
    school, school_doc, school_images, private_images = _preflight_images(cfg)
    print(f"School preflight OK: {len(school_images)} image(s)")
    print(f"Private preflight OK: {len(private_images)} device profile(s)")

    # Source verification may take minutes: recheck the mount before using
    # its free-space information or changing anything on the destination.
    validate_staging_destination(cfg)
    _check_free_space(destination, school_images, private_images, sources, len(school_doc.text.encode("utf-8")))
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
    staged_config = destination / "scripts" / "config"
    state_path = staged_config / "rollout-state.json"
    if staged_config.is_symlink():
        raise ValueError(f"Unsafe staged configuration directory: {staged_config}")
    state_path.unlink(missing_ok=True)
    _copy_deployment_files(destination, sources)
    staged_config.mkdir(parents=True, exist_ok=True)
    _write_staged_config(staged_config / "rollout.toml", cfg)
    school_rows = {row.vm: row for row in school_doc.active_rows()}
    family = "bunny" if school["mode"] == "classroom" else "sharky"
    (staged_config / f"rollout-{family}.csv").write_text(school_doc.text, encoding="utf-8", newline="")

    image_dir = destination / "images"
    image_dir.mkdir(parents=True, exist_ok=True)

    # The staging directory holds exactly one selected deployment set.
    # Remove generated image files for any prior host prefix.
    for stale in image_dir.iterdir():
        if stale.is_file() and _IMAGE_NAME.fullmatch(stale.name):
            stale.unlink()

    for index, item in enumerate(school_images, start=1):
        print(f"[school {index}/{len(school_images)}] Copy {item.image.name}")
        _copy_verified_image(item.image, item.sidecar, image_dir, item.sha256)

    if school["mode"] == "classroom":
        _write_private_area(destination, private_images)
    else:
        private_root = destination / "private"
        if private_root.exists():
            shutil.rmtree(private_root)

    # Commit the staged medium only after every file and destination checksum.
    write_record(state_path, {
        "mode": school["mode"], "host_prefix": school["host_prefix"],
        "staged": datetime.now().isoformat(timespec="seconds"),
        "windows_domain": cfg.rollout_windows_domain, "windows_root": cfg.rollout_windows_vm_directory,
        "school_targets": [
            {"vm": item.vm, "pc": school_rows[item.vm].raw["pcname"].strip(),
             "user": school_rows[item.vm].raw["windows_user"].strip(), "sha": item.sha256,
             "student": identity(school_rows[item.vm])}
            for item in school_images
        ],
    })

    print(f"Rollout SSD staged and verified: {destination}")
    print(r"Windows command: python scripts\mct-vm.py rollout")
    return 0
