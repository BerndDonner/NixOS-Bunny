# Included by pkgs.writeShellApplication (bash, errexit, nounset, pipefail).
# Arduino Maker Workshop lets IntelliSense launch the downloaded compiler
# directly, outside the Arduino CLI's runtime environment.

interp="${MCT_AVR_INTERPRETER:?Missing Nix dynamic linker}"
libdir="${interp%/*}"
glibc="${libdir%/*}"

# The host compiler is distributed for both Linux x86-64 and AArch64.
# AVR target files are never altered; only matching host ELF interpreters.
case "$(uname -m)" in
    x86_64) loader=ld-linux-x86-64.so.2; machine="Advanced Micro Devices X86-64" ;;
    aarch64) loader=ld-linux-aarch64.so.1; machine="AArch64" ;;
    *) echo "Unsupported AVR-GCC host architecture" >&2; exit 1 ;;
esac
if [[ ! -x "$interp" || "$interp" != /nix/store/*-glibc-*/lib/"$loader" ]]; then
    echo "Unexpected Nix dynamic linker: $interp" >&2
    exit 1
fi

# Allow the teacher to select the extension's actual data directory.
data_dir="${MCT_AVR_DATA_DIR:-}"
if [[ -z "$data_dir" ]]; then
    data_dir="$(arduino-cli config get directories.data)"
fi
if [[ "$data_dir" != /* || "$data_dir" == *$'\n'* ]]; then
    echo "Invalid Arduino data directory: $data_dir" >&2
    exit 1
fi

shopt -s nullglob
found=0
for toolchain in "$data_dir"/packages/arduino/tools/avr-gcc/*; do
    [[ -d "$toolchain" && -x "$toolchain/bin/avr-g++" ]] || continue
    found=$((found + 1))

    (
        # Serialize our own patch runs. Do not patch during platform installation
        # or compilation.
        flock -x 9

        # Register a GC root before changing any ELF file. A separate root for
        # each glibc revision keeps previous patches usable even after a failure.
        # Removing the Arduino toolchain also removes its indirect roots.
        root_dir="$toolchain/.mct-gc-roots"
        mkdir -p "$root_dir"
        root="$root_dir/${glibc##*/}"
        if [[ ! -L "$root" || "$(readlink "$root")" != "$glibc" ]]; then
            nix-store --add-root "$root" --realise "$glibc" >/dev/null
        fi

        # Only change dynamic host executables, not AVR binaries, headers,
        # scripts, or static executables. Also recognise our earlier patches.
        file_list="$(mktemp)"
        trap 'rm -f -- "$file_list"' EXIT
        find "$toolchain" -type f -executable -print0 > "$file_list"

        count=0
        while IFS= read -r -d '' file; do
            old_interp="$(patchelf --print-interpreter "$file" 2>/dev/null)" || continue
            case "$old_interp" in
                /lib/"$loader"|/lib64/"$loader"|/nix/store/*-glibc-*/lib/"$loader") ;;
                *) continue ;;
            esac

            header="$(LC_ALL=C readelf -h "$file" 2>/dev/null)" || continue
            [[ "$header" == *"$machine"* ]] || continue
            old_rpath="$(patchelf --print-rpath "$file")"
            new_rpath="$libdir"
            IFS=: read -r -a entries <<< "$old_rpath"
            for entry in "${entries[@]}"; do
                case "$entry" in
                    ""|/nix/store/*-glibc-*/lib) continue ;;
                esac
                new_rpath+=":$entry"
            done

            if [[ "$old_interp" != "$interp" || "$old_rpath" != "$new_rpath" ]]; then
                patchelf --set-interpreter "$interp" --set-rpath "$new_rpath" "$file"
                count=$((count + 1))
            fi
        done < "$file_list"

        # Exercise the compiler and cc1plus as launched by IntelliSense.
        "$toolchain/bin/avr-g++" -mmcu=atmega328p -dM -E -x c++ - </dev/null |
            grep -Fx '#define __AVR_ATmega328P__ 1' >/dev/null
        printf 'AVR-GCC %s: OK (%s executables patched)\n' "${toolchain##*/}" "$count"
    ) 9>"$toolchain/.mct-patch.lock"
done

if (( found == 0 )); then
    printf 'No installed Arduino AVR-GCC toolchain in %s (normal before board installation).\n' "$data_dir"
fi
