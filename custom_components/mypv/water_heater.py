"""Hot water entity of myPV integration."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .climate import MAINMODE_SPACE_HEATING
from .const import COMM_HUB, DOMAIN
from .entity import MpvEntity
from .number import SETUP_NUMBERS

if TYPE_CHECKING:
    from .mypv_device import MpyDevice

_TARGET_KEY = "ww1target"
_BOOST_TARGET_KEY = "ww1boost"
_DEVMODE_KEY = "devmode"
_BSTMODE_KEY = "bstmode"
# Own operation modes, translated by the integration.
MODE_BOOST = "boost"
MODE_ACTIVE = "active"
# Same bounds and scaling as the "Target Temperature" number entity; the boost
# temperature number uses identical ones.
_TARGET = SETUP_NUMBERS[_TARGET_KEY]


def has_hot_water(setup: dict[str, Any], data: dict[str, Any]) -> bool:
    """Return whether the device heats water, as core ``my_pv`` decides it."""
    return (
        setup.get("mainmode") != MAINMODE_SPACE_HEATING
        and setup.get(_TARGET_KEY) is not None
        and data.get("temp1") is not None
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the water heater entities."""
    comm = hass.data[DOMAIN][entry.entry_id][COMM_HUB]

    for device in comm.devices:
        async_add_entities(device.water_heaters)


class MpvWaterHeater(MpvEntity, WaterHeaterEntity):
    """Hot water of a device, next to its individual entities."""

    _attr_name = None
    _attr_supported_features = (
        WaterHeaterEntityFeature.TARGET_TEMPERATURE
        | WaterHeaterEntityFeature.ON_OFF
        | WaterHeaterEntityFeature.OPERATION_MODE
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = _TARGET.min_value
    _attr_max_temp = _TARGET.max_value
    _attr_target_temperature_step = _TARGET.step

    def __init__(self, device: MpyDevice) -> None:
        """Initialize the water heater entity."""
        super().__init__(device, "water_heater")
        # Translates the modes only; the name stays the device's.
        self._attr_translation_key = "water_heater"

    @property
    def _enabled(self) -> bool:
        return self.device.setup.get(_DEVMODE_KEY) == 1

    @property
    def _boost_mode(self) -> bool:
        # Same reading as the "Enable Boost Mode" switch.
        return self.device.setup.get(_BSTMODE_KEY) == 1

    @property
    def _boosting(self) -> bool:
        return bool(self.device.data.get("boostactive"))

    @property
    def operation_list(self) -> list[str]:
        """Return the modes; Boost only while boost mode is enabled."""
        modes = [MODE_ACTIVE, STATE_OFF]
        if self._boost_mode:
            modes.insert(0, MODE_BOOST)
        return modes

    @property
    def current_operation(self) -> str:
        """Return off, PV heating or a running boost."""
        if not self._enabled:
            return STATE_OFF
        return MODE_BOOST if self._boosting else MODE_ACTIVE

    @property
    def native_current_temperature(self) -> float | None:
        """Return the water temperature."""
        return self._scaled(self.device.data.get("temp1"))

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target of the active mode."""
        return self._scaled(self.device.setup.get(self._target_key))

    @property
    def _target_key(self) -> str:
        return (
            _BOOST_TARGET_KEY if self.current_operation == MODE_BOOST else _TARGET_KEY
        )

    @staticmethod
    def _scaled(value: Any) -> float | None:
        return value / _TARGET.scale if isinstance(value, (int, float)) else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()

    async def _write(self, key: str, value: int) -> None:
        """Write a setup value, adopting it only once the device took it."""
        if not await self.comm.set_number(self.device, key, value):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="setup_write_failed",
            )
        self.device.setup = {**self.device.setup, key: value}
        self.async_write_ha_state()

    async def _boost(self, start: bool) -> None:
        """Start or stop the manual boost, like the boost buttons."""
        if not await self.comm.activate_boost(self.device, int(start)):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="setup_write_failed",
            )
        self.device.data = {**self.device.data, "boostactive": int(start)}
        self.async_write_ha_state()

    async def _enable(self) -> None:
        if not self._enabled:
            await self._write(_DEVMODE_KEY, 1)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target of the active mode."""
        await self._write(
            self._target_key, round(kwargs[ATTR_TEMPERATURE] * _TARGET.scale)
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the device."""
        await self._write(_DEVMODE_KEY, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the device."""
        await self._write(_DEVMODE_KEY, 0)

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """Switch off, to PV heating or to a manual boost."""
        if operation_mode == STATE_OFF:
            await self._write(_DEVMODE_KEY, 0)
            return
        if operation_mode == MODE_BOOST:
            # Boost mode is the user's setting; never written from here.
            if not self._boost_mode:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="boost_mode_disabled",
                )
            await self._enable()
            await self._boost(True)
            return
        await self._enable()
        if self._boosting:
            await self._boost(False)
