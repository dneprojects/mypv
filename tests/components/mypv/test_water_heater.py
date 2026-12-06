"""Tests for the myPV water heater entity."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.connection import MyPVConnectionError
from custom_components.mypv.const import COMM_HUB, DOMAIN
from homeassistant.components.water_heater import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_OPERATION_MODE,
    DOMAIN as WATER_HEATER_DOMAIN,
    SERVICE_SET_OPERATION_MODE,
    SERVICE_SET_TEMPERATURE,
    STATE_ELECTRIC,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import DeviceSpec, FakeWorld
from .const import CONTROL_HTML, DATA_JSN, MOCK_IP, MOCK_SERIAL, MYPV_DEV_JSN, SETUP_JSN

ENTITY_ID = "water_heater.ac_elwa_2_123456"


@pytest.mark.usefixtures("setup_integration")
async def test_water_heater_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Water temperature from temp1, target from ww1target, both in tenths."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ELECTRIC
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 45.2
    assert state.attributes[ATTR_TEMPERATURE] == 50.0
    assert state.attributes["min_temp"] == 40
    assert state.attributes["max_temp"] == 80
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{MOCK_SERIAL}_water_heater"
    # The individual entities stay.
    assert hass.states.get("number.ac_elwa_2_123456_target_temperature") is not None


@pytest.mark.parametrize(
    ("setup", "data"),
    [
        pytest.param({**SETUP_JSN, "mainmode": 6}, DATA_JSN, id="space_heating"),
        pytest.param(
            {k: v for k, v in SETUP_JSN.items() if k != "ww1target"},
            DATA_JSN,
            id="no_ww1target",
        ),
        pytest.param(
            SETUP_JSN,
            {k: v for k, v in DATA_JSN.items() if k != "temp1"},
            id="no_temp1",
        ),
    ],
)
async def test_water_heater_only_for_hot_water(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    setup: dict[str, Any],
    data: dict[str, Any],
) -> None:
    """Space heating, or no target or temperature, means no water heater."""
    mock_device.add(
        MOCK_IP,
        DeviceSpec(
            dev=MYPV_DEV_JSN,
            json={"/data.jsn": data, "/setup.jsn": setup},
            text={"/control.html": CONTROL_HTML},
        ),
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(WATER_HEATER_DOMAIN) == []


@pytest.mark.usefixtures("setup_integration")
async def test_set_temperature_writes_tenths(
    hass: HomeAssistant, mock_device: FakeWorld
) -> None:
    """The target goes to ww1target in tenths."""
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 55},
        blocking=True,
    )

    assert "/setup.jsn?ww1target=550" in mock_device.requested
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_TEMPERATURE] == 55.0


@pytest.mark.parametrize(
    ("service", "expected", "state"),
    [
        pytest.param(SERVICE_TURN_OFF, "/setup.jsn?devmode=0", STATE_OFF, id="off"),
        pytest.param(SERVICE_TURN_ON, "/setup.jsn?devmode=1", STATE_ELECTRIC, id="on"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_on_off_writes_devmode(
    hass: HomeAssistant,
    mock_device: FakeWorld,
    service: str,
    expected: str,
    state: str,
) -> None:
    """On and off switch the device via devmode."""
    await hass.services.async_call(
        WATER_HEATER_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    assert expected in mock_device.requested
    current = hass.states.get(ENTITY_ID)
    assert current is not None
    assert current.state == state


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(STATE_OFF, "/setup.jsn?devmode=0", id="off"),
        pytest.param(STATE_ELECTRIC, "/setup.jsn?devmode=1", id="electric"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_operation_mode_writes_devmode(
    hass: HomeAssistant, mock_device: FakeWorld, mode: str, expected: str
) -> None:
    """The operation modes off and electric switch devmode."""
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_OPERATION_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: mode},
        blocking=True,
    )
    assert expected in mock_device.requested
    current = hass.states.get(ENTITY_ID)
    assert current is not None
    assert current.state == mode


async def test_write_failure_raises(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A write the device does not take raises a translated error."""
    comm = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB]
    send = AsyncMock(side_effect=MyPVConnectionError)
    with (
        patch.object(comm.connections[MOCK_IP], "send", send),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "setup_write_failed"
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ELECTRIC
