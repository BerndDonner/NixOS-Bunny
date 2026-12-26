#!/usr/bin/env python3
"""Export local Git branches and their history without network access."""

import argparse
from datetime import datetime
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from repo_common import ROOT, assert_git_repo_root, find_repositories, git


def git_state(repo, label):
    branch = git(repo, "branch", "--show-current") or "<detached>"
    head = git(repo, "rev-parse", "HEAD")
    origin = (git(repo, "remote", "get-url", "origin")
              if "origin" in git(repo, "remote").splitlines() else "<none>")
    branches = git(repo, "for-each-ref", "--format=%(objectname) %(refname:strip=2)", "refs/heads")
    status = git(repo, "status", "--short")
    if status:
        print(f"WARNING: {label} has uncommitted/untracked changes; not in bundle.", file=sys.stderr)
    return (f"=== {label} ===\npath: {label}\ncheckout-path: {os.path.relpath(repo, ROOT)}\n"
            f"branch: {branch}\nHEAD: {head}\n"
            f"origin: {origin}\nlocal branches:\n{branches or '  <none>'}\n"
            f"status:\n{status or '  clean'}\n\n")


def open_unique_zip(requested):
    requested.parent.mkdir(parents=True, exist_ok=True)
    candidate = requested
    n = 2
    while True:
        try:
            return candidate, ZipFile(candidate, "x")
        except FileExistsError:
            suffix = ".zip" if requested.name.endswith(".zip") else ""
            stem = requested.name.removesuffix(suffix) if suffix else requested.name
            candidate = requested.with_name(f"{stem}-{n}{suffix}")
            n += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path)
    args = parser.parse_args()
    # Partial clones must not contact a promisor remote during export.
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    try:
        repos = find_repositories(ROOT)
        head = git(ROOT, "rev-parse", "--short=8", "HEAD")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        requested = args.output or ROOT.parent / f"{ROOT.name}-chatgpt-{stamp}-{head}.zip"
        with TemporaryDirectory() as tmp:
            stage = Path(tmp) / ROOT.name
            stage.mkdir()
            states = []
            for name, repo in repos:
                assert_git_repo_root(repo)
                label = "." if name == "." else f"repos/{name}"
                if git(repo, "rev-parse", "--is-shallow-repository") == "true":
                    raise ValueError(f"{label}: shallow repository; complete history required")
                target = (stage / f"{ROOT.name}.bundle" if repo == ROOT
                          else stage / "repos" / f"{name}.bundle")
                target.parent.mkdir(parents=True, exist_ok=True)
                git(repo, "bundle", "create", str(target), "--branches", "HEAD")
                states.append(git_state(repo, label))
            (stage / "GIT-STATE.txt").write_text("".join(states), encoding="utf-8")
            output, archive = open_unique_zip(requested)
            try:
                with archive:
                    for path in sorted(stage.rglob("*")):
                        if path.is_file():
                            # Git bundles already contain compressed packfiles.
                            archive.write(path, path.relative_to(tmp))
            except BaseException:
                output.unlink()
                raise
        print(f"Created: {output}")
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
