{
  config,
  pkgs,
  lib,
  nixosBunnyBootstrapRepo,
  ...
}:

let
  username = "student";
  isX86 = pkgs.stdenv.hostPlatform.isx86;
in
{
  imports = [ ./native-arduino-vscode.nix ];

  nixpkgs.config.allowUnfree = true;

  # Flakes-only setup (keine Channels)

  # Bootstrap the public NixOS-Bunny repository on first boot.  The golden
  # image is booted once with normal Internet access; afterwards the clone is
  # part of the golden image and therefore inherited by every student VM.
  #
  # The service deliberately does not pull/update an existing clone.  A
  # golden image must be a reviewed snapshot, not something that changes on
  # every boot.
  systemd.services.mct-bootstrap-nixos-bunny = {
    description = "Bootstrap NixOS-Bunny configuration repository";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];

    path = with pkgs; [
      gitFull
      coreutils
    ];

    serviceConfig = {
      Type = "oneshot";
    };

    script = ''
      set -eu

      home="/home/${username}"
      target="$home/NixOS-Bunny"
      tmp="$home/.NixOS-Bunny.clone"
      repo=${lib.escapeShellArg nixosBunnyBootstrapRepo}

      mkdir -p "$home"

      if [ ! -d "$target/.git" ]; then
        echo "Cloning $repo -> $target"

        # network-online.target can be reached before QEMU NAT/DNS/HTTPS is
        # actually usable. Retry the clone for up to one minute instead of
        # permanently failing the first-boot bootstrap because of that race.
        cloned=0
        for attempt in $(seq 1 30); do
          rm -rf "$tmp"
          echo "Clone attempt $attempt/30"

          if git clone "$repo" "$tmp"; then
            cloned=1
            break
          fi

          echo "GitHub not reachable yet; retrying in 2 seconds..."
          sleep 2
        done

        if [ "$cloned" -ne 1 ]; then
          echo "ERROR: could not clone $repo after 30 attempts" >&2
          rm -rf "$tmp"
          exit 1
        fi

        rm -rf "$target"
        mv "$tmp" "$target"
        chown -R ${username}:users "$target"
      fi

      # Make plain `sudo nixos-rebuild switch` use the checked-out flake and
      # select nixosConfigurations.<current-hostname>.
      rm -rf /etc/nixos
      ln -s "$target" /etc/nixos
    '';
  };

  nix = {
    settings.experimental-features = [
      "nix-command"
      "flakes"
    ];
    nixPath = lib.mkForce [ ];
  };

  # Home Manager (flake-based) for the default user
  home-manager = {
    useGlobalPkgs = true;
    useUserPackages = true;
    users.${username} = import ./home/student.nix;
  };
  time.timeZone = "Europe/Berlin";

  # Keep the amd64 qemu-efi builder at its compact automatic size. Building the
  # final 64 GiB filesystem through cptofs can stall in the image builder.
  # build-golden enlarges the finished sparse QCOW2 to [images].disk_size_gib
  # before the first boot, where NixOS grows the root partition/filesystem.
  image.modules.qemu-efi = {
    virtualisation.diskSize = "auto";
  };

  # VM guest integration
  virtualisation.vmware.guest.enable = true;
  virtualisation.hypervGuest.enable = true;

  # Hyper-V USB/IP guest support.
  # The Windows host side is provided by usbipd-win.  The guest-side usbip
  # command is installed below.  Load the virtual USB/IP host controller only
  # when systemd detects that Bunny is actually running under Hyper-V.
  systemd.services.mct-hyperv-usbip-vhci = {
    description = "Load USB/IP virtual host controller on Hyper-V";
    wantedBy = [ "multi-user.target" ];

    unitConfig.ConditionVirtualization = "microsoft";

    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pkgs.kmod}/bin/modprobe vhci_hcd";
      RemainAfterExit = true;
    };
  };

  # --- Boot + filesystems (required for nixos-rebuild switch on a running VM)

  boot.loader.systemd-boot.enable = true;

  # In VMs i.d.R. kein echtes EFI-NVRAM persistent → nicht versuchen, Variablen zu schreiben
  boot.loader.efi.canTouchEfiVariables = false;
  boot.loader.efi.efiSysMountPoint = "/boot";

  fileSystems."/" = {
    device = "/dev/disk/by-label/nixos";
    fsType = "ext4";
  };

  fileSystems."/boot" = {
    device = "/dev/disk/by-label/ESP";
    fsType = "vfat";
    options = [ "umask=0077" ];
  };

  # --- Initrd: storage/network drivers for portable VM images (QEMU + VMware + Hyper-V)
  # Some image builders don't auto-include the right modules. Ensure root disk appears early.
  boot.initrd.availableKernelModules = lib.mkBefore (
    [
      # QEMU virtio
      "virtio"
      "virtio_pci"
      "virtio_ring"
      "virtio_blk"
      "virtio_scsi"
      # SATA/AHCI fallback
      "ahci"
      # Generic SCSI / disk
      "sd_mod"
      "sr_mod"
      "scsi_mod"
      # NVMe (used by VMware Fusion on Apple Silicon as well)
      "nvme"
    ]
    ++ lib.optionals isX86 [
      # Legacy x86 ATA + VMware paravirtual SCSI
      "ata_piix"
      "vmw_pvscsi"
    ]
  );

  # Load the important ones early (keeps /dev/disk/by-label/* working reliably)
  boot.initrd.kernelModules = lib.mkBefore (
    [
      "virtio_pci"
      "virtio_blk"
      "virtio_scsi"
      "ahci"
    ]
    ++ lib.optionals isX86 [
      "ata_piix"
      "vmw_pvscsi"
    ]
  );

  # --- Desktop: KDE Plasma (Wayland default; X11 selectable)
  services.xserver.enable = true;
  # @chatGPT remind Bernd to test if this is really necessary
  services.xserver.videoDrivers = lib.optionals isX86 [ "vmware" ] ++ [
    "modesetting"
    "fbdev"
  ];

  services.xserver.xkb = {
    layout = "de";
    variant = "nodeadkeys";
  };

  services.displayManager.sddm.enable = true;
  services.displayManager.sddm.wayland.enable = true;
  services.displayManager.defaultSession = "plasma";

  services.desktopManager.plasma6.enable = true;

  # KWallet (Plasma 6) via PAM, so the wallet unlocks on login
  security.pam.services.sddm.kwallet.enable = true;

  # A password-based login lets PAM unlock KWallet.
  services.displayManager.autoLogin.enable = false;

  # --- Provisioning SSH
  # Socket activation keeps the sshd process stopped until an SSH connection
  # arrives. Only the student account may log in, exclusively with Bernd's
  # MCT VM setup key. Password and root login are disabled.
  services.openssh = {
    enable = true;
    startWhenNeeded = true;
    openFirewall = true;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitRootLogin = "no";
      AllowUsers = [ username ];
    };
  };

  # --- User
  users.users.${username} = {
    isNormalUser = true;
    createHome = true;
    extraGroups = [
      "wheel"
      "dialout"
    ];
    # Initial login only; the user may change the password with passwd.
    initialPassword = "mct";
    shell = pkgs.bashInteractive;
    # The public half is versioned with the VM definition. The private half
    # exists only on the preparation host and is selected in scripts/config/config.toml.
    openssh.authorizedKeys.keyFiles = [
      ../assets/ssh/mct-vm-setup.pub
    ];
  };
  security.sudo.wheelNeedsPassword = false;

  # Nerd Fonts for Konsole/VS Code/Terminals (and icons in prompts)
  fonts = {
    packages = with pkgs; [
      nerd-fonts.jetbrains-mono
      nerd-fonts.fira-code
      nerd-fonts.ubuntu-mono
    ];

    fontconfig.defaultFonts = {
      monospace = [
        "JetBrainsMono Nerd Font"
        "FiraCode Nerd Font"
        "UbuntuMono Nerd Font"
      ];
      sansSerif = [ "Noto Sans" ];
      serif = [ "Noto Serif" ];
    };
  };

  # Provide the installer script and a one-shot user service (disabled by default).
  environment.systemPackages = (
    with pkgs;
    [
      chromium

      # KDE apps
      kdePackages.konsole
      kdePackages.kate
      kdePackages.kcalc
      kdePackages.kwallet-pam

      # Must-have tooling
      gitFull

      # Editor
      micro

      # CLI basics you asked for
      curl
      wget
      jq
      unzip
      zip
      tree
      ripgrep
      wl-clipboard
      magic-wormhole

      # USB/IP client tools for Hyper-V USB passthrough.  Harmless on QEMU and
      # VMware; vhci_hcd is loaded only by the Hyper-V-conditioned systemd unit.
      config.boot.kernelPackages.usbip

    ]
  );

  # Bash: ls colors + LS_COLORS via dircolors
  programs.bash = {
    completion.enable = true;
    interactiveShellInit = ''
      if command -v dircolors >/dev/null 2>&1; then
        eval "$(dircolors -b)"
      fi
      alias ls='ls --color=auto'
      alias ll='ls --color=auto -lah'
    '';
  };

  # Locale defaults (Germany)
  i18n.defaultLocale = "de_DE.UTF-8";
  console.useXkbConfig = true;

  # Sensible base
  system.stateVersion = "26.05";
}
