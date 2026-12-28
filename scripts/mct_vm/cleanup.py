"""Remove selected Windows lockdown deployments after confirmed submission."""
from __future__ import annotations

from datetime import datetime
import sys
import json

from .assignments import is_encrypted_assignment
from .config import AppConfig
from .csv_model import CsvRow
from .artifacts import image_artifacts, read_checksum_sidecar, is_sha256
from .windows_acl import validate_account
from .stage import validate_staged_medium
from .windows_acl import Layout


def cleanup_rollout(cfg: AppConfig) -> int:
    if cfg.mode != "lockdown" or cfg.arch != "amd64":
        raise ValueError("cleanup-rollout requires lockdown mode and amd64")
    if cfg.lockdown_prefix.casefold() == cfg.classroom_prefix.casefold():
        raise ValueError("Lockdown and classroom VM prefixes must be different")
    if is_encrypted_assignment(cfg.assignments_file):
        raise ValueError("Run cleanup-rollout from the original staged Windows SSD")
    if sys.platform != "win32":
        raise RuntimeError("Run cleanup-rollout on the Windows teacher PC")
    baked = json.loads((cfg.assignments_file.parent / "rollout-state.json").read_text(encoding="utf-8"))
    planned = baked["school_targets"]
    rows = [CsvRow(0, {"vm": item["vm"]}, False) for item in planned]
    validate_staged_medium(cfg, rows, rows)
    # The original full stage, not the current pilot filter, defines cleanup.
    expected = {}
    for item in planned:
        vm = item["vm"]
        artifact = image_artifacts(vm)
        sha = read_checksum_sidecar(artifact.checksum(cfg.rollout_prepared_images_dir),
                                    expected_filename=artifact.compressed_name)
        if vm in expected or sha != item["sha"]:
            raise ValueError(f"Staged cleanup identity/sidecar differs for {vm}")
        expected[vm] = sha
    journal = cfg.logs_dir / "rollout-targets.jsonl"
    if journal.is_symlink():
        raise ValueError(f"Unsafe rollout target journal: {journal}")
    attempts = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()] if journal.exists() else []
    targets = []
    seen = set()
    for item in planned + attempts:
        vm, pc, user, sha = (item[key] for key in ("vm", "pc", "user", "sha"))
        if expected.get(vm) != sha or not is_sha256(sha):
            raise ValueError(f"Unknown/different recorded rollout target for {vm}")
        validate_account(cfg.rollout_windows_domain, user)
        key = (pc.casefold(), vm, user.casefold())
        if key in seen:
            continue
        seen.add(key)
        targets.append((Layout(pc, cfg.rollout_windows_vm_directory, vm), user, vm, sha))
    if not targets:
        print("No staged exam VMs; no remote changes.")
        return 0
    print("Selected exam deployments:")
    for layout, user, name, sha in targets:
        print(f"  {name} ({user}): {layout.unc_vm} and {layout.unc_staging}")
    if not cfg.run.dry_run:
        print("WARNING: This permanently deletes the all staged and recorded exam disks and staging copies.")
        print("Verify every submission on Forgejo, power off all VMs (no suspend), close VMware,")
        print("log off students, and ensure no rollout or other concurrent access.")
        if input("Type DELETE EXAM VMS to confirm: ").strip() != "DELETE EXAM VMS":
            print("Cancelled; no remote changes.")
            return 1

    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    logfile = cfg.logs_dir / f"cleanup-rollout-{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log"
    failures = 0
    with logfile.open("x", encoding="utf-8") as audit:
        def report(message: str) -> None:
            audit.write(message + "\n")
            audit.flush()
            print(message)

        report(f"{'DRY RUN (read-only remote inspection)' if cfg.run.dry_run else 'DELETE'}: {len(targets)} exam deployment(s)")
        for layout, user, name, sha in targets:
            label = f"{layout.pc}/{layout.vm} ({name}, {user})"
            report(f"BEGIN {label}")
            try:
                sid = layout.resolve(cfg.rollout_windows_domain, user)
                details = layout.cleanup(sid, expected_sha=sha, dry_run=cfg.run.dry_run)
            except Exception as exc:
                failures += 1
                report(f"ERROR {label}: {exc}")
            else:
                report(f"OK {label}:\n{details}")
        report(f"Cleanup: {len(targets) - failures} successful, {failures} failed")
    print(f"Log: {logfile}")
    return 1 if failures else 0
