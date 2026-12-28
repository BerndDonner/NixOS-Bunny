Lesende Zugriffe sind ohne Freigabe erlaubt. Bevor du Dateien erstellst, bearbeitest oder löschst oder auf andere Weise den Projektzustand veränderst, einigen wir uns auf den konkreten Arbeitsauftrag. Beginne erst nach meinem ausdrücklichen Go. Das Go gilt nur für den vereinbarten Auftrag. Wenn sich der Umfang ändert, stimmen wir ihn erneut ab und du wartest auf ein neues Go.

## Arbeitsumgebung auf `kitty`

`kitty` läuft auf NixOS. Wenn ein benötigtes Werkzeug fehlt, stimme den Einsatz zuerst mit mir ab. Danach kannst du es mit `nix shell nixpkgs#PAKET` in einer temporären Shell bereitstellen.

Bei Fragen zur Systemkonfiguration von `kitty` kannst du die vollständige NixOS-Konfiguration unter `/home/bernd/GitHub/NixOS-Config` nachlesen.

## Native VS Code in den VMs

- Bunny und Sharky verwenden auf AMD64 und ARM64 dieselbe native
  VS-Code-Konfiguration (`modules/native-arduino-vscode.nix`). Die Flakes
  der Kurs-Repositories sind nur für private DevShells und werden in den VMs
  nicht ausgewertet; niemals das private NixOS-Config-Repo als Input hinzufügen.
- Die Patcher nutzen ausschließlich die eigenen Bunny-nixpkgs-Pins. Die
  Extension bleibt vom Benutzer verwaltet; kein globales LD_LIBRARY_PATH.
  Nach der ersten Board-/Extension-Installation oder einem Update VS Code
  vollständig schließen und wieder starten. Beide Patcher werden beim
  Start über KDE oder `code` automatisch ausgeführt; Diagnostik steht in
  `~/.local/state/mct/vscode-patches.log` (bzw. XDG_STATE_HOME).
  Manuell sind `mct-patch-avr` und `mct-patch-serial-monitor` verfügbar. Die Golden-Checkliste muss Upload, IntelliSense
  und Serial Monitor praktisch prüfen.
- ARM64 ist ein bewusst ungetesteter Most-likely-Codepfad. Arduino liefert
  AVR-GCC für AArch64, der Loader ist `ld-linux-aarch64.so.1`; Maker Workshop
  hat ab 1.1.6 eine ARM64-CLI und ab 1.1.11 den ARM64-Serial-Monitor-Fix.
  Die tatsächliche VSIX-Auslieferung, C++-Extension, USB, Compile/Upload und
  Serial Monitor müssen in einer ARM64-Golden-VM noch validiert werden.
  Nicht ohne erfolgreichen manuellen Test als verifiziert bezeichnen.
- Die Golden-VM und die Prüfungs-VM werden weiterhin getrennt vorbereitet;
  Firewall, Benutzerrechte und Rollout-Verfahren werden durch diesen Wechsel
  nicht verändert. Vor Prüfungseinsatz die jeweilige Golden-Checkliste testen.

## Gemeinsamer Image-Builder (Repart)

- AMD64 und ARM64 verwenden `modules/repart-image.nix`, den nativen
  x86_64-Repart-Builder derselben Bunny-nixpkgs-Revision. Die Guest-System-
  Closure, Kernel/Initrd und EFI-Binaries folgen der Zielarchitektur.
  Kein Disko, qemu-efi/cptofs, keine Installer-VM, kein Cross-Compile des
  Desktop-Systems, keine Änderungen an NixOS-Config. ARM64-Closure-Builds
  können weiterhin binfmt benötigen.
- GPT/ESP/ext4 mit den Labels ESP/nixos und konfigurierter Disk-Größe werden
  direkt erzeugt; RAW im gleichen Build zu QCOW2 konvertieren. Kapazität
  prüfen, nicht nachträglich vergrößern. Beide Image-Package-Sets sind
  unabhängig von workflow.arch verfügbar. Rebuild-Selektoren enthalten die Architektur explizit; unqualifizierte
  Selektoren brechen mit Hinweis ab.
