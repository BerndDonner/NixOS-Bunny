#!/usr/bin/env python3
"""Show the configured teacher repositories and guest deployments without fetching."""
import subprocess
import sys
from mct_vm.config import load_golden, load_vms, combine_inventory
from repo_common import ROOT, assert_git_repo_root, git

def main():
    golden, vms = load_golden(), load_vms()
    cfg = combine_inventory(golden, vms)
    failed = False
    for name, path in [(".", ROOT), *((key, repo.path) for key, repo in cfg.repositories.items())]:
        print(f"\n{name}: {path}", flush=True)
        try:
            assert_git_repo_root(path)
            branch = git(path, "branch", "--show-current") or "(detached)"
            print(f"  {branch} @ {git(path, 'rev-parse', '--short', 'HEAD')}")
            print(f"  remotes: {', '.join(git(path, 'remote').splitlines()) or '(none)'}")
            print("  " + (git(path, "status", "--short") or "clean").replace("\n", "\n  "))
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"  ERROR: {exc}", file=sys.stderr)
            failed = True
        if name != ".":
            repo = cfg.repositories[name]
            print(f"  guest: {repo.method or '(teacher only)'} {repo.origin} {repo.checkout}".rstrip())
            for mode, groups in cfg.deployment.items():
                for group, names in groups.items():
                    if name in names:
                        print(f"  deployment: {mode}.{group}")
    return int(failed)

if __name__ == "__main__":
    sys.exit(main())
