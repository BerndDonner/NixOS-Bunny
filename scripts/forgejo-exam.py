#!/usr/bin/env python3
"""Forgejo administration for MCT lockdown/exam repositories.

The exam designation is the directory name configured as ``[lockdown].repo``.
For every active student row in ``scripts/config/rollout-lockdown.csv`` this
script can create one private, initially empty Forgejo repository:

    <exam>_<forgejo-login>

The local exam Git repository remains the authoritative starting state.  It is
copied into each lockdown VM by the existing git-bundle workflow; students push
that history to their personal Forgejo repository later over HTTPS.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from mct_vm.config import CONFIG_DIR, REPO_ROOT, load_config
from mct_vm.csv_model import CsvRow, read_rollout_csv, require_fields

LOCKDOWN_CSV = CONFIG_DIR / "rollout-lockdown.csv"


class ForgejoError(RuntimeError):
    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status


class ForgejoClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        data = None
        headers = {
            "Authorization": f"token {self.token}",
            "Accept": "application/json",
            "User-Agent": "nixos-bunny-forgejo-exam/1.0",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                payload = json.loads(raw.decode("utf-8")) if raw else None
                return response.status, payload
        except HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw) if raw else {}
                message = payload.get("message") or raw or exc.reason
            except json.JSONDecodeError:
                message = raw or str(exc.reason)
            raise ForgejoError(exc.code, str(message)) from exc
        except URLError as exc:
            raise ForgejoError(None, f"Network error: {exc.reason}") from exc

    def current_user(self) -> dict[str, Any]:
        status, payload = self._request("GET", "/api/v1/user")
        if status != 200 or not isinstance(payload, dict):
            raise ForgejoError(status, "Unexpected response from /api/v1/user")
        return payload

    def get_repo(self, owner: str, name: str) -> dict[str, Any] | None:
        path = f"/api/v1/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
        try:
            status, payload = self._request("GET", path)
            if status == 200 and isinstance(payload, dict):
                return payload
            raise ForgejoError(status, f"Unexpected response while reading {owner}/{name}")
        except ForgejoError as exc:
            if exc.status == 404:
                return None
            raise

    def is_collaborator(self, owner: str, repo: str, username: str) -> bool:
        path = (
            f"/api/v1/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/collaborators/{quote(username, safe='')}"
        )
        try:
            status, _ = self._request("GET", path)
        except ForgejoError as exc:
            if exc.status == 404:
                return False
            raise
        if status != 204:
            raise ForgejoError(status, f"Unexpected response while checking {username} on {owner}/{repo}")
        return True

    def collaborator_permission(self, owner: str, repo: str, username: str) -> str:
        path = (
            f"/api/v1/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/collaborators/{quote(username, safe='')}/permission"
        )
        status, payload = self._request("GET", path)
        if status != 200 or not isinstance(payload, dict):
            raise ForgejoError(status, f"Unexpected permission response for {username} on {owner}/{repo}")
        permission = payload.get("permission")
        if permission not in ("none", "read", "write", "admin", "owner"):
            raise ForgejoError(status, f"Unknown permission for {username} on {owner}/{repo}: {permission!r}")
        return permission

    def add_collaborator(self, owner: str, repo: str, username: str) -> None:
        path = (
            f"/api/v1/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/collaborators/{quote(username, safe='')}"
        )
        status, _ = self._request("PUT", path, {"permission": "write"})
        if status not in {201, 204}:
            raise ForgejoError(status, f"Unexpected response while granting {username} access to {owner}/{repo}")

    def remove_collaborator(self, owner: str, repo: str, username: str) -> bool:
        path = (
            f"/api/v1/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/collaborators/{quote(username, safe='')}"
        )
        try:
            status, _ = self._request("DELETE", path)
        except ForgejoError as exc:
            if exc.status == 404:
                return False
            raise
        if status != 204:
            raise ForgejoError(status, f"Unexpected response while revoking {username} access to {owner}/{repo}")
        return True

    def create_repo(self, *, name: str, description: str) -> dict[str, Any]:
        body = {
            "name": name,
            "description": description,
            "private": True,
            "auto_init": False,
            "has_issues": False,
            "has_projects": False,
            "has_wiki": False,
        }
        status, payload = self._request("POST", "/api/v1/user/repos", body)
        if status != 201 or not isinstance(payload, dict):
            raise ForgejoError(status, f"Unexpected response while creating repository {name}")
        return payload


def _running_native_windows_python_in_git_bash() -> bool:
    return os.name == "nt" and bool(os.environ.get("MSYSTEM"))


def prompt_secret(prompt: str) -> str:
    if _running_native_windows_python_in_git_bash():
        shell_code = (
            'IFS= read -r -s -p "$1" secret </dev/tty; '
            'status=$?; printf "\\n" >/dev/tty; '
            '[ "$status" -eq 0 ] || exit "$status"; printf "%s" "$secret"'
        )
        try:
            result = subprocess.run(
                ["bash", "-c", shell_code, "_", prompt],
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            )
            return result.stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise RuntimeError(
                "Secure token input failed in Git Bash; set FORGEJO_TOKEN as a fallback."
            ) from exc
    return getpass.getpass(prompt).strip()


def get_token() -> str:
    token = os.environ.get("FORGEJO_TOKEN", "").strip()
    if token:
        return token
    return prompt_secret("Forgejo API token: ")


def _exam_repo() -> Path:
    cfg = load_config()
    repo = cfg.lockdown_repo
    if repo is None:
        raise ValueError("[lockdown].repo is empty in scripts/config/config.toml")

    repos_dir = (REPO_ROOT / "repos").resolve()
    repo = repo.resolve()
    if repo.parent != repos_dir:
        raise ValueError(
            "[lockdown].repo must be a direct child of repos/ so its directory "
            "name can be used as the exam designation"
        )
    if not (repo / ".git").exists():
        raise FileNotFoundError(f"Lockdown repository is not a Git repository: {repo}")
    return repo


def _student_rows(owner: str) -> tuple[list[CsvRow], int]:
    document = read_rollout_csv(LOCKDOWN_CSV)
    rows = document.active_rows()
    seen: dict[str, int] = {}
    result: list[CsvRow] = []

    for row in rows:
        require_fields(row, ["vm", "forgejo", "full_name", "course"], command="create-repos")
        login = row.raw["forgejo"].strip()
        if login.casefold() == owner.casefold():
            continue
        key = login.casefold()
        if key in seen:
            raise ValueError(
                f"Duplicate Forgejo login in {LOCKDOWN_CSV}: {login} "
                f"(lines {seen[key]} and {row.line_no})"
            )
        seen[key] = row.line_no
        result.append(row)
    return result, len(rows) - len(result)


def _repo_name(exam: str, login: str) -> str:
    return f"{exam}_{login}"


def _forgejo_settings() -> tuple[str, str]:
    cfg = load_config()
    return f"https://{cfg.forgejo_host}", cfg.forgejo_exam_owner


def _checked_client(base_url: str, owner: str) -> ForgejoClient:
    token = get_token()
    if not token:
        raise ValueError("Forgejo token is empty")
    client = ForgejoClient(base_url, token)
    current = client.current_user()
    login = str(current.get("login") or current.get("username") or "").strip()
    if login.casefold() != owner.casefold():
        raise RuntimeError(
            f"Forgejo token belongs to {login or '<unknown>'}, but exam repositories "
            f"are managed below {owner}. Use the {owner} token."
        )
    return client


def _confirm(prompt: str) -> bool:
    print(f"{prompt} [Y/n] ", end="", flush=True)
    if _running_native_windows_python_in_git_bash():
        shell_code = (
            'IFS= read -r -s -n 1 key </dev/tty; '
            'status=$?; [ "$status" -eq 0 ] || exit "$status"; printf "%s" "$key"'
        )
        result = subprocess.run(
            ["bash", "-c", shell_code], stdout=subprocess.PIPE, text=True
        )
        if result.returncode in (130, -2):
            raise KeyboardInterrupt
        result.check_returncode()
        key = result.stdout or "\n"
    elif os.name == "nt":
        import msvcrt

        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            msvcrt.getwch()
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        previous = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            key = sys.stdin.read(1)
            if key == "\x1b":
                termios.tcflush(fd, termios.TCIFLUSH)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)
        if not key:
            raise EOFError("Terminal input closed")
    if key == "\x03":
        raise KeyboardInterrupt
    accepted = key in ("y", "Y", " ", "\r", "\n")
    print("yes" if accepted else "no")
    return accepted


def _process_student(
    client: ForgejoClient,
    *,
    action: str,
    owner: str,
    exam: str,
    row: CsvRow,
    interactive: bool,
) -> str:
    login = row.raw["forgejo"].strip()
    full_name = row.raw["full_name"].strip()
    course = row.raw["course"].strip()
    name = _repo_name(exam, login)
    label = f"{full_name} ({course}, {owner}/{name})"
    repo = client.get_repo(owner, name)
    if repo is not None:
        if repo.get("private") is not True:
            raise RuntimeError(f"Repository {owner}/{name} is not private")
        permissions = repo.get("permissions")
        if not isinstance(permissions, dict) or permissions.get("admin") is not True:
            raise RuntimeError(f"Administrative access to {owner}/{name} is required")

    if action == "create-repos":
        if repo is not None:
            return "already"
        if interactive and not _confirm(f"Create {label}?"):
            return "skipped"
        client.create_repo(
            name=name,
            description=f"{exam} - Prüfungsrepo für {full_name} ({login})",
        )
        return "created"

    if repo is None:
        return "missing"

    collaborator = client.is_collaborator(owner, name, login)
    if action == "grant":
        if collaborator and client.collaborator_permission(owner, name, login) in (
            "write", "admin", "owner"
        ):
            return "already"
        if interactive and not _confirm(f"Grant {label}?"):
            return "skipped"
        client.add_collaborator(owner, name, login)
        return "granted"
    if action == "revoke":
        if not collaborator:
            return "already"
        if interactive and not _confirm(f"Revoke {label}?"):
            return "skipped"
        return "revoked" if client.remove_collaborator(owner, name, login) else "already"
    raise AssertionError(action)


def run_action(*, action: str, dry_run: bool, interactive: bool) -> int:
    base_url, owner = _forgejo_settings()
    exam_repo = _exam_repo()
    exam = exam_repo.name
    students, skipped_owner = _student_rows(owner)

    print(f"Exam repository : {exam_repo}")
    print(f"Rollout mapping : {LOCKDOWN_CSV}")
    print(f"Forgejo         : {base_url}")
    print(f"Owner           : {owner}")
    print(f"Action          : {action}")
    print(f"Students        : {len(students)}")
    if skipped_owner:
        print(f"Teacher rows    : {skipped_owner} skipped ({owner})")

    if dry_run:
        print("\nDry run; no Forgejo requests will be made; candidates only:")
        for row in students:
            login = row.raw["forgejo"].strip()
            print(f"  {action}: {row.raw['full_name']} ({row.raw['course']}) -> {owner}/{_repo_name(exam, login)}")
        return 0

    if interactive and not (_running_native_windows_python_in_git_bash() or sys.stdin.isatty()):
        raise RuntimeError("Interactive mode requires a terminal")

    client = _checked_client(base_url, owner)
    counts = dict.fromkeys(("created", "granted", "revoked", "already", "missing", "skipped", "failed"), 0)
    failures: list[str] = []
    interrupted = False
    try:
        for row in students:
            label = f"{row.raw['full_name']} ({row.raw['course']}, {row.raw['forgejo']})"
            try:
                status = _process_student(
                    client, action=action, owner=owner, exam=exam,
                    row=row, interactive=interactive,
                )
                counts[status] += 1
                print(f"{status.upper():8} {label}")
            except (EOFError, subprocess.CalledProcessError):
                # Terminal input is unavailable; this is not a student-specific API error.
                raise
            except Exception as exc:
                counts["failed"] += 1
                message = f"{label}: {exc}"
                failures.append(message)
                print(f"ERROR    {message}", file=sys.stderr)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted; completed changes remain in effect.")

    print("\nSummary:")
    changed = {"create-repos": "created", "grant": "granted", "revoke": "revoked"}[action]
    for status in (changed, "already", "missing", "skipped", "failed"):
        print(f"  {status:8}: {counts[status]}")
    if failures:
        print("\nFailed operations:")
        for message in failures:
            print(f"  {message}")
    if interrupted:
        return 130
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage per-student Forgejo repositories for lockdown exams."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("create-repos", "Create missing private empty repositories."),
        ("grant", "Grant write access to existing exam repositories."),
        ("revoke", "Remove existing exam repository access."),
    ):
        child = sub.add_parser(command, help=help_text)
        child.add_argument("--dry-run", action="store_true")
        child.add_argument("-i", "--interactive", action="store_true",
                           help="Confirm each pending operation with a single key.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_action(action=args.command, dry_run=args.dry_run, interactive=args.interactive)
    except KeyboardInterrupt:
        return 130
    except (OSError, EOFError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
