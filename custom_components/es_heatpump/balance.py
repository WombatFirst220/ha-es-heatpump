"""Shared per-device energy measurement and listener lifecycle."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .coordinator import ESHeatpumpCoordinator
from .mode import resolve_betriebsart as _resolve_betriebsart
from .flow import flow_from_entity
from .kalibrierung import (
    KALIBRIERUNG_AUS,
    LadungsKalibrierung,
    wirksame_volumenstroeme,
)
from .energy import (
    ART_ELEKTRISCH,
    ART_THERMISCH,
    MAX_LUECKE_ELEKTRISCH_S,
    MAX_LUECKE_THERMISCH_S,
    MAX_LUECKE_VERDICHTER_S,
    METHODE_LINKS,
    METHODE_TRAPEZ,
    EnergieZaehler,
    VerdichterZaehler,
    ZaehlerstandFolger,
    energie_in_kwh,
    kategorie_von,
    leistung_in_w,
    thermische_leistung_w,
    verdichter_steht,
)


def _live_flow(
    hass: HomeAssistant, flow_entity: str | None
) -> tuple[float | None, str]:
    """Read the optional live flow sensor, converted to m³/h."""
    if not flow_entity:
        return None, "keine Volumenstrom-Entity konfiguriert"
    return flow_from_entity(hass.states.get(flow_entity))


# Takt, in dem die elektrische Leistung auch ohne Zustandsaenderung
# fortgeschrieben wird. Ein Shelly meldet bei gleichbleibender Last mitunter
# minutenlang nichts - ohne Takt fiele so ein Intervall unter die Lueckenregel.
_TAKT_ELEKTRISCH = timedelta(minutes=1)

# Mindestabstand zwischen zwei Zustandsschreibungen der elektrischen Zaehler.
# Ein Shelly meldet mitunter jede Sekunde; jede Meldung als drei neue Zustaende
# in den Recorder zu schreiben, blaehte die Datenbank auf. Gerechnet wird
# trotzdem bei jeder Meldung - nur das Schreiben wird gebuendelt, der Takt oben
# holt Liegengebliebenes spaetestens nach einer Minute nach.
_MIN_SCHREIBABSTAND_ELEKTRISCH_S = 55.0


class EnergieBilanz:
    """Haelt die Zaehler einer Anlage und versorgt sie mit Messpunkten."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ESHeatpumpCoordinator,
        power_entity: str | None,
        mode_source: str | None,
        dhw_margin_k: float,
        flow_heating: float,
        flow_dhw: float,
        flow_entity: str | None,
        energy_entity: str | None = None,
        speicher_l: float = 0.0,
        kalibrier_modus: str = KALIBRIERUNG_AUS,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.monitor = None
        self._source = None
        self.power_entity = power_entity
        # Stromzaehler (kWh, v4.0.1): Ist er gesetzt, schreiben dessen
        # Zaehlerstands-Zuwaechse die elektrischen Zaehler fort, und die
        # Leistung wird dafuer nicht mehr integriert.
        self.energy_entity = energy_entity
        self._mode_source = mode_source
        self._dhw_margin_k = dhw_margin_k
        self._flow_heating = flow_heating
        self._flow_dhw = flow_dhw
        self._flow_entity = flow_entity
        # Volumenstrom aus Warmwasser-Ladungen (v4.2.0), siehe kalibrierung.py
        self.kalibrierung = LadungsKalibrierung(speicher_l)
        self.kalibrier_modus = kalibrier_modus
        self.zaehler: dict[str, EnergieZaehler] = {
            # Der Zustand der Strommess-Entity gilt, bis er sich aendert
            ART_ELEKTRISCH: EnergieZaehler(MAX_LUECKE_ELEKTRISCH_S, METHODE_LINKS),
            # Portalwerte sind Stichproben eines stetigen Verlaufs
            ART_THERMISCH: EnergieZaehler(MAX_LUECKE_THERMISCH_S, METHODE_TRAPEZ),
        }
        self.verdichter = VerdichterZaehler(MAX_LUECKE_VERDICHTER_S)
        self.folger = ZaehlerstandFolger(self.zaehler[ART_ELEKTRISCH])
        # Zaehler-Sensoren und der Binaersensor "takten" (v4.1.0)
        self._entities: list[Any] = []
        self._zuletzt_geschrieben: dict[str, float] = {}
        self._ausstehend = False

    def volumenstroeme(self) -> tuple[float, float]:
        """Wirksame Volumenstroeme (Heizen, Warmwasser) in m³/h."""
        return wirksame_volumenstroeme(
            self.kalibrier_modus,
            self._flow_heating,
            self._flow_dhw,
            self.kalibrierung.wert(),
        )

    @property
    def elektrisch_quelle(self) -> str | None:
        """Entity, aus der die elektrischen Zaehler gespeist werden."""
        return self.energy_entity or self.power_entity

    # -- Entities ------------------------------------------------------
    def anmelden(self, entity: Any) -> None:
        self._entities.append(entity)

    def abmelden(self, entity: Any) -> None:
        if entity in self._entities:
            self._entities.remove(entity)

    @callback
    def _schreibe(self, nur_art: str | None = None) -> None:
        for entity in self._entities:
            if nur_art is not None and getattr(entity, "art", None) != nur_art:
                continue
            if entity.hass is not None:
                entity.async_write_ha_state()

    # -- Messpunkte ----------------------------------------------------
    def _portal_aktuell(self) -> bool:
        """True, solange der letzte Portalabruf erfolgreich war und Daten vorliegen."""
        return bool(
            self.coordinator.last_update_success
            and self.coordinator.data
            and (not self.monitor or "frozen" not in self.monitor.model.alerts)
        )

    def _betriebsart(self) -> str:
        return _resolve_betriebsart(
            self.hass, self._mode_source, self.coordinator.data, self._dhw_margin_k
        )[0]

    def _kategorie(self) -> str | None:
        """Teilzaehler der Betriebsart, oder None bei fehlendem/veraltetem Portalabruf."""
        if not self._portal_aktuell():
            return None
        return kategorie_von(self._betriebsart())

    def _standby(self) -> bool:
        """Verdichter steht (par20 == 0) laut aktuellem Portalabruf."""
        if not self._portal_aktuell():
            return False
        return verdichter_steht(self.coordinator.data.get("par20"))

    def _aktuelle_leistung_w(self) -> float | None:
        if not self.power_entity:
            return None
        state = self.hass.states.get(self.power_entity)
        if state is None:
            return None
        return leistung_in_w(state.state, state.attributes.get("unit_of_measurement"))

    @staticmethod
    def _jetzt() -> float:
        return dt_util.utcnow().timestamp()

    def jetzt(self) -> float:
        """Zeitbasis der Zaehler (Sekunden), auch fuer die Takt-Erkennung."""
        return self._jetzt()

    @callback
    def _elektrisch_messen(self) -> None:
        jetzt = self._jetzt()
        kategorie = self._kategorie()
        standby = self._standby()
        leistung = self._aktuelle_leistung_w()
        if self.energy_entity:
            state = self.hass.states.get(self.energy_entity)
            stand = None
            if state is not None:
                stand = energie_in_kwh(
                    state.state, state.attributes.get("unit_of_measurement")
                )
            kwh = self.folger.messpunkt(
                jetzt, stand, kategorie, standby, leistung_w=leistung
            )
        else:
            kwh = self.zaehler[ART_ELEKTRISCH].messpunkt(
                jetzt, leistung, kategorie, standby
            )
        if kwh > 0:
            self._ausstehend = True
        if not self._ausstehend:
            return
        zuletzt = self._zuletzt_geschrieben.get(ART_ELEKTRISCH)
        if (
            zuletzt is not None
            and 0 <= jetzt - zuletzt < _MIN_SCHREIBABSTAND_ELEKTRISCH_S
        ):
            return
        self._zuletzt_geschrieben[ART_ELEKTRISCH] = jetzt
        self._ausstehend = False
        self._schreibe(ART_ELEKTRISCH)

    @callback
    def _bei_leistungsaenderung(self, _event: Event) -> None:
        self._elektrisch_messen()

    @callback
    def _bei_takt(self, _now) -> None:
        self._elektrisch_messen()

    @callback
    def _bei_abruf(self) -> None:
        """Nach jedem Portalabruf: thermische Energie und Verdichter."""
        if not self.coordinator.last_update_success or not self.coordinator.data:
            if self.monitor:
                self.monitor.gap()
            self.zaehler[ART_THERMISCH].messpunkt(self._jetzt(), None)
            return
        data = self.coordinator.data
        t = self._jetzt()
        if self._source != self.coordinator.source:
            self._source = self.coordinator.source
            self.kalibrierung.quellenwechsel()
            self.zaehler[ART_THERMISCH].messpunkt(t, None)
        modus = self._betriebsart()
        # Kalibrierung zuerst: eine gerade gewertete Ladung gilt schon fuer
        # diesen Messpunkt
        if self.kalibrierung.messpunkt(t, modus, data):
            self._schreibe("kalibrierung")
        heizen, warmwasser = self.volumenstroeme()
        live, _ = _live_flow(self.hass, self._flow_entity)
        leistung = thermische_leistung_w(data, modus, heizen, warmwasser, live)
        kwh = self.zaehler[ART_THERMISCH].messpunkt(t, leistung, kategorie_von(modus))
        verdichter = self.verdichter.messpunkt(t, data.get("par20"))
        if self.monitor:
            flow = (
                live
                if live is not None
                else warmwasser
                if modus == "Brauchwasser"
                else heizen
            )
            self.monitor.update(t, modus, leistung, flow, live)
        if kwh > 0:
            self._schreibe(ART_THERMISCH)
        if verdichter:
            self._schreibe("verdichter")
        # Takt-Erkennung: nach JEDEM Abruf, weil Starts aus dem Stunden-Fenster
        # herausfallen, ohne dass sich am Verdichter etwas aendert. Erst nach
        # dem Zaehler, damit der Binaersensor den neuen Stand zeigt.
        self._schreibe("takt")

    @callback
    def async_starte(self):
        """Startet die Beobachtung; liefert die Abmeldefunktion."""
        abmelden = [self.coordinator.async_add_listener(self._bei_abruf)]
        quelle = self.elektrisch_quelle
        if quelle:
            abmelden.append(
                async_track_state_change_event(
                    self.hass, [quelle], self._bei_leistungsaenderung
                )
            )
            abmelden.append(
                async_track_time_interval(self.hass, self._bei_takt, _TAKT_ELEKTRISCH)
            )
            self._elektrisch_messen()

        @callback
        def _stopp() -> None:
            for fn in abmelden:
                fn()

        return _stopp
