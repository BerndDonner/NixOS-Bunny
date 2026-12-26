from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_ROOT.parent
CONFIG_DIR = SCRIPTS_ROOT / "config"
CONFIG_PATH = CONFIG_DIR / "config.toml"


@dataclass(frozen=True)
class RunConfig:
    vms_include: tuple[str, ...]
    vms_exclude: tuple[str, ...]
    rollout_include: tuple[str, ...]
    rollout_exclude: tuple[str, ...]
    dry_run: bool
    keep_failed_vm_running: bool
    redeploy_even_if_current: bool
    extra_diagnostics: bool
    rollout_without_verification: bool

    def non_default_items(self) -> list[tuple[str, object]]:
        defaults = {
            "vms_include": ("*",),
            "vms_exclude": (),
            "rollout_include": ("*",),
            "rollout_exclude": (),
            "dry_run": False,
            "keep_failed_vm_running": False,
            "redeploy_even_if_current": False,
            "extra_diagnostics": False,
            "rollout_without_verification": False,
        }
        current = {
            "vms_include": self.vms_include,
            "vms_exclude": self.vms_exclude,
            "rollout_include": self.rollout_include,
            "rollout_exclude": self.rollout_exclude,
            "dry_run": self.dry_run,
            "keep_failed_vm_running": self.keep_failed_vm_running,
            "redeploy_even_if_current": self.redeploy_even_if_current,
            "extra_diagnostics": self.extra_diagnostics,
            "rollout_without_verification": self.rollout_without_verification,
        }
        return [(key, value) for key, value in current.items() if value != defaults[key]]


@dataclass(frozen=True)
class Repository:
    name: str
    path: Path
    method: str = ""
    origin: str = ""
    checkout: str = ""
    setup: str = ""

    def guest_origin(self, student: str = "") -> str:
        if "{student}" in self.origin:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", student) or student in {".", ".."}:
                raise ValueError(f"Invalid student login: {student!r}")
            return self.origin.replace("{student}", student)
        return self.origin


@dataclass(frozen=True)
class AppConfig:
    mode: str
    arch: str
    vm_images_root: Path
    logs_dir: Path
    golden_image: Path
    golden_vars: Path
    browser_start_page: str
    nixos_bunny_bootstrap_repo: str
    preparation_host_key: Path
    image_disk_size_gib: int
    optimize_image_size: bool
    repositories: dict[str, Repository]
    deployment: dict[str, dict[str, tuple[str, ...]]]
    forgejo_host: str
    forgejo_exam_owner: str
    classroom_prefix: str
    lockdown_prefix: str
    classroom_assignments: Path
    lockdown_assignments: Path
    rollout_staging_dir: Path | None
    rollout_windows_vm_directory: str
    rollout_windows_domain: str
    run: RunConfig

    @property
    def vm_images_dir(self) -> Path:
        """Architecture-specific image directory below the configured root."""
        return self.vm_images_root / self.arch

    @property
    def host_prefix(self) -> str:
        return self.classroom_prefix if self.mode == "classroom" else self.lockdown_prefix

    @property
    def assignments_file(self) -> Path:
        return self.classroom_assignments if self.mode == "classroom" else self.lockdown_assignments

    def selected_repositories(self, mode: str, course: str = "") -> tuple[Repository, ...]:
        groups = self.deployment[mode]
        if mode != "golden" and (course == "shared" or course not in groups):
            raise ValueError(f"No [deployment.{mode}] entry for class {course!r}")
        names = groups.get("shared", ()) + (groups[course] if mode != "golden" else ())
        repos = tuple(self.repositories[name] for name in dict.fromkeys(names))
        if mode != "golden":
            primary = "classroom" if mode == "classroom" else "source-branch"
            if sum(repo.checkout == primary for repo in repos) != 1:
                raise ValueError(f"[deployment.{mode}] {course}: exactly one {primary} repository required")
        return repos

    def exam_repository(self, course: str) -> Repository:
        return next(repo for repo in self.selected_repositories("lockdown", course)
                    if repo.checkout == "source-branch")

    def exam_source(self, course: str) -> Path:
        return self.exam_repository(course).path

    def exam_repo_name(self, course: str, student: str) -> str:
        return urlsplit(self.exam_origin(course, student)).path.rsplit("/", 1)[-1].removesuffix(".git")

    def exam_origin(self, course: str, student: str) -> str:
        return self.exam_repository(course).guest_origin(student)

    @property
    def private_devices_file(self) -> Path:
        return CONFIG_DIR / "private-devices.csv"

    @property
    def build_selection_file(self) -> Path:
        if self.mode == "classroom" and self.arch == "arm64":
            return self.private_devices_file
        return self.assignments_file

    @property
    def nix_system(self) -> str:
        return "x86_64-linux" if self.arch == "amd64" else "aarch64-linux"

    @property
    def golden_building_image(self) -> Path:
        return self.golden_image.with_name(f"{self.golden_image.stem}.building.qcow2")

    @property
    def golden_finalizing_image(self) -> Path:
        return self.golden_image.with_name(f"{self.golden_image.stem}.finalizing.qcow2")

    @property
    def golden_finalized_image(self) -> Path:
        return self.golden_image.with_name(f"{self.golden_image.stem}.finalized.qcow2")

    @staticmethod
    def _vars_for(image: Path) -> Path:
        return image.with_suffix(".OVMF_VARS.fd")

    @property
    def golden_building_vars(self) -> Path:
        return self._vars_for(self.golden_building_image)

    @property
    def golden_finalizing_vars(self) -> Path:
        return self._vars_for(self.golden_finalizing_image)

    @property
    def golden_finalized_vars(self) -> Path:
        return self._vars_for(self.golden_finalized_image)

    @property
    def vm_artifacts_dir(self) -> Path:
        """Derived per-VM artifacts for the active golden lineage."""
        return self.vm_artifacts_dir_for(self.arch)

    def vm_artifacts_dir_for(self, arch: str) -> Path:
        return self.vm_images_root / arch / self.golden_image.stem

    @property
    def rollout_staging_source_dir(self) -> Path:
        """School staging always uses the amd64 golden lineage."""
        return self.vm_artifacts_dir_for("amd64")

    @property
    def rollout_prepared_images_dir(self) -> Path:
        """School images beside the deployment scripts on the staged SSD."""
        return REPO_ROOT / "images"

    @property
    def provisioning_public_key(self) -> Path:
        return REPO_ROOT / "assets" / "ssh" / "mct-vm-setup.pub"


