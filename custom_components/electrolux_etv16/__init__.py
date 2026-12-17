"""Local control of Electrolux ETV-16 floor thermostats."""

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, PICTURES

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.CLIMATE]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Expose just the two public product images, once for all entries."""
    await hass.http.async_register_static_paths([
        StaticPathConfig(f"/{DOMAIN}/{color}.png", str(Path(__file__).parent / filename))
        for color, filename in PICTURES.items()
    ])
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Each entry owns exactly one thermostat."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
