"""Local setup, discovery and token renewal."""

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import zeroconf
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector, SelectSelectorConfig, TextSelector, TextSelectorConfig, TextSelectorType,
)

from .const import AUTO_TURN_ON, BODY_COLOR, DEFAULT_AUTO_TURN_ON, DEFAULT_COLOR, DOMAIN, PICTURES
from .discovery import credentials, direct, find_service, identity, session
from .protocol import Rejected, SyncleoError

SECRET = {
    vol.Required("secret"): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
}


def _option_fields(options):
    return {
        vol.Required(BODY_COLOR, default=options.get(BODY_COLOR, DEFAULT_COLOR)):
            SelectSelector(SelectSelectorConfig(options=list(PICTURES), translation_key=BODY_COLOR)),
        vol.Required(AUTO_TURN_ON, default=options.get(AUTO_TURN_ON, DEFAULT_AUTO_TURN_ON)): bool,
    }


class ThermostatOptions(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={**self.config_entry.options, **user_input})
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(_option_fields(self.config_entry.options))
        )


class ElectroluxFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """One entry per Syncleo MAC. Never store the full share link."""

    VERSION = 1
    _service: str | None = None
    _host = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return ThermostatOptions()

    async def async_step_zeroconf(self, discovery_info):
        try:
            mac = identity(discovery_info.properties)
        except ValueError:
            return self.async_abort(reason="unsupported")
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured(updates={"service": discovery_info.name})
        self._service = discovery_info.name
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        self.context["title_placeholders"] = {"device_id": self.unique_id.upper()}
        return await self._form("confirm", user_input)

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input.get("host", "").strip()
            if not host:
                return await self.async_step_link()
            try:
                mac, service, _ = await direct(host)
            except (ValueError, SyncleoError, OSError):
                errors["base"] = "cannot_find_ip"
            else:
                await self.async_set_unique_id(mac, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._host, self._service = host, service
                return await self.async_step_confirm()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Optional("host"): str}), errors=errors
        )

    async def async_step_link(self, user_input=None):
        return await self._form("link", user_input)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        await self.async_set_unique_id(entry.unique_id, raise_on_progress=False)
        self._service = entry.data["service"]
        self._host = entry.data.get("host", "")
        return await self._form("reconfigure", user_input)

    async def _form(self, step, user_input):
        errors = {}
        if user_input is not None:
            try:
                # Manual retries can use a different share, never a bare token.
                expected = None if step == "link" else self.unique_id
                mac, token = credentials(user_input["secret"], expected)
            except ValueError:
                errors["secret"] = "invalid_share"
            else:
                if step != "reconfigure":
                    await self.async_set_unique_id(mac, raise_on_progress=False)
                    self._abort_if_unique_id_configured()
                service = self._service
                try:
                    azc = await zeroconf.async_get_async_instance(self.hass)
                    if not service:
                        service = await find_service(azc, mac)
                    async with session(azc, service, mac, self._host, bytes.fromhex(token)) as link:
                        host = link.endpoint.host
                except Rejected:
                    errors["secret"] = "invalid_auth"
                except (SyncleoError, OSError, ValueError):
                    errors["base"] = "cannot_connect" if service else "not_found"
                else:
                    data = {"token": token, "service": service, "host": host}
                    if step == "reconfigure":
                        return self.async_update_reload_and_abort(
                            self._get_reconfigure_entry(), data=data
                        )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"ETV-16 · {mac.upper()}",
                        data=data,
                        options={
                            BODY_COLOR: user_input.get(BODY_COLOR, DEFAULT_COLOR),
                            AUTO_TURN_ON: user_input.get(AUTO_TURN_ON, DEFAULT_AUTO_TURN_ON),
                        },
                    )
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(
                SECRET if step == "reconfigure" else {**SECRET, **_option_fields(user_input or {})}
            ),
            errors=errors,
            description_placeholders={"device_id": (self.unique_id or "").upper()},
        )
