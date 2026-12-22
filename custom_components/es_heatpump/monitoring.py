"""HA adapter for paired energy balances, seasonal comparisons and recommendations."""

from __future__ import annotations

import asyncio
import math
from statistics import median
from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .energy import ART_ELEKTRISCH, ART_THERMISCH, WARMWASSER, GESAMT, energie_in_kwh
from .performance import Performance, METRICS


class Monitor:
    def __init__(self, hass, entry, balance):
        self.hass = hass
        self.entry_id = entry.entry_id
        self.options = {**entry.data, **entry.options}
        self.balance = balance
        self.store = Store(hass, 1, f"{DOMAIN}.performance.{entry.entry_id}")
        self.values = {}
        self.attributes = {}
        self.entities = []
        self.pending = False
        self.issue = None
        self.signature = None
        self.changed = 0
        self.forecast = None
        self.next_weather = 0
        self.correction = None

    async def load(self):
        self.model = Performance(await self.store.async_load())

    async def _forecast(self, entity_id):
        """Cache the next hourly forecast without blocking a heat pump update."""
        try:
            async with asyncio.timeout(15):
                response = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": entity_id, "type": "hourly"},
                    blocking=True,
                    return_response=True,
                )
            now = dt_util.utcnow()
            for item in response[entity_id]["forecast"]:
                stamp = dt_util.parse_datetime(item["datetime"])
                if stamp and now < stamp <= now + timedelta(hours=2):
                    value = float(item["temperature"])
                    if math.isfinite(value):
                        self.forecast = (stamp.timestamp(), value)
                    break
        except Exception:
            # Weather data is optional. Leave the last forecast to expire.
            return

    async def flush(self):
        if self.pending:
            await self.store.async_save(self.model.db)
            self.pending = False

    def _save(self):
        self.pending = False
        return self.model.db

    def state(self, key):
        name = self.options.get(key)
        return self.hass.states.get(name) if name else None

    def read(self, key, unit):
        state = self.state(key)
        if state is None or state.attributes.get("unit_of_measurement") != unit:
            return None
        limit = {
            "pv_surplus": 300,
            "price_sensor": 7200,
            "forecast_sensor": 21600,
            "humidity_sensor": 3600,
        }[key]
        stamp = getattr(state, "last_reported", None) or state.last_updated
        if (dt_util.utcnow() - stamp).total_seconds() > limit:
            return None
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return None
        return value if math.isfinite(value) else None

    def update(self, t, mode, heat, flow, live):
        balance = self.balance
        api = balance.coordinator
        data = api.data
        now = dt_util.as_local(datetime.fromtimestamp(t, timezone.utc))
        day = now.date()
        sig = (
            api.source,
            *(data.get(k) for k in ("par4", "par5", "par7", "par15", "par20", "par24")),
        )
        if sig != self.signature:
            self.changed = t
            self.signature = sig
        age = int(t - self.changed)
        price = self.read("price_sensor", "EUR/kWh")
        if not self.options.get("price_sensor"):
            price = self.options.get("fixed_price")
        pv = self.read("pv_surplus", "W")
        forecast = self.read("forecast_sensor", "°C")
        humidity = self.read("humidity_sensor", "%")
        weather = self.state("weather_entity")
        if weather and weather.state not in ("unknown", "unavailable"):
            stamp = getattr(weather, "last_reported", None) or weather.last_updated
            if (
                not self.options.get("humidity_sensor")
                and t - stamp.timestamp() <= 7200
            ):
                try:
                    humidity = float(weather.attributes.get("humidity"))
                except (TypeError, ValueError):
                    humidity = None
            if (
                not self.options.get("forecast_sensor")
                and weather.attributes.get("temperature_unit") == "°C"
            ):
                if self.forecast and self.forecast[0] > t:
                    forecast = self.forecast[1]
                if t >= self.next_weather:
                    self.next_weather = t + 900
                    self.hass.async_create_task(self._forecast(weather.entity_id))
        if humidity is not None and not 0 <= humidity <= 100:
            humidity = None
        meter = self.state("heat_meter")
        gross = (
            energie_in_kwh(meter.state, meter.attributes.get("unit_of_measurement"))
            if meter
            else None
        )
        ref = self.options.get("reference_price", 0.30)
        power = balance._aktuelle_leistung_w()
        electric = None
        if balance.energy_entity:
            state = self.state("energy_entity")
            if state:
                electric = energie_in_kwh(
                    state.state, state.attributes.get("unit_of_measurement")
                )
        elif power is not None:
            electric = balance.zaehler[ART_ELEKTRISCH].summen[GESAMT]
        m = self.model
        boundary = m.db.get("change_day")
        if boundary and (day - dt_util.parse_date(boundary)).days > 7:
            boundary = None
        m.sample(
            t,
            day.isoformat(),
            mode,
            data,
            heat,
            flow,
            power,
            electric,
            price,
            ref,
            gross,
            bool(self.options.get("heat_meter")),
            humidity,
            boundary or (day - timedelta(days=7)).isoformat(),
            balance.verdichter.taktet(t),
            api.source,
            age,
            api.update_interval.total_seconds(),
        )
        history = m.db.get("daily_starts", [])
        threshold = max(6, 2 * median(history)) if len(history) >= 7 else 12
        if m.db["today"] > threshold:
            m.alerts.append("frequent_defrost")
        if any(b["az"] < a["az"] * 0.8 for a, b in m.comparison[1].values()):
            m.alerts.append("efficiency_drop")
        settings = self.hass.data[DOMAIN][self.entry_id]["settings"]
        target = (settings.data or {}).get("par55")
        if (
            mode == "Brauchwasser"
            and "long_dhw" in m.alerts
            and target
            and data.get("par7") is not None
            and 0 < data["par7"] < target - 3
        ):
            m.alerts.append("target_missed")
        if self.options.get("flow_entity") and live is None:
            m.alerts.append("flow_fallback")
        if api.source_mode == "hybrid" and api.source == "cloud":
            m.alerts.append("cloud_fallback")
        if self.options.get("price_sensor") and price is None:
            m.alerts.append("price_missing")
        if not self.pending:
            self.pending = True
            self.store.async_delay_save(self._save, 300)
        total = m.total
        change, bins = m.comparison
        window = "no_data"
        if pv is not None and pv >= self.options.get("pv_threshold", 2000):
            window = "solar"
        elif price is not None:
            window = (
                "cheap"
                if self.options.get("price_sensor") and price < ref
                else "regular"
            )
        elif pv is not None:
            window = "regular"
        if settings.timer and settings.timer["until"] < t:
            m.alerts.insert(0, "restore_pending")
        self.values = {
            "anlagenstatus": m.alerts[0] if m.alerts else "ok",
            "messwertalter": age,
            "abtauungen_heute": m.db["today"],
            "abtaudauer": total["minutes"],
            "abtauenergie": total["loss"],
            "abtaustrom": total["defrost_el"] if electric is not None else None,
            "waerme_netto": total["net"]
            if not self.options.get("heat_meter") or gross is not None
            else None,
            "arbeitszahl_netto": total["paired_heat"] / total["paired_el"]
            if total["paired_el"]
            else None,
            "heizvergleich": change,
            "stromkosten": total["cost"]
            if price is not None and electric is not None
            else None,
            "waermepreis": total["paired_cost"] / total["priced_heat"]
            if total["priced_heat"] > 0
            else None,
            "ladefenster": window,
        }
        kal = balance.kalibrierung.wert()
        dhw = balance.zaehler[ART_THERMISCH].summen[WARMWASSER]
        dhw_el = balance.zaehler[ART_ELEKTRISCH].summen[WARMWASSER]
        self.attributes = {
            "anlagenstatus": {
                "hinweise": m.alerts,
                "quelle": api.source,
                "entry_id": self.entry_id,
                "waermequelle": "meter"
                if self.options.get("heat_meter")
                else "estimated",
            },
            "heizvergleich": {
                "temperaturklassen": bins,
                "stichtag": m._day[1],
                "konfigurationswechsel": bool(boundary),
            },
            "abtauungen_heute": {
                "aussenfeuchte": humidity,
                "temperatur_feuchte": m.db.get("climate", {}),
                "warnschwelle": threshold,
            },
            "stromkosten": {
                key: round(total[key], 3)
                for key in ("reference", "dhw_cost", "heating_cost", "other_cost")
            },
            "ladefenster": {
                "timer_bis_unix": settings.timer["until"] if settings.timer else None,
                "prognose_c": forecast,
                "preis": price,
                "ueberschuss_w": pv,
            },
            "arbeitszahl_netto": {
                "ww_az_brutto": round(dhw / dhw_el, 2) if dhw_el else None,
                "ww_az_szenario": round(dhw / dhw_el * kal / balance._flow_dhw, 2)
                if dhw_el
                and kal
                and balance._flow_dhw
                and not balance._flow_entity
                and balance.kalibrier_modus == "aus"
                else None,
                "ww_faktor_zum_festwert": round(kal / balance._flow_dhw, 3)
                if kal and balance._flow_dhw
                else None,
            },
        }
        self._repair(m.alerts)
        self.publish()

    def _repair(self, alerts):
        from homeassistant.helpers import issue_registry as ir

        code = next(
            (
                x
                for x in ("restore_pending", "frozen", "power_mismatch", "low_spread")
                if x in alerts
            ),
            None,
        )
        if self.issue == code:
            return
        key = "monitor_" + self.entry_id
        if code:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                key,
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=f"monitor_{code}",
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, key)
        self.issue = code

    def gap(self):
        self.model.gap()
        self.values["anlagenstatus"] = "missing"
        self.attributes["anlagenstatus"] = {"hinweise": ["missing"]}
        self.values["ladefenster"] = "no_data"
        self.publish()

    def publish(self):
        for entity in self.entities:
            entity.async_write_ha_state()


