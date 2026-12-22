# ES Heatpump – Verifiziertes Parameter-Mapping

**Messreihe vom 18.05.2026, Zuordnungen für 5.0 korrigiert.** Die Tabelle beschreibt Portalwerte aus `realdata`. Der separate Bereich `setdata` enthält Einstellungen. Für die [lokale Messung](docs/V5.md) gelten diese Nummern ausschließlich als interne Feldnamen. Modbus-Adressen sind separat beim Hersteller abzufragen.
**Methode:** Pearson-Korrelation der Plugin-`parXX`-Sensoren gegen die verifizierten Multiscrape-Sensoren (`sensor.es_wp_*`) im Heizzyklus 2026-05-17 18:00–18:30.
**Datenpunkte:** ~30 pro Sensor (10-Sek-Auflösung während Kompressor-Hochlauf).

## Verifiziertes Mapping (hohe Konfidenz)

| par | Bedeutung | r (Korrel.) | MAD | Quelle der Wahrheit |
|---|---|---|---|---|
| **par4** | Vorlauftemperatur Tuo | +0.958 | 1.00 | `es_wp_vorlauf_tuo` |
| **par5** | Rücklauftemperatur Tui | +0.951 | 0.81 | `es_wp_ruecklauf_tui` |
| **par6** | Gemessene Rohrtemperatur Tup | — | — | Anlagenschaubild, historischer Slug heizen_soll |
| **par7** | Warmwasser Ist (Tw) | — | 0.00 | Snapshot identisch |
| **par8** | Heizwasser-Temperatur (vor Mischer) | +0.981 | 0.38 | `es_wp_heizen` |
| **par9** | Mischventil 1 Temperatur | — | — | nur dieser Sensor liefert Wert |
| **par10** | Mischventil 2 Temperatur (–99 = n/a) | — | — | konstant –99, nicht angeschlossen |
| **par11** | Raumtemperatur (TR) | — | — | nur dieser Sensor liefert Wert |
| **par15** | Periodisches Diagnosesignal | — | — | Betriebsart aus par1 |
| **par20** | **Kompressor Frequenz Hz** | +0.983 | 3.53 | `es_wp_frequenz_hz` |
| **par24** | Außentemperatur (Ta) | +1.000 | 0.02 | `es_wp_aussentemp_ta` |
| **par25** | **Heißgastemperatur (Td)** ⚡ NEU | +0.998 | 0.35 | `es_wp_heissgas_td` |
| **par31** | Spannung (V) | — | — | konstant ~231V |
| **par37** | Software Version | — | — | konstant 218 |
| **par41** | AH Betriebszeit (min) | — | — | Counter (monoton steigend) |
| **par42** | HBH Betriebszeit (min) | — | — | Counter |
| **par43** | HWTBH Betriebszeit (min) | — | — | Counter (0 = nicht genutzt) |

## Korrektur gegenüber aktuellem Code (`const.py`)

| par | Aktuell falsch | Verifiziert korrekt | Beleg |
|---|---|---|---|
| **par25** | `"Temperatur par25"` (unbekannt) | **Heißgastemperatur (Td)** | r=+0.998 mit `es_wp_heissgas_td`, MAD=0.35 °C |
| **par21** | `"Lüfter Drehzahl"` (rpm) | **NICHT Lüfter** – wahrscheinlich Kompressor-Sollwert oder berechnete Drehzahl | par21 bleibt im Leerlauf bei 200, Lüfter ist 0; Werte 200–334 statt 0–622 |
| **par26** | `"Leistungsaufnahme"` (kW, Wert 22 kW physikalisch unmöglich) | **Temperatur** (vermutl. Niederdruck/Verdampfung) – fällt während Kompressor-Betrieb von 22→4 | r=–0.955 mit Hochdruck (inverse Korrel.), MAD zu Strom nicht stimmig |
| **par27** | `"Pumpe P0 Status"` (sollte 0/1 sein) | **Kontinuierliche Temperatur** (vermutl. Verdampfung Te) – fällt 14.8→1.4 während Operation | Werte nicht binär; r=–0.921 mit Hochdruck |
| **par33** | `"Pumpe P1 Status"` | unverifizierbar, **streichen** | konstant 0 in den Daten |
| **par34** | `"Pumpe P2 Status"` | unverifizierbar, **streichen** | konstant 1, kein Bezug zu echtem Pumpenstatus |
| **par28** | `"Energie gesamt"` (kWh) | **streichen** – keine plausible Energie-Treppe nachgewiesen | Wert 0.0 dauerhaft, Energie kommt aus Shelly |
| **par38** | `"Kompressor Drehzahl berechnet"` | **streichen** – Wert konstant 2.0, kein Mehrwert | |

