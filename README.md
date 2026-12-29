# Unser Camper

App für Home Assistant: sehen, wann der Familiencamper frei ist, Tage anfragen und Anfragen zusagen oder absagen.

## Installieren

In Home Assistant im App-Store dieses Repository als Quelle hinzufügen und "Unser Camper" installieren.

## Einstellungen

- `email_ich`: Adresse der Person, die in Home Assistant und von außen als dieselbe gelten soll.
- `email_papa`: Adresse der Person, die Anfragen zusagen und absagen darf. Nur diese Anmeldung darf entscheiden.
- `access_team` und `access_aud`: Team-Name und Audience Tag der Cloudflare-Access-Anwendung.

Nach einer Änderung die App neu starten.

## Zugang von außen

Port 8080 ist für einen Cloudflare-Tunnel gedacht und antwortet nur mit gültiger Anmeldung über Cloudflare Access, sonst mit 403. Ohne `access_team` und `access_aud` bleibt er gesperrt. Port 8099 antwortet nur Home Assistant.

## Daten

Hier liegt nur das Programm. Fahrten, Namen und Einstellungen werden in Home Assistant gespeichert (`/data` der App) und gehören nicht in dieses Repository.

## Versionen

Neue Version veröffentlichen: in `camper/config.yaml` die `version` erhöhen, in `camper/CHANGELOG.md` oben einen Abschnitt `## 1.1.0 (TT.MM.JJJJ)` ergänzen und auf `main` hochladen. Tag und Release legt GitHub automatisch an. Die Hinweise erscheinen auch in der App.

Schriften: Kalam und Barlow, SIL Open Font License 1.1.
