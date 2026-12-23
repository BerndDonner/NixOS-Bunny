{ pkgs }:
pkgs.writeShellApplication {
  name = "mct-patch-serial-monitor";
  runtimeInputs = with pkgs; [ patchelf binutils coreutils gnugrep util-linux nix ];
  text = ''
    export MCT_SERIAL_MONITOR_LIB="${pkgs.stdenv.cc.cc.lib}/lib"
    ${builtins.readFile ./scripts/mct-patch-serial-monitor.sh}
  '';
}
