"""Historical corrections preserve original hourly data and accumulate only once."""

from datetime import timezone
import pytest

pytest.importorskip("homeassistant")
from custom_components.es_heatpump.correction import reconstruct, summary, hour
from homeassistant.exceptions import ServiceValidationError

CFG = dict(
    begin=0, end=7200, missing=0.36, part=0.06, target="fixture:test", price=0.25
)


def test_incremental_cutover_and_partial_coverage():
    base = {0: 1, 3600: 2}
    state, rows = reconstruct(
        CFG, base, {0: -100, 3600: -200}, {0: 1, 3600: 5}, {}, timezone.utc
    )
    assert base == {0: 1, 3600: 2}
    assert [r["state"] for r in rows] == pytest.approx([1.1, 2.2])
    assert summary(CFG, state)["pending"] == 0.06
    later = {3600: 2, 7200: 3, 14400: 1}
    new, rows = reconstruct(
        CFG, later, {}, {3600: 5, 7200: 7, 14400: 6}, state, timezone.utc
    )
    assert [r["state"] for r in rows] == [3.06, 1]
    result = summary(CFG, new)
    assert result["added"] == 0.36 and result["gaps"] == 1
    assert result["periods"]["total"]["matched"] == 2
    assert result["periods"]["total"]["az"] == round(12 / 5.26, 3)
    assert result["periods"]["total"]["eur"] == 1.84
    assert reconstruct(CFG, later, {}, {}, new, timezone.utc) == (new, [])
    assert state["hours"] == 2


@pytest.mark.parametrize("phase", [None, float("nan"), 1, -500, 0])
def test_bad_direction_missing_or_bad_reference(phase):
    with pytest.raises(ValueError):
        reconstruct(CFG, {0: 0, 3600: 1}, {0: phase, 3600: -200}, {}, {}, timezone.utc)


def test_offset_required_and_dst():
    assert hour("2026-10-25T02:00:00+01:00") - hour("2026-10-25T02:00:00+02:00") == 3600
    with pytest.raises(ServiceValidationError):
        hour("2026-10-25T02:00:00")
    with pytest.raises(ServiceValidationError):
        hour("2026-10-25T02:30:00+01:00")
