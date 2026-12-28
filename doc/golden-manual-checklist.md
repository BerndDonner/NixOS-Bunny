# Manuelle Golden-Image-Checkliste

Nach `build-golden` in der sichtbar laufenden Golden VM arbeiten.
`manual-golden` öffnet die vorbereitete VM erneut oder nutzt die laufende
Sitzung und zeigt diese Checkliste an. Die Checkboxen werden nicht gespeichert.

Der automatische First-Boot-Check erfolgt bereits in `build-golden`.
Nur bei Änderungen am Image-Builder den separaten Lifecycle-Test
`./scripts/mct-vm.py vm-smoke-test` verwenden.

## Chromium und VS Code

- [ ] Chromium starten und prüfen.
- [ ] Arduino Maker Workshop, Continue und Open with System Editor installieren.
- [ ] ATmega328P-Datenblatt und Arduino-Pinout-SVG in Okular öffnen.
- [ ] `~/MCT.code-workspace` öffnen und Workspace Trust bestätigen.

## Arduino

- [ ] Arduino AVR Platform und alle benötigten Arduino-Libraries installieren.
- [ ] VS Code vollständig schließen und über KDE neu starten (native Patcher laufen automatisch).
- [ ] Einen repräsentativen Sketch kompilieren, IntelliSense prüfen, auf einen Arduino UNO hochladen und die Ausgabe im Serial Monitor überprüfen.

## Continue

- [ ] Chat und Autocomplete mit dem gehosteten Server testen.

## Abschluss

- [ ] NixOS 26.11 und erfolgreichen GUI-/USB-Test der jeweiligen Architektur bestätigen; ARM64 nicht ohne realen Test freigeben.
- [ ] Keine persönlichen Zugangsdaten speichern, Anwendungen schließen und VM sauber herunterfahren.

## Troubleshooting

Bei AVR-/Serial-Monitor-Problemen: `~/.local/state/mct/vscode-patches.log`
(oder XDG_STATE_HOME) prüfen. `arduino-cli config get directories.data`
mit dem von Maker Workshop verwendeten Datenverzeichnis vergleichen.
`mct-patch-avr` und `mct-patch-serial-monitor` können manuell ausgeführt werden;
bei Bedarf `MCT_AVR_DATA_DIR=/tatsaechlicher/pfad mct-patch-avr` nutzen.
Bei ARM64 die aktuelle Maker Workshop-Version verwenden; falls die gebündelte
CLI fehlt, `arduinoMakerWorkshop.arduinoCLI.installPath` auf
`/run/current-system/sw/bin` setzen.
