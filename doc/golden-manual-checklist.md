# Manuelle Golden-Image-Checkliste

Nach `build-golden` in der sichtbar laufenden Golden VM arbeiten.
`manual-golden` zeigt die Checkboxen und Überschriften in diesem Dokument an.

## Chromium

- [ ] Chromium starten und Startseite überprüfen.

## VS Code

- [ ] Arduino Maker Workshop installieren.
- [ ] Continue installieren.
- [ ] Open with System Editor installieren.
- [ ] ATmega328P-Datenblatt aus VS Code heraus in Okular öffnen.
- [ ] VS Code nach der Extension-Installation vollständig schließen und erneut über das KDE-Menü starten (beide native Patcher laufen beim Start).
- [ ] `~/MCT.code-workspace` öffnen und Workspace Trust bestätigen.

## Arduino

- [ ] Arduino AVR Platform installieren.
- [ ] VS Code vollständig schließen. In Konsole `arduino-cli config get directories.data` ausführen und mit dem von Maker Workshop tatsächlich verwendeten Arduino-Datenverzeichnis abgleichen.
- [ ] `mct-patch-avr` und `mct-patch-serial-monitor` in Konsole ausführen. AVR-Ausgabe muss mindestens einen installierten AVR-GCC mit OK melden. Bei abweichendem Datenverzeichnis `MCT_AVR_DATA_DIR=/tatsaechlicher/pfad mct-patch-avr` verwenden.
- [ ] VS Code über KDE neu starten. `~/.local/state/mct/vscode-patches.log` auf Fehler prüfen (bei gesetztem XDG_STATE_HOME dort unter mct). Nach Board-/Extension-Updates wiederholen.
- [ ] IntelliSense nach dem ersten erfolgreichen Build prüfen: ATmega328P-Register, Header und Codevervollständigung müssen ohne Compiler-/Loaderfehler funktionieren.
- [ ] Bei ARM64: aktuelle Arduino Maker Workshop Version mit Linux-ARM64-Unterstützung verwenden; falls die gebündelte CLI fehlt, in Arduino Maker Workshop `arduinoMakerWorkshop.arduinoCLI.installPath` auf `/run/current-system/sw/bin` setzen.
- [ ] Vorbereiteten Testsketch kompilieren und benötigte Zusatz-Plugins installieren.
- [ ] Testsketch auf einen Arduino UNO hochladen.
- [ ] Serial Monitor öffnen und serielle Ausgabe überprüfen.

## Continue

- [ ] Chat mit dem gehosteten Server testen.
- [ ] Autocomplete mit dem gehosteten Server testen.

## Abschluss

- [ ] `nixos-version` meldet 26.11. Native VS Code/Arduino/USB/Serial Monitor sind auf dieser Architektur tatsächlich getestet; ARM64 nicht ohne realen Test freigeben.
- [ ] Arduino-Pinout-SVG mit Okular öffnen.
- [ ] Sicherstellen, dass keine persönlichen Zugangsdaten gespeichert sind.
- [ ] Alle Anwendungen schließen.
- [ ] VM sauber herunterfahren.
