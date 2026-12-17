"""Home Assistant climate entity for one local ETV-16."""

import asyncio
from contextlib import suppress

from homeassistant.components import zeroconf
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.climate.const import ATTR_HVAC_MODE
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo

from .client import Thermostat
from .const import AUTO_TURN_ON, BODY_COLOR, DEFAULT_AUTO_TURN_ON, DEFAULT_COLOR, DOMAIN, PICTURES
from .discovery import session
from .protocol import MAX_TEMP, MIN_TEMP, OFF, State, SyncleoError

PARALLEL_UPDATES = 0  # Each thermostat serializes its own writes.


async def async_setup_entry(hass, entry, async_add_entities):
    azc = await zeroconf.async_get_async_instance(hass)
    async_add_entities([FloorThermostat(entry, azc)])


class FloorThermostat(ClimateEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_available = False
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = 0.1
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, entry, azc):
        self._entry = entry
        self._attr_unique_id = entry.unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            manufacturer="Electrolux",
            model="ETV-16",
            name=entry.title,
        )

        def open_session():
            return session(
                azc, entry.data["service"], entry.unique_id,
                entry.data.get("host", ""), bytes.fromhex(entry.data["token"]),
            )

        self._client = Thermostat(open_session, self._update)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self._entry.add_update_listener(self._options_changed))
        self._task = self._entry.async_create_background_task(
            self.hass, self._client.run(), f"ETV-16 {self._attr_unique_id[-4:]}"
        )

    @property
    def entity_picture(self) -> str:
        color = self._entry.options.get(BODY_COLOR, DEFAULT_COLOR)
        return f"/{DOMAIN}/{color if color in PICTURES else DEFAULT_COLOR}.png"

    async def _options_changed(self, hass, entry):
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        await super().async_will_remove_from_hass()

    @callback
    def _update(self, state: State | None):
        self._attr_available = state is not None
        if state is not None:
            # Only persist an address after authentication and a complete state snapshot.
            endpoint = self._client.endpoint
            if endpoint.host != self._entry.data.get("host"):
                self.hass.config_entries.async_update_entry(
                    self._entry, data={**self._entry.data, "host": endpoint.host}
                )
            self._attr_current_temperature = state.current
            self._attr_target_temperature = state.target
            self._attr_hvac_mode = HVACMode.OFF if state.mode == OFF else HVACMode.HEAT
            # Keep the raw flag until its physical meaning is verified on the ETV-16.
            self._attr_extra_state_attributes = {
                "firmware": endpoint.firmware,
                "address_source": endpoint.source,
                "syncleo_mode": state.mode,
                "error_code": state.error,
                "program_data_10": state.program_10,
            }
        self.async_write_ha_state()

    async def _change(self, mode=None, temperature=None):
        if mode is not None and mode not in self._attr_hvac_modes:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_mode")
        try:
            await self._client.set(
                heat=None if mode is None else mode == HVACMode.HEAT,
                target=temperature,
                auto_turn_on=self._entry.options.get(AUTO_TURN_ON, DEFAULT_AUTO_TURN_ON),
            )
        except ValueError as exc:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_target"
            ) from exc
        except (SyncleoError, OSError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unconfirmed"
            ) from exc

    async def async_set_temperature(self, **kwargs):
        await self._change(kwargs.get(ATTR_HVAC_MODE), kwargs[ATTR_TEMPERATURE])

    async def async_set_hvac_mode(self, hvac_mode):
        await self._change(hvac_mode)

    async def async_turn_on(self):
        await self._change(HVACMode.HEAT)

    async def async_turn_off(self):
        await self._change(HVACMode.OFF)
