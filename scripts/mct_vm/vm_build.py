from __future__ import annotations

import csv
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .artifacts import image_artifacts
from .config import AppConfig, CONFIG_PATH, REPO_ROOT
from .csv_model import CsvRow, require_fields
from .private_devices import active_build_rows
from .runtime import (
    check_ssh_port_free,
    poweroff_guest,
    reboot_guest,
    remote_script_command,
    ssh_base,
    start_qemu,
    stop_qemu,
    verify_ssh_login,
    wait_for_ssh_service,
)


def _selected_rows(cfg: AppConfig) -> list[CsvRow]:
    return active_build_rows(cfg)


def _format_url(template: str, *, repo: str, course: str) -> str:
    try:
        return template.format(repo=repo, course=course)
    except KeyError as exc:
        raise ValueError(
            f"Unknown placeholder in URL template {template!r}: {exc}. "
            "Supported placeholders are {repo} and {course}."
        ) from exc


def _copy_qcow2(src: Path, dst: Path) -> None:
    subprocess.run(
        ["cp", "--reflink=auto", "--sparse=always", str(src), str(dst)],
        check=True,
    )
    dst.chmod(dst.stat().st_mode | stat.S_IWUSR)


def _copy_plain(src: Path, dst: Path) -> None:
    subprocess.run(["cp", "--reflink=auto", str(src), str(dst)], check=True)
    dst.chmod(dst.stat().st_mode | stat.S_IWUSR)


def _append_log(log_path: Path, text: str) -> None:
    with log_path.open("a", encoding="utf-8") as log:
        log.write(text)
        if text and not text.endswith("\n"):
            log.write("\n")


def _run_logged(
    cmd: list[str],
    *,
    log_path: Path,
    input_text: str | None = None,
    check: bool = True,
    echo: bool = True,
) -> subprocess.CompletedProcess[str]:
    _append_log(log_path, "$ " + shlex.join(cmd))
    proc = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    output = proc.stdout or ""
    _append_log(log_path, output)
    if echo and output:
        print(output, end="" if output.endswith("\n") else "\n")
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=output)
    return proc


def _copy_binary_via_ssh(*, source: Path, remote_path: str, key: Path, log_path: Path) -> None:
    cmd = [*ssh_base(key), f"cat > {shlex.quote(remote_path)}"]
    _append_log(log_path, "$ " + shlex.join(cmd) + f" < {source}")
    with source.open("rb") as src:
        proc = subprocess.run(
            cmd,
            stdin=src,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    output = (proc.stdout or b"").decode(errors="replace")
    _append_log(log_path, output)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=output)


def _classroom_provision_script() -> str:
    return r'''set -euo pipefail

course=$1
student=$2
full_name=$3
email=$4
bundle_path=$5
forgejo_url=$6

repo="MCT_${course}"
repo_dir="$HOME/$repo"

fail() { echo "ERROR: $*" >&2; exit 1; }
expect_config() {
    key=$1; expected=$2
    actual=$(git config --global --get "$key" 2>/dev/null || true)
    [[ "$actual" == "$expected" ]] || fail "$key: expected '$expected', got '${actual:-<unset>}'"
}

expect_config user.name "$full_name"
expect_config user.email "$email"
expect_config mct.student "$student"
expect_config mct.course "$course"

if [[ -e "$repo_dir" && ! -d "$repo_dir/.git" ]]; then
    fail "$repo_dir exists but is not a Git repository"
fi

if [[ ! -d "$repo_dir/.git" ]]; then
    [[ -f "$bundle_path" ]] || fail "classroom Git bundle is missing: $bundle_path"
    echo "Cloning reviewed local classroom bundle: $bundle_path"
    git clone "$bundle_path" "$repo_dir" || fail "could not clone $bundle_path"
fi

cd "$repo_dir"
if git remote get-url origin >/dev/null 2>&1; then
    git remote set-url origin "$forgejo_url"
else
    git remote add origin "$forgejo_url"
fi

if grep -Eq '\.continue/config\.yaml|arduino-cli\.yaml' _config/setup.sh; then
    fail "course repository contains an obsolete _config/setup.sh; publish the fixed MCT template first"
fi
[[ ! -e arduino-cli.yaml ]] || fail "obsolete arduino-cli.yaml is still present in the course repository"

if [[ "$student" == "donner" ]]; then
    git switch master
    git config --local branch.master.remote origin
    git config --local branch.master.merge refs/heads/master
else
    if git show-ref --verify --quiet "refs/heads/$student"; then
        git switch "$student"
    else
        git switch -c "$student" master
    fi
    git config --local "branch.$student.remote" origin
    git config --local "branch.$student.merge" "refs/heads/$student"
fi

bash _config/setup.sh

cat > "$HOME/MCT.code-workspace" <<EOF
{
  "folders": [
    { "path": "$repo" }
  ]
}
EOF
'''


