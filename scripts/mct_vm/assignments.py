"""SOPS-managed assignment documents; plaintext is materialized only for SSD staging."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


def is_encrypted_assignment(path: Path) -> bool:
    return path.name.endswith('.sops.csv')


def assignment_text(path: Path) -> str:
    if not is_encrypted_assignment(path):
        if path.suffix != '.csv':
            raise ValueError(f'Expected a .sops.csv or staged .csv assignment file: {path}')
        # The Windows rollout medium has plaintext CSVs and no age key.
        return path.read_text(encoding='utf-8-sig')
    if not path.is_file():
        raise FileNotFoundError(f'Encrypted assignments missing: {path}. See doc/README_assignments.md.')
    try:
        proc = subprocess.run(['sops', 'decrypt', '--input-type', 'binary', '--output-type', 'binary', str(path)],
                              capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError('SOPS missing; enter nix develop ./scripts on the preparation host') from exc
    if proc.returncode:
        # Never print stdout on failure: it may contain plaintext.
        raise RuntimeError(f'SOPS decrypt failed for {path}: {proc.stderr.decode(errors="replace").strip()}')
    return proc.stdout.decode('utf-8-sig')


def edit_assignments(cfg) -> int:
    path = cfg.assignments_file
    if not is_encrypted_assignment(path) or not path.is_file():
        raise ValueError(f'Edit the encrypted preparation-host assignments first: {path}. See doc/README_assignments.md.')
    env = os.environ.copy()
    if not env.get('SOPS_EDITOR'):
        preferred = env.get('VISUAL') or env.get('EDITOR')
        if preferred:
            env['SOPS_EDITOR'] = preferred
    if cfg.run.dry_run:
        print(f'Would edit encrypted assignments: {path}')
        return 0
    proc = subprocess.run(['sops', 'edit', '--input-type', 'binary', '--output-type', 'binary', str(path)],
                          env=env, check=False)
    # SOPS uses exit code 200 when the editor closes without changes.
    if proc.returncode == 200:
        print(f'Assignments unchanged: {path}')
        return 0
    proc.check_returncode()
    # Check the result; SOPS is the only editor/crypto implementation.
    from .csv_model import validate_identities
    validate_identities(cfg)
    print(f'Assignments saved: {path}. Commit the encrypted file when ready.')
    return 0
