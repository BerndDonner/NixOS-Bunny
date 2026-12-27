# Shared check for a freshly initialized or cleaned-up generation-based ESP.
# Source from Bash; the subshell limits the glob options to this check.
verify_single_boot_entry() (
    shopt -s nullglob nocaseglob
    local esp=$1 current_system=$2
    local -a entries=("$esp"/loader/entries/*.conf)
    local -a ukis=("$esp"/EFI/Linux/*.efi)
    fail() { echo "ERROR: $*" >&2; exit 1; }

    [[ "${#entries[@]}" -eq 1 ]] || fail "expected exactly one boot entry, found ${#entries[@]}"
    [[ "${#ukis[@]}" -eq 0 ]] || fail "unexpected UKI on the ESP"
    [[ "${entries[0]##*/}" != nixos-bootstrap.conf ]] || fail "initial Repart boot entry remains"

    # NixOS 26.11 uses content-hash filenames; older versions use generation
    # numbers. Accept either, but require one unambiguous init= for this system.
    awk -v expected="init=$current_system/init" '
        $1 == "options" { for (i = 2; i <= NF; i++) if ($i ~ /^init=/) {
            count++; if ($i == expected) matched++
        } }
        END { exit !(count == 1 && matched == 1) }
    ' "${entries[0]}" || fail "boot entry does not select the current system"
)
