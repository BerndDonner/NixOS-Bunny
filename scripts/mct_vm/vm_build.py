from __future__ import annotations

import getpass
import json
import shlex
import subprocess
import sys
import tempfile
import warnings
from datetime import datetime
from pathlib import Path

from .artifacts import image_artifacts
from .config import AppConfig, Repository
from .csv_model import CsvRow, require_fields, validate_identities
from .golden import require_clean_published_source
from .private_devices import active_build_rows
from . import learning_path
from .runtime import (
    copy_qcow2,
    copy_plain,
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


def _sync_configuration_script() -> str:
    return r'''set -euo pipefail

revision=$1
cd "$HOME/NixOS-Bunny"
[[ -z "$(git status --porcelain=v1 --untracked-files=all)" ]] || {
    echo "ERROR: Golden NixOS-Bunny checkout is not clean" >&2
    exit 1
}
git fetch origin
git switch master
git merge --ff-only "$revision"
[[ "$(git rev-parse HEAD)" == "$revision" ]] || {
    echo "ERROR: NixOS-Bunny HEAD differs from requested $revision" >&2
    exit 1
}
echo "NixOS-Bunny configuration synchronized: $revision (master)"
'''


def _provision_repo_script() -> str:
    return r'''set -euo pipefail

mode=$1
repo=$2
branch=$3
course=$4
student=$5
full_name=$6
email=$7
bundle_path=$8
forgejo_url=$9
workspace=${10:-}
repo_dir="$HOME/$repo"

fail() { echo "ERROR: $*" >&2; exit 1; }
expect_config() {
    local key=$1 expected=$2 actual
    actual=$(git config --global --includes --get "$key" 2>/dev/null || true)
    [[ "$actual" == "$expected" ]] || fail "$key: expected '$expected', got '${actual:-<unset>}'"
}

# Only Git reads this file; it is not a Nix expression or Home Manager source.
(
umask 077
mkdir -p "$HOME/.config/mct"
chmod 700 "$HOME/.config/mct"
identity=$(mktemp "$HOME/.config/mct/identity.XXXXXX")
trap 'rm -f -- "$identity"' EXIT
git config --file "$identity" user.name "$full_name"
git config --file "$identity" user.email "$email"
mv -f -- "$identity" "$HOME/.config/mct/identity.gitconfig"
trap - EXIT
)
expect_config user.name "$full_name"
expect_config user.email "$email"
[[ "$mode" == classroom || "$mode" == lockdown || "$mode" == plain ]] || fail "unknown mode: $mode"
[[ "$repo" != . && "$repo" != .. && "$repo" != */* && -n "$repo" ]] || fail "invalid repository name"
[[ -f "$bundle_path" ]] || fail "Git bundle is missing: $bundle_path"
[[ ! -e "$repo_dir" && ! -L "$repo_dir" ]] || fail "$repo_dir already exists; use a clean golden image"

# Import local branches as local branches, not as disposable tracking refs.
# The bundle is the reviewed starting state; no server is contacted here.
git init --initial-branch="$branch" "$repo_dir"
cd "$repo_dir"
git fetch --no-tags --update-head-ok "$bundle_path" 'refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*'
if [[ "$mode" == classroom && "$student" != donner ]]; then
    if ! git show-ref --verify --quiet "refs/heads/$branch"; then
        # A teacher checkout may have the student's work only as a tracking ref.
        if [[ -n "$(git bundle list-heads "$bundle_path" "refs/remotes/origin/$branch")" ]]; then
            git fetch --no-tags --update-head-ok "$bundle_path" "refs/remotes/origin/$branch:refs/heads/$branch"
        else
            git branch "$branch" refs/heads/master
        fi
    fi
fi
git show-ref --verify --quiet "refs/heads/$branch" || fail "missing branch: $branch"
git switch --discard-changes "$branch"
git reset --hard "refs/heads/$branch"
git remote add origin "$forgejo_url"

set_upstream() {
    git config --local "branch.$1.remote" origin
    git config --local "branch.$1.merge" "refs/heads/$1"
}
if [[ "$mode" == lockdown ]]; then
    while IFS= read -r local_branch; do
        set_upstream "$local_branch"
    done < <(git for-each-ref --format='%(refname:strip=2)' refs/heads)
else
    set_upstream "$branch"
fi

if [[ "$mode" == classroom ]]; then
    [[ -f _config/setup.sh ]] || fail "classroom setup script is missing"
    if grep -Eq '\.continue/config\.yaml|arduino-cli\.yaml' _config/setup.sh; then
        fail "course repository contains an obsolete _config/setup.sh; publish the fixed MCT template first"
    fi
    [[ ! -e arduino-cli.yaml ]] || fail "obsolete arduino-cli.yaml is still present in the course repository"
fi
if [[ "$mode" == classroom ]]; then
    bash _config/setup.sh --student "$student"
    [[ "$(git config --local --get mct.student)" == "$student" ]] || fail "wrong repository-local student identity"
elif [[ "$mode" == lockdown && -f _config/setup.sh ]]; then
    bash _config/setup.sh
fi

if [[ -n "$workspace" ]]; then
    printf '%s\n' "$workspace" > "$HOME/MCT.code-workspace"
else
    jq -n --arg repo "$repo" '{folders: [{path: $repo}]}' > "$HOME/MCT.code-workspace"
fi
[[ "$(git branch --show-current)" == "$branch" ]] || fail "wrong Git branch"
[[ "$(git remote)" == origin ]] || fail "finished repository must contain only origin"
[[ "$(git remote get-url origin)" == "$forgejo_url" ]] || fail "wrong origin URL"
[[ "$(git config --local --get "branch.$branch.remote")" == origin ]] || fail "wrong branch remote"
[[ "$(git config --local --get "branch.$branch.merge")" == "refs/heads/$branch" ]] || fail "wrong branch merge metadata"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    git status --short
    fail "versioned repository files changed during provisioning"
fi
rm -f -- "$bundle_path"
echo "Repository installed: $repo_dir ($branch) -> $forgejo_url"
'''


def _validate_guest_script() -> str:
    return r'''set -euo pipefail

mode=$1
vm=$2
repo=$3
branch=$4
student=$5
workspace=${6:-}
repo_dir="$HOME/$repo"
fail() { echo "ERROR: $*" >&2; exit 1; }

[[ "$(hostname)" == "$vm" ]] || fail "wrong hostname"
[[ -d "$HOME/reference" ]] || fail "offline documentation is missing"
command -v code >/dev/null || fail "VS Code command 'code' is missing"
command -v chromium >/dev/null || fail "Chromium command is missing"
[[ -f "$HOME/.continue/config.yaml" ]] || fail "Continue configuration is missing"
[[ -d "$repo_dir/.git" ]] || fail "repository is missing"
cd "$repo_dir"
[[ "$(git branch --show-current)" == "$branch" ]] || fail "wrong Git branch"
if [[ -n "$workspace" ]]; then
    jq -e --argjson expected "$workspace" '. == $expected' "$HOME/MCT.code-workspace" >/dev/null || fail "wrong MCT.code-workspace"
else
    jq -e --arg repo "$repo" '.folders == [{"path": $repo}] and ((keys | sort) == ["folders"])' \
        "$HOME/MCT.code-workspace" >/dev/null || fail "wrong MCT.code-workspace"
fi

if [[ "$mode" == classroom ]]; then
    [[ "$(git config --local --get mct.student)" == "$student" ]] || fail "wrong repository-local student identity"
    [[ "$(git config --local --get core.hooksPath 2>/dev/null || true)" == "_config/hooks" ]] || fail "course hooks are not active"
    git config --local --get-all include.path | grep -Fxq '../_config/gitconfig' || fail "course gitconfig include is missing"
    [[ -f .vscode/settings.json && -f .vscode/launch.json ]] || fail "VS Code course settings are missing"
    if [[ "$student" != donner ]]; then
        grep -Fq '"files.readonlyInclude"' .vscode/settings.json || fail "VS Code read-only protection is missing"
        grep -Fq "$student" .vscode/settings.json || fail "VS Code settings do not contain the student login"
    fi
fi

echo "Validation OK: $vm / $repo / $branch"
'''


def _prompt_lockdown_password() -> str:
    # getpass must not fall back to echoed input on a non-interactive terminal.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Shared exam root password (teacher only): ")
        confirmation = getpass.getpass("Repeat password (use the same one when resuming): ")
    if not password or any(char in password for char in "\r\n\x00"):
        raise ValueError("Password must not be empty or contain CR, LF or NUL")
    if password == "mct":
        raise ValueError("The exam root password must differ from the initial student password")
    if password != confirmation:
        raise ValueError("Passwords do not match")
    return password


def _lockdown_boot_validation_script() -> str:
    # The NixOS 26.11 systemd-boot builder names entries by content hash;
    # older builders use generation numbers. Validate the actual boot target.
    return r'''verify_lockdown_boot_entries() (
    shopt -s nullglob nocaseglob
    local esp=$1 current_system=$2
    local -a entries=("$esp"/loader/entries/*.conf)
    local -a ukis=("$esp"/EFI/Linux/*.efi)
    [[ "${#entries[@]}" -eq 1 ]] || fail "expected exactly one boot entry, found ${#entries[@]}"
    [[ "${#ukis[@]}" -eq 0 ]] || fail "unexpected UKI on the ESP"
    [[ "${entries[0]##*/}" != nixos-bootstrap.conf ]] || fail "initial Repart boot entry remains"
    # Check that the only entry starts this very system, not an earlier Golden
    # or classroom generation. Reject missing/ambiguous init= parameters.
    awk -v expected="init=$current_system/init" '
        $1 == "options" { for (i = 2; i <= NF; i++) if ($i ~ /^init=/) {
            count++; if ($i == expected) matched++
        } }
        END { exit !(count == 1 && matched == 1) }
    ' "${entries[0]}" || fail "boot entry does not select the current lockdown system"
)
'''


def _lockdown_finalize_script(password: str) -> str:
    script = _lockdown_boot_validation_script() + r'''set -euo pipefail

target=$1
expected_hostname=$2
fail() { echo "ERROR: $*" >&2; exit 1; }

echo "Switching to final lockdown generation: $target"
nixos-rebuild switch --flake "/home/student/NixOS-Bunny#$target"

# Keep only the current system generation so the bootloader cannot be used to
# select an older classroom generation without the exam firewall.
nix-env --profile /nix/var/nix/profiles/system --delete-generations old
/run/current-system/bin/switch-to-configuration boot

generation_count=$(nix-env --profile /nix/var/nix/profiles/system --list-generations | sed '/^[[:space:]]*$/d' | wc -l)
[[ "$generation_count" -eq 1 ]] || fail "expected exactly one NixOS system generation, found $generation_count"
verify_lockdown_boot_entries /boot "$(readlink -f /run/current-system)"
[[ "$(cat /etc/hostname)" == "$expected_hostname" ]] || fail "/etc/hostname is not $expected_hostname"
systemctl is-enabled --quiet mct-exam-firewall || fail "mct-exam-firewall is not enabled"
systemctl is-active --quiet mct-exam-firewall || fail "mct-exam-firewall is not active"

if command -v nft >/dev/null 2>&1; then
    nft list table inet mct_exam >/dev/null || fail "mct_exam nftables table is missing"
fi

# Set only the shared teacher root password after the lockdown switch.
# Keep the student login and KWallet password independent of administration.
# The password never enters Nix evaluation/the Nix store and is not logged.
printf '%s:%s\n' root __PASSWORD__ | chpasswd

fstrim -av || true
echo "LOCKDOWN_FINALIZATION_OK"
systemctl poweroff
'''
    return script.replace("__PASSWORD__", shlex.quote(password))


def _prepare_repo_bundle(
    repo: Path,
    temp_dir: Path,
    *,
    label: str,
    require_clean: bool,
    name: str | None = None,
    fixed_branch: str | None = None,
    mirror_origin: str | None = None,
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
    if fixed_branch:
        branch = fixed_branch
    if not branch:
        raise RuntimeError(f"{label.capitalize()} repository must have a named current branch: {repo}")

    name = name or repo.name
    bundle = temp_dir / f"{name}.bundle"
    refs = [f"refs/heads/{fixed_branch}"] if fixed_branch else ["--all"]
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bundle), *refs], check=True)
    if mirror_origin:
        ref = f"refs/heads/{branch}"
        local = subprocess.check_output(["git", "bundle", "list-heads", str(bundle), ref], text=True).strip()
        require_matching_mirror(mirror_origin, ref, local)
    subprocess.run(
        ["git", "-C", str(repo), "bundle", "verify", str(bundle)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return bundle, name, branch


def require_matching_mirror(origin: str, ref: str, local: str) -> None:
    remote = subprocess.check_output(["git", "ls-remote", "--exit-code", origin, ref], text=True).strip()
    if not local or local.split() != remote.split():
        raise RuntimeError(f"Forgejo mirror {origin} does not match the bundle for {ref}. "
                           "Publish the source branch and wait for Forgejo to synchronize.")


def _prepare_bundles(cfg: AppConfig, rows: list[CsvRow], temp_dir: Path):
    result = {}
    by_name = {}
    for course in sorted({row.raw["course"].strip() for row in rows}):
        entries = []
        for repo in cfg.selected_repositories(cfg.mode, course):
            if repo.name not in by_name:
                fixed = repo.checkout if repo.checkout not in ("classroom", "source-branch") else None
                by_name[repo.name] = _prepare_repo_bundle(
                    repo.path, temp_dir, label=repo.name,
                    require_clean=repo.checkout != "classroom", name=repo.name,
                    fixed_branch=fixed, mirror_origin=repo.origin if repo.setup == "learning-path" else None,
                )
            entries.append((repo, *by_name[repo.name]))
        result[course] = entries
    return result


def _guest_branch(repo: Repository, student: str, source_branch: str) -> str:
    if repo.checkout == "classroom":
        return "master" if student == "donner" else student
    if repo.checkout == "source-branch":
        return source_branch
    return repo.checkout


def _workspace(repos: list[Repository]) -> str:
    return json.dumps({"folders": [{"path": repo.name} for repo in repos if repo.setup != "learning-path"]})


def _describe_row(cfg: AppConfig, row: CsvRow) -> None:
    course = row.raw["course"].strip()
    student = row.raw["forgejo"].strip()
    artifacts = image_artifacts(row.vm)
    print(f"{row.vm}:")
    print(f"  output    : {artifacts.qcow2(cfg.vm_artifacts_dir)}")
    print(f"  identity  : {row.raw['full_name']} <{row.raw['email']}> / {student}")
    print(f"  course    : {course}")
    for repo in cfg.selected_repositories(cfg.mode, course):
        print(f"  repository: {repo.name} <- {repo.path}")
        print(f"  origin    : {repo.guest_origin(student)} (configured only; no login/push)")
        print(f"  branch    : {_guest_branch(repo, student, '(local current branch)')}")
    if cfg.mode == "lockdown":
        print(f"  final Nix : .#{row.vm}")


def _final_pair_state(disk: Path, vars_file: Path) -> str:
    if disk.is_file() and vars_file.is_file():
        return "complete"
    if not disk.exists() and not vars_file.exists():
        return "missing"
    return "partial"


def build_vms(cfg: AppConfig) -> int:
    validate_identities(cfg)
    rows = active_build_rows(cfg)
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

    print(f"Build VMs from finalized golden ({cfg.mode})")
    print(f"  source: {cfg.golden_finalized_image}")
    for row in rows:
        _describe_row(cfg, row)

    if cfg.run.dry_run:
        print("Dry run: finished VM outputs would be skipped; missing ones would be rebuilt from the finalized golden.")
        return 0

    # Resolve existing output before prompting or preparing bundles. A resumed
    # build needs the same shared password as the earlier successful VMs.
    pending = []
    for row in rows:
        artifacts = image_artifacts(row.vm)
        state = _final_pair_state(artifacts.qcow2(cfg.vm_artifacts_dir), artifacts.vars(cfg.vm_artifacts_dir))
        if state == "partial":
            raise RuntimeError(f"Inconsistent finished VM artifacts for {row.vm}; run reset-vms")
        if state == "complete":
            print(f"{row.vm}: finished output exists — SKIP")
        else:
            pending.append(row)
    skipped_count = len(rows) - len(pending)
    if not pending:
        print(f"Build complete: 0 built, {skipped_count} already complete.")
        return 0

    configuration_revision = require_clean_published_source(cfg, command="build-vms")
    root_password = _prompt_lockdown_password() if cfg.mode == "lockdown" else None
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_log_dir = cfg.logs_dir / f"build-vms-{cfg.mode}-{timestamp}"
    run_log_dir.mkdir(parents=True, exist_ok=True)
    print(f"Logs: {run_log_dir}")

    cfg.vm_artifacts_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mct-vm-bundles-") as temp_name:
        bundles = _prepare_bundles(cfg, pending, Path(temp_name))
        for course, entries in bundles.items():
            for _repo, _bundle, name, branch in entries:
                print(f"Repository bundle ready: {name} ({branch}, course {course})")

        built_count = 0
        for index, row in enumerate(pending, start=1):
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

            print(f"\n=== [{index}/{len(pending)}] {vm}: {full_name} / {course} / {student} ===")
            if building_disk.exists() or building_vars.exists():
                # A .building pair is never a finished result. Ensure it is not
                # still open by a diagnostic QEMU before discarding it.
                check_ssh_port_free()
                print(f"[{vm}] discarding stale .building artifacts from an interrupted run")
                building_disk.unlink(missing_ok=True)
                building_vars.unlink(missing_ok=True)

            print(f"[{vm}] copying finalized golden -> temporary VM")
            copy_qcow2(cfg.golden_finalized_image, building_disk)
            copy_plain(cfg.golden_finalized_vars, building_vars)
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

                print(f"[{vm}] synchronizing NixOS-Bunny to {configuration_revision[:12]}...")
                _run_logged(
                    remote_script_command(cfg.preparation_host_key, [configuration_revision]),
                    log_path=vm_log,
                    input_text=_sync_configuration_script(),
                )
                # The prepare configuration has the final hostname but no exam firewall.
                target = vm if cfg.mode == "classroom" else f"{vm}-prepare"
                print(f"[{vm}] nixos-rebuild -> .#{target}")
                _run_logged(
                    [*ssh_base(cfg.preparation_host_key), f"sudo nixos-rebuild switch --flake /home/student/NixOS-Bunny#{shlex.quote(target)}"],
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

                workspace = _workspace([entry[0] for entry in bundles[course]])
                for repo, bundle, repo_name, source_branch in bundles[course]:
                    repo_branch = _guest_branch(repo, student, source_branch)
                    forgejo_url = repo.guest_origin(student)
                    print(f"[{vm}] installing {repo_name} ({repo_branch})...")
                    remote_bundle = "/tmp/mct-repo.bundle"
                    _copy_binary_via_ssh(
                        source=bundle, remote_path=remote_bundle,
                        key=cfg.preparation_host_key, log_path=vm_log,
                    )
                    if repo.setup == "learning-path":
                        _run_logged(
                            remote_script_command(cfg.preparation_host_key, [
                                remote_bundle, repo_branch, forgejo_url, cfg.nix_system,
                            ]),
                            log_path=vm_log, input_text=learning_path.provision_script(),
                        )
                        continue
                    provision_mode = cfg.mode if repo.checkout in ("classroom", "source-branch") else "plain"
                    _run_logged(
                        remote_script_command(cfg.preparation_host_key, [
                            provision_mode, repo_name, repo_branch, course, student, full_name,
                            email, remote_bundle, forgejo_url, workspace,
                        ]),
                        log_path=vm_log, input_text=_provision_repo_script(),
                    )
                    _run_logged(
                        remote_script_command(cfg.preparation_host_key, [
                            provision_mode, vm, repo_name, repo_branch, student, workspace,
                        ]),
                        log_path=vm_log, input_text=_validate_guest_script(),
                    )
                if cfg.mode == "classroom":
                    if cfg.optimize_image_size:
                        _run_logged(
                            [*ssh_base(cfg.preparation_host_key), "sudo fstrim -av"],
                            log_path=vm_log, check=False,
                        )
                    poweroff_guest(key=cfg.preparation_host_key, qemu=qemu)
                else:
                    # The lockdown switch must be the last SSH session. Once the
                    # firewall is active, new provisioning SSH connections are
                    # intentionally blocked. Cleanup, validation and poweroff all
                    # happen inside this already-established connection.
                    target = vm
                    assert root_password is not None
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
                        input_text=_lockdown_finalize_script(root_password),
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
