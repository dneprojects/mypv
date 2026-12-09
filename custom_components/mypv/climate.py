"""Space heating climate entity of myPV integration."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import COMM_HUB, DOMAIN
from .entity import MpvEntity

if TYPE_CHECKING:
    from .mypv_device import MpyDevice

# ``setup.jsn`` main mode of an AC.THOR heating a room instead of hot water.
MAINMODE_SPACE_HEATING = 6
# Both temperatures are stored in tenths of a degree.
_SCALE = 10
_TARGET_KEY = "rh1_target"
_DEVMODE_KEY = "devmode"


def has_space_heating(setup: dict[str, Any], data: dict[str, Any]) -> bool:
    """Return whether the device heats a room and reports its temperature."""
    return (
        setup.get("mainmode") == MAINMODE_SPACE_HEATING
        and data.get("temp1") is not None
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the space heating entities."""
    comm = hass.data[DOMAIN][entry.entry_id][COMM_HUB]

    for device in comm.devices:
        async_add_entities(device.climates)


class MpvClimate(MpvEntity, ClimateEntity):
    """Space heating of an AC.THOR in main mode 6."""

    _attr_name = None
    _attr_supported_features = (
        ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TARGET_TEMPERATURE
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.1
    # Range from the my-PV library's AC.THOR config; the device reports none.
    _attr_min_temp = 5
    _attr_max_temp = 95

    def __init__(self, device: MpyDevice) -> None:
        """Initialize the climate entity."""
        super().__init__(device, "climate")
        self._attr_translation_key = None
        self._attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]

    @property
    def hvac_mode(self) -> HVACMode:
        """Return whether the device is enabled."""
        return (
            HVACMode.HEAT if self.device.setup.get(_DEVMODE_KEY) == 1 else HVACMode.OFF
        )

    @property
    def native_current_temperature(self) -> float | None:
        """Return the room temperature."""
        return self._scaled(self.device.data.get("temp1"))

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target room temperature."""
        return self._scaled(self.device.setup.get(_TARGET_KEY))

    @staticmethod
    def _scaled(value: Any) -> float | None:
        return value / _SCALE if isinstance(value, (int, float)) else None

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

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Enable or disable the device."""
        await self._write(_DEVMODE_KEY, int(hvac_mode != HVACMode.OFF))

    async def async_turn_on(self) -> None:
        """Enable the device."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        """Disable the device."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, and the mode if given."""
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)
        await self._write(_TARGET_KEY, round(kwargs[ATTR_TEMPERATURE] * _SCALE))