def _classroom_validate_script() -> str:
    return r'''set -euo pipefail

vm=$1
course=$2
student=$3
full_name=$4
email=$5
forgejo_url=$6
repo="MCT_${course}"
repo_dir="$HOME/$repo"
fail() { echo "ERROR: $*" >&2; exit 1; }

[[ "$(hostname)" == "$vm" ]] || fail "hostname is $(hostname), expected $vm"
[[ "$(git config --global --get user.name 2>/dev/null || true)" == "$full_name" ]] || fail "wrong Git user.name"
[[ "$(git config --global --get user.email 2>/dev/null || true)" == "$email" ]] || fail "wrong Git user.email"
[[ "$(git config --global --get mct.student 2>/dev/null || true)" == "$student" ]] || fail "wrong mct.student"
[[ "$(git config --global --get mct.course 2>/dev/null || true)" == "$course" ]] || fail "wrong mct.course"
[[ -d "$HOME/reference" ]] || fail "offline documentation directory $HOME/reference is missing"
command -v code >/dev/null || fail "VS Code command 'code' is missing"
command -v chromium >/dev/null || fail "Chromium command is missing"
[[ -f "$HOME/.continue/config.yaml" ]] || fail "Continue configuration is missing; golden preparation/finalization was not completed"

[[ -d "$repo_dir/.git" ]] || fail "$repo_dir is not a Git repository"
cd "$repo_dir"
expected_branch=$student
[[ "$student" == "donner" ]] && expected_branch=master
[[ "$(git branch --show-current)" == "$expected_branch" ]] || fail "wrong Git branch"
[[ "$(git remote)" == "origin" ]] || fail "finished repository must contain only the Forgejo origin remote"
[[ "$(git remote get-url origin)" == "$forgejo_url" ]] || fail "wrong origin remote URL"
[[ "$(git config --local --get core.hooksPath 2>/dev/null || true)" == "_config/hooks" ]] || fail "course hooks are not active"
git config --local --get-all include.path | grep -Fxq '../_config/gitconfig' || fail "course gitconfig include is missing"
[[ -f .vscode/settings.json ]] || fail ".vscode/settings.json is missing"
[[ -f .vscode/launch.json ]] || fail ".vscode/launch.json is missing"
[[ -f "$HOME/MCT.code-workspace" ]] || fail "MCT.code-workspace is missing"
jq -e --arg repo "$repo" '.folders == [{"path": $repo}] and ((keys | sort) == ["folders"])' \
    "$HOME/MCT.code-workspace" >/dev/null || fail "MCT.code-workspace does not contain exactly $repo"

if [[ "$student" == "donner" ]]; then
    [[ "$(git config --local --get branch.master.remote 2>/dev/null || true)" == "origin" ]] || fail "teacher master remote metadata is wrong"
    [[ "$(git config --local --get branch.master.merge 2>/dev/null || true)" == "refs/heads/master" ]] || fail "teacher master merge metadata is wrong"
else
    [[ "$(git config --local --get "branch.$student.remote" 2>/dev/null || true)" == "origin" ]] || fail "student branch remote metadata is wrong"
    [[ "$(git config --local --get "branch.$student.merge" 2>/dev/null || true)" == "refs/heads/$student" ]] || fail "student branch merge metadata is wrong"
    grep -Fq '"files.readonlyInclude"' .vscode/settings.json || fail "VS Code read-only protection is missing"
    grep -Fq "$student" .vscode/settings.json || fail "VS Code settings do not contain the student login"
fi

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    git status --short
    fail "versioned course repository files changed during provisioning"
fi

echo "Validation OK: $vm / $course / $expected_branch"
'''


