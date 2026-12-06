"""Tests for the myPV buttons."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.connection import MyPVConnectionError
from custom_components.mypv.const import COMM_HUB, DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_ENTITY_ID, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import FakeWorld
from .const import MOCK_IP
from .test_entities import PREFIX

RESTART = f"button.{PREFIX}_restart"


async def test_restart_button(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
) -> None:
    """Pressing restart sends ``reboot_device`` to setup.jsn."""
    state = hass.states.get(RESTART)
    assert state is not None
    assert state.attributes[ATTR_DEVICE_CLASS] == "restart"
    entry = entity_registry.async_get(RESTART)
    assert entry is not None
    assert entry.entity_category is EntityCategory.CONFIG

    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: RESTART}, blocking=True
    )

    assert "/setup.jsn?reboot_device=1" in mock_device.requested


async def test_restart_button_failure_raises(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A restart the device does not take is reported to the user."""
    comm = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB]
    send = AsyncMock(side_effect=MyPVConnectionError)
    with (
        patch.object(comm.connections[MOCK_IP], "send", send),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: RESTART}, blocking=True
        )
    assert err.value.translation_key == "firmware_command_failed"
