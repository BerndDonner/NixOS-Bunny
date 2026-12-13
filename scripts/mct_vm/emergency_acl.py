"""Temporary exam recovery. Remove this command after the exam."""
from __future__ import annotations

from datetime import datetime
import os

from .assignments import is_encrypted_assignment
from .config import AppConfig
from .csv_model import read_rollout_csv
from .rollout import log
from .selection import select_rows
from .windows_acl import Layout, validate_windows_rows


def emergency_acl(cfg: AppConfig) -> int:
    if cfg.mode != 'lockdown' or cfg.arch != 'amd64':
        raise ValueError('emergency-acl requires lockdown mode and amd64')
    if is_encrypted_assignment(cfg.assignments_file):
        raise ValueError('Run emergency-acl from the staged Windows SSD')
    rows = select_rows(read_rollout_csv(cfg.assignments_file, host_prefix=cfg.host_prefix).active_rows(),
                       include=cfg.run.rollout_include, exclude=cfg.run.rollout_exclude)
    validate_windows_rows(rows, domain=cfg.rollout_windows_domain,
                          root=cfg.rollout_windows_vm_directory, command='emergency-acl', required=True)
    if not rows:
        print('No selected exam VMs; no ACL changes made.')
        return 0
    targets = [(Layout(row.raw['pcname'].strip(), cfg.rollout_windows_vm_directory, row.vm),
                row.raw['windows_user'].strip()) for row in rows]
    for layout, user in targets:
        print(f'{layout.vm}: {cfg.rollout_windows_domain}\\{user} -> {layout.unc_vm} (FullControl)')
    if cfg.run.dry_run:
        print('Dry run: no Windows/AD access and no ACL changes.')
        return 0
    if os.name != 'nt':
        raise RuntimeError('Run emergency-acl on the Windows teacher PC')
    print('WARNING: VM directories become student-controlled and are no longer trusted by normal rollout.')
    print('Close VMware completely on all selected PCs; no rollout or other student activity in the VM directories.')
    if input('Type FULL CONTROL to confirm: ').strip() != 'FULL CONTROL':
        print('Cancelled; no ACL changes made.')
        return 1
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    logfile = cfg.logs_dir / f"emergency-acl-{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log"
    # Verify the log is writable before any remote mutation. Existing rollout
    # logging is best effort; explicitly flush the audit log per target below.
    with logfile.open('x', encoding='utf-8') as audit:
        failures = 0
        for layout, user in targets:
            label = f'{layout.vm} on {layout.pc}'
            try:
                sid = layout.resolve(cfg.rollout_windows_domain, user)
                audit.write(f'BEGIN {label} SID={sid}\n')
                audit.flush()
                details = layout.emergency_acl(sid)
                audit.write(f'OK {label}\n{details}\n')
                log('INFO', f'{label}: {details}')
            except Exception as exc:
                failures += 1
                audit.write(f'ERROR {label}: {exc}\n')
                log('ERROR', f'{label}: {exc}')
            audit.flush()
        summary = f'Emergency ACL: {len(targets)-failures} successful, {failures} failed'
        audit.write(summary + '\n')
    print(f'{summary}; log: {logfile}')
    return 1 if failures else 0