class Metric(SensorEntity):
    _unrecorded_attributes = frozenset({'historie'})
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, monitor, device, namespace, slug):
        self.monitor = monitor
        self.slug = slug
        self._attr_device_info = device
        self._attr_translation_key = slug
        if slug in ("anlagenstatus", "ladefenster"):
            from .performance import ALERTS, WINDOWS

            self._attr_options = list(ALERTS if slug == "anlagenstatus" else WINDOWS)
        self._attr_unique_id = f"{DOMAIN}_{namespace}_{slug}"
        self.entity_id = f"sensor.es_hp_{slug}"
        (
            self._attr_native_unit_of_measurement,
            self._attr_state_class,
            self._attr_device_class,
        ) = METRICS[slug]
        if slug in ("anlagenstatus", "ladefenster"):
            self._attr_device_class = "enum"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.monitor.entities.append(self)
        self.async_on_remove(lambda: self.monitor.entities.remove(self))

    @property
    def native_value(self):
        value = self.monitor.values.get(self.slug)
        return round(value, 5) if isinstance(value, float) else value

    @property
    def extra_state_attributes(self):
        attrs = self.monitor.attributes.get(self.slug)
        if self.slug == "anlagenstatus" and self.monitor.correction and self.monitor.correction.report:
            return {**(attrs or {}), "historie": self.monitor.correction.report}
        return attrs
