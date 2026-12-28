#!/usr/bin/env python3
"""Windows deployment: protected staging, remote SYSTEM tasks, per-VM ACLs.

Emergency mode skips network verification, never NTFS protection. See
 doc/README_rollout.md for operational prerequisites and recovery.
"""

from __future__ import annotations

import csv
import base64
import json
import datetime as _dt
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional, Dict

from .artifacts import image_artifacts, is_sha256, read_checksum_sidecar, sha256_file
from .assignments import is_encrypted_assignment
from .config import RolloutConfig, SCRIPTS_ROOT
from .csv_model import CsvRow, read_rollout_csv
from .selection import select_rows
from .stage import validate_staged_medium
from .provenance import identity
from .windows_acl import Layout, validate_account, validate_root, validate_windows_rows

# ------------------------
# Logging / helpers
# ------------------------

def _now_ts() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(level: str, msg: str, *, logfile: Optional[str] = None) -> None:
    line = f"[{_now_ts()}] {level.upper():5s} {msg}"
    print(line)
    if logfile:
        try:
            with open(logfile, "a", encoding="utf-8", errors="replace") as f:
                f.write(line + "\n")
        except OSError:
            pass


def make_logfile(logdir: str) -> str:
    os.makedirs(logdir, exist_ok=True)
    ts = _dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return os.path.join(logdir, f"rollout-{ts}.log")


