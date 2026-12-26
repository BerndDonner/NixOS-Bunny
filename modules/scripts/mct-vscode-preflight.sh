# Called by the native VS Code wrapper, including desktop launches.
# Keep diagnostics even when there is no visible terminal; don't pollute
# VS Code CLI stdout or prevent the editor from opening on a patcher failure.
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/mct"
mkdir -p "$state_dir"
log="$state_dir/vscode-patches.log"
tmp="$(mktemp "$state_dir/.vscode-patches.XXXXXXXX")"
trap 'rm -f -- "$tmp"' EXIT
failed=0
{
    printf 'Native VS Code preflight: %s\n' "$(date -Is)"
    for patcher in "$@"; do
        printf '\n=== %s ===\n' "${patcher##*/}"
        if "$patcher"; then
            printf 'Completed\n'
        else
            printf 'FAILED: %s (exit %s)\n' "${patcher##*/}" "$?"
            failed=1
        fi
    done
} >"$tmp" 2>&1
mv -fT -- "$tmp" "$log"
trap - EXIT
if (( failed )); then
    printf 'WARNING: VS Code native patcher failed; see %s\n' "$log" >&2
fi