def _lockdown_repo_script() -> str:
    return r'''set -euo pipefail

repo_name=$1
branch=$2
full_name=$3
email=$4
course=$5
student=$6
forgejo_url=$7
bundle=/tmp/mct-exam.bundle
repo_dir="$HOME/$repo_name"
fail() { echo "ERROR: $*" >&2; exit 1; }

[[ "$(git config --global --get user.name 2>/dev/null || true)" == "$full_name" ]] || fail "wrong Git user.name"
[[ "$(git config --global --get user.email 2>/dev/null || true)" == "$email" ]] || fail "wrong Git user.email"
[[ "$(git config --global --get mct.student 2>/dev/null || true)" == "$student" ]] || fail "wrong mct.student"
[[ "$(git config --global --get mct.course 2>/dev/null || true)" == "$course" ]] || fail "wrong mct.course"
[[ -f "$bundle" ]] || fail "exam bundle is missing"
rm -rf -- "$repo_dir"
git clone -b "$branch" "$bundle" "$repo_dir"
git -C "$repo_dir" remote remove origin 2>/dev/null || true
git -C "$repo_dir" remote add origin "$forgejo_url"
rm -f -- "$bundle"
[[ -d "$repo_dir/.git" ]] || fail "exam repository clone failed"
[[ "$(git -C "$repo_dir" branch --show-current)" == "$branch" ]] || fail "wrong exam repository branch"
[[ "$(git -C "$repo_dir" remote)" == "origin" ]] || fail "exam repository must contain only origin"
[[ "$(git -C "$repo_dir" remote get-url origin)" == "$forgejo_url" ]] || fail "wrong exam origin URL"
echo "Exam repository installed: $repo_dir ($branch) -> $forgejo_url"
'''


def _lockdown_password_file(repo_name: str) -> Path:
    return REPO_ROOT / ".mct-vm" / "lockdown-passwords" / f"{repo_name}.csv"


_LOCKDOWN_PASSWORD_WORDS = (
    "Adler", "Ahorn", "Ampel", "Anker", "Apfel", "Bach", "Ball", "Berg",
    "Birke", "Blatt", "Blume", "Boot", "Brot", "Buch", "Bus", "Dach",
    "Dorf", "Eiche", "Eule", "Fahne", "Feld", "Fisch", "Fluss", "Fuchs",
    "Gabel", "Garten", "Glas", "Gras", "Hafen", "Haus", "Hecke", "Himmel",
    "Hund", "Insel", "Jacke", "Karte", "Katze", "Kerze", "Kiesel", "Kiste",
    "Kran", "Kreis", "Lampe", "Linde", "Loewe", "Mond", "Muehle", "Nebel",
    "Nest", "Ofen", "Park", "Pferd", "Pilz", "Radio", "Regen", "Ring",
    "Rose", "Schaf", "Schiff", "See", "Sonne", "Stern", "Stift", "Stein",
    "Stuhl", "Tanne", "Tiger", "Tisch", "Tor", "Turm", "Vogel", "Wald",
    "Weg", "Wiese", "Wind", "Wolke", "Wurm", "Zahn", "Zaun", "Zelt",
    "Zug", "Birne", "Bruecke", "Eimer", "Feder", "Glocke", "Hase", "Hut",
    "Kanne", "Leiter", "Maus", "Pinsel", "Rad", "Schale", "Schuh", "Seil",
)


