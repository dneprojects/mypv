"""Tests for the myPV diagnostics."""

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.const import COMM_HUB, DOMAIN
from custom_components.mypv.diagnostics import async_get_config_entry_diagnostics
from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import MOCK_IP, MOCK_SERIAL


async def test_diagnostics_redacts_identifiers(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Entry and device dumps keep the values but hide identifying fields."""
    hass.config_entries.async_update_entry(
        setup_integration, data={**setup_integration.data, CONF_PASSWORD: "secret"}
    )
    device = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB].devices[0]
    device.setup = {
        **device.setup,
        "ip": MOCK_IP,
        "macadr": "98:6d:35:00:00:01",
        "wifi_list": [{"ssid": "home"}],
        "wifi_signal": -60,
        "cloud_token": "abc",
        "devicekey": "dk123",
    }
    device.data = {**device.data, "sn": MOCK_SERIAL}

    result = await async_get_config_entry_diagnostics(hass, setup_integration)

    text = str(result)
    for secret in ("secret", MOCK_IP, "98:6d:35", "home", "abc", "dk123", MOCK_SERIAL):
        assert secret not in text
    assert result["entry"]["data"][CONF_PASSWORD] == REDACTED
    dev = result["devices"][0]
    assert dev["model"] == "AC ELWA 2"
    assert dev["serial_number_prefix"] == MOCK_SERIAL[:6]
    assert dev["setup"]["wifi_signal"] == -60
    assert dev["setup"]["wifi_list"] == REDACTED
    assert dev["data"]["power_elwa2"] == 1200
    assert dev["state"]["Control State"] == "HTTP"


async def test_diagnostics_without_a_loaded_entry(hass: HomeAssistant) -> None:
    """An entry that is not set up still dumps its redacted data."""
    entry = MockConfigEntry(domain=DOMAIN, data={"dev_ip": MOCK_IP})
    entry.add_to_hass(hass)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["entry"]["data"] == {"dev_ip": REDACTED}
    assert result["devices"] == []
