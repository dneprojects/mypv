"""Tests for the myPV water heater entity."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.connection import MyPVConnectionError
from custom_components.mypv.const import COMM_HUB, DOMAIN
from custom_components.mypv.water_heater import MODE_ACTIVE, MODE_BOOST
from homeassistant.components.water_heater import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_OPERATION_LIST,
    ATTR_OPERATION_MODE,
    DOMAIN as WATER_HEATER_DOMAIN,
    SERVICE_SET_OPERATION_MODE,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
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
    assert state.state == MODE_ACTIVE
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
        pytest.param(SERVICE_TURN_ON, "/setup.jsn?devmode=1", MODE_ACTIVE, id="on"),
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


async def _setup_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    world: FakeWorld,
    setup: dict[str, Any],
    data: dict[str, Any],
) -> None:
    world.add(
        MOCK_IP,
        DeviceSpec(
            dev=MYPV_DEV_JSN,
            json={
                "/data.jsn": {**DATA_JSN, **data},
                "/setup.jsn": {**SETUP_JSN, **setup},
            },
            text={"/control.html": CONTROL_HTML},
        ),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _writes(world: FakeWorld) -> list[str]:
    """Setup writes, without the daily firmware check."""
    return [
        r
        for r in world.requested
        if r.startswith("/setup.jsn?") and r != "/setup.jsn?check_fwupd=1"
    ]


async def test_operation_list_order_and_name(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """Boost on top, off at the bottom; the entity keeps the device name."""
    await _setup_device(hass, mock_config_entry, mock_device, {"bstmode": 1}, {})
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_OPERATION_LIST] == ["boost", "active", "off"]
    assert state.attributes["friendly_name"] == "AC ELWA 2 123456"


@pytest.mark.parametrize(
    ("bstmode", "modes"),
    [
        pytest.param(1, [MODE_BOOST, MODE_ACTIVE, STATE_OFF], id="enabled"),
        pytest.param(0, [MODE_ACTIVE, STATE_OFF], id="disabled"),
        pytest.param(3, [MODE_ACTIVE, STATE_OFF], id="relay_variant"),
    ],
)
async def test_operation_list_follows_boost_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    bstmode: int,
    modes: list[str],
) -> None:
    """Boost is offered only while boost mode is on, read as the switch does."""
    await _setup_device(hass, mock_config_entry, mock_device, {"bstmode": bstmode}, {})
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ATTR_OPERATION_LIST] == modes


@pytest.mark.parametrize(
    ("devmode", "boostactive", "operation", "target"),
    [
        pytest.param(0, 1, STATE_OFF, 50.0, id="off"),
        pytest.param(1, 0, MODE_ACTIVE, 50.0, id="electric"),
        pytest.param(1, 1, MODE_BOOST, 45.0, id="boost"),
    ],
)
async def test_current_operation_and_target(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    devmode: int,
    boostactive: int,
    operation: str,
    target: float,
) -> None:
    """The state follows devmode and boostactive; the target follows the state."""
    await _setup_device(
        hass,
        mock_config_entry,
        mock_device,
        {"devmode": devmode, "bstmode": 1},
        {"boostactive": boostactive},
    )
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == operation
    assert state.attributes[ATTR_TEMPERATURE] == target


@pytest.mark.parametrize(
    ("devmode", "boostactive", "expected"),
    [
        pytest.param(1, 0, "/setup.jsn?ww1target=550", id="electric"),
        pytest.param(1, 1, "/setup.jsn?ww1boost=550", id="boost"),
    ],
)
async def test_set_temperature_writes_the_active_target(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    devmode: int,
    boostactive: int,
    expected: str,
) -> None:
    """A new target goes to ww1boost during a boost, else to ww1target."""
    await _setup_device(
        hass,
        mock_config_entry,
        mock_device,
        {"devmode": devmode, "bstmode": 1},
        {"boostactive": boostactive},
    )
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 55},
        blocking=True,
    )
    assert _writes(mock_device) == [expected]


@pytest.mark.parametrize(
    ("devmode", "boostactive", "mode", "writes", "state"),
    [
        pytest.param(1, 0, STATE_OFF, ["devmode=0"], STATE_OFF, id="off"),
        pytest.param(0, 0, MODE_ACTIVE, ["devmode=1"], MODE_ACTIVE, id="on"),
        pytest.param(1, 0, MODE_ACTIVE, [], MODE_ACTIVE, id="already_on"),
        pytest.param(1, 1, MODE_ACTIVE, ["bststrt=0"], MODE_ACTIVE, id="stop_boost"),
        pytest.param(
            0,
            0,
            MODE_BOOST,
            ["devmode=1", "bststrt=1"],
            MODE_BOOST,
            id="boost_from_off",
        ),
        pytest.param(1, 0, MODE_BOOST, ["bststrt=1"], MODE_BOOST, id="boost"),
    ],
)
async def test_set_operation_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
    devmode: int,
    boostactive: int,
    mode: str,
    writes: list[str],
    state: str,
) -> None:
    """Each mode writes only what it needs; bstmode is never written."""
    await _setup_device(
        hass,
        mock_config_entry,
        mock_device,
        {"devmode": devmode, "bstmode": 1},
        {"boostactive": boostactive},
    )
    await hass.services.async_call(
        WATER_HEATER_DOMAIN,
        SERVICE_SET_OPERATION_MODE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: mode},
        blocking=True,
    )
    assert _writes(mock_device) == [f"/setup.jsn?{w}" for w in writes]
    current = hass.states.get(ENTITY_ID)
    assert current is not None
    assert current.state == state


async def test_boost_refused_without_boost_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """Boost needs boost mode, which the water heater does not switch on."""
    await _setup_device(hass, mock_config_entry, mock_device, {"bstmode": 0}, {})
    entity = (
        hass.data[DOMAIN][mock_config_entry.entry_id][COMM_HUB]
        .devices[0]
        .water_heaters[0]
    )

    with pytest.raises(ServiceValidationError) as err:
        await entity.async_set_operation_mode(MODE_BOOST)

    assert err.value.translation_key == "boost_mode_disabled"
    assert _writes(mock_device) == []


async def test_boost_start_failure_raises(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """A boost command the device does not take raises and changes nothing."""
    await _setup_device(hass, mock_config_entry, mock_device, {"bstmode": 1}, {})
    comm = hass.data[DOMAIN][mock_config_entry.entry_id][COMM_HUB]
    send = AsyncMock(side_effect=MyPVConnectionError)
    with (
        patch.object(comm.connections[MOCK_IP], "send", send),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            WATER_HEATER_DOMAIN,
            SERVICE_SET_OPERATION_MODE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_OPERATION_MODE: MODE_BOOST},
            blocking=True,
        )
    assert err.value.translation_key == "setup_write_failed"
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == MODE_ACTIVE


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
    assert state.state == MODE_ACTIVE