- `modules/repart-first-boot.nix` gilt für beide Architekturen und hängt
  am Manifest: Nix-Store registrieren, Systemprofil erzeugen bzw. korrektes
  Profil bei Wiederholung behalten, regulären systemd-boot installieren.
  Gemeinsamer Boot-Eintrag-Check (auch Sharky/Golden) prüft genau einen Eintrag
  mit eindeutigem init= zum aktuellen System, ohne Bootstrap oder UKI.
  Erst dann Manifest löschen; spätere Boots ohne Manifest
  überspringen den Service. Nach Fix von nixpkgs #508743 nur die wirklich
  ersetzten Initialisierungsschritte entfernen.
- Historischer Teststand vom 27.12.2026 (nixpkgs a70507a, systemd 262.2):
  vorheriger ARM-only-Repart-Pfad unter QEMU auf kitty gebaut und gebootet,
  First Boot/HM, Rebuild, Generation 2, ESP-Zugriffsrechte, Bereinigung,
  GC/Closure und Neustart erfolgreich; AMD64 (qemu-efi) nur evaluiert.
  Der Bootctl-Hinweis zur Versionszeichenkette war nicht fatal.
- Gemeinsamer Builder: Am 27.12.2026 alle sechs Image-Ableitungen erfolgreich
  evaluiert. Mit Code-Stand `e0b4737` liefen beide vollständigen
  `./scripts/mct-vm.py vm-smoke-test`-Tests auf kitty erfolgreich
  (AMD64 3:18 min inkl. Git-Pull, ARM64 unter QEMU-Emulation 10:19 min).
  Beide QCOW2-Images haben 64 GiB logische Kapazität; vier Boot-Zyklen
  einschließlich First Boot, Home Manager, normalem Neustart ohne erneute
  Initialisierung, Rebuild Golden -> bunny00, Generationsbereinigung, GC,
  Closure-Prüfung und Kaltstart mit Generation 2 erfolgreich. Keine
  fehlgeschlagenen systemd-Units. `bootctl` akzeptiert die Versionszeichenkette
  trotz Warnung. Keine erneuten Tests nur wegen Dokumentationsänderungen.
  Bei relevanten Änderungen beide Architekturen evaluieren und den
  automatischen Lifecycle-Test nutzen: temporäres QCOW2-Overlay, eigene
  EFI-Variablen-Datei, via `nix flake archive` materialisierte identische
  Flake-Quellen. Keine unnötigen Einzeltests unter ARM64-Emulation.
- Offen bleiben der reguläre Golden-Provisionierungsworkflow sowie jeweils
  eine fertige Bunny- und Sharky-Pilot-VM, insbesondere die Lockdown-Prüfungen,
  und native ARM64-Hardware/USB-Tests. Neue Image-Linie verwenden und
  vorhandene Golden-Images behalten. Sharkys Abschlussprüfung darf sich
  nicht auf `nixos-generation-*` verlassen (26.11 verwendet Hash-Namen).
  Keine GUI/USB- oder Lockdown-Freigabe allein aufgrund des Lifecycle-Tests.

## Keine Migration alter Rollouts

- Neue Rollouts verwenden ausschließlich die aktuellen Image- und
  Staging-Formate. Keine Legacy-Parser, Fallbacks oder Migrationswerkzeuge
  dafür pflegen. Alte Rollouts bleiben in getrennten Verzeichnissen auf
  der Rollout-SSD; für ihre einmalige Löschung die dort abgelegten Skripte
  verwenden. Unbekannte Dateien beim Staging ablehnen, nicht löschen.
- Wiederaufnahme, First-Boot-Initialisierung, aktuelle Cleanup-Funktionen
  und Schutzprüfungen sind keine Legacy-Unterstützung.

## Gemeinsame Validierungen