def _new_lockdown_password() -> str:
    # Deliberately easy to read and dictate at the end of an exam.  The
    # password only protects the single sudo fallback command and therefore
    # needs short-lived exam-level resistance, not long-term account security.
    left = secrets.choice(_LOCKDOWN_PASSWORD_WORDS)
    right = secrets.choice(_LOCKDOWN_PASSWORD_WORDS)
    number = secrets.randbelow(100)
    return f"{left}-{right}-{number:02d}"


def _load_lockdown_passwords(repo_name: str) -> dict[str, tuple[str, str]]:
    path = _lockdown_password_file(repo_name)
    if not path.is_file():
        return {}

    result: dict[str, tuple[str, str]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["vm", "forgejo", "password"]:
            raise ValueError(f"Unexpected lockdown password file format: {path}")
        for row in reader:
            vm = (row.get("vm") or "").strip()
            forgejo = (row.get("forgejo") or "").strip()
            password = row.get("password") or ""
            if not vm or not forgejo or not password:
                raise ValueError(f"Incomplete lockdown password row in {path}")
            result[vm] = (forgejo, password)
    return result


def _ensure_lockdown_password(
    repo_name: str, *, vm: str, forgejo: str
) -> tuple[str, Path]:
    path = _lockdown_password_file(repo_name)
    entries = _load_lockdown_passwords(repo_name)

    if vm in entries:
        stored_forgejo, password = entries[vm]
        if stored_forgejo != forgejo:
            raise ValueError(
                f"Lockdown password file {path} maps {vm} to Forgejo login "
                f"{stored_forgejo!r}, but rollout-lockdown.csv now says {forgejo!r}. "
                "Delete or review the password file before rebuilding this exam."
            )
        return password, path

    entries[vm] = (forgejo, _new_lockdown_password())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["vm", "forgejo", "password"])
        for stored_vm in sorted(entries):
            stored_forgejo, password = entries[stored_vm]
            writer.writerow([stored_vm, stored_forgejo, password])
    tmp.chmod(0o600)
    tmp.replace(path)
    path.chmod(0o600)
    return entries[vm][1], path


def _lockdown_finalize_script(password: str) -> str:
    script = r'''set -euo pipefail

target=$1
expected_hostname=$2
fail() { echo "ERROR: $*" >&2; exit 1; }

echo "Switching to final lockdown generation: $target"
nixos-rebuild switch --flake "path:/home/student/NixOS-Bunny#$target"

# Keep only the current system generation so the bootloader cannot be used to
# select an older classroom generation without the exam firewall.
nix-env --profile /nix/var/nix/profiles/system --delete-generations old
/run/current-system/bin/switch-to-configuration boot

generation_count=$(nix-env --profile /nix/var/nix/profiles/system --list-generations | sed '/^[[:space:]]*$/d' | wc -l)
[[ "$generation_count" -eq 1 ]] || fail "expected exactly one NixOS system generation, found $generation_count"
boot_entry_count=$(find /boot/loader/entries -maxdepth 1 -type f -name 'nixos-generation-*.conf' 2>/dev/null | wc -l)
[[ "$boot_entry_count" -eq 1 ]] || fail "expected exactly one bootable NixOS generation entry, found $boot_entry_count"
[[ "$(cat /etc/hostname)" == "$expected_hostname" ]] || fail "/etc/hostname is not $expected_hostname"
systemctl is-enabled --quiet mct-exam-firewall || fail "mct-exam-firewall is not enabled"
systemctl is-active --quiet mct-exam-firewall || fail "mct-exam-firewall is not active"

if command -v nft >/dev/null 2>&1; then
    nft list table inet mct_exam >/dev/null || fail "mct_exam nftables table is missing"
fi

# Set the per-VM fallback password only after the lockdown generation is active.
# The password never enters Nix evaluation/the Nix store and is not logged.
printf '%s:%s\n' student __PASSWORD__ | chpasswd

fstrim -av || true
echo "LOCKDOWN_FINALIZATION_OK"
systemctl poweroff
'''
    return script.replace("__PASSWORD__", shlex.quote(password))


