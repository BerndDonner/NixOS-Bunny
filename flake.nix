{
  description = "Microcontrollertechnik - NixOS 26.11 VM image config";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-26.11";

    home-manager.url = "github:nix-community/home-manager/release-26.11";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, home-manager }:
    let
      x86System = "x86_64-linux";
      armSystem = "aarch64-linux";
      systems = [ x86System armSystem ];
      lib = nixpkgs.lib;

      goldenConfig = builtins.fromTOML (builtins.readFile ./scripts/config/golden.toml);
      vmConfig = builtins.fromTOML (builtins.readFile ./scripts/config/vms.toml);
      imageDiskSizeGiB = goldenConfig.images.disk_size_gib;
      forgejoHost = vmConfig.forgejo.host;
      nixosBunnyBootstrapRepo = goldenConfig.provisioning.nixos_bunny_bootstrap_repo;

      # Host names are pure functions of the configured prefix and two-digit
      # ID. No student identity is part of the flake or Nix store.
      hostNames = mode: builtins.genList (n:
        vmConfig.${mode}.host_prefix + (if n < 10 then "0" else "") + toString n
      ) 100;

      mkHost = system: { host, lockdown ? false }: nixpkgs.lib.nixosSystem {
        inherit system;
        specialArgs = {
          inherit lockdown forgejoHost nixosBunnyBootstrapRepo;
        };
        modules = [
          home-manager.nixosModules.home-manager
          ./modules/mct-vm.nix
          ./modules/repart-first-boot.nix
        ]
        ++ lib.optionals lockdown [
          ./profiles/lockdown.nix
        ]
        ++ [
          ({ ... }: { networking.hostName = host; })
        ];
      };

      goldenFor = system: mkHost system { host = "golden"; };
      goldenImageFor = system: import ./modules/repart-image.nix {
        inherit nixpkgs imageDiskSizeGiB;
        guestSystem = system;
        buildPkgs = nixpkgs.legacyPackages.${x86System};
        guest = (goldenFor system).config;
      };

      configsFor = system:
        let
          mk = mkHost system;
          classroomConfs = builtins.listToAttrs (map (host: {
            name = host;
            value = mk { inherit host; };
          }) (hostNames "classroom"));
          lockdownConfs = builtins.listToAttrs (lib.concatMap (host: [
            { name = host; value = mk { inherit host; lockdown = true; }; }
            { name = host + "-prepare"; value = mk { inherit host; }; }
          ]) (hostNames "lockdown"));
        in
        { golden = goldenFor system; } // classroomConfs // lockdownConfs;

      configsBySystem = lib.genAttrs systems configsFor;

      # Both guests use the native image assembly toolchain on kitty/tracy.
      # The selected guest system controls the closure and the EFI binary.
      packagesFor = system:
        let
          confs = configsBySystem.${system};
          imageFor = host: import ./modules/repart-image.nix {
            inherit nixpkgs imageDiskSizeGiB;
            guestSystem = system;
            buildPkgs = nixpkgs.legacyPackages.${x86System};
            guest = confs.${host}.config;
          };
          perHost = builtins.listToAttrs (map (host: {
            name = "${host}-qcow2";
            value = imageFor host;
          }) (builtins.attrNames confs));
        in
        perHost // {
          qcow2 = goldenImageFor system;
          default = goldenImageFor system;
        };

      smokeHosts = [ "golden" (builtins.head (hostNames "classroom")) (builtins.head (hostNames "lockdown")) ];
      # Evaluate both sets of three derivations in one Nix invocation, without
      # building images, and verify that image assembly uses the native host.
      smokeApply = ''
        packages: builtins.concatMap (system:
          map (host:
            let image = builtins.getAttr (host + "-qcow2") (builtins.getAttr system packages);
            in if image.system != "${x86System}" then
              throw ("Expected native ${x86System} Repart image assembly, got " + image.system)
            else { inherit host system; inherit (image) drvPath; }
          ) (builtins.fromJSON ${builtins.toJSON (builtins.toJSON smokeHosts)})
        ) (builtins.fromJSON ${builtins.toJSON (builtins.toJSON systems)})
      '';
    in {
      apps = lib.genAttrs systems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          runner = pkgs.writeShellScript "bunny-smoke-test" ''
            set -euo pipefail
            nix eval --no-update-lock-file --json .#packages \
              --apply ${lib.escapeShellArg smokeApply} \
              | ${pkgs.jq}/bin/jq -r '.[] | "Evaluated image for \(.host) (\(.system))\n\(.drvPath)"'
            echo "Smoke test passed (all six image derivations, both architectures; no image builds)."
          '';
        in
        {
          smoke-test = {
            type = "app";
            program = "${runner}";
          };
        });

      # Never infer the guest architecture from a teacher's current selection.
      nixosConfigurations =
        lib.mapAttrs' (host: value: lib.nameValuePair (host + "-amd64") value) configsBySystem.${x86System}
        // lib.mapAttrs' (host: value: lib.nameValuePair (host + "-arm64") value) configsBySystem.${armSystem}
        // lib.mapAttrs (host: _: throw "Choose architecture explicitly: sudo nixos-rebuild switch --flake .#${host}-amd64 or .#${host}-arm64") configsBySystem.${x86System};
      goldenImages = lib.genAttrs systems goldenImageFor;
      packages = lib.genAttrs systems packagesFor;
    };
}