## Vermutliche, aber nicht eindeutig zugewiesene Parameter

Diese korrelieren mit dem Heizzyklus, lassen sich aber keiner Multiscrape-Größe eindeutig zuordnen → ins Plugin nur als **Diagnose-Sensoren** (default disabled), Name neutral lassen:

| par | Verhalten | Vermutung |
|---|---|---|
| par22 | 11°C idle → steigt auf ~20°C während Op | Kondensationstemperatur Tc oder Sammler-Temp |
| par23 | 11°C idle → fällt auf ~6.7°C während Op | Sauggastemperatur Ts |
| par26 | 22°C idle → fällt auf ~4°C während Op | Niederdruck-Sättigung / Verdampfungstemperatur |
| par27 | 15°C idle → fällt auf ~1.4°C während Op | Verdampfungstemperatur Te |
| par39 | 8°C idle → fällt auf ~1°C während Op | Saugleitung außen / Te ähnlich |
| par40 | 9°C idle → V-Form –3°C → +28°C | Berechnete Differenz (vermutl. Überhitzung) |

## Parameter ohne erkennbaren Wert → KOMPLETT WEGLASSEN

`par1, par2, par3, par12, par13, par14, par16, par17, par18, par19, par29, par30, par32, par35, par36, par44–par100`
→ alle dauerhaft 0.0, kein erkennbares Muster. **Im Plugin gar nicht erst als Entität anlegen.**

## Lüfter-Drehzahl: NICHT in der API verfügbar

Keine der getesteten `parXX`-Größen entspricht der echten Lüfter-Drehzahl (`es_wp_luefter_f1`, 0–622 rpm). Die Multiscrape liest „F1" vermutlich aus der HTML-Detailseite, die nicht im `/realdata/get`-Endpunkt enthalten ist.

→ **Empfehlung:** Lüfter-Sensor aus Plugin **streichen**, oder im Plugin eine zweite API-Route ergänzen, die die Detailseite abruft. Im manuellen Dashboard kann der bestehende Multiscrape-Sensor zunächst weiter genutzt werden.

## Berechnete Sensoren (im neuen Plugin)

| Neuer Sensor | Berechnung |
|---|---|
| `Spreizung` | `par4 – par5` (Vorlauf – Rücklauf) |
| `Aktueller COP` | `(par4 – par5) × Volumenstrom × cp_Wasser / Shelly_Power_W`. Vereinfacht: Auto-Berechnung deaktiviert, wenn Shelly fehlt. |
| `Thermische Leistung` | `(par4 – par5) × Wasser-Durchfluss × 1.16 kWh/(m³·K)` (Standard-Annahme für Volumenstrom konfigurierbar) |

Volumenstrom (m³/h) wird zunächst als statischer Parameter im Config-Flow gesetzt (Default: 1.2 m³/h für AW12-R32 typisch), später optional ein verlinkter Volumenstromsensor.

---

## Slug-Mapping für Entity-IDs (Präfix `es_hp_`)

Die Integration schlägt diese Entity-IDs vor. Vorhandene Registereinträge behalten ihre ID. Zusätzliche Geräte können nummerierte IDs erhalten.

