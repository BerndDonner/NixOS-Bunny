{ pkgs, ... }:

let
  serialMonitorFix = import ./serial-monitor-fix.nix { inherit pkgs; };
  avrFix = pkgs.writeShellApplication {
    name = "mct-patch-avr";
    runtimeInputs = with pkgs; [ arduino-cli patchelf binutils coreutils findutils gnugrep util-linux nix ];
    text = ''
      export MCT_AVR_INTERPRETER="${pkgs.stdenv.cc.bintools.dynamicLinker}"
      ${builtins.readFile ./scripts/mct-patch-avr.sh}
    '';
  };

  vscodePreflight = pkgs.writeShellApplication {
    name = "mct-vscode-preflight";
    runtimeInputs = [ pkgs.coreutils ];
    text = builtins.readFile ./scripts/mct-vscode-preflight.sh;
  };

  # Native editor for every VM (classroom/lockdown, amd64/arm64). The launch
  # hook also covers the desktop entry, not only an interactive dev shell.
  nativeVscode = pkgs.vscode.overrideAttrs (old: {
    nativeBuildInputs = (old.nativeBuildInputs or [ ]) ++ [ pkgs.makeWrapper ];
    postFixup = (old.postFixup or "") + ''
      wrapProgram "$out/bin/code" \
        --run '${vscodePreflight}/bin/mct-vscode-preflight ${serialMonitorFix}/bin/mct-patch-serial-monitor ${avrFix}/bin/mct-patch-avr || echo "WARNING: native VS Code preflight failed" >&2'

      # Some upstream desktop launchers use the binary directly. Keep the
      # package's original metadata and arguments, but always use our wrapper.
      for desktop in "$out/share/applications/"*.desktop; do
        [ -f "$desktop" ] || continue
        if [ -L "$desktop" ]; then
          target="$(readlink -f "$desktop")"
          cp --remove-destination "$target" "$desktop"
        fi
        chmod u+w "$desktop"
        sed -i -E "s#^((Try)?Exec=)$out/lib/vscode/(bin/)?code([[:space:]]|$)#\\1$out/bin/code\\4#" "$desktop"
      done
    '';
  });
in
{
  environment.systemPackages = [ nativeVscode avrFix serialMonitorFix pkgs.arduino-cli ];
}
