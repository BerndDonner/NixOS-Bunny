{
  description = "Microcontrollertechnik - NixOS 26.05 VM image config";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

    home-manager.url = "github:nix-community/home-manager/release-26.05";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";

    disko.url = "github:nix-community/disko/latest";
    disko.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, home-manager, disko }:
    let
      x86System = "x86_64-linux";
      armSystem = "aarch64-linux";
      lib = nixpkgs.lib;

      toolConfig = builtins.fromTOML (builtins.readFile ./scripts/config/config.toml);
      imageDiskSizeGiB = toolConfig.images.disk_size_gib;
      forgejoHost = toolConfig.forgejo.host;
      nixosBunnyBootstrapRepo = toolConfig.provisioning.nixos_bunny_bootstrap_repo;
      targetArch = toolConfig.workflow.arch;
      targetSystem =
        if targetArch == "amd64" then x86System
        else if targetArch == "arm64" then armSystem
        else throw "Unsupported [workflow].arch in scripts/config/config.toml: ${targetArch}";

      # Host names are pure functions of the configured prefix and two-digit
      # ID. No student identity is part of the flake or Nix store.
      hostNames = mode: builtins.genList (n:
        toolConfig.${mode}.host_prefix + (if n < 10 then "0" else "") + toString n
      ) 100;

      mkHost = { host, lockdown ? false }: nixpkgs.lib.nixosSystem {
          system = targetSystem;
          specialArgs = {
            inherit lockdown forgejoHost nixosBunnyBootstrapRepo;
          } // lib.optionalAttrs (targetSystem == armSystem) {
            # Disko builds the ARM image from the current x86_64 build host and
            # uses binfmt for target-side aarch64 install steps.
            armImageBuilderPkgs = nixpkgs.legacyPackages.${x86System};
            inherit imageDiskSizeGiB;
          };
          modules = [
            home-manager.nixosModules.home-manager
            ./modules/mct-vm.nix
          ]
          ++ lib.optionals (targetSystem == armSystem) [
            disko.nixosModules.disko
            ./modules/arm-image.nix
          ]
          ++ lib.optionals lockdown [
            ./profiles/lockdown.nix
          ]
          ++ [
            ({ ... }: { networking.hostName = host; })
          ];
        };

      classroomConfs = builtins.listToAttrs (map (host: {
        name = host;
        value = mkHost { inherit host; };
      }) (hostNames "classroom"));

      lockdownConfs = builtins.listToAttrs (lib.concatMap (host: [
        { name = host; value = mkHost { inherit host; lockdown = true; }; }
        { name = host + "-prepare"; value = mkHost { inherit host; }; }
      ]) (hostNames "lockdown"));

      nixosConfs = { golden = mkHost { host = "golden"; }; }
        // classroomConfs // lockdownConfs;

      imageFor = host:
        if targetArch == "amd64" then
          nixosConfs.${host}.config.system.build.images."qemu-efi"
        else
          nixosConfs.${host}.config.system.build.diskoImages;

      packageHosts = builtins.attrNames nixosConfs;

      targetPackages =
        let
          perHost = builtins.listToAttrs (map (host: {
            name = "${host}-qcow2";
            value = imageFor host;
          }) packageHosts);
        in
          perHost
          // {
            # Golden image shortcut. QCOW2 is the canonical build artifact;
            # deployment formats such as VMDK are exported only after build-vms.
            qcow2 = imageFor "golden";
            default = imageFor "golden";
          };
    in {
      # Evaluate actual image derivations, not every generated host or VM image.
      apps = lib.genAttrs [ x86System armSystem ] (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          smokeHosts = [ "golden" (builtins.head (hostNames "classroom")) (builtins.head (hostNames "lockdown")) ];
          runner = pkgs.writeShellScript "bunny-smoke-test" ''
            set -euo pipefail
            for host in ${lib.escapeShellArgs smokeHosts}; do
              echo "Evaluating image for $host (${targetSystem})"
              nix eval --no-update-lock-file --raw ".#packages.${targetSystem}.$host-qcow2.drvPath"
              printf '\n'
            done
            echo "Smoke test passed (image derivations only)."
          '';
        in
        {
          smoke-test = {
            type = "app";
            program = "${runner}";
          };
        });

      nixosConfigurations = nixosConfs;
      packages.${targetSystem} = targetPackages;
    };
}
