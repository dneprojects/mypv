"""Hot water entity of myPV integration."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.water_heater import (
    STATE_ELECTRIC,
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .climate import MAINMODE_SPACE_HEATING
from .const import COMM_HUB, DOMAIN
from .entity import MpvEntity
from .number import SETUP_NUMBERS

if TYPE_CHECKING:
    from .mypv_device import MpyDevice

_TARGET_KEY = "ww1target"
_DEVMODE_KEY = "devmode"
# Same bounds and scaling as the "Target Temperature" number entity.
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
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = _TARGET.min_value
    _attr_max_temp = _TARGET.max_value
    _attr_target_temperature_step = _TARGET.step

    def __init__(self, device: MpyDevice) -> None:
        """Initialize the water heater entity."""
        super().__init__(device, "water_heater")
        self._attr_translation_key = None
        self._attr_operation_list = [STATE_OFF, STATE_ELECTRIC]

    @property
    def current_operation(self) -> str:
        """Return whether the device is enabled."""
        return STATE_ELECTRIC if self.device.setup.get(_DEVMODE_KEY) == 1 else STATE_OFF

    @property
    def current_temperature(self) -> float | None:
        """Return the water temperature."""
        return self._scaled(self.device.data.get("temp1"))

    @property
    def target_temperature(self) -> float | None:
        """Return the target water temperature."""
        return self._scaled(self.device.setup.get(_TARGET_KEY))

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

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature."""
        await self._write(_TARGET_KEY, round(kwargs[ATTR_TEMPERATURE] * _TARGET.scale))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the device."""
        await self._write(_DEVMODE_KEY, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the device."""
        await self._write(_DEVMODE_KEY, 0)

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """Switch between off and electric heating."""
        await self._write(_DEVMODE_KEY, 0 if operation_mode == STATE_OFF else 1)
