# ES Heatpump 5.0 · Architektur, Berechnungen und Prüfprotokoll

[Einrichtung und Bedienung](V5.md) · [Parameter und Quellen](../PARAMETER_MAPPING.md) · [Änderungsverlauf](../README.md#-changelog)

## Umfang und Versionsstand

Basis ist Commit `fddcd03` (4.2.1). Die Versionsnummern 4.2.2 bis 4.7 bezeichnen Arbeitspakete im gemeinsamen Entwicklungsstand 5.0.0. Es wurden keine Zwischenversionen veröffentlicht. Der Config-Entry bleibt bei Schema 2 und erhält zusätzliche optionale Felder.

| Paket | Implementierung unter `custom_components/es_heatpump/` | Abnahme |
|---|---|---|
| 4.2.2 | `coordinator.py`, `settings_coordinator.py`, `backup_store.py`, `services.py`, `button.py` | Fehlerantworten, vorheriger Stand, Rücklesen und Sperre prüfen |
| 4.3 | `flow.py`, `energy.py`, `balance.py`, `diagnose.py`, `diagnostics.py` | kW, Nullfluss, fehlende Frequenz, ungültige Einheiten und Wechsel der Quelle |
| 4.4 | `kalibrierung.py`, `performance.py` | Datenlücken, Streuung, Abtauen, Wärmezählerwechsel und Zeitgrenzen |
| 4.5 | `monitoring.py`, `sensor.py` und Übersetzungen | Betriebszustände und Reparaturhinweise |
| 4.6 | `performance_view.py`, `dashboard.py` | Gewichtung gemeinsamer Wetterklassen und Rendern der Vorlagen |
| 4.7 | `monitoring.py`, `settings_coordinator.py`, `services.yaml` und [Automationsvorlage](../blueprints/automation/es_heatpump/ladefenster.yaml) | Tarife, Timer, parallele Bedienung und lokale Rückstellung im Simulator |
| 5.0 | `sources.py`, `config_flow.py`, `__init__.py`, alle Entity-Plattformen und `websocket_api.py` | Mehrere Geräte im Portal, Neuanmeldung, Hybrid-Rückfall, lokaler Start ohne HTTP-Sitzung |

## Datenwege und Identität

- Die bestehende Portal-API verwendet getrennte Feldräume für `realdata` und `setdata`. Der Einstellungskatalog umfasst 74 Felder, davon 70 schreibbar. Der Rohstand enthält modellabhängig weitere Werte. Ein unbestücktes zweites Mischventil wird bereits standardmäßig deaktiviert angelegt.
- Ein alter Eintrag behält seine auf dem Benutzernamen beruhenden Entity-Kennungen. Ein neu gewähltes Portalgerät erhält den Namensraum `device_<mn>:<devid>`. Bei erneuter Anmeldung zählt die gespeicherte Kennung, nicht die Reihenfolge. Die Integration verwirft widersprüchliche Antwortkennungen. Ein neu angelegter lokaler Eintrag verwendet den ursprünglich gewählten Vorlaufsensor zur Identifikation.
- Jede Anlage erhält ihren eigenen Koordinator, Datenbestand und die zum Eintrag aufgelösten Registry-IDs. Bei mehreren Geräten sollte auch eine manuell eingebundene Auswertungskarte explizit `entry_id` setzen. Die alten statischen YAML-Beispiele bleiben auf eine Standardanlage ausgelegt.
- `balance.py` kapselt die Listener und die bisherigen Zähler. Die elektrischen Zähler arbeiten unabhängig vom Temperaturabruf. Die neue Auswertung erfasst Messpunkte beim Abruf der Anlage. Die Quelle der Strommenge ist der kumulierte Stromzähler oder bei reiner Leistungsmessung der integrierte Verbrauch.
- Die acht lokalen Zuordnungen bilden ein gemeinsames Leseprofil. Erwartet werden fertig skalierte HA-Zustände in den angegebenen Einheiten. Die Grenzen sind −60 bis 120 °C, 0 bis 250 Hz und ganzzahlige Betriebsarten 0 bis 5. Andere Geräteserien benötigen geprüfte Zuordnungen. Die vorhandenen AWC-Nennwerte initialisieren Durchflüsse. Aus einem Modellnamen wird keine Freigabe für unbekannte Schreibfelder abgeleitet.
- Diagnoseexport und Betriebsartsensor zeigen bei Zusatzfeldern des Portals nur die Namen. Gerätekennung und Namensraum werden im Diagnoseexport geschwärzt. Sicherungen können dagegen Stammdaten enthalten. Nur anonymisierte Beispieldaten veröffentlichen.

## Schreibtransaktion

1. Prüfe Freigabe und Katalogwert. Eine Sperre pro Eintrag serialisiert Einstellungsabruf, manuelle Sicherung, Einzeländerung, Timer und komplette Wiederherstellung.
2. Lies den Stand direkt vom Portal. Prüfe Systemfeld `par2`, vorhandene Schlüssel und die bestehende Aussetzererkennung. Bei identischem Einzelwert genügt das Aktualisieren des Zustands.
3. Sichere den Iststand als geschützten Eingriffspunkt. Lies ID und Parameter aus dem Speicher zurück. Bei fehlender Sicherung oder Satzkennung bleibt der Schreibbefehl aus.
4. Sende den Einzelwert. Positive Bestätigung erfordert `result` gleich `true` oder `1`. Gegensätzliche Erfolgsfelder, Fehlercodes und fehlende Bestätigung führen zum Abbruch. Eine abgelaufene Sitzung führt nur bei Lesebefehlen zur automatischen Wiederholung.
5. Prüfe den Zielwert sofort, nach einer und nach weiteren drei Sekunden. Erst dann aktualisiere HA und erzeuge das Änderungsereignis. Ein unklarer Ausgang kann auch bedeuten, dass das Portal verzögert schreibt. Die Fehlermeldung ist kein Beweis, dass das Gerät unverändert blieb.
6. Bei einer Wiederherstellung erhält jeder Parameter eine eigene Bestätigung. Beim ersten Fehler endet der Lauf mit einem Bericht der bereits bestätigten Werte. Das Portal unterstützt keine atomare Sammeländerung. Änderungen über Display oder App unterliegen nicht der HA-Sperre.

Die Aktion `warmwasser_temporaer` speichert Ausgangswert, Ziel, Gerätekennung und Ablaufzeit vor dem Befehl für `par55`. Ein unverändert passender Zielwert wird nach Ablauf erneut mit derselben Transaktion zurückgestellt. Bei fehlender Verbindung oder Schreibfreigabe kann sich die Rückstellung verzögern. Für lokale Einträge existiert kein Schreibtransport. Siehe [Ausfallverhalten](V5.md#warmwasser-zeitweise-erhöhen).

## Berechnungen

### Wärme und Messqualität

Die Heizleistung in W ist bei aktiver Wärmeerzeugung `1163 × Durchfluss in m³/h × positive Spreizung in K`. Ein fehlender Frequenzwert oder ungültiger Temperaturfühler ergibt unbekannte Leistung. Ein echter Durchfluss von null ergibt null. Der momentane COP teilt durch den Betrag der in W umgerechneten elektrischen Leistung. Ein niedriger COP beweist keine einzelne Fehlerursache.

Für die Kalibrierung gilt `(Speicherliter + wirksame Kreisliter) / 1000 × Temperaturanstieg / Integral der Spreizung in K·h`. Der Zusatz nimmt denselben Temperaturhub wie im Speicher an. Standard ist null. Die Mindestdauer beträgt zehn Minuten, der Mindestanstieg 5 K, das Mindestintegral 0,2 K·h. Lücken über 120 Sekunden einschließlich des Übergangs in den Nachlauf verwerfen die Ladung. Nachlaufwerte zählen höchstens zehn Minuten und nur bis zur nächsten Ladung. Ein Wechsel der Quelle beendet eine offene Auswertung.

Bis zu zehn gültige Ladungen bleiben erhalten. Ab drei Ladungen wird der Median gebildet. Ab fünf entfallen Werte mit Abstand größer als das Maximum aus dreifacher medianer absoluter Abweichung (MAD) und 15 Prozent des Medians. Der Status `stable` verlangt mindestens fünf Ladungen und MAD bis zehn Prozent des Medians. Er bewertet die Wiederholbarkeit und enthält keine Aussage zur absoluten Genauigkeit.

### Abtauung und Kosten

Die positive Leistung wird trapezförmig integriert. Ein konfigurierter externer Brutto-Wärmezähler ersetzt diese Integration in der neuen Nettobilanz. Ein Abtauintervall wird dem Zustand am Intervallanfang zugeordnet. Die entzogene Wärme in kWh ist `1,163 × Durchfluss × max(0, Rücklauf − Vorlauf) × Stunden`. Ohne Live-Durchfluss gilt beim Abtauen der Heizungswert. Die Nettobilanz verwendet die HA-Zustandsklasse `total`, damit ein Rückgang nicht als Zählerwechsel gilt.

Beispiel mit 2 m³/h, 3 K umgekehrter Spreizung und 60 s Abtauung ergibt 0,1163 kWh Wärmeentzug. Bei 1,2 kW elektrischer Leistung kommen 0,020 kWh Strom hinzu. Die Schätzung hängt insbesondere bei kurzen Abtauungen von der Abtastrate ab.

Die neue Bilanz überspringt Intervalle nach Start, Quellenwechsel, fehlgeschlagenem Abruf oder einer Lücke über dem kleineren Wert aus 600 Sekunden und 2,5 Abrufintervallen. Bei Intervallen über 600 Sekunden entsteht deshalb keine laufende Nettobilanz. Negative Zuwächse oder Sprünge über 50 kW plus 0,05 kWh elektrisch beziehungsweise 100 kW plus 0,1 kWh thermisch liefern keinen gültigen Zuwachs. Bei Ausfall des externen Zählers findet keine verdeckte Umschaltung auf berechnete Wärme statt.

Für die Nettoarbeitszahl werden beide Energiemengen nur bei gemeinsam gültigen Intervallen summiert. Kosten verwenden den Stromzuwachs mal Preis am Intervallanfang. Die Wärmekosten nutzen zusätzlich nur Intervalle mit Wärmedaten und einen positiven Gesamtnenner. Im Vergleichstarif gilt der für das Intervall konfigurierte Referenzpreis. PV-Überschuss hat Vorrang vor günstigem Strom. Die Kosten bilden den konfigurierten Tarif ab, einschließlich eines etwaigen negativen Preises. Einspeisevergütung und Eigenverbrauch sind darin nicht automatisch berücksichtigt.

### Heizkurve

`compare` gruppiert Heiz- und Abtauzeiten nach 2-K-Klassen mit abgerundeter Untergrenze. Je Klasse werden Dauer, Strom, Wärme und zeitgewichtete Temperaturen summiert. Beide Gruppen benötigen je Klasse mindestens 3600 Sekunden und positiven Verbrauch. Das Gewicht ist die kürzere der beiden Dauern. Aus dem Verhältnis der gewichteten mittleren elektrischen Leistungen folgt die Änderung in Prozent. Ein negatives Ergebnis bedeutet weniger elektrische Leistung während vergleichbarer Betriebszeiten. Es quantifiziert keine garantierte Ersparnis des gesamten Gebäudes.

Jede erkannte Konfigurationsänderung kann den Stichtag setzen, auch ein Warmwasser-Timer. Nach sieben Tagen wechselt der Vergleich wieder auf die beiden letzten abgeschlossenen Sieben-Tage-Fenster. Der Änderungstag ist vollständig der zweiten Gruppe zugeordnet. Für kontrollierte Versuche möglichst nur eine Einstellung ändern. Die Wetterübersicht zählt Abtaustarts in 2-K- und 10-Prozentpunkten-Klassen. Für eine relative Wahrscheinlichkeit fehlt die Aufenthaltsdauer je Feuchteklasse.

### Diagnosegrenzen

| Meldung | Auslöser |
|---|---|
| `frozen` | Verdichter aktiv und Vorlauf, Rücklauf, Speicher, par15, Frequenz und Außenwert seit mindestens 600 s oder vier Abrufintervallen unverändert, je nachdem, was länger ist |
| `power_mismatch` | Verdichter steht und elektrische Leistung über 500 W für mindestens 5 min |
| `low_spread` | Heizen mit laufendem Verdichter und unter 0,5 K für mindestens 10 min |
| `long_dhw`, `target_missed` | Warmwasser länger als 90 min, zusätzlich mehr als 3 K unter dem bekannten Ziel bei gültigem Speicherwert |
| `long_defrost` | Mindestens 15 min Abtauen |
| `frequent_defrost` | Über 12 Starts pro Tag, ab sieben gespeicherten Tagen über dem größeren Wert aus 6 und dem Doppelten des Medians der letzten bis zu 14 Tage |
| `efficiency_drop` | In einer vergleichbaren Klasse liegt die Arbeitszahl über 20 Prozent unter dem vorherigen Wert |
| `cycling` | Vorhandene Takterkennung aus `energy.py` |
| `restore_pending` | Timer hat die Frist überschritten und wurde noch nicht aufgelöst |

Reparaturhinweise priorisieren überfällige Rückstellung, unveränderte Daten, Leistung bei Stillstand und geringe Spreizung. Die Zeit seit der letzten beobachteten Änderung ist ein Indiz. Ein vom Gerät bestätigter Messzeitstempel steht nicht allgemein zur Verfügung. Die alten Bruttozähler behalten ihre bisherige Methodik.

## Speicherung und Tests

Die HA-Store-Schlüssel sind `es_heatpump.backups_<entry_id>`, `es_heatpump.timer.<entry_id>` und `es_heatpump.performance.<entry_id>`. Die neue Bilanz speichert Summen, Tagesaggregate bis 90 Tage zurück und einen begrenzten Verlauf der täglichen Abtaustarts. Der Schreibabstand beträgt bis zu fünf Minuten mit zusätzlicher Sicherung beim Entladen. Bei abruptem Ausfall kann dieses letzte Fenster fehlen. Zwischen Neustarts wird kein Intervall interpoliert.

Die folgenden Befehle gelten im Projektverzeichnis in einer eigenen Python-Umgebung.

```sh
# Python 3.14
python -m pip install 'homeassistant==2026.12.3' pytest PyYAML ruff
python -m pytest -q
PYTHONPATH=. python tests/core_smoke.py
ruff check custom_components/es_heatpump --select F401,F821
node --check custom_components/es_heatpump/www/es-heatpump-analysis-card.js
git diff --check
```

Der zweite Testlauf nutzt Python 3.13, `homeassistant==2025.10.4` und `pycares<5`. Eine schlanke Umgebung mit pytest und PyYAML überspringt die Core-Tests. Der separate Starttest erfordert die neuere Umgebung.

| Lokale Prüfung | Ergebnis |
|---|---|
| Core 2025.10.4 mit Python 3.13 | 294 Tests bestanden |
| Core 2026.12.3 mit Python 3.14 | 294 Tests bestanden |
| `tests/core_smoke.py` auf Core 2026.12.3 | Lokaler Config Flow, Start, Entladen, erneutes Laden, Cloud-Geräteauswahl, Optionen, Dashboard-Templates und Blueprint-Schema geprüft |
| Statische Prüfung | Ruff F401/F821, JavaScript-Syntax und Git-Leerraumprüfung |

Beide Core-Läufe melden eine DeprecationWarning aus der HTTP-Komponente von Home Assistant. Die Portalantworten in `tests/test_core.py` stammen aus einem simulierten HTTP-Transport. Der Starttest ersetzt die Frontend-Registrierung, WebSocket-Registrierung und Dashboard-Installation durch Testobjekte. Er prüft die erzeugten Markdown-Vorlagen mit dem HA-Renderer. Die GitHub-Actions-Datei ergänzt HACS-Validierung. Eine visuelle Browserabnahme, reale Modbus-Hardware und Schreibbefehle an einer Anlage sind nicht Teil der lokalen Tests. Die ältere angegebene Mindestversion von HA ist in dieser Matrix nicht abgedeckt.

## Abnahme vor einer Veröffentlichung

- In einer Testinstallation mit Schreibsperre die bisherigen Entity-IDs, Historien und Zähler prüfen. Bei mehreren Geräten jede Ansicht der richtigen Gerätekennung zuordnen.
- Einen vollständigen Heiz-, Abtau- und Warmwasserzyklus mit unabhängigem Zähler vergleichen. Den Ausfall eines lokalen Eingangs nur in der Testumgebung nachstellen.
- Vor der Freigabe realer Schreibaktionen die tatsächlichen positiven und negativen Portalantworten anonymisiert mit den Tests abgleichen. Eine abweichende positive Antwortform kann den sicheren Abbruch auslösen.
- Keine direkte Modbus-Steuerung freigeben, solange das passende Herstellerprofil fehlt. Die Live-Anlage wurde bei der Entwicklung nicht verändert.
