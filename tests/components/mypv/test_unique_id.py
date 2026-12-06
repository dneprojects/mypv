"""Tests for the serial number unique id, its migration and rediscovery."""

from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mypv.const import CONF_HOSTS, CONF_SERIALS, DEV_IP, DOMAIN
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_DISCOVERY,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .conftest import DeviceSpec, FakeWorld, healthy_spec
from .const import CONTROL_HTML, DATA_9S, MOCK_IP, MOCK_SERIAL, MYPV_DEV_9S, SETUP_9S

NEW_IP = "192.168.1.200"
IP_9S = "192.168.1.124"
SERIAL_9S = MYPV_DEV_9S["sn"]


def _spec_9s() -> DeviceSpec:
    return DeviceSpec(
        dev=MYPV_DEV_9S,
        json={"/data.jsn": DATA_9S, "/setup.jsn": SETUP_9S},
        text={"/control.html": CONTROL_HTML},
    )


def _legacy_entry(hosts: list[str], **kwargs: Any) -> MockConfigEntry:
    """An entry as created before 1.8.0."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"mypv_{hosts[0]}",
        data={DEV_IP: hosts[0], CONF_HOSTS: hosts},
        **kwargs,
    )


def _zeroconf(ip: str) -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address(ip),
        ip_addresses=[ip_address(ip)],
        hostname="mypv.local.",
        name="myPV._mypv._tcp.local.",
        port=80,
        type="_mypv._tcp.local.",
        properties={},
    )


async def test_zeroconf_discovery_creates_entry(
    hass: HomeAssistant, mock_device: FakeWorld, mock_setup_entry: AsyncMock
) -> None:
    """Zeroconf takes the same path as DHCP and keys the entry by serial."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf(MOCK_IP)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.parametrize(
    ("source", "data"),
    [
        pytest.param(
            SOURCE_DHCP,
            DhcpServiceInfo(ip=NEW_IP, hostname="mypv", macaddress="986d35000000"),
            id="dhcp",
        ),
        pytest.param(SOURCE_ZEROCONF, _zeroconf(NEW_IP), id="zeroconf"),
        pytest.param(SOURCE_DISCOVERY, {"ip": NEW_IP}, id="udp"),
    ],
)
async def test_rediscovery_at_new_ip_updates_the_host(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
    source: str,
    data: Any,
) -> None:
    """A known serial at a new address moves the entry there and reloads it."""
    entity_ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(
            entity_registry, setup_integration.entry_id
        )
    }
    mock_device.add(NEW_IP, mock_device.spec())

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=data
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert setup_integration.data[DEV_IP] == NEW_IP
    assert setup_integration.data[CONF_HOSTS] == [NEW_IP]
    assert setup_integration.data[CONF_SERIALS] == {MOCK_SERIAL: NEW_IP}
    assert setup_integration.state is ConfigEntryState.LOADED
    # The reload reads the device at its new address.
    assert any(
        ("/data.jsn", {}) in conn.requests
        for conn in mock_device.connections
        if conn._host == NEW_IP
    )
    # Entities are keyed by serial, so the move keeps them.
    assert {
        e.unique_id
        for e in er.async_entries_for_config_entry(
            entity_registry, setup_integration.entry_id
        )
    } == entity_ids


async def test_rediscovery_moves_one_device_of_a_multi_host_entry(
    hass: HomeAssistant, mock_device: FakeWorld
) -> None:
    """Only the moved device's host changes; the unique id stays the first's."""
    mock_device.add(IP_9S, _spec_9s())
    entry = _legacy_entry([MOCK_IP, IP_9S])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == MOCK_SERIAL
    assert entry.data[CONF_SERIALS] == {MOCK_SERIAL: MOCK_IP, SERIAL_9S: IP_9S}

    mock_device.add(NEW_IP, mock_device.spec(IP_9S))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DISCOVERY}, data={"ip": NEW_IP}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "already_configured"
    assert entry.data[DEV_IP] == MOCK_IP
    assert entry.data[CONF_HOSTS] == [MOCK_IP, NEW_IP]
    assert entry.data[CONF_SERIALS] == {MOCK_SERIAL: MOCK_IP, SERIAL_9S: NEW_IP}
    assert entry.unique_id == MOCK_SERIAL


async def test_migration_probes_the_first_host(
    hass: HomeAssistant, mock_device: FakeWorld
) -> None:
    """A pre-1.8.0 entry gets the serial number of its device as unique id."""
    entry = _legacy_entry([MOCK_IP])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == MOCK_SERIAL
    assert entry.minor_version == 2
    assert entry.data[CONF_SERIALS] == {MOCK_SERIAL: MOCK_IP}


async def test_migration_uses_the_device_registry(
    hass: HomeAssistant,
    mock_device: FakeWorld,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An unreachable single-host entry takes the serial from its device."""
    mock_device.spec().reachable = False
    entry = _legacy_entry([MOCK_IP])
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, MOCK_SERIAL)}
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.unique_id == MOCK_SERIAL
    assert entry.minor_version == 2


async def test_migration_keeps_the_old_id_when_the_serial_is_unknown(
    hass: HomeAssistant, mock_device: FakeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """Without a reachable device or a registry entry nothing changes."""
    mock_device.spec().reachable = False
    entry = _legacy_entry([MOCK_IP])
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == f"mypv_{MOCK_IP}"
    assert entry.minor_version == 1
    assert "Cannot read the serial number" in caplog.text


async def test_migration_keeps_the_old_id_of_a_duplicate(
    hass: HomeAssistant, mock_device: FakeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """Two entries for one device are reported instead of sharing an id."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        minor_version=2,
        data={DEV_IP: MOCK_IP, CONF_HOSTS: [MOCK_IP]},
    ).add_to_hass(hass)
    mock_device.add(NEW_IP, healthy_spec())
    entry = _legacy_entry([NEW_IP])
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == f"mypv_{NEW_IP}"
    assert entry.minor_version == 1
    assert "are the same myPV device" in caplog.text
