#!/usr/bin/env python3
r"""Retire the old C:\Virtual_Machines installation; never run target-side code.

Windows, elevated teacher session, maintenance window (no student sessions,
VMs or concurrent rollout). Default: inspect only. --apply: no prompts.
All stages retire old scheduled tasks first. Never follows reparse points.
See doc/README_cleanup_legacy.md.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import logging
import os
import re
import stat
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
OLD = r"C:\Virtual_Machines"
NEW = r"C:\MCT_VMS"
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}\Z")
VM = r"(?:bunny|sharky)[0-9]{2}(?:-lockdown)?"
IMAGE = re.compile(rf"({VM})\.vmdk(?:\.tmp|\.zst(?:\.sha256(?:\.remote)?)?)?\Z", re.I)
LOCK = re.compile(rf"({VM})\.vmdk\.lck\Z", re.I)
SCRIPT = re.compile(rf"mct-unpack-({VM})-([0-9]+)\.cmd\Z", re.I)
TASK = re.compile(r"\\MCT_Rollout_(HashPS|HashCU|Unpack)_(.+)_([0-9]+)\Z", re.I)
LOG = logging.getLogger("cleanup-legacy")


@dataclass
class Target:
    pc: str
    names: set[str] = field(default_factory=set)
    vms: set[str] = field(default_factory=set)
    accounts: dict[str, set[str]] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.pc} ({', '.join(sorted(self.names))})"


def targets_from_csvs(config: Path) -> list[Target]:
    targets: dict[str, Target] = {}
    for family in ("bunny", "sharky"):
        path = config / f"rollout-{family}.csv"
        with path.open(encoding="utf-8-sig", newline="") as stream:
            # Commented assignments are deliberately included: old installations
            # may remain on PCs that are no longer active in the current rollout.
            rows = csv.reader(stream)
            header = None
            for line, row in enumerate(rows, 1):
                if not any(cell.strip() for cell in row):
                    continue
                row = [cell.strip() for cell in row]
                row[0] = row[0].lstrip("#").strip()
                if not any(row[1:]) and header is not None:
                    continue
                if header is None:
                    if not {"pcname", "id", "full_name"}.issubset(row):
                        if len(row) == 1:
                            continue
                        raise ValueError(f"{path}:{line}: invalid header")
                    header = row
                    continue
                if len(row) != len(header):
                    raise ValueError(f"{path}:{line}: invalid row")
                values = dict(zip(header, row))
                pc, ident = values["pcname"], values["id"]
                if not HOST.fullmatch(pc) or not re.fullmatch(r"[0-9]{2}", ident):
                    raise ValueError(f"{path}:{line}: invalid PC or ID")
                target = targets.setdefault(pc.casefold(), Target(pc))
                target.names.add(values["full_name"] or "(unnamed)")
                vms = {family + ident, "bunny" + ident + "-lockdown"}
                target.vms.update(vms)
                account = values.get("windows_user", "").casefold()
                for vm in vms:
                    target.accounts.setdefault(vm, set()).add(account)
    if not targets:
        raise ValueError("No targets in the rollout CSVs")
    return list(targets.values())


def ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def powershell(body: str):
    prefix = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
    command = base64.b64encode((prefix + body).encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        capture_output=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"PowerShell failed ({result.returncode}): {result.stderr}\n{result.stdout}")
    return json.loads(result.stdout)


def task_inventory(pc: str) -> list[dict]:
    # Task Scheduler COM API is language-independent (including task state).
    # Run locally against the remote service; no remote script or task is started.
    return powershell(
        "$svc=New-Object -ComObject Schedule.Service; $svc.Connect(" + ps_quote(pc) + "); "
        "function Scan($f) { foreach($t in $f.GetTasks(1)) { "
        "if ($t.Name -like 'MCT_Rollout_*' -or $t.Xml -match 'Virtual_Machines') { "
        "[pscustomobject]@{path=$t.Path; state=[int]$t.State; xml=[string]$t.Xml} } }; "
        "foreach($sub in $f.GetFolders(0)) { Scan $sub } }; "
        "$items=@(Scan ($svc.GetFolder('\\'))); ConvertTo-Json -InputObject $items -Depth 4 -Compress"
    )


def action_text(task: dict) -> tuple[str, str, int]:
    xml = ET.fromstring(task["xml"])
    actions = xml.find("{*}Actions")
    if actions is None:
        return "", "", 0
    exec_action = actions.find("{*}Exec")
    if exec_action is None:
        return "", "", len(actions)
    return (exec_action.findtext("{*}Command", ""), exec_action.findtext("{*}Arguments", ""), len(actions))


def classify_task(task: dict) -> tuple[str, bool]:
    """Return old/new/foreign/ambiguous and whether the action resembles our rollout."""
    command, args, count = action_text(task)
    action = (command + " " + args).casefold()
    match = TASK.fullmatch(task["path"])
    old = OLD.casefold() + "\\" in action
    new = NEW.casefold() + "\\" in action
    if not match:
        return ("ambiguous" if old or "mct_rollout_" in task["path"].casefold() else "foreign", False)
    if new and not old:
        return "new", True
    if not old or new:
        return "ambiguous", False
    kind = match[1].casefold()
    executable = command.rsplit("\\", 1)[-1].casefold()
    normal = count == 1 and (
        (kind == "unpack" and executable in {"cmd", "cmd.exe"}
         and re.fullmatch(r'/c\s+"?' + re.escape(OLD.casefold())
                          + r'\\tools\\mct-unpack-' + VM + r'-[0-9]+\.cmd"?', args.strip().casefold()) is not None)
        or (kind == "hashps" and executable in {"powershell", "powershell.exe"}
            and "get-filehash" in action and ".sha256.remote" in action)
        or (kind == "hashcu" and executable in {"cmd", "cmd.exe"}
            and "certutil -hashfile" in action and ".sha256.remote" in action)
    )
    return "old", normal


def delete_task(pc: str, task: dict) -> None:
    # Re-check identity and state immediately before deletion. Never terminate
    # a running task or delete one that changed since the inventory.
    result = powershell(
        "$svc=New-Object -ComObject Schedule.Service; $svc.Connect(" + ps_quote(pc) + "); "
        "$folder=$svc.GetFolder('\\'); $name=" + ps_quote(task["path"].lstrip("\\")) + "; "
        "$t=$folder.GetTask($name); "
        "if ($t.Xml -cne " + ps_quote(task["xml"]) + ") { throw 'Task changed' }; "
        "if ([int]$t.State -notin @(1,3)) { throw 'Task not idle' }; "
        "$folder.DeleteTask($name,0); ConvertTo-Json -InputObject $true"
    )
    if result is not True:
        raise RuntimeError("Task deletion not confirmed")


def retire_tasks(target: Target, apply: bool) -> bool:
    ok = True
    for task in task_inventory(target.pc):
        kind, normal = classify_task(task)
        if kind in {"new", "foreign"}:
            continue
        if kind == "ambiguous" or not normal or task["state"] not in (1, 3):
            LOG.warning("%s: unusual task (classification=%s state=%s):\n%s",
                        target.label, kind, task["state"], json.dumps(task, ensure_ascii=False, indent=2))
            ok = False
        # A clearly named old task with a legacy action is ours: retire it even
        # when the action is unusual, but block file cleanup pending review.
        if kind == "old" and task["state"] in (1, 3):
            if apply:
                delete_task(target.pc, task)
            LOG.info("%s: %s task %s", target.label, "DELETED" if apply else "WOULD DELETE", task["path"])
    if apply:
        for task in task_inventory(target.pc):
            if classify_task(task)[0] in {"old", "ambiguous"}:
                LOG.warning("%s: task remains:\n%s", target.label, json.dumps(task, ensure_ascii=False, indent=2))
                ok = False
    return ok


def file_info(path: Path) -> dict:
    s = path.lstat()
    attrs = getattr(s, "st_file_attributes", 0)
    info = {
        "path": str(path), "size": s.st_size,
        "created": datetime.fromtimestamp(getattr(s, "st_birthtime", s.st_ctime)).isoformat(),
        "modified": datetime.fromtimestamp(s.st_mtime).isoformat(),
        "attributes": hex(attrs), "links": s.st_nlink,
        "type": "directory" if stat.S_ISDIR(s.st_mode) else "file" if stat.S_ISREG(s.st_mode) else "other",
        "reparse": bool(attrs & 0x400 or stat.S_ISLNK(s.st_mode)),
    }
    if info["reparse"]:
        info["reparse_tag"] = hex(getattr(s, "st_reparse_tag", 0))
        try:
            info["link_target"] = os.readlink(path)
        except OSError as exc:
            info["link_target"] = str(exc)
    return info


def acl_info(path: Path) -> dict:
    return powershell(
        "$a=Get-Acl -LiteralPath " + ps_quote(str(path)) + "; "
        "$sid=[Security.Principal.SecurityIdentifier]; "
        "$rules=@($a.GetAccessRules($true,$true,$sid) | ForEach-Object { "
        "[pscustomobject]@{sid=$_.IdentityReference.Value; rights=[int]$_.FileSystemRights; "
        "inherited=$_.IsInherited; allow=([int]$_.AccessControlType -eq 0); "
        "inheritance=[int]$_.InheritanceFlags; propagation=[int]$_.PropagationFlags} }); "
        "[pscustomobject]@{owner=$a.GetOwner($sid).Value; sddl=$a.Sddl; rules=$rules; "
        "protected=$a.AreAccessRulesProtected; current=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value} "
        "| ConvertTo-Json -Depth 5 -Compress"
    )


def assigned_account(target: Target, vm: str) -> str | None:
    accounts = target.accounts.get(vm, set())
    if len(accounts) != 1:
        return None
    account = next(iter(accounts))
    return account if re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,62}", account) else None


def resolve_student_sid(domain: str, account: str) -> str:
    # Resolve the exact configured domain account, never an arbitrary file owner.
    if not HOST.fullmatch(domain) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,62}", account):
        raise ValueError("Invalid Windows domain/account")
    result = powershell(
        "$a=[Security.Principal.NTAccount]::new(" + ps_quote(domain) + "," + ps_quote(account) + "); "
        "$sid=$a.Translate([Security.Principal.SecurityIdentifier]).Value; "
        "ConvertTo-Json -InputObject $sid -Compress"
    )
    if not isinstance(result, str) or not re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", result):
        raise ValueError("Expected an individual domain account SID")
    return result


def acl_expected(acl: dict, *, directory: bool = False, student_owner: str | None = None) -> bool:
    # Observed default inherited ACL on the school PCs. Ignore SYNCHRONIZE
    # (added by Windows to allow rules). Explicit or different ACLs need review.
    expected = {"S-1-5-18": 2032127, "S-1-5-32-544": 2032127,
                "S-1-5-32-545": 131241, "S-1-5-11": 197055}
    owner = acl["owner"]
    current = acl["current"]
    owners = {"S-1-5-18", "S-1-5-32-544", current, current.rsplit("-", 1)[0] + "-512"}
    if student_owner is not None and not directory:
        owners.add(student_owner)
        if owner == student_owner and any(r["inheritance"] != 0 or r["propagation"] != 0
                                          for r in acl["rules"]):
            return False
    if owner not in owners or acl["protected"]:
        return False

    # C:\\ can also supply an inherited, inherit-only generic-rights ACE for
    # Authenticated Users on directories (SD/GX/GW/GR). Accept exactly the
    # observed variant, not arbitrary duplicate or extra ACEs.
    base = []
    extra = 0
    for rule in acl["rules"]:
        if not rule["allow"] or not rule["inherited"]:
            return False
        if (directory and rule["sid"] == "S-1-5-11"
                and rule["rights"] == -536805376
                and rule["inheritance"] == 3 and rule["propagation"] == 2):
            extra += 1
        else:
            base.append(rule)
    if extra > 1 or len(base) != len(expected) or {r["sid"] for r in base} != set(expected):
        return False
    if extra and any(r["inheritance"] != (0 if r["sid"] == "S-1-5-11" else 3)
                     or r["propagation"] != 0 for r in base):
        return False
    return all((r["rights"] & ~1048576) == (expected[r["sid"]] & ~1048576) for r in base)


def valid_sha256_marker(data: bytes, image_name: str) -> bool:
    # Older rollouts retained the sha256sum filename; reject a different
    # filename, path, extra record or oversized marker.
    return len(data) <= 256 and re.fullmatch(
        rb"[0-9a-fA-F]{64}(?:[ \t]+" + re.escape(image_name.encode("ascii")) + rb")?[ \t\r\n]*",
        data,
    ) is not None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def expected_script(path: Path, vm: str) -> bool:
    if path.stat().st_size > 8192:
        return False
    tmp, disk = f"{OLD}\\{vm}.vmdk.tmp", f"{OLD}\\{vm}.vmdk"
    lines = [
        "@echo off", "setlocal", f'if exist "{tmp}" del /f /q "{tmp}"',
        f'"{OLD}\\tools\\zstd.exe" -d -f "{disk}.zst" -o "{tmp}"',
        "if errorlevel 1 exit /b %errorlevel%", f'if not exist "{tmp}" exit /b 21',
        f'move /y "{tmp}" "{disk}"', "if errorlevel 1 exit /b %errorlevel%",
        f'if not exist "{disk}" exit /b 22', "exit /b 0",
    ]
    return path.read_bytes().replace(b"\r", b"").decode("ascii", "replace").splitlines() == lines


def inventory(root: Path, target: Target, action: str, trusted_hash: str | None,
              domain: str) -> tuple[list[Path], bool]:
    """Inspect all root entries before selecting any deletions; never descend unknown dirs."""
    records: list[Path] = []
    ok = True
    resolved: dict[str, str | None] = {}

    def inspect(path: Path, location: str) -> None:
        nonlocal ok
        info = file_info(path)
        reasons = []
        name = path.name.casefold()
        is_dir = info["type"] == "directory"
        if info["reparse"]:
            reasons.append("reparse point; not followed")
        elif info["type"] not in {"file", "directory"}:
            reasons.append("unsupported object type")
        elif not is_dir and info["links"] != 1:
            reasons.append("unexpected hard-link count")
        else:
            info["acl"] = acl_info(path)
            acl = info["acl"]
            image = IMAGE.fullmatch(name) if location == "entry" and not is_dir else None
            student_owner = None
            if (image and image[1] in target.vms
                    and not acl_expected(acl, directory=is_dir)):
                account = assigned_account(target, image[1])
                if account is not None:
                    if account not in resolved:
                        try:
                            resolved[account] = resolve_student_sid(domain, account)
                        except Exception as exc:
                            LOG.warning("%s: could not resolve assigned account %s: %s",
                                        target.label, account, exc)
                            resolved[account] = None
                    student_owner = resolved[account]
            if not acl_expected(acl, directory=is_dir, student_owner=student_owner):
                reasons.append("ACL or owner differs from observed legacy baseline")
            if location == "root":
                if not is_dir:
                    reasons.append("legacy root is not a directory")
            elif location == "entry":
                image, lock = IMAGE.fullmatch(name), LOCK.fullmatch(name)
                if name == "tools" and is_dir:
                    pass
                elif lock and is_dir and lock[1] in target.vms:
                    reasons.append("VMware lock present; shut VM down and inspect")
                elif image and not is_dir and image[1] in target.vms:
                    if name.endswith(".sha256") and (info["size"] > 256 or
                            not valid_sha256_marker(path.read_bytes(), name.removesuffix(".sha256"))):
                        reasons.append("invalid SHA256 marker")
                else:
                    reasons.append("unknown legacy entry or VM not assigned to this PC")
            elif location == "tools":
                script = SCRIPT.fullmatch(name)
                if name == "zstd.exe" and not is_dir:
                    if info["size"] <= 32 * 1024 * 1024:
                        info["sha256"] = sha256(path)
                    if trusted_hash is None or info.get("sha256") != trusted_hash:
                        reasons.append("zstd.exe does not match trusted local rollout binary")
                elif script and not is_dir and script[1] in target.vms:
                    if not expected_script(path, script[1]):
                        reasons.append("unexpected unpack script contents")
                else:
                    reasons.append("unexpected tools entry")
        if reasons:
            ok = False
            if not info["reparse"] and info["type"] == "file" and info["links"] == 1:
                if info["size"] <= 32 * 1024 * 1024 and "sha256" not in info:
                    info["sha256"] = sha256(path)
            LOG.warning("%s: %s\n%s", target.label, "; ".join(reasons),
                        json.dumps(info, ensure_ascii=False, indent=2))
        else:
            LOG.info("%s: expected %s (%s bytes)", target.label, path, info["size"])
        records.append(path)
        # Descend only the explicitly known directories, even if ACL anomalous;
        # never traverse a reparse point or an unexpected directory.
        if is_dir and not info["reparse"] and (location == "root" or (location == "entry" and name == "tools")):
            for child in sorted(path.iterdir(), key=lambda p: p.name.casefold()):
                inspect(child, "entry" if location == "root" else "tools")

    try:
        root.lstat()
    except FileNotFoundError:
        return [], True
    inspect(root, "root")
    if action == "tools":
        tools = root / "tools"
        records = [p for p in records if p == tools or tools in p.parents]
    return records, ok


def remove_entries(paths: list[Path], target: Target) -> None:
    # No recursive deletion: only inspected entries, bottom-up. A surprise
    # file prevents rmdir rather than being silently swept up.
    for path in sorted(paths, key=lambda p: len(p.parts), reverse=True):
        for ancestor in [*reversed(path.parents), path]:
            if ancestor == Path(path.anchor):
                continue
            if file_info(ancestor)["reparse"]:
                raise RuntimeError(f"Reparse point appeared: {ancestor}")
        info = file_info(path)
        if info["type"] == "directory":
            path.rmdir()
        elif info["type"] == "file" and info["links"] == 1:
            path.unlink()
        else:
            raise RuntimeError(f"File type changed: {path}")
        LOG.info("%s: DELETED %s", target.label, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("tasks", "tools", "all"))
    parser.add_argument("--apply", action="store_true", help="actually delete (no prompts)")
    parser.add_argument("--pc", action="append", default=[], help="limit to listed CSV PC(s)")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run on Windows")
    try:
        targets = targets_from_csvs(SCRIPTS / "config")
        if args.pc:
            wanted = {p.casefold() for p in args.pc}
            targets = [t for t in targets if t.pc.casefold() in wanted]
            if {t.pc.casefold() for t in targets} != wanted:
                raise ValueError("--pc must identify a PC in the rollout CSVs")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    logs = SCRIPTS.parent / "logs"
    logs.mkdir(exist_ok=True)
    logfile = logs / f"cleanup-legacy-{datetime.now():%Y%m%d-%H%M%S-%f}.log"
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(logfile, encoding="utf-8")])
    LOG.info("%s %s: %s PCs; log %s", "APPLY" if args.apply else "DRY RUN", args.action, len(targets), logfile)
    LOG.info("Maintenance window required: no student sessions, old VMs or concurrent rollouts.")
    domain = ""
    if args.action != "tasks":
        try:
            with (SCRIPTS / "config" / "config.toml").open("rb") as stream:
                config = tomllib.load(stream)
            # Locate the same configured Windows domain as the rollout.
            domain = config["rollout"]["windows_domain"]
            if not isinstance(domain, str) or not HOST.fullmatch(domain):
                raise ValueError("Invalid windows_domain")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(f"Cannot read Windows domain: {exc}")
    trusted = SCRIPTS / "tools" / "zstd.exe"
    trusted_hash = sha256(trusted) if args.action != "tasks" and trusted.is_file() else None
    good, failed = [], set()
    # Global phase 0: remove our old tasks everywhere before deleting any files.
    for target in targets:
        try:
            if retire_tasks(target, args.apply):
                good.append(target)
            else:
                failed.add(target.pc)
        except Exception as exc:
            failed.add(target.pc)
            LOG.exception("%s: task cleanup failed: %s", target.label, exc)
    if args.action != "tasks":
        for target in good:
            try:
                share = Path("\\\\" + target.pc + "\\C$\\")
                if not share.is_dir():
                    raise RuntimeError("Administrative share inaccessible")
                root = share / "Virtual_Machines"
                paths, ok = inventory(root, target, args.action, trusted_hash, domain)
                if not ok:
                    raise RuntimeError("Unexpected legacy contents; manual review required; no files deleted")
                if not paths:
                    LOG.info("%s: already clean", target.label)
                elif args.apply:
                    # Re-check tasks before touching files. Do not remove any
                    # task newly created while a cleanup is in progress.
                    if any(classify_task(t)[0] in {"old", "ambiguous"} for t in task_inventory(target.pc)):
                        raise RuntimeError("Old or ambiguous task appeared")
                    remove_entries(paths, target)
                else:
                    for path in paths:
                        LOG.info("%s: WOULD DELETE %s", target.label, path)
            except Exception as exc:
                failed.add(target.pc)
                LOG.exception("%s: file cleanup stopped: %s", target.label, exc)
    LOG.info("SUMMARY: %s OK, %s need manual review / retry", len(targets)-len(failed), len(failed))
    for target in targets:
        LOG.info("%s: %s", target.label, "REVIEW" if target.pc in failed else "OK")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
