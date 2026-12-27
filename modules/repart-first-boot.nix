{ config, lib, pkgs, ... }:

{
  # Repart images initially contain the complete store closure but not its
  # database. Follow the registration sequence of nixpkgs' sd-image.nix;
  # see https://github.com/NixOS/nixpkgs/issues/508743.
  # Already installed Disko/qemu-efi/Repart images without a manifest skip it.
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
    path = [ pkgs.gawk ];
    script = ''
      set -eu
      ${lib.getExe' config.nix.package.out "nix-store"} --load-db < /nix-path-registration
      touch /etc/NIXOS
      system=$(readlink -f /run/current-system)
      test -x "$system/init"
      # A retry after creating the profile need not create another generation.
      if ! test -L /nix/var/nix/profiles/system || ! test "$(readlink -f /nix/var/nix/profiles/system)" = "$system"; then
        ${lib.getExe' config.nix.package.out "nix-env"} -p /nix/var/nix/profiles/system --set "$system"
      fi

      # Install the normal, mutable systemd-boot layout using the actual guest
      # generation. It cleans nixos-bootstrap.conf and its temporary payloads.
      # No UKI or permanent fallback to the initial generation is left behind.
      NIXOS_INSTALL_BOOTLOADER=1 ${config.system.build.installBootLoader} "$system"
      source ${./scripts/mct-verify-boot-entry.sh}
      verify_single_boot_entry /boot "$system"
      # Only mark success after BOTH registration and bootloader installation.
      rm /nix-path-registration
    '';
  };
}
