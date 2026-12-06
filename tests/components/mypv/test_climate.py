"""Tests for the myPV space heating climate entity."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.connection import MyPVConnectionError
from custom_components.mypv.const import COMM_HUB, DOMAIN
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    SERVICE_TURN_ON,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import DeviceSpec, FakeWorld
from .const import CONTROL_HTML, DATA_9S, MOCK_IP, MYPV_DEV_9S, SETUP_9S

ENTITY_ID = "climate.ac_thor_9s_999999"
SETUP_HEATING = {**SETUP_9S, "mainmode": 6, "rh1_target": 215, "devmode": 1}


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    world: FakeWorld,
    setup: dict[str, Any],
    data: dict[str, Any] = DATA_9S,
) -> None:
    world.add(
        MOCK_IP,
        DeviceSpec(
            dev=MYPV_DEV_9S,
            json={"/data.jsn": data, "/setup.jsn": setup},
            text={"/control.html": CONTROL_HTML},
        ),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def heating(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> FakeWorld:
    """Set up an AC.THOR 9s in space heating mode."""
    await _setup(hass, mock_config_entry, mock_device, SETUP_HEATING)
    return mock_device


@pytest.mark.usefixtures("heating")
async def test_climate_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Room temperature from temp1, target from rh1_target, both in tenths."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 48.0
    assert state.attributes[ATTR_TEMPERATURE] == 21.5
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{MYPV_DEV_9S['sn']}_climate"


@pytest.mark.parametrize(
    ("setup", "data"),
    [
        pytest.param({**SETUP_HEATING, "mainmode": 1}, DATA_9S, id="hot_water"),
        pytest.param(
            SETUP_HEATING,
            {k: v for k, v in DATA_9S.items() if k != "temp1"},
            id="no_temp1",
        ),
    ],
)
async def test_climate_only_for_space_heating(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    setup: dict[str, Any],
    data: dict[str, Any],
) -> None:
    """Without main mode 6 and a room temperature there is no climate entity."""
    await _setup(hass, mock_config_entry, mock_device, setup, data)
    assert hass.states.async_entity_ids(CLIMATE_DOMAIN) == []


async def test_set_temperature_writes_tenths(
    hass: HomeAssistant, heating: FakeWorld
) -> None:
    """The target goes to rh1_target in tenths, with the mode if given."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 22.3, ATTR_HVAC_MODE: "off"},
        blocking=True,
    )

    assert "/setup.jsn?devmode=0" in heating.requested
    assert "/setup.jsn?rh1_target=223" in heating.requested
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_TEMPERATURE] == 22.3
    assert state.state == HVACMode.OFF


@pytest.mark.parametrize(
    ("service", "data", "expected"),
    [
        pytest.param(
            SERVICE_SET_HVAC_MODE,
            {ATTR_HVAC_MODE: HVACMode.OFF},
            "/setup.jsn?devmode=0",
            id="off",
        ),
        pytest.param(
            SERVICE_SET_HVAC_MODE,
            {ATTR_HVAC_MODE: HVACMode.HEAT},
            "/setup.jsn?devmode=1",
            id="heat",
        ),
        pytest.param(SERVICE_TURN_ON, {}, "/setup.jsn?devmode=1", id="turn_on"),
    ],
)
async def test_hvac_mode_writes_devmode(
    hass: HomeAssistant,
    heating: FakeWorld,
    service: str,
    data: dict[str, Any],
    expected: str,
) -> None:
    """HEAT and OFF switch the device via devmode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )
    assert expected in heating.requested


async def test_write_failure_raises(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, heating: FakeWorld
) -> None:
    """A write the device does not take raises a translated error."""
    comm = hass.data[DOMAIN][mock_config_entry.entry_id][COMM_HUB]
    send = AsyncMock(side_effect=MyPVConnectionError)
    with (
        patch.object(comm.connections[MOCK_IP], "send", send),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    assert err.value.translation_key == "setup_write_failed"
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_TEMPERATURE] == 21.5
