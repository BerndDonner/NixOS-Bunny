from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from repo_common import assert_git_repo_root, git

from .artifacts import pair_state
from .boot import repart_ready_script
from .config import AppConfig, REPO_ROOT
from .provenance import golden_record_path, new_golden_record, read_record, write_record
from .runtime import (
    check_ssh_port_free,
    copy_qcow2,
    copy_plain,
    pid_alive,
    poweroff_guest,
    ssh_base,
    start_qemu,
    stop_qemu,
    verify_ssh_login,
    wait_for_ssh_service,
)

SESSION_DIR = REPO_ROOT / ".mct-vm"
SESSION_FILE = SESSION_DIR / "golden-session.json"

GIT_MANAGEMENT_NAMES = frozenset({".git", ".gitignore", ".gitattributes", ".gitmodules"})


def _home_overlay_tar_filter(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = PurePosixPath(member.name).parts
    if any(part in GIT_MANAGEMENT_NAMES for part in parts):
        return None
    return member


def verify_qcow2_capacity(image: Path, *, size_gib: int) -> None:
    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        raise FileNotFoundError("Missing required command in PATH: qemu-img")

    proc = subprocess.run(
        [qemu_img, "info", "--output=json", str(image)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    try:
        virtual_size = int(json.loads(proc.stdout)["virtual-size"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not determine QCOW2 virtual size for {image}") from exc

    target_size = size_gib * 1024**3
    if virtual_size != target_size:
        raise RuntimeError(
            f"Built Repart QCOW2 has the wrong logical capacity: "
            f"{virtual_size} bytes != {target_size} bytes ({size_gib} GiB)"
        )
    print(f"Logical QCOW2 capacity verified: {size_gib} GiB")


def _require_no_partial_pair(image: Path, vars_file: Path, *, label: str) -> str:
    state = pair_state(image, vars_file)
    if state == "partial":
        raise RuntimeError(
            f"Inconsistent {label}: expected image and UEFI state together:\n"
            f"  {image}\n  {vars_file}"
        )
    return state


def _session_payload(*, image: Path, vars_file: Path, pid: int) -> dict[str, object]:
    return {
        "pid": pid,
        "image": str(image),
        "vars": str(vars_file),
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }


def _write_session(*, image: Path, vars_file: Path, pid: int) -> None:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(
        json.dumps(_session_payload(image=image, vars_file=vars_file, pid=pid), indent=2) + "\n",
        encoding="utf-8",
    )


def _read_live_session() -> tuple[int, Path, Path] | None:
    if not SESSION_FILE.is_file():
        return None
    try:
        payload = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        pid = int(payload["pid"])
        image = Path(str(payload["image"])).resolve()
        vars_file = Path(str(payload["vars"])).resolve()
    except Exception:
        return None
    if not pid_alive(pid):
        return None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return None
    if "qemu-system" not in cmdline or str(image) not in cmdline:
        return None
    return pid, image, vars_file


def _clear_session() -> None:
    SESSION_FILE.unlink(missing_ok=True)


def ensure_no_live_golden_session() -> None:
    session = _read_live_session()
    if session is None:
        check_ssh_port_free()
        return
    pid, image, _vars = session
    raise RuntimeError(
        f"A golden-image QEMU session is still running (pid {pid}, image {image}). "
        "Shut it down cleanly before changing golden artifacts."
    )


def require_clean_published_source(cfg: AppConfig, *, command: str) -> str:
    """Return the exact published NixOS-Bunny revision for a build."""

    assert_git_repo_root(REPO_ROOT)
    status = git(REPO_ROOT, "status", "--porcelain=v1", "--untracked-files=all")
    if status:
        raise RuntimeError(
            f"{command} requires a clean NixOS-Bunny checkout.\n"
            f"{status}\n"
            "Commit and push the exact intended configuration before building."
        )

    local_head = git(REPO_ROOT, "rev-parse", "HEAD")
    remote = cfg.nixos_bunny_bootstrap_repo
    proc = subprocess.run(
        ["git", "ls-remote", "--exit-code", remote, "HEAD"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(
            f"Could not verify the published NixOS-Bunny bootstrap revision.\n"
            f"  bootstrap repository: {remote}\n"
            f"  Git said: {detail}"
        )

    published_head = proc.stdout.split()[0]
    if local_head != published_head:
        raise RuntimeError(
            f"{command} requires local HEAD to match the published bootstrap revision.\n"
            f"  local HEAD          : {local_head}\n"
            f"  published HEAD      : {published_head}\n"
            f"  bootstrap repository: {remote}\n"
            "Push the exact intended commit before building."
        )

    print(f"NixOS-Bunny source preflight: clean and published ({local_head[:12]})")
    return local_head


def _copy_home_overlay(source_root: Path, *, key: Path) -> None:
    if not source_root.is_dir():
        raise FileNotFoundError(f"Golden overlay is not a directory: {source_root}")

    print(f"Overlaying student home content from {source_root}")
    print("  Git management metadata is excluded: .git, .gitignore, .gitattributes, .gitmodules")
    proc = subprocess.Popen(
        [*ssh_base(key), 'tar --no-same-owner -C "$HOME" -xf -'],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None

    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|") as tf:
            # Add each top-level entry recursively rather than the source root
            # itself. This preserves dotfiles, symlinks and empty directories
            # without changing ownership/mode of $HOME. The filter also prunes
            # nested Git metadata such as submodule .git files/directories.
            for path in sorted(source_root.iterdir(), key=lambda item: item.name):
                if path.name in GIT_MANAGEMENT_NAMES:
                    continue
                tf.add(
                    path,
                    arcname=path.name,
                    recursive=True,
                    filter=_home_overlay_tar_filter,
                )
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass

    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"student home overlay failed (ssh/tar exit {rc})")
    print("Overlay complete.")


def _guest_path(path: str) -> str:
    if path.startswith("~/"):
        return "/home/student/" + path[2:]
    if path.startswith("/"):
        return path
    raise ValueError(
        "[golden_image].browser_start_page must be an absolute guest path or start with '~/'."
    )


def _configure_browser_start_page(*, start_page: str, key: Path) -> None:
    guest_path = _guest_path(start_page)
    script = r'''set -euo pipefail
fail() { echo "ERROR: $*" >&2; exit 1; }

start_page=$1
[[ -f "$start_page" ]] || fail "configured browser start page is missing: $start_page"
start_page=$(realpath "$start_page")
url="file://$start_page"
policy_tmp=$(mktemp)
jq -n --arg url "$url" '{
    HomepageLocation: $url,
    HomepageIsNewTabPage: false,
    ShowHomeButton: true,
    RestoreOnStartup: 4,
    RestoreOnStartupURLs: [$url]
}' > "$policy_tmp"
sudo install -Dm0644 "$policy_tmp" /etc/chromium/policies/managed/mct-classroom.json
rm -f "$policy_tmp"
echo "Chromium start page: $url"
'''
    proc = subprocess.run(
        [*ssh_base(key), f"bash -s -- {shlex.quote(guest_path)}"],
        input=script,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Could not configure Chromium start page: {guest_path}")


def _clean_manual_user_traces(cfg: AppConfig) -> None:
    script = r'''set -euo pipefail

if pgrep -u "$USER" -f '(chromium|/chromium)( |$)' >/dev/null 2>&1; then
    echo "ERROR: Chromium is running; refusing to clean a live profile" >&2
    exit 1
fi

rm -f -- "$HOME/.bash_history"
sudo rm -f -- /root/.bash_history

profile="$HOME/.config/chromium/Default"
if [[ -d "$profile" ]]; then
    rm -f -- \
        "$profile/History" "$profile/History-journal" \
        "$profile/Login Data" "$profile/Login Data-journal" \
        "$profile/Login Data For Account" "$profile/Login Data For Account-journal" \
        "$profile/Cookies" "$profile/Cookies-journal" \
        "$profile/Network/Cookies" "$profile/Network/Cookies-journal" \
        "$profile/Visited Links" "$profile/Top Sites" "$profile/Top Sites-journal" \
        "$profile/Shortcuts" "$profile/Shortcuts-journal" \
        "$profile/Media History" "$profile/Media History-journal" \
        "$profile/Current Session" "$profile/Current Tabs" \
        "$profile/Last Session" "$profile/Last Tabs"

    rm -rf -- \
        "$profile/Sessions" "$profile/Session Storage" "$profile/Local Storage" \
        "$profile/IndexedDB" "$profile/Service Worker" "$profile/WebStorage" \
        "$profile/Shared Dictionary" "$profile/Cache" "$profile/Code Cache" \
        "$profile/GPUCache"
fi

rm -rf -- "$HOME/.cache/chromium"
echo "Manual traces cleaned; Chromium preferences/bookmarks/extensions preserved."
'''
    proc = subprocess.run(
        [*ssh_base(cfg.preparation_host_key), "bash -s"],
        input=script,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("Could not clean Bash/Chromium traces from the golden image")


def _optimize_image_size(cfg: AppConfig) -> None:
    if not cfg.optimize_image_size:
        return
    print("Optimizing image size...")
    proc = subprocess.run([*ssh_base(cfg.preparation_host_key), "sudo fstrim -av"], check=False)
    if proc.returncode != 0:
        print("WARN: image-size optimization (fstrim) returned a non-zero status", file=sys.stderr)


def _find_built_qcow2(out_paths: list[Path]) -> Path:
    candidates: list[Path] = []
    for out in out_paths:
        if out.is_file() and out.suffix == ".qcow2":
            candidates.append(out)
        elif out.is_dir():
            candidates.extend(path for path in out.rglob("*.qcow2") if path.is_file())
    unique = sorted({path.resolve() for path in candidates})
    if len(unique) != 1:
        rendered = "\n  ".join(str(path) for path in unique) or "<none>"
        raise RuntimeError(
            "nix build must produce exactly one QCOW2 artifact; found:\n  " + rendered
        )
    return unique[0]


def _nix_build_generic_qcow2(
    cfg: AppConfig, *, flake_ref: str = ".", out_link: Path | None = None, receipt: dict | None = None
) -> Path:
    if shutil.which("nix") is None:
        raise FileNotFoundError("Missing required command in PATH: nix")
    target = f"{flake_ref}#packages.{cfg.nix_system}.qcow2"
    cmd = ["nix", "build", target, "--no-update-lock-file", "--json"]
    cmd.extend(["--no-link"] if out_link is None else ["--out-link", str(out_link)])
    print("$ " + shlex.join(cmd))
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        check=True,
    )
    results = json.loads(proc.stdout)
    if len(results) != 1 or len(results[0]["outputs"]) != 1:
        raise RuntimeError("Expected exactly one Nix image build output")
    result = results[0]
    if receipt is not None:
        receipt.update(drvPath=result["drvPath"], outputs=result["outputs"])
    return _find_built_qcow2([Path(path) for path in result["outputs"].values()])


def build_golden(cfg: AppConfig) -> int:
    """Build and automatically prepare a new golden image for manual GUI work.

    The command intentionally leaves QEMU running and keeps the disk under a
    ``.building`` name. The manual golden becomes the stable
    ``golden-*.qcow2`` only when ``finalize-golden`` starts after a clean manual
    shutdown.
    """

    ensure_no_live_golden_session()
    base_state = _require_no_partial_pair(cfg.golden_image, cfg.golden_vars, label="manual golden")
    building_state = _require_no_partial_pair(
        cfg.golden_building_image, cfg.golden_building_vars, label="building golden"
    )
    finalized_state = _require_no_partial_pair(
        cfg.golden_finalized_image, cfg.golden_finalized_vars, label="finalized golden"
    )
    finalizing_state = _require_no_partial_pair(
        cfg.golden_finalizing_image, cfg.golden_finalizing_vars, label="finalizing golden"
    )

    if base_state == "complete" and building_state == "complete":
        raise RuntimeError(
            "Both the stable manual golden and a .building golden exist. "
            "Refusing to guess which manual lineage to use. Resolve this with reset-golden."
        )
    if base_state == "complete":
        print(f"Manual golden already exists; build-golden skips it: {cfg.golden_image}")
        print("Use reset-golden if you intentionally want to start the golden workflow from scratch.")
        return 0
    if finalized_state == "complete" or finalizing_state == "complete":
        raise RuntimeError(
            "A finalized/finalizing golden exists but the protected manual golden is missing. "
            "Refusing to start a second golden lineage beside it. Use reset-golden to resolve this explicitly."
        )
    if building_state == "complete":
        print(f"A golden work image already exists: {cfg.golden_building_image}")
        print("Use manual-golden to start or resume manual work.")
        print("Use reset-golden if this work image should be discarded.")
        return 0

    revision = require_clean_published_source(cfg, command="build-golden")

    print("Build golden image and prepare it for manual work")
    print(f"  work image            : {cfg.golden_building_image}")
    print(f"  work UEFI state       : {cfg.golden_building_vars}")
    print(f"  logical disk capacity : {cfg.image_disk_size_gib} GiB")
    overlays = cfg.selected_repositories("golden")
    for repo in overlays:
        if not repo.path.is_dir():
            raise FileNotFoundError(f"Missing golden overlay: {repo.path}")
        print(f"  student home overlay  : {repo.path}")
    print("  browser start page    : deliberately deferred to finalize-golden")
    print("  automatic preparation  : isolated headless boot")
    print("  manual GUI boot         : starts only after preparation has powered off")
    print("  Arduino USB passthrough : enabled for manual hardware test")

    if cfg.run.dry_run:
        print("Dry run: would build/copy the QCOW2, prepare it headlessly, power it off, then start the manual GUI VM.")
        return 0

    cfg.vm_images_dir.mkdir(parents=True, exist_ok=True)
    # Only an automatically prepared pair may enter the manual phase.
    cfg.golden_preparing_image.unlink(missing_ok=True)
    cfg.golden_preparing_vars.unlink(missing_ok=True)
    receipt = {}
    built = _nix_build_generic_qcow2(cfg, flake_ref=f"git+file://{REPO_ROOT}?rev={revision}", receipt=receipt)
    print(f"Copying Nix QCOW2 {built} -> {cfg.golden_preparing_image}")
    copy_qcow2(built, cfg.golden_preparing_image)
    verify_qcow2_capacity(
        cfg.golden_preparing_image,
        size_gib=cfg.image_disk_size_gib,
    )

    # Automatic mutations happen in a separate headless boot.  This removes the
    # race where SDDM/Plasma could start using /home/student while SSH
    # provisioning was still overlaying files into that same home directory.
    prep_qemu = start_qemu(
        arch=cfg.arch,
        disk=cfg.golden_preparing_image,
        vars_file=cfg.golden_preparing_vars,
        headless=True,
        discard=True,
    )

    try:
        _write_session(image=cfg.golden_preparing_image, vars_file=cfg.golden_preparing_vars, pid=prep_qemu.pid)
        print("Waiting for provisioning SSH in isolated headless boot...")
        wait_for_ssh_service(qemu=prep_qemu)
        verify_ssh_login(cfg.preparation_host_key)

        # SSH alone does not establish that the early Repart service worked.
        print("Verifying Repart first-boot initialization...")
        subprocess.run(
            [*ssh_base(cfg.preparation_host_key), "sudo -n bash -s"],
            input=repart_ready_script(), text=True, check=True,
        )

        for repo in overlays:
            _copy_home_overlay(repo.path, key=cfg.preparation_host_key)
        if not overlays:
            print("No golden overlays configured; overlay skipped.")


        if not cfg.golden_preparing_vars.is_file():
            raise FileNotFoundError(
                f"QEMU did not create the expected UEFI state: {cfg.golden_preparing_vars}"
            )

        print("Automatic preparation complete; powering off preparation boot...")
        poweroff_guest(key=cfg.preparation_host_key, qemu=prep_qemu)

        write_record(golden_record_path(cfg.golden_image), new_golden_record(cfg, revision, receipt))
        cfg.golden_preparing_image.replace(cfg.golden_building_image)
        cfg.golden_preparing_vars.replace(cfg.golden_building_vars)
        _clear_session()
    except (Exception, KeyboardInterrupt):
        if cfg.run.keep_failed_vm_running and prep_qemu.poll() is None:
            _write_session(image=cfg.golden_preparing_image,
                           vars_file=cfg.golden_preparing_vars, pid=prep_qemu.pid)
            print(f"Preparation VM left running for diagnosis (pid {prep_qemu.pid}).", file=sys.stderr)
        else:
            stop_qemu(prep_qemu)
            _clear_session()
        raise
    return open_manual_golden(cfg)


def open_manual_golden(cfg: AppConfig) -> int:
    if _require_no_partial_pair(cfg.golden_building_image, cfg.golden_building_vars,
                                label="manual work image") != "complete":
        raise RuntimeError("No automatically prepared Golden work pair. Run build-golden first.")
    if any(path.exists() for path in (cfg.golden_preparing_image, cfg.golden_preparing_vars,
                                     cfg.golden_image, cfg.golden_vars)):
        raise RuntimeError("Conflicting Golden phases; resolve before starting manual work.")
    record = read_record(golden_record_path(cfg.golden_image))
    if record.get("arch") != cfg.arch:
        raise ValueError("Manual Golden architecture differs from preparation record")
    session = _read_live_session()
    if session is not None:
        if session[1:] != (cfg.golden_building_image.resolve(), cfg.golden_building_vars.resolve()):
            ensure_no_live_golden_session()
        print(f"Manual Golden is already running (pid {session[0]}).")
        return 0
    if cfg.run.dry_run:
        print("Dry run: would start manual Golden.")
        return 0
    qemu = start_qemu(arch=cfg.arch, disk=cfg.golden_building_image,
                      vars_file=cfg.golden_building_vars, headless=False,
                      discard=True, arduino=True)
    try:
        _write_session(image=cfg.golden_building_image, vars_file=cfg.golden_building_vars,
                       pid=qemu.pid)
        wait_for_ssh_service(qemu=qemu)
    except (Exception, KeyboardInterrupt):
        if not cfg.run.keep_failed_vm_running or qemu.poll() is not None:
            stop_qemu(qemu)
            _clear_session()
        raise
    print("The visible Golden VM is ready for manual setup.")
    return 0


def finalize_golden(cfg: AppConfig) -> int:
    """Finalize a powered-off manual golden without ever modifying it in-place."""

    finalized_state = _require_no_partial_pair(
        cfg.golden_finalized_image, cfg.golden_finalized_vars, label="finalized golden"
    )
    if finalized_state == "complete":
        read_record(golden_record_path(cfg.golden_finalized_image))
        print(f"Finalized golden already exists; skipping: {cfg.golden_finalized_image}")
        print("Use reset-finalized-golden if you intentionally want to finalize the manual golden again.")
        return 0

    ensure_no_live_golden_session()
    _clear_session()

    base_state = _require_no_partial_pair(cfg.golden_image, cfg.golden_vars, label="manual golden")
    building_state = _require_no_partial_pair(
        cfg.golden_building_image, cfg.golden_building_vars, label="building golden"
    )

    if any(path.exists() for path in (cfg.golden_preparing_image, cfg.golden_preparing_vars)):
        raise RuntimeError("Automatic preparation is incomplete; run build-golden first.")
    manual_record = read_record(golden_record_path(cfg.golden_image))
    if manual_record["arch"] != cfg.arch or manual_record["bootstrap_repo"] != cfg.nixos_bunny_bootstrap_repo:
        raise ValueError("Golden preparation provenance differs; use the original configuration or a new lineage.")
    if base_state == "missing":
        if building_state != "complete":
            raise FileNotFoundError(
                "No powered-off manual golden is available. Run build-golden first."
            )
        # The manual work is now complete. Publish that valuable source under
        # its stable name before making the finalization copy.
        print(f"Promoting manual work image: {cfg.golden_building_image} -> {cfg.golden_image}")
        if not cfg.run.dry_run:
            cfg.golden_building_image.replace(cfg.golden_image)
            cfg.golden_building_vars.replace(cfg.golden_vars)
    elif building_state == "complete":
        raise RuntimeError(
            "Both the stable manual golden and a .building golden exist. "
            "Refusing to guess which contains the intended manual work. Use reset-golden to resolve this explicitly."
        )

    print("Finalize golden image from a protected copy")
    print(f"  protected manual image: {cfg.golden_image}")
    print(f"  working copy          : {cfg.golden_finalizing_image}")
    print(f"  final output          : {cfg.golden_finalized_image}")
    print("  manual trace cleanup  : Bash history + sensitive Chromium state")
    print(f"  browser start page    : {cfg.browser_start_page}")
    print(f"  optimize image size   : {cfg.optimize_image_size}")

    if cfg.run.dry_run:
        print("Dry run: would copy the manual golden to .finalizing, clean it, shut it down, then rename to .finalized.")
        return 0

    # .finalizing is explicitly transient: never continue from a failed prior
    # attempt. Always start from the protected manual golden.
    cfg.golden_finalizing_image.unlink(missing_ok=True)
    cfg.golden_finalizing_vars.unlink(missing_ok=True)
    copy_qcow2(cfg.golden_image, cfg.golden_finalizing_image)
    copy_plain(cfg.golden_vars, cfg.golden_finalizing_vars)

    qemu = start_qemu(
        arch=cfg.arch,
        disk=cfg.golden_finalizing_image,
        vars_file=cfg.golden_finalizing_vars,
        headless=True,
        discard=True,
    )
    try:
        _write_session(image=cfg.golden_finalizing_image, vars_file=cfg.golden_finalizing_vars, pid=qemu.pid)
        wait_for_ssh_service(qemu=qemu)
        verify_ssh_login(cfg.preparation_host_key)
        _clean_manual_user_traces(cfg)
        _configure_browser_start_page(
            start_page=cfg.browser_start_page,
            key=cfg.preparation_host_key,
        )
        _optimize_image_size(cfg)
        print("Shutting down finalizing golden cleanly...")
        poweroff_guest(key=cfg.preparation_host_key, qemu=qemu)

        cfg.golden_finalizing_image.replace(cfg.golden_finalized_image)
        cfg.golden_finalizing_vars.replace(cfg.golden_finalized_vars)
        from uuid import uuid4
        write_record(golden_record_path(cfg.golden_finalized_image), {
            **manual_record, "generation": str(uuid4()), "manual_generation": manual_record["generation"],
            "browser_start_page": cfg.browser_start_page, "optimize_image_size": cfg.optimize_image_size,
        })
        _clear_session()
        print(f"Golden image finalized successfully: {cfg.golden_finalized_image}")
        print(f"Protected manual source remains unchanged: {cfg.golden_image}")
        return 0
    except (Exception, KeyboardInterrupt):
        if cfg.run.keep_failed_vm_running and qemu.poll() is None:
            print(f"Golden VM left running for diagnosis (pid {qemu.pid}).", file=sys.stderr)
            _write_session(
                image=cfg.golden_finalizing_image,
                vars_file=cfg.golden_finalizing_vars,
                pid=qemu.pid,
            )
        else:
            stop_qemu(qemu)
            _clear_session()
        raise
