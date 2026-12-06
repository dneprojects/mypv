"""Tests for the daily firmware update check."""

from unittest.mock import AsyncMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.communicate import _CHECK_FWUPD_INTERVAL
from custom_components.mypv.connection import MyPVConnectionError
from custom_components.mypv.const import COMM_HUB, DOMAIN
from homeassistant.core import HomeAssistant

from .conftest import FakeWorld, healthy_spec
from .const import DATA_JSN, MOCK_IP

CHECK = "/setup.jsn?check_fwupd=1"


async def test_check_sent_once_a_day(
    hass: HomeAssistant, setup_integration: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """The first poll asks for new firmware, the next one only a day later."""
    comm = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB]
    assert mock_device.requested.count(CHECK) == 1

    await comm.async_refresh()
    assert mock_device.requested.count(CHECK) == 1

    later = comm.devices[0].next_check_fwupd + 1
    with patch("custom_components.mypv.communicate.time.monotonic", return_value=later):
        await comm.async_refresh()
    assert mock_device.requested.count(CHECK) == 2
    assert comm.devices[0].next_check_fwupd == later + _CHECK_FWUPD_INTERVAL


async def test_check_skipped_without_update_support(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """A device that reports no update keys is not asked."""
    spec = healthy_spec()
    data = {
        key: value
        for key, value in DATA_JSN.items()
        if key not in ("fwversionlatest", "upd_percentage")
    }
    spec.json["/data.jsn"] = data
    mock_device.add(MOCK_IP, spec)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert CHECK not in mock_device.requested


async def test_check_failure_does_not_fail_the_poll(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A failing check is swallowed and not repeated before the interval."""
    comm = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB]
    device = comm.devices[0]
    device.next_check_fwupd = 0.0
    send = AsyncMock(side_effect=MyPVConnectionError)
    with patch.object(comm.connections[MOCK_IP], "send", send):
        await comm.async_refresh()
        await comm.async_refresh()
    assert comm.last_update_success
    send.assert_awaited_once()
