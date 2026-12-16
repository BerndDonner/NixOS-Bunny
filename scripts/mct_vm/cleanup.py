"""Remove selected Windows lockdown deployments after confirmed submission."""
from __future__ import annotations

from datetime import datetime
import sys

from .assignments import is_encrypted_assignment
from .config import AppConfig
from .csv_model import read_rollout_csv
from .selection import select_rows
from .stage import validate_staged_medium
from .windows_acl import Layout, validate_windows_rows


def cleanup_rollout(cfg: AppConfig) -> int:
    if cfg.mode != "lockdown" or cfg.arch != "amd64":
        raise ValueError("cleanup-rollout requires lockdown mode and amd64")
    if cfg.lockdown_prefix.casefold() == cfg.classroom_prefix.casefold():
        raise ValueError("Lockdown and classroom VM prefixes must be different")
    if is_encrypted_assignment(cfg.assignments_file):
        raise ValueError("Run cleanup-rollout from the original staged Windows SSD")
    if sys.platform != "win32":
        raise RuntimeError("Run cleanup-rollout on the Windows teacher PC")
    active = read_rollout_csv(cfg.assignments_file, host_prefix=cfg.host_prefix).active_rows()
    rows = select_rows(active, include=cfg.run.rollout_include, exclude=cfg.run.rollout_exclude)
    validate_staged_medium(cfg, active, rows)
    validate_windows_rows(rows, domain=cfg.rollout_windows_domain,
                          root=cfg.rollout_windows_vm_directory,
                          command="cleanup-rollout", required=True)
    if not rows:
        print("No selected exam VMs; no remote changes.")
        return 0
    targets = [(Layout(row.raw["pcname"].strip(), cfg.rollout_windows_vm_directory, row.vm),
                row.raw["windows_user"].strip(), row.raw["full_name"]) for row in rows]
    print("Selected exam deployments:")
    for layout, user, name in targets:
        print(f"  {name} ({user}): {layout.unc_vm} and {layout.unc_staging}")
    if not cfg.run.dry_run:
        print("WARNING: This permanently deletes the selected exam disks and staging copies.")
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
        for layout, user, name in targets:
            label = f"{layout.pc}/{layout.vm} ({name}, {user})"
            report(f"BEGIN {label}")
            try:
                sid = layout.resolve(cfg.rollout_windows_domain, user)
                details = layout.cleanup(sid, dry_run=cfg.run.dry_run)
            except Exception as exc:
                failures += 1
                report(f"ERROR {label}: {exc}")
            else:
                report(f"OK {label}:\n{details}")
        report(f"Cleanup: {len(targets) - failures} successful, {failures} failed")
    print(f"Log: {logfile}")
    return 1 if failures else 0
