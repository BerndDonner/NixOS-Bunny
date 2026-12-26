"""Provision the shared native learning-path viewer before exam lockdown."""

from pathlib import Path
import subprocess
from urllib.parse import urlsplit


def forgejo_origin(repo: Path, forgejo_host: str) -> str:
    if not (repo / ".git").exists():
        raise FileNotFoundError(f"Learning path is not a Git repository: {repo}")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True,
            stdout=subprocess.PIPE, text=True,
        ).stdout

    candidates = set()
    for remote in git("remote").splitlines():
        for url in git("config", "--local", "--get-all", f"remote.{remote}.url").splitlines():
            try:
                parsed = urlsplit(url)
                if (parsed.scheme == "https" and parsed.hostname == forgejo_host.casefold()
                        and parsed.port in (None, 443) and parsed.username is None
                        and parsed.password is None and not parsed.query and not parsed.fragment
                        and parsed.path.strip("/") and not any(c.isspace() for c in url)):
                    candidates.add(url)
            except ValueError:
                continue
    if len(candidates) != 1:
        raise ValueError(
            f"Expected exactly one credential-free HTTPS Forgejo mirror URL on {forgejo_host} "
            f"in {repo}; configure that URL as a local Git remote (found {len(candidates)} distinct URLs)."
        )
    return candidates.pop()


def provision_script() -> str:
    return r'''set -euo pipefail

bundle=$1
branch=$2
origin=$3
system=$4
repo_dir="$HOME/MCT-Lernpfad"
roots="$HOME/.local/share/mct-lernpfad/gc-roots"
fail() { echo "ERROR: $*" >&2; exit 1; }

[[ -f "$bundle" ]] || fail "learning path bundle is missing"
[[ ! -e "$repo_dir" && ! -L "$repo_dir" ]] || fail "$repo_dir already exists; use a clean golden image"
git init --initial-branch="$branch" "$repo_dir"
cd "$repo_dir"
git fetch --no-tags --update-head-ok "$bundle" 'refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*'
git show-ref --verify --quiet "refs/heads/$branch" || fail "missing learning path branch: $branch"
git switch --discard-changes "$branch"
git reset --hard "refs/heads/$branch"
git remote add origin "$origin"
git config --local "branch.$branch.remote" origin
git config --local "branch.$branch.merge" "refs/heads/$branch"
[[ -f flake.nix && -f flake.lock && -f mct-lernpfad.md && -d app ]] || fail "incomplete learning path checkout"

# Archive the locked input graph and retain each input independently of the
# viewer closure. The evaluator may need these sources after a content update.
mkdir -p "$roots"
archive=$(nix flake archive --no-update-lock-file --json .)
inputs=$(jq -er '[.inputs | .. | objects | .path? | strings] | unique | if length == 0 then error("missing flake inputs") else .[] end' <<< "$archive")
index=0
while IFS= read -r input; do
    nix-store --add-root "$roots/input-$index" --realise "$input" >/dev/null
    index=$((index + 1))
done <<< "$inputs"
nix build --no-update-lock-file --out-link "$roots/viewer" .#mct-viewer
viewer=$(readlink -f "$roots/viewer")
[[ -x "$viewer/bin/mct-viewer" ]] || fail "viewer executable is missing"

# Disable downloads and all builders. This checks both the package and the
# default app used by plain nix run, without requiring a graphical session.
check_offline_viewer() {
    local actual program
    actual=$(nix build --offline --no-update-lock-file --no-link --print-out-paths \
        --option max-jobs 0 --option builders "" .#mct-viewer)
    [[ "$actual" == "$viewer" ]] || fail "learning path requires a different viewer build"
    program=$(nix eval --offline --no-update-lock-file --raw ".#apps.$system.default.program")
    [[ "$program" == "$viewer/bin/mct-viewer" ]] || fail "default app does not use the prepared viewer"
}
check_offline_viewer

# A new Git revision containing only a Markdown change must still resolve to
# the same viewer. Use a disposable checkout, not a dirty student repository.
probe=$(mktemp -d)
trap 'rm -rf -- "$probe"' EXIT
git clone --quiet --single-branch --branch "$branch" "$repo_dir" "$probe/repo"
cd "$probe/repo"
printf '\n<!-- offline provisioning probe -->\n' >> mct-lernpfad.md
git add mct-lernpfad.md
git -c user.name='MCT VM provisioning' -c user.email='mct-probe@example.invalid' \
    -c commit.gpgsign=false commit --quiet --no-verify -m 'Offline content update probe'
check_offline_viewer
cd "$repo_dir"
[[ -z "$(git status --porcelain)" ]] || fail "learning path checkout is not clean"
rm -f -- "$bundle"
echo "Learning path installed and offline viewer verified: $repo_dir ($branch)"
'''