def _format_source_path(template: str, *, repo: str, course: str) -> Path:
    rendered = _format_url(template, repo=repo, course=course)
    path = Path(rendered).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def _prepare_repo_bundle(
    repo: Path,
    temp_dir: Path,
    *,
    label: str,
    require_clean: bool,
) -> tuple[Path, str, str]:
    if not repo.is_dir() or not (repo / ".git").exists():
        raise FileNotFoundError(f"Configured {label} repository is not a Git repository: {repo}")

    top = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    ).stdout.strip()
    if Path(top).resolve() != repo.resolve():
        raise ValueError(f"Configured {label} repository must point at the Git repository root: {repo}")

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    ).stdout
    if status.strip():
        if require_clean:
            raise RuntimeError(
                f"{label.capitalize()} repository has uncommitted/untracked files: {repo}. "
                "Commit the exact state before building images."
            )
        print(
            f"WARNING: {label.capitalize()} repository has uncommitted/untracked files: {repo}. "
            "The VM bundle contains only committed refs; index/worktree changes and "
            "untracked files are excluded.",
            file=sys.stderr,
        )

    branch = subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "--quiet", "--short", "HEAD"],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    ).stdout.strip()
    if not branch:
        raise RuntimeError(f"{label.capitalize()} repository must have a named current branch: {repo}")

    bundle = temp_dir / f"{repo.name}.bundle"
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bundle), "--all"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "bundle", "verify", str(bundle)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return bundle, repo.name, branch


def _prepare_classroom_bundles(
    cfg: AppConfig, rows: list[CsvRow], temp_dir: Path
) -> dict[str, tuple[Path, str, str]]:
    result: dict[str, tuple[Path, str, str]] = {}
    repos_root = (REPO_ROOT / "repos").resolve()
    for course in sorted({row.raw["course"].strip() for row in rows}):
        repo_name = f"MCT_{course}"
        source = _format_source_path(cfg.course_source, repo=repo_name, course=course)
        if source.parent != repos_root:
            raise ValueError(
                f"[classroom].source must resolve to a direct child of repos/: {source}"
            )
        result[course] = _prepare_repo_bundle(
            source,
            temp_dir,
            label="classroom",
            require_clean=False,
        )
    return result


def _prepare_lockdown_bundles(
    cfg: AppConfig, rows: list[CsvRow], temp_dir: Path
) -> dict[str, tuple[Path, str, str]]:
    return {
        course: _prepare_repo_bundle(
            cfg.exam_source(course), temp_dir, label="lockdown", require_clean=True
        )
        for course in sorted({row.raw["course"].strip() for row in rows})
    }


def _describe_row(cfg: AppConfig, row: CsvRow) -> None:
    course = row.raw["course"].strip()
    student = row.raw["forgejo"].strip()
    artifacts = image_artifacts(row.vm)
    print(f"{row.vm}:")
    print(f"  output    : {artifacts.qcow2(cfg.vm_artifacts_dir)}")
    print(f"  identity  : {row.raw['full_name']} <{row.raw['email']}> / {student}")
    print(f"  course    : {course}")
    if cfg.mode == "classroom":
        repo = f"MCT_{course}"
        source = _format_source_path(cfg.course_source, repo=repo, course=course)
        forgejo_url = _format_url(cfg.course_student_origin, repo=repo, course=course)
        print(f"  repository: {repo}")
        print(f"  source    : {source} (local Git repo)")
        print(f"  origin    : {forgejo_url} (configured only; no login/push)")
        print(f"  branch    : {'master' if student == 'donner' else student}")
    else:
        exam_remote = cfg.exam_origin(course, student)
        print(f"  repository: {cfg.exam_source(course)} (local Git repo)")
        print(f"  origin    : {exam_remote} (configured only; no login/push)")
        print(f"  final Nix : .#{row.vm}")