def ping_host(pc: str, *, timeout_ms: int, logfile: Optional[str]) -> bool:
    # Only a fast "skip offline host" heuristic.
    p = subprocess.run(
        ["ping", "-n", "1", "-w", str(int(timeout_ms)), pc],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ok = (p.returncode == 0)
    if not ok:
        log("WARN", f"Ping failed: {pc}", logfile=logfile)
        return False
    return True


def robocopy_one(
    src_dir: str,
    dst_dir: str,
    filename: str,
    *,
    retries: int,
    dry_run: bool,
    logfile: Optional[str],
) -> None:
    if dry_run:
        log("INFO", f"[dry-run] robocopy {src_dir} {dst_dir} {filename}", logfile=logfile)
        return
    cmd = [
        "robocopy", src_dir, dst_dir, filename,
        f"/R:{max(0, int(retries))}", "/W:2",
        "/COPY:DAT", "/NFL", "/NDL", "/NP", "/NJH", "/NJS",
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    rc = p.returncode
    # Robocopy uses bitmask exit codes; >= 8 indicates a failure.
    if rc >= 8:
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        snippet = "\n".join([x for x in [out, err] if x][:8])
        raise RuntimeError(f"robocopy failed rc={rc}\n{snippet}")


def read_text_file(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def write_text_file(path: str, content: str, *, dry_run: bool, logfile: Optional[str]) -> None:
    if dry_run:
        log("INFO", f"[dry-run] write {path}", logfile=logfile)
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(content)


def _win_join(a: str, b: str) -> str:
    a = a.rstrip("\\/")
    b = b.lstrip("\\/")
    return a + "\\" + b


def _to_unc(pc: str, target_dir: str) -> str:
    td = target_dir.replace("/", "\\")
    td_rel = td[3:] if len(td) >= 3 and td[1:3] == ":\\" else td.lstrip("\\")
    return rf"\\{pc}\C$\{td_rel}"


# ------------------------
# Local Task Scheduler COM client (remote RPC, numeric status)
# ------------------------

class RemoteCommandFailed(RuntimeError):
    """The task completed with a failure and was successfully removed."""


def run_remote_task(*, pc: str, kind: str, component: str, exe: str,
                    arguments: str, cwd: str, timeout_sec: int, poll_sec: float,
                    logfile: Optional[str], guard_dir: str) -> None:
    name = f"MCT_SecureRollout_{kind}_{component}_{time.time_ns()}"
    payload = base64.b64encode(json.dumps({
        "pc": pc, "name": name, "exe": exe, "args": arguments, "cwd": cwd,
        "timeout": max(1, int(timeout_sec)), "poll_ms": max(200, int(poll_sec * 1000)),
    }).encode()).decode("ascii")
    helper = Path(__file__).with_name("windows_task.ps1")
    guard = Path(_to_unc(pc, guard_dir)) / "task.pending"
    with guard.open("x", encoding="utf-8") as f:
        f.write(name + "\n")
    log("INFO", f"Remote SYSTEM task {pc}: {name}", logfile=logfile)
    try:
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-File", str(helper), payload],
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=max(1, int(timeout_sec)) + 90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Task state/cleanup uncertain: {pc} {name}: {exc}") from exc
    if proc.returncode:
        raise RuntimeError(f"Task infrastructure/cleanup failed: {pc} {name}: {proc.stderr} {proc.stdout}")
    status = json.loads(proc.stdout)
    if "not_started" in status:
        guard.unlink()  # the helper failed before attempting registration
        raise RemoteCommandFailed(f"Task not registered on {pc}: {status['not_started']}")
    result = status["result"]
    guard.unlink()  # only after the helper confirmed the task has been deleted
    if result != 0:
        raise RemoteCommandFailed(f"Remote task exited {result}: {pc} {name}")


# ------------------------
# Hashing (normal mode)
# ------------------------

def _hash_from_output(output: str) -> str | None:
    for line in output.splitlines():
        candidate = line.strip().replace(" ", "")
        if is_sha256(candidate):
            return candidate.lower()
    return None


def certutil_sha256_unc(path: str, *, dry_run: bool) -> str:
    """
    Expensive fallback: run certutil locally against a UNC path (reads file over the network).
    """
    if dry_run:
        return "0" * 64
    cmd = ["certutil", "-hashfile", path, "SHA256"]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError(f"certutil failed rc={p.returncode}: {(p.stderr or '').strip()}")
    if digest := _hash_from_output(p.stdout or ""):
        return digest
    raise RuntimeError("certutil output did not contain a 64-hex SHA256 line")


def remote_sha256_best_effort(
    *, pc: str, target_dir: str, filename: str, unc_path: str,
    timeout_sec: int, poll_sec: float, dry_run: bool, logfile: Optional[str],
) -> str:
    if dry_run:
        return "0" * 64
    in_path = _win_join(target_dir, filename)
    out_name = filename + ".sha256.remote"
    out_path = _win_join(target_dir, out_name)
    unc_out = _win_join(_to_unc(pc, target_dir), out_name)
    ps = f"$ErrorActionPreference='Stop'; (Get-FileHash -Algorithm SHA256 -LiteralPath '{in_path}').Hash | Set-Content -LiteralPath '{out_path}' -Encoding ASCII"
    encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    commands = [
        ("HashPS", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", f"-NoProfile -NonInteractive -EncodedCommand {encoded}"),
        ("HashCU", r"C:\Windows\System32\cmd.exe", rf"/d /c C:\Windows\System32\certutil.exe -hashfile {in_path} SHA256 > {out_path}"),
    ]
    for kind, exe, args in commands:
        Path(unc_out).unlink(missing_ok=True)
        try:
            run_remote_task(pc=pc, kind=kind, component=filename, exe=exe,
                            arguments=args, cwd=target_dir, timeout_sec=timeout_sec,
                            poll_sec=poll_sec, logfile=logfile, guard_dir=target_dir)
            if digest := _hash_from_output(read_text_file(unc_out) or ""):
                Path(unc_out).unlink(missing_ok=True)
                return digest
            log("WARN", f"{kind} did not return a valid hash", logfile=logfile)
        except RemoteCommandFailed as exc:
            log("WARN", str(exc), logfile=logfile)
        # Infrastructure/cleanup errors deliberately propagate. A possibly
        # running SYSTEM task must never race a later deployment.
    return certutil_sha256_unc(unc_path, dry_run=False)


# ------------------------
# Remote unpack (normal mode)
# ------------------------

def _copy_zstd_tool(*, pc: str, tools_dir: str, unc_tools: str, retries: int, dry_run: bool, logfile: Optional[str]) -> None:
    source = Path(tools_dir) / "zstd.exe"
    dest = Path(unc_tools) / "zstd.exe"
    if dry_run:
        return
    expected = sha256_file(source)
    if dest.exists() and sha256_file(dest) == expected:
        return
    dest.unlink(missing_ok=True)
    robocopy_one(tools_dir, unc_tools, "zstd.exe", retries=retries, dry_run=False, logfile=logfile)
    if sha256_file(dest) != expected:
        raise RuntimeError(f"zstd.exe hash mismatch on {pc}")


def remote_unpack_via_schtasks(
    *,
    pc: str,
    target_dir: str,
    tools_target_dir: str,
    vm: str,
    zst_filename: str,
    timeout_sec: int,
    poll_sec: float,
    dry_run: bool,
    logfile: Optional[str],
) -> None:
    if dry_run:
        log("INFO", f"[dry-run] remote unpack via schtasks: {pc} ({zst_filename} -> {vm}.vmdk)", logfile=logfile)
        return

    td = target_dir.replace("/", "\\").rstrip("\\")
    in_zst = _win_join(td, zst_filename)
    out_tmp = _win_join(td, f"{vm}.vmdk.tmp")
    out_vmdk = _win_join(td, f"{vm}.vmdk")
    zstd_exe = _win_join(tools_target_dir, "zstd.exe")

    unc_target = _to_unc(pc, target_dir)
    unc_tools = _to_unc(pc, tools_target_dir)
    unc_vmdk = _win_join(unc_target, f"{vm}.vmdk")

    safe_vm = vm
    unique = time.time_ns()

    # Do not put the long zstd/move command directly into schtasks /TR.
    # In the lockdown case the command became long enough that schtasks/cmd
    # quoting was fragile.  Instead, write a small remote .cmd file and make
    # the scheduled task start only that short script path.
    script_name = f"mct-unpack-{safe_vm}-{unique}.cmd"
    script_win = _win_join(tools_target_dir, script_name)
    script_unc = _win_join(unc_tools, script_name)

    script = "\r\n".join(
        [
            "@echo off",
            "setlocal",
            f'if exist "{out_tmp}" del /f /q "{out_tmp}"',
            f'"{zstd_exe}" -d -f "{in_zst}" -o "{out_tmp}"',
            "if errorlevel 1 exit /b %errorlevel%",
            f'if not exist "{out_tmp}" exit /b 21',
            f'move /y "{out_tmp}" "{out_vmdk}"',
            "if errorlevel 1 exit /b %errorlevel%",
            f'if not exist "{out_vmdk}" exit /b 22',
            "exit /b 0",
            "",
        ]
    )

    write_text_file(script_unc, script, dry_run=False, logfile=logfile)

    # All arguments are validated, space-free paths. /d disables cmd AutoRun.
    run_remote_task(pc=pc, kind="Unpack", component=vm,
                    exe=r"C:\Windows\System32\cmd.exe", arguments=f"/d /c {script_win}",
                    cwd=tools_target_dir, timeout_sec=timeout_sec, poll_sec=poll_sec,
                    logfile=logfile, guard_dir=target_dir)
    if not os.path.isfile(unc_vmdk):
        raise RuntimeError(f"Remote unpack finished, but expected VMDK is missing: {unc_vmdk}")
    os.remove(script_unc)
    log("INFO", f"Remote unpack OK: {pc} -> {vm}.vmdk", logfile=logfile)

# ------------------------
# Emergency mode helpers
# ------------------------

def sha256_local_file(path: str) -> str:
    return sha256_file(Path(path))


def append_emergency_manifest(
    manifest_path: str,
    row: Dict[str, str],
    *,
    dry_run: bool,
    logfile: Optional[str],
) -> None:
    headers = [
        "ts",
        "pc",
        "vm",
        "vmdk_sha256_ref",
        "local_vmdk_path",
        "unc_vmdk_path",
        "note",
        "error",
    ]
    if dry_run:
        log("INFO", f"[dry-run] append manifest row: {manifest_path} -> {row}", logfile=logfile)
        return

    os.makedirs(os.path.dirname(manifest_path), exist_ok=True)
    new_file = not os.path.exists(manifest_path)

    # UTF-8 with BOM so Excel is happy
    with open(manifest_path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        if new_file:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in headers})


def local_unpack_vmdk(
    *,
    tools_dir: str,
    src_zst_path: str,
    out_vmdk_path: str,
    dry_run: bool,
    logfile: Optional[str],
) -> None:
    zstd_exe = os.path.join(tools_dir, "zstd.exe")
    if not os.path.exists(zstd_exe) and not dry_run:
        raise FileNotFoundError(f"Missing local zstd.exe for emergency unpack: {zstd_exe}")

    if dry_run:
        log("INFO", f"[dry-run] local unpack: {zstd_exe} -d -f {src_zst_path} -o {out_vmdk_path}", logfile=logfile)
        return

    os.makedirs(os.path.dirname(out_vmdk_path), exist_ok=True)
    cmd = [zstd_exe, "-d", "-f", src_zst_path, "-o", out_vmdk_path]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        snippet = "\n".join([x for x in [out, err] if x][:12])
        raise RuntimeError(f"local zstd unpack failed rc={p.returncode}\n{snippet}")


# ------------------------
# Deploy one row
# ------------------------

def deploy_one(
    *,
    pc: str,
    vm: str,
    windows_domain: str,
    windows_user: str,
    filename: str,
    expected_sha: str,
    src_dir: str,
    tools_dir: str,
    target_dir: str,
    retries: int,
    ping_timeout_ms: int,
    force: bool,
    dry_run: bool,
    debug: bool,
    marker_ext: str,
    unpack_timeout_sec: int,
    unpack_poll_sec: float,
    emergency: bool,
    emergency_manifest: Optional[str],
    logfile: Optional[str],
    lockdown: bool = False,
) -> None:
    validate_account(windows_domain, windows_user)
    layout = Layout(pc, target_dir, vm)
    unc_target = layout.unc_staging
    unc_tools = layout.unc_tools
    unc_zst = _win_join(unc_target, filename)
    marker_path = unc_zst + marker_ext
    publication = ".deployed.exam" if lockdown else ".deployed"
    deployed_marker = Path(unc_zst + publication + ".sha256")
    unverified_marker = Path(unc_zst + publication + ".unverified")
    unc_vmdk = _win_join(unc_target, f"{vm}.vmdk")
    exp = expected_sha.lower()
    if not is_sha256(exp) or filename != f"{vm}.vmdk.zst":
        raise ValueError("Invalid image name or expected SHA")
    log("INFO", f"Deploy {pc} -> {layout.root}\\{vm} ({windows_domain}\\{windows_user})", logfile=logfile)
    if debug:
        log("DEBUG", f"STAGING={layout.unc_staging} TOOLS={layout.unc_tools} FINAL={layout.unc_disk}", logfile=logfile)
    if dry_run:
        log("INFO", f"[dry-run] resolve account, secure {layout.unc_root}, stage and publish {layout.unc_disk}; no remote changes", logfile=logfile)
        return
    if not ping_host(pc, timeout_ms=ping_timeout_ms, logfile=logfile):
        raise ConnectionError(f"Target PC is not reachable by ping: {pc}")
    sid = layout.resolve(windows_domain, windows_user)
    layout.initialize(sid)
    guard = Path(unc_target) / "task.pending"
    if guard.exists():
        raise RuntimeError(f"Uncertain previous SYSTEM task: {guard.read_text(encoding='utf-8').strip()}; inspect Task Scheduler before removing {guard}")
    state = layout.state(sid)
    if not lockdown and any(Path(unc_zst + ".deployed.exam." + suffix).exists()
                            for suffix in ("sha256", "unverified")):
        raise RuntimeError(f"Refusing classroom replacement of a protected exam deployment: {layout.unc_disk}")
    local_zst = os.path.join(src_dir, filename)
    if not os.path.isfile(local_zst):
        raise FileNotFoundError(f"Local file not found: {local_zst}")
    current = (state == "ready" and os.path.isfile(unc_zst)
               and (read_text_file(marker_path) or "").strip() == exp
               and (read_text_file(str(deployed_marker)) or "").strip() == f"{exp} {sid}")
    if lockdown and state == "ready":
        if current and not force and not emergency:
            log("INFO", f"Exam VM already deployed; preserving disk: {layout.unc_disk}", logfile=logfile)
            return
        raise RuntimeError(f"Refusing to overwrite an existing exam VM: {layout.unc_disk}; verify and clean it explicitly.")
    if not emergency:
        if current and not force:
            log("INFO", f"Up-to-date (published marker and ACLs match): {layout.unc_disk}", logfile=logfile)
            return
        _copy_zstd_tool(pc=pc, tools_dir=tools_dir, unc_tools=unc_tools, retries=retries, dry_run=False, logfile=logfile)
    layout.prepare_replace(sid)
    # Invalidate publication before any new work. A verified compressed marker
    # alone must never cause an old VM to be treated as successfully deployed.
    deployed_marker.unlink(missing_ok=True)
    unverified_marker.unlink(missing_ok=True)

    # ------------------
    # EMERGENCY
    # ------------------
    if emergency:
        if not emergency_manifest:
            raise RuntimeError("Internal error: emergency_manifest missing in emergency mode")

        # 1) Copy .zst (unverified)
        Path(marker_path).unlink(missing_ok=True)
        Path(unc_zst).unlink(missing_ok=True)
        Path(unc_vmdk).unlink(missing_ok=True)
        log("WARN", f"EMERGENCY: copy .zst unverified: {filename}", logfile=logfile)
        robocopy_one(src_dir, unc_target, filename, retries=retries, dry_run=dry_run, logfile=logfile)

        # 2) Local unpack -> temp .vmdk
        tmpdir = tempfile.mkdtemp(prefix=f"mct-emergency-{vm}-")
        local_vmdk = os.path.join(tmpdir, f"{vm}.vmdk")

        try:
            log("WARN", f"EMERGENCY: local unpack -> {local_vmdk}", logfile=logfile)
            local_unpack_vmdk(tools_dir=tools_dir, src_zst_path=local_zst, out_vmdk_path=local_vmdk, dry_run=dry_run, logfile=logfile)

            # 3) Local reference hash (pre-copy). No network hashing.
            if dry_run:
                vmdk_ref = "0" * 64
            else:
                log("WARN", "EMERGENCY: computing local SHA256 reference of .vmdk (pre-copy)", logfile=logfile)
                vmdk_ref = sha256_local_file(local_vmdk)

            log("WARN", f"EMERGENCY: VMDK_REF_SHA256={vmdk_ref}", logfile=logfile)

            # 4) Copy .vmdk (unverified)
            log("WARN", f"EMERGENCY: copy .vmdk unverified: {os.path.basename(local_vmdk)} -> {unc_vmdk}", logfile=logfile)
            robocopy_one(tmpdir, unc_target, os.path.basename(local_vmdk), retries=retries, dry_run=dry_run, logfile=logfile)

            layout.check_privileged_files()
            if lockdown:
                layout.publish(sid, exam_sha=exp, unverified=True)
            else:
                layout.publish(sid)
                write_text_file(str(unverified_marker), f"{exp} {sid}\n", dry_run=False, logfile=logfile)

            # 5) Manifest row
            append_emergency_manifest(
                emergency_manifest,
                {
                    "ts": _now_ts(),
                    "pc": pc,
                    "vm": vm,
                    "vmdk_sha256_ref": vmdk_ref,
                    "local_vmdk_path": local_vmdk,
                    "unc_vmdk_path": layout.unc_disk,
                    "note": "EMERGENCY_UNVERIFIED_COPY",
                    "error": "",
                },
                dry_run=dry_run,
                logfile=logfile,
            )

        except Exception as e:
            try:
                append_emergency_manifest(
                    emergency_manifest,
                    {
                        "ts": _now_ts(),
                        "pc": pc,
                        "vm": vm,
                        "vmdk_sha256_ref": "",
                        "local_vmdk_path": local_vmdk,
                        "unc_vmdk_path": layout.unc_disk,
                        "note": "EMERGENCY_FAILED",
                        "error": str(e),
                    },
                    dry_run=dry_run,
                    logfile=logfile,
                )
            except Exception:
                pass
            raise
        finally:
            if not dry_run:
                try:
                    for root, _dirs, files in os.walk(tmpdir, topdown=False):
                        for fn in files:
                            try:
                                os.remove(os.path.join(root, fn))
                            except OSError:
                                pass
                    try:
                        os.rmdir(tmpdir)
                    except OSError:
                        pass
                except Exception:
                    pass

        return

    # ------------------
    # NORMAL
    # ------------------

    # Reuse a verified protected compressed artifact, not an unverified VM.
    if force or not os.path.isfile(unc_zst) or (read_text_file(marker_path) or "").strip() != exp:
        Path(marker_path).unlink(missing_ok=True)
        Path(unc_zst).unlink(missing_ok=True)
        robocopy_one(src_dir, unc_target, filename, retries=retries, dry_run=False, logfile=logfile)
        layout.check_privileged_files()
        got = remote_sha256_best_effort(
            pc=pc, target_dir=layout.staging, filename=filename, unc_path=unc_zst,
            timeout_sec=max(60, int(unpack_timeout_sec)), poll_sec=unpack_poll_sec,
            dry_run=False, logfile=logfile,
        )
        if got != exp:
            raise RuntimeError(f"SHA mismatch for .zst (exp={exp} got={got})")
        write_text_file(marker_path, got + "\n", dry_run=False, logfile=logfile)
    layout.check_privileged_files()
    Path(unc_vmdk).unlink(missing_ok=True)
    remote_unpack_via_schtasks(
        pc=pc, target_dir=layout.staging, tools_target_dir=layout.tools,
        vm=vm, zst_filename=filename, timeout_sec=unpack_timeout_sec,
        poll_sec=unpack_poll_sec, dry_run=False, logfile=logfile,
    )
    layout.check_privileged_files()
    if lockdown:
        layout.publish(sid, exam_sha=exp)
    else:
        layout.publish(sid)
        write_text_file(str(deployed_marker), f"{exp} {sid}\n", dry_run=False, logfile=logfile)
    log("INFO", f"Published {layout.unc_disk} for {sid}", logfile=logfile)


# ------------------------
# Config-driven rollout
# ------------------------

# Technical rollout constants intentionally stay in code. scripts/config/{golden,vms,rollout}.toml describes
# desired behaviour, not retry/poll implementation details.
_ROBOCOPY_RETRIES = 2
_PING_TIMEOUT_MS = 800
_MARKER_EXT = ".sha256"
_UNPACK_TIMEOUT_SEC = 1800
_UNPACK_POLL_SEC = 2.0


def record_attempt(cfg: RolloutConfig, *, pc: str, vm: str, user: str, sha: str) -> None:
    # Persist the actual target before the first remote operation, even if it fails.
    path = cfg.logs_dir / "rollout-targets.jsonl"
    if path.is_symlink():
        raise ValueError(f"Unsafe rollout target journal: {path}")
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"vm": vm, "pc": pc, "user": user.strip(), "sha": sha}) + "\n")
        f.flush()
        os.fsync(f.fileno())


