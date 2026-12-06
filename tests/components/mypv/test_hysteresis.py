"""Tests for the hysteresis number entities."""

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_UNIT_OF_MEASUREMENT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeWorld, healthy_spec
from .const import MOCK_IP, SETUP_JSN
from .test_entities import PREFIX

TARGET = f"number.{PREFIX}_target_temperature_hysteresis"
BOOST = f"number.{PREFIX}_boost_hysteresis"


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    world: FakeWorld,
    setup: dict[str, Any],
) -> None:
    spec = healthy_spec()
    spec.json["/setup.jsn"] = setup
    world.add(MOCK_IP, spec)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_hysteresis_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
) -> None:
    """Both settings appear, scaled from tenths, as visible config entities."""
    await _setup(
        hass,
        mock_config_entry,
        mock_device,
        {**SETUP_JSN, "ww_targ_h": 50, "ww_boost_h": 30},
    )

    for entity_id, value in ((TARGET, 5.0), (BOOST, 3.0)):
        state = hass.states.get(entity_id)
        assert state is not None
        assert float(state.state) == value
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C"
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.entity_category is EntityCategory.CONFIG
        assert entry.disabled_by is None


async def test_hysteresis_absent(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """A device without the keys gets no hysteresis entities."""
    await _setup(hass, mock_config_entry, mock_device, SETUP_JSN)

    assert hass.states.get(TARGET) is None
    assert hass.states.get(BOOST) is None


@pytest.mark.parametrize(
    ("entity_id", "value", "expected"),
    [
        pytest.param(TARGET, 2.5, "/setup.jsn?ww_targ_h=25", id="target"),
        pytest.param(BOOST, 2.3, "/setup.jsn?ww_boost_h=23", id="boost"),
    ],
)
async def test_set_hysteresis_writes_tenths(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    entity_id: str,
    value: float,
    expected: str,
) -> None:
    """A value in °C is written in tenths."""
    await _setup(
        hass,
        mock_config_entry,
        mock_device,
        {**SETUP_JSN, "ww_targ_h": 50, "ww_boost_h": 30},
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value},
        blocking=True,
    )

    assert expected in mock_device.requested
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == value
