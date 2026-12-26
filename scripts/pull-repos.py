#!/usr/bin/env python3
"""Fetch and fast-forward existing local branches; never push or switch branches."""

import argparse
import subprocess
import sys

from repo_common import ROOT, assert_git_repo_root, find_repositories, git


def run_git(repo, *args):
    # Inherit the terminal for SSH passphrase and credential prompts.
    subprocess.run(["git", "-C", str(repo), *args], check=True)


def pull_branch(repo, ref, local, upstream, remote):
    if not upstream or remote == ".":
        print(f"  {ref}: no remote upstream; skipped")
        return
    try:
        target = git(repo, "rev-parse", "--verify", "--quiet", upstream)
    except subprocess.CalledProcessError:
        raise ValueError(f"upstream {upstream} missing") from None
    if local == target:
        print(f"  {ref}: up to date")
        return
    ahead, behind = map(int, git(repo, "rev-list", "--left-right", "--count",
                                 f"{local}...{target}").split())
    if ahead and behind:
        raise ValueError(f"diverged ({ahead} ahead, {behind} behind)")
    if ahead:
        print(f"  {ref}: {ahead} ahead; kept")
        return

    current = git(repo, "branch", "--show-current")
    if current and ref == f"refs/heads/{current}":
        if git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
            raise ValueError("working tree not clean; skipped")
        for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                       "rebase-merge", "rebase-apply", "sequencer", "BISECT_START"):
            if (repo / git(repo, "rev-parse", "--git-path", marker)).exists():
                raise ValueError("Git operation in progress; skipped")
        run_git(repo, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", target)
    else:
        # A local fetch without '+' rejects non-fast-forwards and branches
        # checked out in another worktree. No checkout or FETCH_HEAD change.
        run_git(repo, "fetch", "--no-tags", "--no-write-fetch-head",
                "--no-recurse-submodules", ".", f"{target}:{ref}")
    print(f"  {ref}: fast-forwarded {behind} commit(s)")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    failures = []
    try:
        repos = find_repositories(ROOT)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for name, repo in repos:
        label = "." if name == "." else f"{name} ({repo})"
        print(f"\n=== {label} ===", flush=True)
        try:
            assert_git_repo_root(repo)
            for remote in git(repo, "remote").splitlines():
                run_git(repo, "fetch", "--prune", "--no-recurse-submodules", "--", remote)
            branches = git(repo, "for-each-ref",
                           "--format=%(refname)%09%(objectname)%09%(upstream)%09%(upstream:remotename)",
                           "refs/heads")
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            failures.append(f"{label}: {exc}")
            continue
        for line in branches.splitlines():
            ref, local, upstream, remote = line.split("\t")
            try:
                pull_branch(repo, ref, local, upstream, remote)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                failures.append(f"{label} {ref}: {exc}")
    if failures:
        print("\nFailed updates:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print("\nAll configured remote upstreams processed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
