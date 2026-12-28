from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_ROOT.parent
CONFIG_DIR = SCRIPTS_ROOT / "config"
ROLLOUT_RUN_FIELDS = ("dry_run", "rollout_include", "rollout_exclude", "redeploy_even_if_current",
                      "extra_diagnostics", "rollout_without_verification")

@dataclass(frozen=True)
class RunConfig:
    vms_include: tuple[str, ...] = ("*",)
    vms_exclude: tuple[str, ...] = ()
    rollout_include: tuple[str, ...] = ("*",)
    rollout_exclude: tuple[str, ...] = ()
    dry_run: bool = False
    keep_failed_vm_running: bool = False
    redeploy_even_if_current: bool = False
    extra_diagnostics: bool = False
    rollout_without_verification: bool = False

    def non_default_items(self) -> list[tuple[str, object]]:
        return [(f.name, getattr(self, f.name)) for f in fields(self)
                if getattr(self, f.name) != f.default]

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
class Inventory:
    repositories: dict[str, Repository]
    deployment: dict[str, dict[str, tuple[str, ...]]]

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


@dataclass(frozen=True)
class ImageConfig:
    arch: str
    vm_images_root: Path
    logs_dir: Path
    golden_image: Path
    golden_vars: Path
    preparation_host_key: Path
    run: RunConfig

    @property
    def provisioning_public_key(self) -> Path:
        return REPO_ROOT / "assets" / "ssh" / "mct-vm-setup.pub"

    @property
    def vm_images_dir(self) -> Path:
        return self.vm_images_root / self.arch

    @property
    def vm_artifacts_dir(self) -> Path:
        return self.vm_images_dir / self.golden_image.stem

    @property
    def nix_system(self) -> str:
        return "x86_64-linux" if self.arch == "amd64" else "aarch64-linux"

    @property
    def golden_preparing_image(self) -> Path:
        return self.golden_image.with_name(f"{self.golden_image.stem}.preparing.qcow2")

    @property
    def golden_preparing_vars(self) -> Path:
        return self._vars_for(self.golden_preparing_image)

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


@dataclass(frozen=True)
class GoldenConfig(ImageConfig, Inventory):
    browser_start_page: str
    nixos_bunny_bootstrap_repo: str
    image_disk_size_gib: int
    optimize_image_size: bool

@dataclass(frozen=True)
class VmConfig(ImageConfig, Inventory):
    mode: str
    forgejo_host: str
    forgejo_exam_owner: str
    classroom_prefix: str
    lockdown_prefix: str
    classroom_assignments: Path
    lockdown_assignments: Path
    golden_refs: tuple[str, ...]

    @property
    def host_prefix(self) -> str:
        return self.classroom_prefix if self.mode == "classroom" else self.lockdown_prefix

    @property
    def assignments_file(self) -> Path:
        return self.classroom_assignments if self.mode == "classroom" else self.lockdown_assignments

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

    def for_lineage(self, ref: str) -> VmConfig:
        image = self.vm_images_root / (ref + ".qcow2")
        return replace(self, arch=ref.split("/")[0], golden_image=image, golden_vars=self._vars_for(image))

@dataclass(frozen=True)
class RolloutSettings:
    rollout_windows_vm_directory: str
    rollout_windows_domain: str
    run: RunConfig

@dataclass(frozen=True)
class StageConfig(RolloutSettings):
    rollout_mount_point: Path
    rollout_staging_dir: Path
    sources: tuple[Path, ...]

@dataclass(frozen=True)
class RolloutConfig(RolloutSettings):
    mode: str
    host_prefix: str
    assignments_file: Path
    logs_dir: Path
    baked: dict

    @property
    def arch(self) -> str:
        return "amd64"

    @property
    def rollout_prepared_images_dir(self) -> Path:
        return REPO_ROOT / "images"


def combine_inventory(golden: GoldenConfig, vms: VmConfig) -> Inventory:
    repos = {**golden.repositories, **vms.repositories}
    if (len(repos) != len(golden.repositories) + len(vms.repositories)
            or len({repo.path for repo in repos.values()}) != len(repos)):
        raise ValueError("Duplicate repository name/path across Golden and VM inventories")
    return Inventory(repos, {**golden.deployment, **vms.deployment})


def _table(data: dict[str, Any], name: str, allowed: set[str]) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"configuration: [{name}] must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"configuration: unknown key(s) in [{name}]: {', '.join(unknown)}")
    return value


