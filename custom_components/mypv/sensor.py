"""Sensors of myPV integration."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import inspect
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.integration.sensor import IntegrationSensor, UnitOfTime
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .const import COMM_HUB, DOMAIN, MpvDescription
from .entity import MpvEntity

if TYPE_CHECKING:
    from .mypv_device import MpyDevice

_LOGGER = logging.getLogger(__name__)

# ``IntegrationSensor.__init__`` took ``hass`` as its only positional argument
# until Home Assistant 2026.8, where it became keyword-only, with an optional
# ``device`` in place of the device lookup it used ``hass`` for. Both core
# versions are supported, so pick the call shape from the actual signature.
_INTEGRATION_SENSOR_TAKES_HASS = (
    "hass" in inspect.signature(IntegrationSensor.__init__).parameters
)
# 2026.11 requires ``device_class``; ``None`` keeps deriving it from the source.
_INTEGRATION_SENSOR_TAKES_DEVICE_CLASS = (
    "device_class" in inspect.signature(IntegrationSensor.__init__).parameters
)


def integration_sensor_args(
    hass: HomeAssistant, source_entity: str, name: str, unique_id: str
) -> dict[str, Any]:
    """Return the ``IntegrationSensor.__init__`` arguments for this core version.

    ``device`` is deliberately left unset on 2026.8 and later: the entity is
    bound to the myPV device through the device info from ``MpvEntity`` anyway.
    """
    args: dict[str, Any] = {
        "source_entity": source_entity,
        "name": name,
        "round_digits": 1,
        "integration_method": "trapezoidal",
        "unit_prefix": "k",
        "unit_time": UnitOfTime.HOURS,
        "unique_id": unique_id,
        "max_sub_interval": timedelta(seconds=10),
    }
    if _INTEGRATION_SENSOR_TAKES_HASS:
        args["hass"] = hass
    if _INTEGRATION_SENSOR_TAKES_DEVICE_CLASS:
        args["device_class"] = None
    return args


# Divisor turning an integral of the source power into kWh, by source unit.
_KWH_DIVISOR: dict[str, int] = {
    UnitOfPower.WATT: 1000,
    UnitOfPower.KILO_WATT: 1,
}

# Map a unit of measurement to the matching sensor device class.
_DEVICE_CLASS_BY_UNIT: dict[str, SensorDeviceClass] = {
    UnitOfTemperature.CELSIUS: SensorDeviceClass.TEMPERATURE,
    UnitOfElectricCurrent.AMPERE: SensorDeviceClass.CURRENT,
    UnitOfElectricPotential.VOLT: SensorDeviceClass.VOLTAGE,
    UnitOfPower.WATT: SensorDeviceClass.POWER,
    UnitOfEnergy.KILO_WATT_HOUR: SensorDeviceClass.ENERGY,
    UnitOfFrequency.HERTZ: SensorDeviceClass.FREQUENCY,
}

# Sensors that are added as diagnostic and disabled by default. Network
# addresses, screen/fan diagnostics, the firmware versions and update states
# (already represented by the update entities), the power-unit temperature and
# the mains voltages of all three phases.
_DIAGNOSTIC_DISABLED_KEYS = frozenset(
    {
        "cur_ip",
        "cur_sn",
        "cur_gw",
        "cur_dns",
        "screen_mode_flag",
        "fan_speed",
        "fwversion",
        "psversion",
        "p9sversion",
        "upd_state",
        "ps_upd_state",
        "p9s_upd_state",
        "temp_ps",
        "volt_mains",
        "volt_L2",
        "volt_L3",
    }
)

# Device state enums, keyed by the raw ``control.html`` "State" value (the myPV
# operation-state / screen-icon code). Values 0-4 are confirmed against live
# AC-ELWA-2 device captures (State=1 heats, State=2 boosts, State=4 no control)
# and the my-PV AC-THOR "Documentation Controls" Footnote 3; State=3 is "set
# temperature reached". The raw value indexes this dict directly (no offset).
#
# NOTE: the ``>=200`` power-stage error codes are category-confirmed (the docs
# say ">=200 = power stage error states") but the individual labels, plus the
# 20/21/22 Legionella/disabled/blocked entries, come from the my-PV "status
# codes" list and are NOT yet verified to appear in this field — best-effort,
# verify on a device / via my-PV support.
DEV_STATE_ENUM_SOLTHOR: dict[int, str] = {
    0: "Standby",
    1: "Heat",
    2: "Boost heat",
    3: "Heat finished",
    4: "No control",
    # SolThor (DC) specials below are unverified for this field:
    7: "Startup DC-heating",
    21: "Legionella-Boost active",
    22: "Device disabled",
    23: "Device blocked",
}
DEV_STATE_ENUM: dict[int, str] = {
    0: "Standby",
    1: "Heat",
    2: "Boost heat",
    3: "Heat finished",
    4: "No control",
    # Best-effort / unverified for this field:
    20: "Legionella-Boost active",
    21: "Device disabled",
    22: "Device blocked",
    201: "STL triggered",
    202: "Power stage overtemp",
    203: "Power stage PCB temp probe fault",
    204: "Hardware fault",
    205: "ELWA Temp Sensor fault",
    209: "Mainboard Error",
}
UPDATE_STATE_ENUM_SOLTHOR: dict[int, str] = {
    0: "State not available",
    1: "No new fw available",
    2: "New fw available",
    3: "Download started (ini)",
    4: "Download started (bin)",
    5: "Download started (other)",
    6: "Download interrupted",
    7: "Download finished, waiting for installation",
}
UPDATE_STATE_ENUM: dict[int, str] = {
    0: "No new fw available",
    1: "New fw available",
    2: "Download started (ini)",
    3: "Download started (bin)",
    4: "Download started (other)",
    5: "Download interrupted",
    10: "Download finished, waiting for installation",
    99: "Update failed",
}

# http-control encryption mode (setup ``sec_level``).
ENCRYPTION_ENUM: dict[int, str] = {
    0: "HTTP",
    1: "HTTPS",
    2: "HTTPS+PW",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add all myPV sensor entities."""
    comm = hass.data[DOMAIN][entry.entry_id][COMM_HUB]

    for device in comm.devices:
        async_add_entities(device.sensors)


