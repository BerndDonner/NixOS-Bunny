from __future__ import annotations

import json

from .config import AppConfig
from .csv_model import CsvRow, read_rollout_csv, require_fields


IDENTITY_FIELDS = ("course", "forgejo", "full_name", "email")


def _nix_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("$" + "{", "\\" + "$" + "{")


def _host_content(row: CsvRow) -> str:
    return (
        "{\n"
        f"  gitName  = {_nix_string(row.raw['full_name'])};\n"
        f"  gitEmail = {_nix_string(row.raw['email'])};\n"
        f"  forgejo  = {_nix_string(row.raw['forgejo'])};\n"
        f"  course   = {_nix_string(row.raw['course'])};\n"
        "}\n"
    )


def generate_hosts(cfg: AppConfig) -> int:
    classroom = read_rollout_csv(cfg.classroom_assignments, host_prefix=cfg.classroom_prefix)
    lockdown = read_rollout_csv(cfg.lockdown_assignments, host_prefix=cfg.lockdown_prefix)
    known: dict[str, CsvRow] = {}
    for row in classroom.all_vm_rows():
        require_fields(row, IDENTITY_FIELDS, command="generate-hosts")
        known[row.id] = row
    for row in lockdown.all_vm_rows():
        require_fields(row, IDENTITY_FIELDS, command="generate-hosts")
        other = known.get(row.id)
        if other is not None:
            mismatch = [field for field in IDENTITY_FIELDS if row.raw[field] != other.raw[field]]
            if mismatch:
                raise ValueError(f"Identity mismatch for id {row.id}: {', '.join(mismatch)}")

    plans = {
        mode: {f"{row.vm}.nix": _host_content(row) for row in doc.active_rows()}
        for mode, doc in (("classroom", classroom), ("lockdown", lockdown))
    }
    for mode, wanted in plans.items():
        directory = cfg.generated_hosts_dir / mode
        if not cfg.run.dry_run:
            directory.mkdir(parents=True, exist_ok=True)
        for old in sorted(directory.glob("*.nix")):
            if old.name not in wanted:
                if cfg.run.dry_run:
                    print(f"Would remove stale {old}")
                else:
                    old.unlink()
                    print(f"Removed stale {old}")
        for name, content in wanted.items():
            path = directory / name
            if cfg.run.dry_run:
                print(f"Would write {path}")
            else:
                path.write_text(content, encoding="utf-8")
                print(f"Wrote {path}")
    return 0
