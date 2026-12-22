"""Regression cases for balances and local inputs, runnable without HA."""

from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
import runpy

import pytest

root = Path(__file__).parents[1] / "custom_components" / "es_heatpump"
P = runpy.run_path(root / "performance.py")
S = runpy.run_path(root / "sources.py")
K = runpy.run_path(root / "kalibrierung.py")
D = {"par4": 35, "par5": 30, "par20": 50, "par24": 2, "par11": 20}
DAY = "2026-12-01"


def test_gap_at_mode_change():
    k = K["LadungsKalibrierung"](200)
    for t in range(0, 1201, 10):
        k.messpunkt(t, "Brauchwasser", {**D, "par7": 40 + t / 150})
    k.messpunkt(3000, "Heizen", {**D, "par7": 54})
    assert not k.ladungen and "Datenluecke" in k.letzte_verworfen


def test_late_temperature_excluded():
    k = K["LadungsKalibrierung"](200, 20)
    for t in range(0, 1201, 10):
        k.messpunkt(t, "Brauchwasser", {**D, "par7": 40 + t / 150})
    for t in (1210, 1820):
        k.messpunkt(t, "Heizen", {**D, "par7": 48 if t == 1210 else 54})
    assert k.ladungen[0]["anstieg_k"] == 8
    assert k.ladungen[0]["m3h"] == 1.056


def test_defrost_cost_and_restart():
    p = P["Performance"]()
    for i, mode in enumerate(("Heizen", "Entfrosten", "Heizen")):
        d = D if mode == "Heizen" else {**D, "par4": 27}
        p.sample(
            i * 60,
            DAY,
            mode,
            d,
            6000 if mode == "Heizen" else 0,
            2,
            1200,
            i * 0.02,
            0.25,
            humidity=74,
        )
    assert p.total["loss"] == pytest.approx(0.1163)
    assert p.total["defrost_el"] == pytest.approx(0.02)
    assert p.total["net"] == pytest.approx(0.1 - 0.1163)
    assert p.total["cost"] == pytest.approx(0.01)
    assert p.db["today"] == 1 and p.total["minutes"] == 1
    p = P["Performance"](p.db)
    p.sample(180, "2026-12-02", "Entfrosten", D, 0, 2, 1200, 0.08, 0.25)
    assert p.db["today"] == 0 and p.total["cost"] == pytest.approx(0.01)


def test_external_resets_and_outage():
    p = P["Performance"]()
    for i, v in enumerate([8, 8.1, None, 10, 0, 0.05, 30]):
        p.sample(
            i * 60, DAY, "Heizen", D, 10000, 2, 1000, i * 0.01, meter=v, external=True
        )
    assert p.total["net"] == pytest.approx(0.15)
    p.gap()
    p.sample(600, DAY, "Heizen", D, 1000, 2, 1000, 20)
    assert p.total["net"] == pytest.approx(0.15)


def test_temperature_matching():
    a = {"s": 3600, "heat": 6, "el": 2, "flow": 3600 * 35}
    b = {**a, "heat": 5, "el": 1.5}
    days = {"2026-11-25": {"2": a, "4": a}, "2026-12-02": {"2": b, "6": b}}
    change, bins = P["compare"](days, "2026-12-08", DAY)
    assert change == -25 and list(bins) == ["2"]
    assert bins["2"][1]["az"] == 3.33


def test_data_quality():
    p = P["Performance"]()
    for i in range(12):
        p.sample(i * 60, DAY, "Heizen", D, 2000, 0, 1000, 0.01 * i, age=i * 60)
    assert "frozen" in p.alerts and "no_flow" in p.alerts
    assert P["calibration_stats"]([2, 2, 2, 2, 4])["ausreisser"] == 1


@pytest.mark.parametrize(
    "value,unit,age",
    [(35, "°C", 1), ("nan", "°C", 0), (-99, "°C", 0), (35, "°F", 0), (35, "°C", 301)],
)
def test_local_input(value, unit, age):
    now = datetime.now(timezone.utc)

    def get(key):
        v, u = {"par4": (value, unit), "par5": (32, "°C"), "par20": (45, "Hz")}[key]
        return SimpleNamespace(
            state=v,
            attributes={"unit_of_measurement": u},
            last_updated=now - timedelta(seconds=age),
        )

    options = {"local_" + k: k for k in S["REQUIRED"]}
    if age == 1:
        assert S["local_data"](get, options, now)["par4"] == 35
    else:
        with pytest.raises(ValueError):
            S["local_data"](get, options, now)


def test_source_change_and_outliers():
    k = K["LadungsKalibrierung"](200)
    k.messpunkt(0, "Brauchwasser", {**D, "par7": 40})
    k.quellenwechsel()
    assert not k.laeuft and "Messquelle" in k.letzte_verworfen
    k.ladungen = [{"m3h": x} for x in (1.7, 1.8, 1.9, 2, 2.1, 7)]
    assert k.wert() == 1.9
    p = P["Performance"]()
    for i, source in enumerate(["cloud", "local", "local"]):
        p.sample(i * 60, DAY, "Heizen", D, 6000, 2, 1000, i * 0.02, source=source)
    assert p.total["net"] == pytest.approx(0.1)


def test_running_and_standstill_limits():
    p = P["Performance"]()
    for i in range(12):
        p.sample(i * 60, DAY, "Aus", {**D, "par20": 0}, 0, 2, 1000, i * 0.01)
    assert "power_mismatch" in p.alerts
    for i in range(12, 25):
        p.sample(i * 60, DAY, "Heizen", {**D, "par4": 30}, 0, 2, 1000, i * 0.01)
    assert "low_spread" in p.alerts and "power_mismatch" not in p.alerts
