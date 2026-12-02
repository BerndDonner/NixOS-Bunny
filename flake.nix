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

      username = "student";

      toolConfig = builtins.fromTOML (builtins.readFile ./scripts/config/config.toml);
      imageDiskSizeGiB = toolConfig.images.disk_size_gib;
      forgejoHost = toolConfig.forgejo.host;
      nixosBunnyBootstrapRepo = toolConfig.provisioning.nixos_bunny_bootstrap_repo;
      targetArch = toolConfig.workflow.arch;
      targetSystem =
        if targetArch == "amd64" then x86System
        else if targetArch == "arm64" then armSystem
        else throw "Unsupported [workflow].arch in scripts/config/config.toml: ${targetArch}";

      hostFiles = mode:
        let
          dir = ./hosts/generated + ("/" + mode);
          prefix = toolConfig.${mode}.host_prefix;
          names = if builtins.pathExists dir then builtins.attrNames (builtins.readDir dir) else [];
        in map (name: {
          host = lib.removeSuffix ".nix" name;
          file = dir + ("/" + name);
        }) (lib.filter
          (name: lib.hasPrefix prefix name && builtins.match "[a-z][a-z0-9-]*[0-9][0-9]\\.nix" name != null
            && builtins.stringLength (lib.removeSuffix ".nix" name) == builtins.stringLength prefix + 2)
          names);

      mkHost = { host, hostFile, lockdown ? false }:
        let h = import hostFile;
        in nixpkgs.lib.nixosSystem {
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
            # Host-specific settings (Nix-managed, reproducible)
            ({ ... }: {
              networking.hostName = host;

              home-manager.users.${username}.programs.git = {
                settings.user.name = h.gitName;
                settings.user.email = h.gitEmail;
                # forgejo is the technical course identity used by every MCT course repository:
                # mct.student == Forgejo login == student branch == student folder.
                # Old host files without forgejo stay buildable but fail closed
                # in the course hooks until generate-hosts is run.
                settings.mct.student = if h ? forgejo then h.forgejo else "UNCONFIGURED";
                settings.mct.course = if h ? course then h.course else "UNCONFIGURED";
              };
            })
          ];
        };

      classroomConfs = builtins.listToAttrs (map ({ host, file }: {
        name = host;
        value = mkHost { inherit host; hostFile = file; };
      }) (hostFiles "classroom"));

      lockdownConfs = builtins.listToAttrs (lib.concatMap ({ host, file }: [
        {
          name = host;
          value = mkHost { inherit host; hostFile = file; lockdown = true; };
        }
        {
          name = host + "-prepare";
          value = mkHost { inherit host; hostFile = file; };
        }
      ]) (hostFiles "lockdown"));

      nixosConfs = { golden = mkHost { host = "golden"; hostFile = ./hosts/golden.nix; }; }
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
      nixosConfigurations = nixosConfs;
      packages.${targetSystem} = targetPackages;
    };
}
