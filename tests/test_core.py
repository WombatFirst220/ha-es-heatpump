"""Exercise real HA coordinators and sensors with a simulated HTTP transport."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("homeassistant")
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed
from custom_components.es_heatpump import coordinator as C, sensor
from custom_components.es_heatpump.backup_store import Sicherungsablage
from custom_components.es_heatpump.settings_coordinator import (
    ESHeatpumpSettingsCoordinator,
)


class Portal:
    def __init__(self):
        self.rows = [{"mn": 10, "devid": 1}, {"mn": 20, "devid": 2}]
        self.reply = {"result": "true"}
        self.settings = {"par55": 47, "par2": 218, "id": "record"}
        self.writes = []
        self.expired = False

    def post(self, url, data, **kwargs):
        if url.endswith(C.LOGIN_PATH):
            value = {"msg": "Login successful!"}
        elif url.endswith(C.DEVICE_LIST_PATH):
            value = {"rows": self.rows}
        else:
            assert data["mn"] == "20" and data["devid"] == "2"
            if self.expired:
                self.expired = False
                value = {"code": 401}
            elif url.endswith(C.SETDATA_WRITE_PATH):
                self.writes.append(data)
                value = self.reply
                if value.get("result") == "true":
                    self.settings["par55"] = int(data["fieldValue"])
            elif url.endswith(C.SETDATA_READ_PATH):
                value = self.settings
            else:
                value = {"par4": 35, "par5": 30, "par1": 2, "par20": 40}
        response = Mock(
            status=200, headers={}, text=AsyncMock(return_value=json.dumps(value))
        )
        return SimpleResponse(response)


class SimpleResponse:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *args):
        pass


def coordinator(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    portal = Portal()
    api = C.ESHeatpumpCoordinator(
        hass, "user", "pass", "https://example.invalid", 60, portal
    )
    api.device_key = "20:2"
    return hass, api, portal


def test_portal_routing(tmp_path):
    async def run():
        hass, api, portal = coordinator(tmp_path)
        await api.async_refresh()
        assert api.data["par20"] == 40
        portal.rows.reverse()
        portal.expired = True
        await api.async_refresh()
        assert api.last_update_success and api._sitzung_nr == 2
        portal.rows.pop(0)
        api._session_age = 0
        with pytest.raises(UpdateFailed):
            await api._async_update_data()
        api.device_key = None
        portal.rows.append({"mn": 30})
        with pytest.raises(UpdateFailed):
            await api._async_update_data()

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"success": False},
        {"result": "false"},
        {"result": True, "success": False},
        {"code": 401},
    ],
)
def test_fail_closed(tmp_path, reply):
    async def run():
        hass, api, portal = coordinator(tmp_path)
        portal.reply = reply
        with pytest.raises(HomeAssistantError):
            await api.async_schreibe_konfiguration("par55", 50)
        assert len(portal.writes) == 1

    asyncio.run(run())


def test_settings(tmp_path):
    async def run():
        hass, api, portal = coordinator(tmp_path)
        store = Sicherungsablage(hass, "test", 10)
        await store.async_laden()
        k = ESHeatpumpSettingsCoordinator(hass, api, store, 900, 24, "test")
        from homeassistant.helpers.storage import Store

        k.timer_store = Store(hass, 1, "test_timer")
        k.data = {"par55": 43}
        with pytest.raises(HomeAssistantError):
            await k.async_setze("par55", 50)
        k.schreiben_erlaubt = True
        with pytest.raises(HomeAssistantError):
            await k.async_temporary(46, 1)
        assert not portal.writes
        await k.async_temporary(50, 1)
        assert store.neueste.pars["par55"] == 47 and k.data["par55"] == 50
        k.timer["until"] = 0
        await k.async_expire()
        assert k.data["par55"] == 47
        await k.async_temporary(51, 1)
        portal.settings["par55"] = 48
        k.timer["until"] = 0
        await k.async_expire()
        assert portal.settings["par55"] == 48 and not k.timer
        await asyncio.gather(k.async_setze("par55", 52), k.async_setze("par55", 53))
        assert store.neueste.pars["par55"] == 52 and k.data["par55"] == 53
        assert (await k.async_restore(store.neueste.id, False))["geschrieben"] == [
            "par55"
        ]
        assert k.data["par55"] == 52

    asyncio.run(run())


def test_hybrid_and_sensors(tmp_path):
    async def run():
        hass, api, portal = coordinator(tmp_path)
        options = {"power_entity": "sensor.power", "source_mode": "hybrid"}
        for par, v, u in [
            ("par4", 40, "°C"),
            ("par5", 37, "°C"),
            ("par20", 40, "Hz"),
            ("par1", 2, None),
        ]:
            eid = "sensor.local_" + par
            options["local_" + par] = eid
            hass.states.async_set(eid, str(v), {"unit_of_measurement": u})
        hass.states.async_set("sensor.power", "1.5", {"unit_of_measurement": "kW"})
        api.inputs = options
        api.source_mode = "hybrid"
        await api.async_refresh()
        assert api.source == "local" and api.data["par4"] == 40
        entry = SimpleNamespace(
            data={"username": "user"},
            options=options,
            entry_id="test",
            async_on_unload=Mock(),
        )
        bundle = {"api": api, "settings": SimpleNamespace(data={}, timer=None)}
        hass.data["es_heatpump"] = {"test": bundle}
        entities = []
        await sensor.async_setup_entry(hass, entry, entities.extend)
        by_id = {e.entity_id: e for e in entities}
        assert by_id["sensor.es_hp_leistung_elektrisch"].native_value == 1500
        assert by_id["sensor.es_hp_aktueller_cop"].native_value == 2.79
        assert by_id["sensor.es_hp_anlagenstatus"].native_value == "ok"
        hass.states.async_remove("sensor.local_par4")
        await api.async_refresh()
        assert api.source == "cloud" and api.data["par4"] == 35
        assert by_id["sensor.es_hp_anlagenstatus"].native_value == "cloud_fallback"
        api.source_mode = "local"
        await api.async_refresh()
        assert not api.last_update_success
        assert by_id["sensor.es_hp_anlagenstatus"].native_value == "missing"
        await bundle["bilanz"].monitor.flush()
        entry.async_on_unload.call_args.args[0]()
        await api.async_shutdown()

    asyncio.run(run())


def test_unconfirmed_write_and_storage_error(tmp_path, monkeypatch):
    async def run():
        hass, api, portal = coordinator(tmp_path)
        store = Sicherungsablage(hass, "failures", 10)
        await store.async_laden()
        k = ESHeatpumpSettingsCoordinator(hass, api, store, 900, 24, "test")
        k.schreiben_erlaubt = True
        k.async_request_refresh = AsyncMock()
        k.data = {"par55": 47, "par2": 218}
        with monkeypatch.context() as patch:
            patch.setattr(store, "_async_speichern", AsyncMock())
            with pytest.raises(ValueError, match="Sicherung"):
                await k.async_setze("par55", 53)
        assert not portal.writes
        with monkeypatch.context() as patch:
            patch.setattr(api, "async_schreibe_konfiguration", AsyncMock())
            patch.setattr(asyncio, "sleep", AsyncMock())
            with pytest.raises(HomeAssistantError, match="nicht bestätigt"):
                await k.async_setze("par55", 53)
        assert k.data["par55"] == 47
        await hass.async_block_till_done()
        k.async_request_refresh.assert_awaited_once()
        del portal.settings["par2"]
        with pytest.raises(HomeAssistantError, match="Unvollständiger"):
            await k.async_setze("par55", 51)
        assert not portal.writes

    asyncio.run(run())


def test_weather_and_fixed_price(tmp_path):
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from custom_components.es_heatpump.monitoring import Monitor
    from custom_components.es_heatpump.balance import EnergieBilanz

    async def run():
        hass, api, _ = coordinator(tmp_path)
        await api.async_refresh()
        hass.states.async_set(
            "weather.home", "cloudy", {"temperature_unit": "°C", "humidity": 88}
        )
        hass.states.async_set("sensor.el", 100, {"unit_of_measurement": "kWh"})
        entry = SimpleNamespace(
            entry_id="e",
            data={},
            options={
                "weather_entity": "weather.home",
                "fixed_price": 0.25,
                "energy_entity": "sensor.el",
            },
        )
        hass.data["es_heatpump"] = {
            "e": {"settings": SimpleNamespace(timer=None, data={})}
        }
        balance = EnergieBilanz(
            hass, api, None, None, 8, 2, 2, None, energy_entity="sensor.el"
        )
        m = Monitor(hass, entry, balance)
        await m.load()
        now = dt_util.utcnow()

        async def answer(call):
            return {
                "weather.home": {
                    "forecast": [
                        {
                            "datetime": (now + timedelta(minutes=30)).isoformat(),
                            "temperature": 8,
                        }
                    ]
                }
            }

        from homeassistant.core import SupportsResponse

        hass.services.async_register(
            "weather", "get_forecasts", answer, supports_response=SupportsResponse.ONLY
        )
        m.update(now.timestamp(), "Heizen", 5000, 2, None)
        await hass.async_block_till_done()
        hass.states.async_set("sensor.el", 100.1, {"unit_of_measurement": "kWh"})
        m.update(now.timestamp() + 60, "Heizen", 5000, 2, None)
        assert m.attributes["ladefenster"]["prognose_c"] == 8
        assert m.attributes["abtauungen_heute"]["aussenfeuchte"] == 88
        assert m.values["stromkosten"] == pytest.approx(0.025)
        assert m.values["ladefenster"] == "regular"
        await m.flush()

    asyncio.run(run())
