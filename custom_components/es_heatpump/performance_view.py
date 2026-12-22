"""Generate one registry-resolved performance view per heat pump."""

from __future__ import annotations

from .const import DOMAIN, PARAMETER_SENSORS
from .performance import METRICS


def performance_view(entry, registry, number=1, multiple=False):
    namespace = entry.data.get("entity_namespace") or entry.data["username"]
    ids = {}
    for slug in METRICS:
        key = f"{DOMAIN}_{namespace}_{slug}"
        if eid := registry.async_get_entity_id("sensor", DOMAIN, key):
            ids[slug] = eid
    for par, meta in PARAMETER_SENSORS.items():
        key = f"{DOMAIN}_{namespace}_{par}"
        if eid := registry.async_get_entity_id("sensor", DOMAIN, key):
            ids[meta["slug"]] = eid
    for name, key in (("el", "calc_elec_power"), ("heat", "calc_therm_leistung"), ("cop", "calc_cop")):
        if eid := registry.async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_{namespace}_{key}"):
            ids[name] = eid
    cards = [{"type":"custom:es-heatpump-balance-card", "entities":ids, "entry_id":entry.entry_id}]


    def group(title, *keys):
        entities = [ids[k] for k in keys if k in ids]
        if entities:
            cards.append(
                {
                    "type": "entities",
                    "title": title,
                    "entities": entities,
                    "show_header_toggle": False,
                }
            )

    group(
        "Temperaturen und Messwerte",
        "anlagenstatus",
        "messwertalter",
        "vorlauf_tuo",
        "ruecklauf_tui",
        "aussentemp_ta",
        "raumtemperatur",
        "warmwasser_tw",
    )
    group(
        "Abtauen und Nutzwärme",
        "abtauungen_heute",
        "abtaudauer",
        "abtauenergie",
        "abtaustrom",
        "waerme_netto",
        "arbeitszahl_netto",
    )
    group(
        "Strom und Warmwasser ab V5",
        "ladefenster",
        "stromkosten",
        "waermepreis",
        "heizvergleich",
    )
    if comparison := ids.get("heizvergleich"):
        cards.append(
            {
                "type": "markdown",
                "title": "Heizkurve im Vergleich",
                "content": """
{% set rows = state_attr('ENTITY','temperaturklassen') or {} %}
{% if rows %}
Stichtag {{ state_attr('ENTITY','stichtag') }} · vorher → nachher

Außen ab | Vorlauf °C | Raum °C | AZ | Strom kW
---|---|---|---|---
{% for key, pair in rows.items() -%}
{{ key }} °C | {{ pair[0].vorlauf }} → {{ pair[1].vorlauf }} | {{ pair[0].raum or '–' }} → {{ pair[1].raum or '–' }} | {{ pair[0].az }} → {{ pair[1].az }} | {{ pair[0].kw }} → {{ pair[1].kw }}
{% endfor %}

Vergleiche bei ähnlicher Raumtemperatur. Höherer Vorlauf bei sinkender Arbeitszahl ist ein Anlass, die Heizkurve zu prüfen.
{% else %}
Noch keine gemeinsamen Außen­temperaturbereiche mit je einer Stunde Heizbetrieb. Der Vergleich nutzt abgeschlossene Tage.
{% endif %}
""".replace("ENTITY", comparison),
            }
        )
    if defrost := ids.get("abtauungen_heute"):
        cards.append(
            {
                "type": "markdown",
                "title": "Abtaustarts nach Wetter",
                "content": """
{% set bins = state_attr('ENTITY','temperatur_feuchte') or {} %}
{% if bins %}
Außen ab °C / Feuchte ab % · Anzahl seit Einrichtung

{% for key, n in bins.items() %}
**{{ key }}** {{ '▰' * ([n,20] | min) }} {{ n }}
{% endfor %}
{% else %}
Für die Auswertung werden Außentemperatur, Feuchte und ein Abtaustart benötigt.
{% endif %}
""".replace("ENTITY", defrost),
            }
        )
    if multiple:
        cards.append(
            {"type": "custom:es-heatpump-analysis-card", "entry_id": entry.entry_id}
        )
    return {
        "title": entry.title if multiple else "Bilanz",
        "icon": "mdi:chart-line",
        "path": f"bilanz-{number}",
        "cards": cards,
    }