def _required_str(table: dict[str, Any], key: str, section: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"configuration: [{section}].{key} must be a non-empty string")
    return value.strip()


def _optional_str(table: dict[str, Any], key: str, section: str, default: str = "") -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"configuration: [{section}].{key} must be a string")
    return value.strip()


def _bool(table: dict[str, Any], key: str, section: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"configuration: [{section}].{key} must be true or false")
    return value


def _positive_int(table: dict[str, Any], key: str, section: str) -> int:
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"configuration: [{section}].{key} must be a positive integer")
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
            f"configuration: [{section}].{key} must be an array of non-empty strings"
        )
    return tuple(item.strip() for item in value)


def _path(value: str, *, base: Path = REPO_ROOT) -> Path:
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = base / p
    return p.resolve()


def _parse_repositories(data: dict[str, Any], host: str, owner: str, modes: tuple[str, ...]):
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
        if method == "git" and "golden" not in modes:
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
        elif method == "overlay" and modes == ("golden",):
            if origin or checkout or setup or guest.get("destination", "~") != "~":
                raise ValueError(f"[{section}.guest] overlay supports only destination = '~'")
        elif guest:
            raise ValueError(f"[{section}.guest] method must be git or overlay")
        repos[name] = Repository(name, path, method, origin, checkout, setup)

    raw_deploy = _table(data, "deployment", set(modes))
    deployment = {}
    for mode in modes:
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


def _read_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as f:
        return tomllib.load(f)


def _section_file(directory: Path, name: str, allowed: set[str]) -> dict:
    data = _read_toml(directory / name)
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"{name}: unknown sections: {sorted(unknown)}")
    return data


def _run(data: dict, *allowed: str) -> RunConfig:
    controls = _table(data, "run", set(allowed))
    return RunConfig(**{
        f.name: (_bool if isinstance(f.default, bool) else _string_list)(
            controls, f.name, "run", f.default)
        for f in fields(RunConfig) if f.name in controls
    })


def _host(data: dict, arch: str, name: str, run: RunConfig) -> dict:
    paths = _table(data, "paths", {"vm_images_root", "logs_dir"})
    provisioning = _table(data, "provisioning", {"nixos_bunny_bootstrap_repo", "preparation_host_key"}
                          if "golden_image" in data else {"preparation_host_key"})
    root = _path(_optional_str(paths, "vm_images_root", "paths", "~/VirtualMashines"))
    image = root / arch / name
    return dict(arch=arch, vm_images_root=root, golden_image=image, golden_vars=image.with_suffix(".OVMF_VARS.fd"),
                logs_dir=_path(_optional_str(paths, "logs_dir", "paths", "logs")),
                preparation_host_key=_path(_optional_str(provisioning, "preparation_host_key", "provisioning", "~/.ssh/mct-vm-setup")),
                run=run)


def load_golden(directory: Path = CONFIG_DIR) -> GoldenConfig:
    data = _section_file(directory, "golden.toml", {"workflow", "paths", "golden_image", "provisioning",
                                                    "images", "repositories", "deployment", "run"})
    arch = _required_str(_table(data, "workflow", {"arch"}), "arch", "workflow")
    if arch not in {"amd64", "arm64"}:
        raise ValueError("golden.toml: arch must be amd64 or arm64")
    golden = _table(data, "golden_image", {"file", "browser_start_page"})
    name = _required_str(golden, "file", "golden_image")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.qcow2", name):
        raise ValueError("configuration: Golden must be a QCOW2 filename, not a path")
    images = _table(data, "images", {"disk_size_gib", "optimize_image_size"})
    repos, deployment = _parse_repositories(data, "", "", ("golden",))
    return GoldenConfig(**_host(data, arch, name, _run(data, "dry_run", "keep_failed_vm_running")),
                        repositories=repos, deployment=deployment,
                        browser_start_page=_required_str(golden, "browser_start_page", "golden_image"),
                        nixos_bunny_bootstrap_repo=_required_str(data["provisioning"], "nixos_bunny_bootstrap_repo", "provisioning"),
                        image_disk_size_gib=_positive_int(images, "disk_size_gib", "images"),
                        optimize_image_size=_bool(images, "optimize_image_size", "images", True))