- Dateipaare (QCOW2/UEFI, Export/Checksum) über `artifacts.pair_state`
  prüfen. Fertige VM-Paare bei inkonsistentem Zustand ablehnen; nur
  unvollständige reguläre Exportdateien dürfen neu erzeugt werden.
  Symlinks und Verzeichnisse sind keine gültigen Image-Artefakte.
- SHA256-Syntax, Git-Repository-Wurzel und Boot-Eintrag gemeinsam prüfen;
  fachliche Grenzen wie Bootstrap-HEAD, Mirror-Branch, Windows-ACLs und
  Lockdown-/Classroom-Anforderungen getrennt behandeln. Beim Staging
  Ziel-Checksum gegen den bereits geprüften Quellstand vergleichen.
- Bereits validierte CSV-Dokumente innerhalb desselben Befehls wiederverwenden.
  Keine befehlsübergreifenden Caches oder zusätzliche Validierungs-Frameworks.
  `RunConfig` definiert die Defaults für Parsing und Statusausgabe.

## Repository-Inventar und VM-Auswahl

- `scripts/config/golden.toml`, `vms.toml` und `rollout.toml` sind die
  stufenbezogenen, versionierten Konfigurationen:
  `[repositories.<name>]` enthält den lokalen Pfad und optional die
  Guest-Konfiguration; `[deployment.golden|classroom|lockdown]` wählt
  `shared` und die exakten CSV-Klassen. Keine Repositories in `repos/`
  suchen, keine Symlinks/Submodule und keine dauerhafte Migration einbauen.
- Repositories auf kitty/tracy sind eigenständige Geschwister von NixOS-Bunny.
  MCT-Lernpfad wird nur im GitHub-Checkout bearbeitet; Forgejo erstellt den
  Mirror serverseitig. Der VM-Origin stammt ausschließlich aus der
  Guest-Konfiguration. Der Mirror-Commit muss vor dem VM-Bau mit dem
  ausgewählten lokalen Branch übereinstimmen.
- Die Klassenzuordnung bleibt unabhängig von der Prüfung: ein identisches
  Prüfungsrepo kann in beiden Klassen verwendet werden (15.01.2027:
  SA1_E3A-SA1N_I3A). Keine Umstellung des bestehenden Unterrichts-Git-Workflows.
  `forgejo-exam.py` nutzt alle aktiven Prüfungsteilnehmer, nicht die
  temporären Build-Selektoren. Keine Studentendaten in Beispielen.
- Git-Ref und gleichnamiger Dateipfad können kollidieren: bei einem Reset
  den vollqualifizierten Branch-Ref verwenden, Regression mit echtem
  gleichnamigem Schülerverzeichnis erhalten.
- Alle VM-Systeme nutzen 26.11. `system.stateVersion` und
  `home.stateVersion` bleiben beabsichtigt bei 26.05. Die privaten Kurs-Flakes
  und die separate Verwaltungsshell nicht mit der VM-Flake verwechseln.
  Vor Freigabe auf beiden Architekturen die Image-Ableitungen evaluieren,
  AMD64 real bauen und booten; bei ARM64 ausdrücklich zwischen
  QEMU-Emulation und Tests auf nativer Hardware unterscheiden.
- Nach Änderungen an Repo-Auswahl, Provisionierung oder VM-Konfiguration
  README, TODO, Golden-Checkliste und die betroffenen Tests mitpflegen.


## Stabilisierung vor dem Halbjahreseinsatz

- Automatische Golden-Vorbereitung unter `.preparing`; erst nach sauberem
  Shutdown manuell bearbeitbares `.building`-Paar. `manual-golden` startet
  oder nutzt die vorbereitete Sitzung, ohne doppelte VM. Kein Checklist-State.
