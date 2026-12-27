{ nixpkgs, buildPkgs, guest, guestSystem, imageDiskSizeGiB }:

let
  inherit (buildPkgs) lib;
  toplevel = guest.system.build.toplevel;
  closure = buildPkgs.closureInfo { rootPaths = [ toplevel ]; };
  # UEFI fallback names belong to the guest, not the native Repart builder.
  efiSuffix =
    if guestSystem == "x86_64-linux" then "x64"
    else if guestSystem == "aarch64-linux" then "aa64"
    else throw "Unsupported Repart guest system: ${guestSystem}";
  imageName = if guestSystem == "aarch64-linux" then "bunny-arm" else "bunny-amd64";
  efi = "${guest.systemd.package}/lib/systemd/boot/efi/systemd-boot${efiSuffix}.efi";
  kernel = "${guest.boot.kernelPackages.kernel}/${guest.system.boot.loader.kernelFile}";
  initrd = "${guest.system.build.initialRamdisk}/${guest.system.boot.loader.initrdFile}";

  # Only the first boot uses this entry. The normal NixOS systemd-boot builder
  # installs the registered generation and removes these temporary files.
  bootEntry = buildPkgs.writeText "${imageName}-bootstrap.conf" ''
    title NixOS (initial boot)
    linux /EFI/nixos/bootstrap-linux.efi
    initrd /EFI/nixos/bootstrap-initrd.efi
    options init=${toplevel}/init ${lib.concatStringsSep " " guest.boot.kernelParams}
  '';

  # Evaluate just the native image builder, not another installed NixOS system.
  # The guest closure and EFI binaries can be AMD64 or ARM64; repart, mkfs
  # and qemu-img run natively on the existing x86_64 build host.
  # Explicit generic Linux/ESP partition types are architecture-independent.
  imageConfig = (nixpkgs.lib.nixosSystem {
    system = buildPkgs.stdenv.hostPlatform.system;
    modules = [
      "${nixpkgs}/nixos/modules/image/repart.nix"
      {
        image.repart = {
          enable = true;
          name = imageName;
          version = null;
          imageSize = "${toString imageDiskSizeGiB}G";
          compression.enable = false;
          partitions = {
            "10-esp" = {
              repartConfig = {
                Type = "esp";
                Format = "vfat";
                Label = "ESP";
                SizeMinBytes = "512M";
                SizeMaxBytes = "512M";
              };
              contents = {
                "/EFI/BOOT/BOOT${lib.toUpper efiSuffix}.EFI".source = efi;
                "/loader/loader.conf".source = buildPkgs.writeText "bunny-loader.conf" ''
                  default nixos-bootstrap.conf
                  timeout ${if guest.boot.loader.timeout == null then "menu-force" else toString guest.boot.loader.timeout}
                '';
                "/loader/entries/nixos-bootstrap.conf".source = bootEntry;
                "/EFI/nixos/bootstrap-linux.efi".source = kernel;
                "/EFI/nixos/bootstrap-initrd.efi".source = initrd;
              };
            };
            "20-root" = {
              repartConfig = {
                Type = "linux-generic";
                Format = "ext4";
                Label = "nixos";
                MakeDirectories = [ "/boot" ];
              };
              storePaths = [ toplevel ];
              # TODO(repart): remove the manual manifest/registration once
              # nixpkgs #508743 is fixed and verified on a real Bunny image.
              contents."/nix-path-registration".source = "${closure}/registration";
            };
          };
        };
      }
    ];
  }).config;
in
# This deliberately supports Bunny's existing simple EFI-stub boot only, not
# physical ARM boards with an additional device tree or external initrd secrets.
assert lib.assertMsg (guest.boot.initrd.secrets == { }
  && !guest.boot.loader.systemd-boot.installDeviceTree
  && (guest.boot.bootspec.extensions."org.nixos.extra-initrd.v1".paths or [ ]) == [ ])
  "Bunny's initial boot entry does not support extra initrds, initrd secrets or a device tree";
# Convert in the native builder's postInstall hook: do not retain a second,
# potentially very large RAW result in the Nix store. Keep the existing public
# QCOW2 output contract (one .qcow2 file in the output directory).
imageConfig.system.build.image.overrideAttrs (old: {
  nativeBuildInputs = old.nativeBuildInputs ++ [ buildPkgs.qemu ];
  postInstall = (old.postInstall or "") + ''
    qemu-img convert -f raw -O qcow2 -S 4096 \
      "$out/${imageConfig.image.fileName}" "$out/${imageName}.qcow2"
    qemu-img check "$out/${imageName}.qcow2"
    rm "$out/${imageConfig.image.fileName}"
  '';
})
