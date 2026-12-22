"""Read-only local inputs. Keys are realdata fields, never register addresses."""

from __future__ import annotations

import math
from datetime import datetime, timezone

LOCAL = {
    "par4": "°C",
    "par5": "°C",
    "par20": "Hz",
    "par1": None,
    "par7": "°C",
    "par8": "°C",
    "par24": "°C",
    "par11": "°C",
}
REQUIRED = ("par4", "par5", "par20")
EXTERNAL = (
    "heat_meter",
    "price_sensor",
    "pv_surplus",
    "humidity_sensor",
    "forecast_sensor",
)
INPUTS = tuple("local_" + p for p in LOCAL) + EXTERNAL


def device_key(row):
    mn = row.get("mn") or row.get("Mn")
    devid = row.get("devid") or row.get("DevId") or row.get("id") or "1"
    return f"{mn}:{devid}" if mn else None


def local_data(get_state, options, now=None):
    """Reject missing, stale or invalid inputs as one group to avoid mixed samples."""
    result = {}
    now = now or datetime.now(timezone.utc)
    for par, unit in LOCAL.items():
        key = options.get("local_" + par)
        if not key and par not in REQUIRED:
            continue
        state = get_state(key) if key else None
        if state is None:
            raise ValueError(f"{par} fehlt")
        stamp = getattr(state, "last_reported", None) or state.last_updated
        if (now - stamp).total_seconds() > options.get("local_max_age", 300):
            raise ValueError(f"{par} veraltet")
        value = float(state.state)
        if not math.isfinite(value) or (
            unit and state.attributes.get("unit_of_measurement") != unit
        ):
            raise ValueError(f"{par} ungültig")
        if (
            (unit == "Hz" and not 0 <= value <= 250)
            or (unit == "°C" and not -60 <= value <= 120)
            or (par == "par1" and value not in range(6))
        ):
            raise ValueError(f"{par} außerhalb des Bereichs")
        result[par] = value
    return result
