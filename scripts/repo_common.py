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


def find_repositories(root: Path) -> list[Path]:
    assert_git_repo_root(root)
    repos = root / "repos"
    if not repos.is_dir():
        return [root]
    return [root, *sorted(p for p in repos.iterdir()
                          if p.is_dir() and not p.is_symlink())]
