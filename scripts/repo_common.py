"""Shared helpers for the teacher's independent local repositories."""

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(repo), *args], text=True
    ).rstrip("\n")


def assert_git_repo_root(repo: Path) -> None:
    if Path(git(repo, "rev-parse", "--show-toplevel")).resolve() != repo.resolve():
        raise ValueError(f"Not the root of its own Git repository: {repo}")


def find_repositories(root: Path) -> list[tuple[str, Path]]:
    from mct_vm.config import load_golden, load_vms, combine_inventory

    assert_git_repo_root(root)
    directory = root / "scripts/config"
    repos = combine_inventory(load_golden(directory), load_vms(directory)).repositories
    return [(".", root), *((name, repo.path) for name, repo in repos.items())]
