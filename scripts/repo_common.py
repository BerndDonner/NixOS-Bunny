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
    from mct_vm.config import load_config

    assert_git_repo_root(root)
    cfg = load_config(root / "scripts/config/config.toml")
    return [(".", root), *((name, repo.path) for name, repo in cfg.repositories.items())]
