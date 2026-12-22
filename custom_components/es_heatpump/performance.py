"""Incremental pairwise balances and weather-normalised comparisons (no HA imports)."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from statistics import median

HEAT = "Heizen"
DHW = "Brauchwasser"
DEFROST = "Entfrosten"


def calibration_stats(values):
    if len(values) < 3:
        return {"stabilitaet": "insufficient"}
    center = median(values)
    mad = median(abs(v - center) for v in values)
    return {
        "mad_m3h": round(mad, 3),
        "stabilitaet": "stable"
        if len(values) >= 5 and mad <= center * 0.1
        else "variable",
        "ausreisser": sum(
            abs(v - center) > max(3 * mad, center * 0.15) for v in values
        ),
    }


def compare(days, today, boundary=None):
    """Match two seven-day windows on common 2 K outdoor temperature bins."""
    split = date.fromisoformat(boundary or today)
    periods = [{}, {}]
    for day, bins in days.items():
        offset = (date.fromisoformat(day) - split).days
        if not -7 <= offset < 7 or day == today:
            continue
        target = periods[int(offset >= 0)]
        for key, row in bins.items():
            target.setdefault(key, Counter()).update(row)
    result = {}
    weights = Counter()
    for key in sorted(periods[0].keys() & periods[1].keys(), key=int):
        a, b = (p[key] for p in periods)
        seconds = min(a["s"], b["s"])
        if seconds < 3600 or min(a["el"], b["el"]) <= 0:
            continue
        result[key] = [
            {
                "h": round(x["s"] / 3600, 2),
                "az": round(x["heat"] / x["el"], 2),
                "vorlauf": round(x["flow"] / x["s"], 1),
                "raum": round(x["room"] / x["room_s"], 1) if x["room_s"] else None,
                "kw": round(x["el"] * 3600 / x["s"], 3),
            }
            for x in (a, b)
        ]
        for n, x in enumerate((a, b)):
            weights[n] += seconds * x["el"] / x["s"]
    change = round(100 * (weights[1] / weights[0] - 1), 1) if weights[0] else None
    return change, result


class Performance:
    """Persist totals and bounded daily aggregates, never bridge a restart."""

    def __init__(self, saved=None):
        self.db = saved or {}
        self.total = Counter(self.db.get("total", {}))
        self.db["total"] = self.total
        self.days = self.db.setdefault("days", {})
        self.previous = None
        self.since = {}
        self.alerts = []
        self.comparison = (None, {})
        self._day = None

    def gap(self):
        self.previous = None
        self.since.clear()
        self.alerts = ["missing"]

    def sample(
        self,
        t,
        day,
        mode,
        data,
        heat_w,
        flow,
        power,
        electricity,
        price=None,
        reference=0.30,
        meter=None,
        external=False,
        humidity=None,
        boundary=None,
        cycling=False,
        source="cloud",
        age=0,
        interval=60,
    ):
        if self._day != (day, boundary):
            self._day = day, boundary
            cutoff = (date.fromisoformat(day) - timedelta(days=90)).isoformat()
            for old in list(self.days):
                if old < cutoff:
                    del self.days[old]
            self.comparison = compare(self.days, day, boundary)
        if self.db.get("day") != day:
            if self.db.get("day"):
                history = self.db.get("daily_starts", [])
                self.db["daily_starts"] = (history + [self.db["today"]])[-14:]
            self.db.update(day=day, today=0)
        prev = self.previous
        self.previous = (
            t,
            mode,
            heat_w,
            electricity,
            meter,
            price,
            source,
            flow,
            data.get("par4"),
            data.get("par5"),
        )
        self.alerts = []
        freq = data.get("par20")
        running = freq is not None and freq > 0
        vf, ret = data.get("par4"), data.get("par5")
        if None in (freq, vf, ret) or min(vf, ret) <= -99:
            self.gap()
            return
        if external and meter is None:
            self.alerts.append("meter_missing")
        if cycling:
            self.alerts.append("cycling")
        if running and flow == 0:
            self.alerts.append("no_flow")
        for code, condition, delay in [
            ("power_mismatch", not running and power is not None and power > 500, 300),
            ("low_spread", running and mode == HEAT and vf - ret < 0.5, 600),
            ("long_dhw", mode == DHW and running, 5400),
            ("long_defrost", mode == DEFROST, 900),
            ("frozen", running and age >= max(600, interval * 4), 0),
        ]:
            if not condition:
                self.since.pop(code, None)
            elif t - self.since.setdefault(code, t) >= delay:
                self.alerts.append(code)
        if (
            not prev
            or prev[6] != source
            or not 0 < t - prev[0] <= min(600, interval * 2.5)
        ):
            self.since.clear()
            return
        start, old, w, el, base, tariff, _, rate, vor, rue = prev
        dt = t - start
        if mode == DEFROST and old != DEFROST:
            self.db["today"] += 1
            self.total["starts"] += 1
            if humidity is not None and data.get("par24") is not None:
                key = f"{int(data['par24'] // 2) * 2}/{int(humidity // 10) * 10}"
                bins = self.db.setdefault("climate", {})
                bins[key] = bins.get(key, 0) + 1
        loss = 0
        if old == DEFROST:
            loss = max(0, rue - vor) * rate * 1.163 * dt / 3600
            self.total["minutes"] += dt / 60
            self.total["loss"] += loss
        electric = (
            electricity - el if electricity is not None and el is not None else None
        )
        if electric is not None and not 0 <= electric <= dt * 50 / 3600 + 0.05:
            electric = None
        if electric is not None:
            if old == DEFROST:
                self.total["defrost_el"] += electric
            if tariff is not None:
                cost = electric * tariff
                self.total["cost"] += cost
                self.total["reference"] += electric * reference
                self.total[
                    "dhw_cost"
                    if old == DHW
                    else "heating_cost"
                    if old in (HEAT, DEFROST)
                    else "other_cost"
                ] += cost
        if "frozen" in self.alerts:
            self.previous = None
            return
        if external:
            if (
                meter is None
                or base is None
                or not 0 <= meter - base <= 0.1 + dt * 100 / 3600
            ):
                return
            gross = meter - base
        elif w is None or heat_w is None:
            return
        else:
            gross = (w + heat_w) * dt / 7200000
        net = gross - loss
        self.total["net"] += net
        if electric is None:
            return
        self.total["paired_heat"] += net
        self.total["paired_el"] += electric
        if tariff is not None:
            self.total["priced_heat"] += net
            self.total["paired_cost"] += electric * tariff
        outside = data.get("par24")
        if old in (HEAT, DEFROST) and outside is not None and -60 < outside < 60:
            key = str(int(outside // 2) * 2)
            bins = self.days.setdefault(day, {})
            row = Counter(bins.get(key, {}))
            row.update(s=dt, el=electric, heat=net, flow=vor * dt)
            room = data.get("par11")
            if room is not None and 0 < room < 50:
                row.update(room=room * dt, room_s=dt)
            bins[key] = dict(row)


# slug -> (unit, state class, device class)
METRICS = {
    "anlagenstatus": (None, None, None),
    "messwertalter": ("s", "measurement", "duration"),
    "abtauungen_heute": (None, "total_increasing", None),
    "abtaudauer": ("min", "total_increasing", "duration"),
    "abtauenergie": ("kWh", "total_increasing", "energy"),
    "abtaustrom": ("kWh", "total_increasing", "energy"),
    "waerme_netto": ("kWh", "total", "energy"),
    "arbeitszahl_netto": (None, "measurement", None),
    "heizvergleich": ("%", "measurement", None),
    "stromkosten": ("EUR", "total", "monetary"),
    "waermepreis": ("EUR/kWh", "measurement", None),
    "ladefenster": (None, None, None),
}


ALERTS = (
    "ok",
    "missing",
    "meter_missing",
    "cycling",
    "no_flow",
    "power_mismatch",
    "low_spread",
    "long_dhw",
    "long_defrost",
    "frozen",
    "flow_fallback",
    "cloud_fallback",
    "price_missing",
    "restore_pending",
    "frequent_defrost",
    "efficiency_drop",
    "target_missed",
)
WINDOWS = ("solar", "cheap", "regular", "no_data")
