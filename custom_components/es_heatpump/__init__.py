"""ES Heatpump integration for Home Assistant."""
from __future__ import annotations

import logging
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .backup_store import Sicherungsablage
from .const import (
    CONF_BACKUP_INTERVAL,
    CONF_ENABLE_WRITES,
    DEFAULT_ENABLE_WRITES,
    CONF_BACKUP_KEEP,
    CONF_SETTINGS_INTERVAL,
    DEFAULT_BACKUP_INTERVAL,
    DEFAULT_BACKUP_KEEP,
    DEFAULT_SETTINGS_INTERVAL,
    CALC_BETRIEBSART,
    CALC_COP,
    CALC_ELEC_POWER,
    CALC_SPREIZUNG,
    CALC_THERM_LEISTUNG,
    CONF_BASE_URL,
    CONF_DASHBOARD_DESIGN,
    CONF_HYDRAULIC_CARD,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_DASHBOARD_DESIGN,
    DEFAULT_HYDRAULIC_CARD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PARAMETER_SENSORS,
    PLATFORMS,
)
from .coordinator import ESHeatpumpCoordinator
from .dashboard import (
    async_check_origami_theme,
    async_install_dashboard,
    async_remove_dashboard,
)
from .analysis_card import (
    async_register_analysis_card,
    async_unregister_analysis_card,
)
from .hydraulic_card import async_register_card, async_unregister_card
from .plausibilitaet import cop_issue_id
from .services import async_entferne_dienste, async_registriere_dienste
from .settings_coordinator import ESHeatpumpSettingsCoordinator
from .websocket_api import async_registriere_websocket

_LOGGER = logging.getLogger(__name__)

