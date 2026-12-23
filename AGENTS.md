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
  vollständig schließen, `mct-patch-avr` bzw. `mct-patch-serial-monitor`
  ausführen und wieder starten. Die Golden-Checkliste muss Upload, IntelliSense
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