- Linux-Host-Lock und SSH Keepalive schützen den gemeinsamen Provisioning-Port.
- VM-Builds verifizieren die Golden-Generation, Nix drvPath/outPath, Git-
  Bundle-Refs und Schüleridentität; Änderungen erfordern expliziten Reset.
  Abschluss erst mit atomarem Provenienzrecord, keine Migration alter Images.
  PC-Sitzplatzänderungen sind kein VM-Build-Input.
- Windows-Staging trägt die eingefrorene Identität, die Image-SHA und den
  geplanten Ziel-PC; Zielversuche vor Remote-Aktion protokollieren. Kein
  automatisches Ersetzen vorhandener Sharky-Disks. Cleanup aller ursprünglichen
  und versuchten Ziele, nicht der Pilot-Auswahl; fremde Marker ablehnen.
- Nix-Evaluation und AMD64-Lifecycle sind für die finale Patchserie bestanden
  (siehe unten). Regulärer Golden-/VM-Pilot und Windows-ACL-/Cleanup-Abnahme
  bleiben offen. Tests bündeln.


## Final stage boundaries and publication

- Golden, VM preparation/export, staging and the staged SSD have separate
  typed config readers. Only check-config / repository administration reads
  multiple stage inventories deliberately. The host paths/SSH key are runtime
  locators, not baked guest properties. Golden-only Nix image build uses
  `goldenImages.<system>`; the existing flake package selectors remain valid.
- VM build uses the baked Golden bootstrap source and trim decision, Nix
  drv/out identities, course bundle refs, and Git blob IDs of host provisioning
  files. Keep the clean/published source requirement. Do not invalidate images
  for docs-only commits or Windows PC mapping changes.
- Export publishes a completed per-mode `.rollout.json` manifest per lineage;
  staging selects it via rollout.toml, checks the baked assignment identity
  and current PC mapping, not live upstream TOMLs or run filters. Every source
  checksum at most once per command; each destination checked separately.
  `check-config` previews the same baked export selection without hashing images;
  it never falls back to the current VM configuration. Missing exports/mounts
  are reported; unexported rollout selections are invalid. Staging requires the
  configured Linux SSD mount point and a dedicated directory below it, verifies
  the mount again before checking free space, and fails closed if absent.
  Only the final atomic SSD rollout-state.json marks successful staging.
- Exam marker (SHA/SID, verified or emergency-unverified) flushed under
  protected ACL before moving the disk; cleanup accepts administrator-only
  partial publication with matching exam marker, never classroom markers,
  requires explicit confirmation and refuses unknown/uncertain state.
- No migration for previous receipts or rollout formats. Test using a new
  export selection and dedicated SSD directory.
- Teststand 28.12.2026, Code-Stand `70d28de`: 114 lokale Python-Tests und
  Bash-Syntaxprüfungen erfolgreich. Auf kitty alle sechs Image-Derivationen
  erfolgreich evaluiert, unverändert gegenüber dem bisherigen Stand.
  AMD64-Lifecycle inklusive neuem Golden-only-Selektor, vier Bootvorgängen,
  Golden -> Bunny, Rebuild, Home Manager, Generationsbereinigung, GC und
  Kaltstart erfolgreich (122,488 s für den kombinierten Testlauf).
  Bootctl akzeptierte die Versionszeichenkette trotz Warnung; keine
  fehlgeschlagenen Units. ARM64 auf diesem Stand evaluiert, nicht erneut
  gebootet. Keine Wiederholung isolierter VM-Tests ohne relevante Änderung.
- Feature-Freeze: keine weiteren geplanten Architektur- oder Featureänderungen
  vor dem regulären Halbjahreseinsatz. Notwendige Fehlerkorrekturen nach
  Abnahme bleiben möglich. Regulärer Golden/VM/Export/SSD-Workflow sowie
  Windows PowerShell/NTFS/VMware, insbesondere Sharky-Löschung und
  unterbrochene Publikation, müssen praktisch abgenommen werden.
  Linux-Mocks ersetzen diese Abnahme nicht. Native ARM64-Hardware/USB
  weiterhin ungetestet. Tests bündeln.