class MpvSensor(MpvEntity, SensorEntity):
    """Representation of myPV sensors."""

    _attr_state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT
    # Subclasses publishing a value derived from the raw reading pin their own
    # state class and set this to False, so the check below leaves it alone.
    _state_class_from_reading = True

    def __init__(self, device: MpyDevice, key: str, info: MpvDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device, info.name)
        self._key = key
        self._unit = info.unit
        self._type = info.kind
        self._last_value: Any = None
        self._attr_native_unit_of_measurement = info.unit
        self._attr_device_class = (
            _DEVICE_CLASS_BY_UNIT.get(info.unit) if info.unit else None
        )
        # Keep MEASUREMENT for numeric readings (including unitless ones like
        # meter power sums), but drop it for non-numeric values (versions, IPs,
        # status text): HA rejects a measurement with a non-numeric value and
        # would record meaningless long-term statistics for it.
        #
        # Only an actually present reading may take the state class away. A
        # missing one says nothing about the type -- ``sensor_always`` entities
        # (Surplus) are built before their first value arrives, and dropping
        # the state class for them made it depend on whether the device
        # happened to report the key at startup, which flipped it between
        # restarts and raised "no longer has a state class" repairs.
        sample = device.data.get(key)
        if sample is None:
            sample = device.setup.get(key)
        is_numeric = isinstance(sample, (int, float)) and not isinstance(sample, bool)
        if (
            self._state_class_from_reading
            and info.unit is None
            and sample is not None
            and not is_numeric
        ):
            self._attr_state_class = None
        if (
            key.split("_", maxsplit=1)[0] in ("power1", "power2", "power3")
            or key in _DIAGNOSTIC_DISABLED_KEYS
        ):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            # Entity will initially be disabled
            self._attr_entity_registry_enabled_default = False

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        try:
            state = self.device.data[self._key]
        except KeyError, TypeError:
            state = self._last_value
        if state is None:
            return
        if self._unit == UnitOfFrequency.HERTZ:
            state = state / 1000
        if self._unit == UnitOfTemperature.CELSIUS:
            state = state / 10
        if self._unit == UnitOfElectricCurrent.AMPERE:
            state = state / 10
        self._last_value = state
        self._attr_native_value = state
        self.async_write_ha_state()


