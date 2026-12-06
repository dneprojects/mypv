"""Tests for the myPV entities and their states."""

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from custom_components.mypv.const import COMM_HUB, CONF_HOSTS, DEV_IP, DOMAIN
from custom_components.mypv.sensor import MpvUpdateSensor
from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_PASSWORD,
    EVENT_STATE_CHANGED,
    STATE_UNKNOWN,
    UnitOfPower,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er

from .conftest import DeviceSpec, FakeWorld
from .const import CONTROL_HTML, DATA_9S, MOCK_IP, MOCK_SERIAL, MYPV_DEV_9S, SETUP_9S

PREFIX = "ac_elwa_2_123456"


async def test_sensor_states(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Sensor values are scaled and translated as expected."""
    # Temperature is reported in tenths of a degree -> scaled by 10.
    temp = hass.states.get(f"sensor.{PREFIX}_temperatur_1")
    assert temp is not None
    assert temp.state == "45.2"

    # Device state enum: control.html State=2 -> "boost_heat" (the raw myPV
    # operation-state value indexes the enum directly; 2 = boost backup).
    control_state = hass.states.get(f"sensor.{PREFIX}_control_state")
    assert control_state is not None
    assert control_state.state == "boost_heat"

    # Non-numeric sensor no longer raises; it keeps its raw string value.
    control_source = hass.states.get(f"sensor.{PREFIX}_control_source")
    assert control_source is not None
    assert control_source.state == "No Control"


async def test_control_entities(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Number, switch, select and binary sensor reflect the device setup."""
    target = hass.states.get(f"number.{PREFIX}_target_temperature")
    assert target is not None
    assert target.state == "50.0"  # ww1target 500 -> /10

    # Grid target is a plain watt value, written and read back unscaled.
    grid_target = hass.states.get(f"number.{PREFIX}_target_grid_power")
    assert grid_target is not None
    assert float(grid_target.state) == -50

    enable = hass.states.get(f"switch.{PREFIX}_enable_device")
    assert enable is not None
    assert enable.state == "on"  # devmode 1

    ctrl_type = hass.states.get(f"select.{PREFIX}_control_type")
    assert ctrl_type is not None
    assert ctrl_type.state == "http"  # ctrl 1 -> "HTTP"

    relais = hass.states.get(f"binary_sensor.{PREFIX}_relais")
    assert relais is not None
    assert relais.state == "on"  # rel1_out 1

    # Old firmware without sec_level has no encryption sensor.
    assert hass.states.get(f"sensor.{PREFIX}_encryption") is None


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(f"number.{PREFIX}_power_elwa_2", id="power"),
        pytest.param(f"number.{PREFIX}_pid_power_elwa_2", id="pid_power"),
    ],
)
async def test_power_controls_have_watt_unit(
    hass: HomeAssistant, setup_integration: MockConfigEntry, entity_id: str
) -> None:
    """Power controls report W, as their power device class requires (#63)."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfPower.WATT


async def test_encryption_sensor_reports_mode(
    hass: HomeAssistant, mock_device: FakeWorld
) -> None:
    """A mode-2 device exposes the encryption sensor as HTTPS+PW."""
    spec = mock_device.spec()
    spec.https = True
    spec.http_reads_open = False  # mode 2 redirects plain-HTTP reads
    spec.sec_level = 2
    spec.needs_auth = True
    spec.password = "secret"

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"mypv_{MOCK_IP}",
        data={DEV_IP: MOCK_IP, CONF_HOSTS: [MOCK_IP], CONF_PASSWORD: "secret"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    encryption = hass.states.get(f"sensor.{PREFIX}_encryption")
    assert encryption is not None
    assert encryption.state == "https_pw"  # sec_level 2 -> HTTPS+PW


async def test_energy_sensor_name_is_translated(
    hass: HomeAssistant,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
) -> None:
    """Energy sensors resolve their name via translation_key, not _attr_name.

    IntegrationSensor sets an explicit name; unless it is removed Home
    Assistant skips the translation and the name stays English.
    """
    hass.config.language = "de"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"mypv_{MOCK_IP}",
        data={DEV_IP: MOCK_IP, CONF_HOSTS: [MOCK_IP]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{MOCK_SERIAL}_Energy consumption"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["friendly_name"] == "AC ELWA 2 123456 Energieverbrauch"


async def test_diagnostic_sensors_disabled_by_default(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Noisy/redundant sensors are registered but disabled by default."""
    entity_id = f"sensor.{PREFIX}_volt_l1"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    # Disabled entities have no state.
    assert hass.states.get(entity_id) is None


