"""Tests for the myPV reconfigure flow."""

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.const import CONF_HOSTS, CONF_SERIALS, DEV_IP
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import FakeWorld
from .const import MOCK_IP, MOCK_SERIAL
from .test_unique_id import _spec_9s

NEW_IP = "192.168.1.200"


async def test_reconfigure_moves_the_host(
    hass: HomeAssistant, setup_integration: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """The same device at a new address is accepted and the entry reloaded."""
    mock_device.add(NEW_IP, mock_device.spec())
    result = await setup_integration.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: NEW_IP}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert setup_integration.data[DEV_IP] == NEW_IP
    assert setup_integration.data[CONF_HOSTS] == [NEW_IP]
    assert setup_integration.data[CONF_SERIALS] == {MOCK_SERIAL: NEW_IP}
    assert setup_integration.unique_id == MOCK_SERIAL


async def test_reconfigure_rejects_another_device(
    hass: HomeAssistant, setup_integration: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """A different serial number at the new address aborts."""
    mock_device.add(NEW_IP, _spec_9s())
    result = await setup_integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: NEW_IP}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert setup_integration.data[CONF_HOSTS] == [MOCK_IP]


async def test_reconfigure_cannot_connect(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An unreachable address shows an error."""
    result = await setup_integration.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: NEW_IP}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOSTS: "could_not_connect"}


async def test_reconfigure_sets_the_password(
    hass: HomeAssistant, setup_integration: MockConfigEntry, mock_device: FakeWorld
) -> None:
    """New firmware needs the password; a wrong or missing one is rejected."""
    spec = mock_device.spec()
    spec.https = True
    spec.needs_auth = True
    spec.password = "devicekey"
    result = await setup_integration.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: MOCK_IP}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: MOCK_IP, CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOSTS: MOCK_IP, CONF_PASSWORD: "devicekey"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert setup_integration.data[CONF_PASSWORD] == "devicekey"