class MpvOutStatSensor(MpvSensor):
    """Return output state from last digit for AC-Thor 9s."""

    # Always a digit, whatever ``rel1_out`` looks like on the wire. Some 9s
    # report it as a JSON string, and the base class judges the state class by
    # the raw reading -- which is not what this entity publishes.
    _attr_state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT
    _state_class_from_reading = False

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        value = self.device.data[self._key]
        if isinstance(value, int):
            str_number = str(value).zfill(4)
        elif isinstance(value, str):
            str_number = value
        else:
            _LOGGER.warning("Unexpected type for output status sensor value: %r", value)
            str_number = "0000"
        self._attr_native_value = int(str_number[-1])  # Get the last digit
        self.async_write_ha_state()


class MpvUpdateSensor(MpvSensor):
    """Return firmware update state as an enum sensor."""

    def __init__(self, device: MpyDevice, key: str, info: MpvDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device, key, info)
        self._last_value = 0
        self._enum = (
            UPDATE_STATE_ENUM_SOLTHOR
            if device.model == "Solthor"
            else UPDATE_STATE_ENUM
        )
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_state_class = None
        self._attr_options = [slugify(value) for value in self._enum.values()]

    @property
    def native_value(self) -> str | None:
        """Return the state of the device."""
        value = self.device.data.get(self._key)
        if value is not None:
            self._last_value = value
        display = self._enum.get(self._last_value)
        return slugify(display) if display is not None else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class MpvDevStatSensor(MpvSensor):
    """Return device state as an enum sensor."""

    def __init__(self, device: MpyDevice, key: str, info: MpvDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device, key, info)
        # -1 = no valid reading yet (and the value used when "State" is missing);
        # it is not in the enum, so native_value reports "unknown" until a real
        # state arrives.
        self._last_value = -1
        self._enum = (
            DEV_STATE_ENUM_SOLTHOR if device.model == "Solthor" else DEV_STATE_ENUM
        )
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_state_class = None
        self._attr_options = [slugify(value) for value in self._enum.values()]

    @property
    def native_value(self) -> str | None:
        """Return the state of the device."""
        # device.state is the raw control.html "State" value and indexes the
        # enum directly. It is -1 when the device did not report a state; keep
        # the last known value in that case.
        if self.device.state is not None and self.device.state >= 0:
            self._last_value = self.device.state
        display = self._enum.get(self._last_value)
        return slugify(display) if display is not None else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class MpvEncSensor(MpvSensor):
    """Return the http-control encryption mode (setup ``sec_level``) as an enum."""

    def __init__(self, device: MpyDevice, key: str, info: MpvDescription) -> None:
        """Initialize the sensor."""
        super().__init__(device, key, info)
        self._enum = ENCRYPTION_ENUM
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_state_class = None
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_options = [slugify(value) for value in self._enum.values()]

    @property
    def native_value(self) -> str | None:
        """Return the encryption mode as a slugified enum option."""
        value = self.device.setup.get(self._key)
        display = self._enum.get(value) if value is not None else None
        return slugify(display) if display is not None else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()


