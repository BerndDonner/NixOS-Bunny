{
  description = "NixOS-Bunny management tools";

  inputs = {
    nixos-config.url = "github:BerndDonner/NixOS-Config";
    nixpkgs.follows = "nixos-config/nixpkgs";
  };

  outputs = { self, nixpkgs, nixos-config, ... }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs {
        inherit system;
      };

      pythonDev = nixos-config.lib.mkPythonDevShell;
    in
    {
      apps.${system}.smoke-test = nixos-config.lib.mkSmokeTest {
        inherit pkgs;
        command = [ "bash" "-ec" ''
          python3 mct-vm.py check-config
          qemu-img --version
        '' ];
      };

      devShells.${system}.default = pythonDev {
        inherit pkgs;
        inputs = { inherit nixos-config; };
        flakeLockPath = ./flake.lock;
        symbol = "🐍";
        pythonVersion = pkgs.python3;
        secretSets = [ "forgejo" ];

        # qemu/qemu-img intentionally come from the host so the management
        # shell does not shadow a deliberately selected host QEMU version.
        extraPackages = with pkgs; [
          curl
          git
          openssh
          zstd
          sops
          util-linux # mountpoint (rollout SSD preflight)
        ];

        message = "🐍 NixOS-Bunny management shell ready";
      };
    };
}