def load_vms(directory: Path = CONFIG_DIR) -> VmConfig:
    data = _section_file(directory, "vms.toml", {"workflow", "paths", "provisioning", "repositories", "deployment",
                                                 "classroom", "forgejo", "lockdown", "run"})
    workflow = _table(data, "workflow", {"mode", "golden"})
    mode = _required_str(workflow, "mode", "workflow")
    if mode not in {"classroom", "lockdown"}:
        raise ValueError("vms.toml: mode must be classroom or lockdown")
    refs = _string_list(workflow, "golden", "workflow", ())
    if not refs or any(not re.fullmatch(r"(amd64|arm64)/[A-Za-z0-9][A-Za-z0-9_.-]*", ref)
                       or ref.endswith(".qcow2") for ref in refs):
        raise ValueError("vms.toml: select Golden lineages as amd64/name or arm64/name")
    if len({ref.split("/")[0] for ref in refs}) != len(refs):
        raise ValueError("vms.toml: select at most one Golden per architecture")
    forgejo = _table(data, "forgejo", {"host", "exam_owner"})
    host = _required_str(forgejo, "host", "forgejo")
    owner = _required_str(forgejo, "exam_owner", "forgejo")
    repos, deployment = _parse_repositories(data, host, owner, ("classroom", "lockdown"))
    tables = [_table(data, mode, {"host_prefix", "assignments"}) for mode in ("classroom", "lockdown")]
    prefixes = [_required_str(t, "host_prefix", "classroom/lockdown") for t in tables]
    if len(set(prefixes)) != 2 or any(not re.fullmatch(r"[a-z][a-z0-9-]{0,60}", v) for v in prefixes):
        raise ValueError("Invalid or identical VM prefixes")
    assignments = [_path(_required_str(t, "assignments", "classroom/lockdown"), base=directory) for t in tables]
    arch, name = refs[0].split("/")
    cfg = VmConfig(**_host(data, arch, name + ".qcow2", _run(data, "dry_run", "keep_failed_vm_running", "vms_include", "vms_exclude")),
                   mode=mode, forgejo_host=host, forgejo_exam_owner=owner, repositories=repos, deployment=deployment,
                   classroom_prefix=prefixes[0], lockdown_prefix=prefixes[1], classroom_assignments=assignments[0],
                   lockdown_assignments=assignments[1], golden_refs=refs)
    for mode, groups in deployment.items():
        for course in groups.keys() - {"shared"}:
            cfg.selected_repositories(mode, course)
    return cfg


def _rollout_settings(directory: Path) -> tuple[dict, dict]:
    data = _section_file(directory, "rollout.toml", {"rollout", "run"})
    rollout = _table(data, "rollout", {"mount_point", "staging_dir", "sources", "windows_vm_directory", "windows_domain"})
    return rollout, dict(rollout_windows_vm_directory=_required_str(rollout, "windows_vm_directory", "rollout"),
                         rollout_windows_domain=_required_str(rollout, "windows_domain", "rollout"),
                         run=_run(data, *ROLLOUT_RUN_FIELDS))


def load_stage(directory: Path = CONFIG_DIR) -> StageConfig:
    rollout, settings = _rollout_settings(directory)
    sources = tuple(_path(p) for p in _string_list(rollout, "sources", "rollout", ()))
    if not sources or len(set(sources)) != len(sources):
        raise ValueError("rollout.toml: select distinct exported rollout manifests")
    mount = _path(_required_str(rollout, "mount_point", "rollout"))
    return StageConfig(**settings, sources=sources, rollout_mount_point=mount,
                       rollout_staging_dir=_path(_required_str(rollout, "staging_dir", "rollout"), base=mount))


def load_staged(directory: Path = CONFIG_DIR) -> RolloutConfig:
    from .provenance import read_record
    rollout, settings = _rollout_settings(directory)
    if {"sources", "mount_point", "staging_dir"} & rollout.keys():
        raise ValueError("Rollout requires a completed staged SSD, not preparation settings")
    baked = read_record(directory / "rollout-state.json")
    mode, prefix = baked["mode"], baked["host_prefix"]
    if mode not in ("classroom", "lockdown") or not re.fullmatch(r"[a-z][a-z0-9-]{0,60}", prefix):
        raise ValueError("Invalid baked rollout mode or prefix")
    if (baked["windows_domain"] != rollout["windows_domain"] or baked["windows_root"] != rollout["windows_vm_directory"]):
        raise ValueError("Staged Windows domain/root cannot be changed after staging")
    return RolloutConfig(**settings, mode=mode, host_prefix=prefix, baked=baked,
                         assignments_file=directory / ("rollout-bunny.csv" if mode == "classroom" else "rollout-sharky.csv"),
                         logs_dir=directory.parent.parent / "logs")


def print_run_controls(cfg) -> None:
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