def rollout_images(cfg: RolloutConfig) -> int:
    if cfg.arch != "amd64":
        raise ValueError(
            "rollout is the Windows classroom deployment and requires [workflow].arch = 'amd64'. "
            "ARM64 images may be built and staged for private devices, but are never deployed by rollout."
        )

    validate_root(cfg.rollout_windows_vm_directory)
    logfile = make_logfile(str(cfg.logs_dir))

    log("INFO", "=== Rollout started ===", logfile=logfile)
    log("INFO", f"SCRIPT={os.path.abspath(sys.argv[0])}  CWD={os.getcwd()}", logfile=logfile)
    log(
        "INFO",
        f"MODE={cfg.mode} CSV={cfg.assignments_file} SRC={cfg.rollout_prepared_images_dir} "
        f"TOOLS={SCRIPTS_ROOT / 'tools'}",
        logfile=logfile,
    )
    log(
        "INFO",
        f"TARGET={cfg.rollout_windows_vm_directory} DRY_RUN={int(cfg.run.dry_run)} "
        f"DEBUG={int(cfg.run.extra_diagnostics)} "
        f"ROLLOUT_INCLUDE={list(cfg.run.rollout_include)!r} "
        f"ROLLOUT_EXCLUDE={list(cfg.run.rollout_exclude)!r} "
        f"EMERGENCY={int(cfg.run.rollout_without_verification)}",
        logfile=logfile,
    )

    csv_path = str(cfg.assignments_file)
    if is_encrypted_assignment(cfg.assignments_file):
        raise ValueError("Run rollout from the staged Windows SSD, not encrypted preparation-host assignments")
    src_dir = str(cfg.rollout_prepared_images_dir)
    tools_dir = str(SCRIPTS_ROOT / "tools")

    if not os.path.exists(csv_path):
        log("ERROR", f"CSV not found: {csv_path}", logfile=logfile)
        return 2
    if not os.path.isdir(src_dir):
        log("ERROR", f"Prepared image directory not found: {src_dir}", logfile=logfile)
        return 2

    zstd_local = os.path.join(tools_dir, "zstd.exe")
    if not cfg.run.dry_run and not os.path.exists(zstd_local):
        log("ERROR", f"Missing required tool: {zstd_local}", logfile=logfile)
        return 2

    emergency_manifest = None
    if cfg.run.rollout_without_verification:
        ts = _dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        emergency_manifest = os.path.join(str(cfg.logs_dir), f"manifest-{ts}.csv")
        log(
            "WARN",
            f"EMERGENCY MODE enabled. Manifest: {os.path.abspath(emergency_manifest)}",
            logfile=logfile,
        )

    failures = 0

    try:
        doc = read_rollout_csv(cfg.assignments_file, host_prefix=cfg.host_prefix)
        active_rows = doc.active_rows()
        rollout_rows = select_rows(
            active_rows,
            include=cfg.run.rollout_include,
            exclude=cfg.run.rollout_exclude,
        )
        validate_staged_medium(cfg, active_rows, rollout_rows)

        log(
            "INFO",
            f"Rollout selection: {len(rollout_rows)} of {len(active_rows)} active row(s)",
            logfile=logfile,
        )
        for row in rollout_rows:
            log(
                "INFO",
                "SELECT "
                f"pc={row.raw.get('pcname', '').strip() or '-'} "
                f"vm={row.vm or '-'} "
                f"course={row.raw.get('course', '').strip() or '-'} "
                f"name={row.raw.get('full_name', '').strip() or '-'}",
                logfile=logfile,
            )

        if not rollout_rows:
            log(
                "WARN",
                "No active rollout entries matched rollout_include/rollout_exclude.",
                logfile=logfile,
            )
            log("INFO", f"Logfile: {os.path.abspath(logfile)}", logfile=logfile)
            print(f'Log: "{os.path.abspath(logfile)}"')
            return 0

        validate_windows_rows(rollout_rows, domain=cfg.rollout_windows_domain,
                              root=cfg.rollout_windows_vm_directory,
                              command="rollout", required=True)
        baked = cfg.baked
        expected = {item["vm"]: item for item in baked["school_targets"]}
        selected: list[tuple[CsvRow, str, str, str]] = []

        # Preflight the complete selected rollout before touching any classroom
        # PC.  The CSV contains only the PC/VM mapping; image filenames and
        # checksums are derived from the canonical artifact naming rules.
        for row in rollout_rows:
            pc = row.raw["pcname"].strip()

            artifacts = image_artifacts(row.vm)
            local_image = artifacts.compressed(cfg.rollout_prepared_images_dir)
            local_sidecar = artifacts.checksum(cfg.rollout_prepared_images_dir)

            # Do not hash the complete image here. The prepared images may live
            # on a network share, so doing so would read every multi-GB image
            # over SMB before rollout even starts. The image itself is checked
            # for existence and the sidecar is parsed/validated here; after the
            # copy, deploy_one() verifies the target file against this SHA256.
            if not local_image.is_file():
                raise FileNotFoundError(f"Missing image: {local_image}")
            sha = read_checksum_sidecar(
                local_sidecar,
                expected_filename=local_image.name,
            )
            if expected.get(row.vm, {}).get("sha") != sha or expected[row.vm]["student"] != identity(row):
                raise ValueError(f"Staged image differs from baked provenance: {row.vm}")
            selected.append((row, pc, artifacts.stem, sha))
            log(
                "INFO",
                f"PREFLIGHT {artifacts.stem}: image present, checksum sidecar valid",
                logfile=logfile,
            )

        log(
            "INFO",
            f"Local preflight OK: {len(selected)} image(s) present + checksum sidecars valid",
            logfile=logfile,
        )

        for row, pc, deploy_vm, sha in selected:
            artifacts = image_artifacts(row.vm)
            try:
                if not cfg.run.dry_run:
                    record_attempt(cfg, pc=pc, vm=deploy_vm, user=row.raw["windows_user"], sha=sha)
                deploy_one(
                    pc=pc,
                    windows_domain=cfg.rollout_windows_domain,
                    windows_user=row.raw["windows_user"],
                    vm=deploy_vm,
                    filename=artifacts.compressed_name,
                    expected_sha=sha,
                    src_dir=src_dir,
                    tools_dir=tools_dir,
                    target_dir=cfg.rollout_windows_vm_directory,
                    retries=_ROBOCOPY_RETRIES,
                    ping_timeout_ms=_PING_TIMEOUT_MS,
                    force=cfg.run.redeploy_even_if_current,
                    dry_run=cfg.run.dry_run,
                    debug=cfg.run.extra_diagnostics,
                    marker_ext=_MARKER_EXT,
                    unpack_timeout_sec=_UNPACK_TIMEOUT_SEC,
                    unpack_poll_sec=_UNPACK_POLL_SEC,
                    emergency=cfg.run.rollout_without_verification,
                    emergency_manifest=emergency_manifest,
                    logfile=logfile,
                    lockdown=cfg.mode == "lockdown",
                )
            except Exception as exc:
                failures += 1
                log("ERROR", f"Line {row.line_no}: {pc},{deploy_vm}: {exc}", logfile=logfile)

    except (OSError, csv.Error, UnicodeError, ValueError) as exc:
        log("ERROR", f"Rollout preflight failed: {exc}", logfile=logfile)
        log("INFO", f"Logfile: {os.path.abspath(logfile)}", logfile=logfile)
        print(f'Log: "{os.path.abspath(logfile)}"')
        return 2

    if failures:
        log("ERROR", f"=== Rollout finished with {failures} error(s) ===", logfile=logfile)
        log("INFO", f"Logfile: {os.path.abspath(logfile)}", logfile=logfile)
        if emergency_manifest:
            log("INFO", f"Emergency manifest: {os.path.abspath(emergency_manifest)}", logfile=logfile)
        print(f'Log: "{os.path.abspath(logfile)}"')
        return 1

    log("INFO", "=== Rollout finished ===", logfile=logfile)
    log("INFO", f"Logfile: {os.path.abspath(logfile)}", logfile=logfile)
    if emergency_manifest:
        log("INFO", f"Emergency manifest: {os.path.abspath(emergency_manifest)}", logfile=logfile)
    print(f'Log: "{os.path.abspath(logfile)}"')
    return 0
