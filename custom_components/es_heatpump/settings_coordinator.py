"""Eigener Abruftakt fuer die Konfiguration - und der automatische Sicherungslauf.

Warum getrennt vom Messwert-Koordinator: Messwerte aendern sich im
Sekundentakt, Einstellungen im Monatstakt. Die Konfiguration alle 60 Sekunden
abzurufen wuerde das Portal 1440-mal am Tag fuer nichts belasten und die
Sitzung unnoetig strapazieren. Voreinstellung ist deshalb ein Abruf alle 15
Minuten - schnell genug, dass eine Aenderung an der Bedieneinheit binnen einer
Viertelstunde in Home Assistant sichtbar wird.

Der Koordinator ist zugleich die Stelle, an der der automatische Sicherungslauf
haengt: Nach jedem erfolgreichen Abruf wird geprueft, ob sich etwas geaendert
hat, und nur dann eine neue Sicherung angelegt. Damit dokumentiert die
Sicherungsliste **Aenderungen**, nicht den Kalender - auch eine, die jemand an
der Bedieneinheit im Heizungskeller vorgenommen hat.
"""

from __future__ import annotations

import asyncio
import inspect
import time
import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .backup import (
    ANLASS_AUTOMATISCH,
    ANLASS_VOR_SCHREIBEN,
    aenderungen_fuer_ereignis,
    pruefe_stand,
    vergleiche,
)
from .backup_store import Sicherungsablage
from .const import DOMAIN, EVENT_EINSTELLUNG_GEAENDERT
from .coordinator import ESHeatpumpCoordinator

_LOGGER = logging.getLogger(__name__)