class MpvEnergySensor(IntegrationSensor, MpvSensor):
    """Return energy state by integrating power consumption."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(
        self,
        device: MpyDevice,
        key: str,
        info: MpvDescription,
        source: MpvDescription,
        tz: Any,
    ) -> None:
        """Initialize the sensor."""
        self._last_value: float = 0
        self._last_reset: datetime | None = None
        self.ha_timezone = tz
        # The power sensor this integrates. Its entity id is *not* predictable
        # from the English description name: the display name is translated
        # (``Power ELWA-2`` -> ``Leistung ELWA-2``) and the entity id derives
        # from that, and the user may rename it afterwards. Only the unique id
        # is stable, so the real entity id is looked up in the entity registry
        # once the platform has been set up (see ``async_added_to_hass``).
        self._source_unique_id = f"{device.serial_number}_{source.name}"

        # Explicitly initialize both superclasses
        IntegrationSensor.__init__(
            self,
            **integration_sensor_args(
                device.comm.hass,
                # Placeholder only; rebound to the registered entity id on add.
                source_entity=f"sensor.{slugify(device.name + '_' + source.name)}",
                name=info.name,
                unique_id=f"{device.serial_number}_{info.name}",
            ),
        )
        MpvSensor.__init__(self, device, key, info)
        # IntegrationSensor.__init__ sets an explicit _attr_name. As long as
        # _attr_name exists (even as None) Home Assistant skips the
        # translation_key, so remove it entirely to get the translated name
        # like every other entity.
        del self._attr_name

    async def async_added_to_hass(self) -> None:
        """Bind the integration to the power sensor's real entity id.

        The id built at construction assumes the untranslated display name, so
        on a non-English installation (or after the user renamed the sensor) it
        points at an entity that does not exist: the integration then never
        receives a power reading, the energy sensors stay at 0 and carry no
        unit. The unique id is language- and rename-proof, so resolve through
        the registry -- by now the power sensor is registered, it is added
        ahead of the energy sensors on the same platform.
        """
        if source_entity_id := er.async_get(self.hass).async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, self._source_unique_id
        ):
            self._sensor_source_id = source_entity_id
            self._source_entity = source_entity_id
        else:
            _LOGGER.warning(
                "No power sensor found for %s; energy integration stays at 0",
                self._source_unique_id,
            )
        await super().async_added_to_hass()
        # Show the restored counter at once, not 0 until the first poll (#61).
        if self._state is not None:
            self._last_value = float(self._state)

    def _calculate_unit(self, source_unit: str) -> str:
        """Return kWh whatever unit the power sensor is displayed in."""
        # Core derives the unit from the source *state*, which carries the unit
        # the user picked in the entity settings: kW there gave "kkWh".
        if (divisor := _KWH_DIVISOR.get(source_unit)) is None:
            return super()._calculate_unit(source_unit)
        self._unit_prefix = divisor
        return UnitOfEnergy.KILO_WATT_HOUR

    @property
    def native_value(self) -> Decimal:
        """Return the state of the device."""
        return Decimal(self._last_value)

    @property
    def last_reset(self) -> datetime | None:
        """Return last reset of sensor."""
        return self._last_reset

    async def async_update(self) -> None:
        """Update the sensor state."""
        await self.async_get_last_sensor_data()
        if self._state is None:
            self._state = Decimal("0.0")
            self._last_value = 0.0
            return
        try:
            self._last_value = float(self._state)
        except ValueError:
            _LOGGER.error("Failed to convert state to float: %s", self._state)
            self._last_value = 0.0

    async def async_reset(self) -> None:
        """Reset the sensor's state."""
        _LOGGER.info("Resetting energy sensor %s", self.entity_id)
        self._state = Decimal("0.0")
        self._last_reset = datetime.now(UTC)
        self.async_write_ha_state()


class MpvEnergyDailySensor(MpvEnergySensor):
    """Return energy state by integrating power consumption, reset daily."""

    def __init__(
        self,
        device: MpyDevice,
        key: str,
        info: MpvDescription,
        source: MpvDescription,
        tz: Any,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, key, info, source, tz)
        self._last_reset = datetime.now(self.ha_timezone)

    async def async_update(self) -> None:
        """Update the sensor state."""
        await self.async_get_last_sensor_data()
        if (
            self._last_reset is None
            or datetime.now(self.ha_timezone).date() != self._last_reset.date()
        ):
            await self.async_reset()
        if self._state is None:
            self._state = Decimal("0.0")
            self._last_value = 0.0
            return
        try:
            self._last_value = float(self._state)
        except ValueError:
            _LOGGER.error("Failed to convert state to float: %s", self._state)
            self._last_value = 0.0


class MpvEnergyMonthlySensor(MpvEnergySensor):
    """Return energy state by integrating power consumption, reset monthly."""

    def __init__(
        self,
        device: MpyDevice,
        key: str,
        info: MpvDescription,
        source: MpvDescription,
        tz: Any,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, key, info, source, tz)
        self._last_reset = datetime.now(self.ha_timezone)

    async def async_update(self) -> None:
        """Update the sensor state."""
        await self.async_get_last_sensor_data()
        if (
            self._last_reset is None
            or datetime.now(self.ha_timezone).month != self._last_reset.month
        ):
            await self.async_reset()
        if self._state is None:
            self._state = Decimal("0.0")
            self._last_value = 0.0
            return
        try:
            self._last_value = float(self._state)
        except ValueError:
            _LOGGER.error("Failed to convert state to float: %s", self._state)
            self._last_value = 0.0