| par | Slug → entity_id |
|---|---|
| par4 | `sensor.es_hp_vorlauf_tuo` |
| par5 | `sensor.es_hp_ruecklauf_tui` |
| par6 | `sensor.es_hp_heizen_soll` |
| par7 | `sensor.es_hp_warmwasser_tw` |
| par8 | `sensor.es_hp_heizen` |
| par9 | `sensor.es_hp_mischventil_1` |
| par10 | `sensor.es_hp_mischventil_2` |
| par11 | `sensor.es_hp_raumtemperatur` |
| par1 und Abtauprüfung | `sensor.es_hp_betriebsart` |
| par15 | `sensor.es_hp_diag_par15_heartbeat` |
| par20 | `sensor.es_hp_frequenz_hz` |
| par24 | `sensor.es_hp_aussentemp_ta` |
| par25 | `sensor.es_hp_heissgas_td` |
| par31 | `sensor.es_hp_spannung` |
| par37 | `sensor.es_hp_software_version` |
| par41 | `sensor.es_hp_ah_betriebszeit` |
| par42 | `sensor.es_hp_hbh_betriebszeit` |
| par43 | `sensor.es_hp_hwtbh_betriebszeit` |
| par22 | `sensor.es_hp_hochdruck_pd` (Hochdruck Pd, bar) |
| par23 | `sensor.es_hp_saugdruck_ps` (Saugdruck Ps, bar) |
| par26 | `sensor.es_hp_sauggas_ts` (Sauggastemperatur Ts) |
| par27 | `sensor.es_hp_lamellentauscher_tp` (Lamellentauscher Tp) |
| par39 | `sensor.es_hp_diag_par39` (diagnostic, disabled by default) |
| par40 | `sensor.es_hp_diag_par40` (diagnostic, disabled by default) |
| par21 | `sensor.es_hp_ventil_oeffnung` (Expansionsventil Öffnung) |
| (berechnet) | `sensor.es_hp_spreizung` |
| (berechnet) | `sensor.es_hp_thermische_leistung` |
| (berechnet) | `sensor.es_hp_aktueller_cop` |

---

## Nachtrag 22.09.2026: Beschriftungen direkt aus dem Portal

Die bisherige Zuordnung stammte aus Pearson-Korrelation gegen Multiscrape-
Sensoren. Am 22.09.2026 hat sich gezeigt, dass das Portal die Beschriftungen
selbst mitliefert: Auf `/a/amt/realdata/form?mn=<mn>&devid=<devid>` stehen
Beschriftung und Feld-ID im selben `<div class="form-group">`. Die Werte füllt
JavaScript aus `/a/amt/realdata/get` nach, deshalb sind die `value=""`-Attribute
leer — die **Zuordnung** ist aber im HTML.

18 Felder werden dort benannt:

| Feld | Portal-Bezeichnung | Status vorher |
|---|---|---|
| `par1` | **Unit Current Working Mode** | nicht zugeordnet |
| `par7` | Sanitary Hot Water Temp. - TW(℃) | bestätigt |
| `par8` | Cooling/Heating Water Temp. - TC(℃) | bestätigt |
| `par9` | Water Temp. After Mixing Valve 1(℃) | bestätigt |
| `par10` | Water Temp. After Mixing Valve 2(℃) | bestätigt |
| `par11` | Room Temp. - TR(℃) | bestätigt |
| `par20` | Comp. Speed: (Hz) | bestätigt |
| `par24` | Actual Ambient Temp. - Ta(℃) | bestätigt |
| `par31` | Voltage(V) | bestätigt |
| `par33` | Pump statue-P0 | nicht zugeordnet |
| `par34` | Pump statue-P1 | nicht zugeordnet |
| `par35` | Pump statue-P2 | nicht zugeordnet |
| `par36` | Set Temperature | bestätigt |
| `par37` | Software Version | bestätigt |
| `par38` | Calculated Comp. Speed | nicht zugeordnet |
| `par41` | AH Working Time (Min.) | bestätigt |
| `par42` | HBH Working Time (Min.) | bestätigt |
| `par43` | HWTBH Working Time (Min.) | bestätigt |

`par1` ist im Portal ein `<select>`; seine Optionen geben die Betriebsarten:
0 Standby, 1 Sanitary Hot Water, 2 Heating, **3 Cooling**, 4 SHW+Heating,
5 SHW+Cooling. Die bis v2.3.1 verwendete Zuordnung `3 = Entfrosten` war damit
falsch.

**Nicht benannt und weiterhin offen:** `par4`, `par5`, `par6`, `par25` und die
Diagnosefelder — sie stehen nicht auf dem Formular und bleiben korrelativ
belegt. `par28 = 680` ist der einzige unbenannte Kandidat mit auffälligem Wert;
die Größenordnung passt zur Lüfterdrehzahl (`es_wp_luefter_f1`, 0–622 rpm), ist
aber unbestätigt.