def _final_pair_state(disk: Path, vars_file: Path) -> str:
    if disk.is_file() and vars_file.is_file():
        return "complete"
    if not disk.exists() and not vars_file.exists():
        return "missing"
    return "partial"


def build_vms(cfg: AppConfig) -> int:
    rows = _selected_rows(cfg)
    if not rows:
        source = cfg.build_selection_file
        print(f"WARN: no VMs selected from {source}")
        return 0

    if not cfg.golden_finalized_image.is_file() or not cfg.golden_finalized_vars.is_file():
        raise FileNotFoundError(
            "Missing finalized golden image/UEFI state. Run finalize-golden first:\n"
            f"  {cfg.golden_finalized_image}\n  {cfg.golden_finalized_vars}"
        )

    for row in rows:
        require_fields(row, ["vm", "course", "forgejo", "full_name", "email"], command="build-vms")
        host_file = cfg.host_file(row.vm)
        if not host_file.is_file():
            raise FileNotFoundError(
                f"Missing reviewed host file for {row.vm}: {host_file}. Run generate-hosts if the assignments changed."
            )

    print(f"Build VMs from finalized golden ({cfg.mode})")
    print(f"  source: {cfg.golden_finalized_image}")
    for row in rows:
        _describe_row(cfg, row)

    if cfg.run.dry_run:
        print("Dry run: finished VM outputs would be skipped; missing ones would be rebuilt from the finalized golden.")
        return 0

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_log_dir = cfg.logs_dir / f"build-vms-{cfg.mode}-{timestamp}"
    run_log_dir.mkdir(parents=True, exist_ok=True)
    print(f"Logs: {run_log_dir}")

    cfg.vm_artifacts_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mct-vm-bundles-") as temp_name:
        classroom_bundles: dict[str, tuple[Path, str, str]] = {}
        lockdown_bundles: dict[str, tuple[Path, str, str]] = {}
        if cfg.mode == "classroom":
            classroom_bundles = _prepare_classroom_bundles(cfg, rows, Path(temp_name))
            for course, (_bundle, name, branch) in classroom_bundles.items():
                print(f"Classroom repository bundle ready: {name} ({branch}, course {course})")
        else:
            lockdown_bundles = _prepare_lockdown_bundles(cfg, rows, Path(temp_name))
            for course, (_bundle, name, branch) in lockdown_bundles.items():
                print(f"Lockdown repository bundle ready: {name} ({branch}, course {course})")

        built_count = 0
        skipped_count = 0
        for index, row in enumerate(rows, start=1):
            vm = row.vm
            course = row.raw["course"].strip()
            student = row.raw["forgejo"].strip()
            full_name = row.raw["full_name"].strip()
            email = row.raw["email"].strip()
            artifacts = image_artifacts(vm)
            disk = artifacts.qcow2(cfg.vm_artifacts_dir)
            vars_file = artifacts.vars(cfg.vm_artifacts_dir)
            building_disk = artifacts.building_qcow2(cfg.vm_artifacts_dir)
            building_vars = artifacts.building_vars(cfg.vm_artifacts_dir)
            vm_log = run_log_dir / f"{vm}.log"
            qemu_log = run_log_dir / f"{vm}-qemu.log"

            state = _final_pair_state(disk, vars_file)
            if state == "complete":
                print(f"\n=== [{index}/{len(rows)}] {vm}: finished output exists — SKIP ===")
                skipped_count += 1
                continue
            if state == "partial":
                raise RuntimeError(
                    f"Inconsistent finished VM artifacts for {vm}:\n  {disk}\n  {vars_file}\n"
                    "Run reset-vms to remove the inconsistent output explicitly."
                )

            print(f"\n=== [{index}/{len(rows)}] {vm}: {full_name} / {course} / {student} ===")
            if building_disk.exists() or building_vars.exists():
                # A .building pair is never a finished result. Ensure it is not
                # still open by a diagnostic QEMU before discarding it.
                check_ssh_port_free()
                print(f"[{vm}] discarding stale .building artifacts from an interrupted run")
                building_disk.unlink(missing_ok=True)
                building_vars.unlink(missing_ok=True)

            print(f"[{vm}] copying finalized golden -> temporary VM")
            _copy_qcow2(cfg.golden_finalized_image, building_disk)
            _copy_plain(cfg.golden_finalized_vars, building_vars)
            _append_log(vm_log, f"VM={vm}\nmode={cfg.mode}\ncourse={course}\nstudent={student}\ndisk={building_disk}\n")

            with qemu_log.open("wb") as qlog:
                qemu = start_qemu(
                    arch=cfg.arch,
                    disk=building_disk,
                    vars_file=building_vars,
                    headless=True,
                    discard=True,
                    stdout=qlog,
                )

            try:
                print(f"[{vm}] waiting for provisioning SSH...")
                wait_for_ssh_service(qemu=qemu)
                verify_ssh_login(cfg.preparation_host_key)

                _run_logged(
                    [*ssh_base(cfg.preparation_host_key), "test -f /home/student/NixOS-Bunny/flake.nix && test -d /home/student/NixOS-Bunny/hosts"],
                    log_path=vm_log,
                )
                local_host_file = cfg.host_file(vm)
                guest_root = "/home/student/NixOS-Bunny"
                guest_host_dir = f"{guest_root}/hosts/generated/{cfg.mode}"
                guest_host_file = f"{guest_host_dir}/{vm}.nix"
                print(f"[{vm}] syncing current configuration and host identity...")
                _run_logged(
                    [*ssh_base(cfg.preparation_host_key), f"mkdir -p {shlex.quote(guest_host_dir)} && cat > {shlex.quote(guest_host_file)}"],
                    log_path=vm_log,
                    input_text=local_host_file.read_text(encoding="utf-8"),
                    echo=False,
                )
                _run_logged(
                    [*ssh_base(cfg.preparation_host_key), f"cat > {guest_root}/scripts/config/config.toml"],
                    log_path=vm_log,
                    input_text=CONFIG_PATH.read_text(encoding="utf-8"),
                    echo=False,
                )

                # The prepare configuration has the final hostname but no exam firewall.
                target = vm if cfg.mode == "classroom" else f"{vm}-prepare"
                print(f"[{vm}] nixos-rebuild -> .#{target}")
                _run_logged(
                    [*ssh_base(cfg.preparation_host_key), f"sudo nixos-rebuild switch --flake path:/home/student/NixOS-Bunny#{shlex.quote(target)}"],
                    log_path=vm_log,
                )
                print(f"[{vm}] rebooting into host-specific generation...")
                _append_log(vm_log, "$ sudo systemctl reboot")
                reboot_guest(key=cfg.preparation_host_key, qemu=qemu)

                hostname_proc = _run_logged(
                    [*ssh_base(cfg.preparation_host_key), "hostname"],
                    log_path=vm_log,
                    echo=False,
                )
                actual_hostname = (hostname_proc.stdout or "").strip()
                if actual_hostname != vm:
                    raise RuntimeError(f"hostname after reboot is {actual_hostname!r}, expected {vm!r}")

                if cfg.mode == "classroom":
                    repo = f"MCT_{course}"
                    bundle, bundled_repo, _bundle_branch = classroom_bundles[course]
                    if bundled_repo != repo:
                        raise RuntimeError(
                            f"Configured classroom source for {course} is {bundled_repo!r}, expected {repo!r}"
                        )
                    forgejo_url = _format_url(cfg.course_student_origin, repo=repo, course=course)
                    print(f"[{vm}] installing reviewed local classroom repository {repo}...")
                    _copy_binary_via_ssh(
                        source=bundle,
                        remote_path="/tmp/mct-classroom.bundle",
                        key=cfg.preparation_host_key,
                        log_path=vm_log,
                    )
                    _run_logged(
                        remote_script_command(
                            cfg.preparation_host_key,
                            [course, student, full_name, email, "/tmp/mct-classroom.bundle", forgejo_url],
                        ),
                        log_path=vm_log,
                        input_text=_classroom_provision_script(),
                    )
                    print(f"[{vm}] validating classroom image...")
                    _run_logged(
                        remote_script_command(
                            cfg.preparation_host_key,
                            [vm, course, student, full_name, email, forgejo_url],
                        ),
                        log_path=vm_log,
                        input_text=_classroom_validate_script(),
                    )
                    if cfg.optimize_image_size:
                        _run_logged(
                            [*ssh_base(cfg.preparation_host_key), "sudo fstrim -av"],
                            log_path=vm_log,
                            check=False,
                        )
                    print(f"[{vm}] clean shutdown...")
                    poweroff_guest(key=cfg.preparation_host_key, qemu=qemu)

                else:
                    bundle, repo_name, repo_branch = lockdown_bundles[course]
                    print(f"[{vm}] installing local exam repository {repo_name} ({repo_branch})...")
                    _copy_binary_via_ssh(
                        source=bundle,
                        remote_path="/tmp/mct-exam.bundle",
                        key=cfg.preparation_host_key,
                        log_path=vm_log,
                    )
                    exam_remote = cfg.exam_origin(course, student)
                    _run_logged(
                        remote_script_command(
                            cfg.preparation_host_key,
                            [repo_name, repo_branch, full_name, email, course, student, exam_remote],
                        ),
                        log_path=vm_log,
                        input_text=_lockdown_repo_script(),
                    )

                    # The lockdown switch must be the last SSH session. Once the
                    # firewall is active, new provisioning SSH connections are
                    # intentionally blocked. Cleanup, validation and poweroff all
                    # happen inside this already-established connection.
                    target = vm
                    fallback_password, password_file = _ensure_lockdown_password(
                        repo_name, vm=vm, forgejo=student
                    )
                    print(f"[{vm}] fallback sudo password stored in: {password_file}")
                    print(f"[{vm}] switching to final lockdown generation and removing older generations...")
                    quoted_args = " ".join(shlex.quote(arg) for arg in [target, target])
                    # Start one root shell while the normal classroom generation still
                    # has provisioning sudo.  The root shell survives the switch to the
                    # hardened lockdown generation, where student is no longer in wheel.
                    proc = _run_logged(
                        [
                            *ssh_base(cfg.preparation_host_key),
                            f"sudo bash -s -- {quoted_args}",
                        ],
                        log_path=vm_log,
                        input_text=_lockdown_finalize_script(fallback_password),
                        check=False,
                    )
                    if "LOCKDOWN_FINALIZATION_OK" not in (proc.stdout or ""):
                        raise RuntimeError(
                            "Lockdown finalization did not reach its success marker; see VM log"
                        )
                    try:
                        qemu.wait(timeout=90)
                    except subprocess.TimeoutExpired:
                        stop_qemu(qemu)
                        raise TimeoutError("Lockdown VM did not power off after finalization")
                    if qemu.returncode not in (0, None):
                        # QEMU normally exits 0 on guest poweroff. Treat another
                        # status as suspicious even if the guest printed success.
                        raise RuntimeError(f"QEMU exited with status {qemu.returncode} after lockdown poweroff")

                building_disk.replace(disk)
                building_vars.replace(vars_file)
                built_count += 1
                print(f"[{vm}] DONE -> {disk.name}")

            except Exception:
                print(f"[{vm}] FAILED — see {vm_log} and {qemu_log}", file=sys.stderr)
                if cfg.run.keep_failed_vm_running:
                    print(f"[{vm}] QEMU left running for inspection on 127.0.0.1:2222.", file=sys.stderr)
                else:
                    try:
                        subprocess.run([*ssh_base(cfg.preparation_host_key), "sudo systemctl poweroff"], check=False)
                        qemu.wait(timeout=20)
                    except Exception:
                        stop_qemu(qemu)
                raise

        print(f"\nBuild complete: {built_count} built, {skipped_count} already complete.")
        return 0
