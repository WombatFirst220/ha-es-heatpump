"""Opt-in reconstruction of an omitted load on a separate, import-only meter."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import logging
from math import isclose, isfinite

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, CONF_ENERGY_ENTITY

_LOGGER = logging.getLogger(__name__)
SERVICE = "historie"
SCHEMA = vol.Schema(
    {
        vol.Optional("eintrag"): cv.string,
        vol.Required("modus"): vol.In(
            ["preview", "apply", "status", "pause", "resume"]
        ),
        vol.Optional("phase"): cv.entity_id,
        vol.Optional("start"): cv.string,
        vol.Optional("ende"): cv.string,
        vol.Optional("fehlmenge"): vol.All(
            vol.Coerce(float), vol.Range(min=0.000001, max=1e7)
        ),
        vol.Optional("teilmenge", default=0): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=100)
        ),
        vol.Optional("preis"): vol.All(vol.Coerce(float), vol.Range(min=0, max=10)),
    }
)


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc)


def hour(s):
    d = dt_util.parse_datetime(s)
    if not d or d.tzinfo is None or d.timestamp() % 3600:
        raise ServiceValidationError(
            "ISO 8601 mit UTC-Offset zur vollen Stunde erforderlich"
        )
    return int(d.timestamp())


def finite(value):
    return isinstance(value, (int, float)) and isfinite(value)


def reconstruct(cfg, base, phase, heat, state, zone):
    """Use hourly UTC intervals. Never alter source rows or invent missing hours."""
    state = deepcopy(state)
    end = cfg["end"]
    if not state:
        old = [t for t in sorted(base) if cfg["begin"] <= t < end]
        if not old or old[0] != cfg["begin"] or old[-1] != end - 3600:
            raise ValueError("Anfangs- oder Endstunde fehlt")
        if any(not finite(phase.get(t)) or phase[t] > 0 for t in old):
            raise ValueError("Fehlende oder positive Phasenleistung")
        weight = sum(-phase[t] / 1000 for t in old)
        factor = (cfg["missing"] - cfg["part"]) / weight if weight else 0
        if not finite(factor) or not 0.95 <= factor <= 1.05:
            raise ValueError("Abweichung zwischen Zähler und Stundenwerten über 5 %")
        state = {
            "factor": factor,
            "last": cfg["begin"] - 3600,
            "sum": 0.0,
            "added": 0.0,
            "raw": 0.0,
            "hours": 0,
            "gaps": 0,
            "periods": {},
        }
    rows = []
    for t, kwh in sorted(base.items()):
        if t <= state["last"]:
            continue
        if not finite(kwh) or kwh < 0:
            raise ValueError("Ungültige Änderung des Bezugszählers")
        if t < end:
            add = -phase[t] / 1000 * state["factor"]
        elif state["last"] < end:
            if cfg["part"] and t != end:
                raise ValueError("Umstellungsstunde fehlt")
            add = cfg["part"]
        else:
            add = 0
        state["gaps"] += (t - state["last"]) // 3600 - 1
        state["last"] = t
        state["hours"] += 1
        state["raw"] += kwh
        state["added"] += add
        total = kwh + add
        state["sum"] += total
        rows.append({"start": utc(t), "state": total, "sum": state["sum"]})
        stamp = utc(t).astimezone(zone)
        for key in (stamp.strftime("%Y"), stamp.strftime("%Y-%m"), "total"):
            p = state["periods"].setdefault(
                key, dict(kwh=0.0, extra=0.0, heat=0.0, paired=0.0, hours=0, matched=0)
            )
            p["hours"] += 1
            p["kwh"] += total
            p["extra"] += add
            # Exclude the first, potentially partial hour of heat measurement.
            if finite(heat.get(t)) and heat[t] >= 0 and t - 3600 in heat:
                p["heat"] += heat[t]
                p["paired"] += total
                p["matched"] += 1
    return state, rows


def summary(cfg, state):
    report = {}
    for key, p in state["periods"].items():
        report[key] = {
            **{k: round(v, 4) for k, v in p.items()},
            "eur": round(p["kwh"] * cfg["price"], 2)
            if cfg["price"] is not None
            else None,
            "az": round(p["heat"] / p["paired"], 3) if p["paired"] else None,
        }
    return {
        "statistic_id": cfg["target"],
        "first": utc(cfg["begin"]).isoformat(),
        "until": utc(state["last"] + 3600).isoformat(),
        "price": cfg["price"],
        "raw": round(state["raw"], 5),
        "added": round(state["added"], 5),
        "pending": round(cfg["missing"] - state["added"], 5),
        "factor": round(state["factor"], 8),
        "gaps": state["gaps"],
        "periods": report,
    }


def read(hass, cfg, state, stop, zone):
    from homeassistant.components.recorder.statistics import (
        statistics_during_period,
        get_metadata,
    )

    begin = state.get("last", cfg["begin"] - 3600) + 3600
    ids = {cfg["meter"], cfg["heat"]}
    if not state:
        ids.add(cfg["phase"])
    meta = get_metadata(hass, statistic_ids=ids)
    for key in ids:
        if key == cfg["heat"] and key not in meta:
            continue
        expected = "W" if key == cfg["phase"] else "kWh"
        if key not in meta or meta[key][1]["unit_of_measurement"] != expected:
            raise ValueError(f"{key} benötigt Statistik in {expected}")
    result = statistics_during_period(
        hass,
        utc(begin - 3600),
        stop,
        ids,
        "hour",
        {"energy": "kWh", "power": "W"},
        {"change", "mean"},
    )

    def index(key, col):
        return {int(row["start"]): row.get(col) for row in result.get(cfg[key], [])}

    return reconstruct(
        cfg,
        index("meter", "change"),
        index("phase", "mean"),
        index("heat", "change"),
        state,
        zone,
    )


class Correction:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.store = Store(
            hass, 1, f"{DOMAIN}.correction.{entry.entry_id}", private=True
        )
        self.lock = asyncio.Lock()
        self.data = {}
        self.cancel = None
        self.report = None
        self.closed = False

    async def load(self):
        self.data = await self.store.async_load() or {}
        self.schedule()
        self.entry.async_on_unload(self.close)

    def close(self):
        self.closed = True
        self.unschedule()

    def unschedule(self):
        if self.cancel:
            self.cancel()
            self.cancel = None

    def schedule(self):
        self.unschedule()
        if not self.closed and self.data and not self.data["paused"]:
            self.report = summary(self.data["cfg"], self.data["state"])
            self.cancel = async_track_time_interval(
                self.hass, self.refresh, timedelta(minutes=20)
            )
        else:
            self.report = None

    async def refresh(self, now):
        try:
            async with self.lock:
                if self.cancel and not self.data["paused"]:
                    await self.run(self.data["cfg"], self.data["state"], True)
        except Exception:
            _LOGGER.exception("Historienstatistik konnte nicht aktualisiert werden")

    def meter(self):
        return self.entry.options.get(
            CONF_ENERGY_ENTITY, self.entry.data.get(CONF_ENERGY_ENTITY)
        )

    async def execute(self, args):
        async with self.lock:
            mode = args["modus"]
            if mode == "status":
                return {"active": bool(self.report), "report": self.report}
            if mode in ("pause", "resume"):
                if not self.data:
                    raise ServiceValidationError("Keine Korrektur eingerichtet")
                if mode == "pause":
                    await self.save({**self.data, "paused": True})
                    return {"active": False}
                return await self.run(self.data["cfg"], self.data["state"], True)
            if self.data and mode == "apply":
                raise ServiceValidationError(
                    "Statistik bereits angelegt. Fortsetzen mit resume"
                )
            if not all(args.get(k) for k in ("start", "ende", "phase", "fehlmenge")):
                raise ServiceValidationError(
                    "Start, Ende, Phase und Fehlmenge erforderlich"
                )
            begin, end = hour(args["start"]), hour(args["ende"])
            if (
                not 0 < end - begin <= 10 * 366 * 86400
                or dt_util.utcnow().timestamp() - begin > 10 * 366 * 86400
                or end > dt_util.utcnow().timestamp()
            ):
                raise ServiceValidationError("Ungültiger Zeitraum")
            ns = self.entry.data.get("entity_namespace") or self.entry.data.get(
                "username"
            )
            heat = er.async_get(self.hass).async_get_entity_id(
                "sensor", DOMAIN, f"{DOMAIN}_{ns}_calc_energie_thermisch"
            )
            if (
                not self.meter()
                or not heat
                or len({self.meter(), heat, args["phase"]}) != 3
            ):
                raise ServiceValidationError(
                    "Separate Zähler und Phasenleistung erforderlich"
                )
            cfg = dict(
                begin=begin,
                end=end,
                meter=self.meter(),
                heat=heat,
                phase=args["phase"],
                missing=args["fehlmenge"],
                part=args["teilmenge"],
                price=args.get("preis"),
                target=f"{DOMAIN}:corrected_{self.entry.entry_id.lower()}",
            )
            return await self.run(cfg, {}, mode == "apply")

    async def save(self, data):
        await self.store.async_save(data)
        self.data = data
        self.schedule()

    async def run(self, cfg, state, write):
        from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

        if (MAJOR_VERSION, MINOR_VERSION) < (2025, 10):
            raise ServiceValidationError("Historie benötigt Home Assistant ab 2025.10")
        if (
            "recorder" not in self.hass.config.components
            or cfg["meter"] != self.meter()
        ):
            raise ServiceValidationError("Recorder fehlt oder Bezugszähler geändert")
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.models import (
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import (
            async_add_external_statistics,
            statistics_during_period,
        )
        from homeassistant.util.unit_conversion import EnergyConverter

        rec = get_instance(self.hass)
        stop = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        try:
            new, rows = await rec.async_add_executor_job(
                read, self.hass, cfg, state, stop, dt_util.DEFAULT_TIME_ZONE
            )
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from exc
        if write:
            target = cfg["target"]
            meta = dict(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name="ES Heatpump · Korrigierter Bezug",
                source=DOMAIN,
                statistic_id=target,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement="kWh",
            )
            if "unit_class" not in StatisticMetaData.__annotations__:
                meta.pop("unit_class")
            for i in range(0, len(rows), 500):
                async_add_external_statistics(self.hass, meta, rows[i : i + 500])
            if rows:
                await rec.async_block_till_done()
                # A dequeued import may still be committing when the queue is empty.
                for delay in (0, 0.2, 0.5, 1, 2, 4):
                    await asyncio.sleep(delay)
                    check = await rec.async_add_executor_job(
                        statistics_during_period,
                        self.hass,
                        rows[0]["start"],
                        stop,
                        {target},
                        "hour",
                        {"energy": "kWh"},
                        {"sum"},
                    )
                    values = check.get(target, [])
                    if len(values) == len(rows) and all(
                        v["start"] == r["start"].timestamp()
                        and isclose(v["sum"], r["sum"], abs_tol=1e-6)
                        for v, r in zip(values, rows)
                    ):
                        break
                else:
                    raise HomeAssistantError("Recorder-Rückprüfung fehlgeschlagen")
            if rows or self.data.get("paused"):
                await self.save({"cfg": cfg, "state": new, "paused": False})
        return summary(cfg, new)