**Kein Durchflusswert.** Weder im JSON noch auf einer der zehn geprüften
HTML-Seiten gibt es ein Feld für Volumenstrom. Die thermische Leistung bleibt
auf die konfigurierte Konstante bzw. einen externen Sensor angewiesen.

---

## Nachtrag 22.09.2026 (2): Abgleich gegen die Bedieneinheit

Das Portal-Formular benennt 18 Felder. Die **Bedieneinheit** zeigt darüber hinaus
den Kältekreis — Anlagenschaubild plus fünf Diagnoseseiten. Durch Abgleich von
Fotos gegen gleichzeitige Abrufe des JSON-Endpunkts ließen sich sechs weitere
Felder zuordnen:

| Feld | Bedieneinheit | Beleg |
|---|---|---|
| `par21` | „Open" (Expansionsventil, Schritte) | Schaubild 349 gegen par21 349–376 |
| `par22` | „Pd" Hochdruck (**bar**) | Schaubild 20,6 gegen par22 20,7–20,9 |
| `par23` | „Ps" Saugdruck (**bar**) | Schaubild 7,5 gegen par23 7,4–7,8 |
| `par27` | „Aussengerät Lamellentauscher Temperatur - Tp" | Anzeige 2,5–3,3 gegen par27 2,6–3,7 |
| `par28` | „Ventilator Drehzahl 1" (rpm) | Anzeige 557/560 gegen par28 557/560 |
| `par30` | „Stromaufnahme- Verdichter" (A) | par30 × par31 gegen Wirkleistung: cos φ = 0,94 |

**Die Methode ist übertragbar:** Ein Foto der Bedieneinheit und ein Abruf im
selben Moment genügen, um ein Feld festzunageln — bei `par28` stimmten sogar
beide Ablesungen auf die Einerstelle. Wo das nicht reicht, hilft eine physikalische
Probe: Für `par30` ergab `par30 × Spannung` gegen die extern gemessene
Wirkleistung einen Leistungsfaktor von 0,94, für `par39` dagegen 2,08 — damit
ist `par39` als Strom ausgeschlossen.

**Weiterhin unbestätigt:** `par26`, `par39`, `par40`. Sie bewegen sich mit dem
Betrieb, ließen sich aber keiner angezeigten Größe zuordnen.

**Diskrepanz, die eine gleichzeitige Gegenprobe braucht:** `par25` ist als
Heißgastemperatur geführt und zeigte 57,5–60,7 °C, während die Bedieneinheit
„Td 41,8 °C" anzeigte — die Ablesungen lagen allerdings rund 45 Minuten
auseinander.

**Kein Durchflusswert.** Weder im JSON (100 Felder), noch auf den zehn geprüften
Portal-Seiten, noch auf den fünf Diagnoseseiten der Bedieneinheit.

---

## Der zweite Namensraum: `setdata` (seit v3.0.0)

**Das Portal führt `parXX` zweimal.** Dieselben Feldnamen, völlig verschiedene
Bedeutung:

| Endpunkt | Inhalt | `par1` | `par4` |
|---|---|---|---|
| `/a/amt/realdata/get` | Messwerte | aktuelle Betriebsart | Vorlauf Tuo |
| `/a/amt/setdata/get` | Einstellungen | Anlage ein/aus | Betriebsart-Vorwahl |

Alles in diesem Dokument oberhalb dieser Zeile gehört zum **realdata**-Raum.
Der Katalog des **setdata**-Raums steht in `custom_components/es_heatpump/settings.py`
und ist aus `/a/amt/setdata/form` abgelesen — das Formular liefert Beschriftung,
Typ, Wertebereich und Auswahllisten serverseitig mit.

Die Konfigurations-Entities tragen deshalb das Präfix `es_hp_cfg_`.

### Umfang

| | Anzahl |
|---|---:|
| Felder in `/a/amt/setdata/get` | 300 |
| davon im Formular bedienbar | 74 |
| davon schreibbar (ohne Firmware-Versionen) | 70 |
| Gruppen | 14 |

Gesichert werden alle 300. Wiederhergestellt werden nur die 70 — was das Portal
nicht zum Bearbeiten anbietet, lässt sich auch nicht zurückschreiben. Die
übrigen sind Zähler, Werkseinstellungen und Messwerte; sie werden gesichert,
damit man *sieht*, wie sie waren, nicht damit man sie setzt.

### Schreiben

