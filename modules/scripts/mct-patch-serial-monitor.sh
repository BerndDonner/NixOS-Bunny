# Invoked by writeShellApplication. Only patch the user-installed Serial
# Monitor's native glibc bindings for the current host architecture.
libdir="${MCT_SERIAL_MONITOR_LIB:?Missing GCC runtime library directory}"
[[ -f "$libdir/libstdc++.so.6" ]] || { echo "Missing libstdc++.so.6 in $libdir" >&2; exit 1; }
case "$(uname -m)" in
    x86_64) machine='Advanced Micro Devices X86-64' ;;
    aarch64) machine='AArch64' ;;
    *) echo "Unsupported Serial Monitor host architecture" >&2; exit 1 ;;
esac

shopt -s nullglob globstar
for extension in "$HOME"/.vscode/extensions/ms-vscode.vscode-serial-monitor-*; do
    [[ -d "$extension" && ! -L "$extension" ]] || continue
    bindings="$extension/dist/node_modules/@serialport/bindings-cpp"
    if [[ ! -d "$bindings" || -L "$bindings" ]]; then
        echo "WARNING: Serial Monitor bindings not found in $extension" >&2
        continue
    fi
    (
        flock -x 9
        count=0
        matching=0
        for file in "$bindings"/**/*.node; do
            [[ -f "$file" && ! -L "$file" ]] || continue
            # Never modify foreign-architecture or musl prebuilds.
            header="$(LC_ALL=C readelf -h "$file" 2>/dev/null)" || continue
            [[ "$header" == *"$machine"* ]] || continue
            needed="$(patchelf --print-needed "$file")"
            [[ "$file" != *musl* && "$needed" != *libc.musl* ]] || continue
            matching=$((matching + 1))
            if ! grep -Fx 'libstdc++.so.6' <<< "$needed" >/dev/null; then
                continue
            fi
            old_rpath="$(patchelf --print-rpath "$file")"
            new_rpath="$libdir"
            IFS=: read -r -a entries <<< "$old_rpath"
            for entry in "${entries[@]}"; do
                case "$entry" in
                    ""|"$libdir"|/nix/store/*-gcc-*-lib/lib) continue ;;
                esac
                new_rpath+=":$entry"
            done
            # Keep the runtime alive even after the development shell exits.
            # Roots disappear when the extension version is removed.
            root_dir="$extension/.mct-gc-roots"
            mkdir -p "$root_dir"
            runtime="${libdir%/lib}"
            root="$root_dir/${runtime##*/}"
            if [[ ! -L "$root" || "$(readlink "$root")" != "$runtime" ]]; then
                nix-store --add-root "$root" --realise "$runtime" >/dev/null
            fi
            [[ "$old_rpath" != "$new_rpath" ]] || continue
            # Replace atomically so a previously loaded addon keeps its old inode.
            tmp="$(mktemp --tmpdir="$(dirname "$file")" .mct-serial-monitor.XXXXXXXX)"
            trap 'rm -f -- "$tmp"' EXIT
            cp --preserve=mode "$file" "$tmp"
            patchelf --set-rpath "$new_rpath" "$tmp"
            mv -fT -- "$tmp" "$file"
            trap - EXIT
            count=$((count + 1))
        done
        if (( matching == 0 )); then
            echo "WARNING: No glibc Serial Monitor Node binding for $(uname -m) in $extension" >&2
        fi
        if (( count > 0 )); then
            printf 'Serial Monitor %s: %s native bindings patched\n' "${extension##*/}" "$count"
        fi
    ) 9>"$extension/.mct-serial-monitor.lock"
done
