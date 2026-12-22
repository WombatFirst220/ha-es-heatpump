"""Round-trip external statistics in a disposable Home Assistant instance."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
from homeassistant import bootstrap, config_entries, loader, setup
from homeassistant.core import HomeAssistant
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter
from custom_components.es_heatpump.correction import Correction


async def run():
    with tempfile.TemporaryDirectory() as td:
        hass = HomeAssistant(td)
        hass.config.skip_pip = True
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        loader.async_setup(hass)
        await bootstrap.async_load_base_functionality(hass)
        from homeassistant.helpers.recorder import async_initialize_recorder

        async_initialize_recorder(hass)
        assert await setup.async_setup_component(
            hass,
            "recorder",
            {"recorder": {"db_url": "sqlite:///" + str(Path(td, "test.db"))}},
        )
        await hass.async_start()
        try:
            rec = get_instance(hass)
            now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            start = now - timedelta(hours=5)
            cfg = dict(
                begin=int(start.timestamp()),
                end=int(start.timestamp()) + 3 * 3600,
                missing=0.36,
                part=0.06,
                phase="fixture:phase",
                heat="fixture:heat",
                meter="fixture:meter",
                target="es_heatpump:test",
                price=0.26,
            )
            for name in ("meter", "heat", "phase"):
                power = name == "phase"
                meta = dict(
                    mean_type=StatisticMeanType.ARITHMETIC
                    if power
                    else StatisticMeanType.NONE,
                    has_sum=not power,
                    name=name,
                    source="fixture",
                    statistic_id=cfg[name],
                    unit_class=(
                        PowerConverter if power else EnergyConverter
                    ).UNIT_CLASS,
                    unit_of_measurement="W" if power else "kWh",
                )
                if "unit_class" not in StatisticMetaData.__annotations__:
                    meta.pop("unit_class")
                records = []
                for i in range(5):
                    row = {"start": start + timedelta(hours=i)}
                    row.update(
                        {"mean": -100.0}
                        if power
                        else {"sum": float((i + 1) * (3 if name == "heat" else 1))}
                    )
                    records.append(row)
                async_add_external_statistics(hass, meta, records)
            await rec.async_block_till_done()
            await asyncio.sleep(0.3)
            c = Correction(
                hass,
                SimpleNamespace(
                    entry_id="fixture", options={"energy_entity": cfg["meter"]}, data={}
                ),
            )
            preview = await c.run(cfg, {}, False)
            assert preview["periods"]["total"]["kwh"] == 5.36, preview
            assert not c.data
            assert await c.run(cfg, {}, True) == preview
            assert await c.run(cfg, c.data["state"], True) == preview
            await c.execute({"modus": "pause"})
            assert not c.report
            assert await c.execute({"modus": "resume"}) == preview
            c.close()
        finally:
            await hass.async_stop()


if __name__ == "__main__":
    asyncio.run(run())