```
POST /a/amt/setdata/update
     id=<Satz-Kennung aus setdata/get>&mn=…&devid=…
     &parNN=<Wert>&fieldName=parNN&fieldValue=<Wert>
```

Ein Feld je Aufruf — das Portal kennt keinen Sammelauftrag. Die Nutzlast ist
genau die, die der „Setting parameters"-Knopf neben jedem Formularfeld sendet
(`doSave()` in `/a/amt/setdata/form`). Die Antwort ist jeesite-typisch
`{"result": "true"|"false", "message": "…"}`.

### Das Anlagenschaubild als Wörterbuch

`/a/amt/realdata/img?mn=…&devid=…` ist die ergiebigste Seite des Portals. Sie
legt die Messwerte mit **festen Pixelkoordinaten** über ein Hintergrundbild
(`/static/amt/real/1.jpg`), und **das Bild trägt die Beschriftungen**.
Beschriftung und Feld stehen im konstanten Versatz von etwa +40 px rechts und
20 px höher.

| Beschriftung | Feld | Bedeutung |
|---|---|---|
| Tuo | `par4` | Vorlauf |
| Tui | `par5` | Rücklauf |
| **Tup** | **`par6`** | **Wassertemperatur — KEIN Sollwert** |
| Ps | `par23` | Saugdruck |
| **Ts** | **`par26`** | **Sauggastemperatur** |
| Pd | `par22` | Hochdruck |
| Td | `par25` | Heißgastemperatur |
| Tp | `par27` | Lamellentauscher |
| Ambient Temp. | `par24` | Außentemperatur |
| HZ | `par20` | Verdichterfrequenz |
| A | `par30` | Stromaufnahme Verdichter |
| Fan 1 / Fan 2 | `par28` / `par29` | Ventilatordrehzahlen |
| Open | `par21` | Expansionsventil |
| Pump | `par33` | Umwälzpumpe |

**Umwälzpumpe P0 (`par33`, seit v4.1.1 belegt):** Das Portal liefert nur `0`/`1`
(aus/an), die Integration zeigt das als `sensor.es_hp_pumpe_p0` (standardmäßig
deaktiviert). Der Wert „Wasser Durchflussmenge“ bzw. „Water flow rate“ in den
Echtzeitdaten am Display ist laut ES-Installationshandbuch (R32 V8 v3.1, Abschnitt
14.16) die **Ansteuerung der Pumpe in %**, „not actual flow rate“ – bei einer
„AC Pumpe“ also 100 oder 0. Einen Durchflussmesser hat die Anlage nicht, nur einen
Strömungsschalter (Fehler S02/S10/S03). P0 läuft je Betriebsart mit fester Stufe
(High/Middle/Low, nur bei PWM-Pumpe) und regelt nicht nach Last oder Spreizung.

`realimg.js` rechnet nichts um (`js.formatNumber(value, 1, false)`) — die
JSON-Werte sind exakt das, was das Schaubild anzeigt.

Ein zweiter Beleg für die Druckfelder fiel beim Stillstand ab: Steht der
Verdichter, gleichen sich `par22` und `par23` auf 0,1 genau an. Zwei
Temperaturen an verschiedenen Stellen des Kreises täten das nie.

Das zweite Schaubild (`1-2.jpg`, „Operation diagram II") zeigt die Hydraulik:
Pufferspeicher, zwei Mischventile, Brauchwasserspeicher, Plattentauscher. **An
keiner Stelle ein Durchflusszähler** — die Frage nach dem Volumenstrom ist damit
über alle Quellen hinweg gleich beantwortet.

### Stammdaten

`/a/amt/deviceList/listData` liefert sie ohne zusätzliche Abfrage mit:

| Feld | Inhalt |
|---|---|
| `devicetype` | Modell |
| `devicenum` | Seriennummer (bei diesem Gerät die des Außengeräts) |
| `note` | beide Seriennummern, `IG:` Innengerät, `AG:` Außengerät |
| `mac` | MAC der Steuerung |
| `firstruntime` | Inbetriebnahme |
| `warrantyperiod` | Garantieende |
| `office.officeName` | Installateur |
| `user.userName` | eingetragener Besitzer |

Installateur-Klartext und Artikelnummer stehen zusätzlich im Kopf von
`/a/amt/setdata/form`.