# Passt auf unique_ids der Form "es_heatpump_<benutzer>_parNN".
#
# Das ``(?!.*_cfg_)`` ist nicht kosmetisch: Seit v3.0.0 gibt es zusaetzlich
# Konfigurations-Entities mit der unique_id "es_heatpump_<benutzer>_cfg_parNN".
# Ohne die Ausnahme haette der gierige ``(.+)``-Teil auch diese erfasst - die
# Aufraeumroutine haette dann bei JEDEM Start saemtliche Bedien-Entities
# geloescht, weil ihre setdata-Feldnummern natuerlich nicht in
# PARAMETER_SENSORS stehen (das ist der Messwert-Namensraum).
_UNIQUE_ID_RE = re.compile(rf"^{DOMAIN}_(?!.*_cfg_)(.+)_par(\d+)$")


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries to the current schema version.

    v1 → v2 (2026-05-18):
        No structural change in ``entry.data`` — the new optional fields
        ``power_entity`` and ``flow_rate`` are simply absent in legacy
        entries and read via ``.get()`` with a default.  We just bump the
        version stamp so HA knows the entry is compatible.
    """
    _LOGGER.info(
        "ES Heatpump: migrating config entry from v%s to v2", entry.version
    )
    if entry.version == 1:
        hass.config_entries.async_update_entry(entry, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up ES Heatpump from a config entry."""
    # Optionen vor Einrichtungsdaten - fuer ALLE Einstellungen, die der
    # Optionsdialog anbietet. Bis v4.0.0 las base_url nur entry.data; eine im
    # Abschnitt "Verbindung" geaenderte Portal-URL blieb wirkungslos.
    def _option(schluessel, standard):
        return entry.options.get(schluessel, entry.data.get(schluessel, standard))

    # Die HTTP-Sitzung (eigener Cookie-Speicher) legt der Koordinator selbst
    # an; da das hier im Kontext des Eintrags geschieht, loest Home Assistant
    # sie beim Entladen automatisch wieder.
    coordinator = ESHeatpumpCoordinator(
        hass=hass,
        config_entry=entry,
        source_mode=_option("source_mode", "cloud"),
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        base_url=_option(CONF_BASE_URL, DEFAULT_BASE_URL) or DEFAULT_BASE_URL,
        scan_interval=int(_option(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
    )

    coordinator.inputs = {**entry.data, **entry.options}
    coordinator.device_key = entry.data.get("device_key")
    local = coordinator.source_mode == "local"
    if coordinator.source_mode == "hybrid" and not coordinator.device_key:
        await coordinator.async_validate_credentials()
    await coordinator.async_config_entry_first_refresh()
    if not local and not entry.data.get("device_key"):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "device_key": coordinator.device_key}
        )

    # ── Konfigurationszugriff und Sicherungen (v3.0.0) ───────────────────
    # Eigener, langsamer Takt: Einstellungen aendern sich im Monatsrhythmus,
    # Messwerte im Sekundenrhythmus.

    ablage = Sicherungsablage(
        hass, entry.entry_id,
        behalten=int(_option(CONF_BACKUP_KEEP, DEFAULT_BACKUP_KEEP)),
    )
    await ablage.async_laden()

    version = await _async_integrationsversion(hass)
    settings_coordinator = ESHeatpumpSettingsCoordinator(
        hass=hass,
        api=coordinator,
        config_entry=entry,
        ablage=ablage,
        scan_interval=int(_option(CONF_SETTINGS_INTERVAL, DEFAULT_SETTINGS_INTERVAL)),
        backup_interval_h=int(_option(CONF_BACKUP_INTERVAL, DEFAULT_BACKUP_INTERVAL)),
        version=version,
        entry_id=entry.entry_id,
    )
    # Ein Fehlschlag hier darf die Messwerte nicht mitreissen: Wer die
    # Integration wegen der Temperaturen einsetzt, soll sie behalten, auch wenn
    # das Portal die Konfigurationsseite gerade nicht herausrueckt.
    try:
        if not local:
            await settings_coordinator.async_config_entry_first_refresh()
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning(
            "ES Heatpump: Konfiguration nicht lesbar (%s). Messwerte laufen "
            "weiter; Einstellungen und Sicherungen stehen erst nach einem "
            "erfolgreichen Abruf bereit.", err,
        )

    settings_coordinator.schreiben_erlaubt = not local and bool(
        _option(CONF_ENABLE_WRITES, DEFAULT_ENABLE_WRITES)
    )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "platforms": ["sensor", "binary_sensor"] if local else PLATFORMS,
        "api": coordinator,
        "settings": settings_coordinator,
        "ablage": ablage,
        "entry": entry,
        "version": version,
    }

    from datetime import timedelta
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.storage import Store
    settings_coordinator.timer_store = Store(hass, 1, f"{DOMAIN}.timer.{entry.entry_id}", private=True)
    settings_coordinator.timer = await settings_coordinator.timer_store.async_load() or None
    if settings_coordinator.schreiben_erlaubt:
        entry.async_on_unload(async_track_time_interval(
            hass, settings_coordinator.async_expire, timedelta(seconds=30)
        ))
    await async_registriere_dienste(hass)
    # Aenderungsverlauf fuer die Auswertungsseite (einmal je HA-Lauf)
    async_registriere_websocket(hass)

    # Forward to sensor platform first.  All entities (raw `parXX` from the
    # config registry + the three freshly-created calculated sensors) are
    # registered here before we rename them in one pass.
    await hass.config_entries.async_forward_entry_setups(entry, hass.data[DOMAIN][entry.entry_id]["platforms"])

    # ── Entity-registry migration ────────────────────────────────────────
    # Renames legacy ``sensor.es_warmepumpe_*`` IDs to ``sensor.es_hp_<slug>``
    # (raw parameters AND calculated sensors), and removes orphaned entities
    # for parameters we no longer expose.  Safe to run on every startup —
    # the rename is a no-op once IDs are already correct.
    if not entry.data.get("entity_namespace") and not entry.data.get("local_only"):
        await _async_migrate_entities(hass, entry)

    # ── Auto-install Lovelace dashboard ──────────────────────────────────
    design = _option(CONF_DASHBOARD_DESIGN, DEFAULT_DASHBOARD_DESIGN)
    hydraulik = bool(_option(CONF_HYDRAULIC_CARD, DEFAULT_HYDRAULIC_CARD))
    if hydraulik:
        # Ohne geladene Karte zeigte das Dashboard eine Fehlerkarte - dann
        # lieber ohne Schema.
        try:
            hydraulik = await async_register_card(hass)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("ES Heatpump: Hydraulik-Karte nicht ladbar: %s", err)
            hydraulik = False
    # Auswertungsseite: Karte unabhaengig von den Dashboard-Optionen laden,
    # damit sie auch in selbst gebauten Dashboards verfuegbar ist.
    try:
        await async_register_analysis_card(hass)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("ES Heatpump: Auswertungskarte nicht ladbar: %s", err)
    try:
        await async_install_dashboard(hass, design=design, hydraulik=hydraulik)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("ES Heatpump: dashboard install failed: %s", err)

    # Wird das Origami-Theme nachinstalliert und neu geladen, verschwindet der
    # Reparaturhinweis ohne Neustart.
    @callback
    def _themes_aktualisiert(_event: Event) -> None:
        async_check_origami_theme(hass, design)

    entry.async_on_unload(
        hass.bus.async_listen("themes_updated", _themes_aktualisiert)
    )

    # Reload when options change (e.g. scan interval, flow rate, power entity)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry (the dashboard stays, see async_remove_entry)."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, hass.data[DOMAIN][entry.entry_id]["platforms"])

    # Reparaturhinweis "COP unplausibel" (v4.1.0) gehoert zum laufenden
    # Eintrag; nach dem Neuladen meldet ihn der COP-Sensor bei Bedarf neu.
    ir.async_delete_issue(hass, DOMAIN, cop_issue_id(entry.entry_id))

    if unload_ok:
        ir.async_delete_issue(hass, DOMAIN, "monitor_"+entry.entry_id)
        bundle = hass.data[DOMAIN].pop(entry.entry_id)
        monitor = getattr(bundle.get("bilanz"), "monitor", None)
        if monitor:
            await monitor.flush()
        if not hass.data.get(DOMAIN):
            async_entferne_dienste(hass)
            async_unregister_card(hass)
            async_unregister_analysis_card(hass)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the dashboard when the last entry is deleted.

    Up to v3.1.0 this ran on every UNLOAD - including the reload after an
    options change.  The dashboard then got a new id in the index while
    Lovelace kept serving the old one from memory, so the change only showed
    after a restart.
    """
    andere = [
        e for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id
    ]
    if not andere:
        await async_remove_dashboard(hass)
    elif hass.data.get(DOMAIN):
        remaining = next(iter(hass.data[DOMAIN].values()))["entry"]
        await async_install_dashboard(
            hass, design=remaining.options.get(CONF_DASHBOARD_DESIGN, DEFAULT_DASHBOARD_DESIGN),
            hydraulik=remaining.options.get(CONF_HYDRAULIC_CARD, DEFAULT_HYDRAULIC_CARD)
        )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


# ─────────────────────────────────────────────────────────────────────────────
# Entity-ID migration
# ─────────────────────────────────────────────────────────────────────────────

async def _async_migrate_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """One-time renaming of legacy entity_ids to the new ``es_hp_*`` scheme.

    Strategy:
      1. For every parameter listed in ``PARAMETER_SENSORS``, look up the
         existing entity by ``unique_id`` and, if its ``entity_id`` doesn't
         match ``sensor.es_hp_<slug>``, rename it.  History and statistics
         move with the entity automatically.
      2. Find entities whose unique_id is ``es_heatpump_<user>_parNN`` for an
         NN that is NOT in ``PARAMETER_SENSORS`` (the orphaned ``par1`` …
         ``par100`` "Parameter parXX" leftovers from earlier plugin
         versions) and remove them.  These never carried useful data.
    """
    ent_reg = er.async_get(hass)

    # --- Step 1: rename ---------------------------------------------------
    for par_id, meta in PARAMETER_SENSORS.items():
        username = entry.data.get("entity_namespace") or entry.data.get(CONF_USERNAME)
        unique_id = f"{DOMAIN}_{username}_{par_id}"
        current_id = ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)
        if current_id is None:
            continue   # entity not yet created (will get correct id on first setup)

        target_id = f"sensor.es_hp_{meta['slug']}"
        if current_id == target_id:
            continue   # already migrated

        # Target id taken by an unrelated entity?
        clash = ent_reg.async_get(target_id)
        if clash is not None and clash.unique_id != unique_id:
            _LOGGER.warning(
                "ES Heatpump: cannot rename %s → %s (target already used by %s)",
                current_id, target_id, clash.unique_id,
            )
            continue

        _LOGGER.info("ES Heatpump: migrating %s → %s", current_id, target_id)
        ent_reg.async_update_entity(current_id, new_entity_id=target_id)

    # Also handle the three calculated sensors so their entity_ids are stable
    username = entry.data.get("entity_namespace") or entry.data.get(CONF_USERNAME)
    for calc_key, target_slug in (
        (CALC_SPREIZUNG, "es_hp_spreizung"),
        (CALC_THERM_LEISTUNG, "es_hp_thermische_leistung"),
        (CALC_COP, "es_hp_aktueller_cop"),
        (CALC_ELEC_POWER, "es_hp_leistung_elektrisch"),
        (CALC_BETRIEBSART, "es_hp_betriebsart"),
    ):
        unique_id = f"{DOMAIN}_{username}_{calc_key}"
        current_id = ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)
        if current_id is None:
            continue
        target_id = f"sensor.{target_slug}"
        if current_id == target_id:
            continue
        clash = ent_reg.async_get(target_id)
        if clash is not None and clash.unique_id != unique_id:
            continue
        _LOGGER.info("ES Heatpump: migrating %s → %s", current_id, target_id)
        ent_reg.async_update_entity(current_id, new_entity_id=target_id)

    # --- Step 2: remove orphaned parXX entities ---------------------------
    known_pars = set(PARAMETER_SENSORS.keys())
    removed = 0
    for ent in list(ent_reg.entities.values()):
        if ent.platform != DOMAIN:
            continue
        if ent.config_entry_id != entry.entry_id:
            continue
        if ent.domain != "sensor":
            continue   # number/select/switch/button gehoeren zur Konfiguration
        m = _UNIQUE_ID_RE.match(ent.unique_id or "")
        if m is None:
            continue
        par_id = f"par{m.group(2)}"
        if par_id in known_pars:
            continue
        _LOGGER.info(
            "ES Heatpump: removing obsolete entity %s (par %s no longer exposed)",
            ent.entity_id, par_id,
        )
        ent_reg.async_remove(ent.entity_id)
        removed += 1

    if removed:
        _LOGGER.info("ES Heatpump: removed %d obsolete parameter entities", removed)


async def _async_integrationsversion(hass: HomeAssistant) -> str:
    """Liest die Version aus dem Manifest - fuer die Sicherungen von Belang.

    Eine Sicherung soll spaeter sagen koennen, mit welcher Fassung der
    Integration sie entstanden ist. Wenn sich der Katalog der Parameter einmal
    aendert, ist das die einzige Spur, an der sich das nachvollziehen laesst.

    Ueber den Loader von Home Assistant, nicht ueber einen eigenen Dateizugriff:
    Letzterer waere ein blockierender Lesevorgang in der Ereignisschleife.
    """
    try:
        from homeassistant.loader import async_get_integration

        integration = await async_get_integration(hass, DOMAIN)
        return str(integration.version or "")
    except Exception:  # noqa: BLE001
        return ""
