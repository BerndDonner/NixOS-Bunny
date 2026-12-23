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
- [ ] VS Code nach der Extension-Installation vollständig schließen und erneut über das KDE-Menü starten (Serial-Monitor-Patcher läuft beim Start).
- [ ] `~/MCT.code-workspace` öffnen und Workspace Trust bestätigen.

## Arduino

- [ ] Arduino AVR Platform installieren.
- [ ] VS Code schließen, `mct-patch-avr` in Konsole ausführen und VS Code erneut starten. Nach Board-/Extension-Updates wiederholen; `mct-patch-serial-monitor` kann ebenfalls manuell ausgeführt werden.
- [ ] Bei ARM64: aktuelle Arduino Maker Workshop Version mit Linux-ARM64-Unterstützung verwenden; falls die gebündelte CLI fehlt, in Arduino Maker Workshop `arduinoMakerWorkshop.arduinoCLI.installPath` auf `/run/current-system/sw/bin` setzen.
- [ ] Vorbereiteten Testsketch kompilieren und benötigte Zusatz-Plugins installieren.
- [ ] Testsketch auf einen Arduino UNO hochladen.
- [ ] Serial Monitor öffnen und serielle Ausgabe überprüfen.

## Continue

- [ ] Chat mit dem gehosteten Server testen.
- [ ] Autocomplete mit dem gehosteten Server testen.

## Abschluss

- [ ] Arduino-Pinout-SVG mit Okular öffnen.
- [ ] Sicherstellen, dass keine persönlichen Zugangsdaten gespeichert sind.
- [ ] Alle Anwendungen schließen.
- [ ] VM sauber herunterfahren.