async def test_energy_sensors_bind_to_the_translated_power_sensor(
    hass: HomeAssistant,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
) -> None:
    """Energy sensors integrate the real power entity, whatever it is named.

    The power sensor's entity id follows its *translated* display name
    (``Power ELWA-2`` -> ``Leistung ELWA-2``), so a source id built from the
    English description name points at an entity that does not exist: the
    integration never receives a reading and the energy sensors stay at 0
    without a unit. Only the unique id is language-proof.
    """
    hass.config.language = "de"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"mypv_{MOCK_IP}",
        data={DEV_IP: MOCK_IP, CONF_HOSTS: [MOCK_IP]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    power_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{MOCK_SERIAL}_Power ELWA-2"
    )
    assert power_entity_id is not None
    # The German name drives the entity id -- this is what the old, string-built
    # source id got wrong.
    assert "leistung" in power_entity_id

    for name in (
        "Energy consumption",
        "Energy consumption daily",
        "Energy consumption monthly",
    ):
        energy_entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{MOCK_SERIAL}_{name}"
        )
        assert energy_entity_id is not None
        state = hass.states.get(energy_entity_id)
        assert state is not None
        assert state.attributes["source"] == power_entity_id


async def test_9s_entities_without_a_control_value_timeout(
    hass: HomeAssistant,
    mock_device: FakeWorld,
    entity_registry: er.EntityRegistry,
) -> None:
    """A device whose setup carries no ``tout`` still gets its number entity.

    The control value timeout entity is created for every non-Solthor device,
    but not every model reports the key. Reading it unguarded raised while the
    entity was being added, so it never appeared ("Error adding entity ...
    KeyError: 'tout'").
    """
    mock_device.add(
        MOCK_IP,
        DeviceSpec(
            dev=MYPV_DEV_9S,
            json={"/data.jsn": DATA_9S, "/setup.jsn": SETUP_9S},
            text={"/control.html": CONTROL_HTML},
        ),
    )
    assert "tout" not in SETUP_9S

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"mypv_{MOCK_IP}",
        data={DEV_IP: MOCK_IP, CONF_HOSTS: [MOCK_IP]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "number", DOMAIN, f"{MYPV_DEV_9S['sn']}_Control Value Timeout"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    # The output status sensor keeps its state class even though this device
    # reports rel1_out as a plain int (issue #50 covers the string case).
    out_status = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{MYPV_DEV_9S['sn']}_Output status"
    )
    assert out_status is not None
    out_state = hass.states.get(out_status)
    assert out_state is not None
    assert out_state.attributes["state_class"] == SensorStateClass.MEASUREMENT


async def test_energy_counter_restored_without_a_zero(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device: FakeWorld,
) -> None:
    """After a restart the energy counter shows its restored value, never 0 (#61)."""
    entity_id = f"sensor.{PREFIX}_energy_consumption"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, "492.09"),
                {
                    "native_value": 492.09,
                    "native_unit_of_measurement": "kWh",
                    "source_entity": None,
                    "last_valid_state": "492.09",
                },
            )
        ],
    )
    states: list[str] = []

    @callback
    def _record(event: Event) -> None:
        if event.data["entity_id"] == entity_id and event.data["new_state"]:
            states.append(event.data["new_state"].state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, _record)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert states
    assert float(states[0]) == 492.09
    assert all(float(state) != 0 for state in states)


async def test_update_state_sensor_reports_failure(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """``upd_state`` 99 is shown as a failed update."""
    device = hass.data[DOMAIN][setup_integration.entry_id][COMM_HUB].devices[0]
    sensor = next(s for s in device.sensors if isinstance(s, MpvUpdateSensor))
    device.data["upd_state"] = 99
    assert sensor.native_value == "update_failed"
    assert "update_failed" in sensor.options
