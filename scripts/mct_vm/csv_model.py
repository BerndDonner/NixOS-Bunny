from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .assignments import assignment_text

ID_RE = re.compile(r"^[0-9]{2}$")

CANONICAL_FIELDS = ["pcname", "id", "course", "forgejo", "full_name", "email", "windows_user"]


@dataclass
class CsvRow:
    line_no: int
    raw: dict[str, str]
    is_commented: bool

    @property
    def vm(self) -> str:
        return self.raw.get("vm", "").strip()

    @property
    def id(self) -> str:
        return self.raw.get("id", "").strip()

    @property
    def is_active(self) -> bool:
        return not self.is_commented


@dataclass
class CsvDocument:
    path: Path
    rows: list[CsvRow]
    text: str

    def active_rows(self) -> list[CsvRow]:
        rows = [row for row in self.rows if row.is_active]
        _ensure_unique_vms(rows, scope="active rows")
        return rows

    def all_vm_rows(self) -> list[CsvRow]:
        rows = list(self.rows)
        _ensure_unique_vms(rows, scope="all VM rows")
        return rows


def _ensure_unique_vms(rows: list[CsvRow], *, scope: str) -> None:
    seen: dict[str, int] = {}
    for row in rows:
        vm = row.vm
        if vm in seen:
            raise ValueError(
                f"Duplicate VM in {scope}: {vm} "
                f"(lines {seen[vm]} and {row.line_no})"
            )
        seen[vm] = row.line_no


def read_rollout_csv(path: str | Path, *, host_prefix: str) -> CsvDocument:
    csv_path = Path(path)
    rows: list[CsvRow] = []
    header_seen = False
    text = assignment_text(csv_path)
    with io.StringIO(text, newline="") as f:
        for line_no, row in enumerate(csv.reader(f), start=1):
            cells = [cell.strip() for cell in row]
            if not any(cells):
                continue
            commented = cells[0].startswith("#")
            if commented:
                cells[0] = cells[0].lstrip("#").strip()
                if not any(cells[1:]):
                    continue
            if not header_seen:
                if cells != CANONICAL_FIELDS:
                    raise ValueError(f"{csv_path}: expected header {','.join(CANONICAL_FIELDS)}")
                header_seen = True
                continue
            if len(cells) != len(CANONICAL_FIELDS):
                raise ValueError(f"{csv_path}: line {line_no}: expected {len(CANONICAL_FIELDS)} columns")
            raw = dict(zip(CANONICAL_FIELDS, cells))
            if not ID_RE.fullmatch(raw["id"]):
                raise ValueError(f"{csv_path}: line {line_no}: expected two-digit id, got {raw['id']!r}")
            raw["vm"] = host_prefix + raw["id"]
            rows.append(CsvRow(line_no=line_no, raw=raw, is_commented=commented))
    if not header_seen:
        raise ValueError(f"{csv_path}: missing CSV header")
    return CsvDocument(path=csv_path, rows=rows, text=text)


def require_fields(row: CsvRow, fields: Iterable[str], *, command: str) -> None:
    missing = [field for field in fields if not row.raw.get(field, "").strip()]
    if missing:
        raise ValueError(
            f"{command}: row {row.line_no} ({row.vm or 'no vm'}): "
            f"missing required field(s): {', '.join(missing)}"
        )


def validate_identities(cfg) -> tuple[CsvDocument, CsvDocument]:
    """Matching IDs share the human/course identity, not PC or Windows account."""
    classroom = read_rollout_csv(cfg.classroom_assignments, host_prefix=cfg.classroom_prefix)
    lockdown = read_rollout_csv(cfg.lockdown_assignments, host_prefix=cfg.lockdown_prefix)
    fields = ("course", "forgejo", "full_name", "email")
    known = {}
    for row in classroom.all_vm_rows():
        require_fields(row, fields, command="check-config")
        known[row.id] = row
    for row in lockdown.all_vm_rows():
        require_fields(row, fields, command="check-config")
        other = known.get(row.id)
        if other is not None:
            mismatch = [field for field in fields if row.raw[field] != other.raw[field]]
            if mismatch:
                raise ValueError(f"Identity mismatch for id {row.id}: {', '.join(mismatch)}")
    return classroom, lockdown