class ESHeatpumpSettingsCoordinator(DataUpdateCoordinator[dict[str, float]]):
    """Haelt den Konfigurationsstand aktuell und sichert ihn bei Aenderung."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: ESHeatpumpCoordinator,
        ablage: Sicherungsablage,
        scan_interval: int,
        backup_interval_h: int,
        version: str,
        entry_id: str = "",
        config_entry=None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            **(
                {"config_entry": config_entry}
                if "config_entry"
                in inspect.signature(DataUpdateCoordinator.__init__).parameters
                else {}
            ),
            name=f"{DOMAIN}_settings",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api = api
        self._lock = asyncio.Lock()
        self.timer = None
        self.ablage = ablage
        self._backup_interval = timedelta(hours=max(1, backup_interval_h))
        self._version = version
        # Die Sperre gilt auch direkt vor dem Schreiben.
        self.schreiben_erlaubt = False
        self._entry_id = entry_id
        # Letzter vom Portal gelesener Stand für Änderungsereignisse.
        self._letzter_stand: dict[str, float] | None = None

    async def _async_update_data(self) -> dict[str, float]:
        async with self._lock:
            return await self._poll()

    async def _poll(self) -> dict[str, float]:
        try:
            werte = await self.api.async_lies_konfiguration()
        except (UpdateFailed, ConfigEntryAuthFailed):
            # Abgelehnte Zugangsdaten nicht in UpdateFailed verpacken - sonst
            # startet Home Assistant keine erneute Anmeldung.
            raise
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"Konfiguration nicht lesbar: {err}") from err

        # Portal-Aussetzer (fast alle Werte 0) gar nicht erst uebernehmen: Die
        # Entities behalten den vorherigen Stand, es entsteht keine Sicherung
        # und keine "Aenderung erkannt"; der naechste Abruf holt den echten.
        await self.ablage.async_laden()
        bezug = self.data or (
            self.ablage.neueste_gueltige.pars if self.ablage.neueste_gueltige else None
        )
        fehler = pruefe_stand(werte, bezug)
        if fehler:
            _LOGGER.warning(
                "ES Heatpump: Portal lieferte einen unplausiblen Konfigurationsstand "
                "(%s) - verworfen, es gilt weiter der vorherige Stand",
                fehler,
            )
            raise UpdateFailed(f"Unplausibler Konfigurationsstand vom Portal: {fehler}")

        # Stammdaten-Kopf einmalig nachladen (Installateur, Artikelnummer)
        await self.api.async_lies_stammdaten_kopf()

        await self._pruefe_sicherung(werte)
        self._melde_aenderungen(werte)
        return werte

    def _melde_aenderungen(self, werte: dict[str, float]) -> None:
        """Feuert ``es_heatpump_einstellung_geaendert`` bei jeder erkannten Aenderung (v4.1.0).

        Nicht beim ersten Abruf nach dem Start (kein Bezug - das ist keine
        Aenderung) und nie fuer Portal-Aussetzer: Die hat ``pruefe_stand``
        oben bereits verworfen, bevor es hier ankommt. Gemeldet wird alles,
        was sich gegenueber dem vorigen gueltigen Abruf unterscheidet - an der
        Bedieneinheit, in der Portal-App oder aus Home Assistant heraus.
        """
        vorher = self._letzter_stand
        self._letzter_stand = dict(werte)
        aenderungen = aenderungen_fuer_ereignis(vorher, werte)
        if not aenderungen:
            return
        bundle = getattr(self.hass, "data", {}).get(DOMAIN, {}).get(self._entry_id, {})
        monitor = getattr(bundle.get("bilanz"), "monitor", None)
        if monitor:
            monitor.model.db["change_day"] = dt_util.now().date().isoformat()
        self.hass.bus.async_fire(
            EVENT_EINSTELLUNG_GEAENDERT,
            {
                "entry_id": self._entry_id,
                "zeitpunkt": dt_util.now().isoformat(),
                "aenderungen": aenderungen,
            },
        )

    async def _pruefe_sicherung(self, werte: dict[str, float]) -> None:
        """Legt eine Sicherung an, wenn es etwas zu sichern gibt.

        Zwei Ausloeser, und beide sind gewollt:

        * **Aenderung** - unabhaengig davon, wann zuletzt gesichert wurde. Wer
          an der Bedieneinheit etwas verstellt, soll das binnen einer
          Viertelstunde in der Sicherungsliste wiederfinden.
        * **Zeitablauf** - auch ohne Aenderung, damit die Liste nicht nach
          Monaten Stillstand mit einem einzigen Eintrag dasteht und man am
          Datum ablesen kann, dass wirklich nichts passiert ist.
        """
        await self.ablage.async_laden()
        # Vergleich gegen den letzten gueltigen Stand - ein frueher
        # gespeicherter Aussetzer ist kein Massstab
        neueste = self.ablage.neueste_gueltige
        stammdaten = self.api.stammdaten.als_dict()

        if neueste is None:
            await self.ablage.async_erstelle(
                werte,
                stammdaten,
                grund="Erster gesicherter Stand nach Einrichtung der Integration.",
                version=self._version,
            )
            return

        from .backup import pruefsumme_von

        geaendert = pruefsumme_von(werte) != neueste.pruefsumme
        if geaendert:
            abweichungen = vergleiche(neueste.pars, werte)
            benannt = [a for a in abweichungen if a.bekannt]
            beschreibung = "; ".join(
                f"{a.name}: {a.vorher} → {a.nachher}" for a in benannt[:5]
            )
            if len(benannt) > 5:
                beschreibung += f" (und {len(benannt) - 5} weitere)"
            if not benannt:
                beschreibung = (
                    f"{len(abweichungen)} Werte ohne Katalogeintrag geaendert"
                )
            sicherung = await self.ablage.async_erstelle(
                werte,
                stammdaten,
                anlass=ANLASS_AUTOMATISCH,
                label="Änderung erkannt",
                grund=beschreibung,
                version=self._version,
            )
            if sicherung:
                _LOGGER.info(
                    "ES Heatpump: Konfigurationsänderung gesichert (%s): %s",
                    sicherung.id,
                    beschreibung,
                )
            return

        # Nichts geaendert - nur nach Ablauf des Taktes eine Marke setzen
        try:
            letzte = dt_util.parse_datetime(neueste.zeitpunkt)
        except (TypeError, ValueError):
            letzte = None
        if letzte is None or (dt_util.now() - letzte) >= self._backup_interval:
            await self.ablage.async_erstelle(
                werte,
                stammdaten,
                anlass=ANLASS_AUTOMATISCH,
                label="Turnusmäßig",
                grund="Unverändert seit der letzten Sicherung.",
                version=self._version,
                nur_bei_aenderung=False,
            )

    # ------------------------------------------------------------------
    # Schreiben
    # ------------------------------------------------------------------

    async def _frisch(self) -> dict[str, float]:
        if self.api.source_mode == "local":
            raise HomeAssistantError("Lokale Messung hat keine Portal-Konfiguration.")
        try:
            stand = await self.api.async_lies_konfiguration()
        except (UpdateFailed, ConfigEntryAuthFailed) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="konfiguration_unbekannt"
            ) from err
        bezug = self.ablage.neueste_gueltige
        alt = self.data or (bezug.pars if bezug else {})
        if (
            not stand.get("par2")
            or pruefe_stand(stand, alt)
            or not stand.keys() >= alt.keys()
        ):
            raise HomeAssistantError("Unvollständiger oder unplausibler Stand.")
        return stand

    async def async_sichern(self, **kwargs):
        async with self._lock:
            stand = await self._frisch()
            return await self.ablage.async_erstelle(
                stand, self.api.stammdaten.als_dict(), version=self._version, **kwargs
            )

    async def _schreibe(self, par: str, wert: int) -> None:
        if not self.schreiben_erlaubt or not self.api._setdata_id:
            raise HomeAssistantError("Schreibfreigabe oder Satzkennung fehlt.")
        await self.api.async_schreibe_konfiguration(par, wert)
        for pause in (0, 1, 3):
            if pause:
                await asyncio.sleep(pause)
            stand = await self._frisch()
            if stand.get(par) == wert:
                self._melde_aenderungen(stand)
                self.async_set_updated_data(stand)
                return
        raise HomeAssistantError(f"{par} vom Portal nicht bestätigt, Stand prüfen.")

    async def async_setze(self, par: str, wert: int) -> None:
        async with self._lock:
            await self._set_locked(par, wert)

    async def _set_locked(self, par, wert, stand=None):
        if not self.schreiben_erlaubt:
            raise HomeAssistantError("Schreibzugriff gesperrt.")
        stand = stand or await self._frisch()
        if par not in stand:
            raise HomeAssistantError(f"{par} fehlt in der Anlage.")
        if stand[par] == wert:
            self.async_set_updated_data(stand)
            return
        vorher = await self.ablage.async_erstelle(
            stand,
            self.api.stammdaten.als_dict(),
            anlass=ANLASS_VOR_SCHREIBEN,
            label=f"vor Änderung von {par}",
            grund=f"Vor Änderung von {par} auf {wert}.",
            version=self._version,
        )
        if vorher is None:
            raise HomeAssistantError("Sicherung fehlgeschlagen.")
        try:
            await self._schreibe(par, wert)
        except Exception:
            self.hass.async_create_task(self.async_request_refresh())
            raise

    async def async_restore(self, kennung: str, probelauf: bool):
        async with self._lock:
            stand = await self._frisch()
            ziel = self.ablage.hole(kennung)
            if not stand.keys() >= ziel.pars.keys():
                raise HomeAssistantError(
                    "Parameter des Zielstands fehlen in der Anlage."
                )
            return await self.ablage.async_wiederherstellen(
                kennung,
                stand,
                self._schreibe,
                self.api.stammdaten.als_dict(),
                probelauf=probelauf,
                version=self._version,
            )

    async def async_temporary(self, target: int, minutes: int):
        """One persistent, conditional DHW override per device."""
        from .settings import SETTINGS

        async with self._lock:
            if not self.schreiben_erlaubt or self.timer:
                raise HomeAssistantError(
                    "Schreibsperre oder laufender Warmwasser-Timer."
                )
            stand = await self._frisch()
            old = stand.get("par55")
            if old is None or old != SETTINGS["par55"].validate(old) or old >= target:
                raise HomeAssistantError(
                    "Ausgangswert fehlt, ist ungültig oder mindestens so hoch wie das Ziel."
                )
            timer = {
                "old": int(old),
                "target": target,
                "until": time.time() + minutes * 60,
                "device": self.api.device_key,
            }
            await self.timer_store.async_save(timer)
            if await self.timer_store.async_load() != timer:
                raise HomeAssistantError("Warmwasser-Timer nicht gespeichert.")
            self.timer = timer
            await self._set_locked("par55", target, stand)
            return timer["until"]

    async def async_expire(self, _now=None):
        if (
            not self.timer
            or not self.schreiben_erlaubt
            or time.time() < self.timer["until"]
        ):
            return
        async with self._lock:
            timer = self.timer
            if (
                not timer
                or timer["device"] != self.api.device_key
                or time.time() < timer["until"]
            ):
                return
            stand = await self._frisch()
            if "par55" not in stand:
                raise HomeAssistantError(
                    "Warmwasser-Sollwert fehlt, Rückstellung ausstehend."
                )
            if stand["par55"] == timer["target"]:
                await self._set_locked("par55", timer["old"], stand)
            await self.timer_store.async_save({})
            self.timer = None