def _table(data: dict[str, Any], name: str, allowed: set[str]) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"config.toml: [{name}] must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"config.toml: unknown key(s) in [{name}]: {', '.join(unknown)}")
    return value


def _required_str(table: dict[str, Any], key: str, section: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"config.toml: [{section}].{key} must be a non-empty string")
    return value.strip()


def _optional_str(table: dict[str, Any], key: str, section: str, default: str = "") -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"config.toml: [{section}].{key} must be a string")
    return value.strip()


def _bool(table: dict[str, Any], key: str, section: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"config.toml: [{section}].{key} must be true or false")
    return value


def _positive_int(table: dict[str, Any], key: str, section: str) -> int:
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"config.toml: [{section}].{key} must be a positive integer")
    return value


def _string_list(
    table: dict[str, Any],
    key: str,
    section: str,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    value = table.get(key, list(default))
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(
            f"config.toml: [{section}].{key} must be an array of non-empty strings"
        )
    return tuple(item.strip() for item in value)


def _path(value: str, *, base: Path = REPO_ROOT) -> Path:
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = base / p
    return p.resolve()


def _parse_repositories(data: dict[str, Any], host: str, owner: str):
    raw = data.get("repositories")
    if not isinstance(raw, dict):
        raise ValueError("[repositories] must be a table")
    repos = {}
    paths = set()
    for name in raw:
        section = f"repositories.{name}"
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"Invalid repository name: {name!r}")
        item = _table(raw, name, {"path", "guest"})
        path = _path(_required_str(item, "path", section))
        if path in paths or path == REPO_ROOT.resolve():
            raise ValueError(f"Duplicate repository path: {path}")
        paths.add(path)
        guest = _table(item, "guest", {"method", "origin", "checkout", "setup", "destination"})
        method = _optional_str(guest, "method", section)
        origin = _optional_str(guest, "origin", section)
        checkout = _optional_str(guest, "checkout", section)
        setup = _optional_str(guest, "setup", section)
        if method == "git":
            if name in {"NixOS-Bunny", "reference"}:
                raise ValueError(f"Reserved guest repository name: {name}")
            parsed = urlsplit(origin)
            if (parsed.scheme != "https" or parsed.hostname != host.casefold()
                    or parsed.port not in (None, 443) or parsed.username is not None
                    or parsed.password is not None or parsed.query or parsed.fragment
                    or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.{}-]+\.git", parsed.path)
                    or any(c.isspace() for c in origin)):
                raise ValueError(f"[{section}.guest] requires credential-free Forgejo HTTPS origin")
            if not checkout or not re.fullmatch(r"[A-Za-z0-9_/-]+(?:[.][A-Za-z0-9_/-]+)*", checkout):
                raise ValueError(f"[{section}.guest] invalid checkout")
            exam = checkout == "source-branch"
            if exam:
                if parsed.path.split("/")[1] != owner or origin.count("{student}") != 1 or "{student}" not in parsed.path.rsplit("/", 1)[-1]:
                    raise ValueError(f"[{section}.guest] exam origin must use {owner}/...{{student}}.git")
            if "{" in origin.replace("{student}", "") or "}" in origin.replace("{student}", "") or (
                    not exam and "{student}" in origin):
                raise ValueError(f"[{section}.guest] invalid origin placeholder")
            if setup not in ("", "learning-path") or (setup and checkout in ("classroom", "source-branch")):
                raise ValueError(f"[{section}.guest] invalid setup profile")
            if setup == "learning-path" and name != "MCT-Lernpfad":
                raise ValueError("learning-path profile requires MCT-Lernpfad as repository name")
            if "destination" in guest:
                raise ValueError(f"[{section}.guest] Git destination is the registry name")
        elif method == "overlay":
            if origin or checkout or setup or guest.get("destination", "~") != "~":
                raise ValueError(f"[{section}.guest] overlay supports only destination = '~'")
        elif guest:
            raise ValueError(f"[{section}.guest] method must be git or overlay")
        repos[name] = Repository(name, path, method, origin, checkout, setup)

    raw_deploy = _table(data, "deployment", {"golden", "classroom", "lockdown"})
    deployment = {}
    for mode in ("golden", "classroom", "lockdown"):
        groups = raw_deploy.get(mode, {})
        if not isinstance(groups, dict):
            raise ValueError(f"[deployment.{mode}] must be a table")
        deployment[mode] = {}
        for group in groups:
            if (mode == "golden" and group != "shared") or not re.fullmatch(r"[A-Za-z0-9_-]+", group):
                raise ValueError(f"Invalid deployment group: {mode}.{group}")
            names = _string_list(groups, group, f"deployment.{mode}", ())
            if len(names) != len(set(names)):
                raise ValueError(f"Duplicate names in deployment.{mode}.{group}")
            for name in names:
                if name not in repos:
                    raise ValueError(f"Unknown repository {name!r} in deployment.{mode}.{group}")
                repo = repos[name]
                expected = "overlay" if mode == "golden" else "git"
                if repo.method != expected or (mode != "classroom" and repo.checkout == "classroom") or (mode != "lockdown" and repo.checkout == "source-branch"):
                    raise ValueError(f"Repository {name!r} cannot be deployed in {mode}")
            deployment[mode][group] = names
    return repos, deployment


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.is_file():
        raise FileNotFoundError(f"Configuration not found: {path}")

    with path.open("rb") as f:
        data = tomllib.load(f)

    allowed_sections = {"workflow", "paths", "golden_image", "provisioning", "images", "repositories", "deployment", "classroom", "forgejo", "lockdown", "rollout", "run"}
    unknown_sections = sorted(set(data) - allowed_sections)
    if unknown_sections:
        raise ValueError(f"config.toml: unknown section(s): {', '.join(unknown_sections)}")

    workflow = _table(data, "workflow", {"mode", "arch"})
    paths = _table(data, "paths", {"vm_images_root", "logs_dir"})
    golden = _table(
        data,
        "golden_image",
        {"file", "browser_start_page"},
    )
    provisioning = _table(
        data,
        "provisioning",
        {"nixos_bunny_bootstrap_repo", "preparation_host_key"},
    )
    images = _table(data, "images", {"disk_size_gib", "optimize_image_size"})
    classroom = _table(data, "classroom", {"host_prefix", "assignments"})
    forgejo = _table(data, "forgejo", {"host", "exam_owner"})
    lockdown = _table(data, "lockdown", {"host_prefix", "assignments"})
    rollout = _table(
        data,
        "rollout",
        {"staging_dir", "windows_vm_directory", "windows_domain"},
    )
    run = _table(
        data,
        "run",
        {
            "vms_include",
            "vms_exclude",
            "rollout_include",
            "rollout_exclude",
            "dry_run",
            "keep_failed_vm_running",
            "redeploy_even_if_current",
            "extra_diagnostics",
            "rollout_without_verification",
        },
    )

    mode = _required_str(workflow, "mode", "workflow").lower()
    if mode not in {"classroom", "lockdown"}:
        raise ValueError("config.toml: [workflow].mode must be 'classroom' or 'lockdown'")

    arch = _required_str(workflow, "arch", "workflow").lower()
    if arch not in {"amd64", "arm64"}:
        raise ValueError("config.toml: [workflow].arch must be 'amd64' or 'arm64'")

    vm_images_root = _path(_required_str(paths, "vm_images_root", "paths"))
    vm_images_dir = vm_images_root / arch
    logs_dir = _path(_required_str(paths, "logs_dir", "paths"))

    golden_name = _required_str(golden, "file", "golden_image")
    golden_path = _path(golden_name, base=vm_images_dir)
    if golden_path.suffix != ".qcow2":
        raise ValueError("config.toml: [golden_image].file must name a .qcow2 image")
    golden_vars = golden_path.with_suffix(".OVMF_VARS.fd")

    forgejo_host = _required_str(forgejo, "host", "forgejo")
    forgejo_owner = _required_str(forgejo, "exam_owner", "forgejo")
    repositories, deployment = _parse_repositories(data, forgejo_host, forgejo_owner)

    staging_raw = _optional_str(rollout, "staging_dir", "rollout")
    classroom_prefix = _required_str(classroom, "host_prefix", "classroom")
    lockdown_prefix = _required_str(lockdown, "host_prefix", "lockdown")
    for prefix in (classroom_prefix, lockdown_prefix):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,60}", prefix):
            raise ValueError(f"Invalid host prefix: {prefix!r}")
    if classroom_prefix == lockdown_prefix:
        raise ValueError("Classroom and lockdown host prefixes must differ")
    classroom_assignments = _path(_required_str(classroom, "assignments", "classroom"), base=path.parent)
    lockdown_assignments = _path(_required_str(lockdown, "assignments", "lockdown"), base=path.parent)

    result = AppConfig(
        mode=mode,
        arch=arch,
        vm_images_root=vm_images_root,
        logs_dir=logs_dir,
        golden_image=golden_path,
        golden_vars=golden_vars,
        browser_start_page=_required_str(golden, "browser_start_page", "golden_image"),
        nixos_bunny_bootstrap_repo=_required_str(
            provisioning, "nixos_bunny_bootstrap_repo", "provisioning"
        ),
        preparation_host_key=_path(
            _required_str(provisioning, "preparation_host_key", "provisioning")
        ),
        image_disk_size_gib=_positive_int(images, "disk_size_gib", "images"),
        optimize_image_size=_bool(images, "optimize_image_size", "images", True),
        repositories=repositories,
        deployment=deployment,
        forgejo_host=forgejo_host,
        forgejo_exam_owner=forgejo_owner,
        classroom_prefix=classroom_prefix,
        lockdown_prefix=lockdown_prefix,
        classroom_assignments=classroom_assignments,
        lockdown_assignments=lockdown_assignments,
        rollout_staging_dir=_path(staging_raw) if staging_raw else None,
        rollout_windows_vm_directory=_required_str(
            rollout, "windows_vm_directory", "rollout"
        ),
        rollout_windows_domain=_required_str(rollout, "windows_domain", "rollout"),
        run=RunConfig(
            vms_include=_string_list(run, "vms_include", "run", ("*",)),
            vms_exclude=_string_list(run, "vms_exclude", "run", ()),
            rollout_include=_string_list(run, "rollout_include", "run", ("*",)),
            rollout_exclude=_string_list(run, "rollout_exclude", "run", ()),
            dry_run=_bool(run, "dry_run", "run", False),
            keep_failed_vm_running=_bool(run, "keep_failed_vm_running", "run", False),
            redeploy_even_if_current=_bool(run, "redeploy_even_if_current", "run", False),
            extra_diagnostics=_bool(run, "extra_diagnostics", "run", False),
            rollout_without_verification=_bool(run, "rollout_without_verification", "run", False),
        ),
    )

    for mode in ("classroom", "lockdown"):
        for course in result.deployment[mode]:
            if course != "shared":
                result.selected_repositories(mode, course)
    return result


def print_run_controls(cfg: AppConfig) -> None:
    changed = cfg.run.non_default_items()
    if not changed:
        return
    print("Temporary run settings are active:")
    for key, value in changed:
        if isinstance(value, tuple):
            rendered = "[" + ", ".join(repr(item) for item in value) + "]"
        else:
            rendered = repr(value)
        print(f"  {key:30s} = {rendered}")
    print()
