{ config, lib, ... }:

{
  # ARM Repart images initially contain the complete store closure but not its
  # database. Follow the registration sequence of nixpkgs' sd-image.nix;
  # see https://github.com/NixOS/nixpkgs/issues/508743.
  # This is conditional so rebuilding an existing Disko image is harmless.
  systemd.services.mct-repart-first-boot = {
    description = "Initialize the Repart image's Nix store and boot generation";
    unitConfig = {
      DefaultDependencies = false;
      ConditionPathExists = "/nix-path-registration";
    };
    wantedBy = [ "sysinit.target" ];
    requiredBy = [
      "nix-daemon.socket"
      "nix-daemon.service"
      "home-manager-student.service"
    ];
    before = [
      "sysinit.target"
      "shutdown.target"
      "nix-daemon.socket"
      "nix-daemon.service"
      "home-manager-student.service"
    ];
    after = [ "local-fs.target" ];
    conflicts = [ "shutdown.target" ];
    restartIfChanged = false;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      set -eu
      ${lib.getExe' config.nix.package.out "nix-store"} --load-db < /nix-path-registration
      touch /etc/NIXOS
      ${lib.getExe' config.nix.package.out "nix-env"} -p /nix/var/nix/profiles/system --set /run/current-system

      # Install the normal, mutable systemd-boot layout using the actual guest
      # generation. It cleans nixos-bootstrap.conf and its temporary payloads.
      # No UKI or permanent fallback to the initial generation is left behind.
      NIXOS_INSTALL_BOOTLOADER=1 ${config.system.build.installBootLoader} "$(readlink -f /run/current-system)"
      test ! -e /boot/loader/entries/nixos-bootstrap.conf
      # Only mark success after BOTH registration and bootloader installation.
      rm /nix-path-registration
    '';
  };
}
