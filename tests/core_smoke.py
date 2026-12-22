import asyncio, tempfile
from pathlib import Path
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry


async def run():
    with tempfile.TemporaryDirectory() as td:
        Path(td, "custom_components").symlink_to(Path.cwd() / "custom_components")
        hass = HomeAssistant(td)
        hass.config.skip_pip = True
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        loader.async_setup(hass)
        await loader.async_get_custom_components(hass)
        hass.config.components.update({"frontend", "http", "lovelace"})
        import custom_components.es_heatpump as es
        from unittest.mock import Mock, AsyncMock

        es.async_install_dashboard = es.async_register_card = (
            es.async_register_analysis_card
        ) = AsyncMock()
        es.async_registriere_websocket = Mock()
        await bootstrap.async_load_base_functionality(hass)
        await hass.async_start()
        from homeassistant.components.automation.config import (
            AUTOMATION_BLUEPRINT_SCHEMA,
        )
        from homeassistant.components.blueprint.models import Blueprint
        from homeassistant.util.yaml import load_yaml_dict

        data = await hass.async_add_executor_job(
            load_yaml_dict, Path("blueprints/automation/es_heatpump/ladefenster.yaml")
        )
        bp = Blueprint(
            data, schema=AUTOMATION_BLUEPRINT_SCHEMA, expected_domain="automation"
        )
        assert not bp.validate()
        for par, v, u in [("par4", 40, "°C"), ("par5", 37, "°C"), ("par20", 40, "Hz")]:
            hass.states.async_set("sensor." + par, v, {"unit_of_measurement": u})
        flow = hass.config_entries.flow
        a = await flow.async_init("es_heatpump", context={"source": "user"})
        b = await flow.async_configure(a["flow_id"], {"next_step_id": "local"})
        c = await flow.async_configure(
            b["flow_id"],
            {
                "local_par4": "sensor.par4",
                "local_par5": "sensor.par5",
                "local_par20": "sensor.par20",
                "flow_rate": 2.0,
                "flow_rate_dhw": 2.0,
            },
        )
        await hass.async_block_till_done()
        assert c["result"].state.value == "loaded"
        assert hass.states.get("sensor.es_hp_anlagenstatus").state == "ok"
        assert hass.data["es_heatpump"][c["result"].entry_id]["api"]._session is None
        assert await hass.config_entries.async_unload(c["result"].entry_id)
        assert await hass.config_entries.async_setup(c["result"].entry_id)
        assert await hass.config_entries.async_unload(c["result"].entry_id)
        from test_core import Portal
        from custom_components.es_heatpump import config_flow, coordinator

        portal = Portal()
        portal.detach = Mock()
        config_flow.eigene_clientsession = coordinator.eigene_clientsession = Mock(
            return_value=portal
        )
        coordinator.ESHeatpumpCoordinator.async_lies_stammdaten_kopf = AsyncMock()
        a = await flow.async_init("es_heatpump", context={"source": "user"})
        b = await flow.async_configure(a["flow_id"], {"next_step_id": "cloud"})
        c = await flow.async_configure(
            b["flow_id"], {"username": "test", "password": "test"}
        )
        assert c["step_id"] == "device", c
        result = await flow.async_configure(c["flow_id"], {"device_key": "20:2"})
        await hass.async_block_till_done()
        entry = result["result"]
        assert entry.state.value == "loaded", entry.state
        assert hass.data["es_heatpump"][entry.entry_id]["settings"].data["par55"] == 47
        assert not portal.writes
        opts = await hass.config_entries.options.async_init(entry.entry_id)
        assert opts["step_id"] == "init"
        from custom_components.es_heatpump.performance_view import performance_view
        from homeassistant.helpers.template import Template

        view = performance_view(entry, entity_registry.async_get(hass))
        assert len(view["cards"]) == 6
        assert entity_registry.async_get(hass).async_get(view["cards"][0]["entities"]["anlagenstatus"]).config_entry_id == entry.entry_id
        for card in view["cards"]:
            if card["type"] == "markdown":
                assert Template(card["content"], hass).async_render()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_stop()


asyncio.run(run())
