"""Adapter tests with small stand-ins for the HA APIs unavailable on Windows."""

import asyncio
from contextlib import asynccontextmanager
import json
import struct
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from support import COMPONENT, client, protocol


class Flow:
    def __init_subclass__(cls, domain):
        cls.domain = domain

    def __init__(self):
        self.hass = object()
        self.unique_id = None
        self.context = {}
        self._abort_if_unique_id_configured = Mock()

    async def async_set_unique_id(self, mac, **kwargs):
        self.unique_id = mac

    def async_show_form(self, **kwargs):
        return kwargs

    def async_create_entry(self, **kwargs):
        return kwargs

    def async_abort(self, reason):
        return reason


class Entity:
    async_on_remove = Mock()
    async_added_to_hass = AsyncMock()
    async_will_remove_from_hass = AsyncMock()
    async_write_ha_state = Mock()


class HAError(Exception):
    def __init__(self, translation_domain, translation_key):
        super().__init__(translation_domain, translation_key)


ha_zc = NS(async_get_async_instance=AsyncMock())
stubs = {
    "zeroconf": NS(IPVersion=NS(V4Only=4), ServiceStateChange=NS(Removed="removed"),
                   DNSIncoming=Mock(), DNSService=type("SRV", (), {}), DNSText=type("TXT", (), {})),
    "zeroconf.asyncio": NS(AsyncServiceBrowser=Mock(), AsyncZeroconf=object),
    "voluptuous": NS(Schema=dict, Required=lambda key, **kw: key, Optional=str),
    "homeassistant": NS(config_entries=NS(ConfigFlow=Flow, OptionsFlow=object)),
    "homeassistant.config_entries": NS(ConfigEntry=object),
    "homeassistant.components.http": NS(StaticPathConfig=lambda url, path: (url, path)),
    "homeassistant.components": NS(zeroconf=ha_zc),
    "homeassistant.components.climate": NS(
        ClimateEntity=Entity, ClimateEntityFeature=NS(TARGET_TEMPERATURE=1, TURN_ON=2, TURN_OFF=4),
        HVACMode=NS(OFF="off", HEAT="heat"),
    ),
    "homeassistant.components.climate.const": NS(ATTR_HVAC_MODE="hvac_mode"),
    "homeassistant.const": NS(ATTR_TEMPERATURE="temperature", UnitOfTemperature=NS(CELSIUS="°C"),
                              Platform=NS(CLIMATE="climate")),
    "homeassistant.core": NS(callback=lambda f: f, HomeAssistant=object),
    "homeassistant.exceptions": NS(HomeAssistantError=HAError, ServiceValidationError=HAError),
    "homeassistant.helpers": NS(config_validation=NS(config_entry_only_config_schema=Mock())),
    "homeassistant.helpers.device_registry": NS(DeviceInfo=dict),
    "homeassistant.helpers.selector": NS(
        TextSelector=dict, TextSelectorConfig=dict, TextSelectorType=NS(PASSWORD="password"),
        SelectSelector=dict, SelectSelectorConfig=dict,
    ),
}

with patch.dict(sys.modules, stubs):
    from local_etv_test import climate, config_flow, discovery
    from local_etv_test.__init__ import async_setup


MAC = "001122334455"
SERVICE = "peer." + discovery.SERVICE
TOKEN = bytes(range(16)).hex()
SHARE = f"rusklimat://device-share/rusclimate/67/{MAC}?token={TOKEN}&name=Example"


def advertisement(mac=MAC, ip="192.168.10.2"):
    props = dict(vendor="RusClimate", protocol="2", devtype="67", macaddr=mac,
                 public="ab" * 32, firmware="1.56")
    return NS(name=SERVICE, port=41122, properties=props, decoded_properties=props,
              parsed_addresses=lambda version: [ip])


class DiscoveryAndSetup(unittest.IsolatedAsyncioTestCase):
    def test_share_only_for_correct_peer(self):
        self.assertEqual(discovery.credentials(SHARE, None), (MAC, TOKEN))
        self.assertEqual(discovery.credentials(TOKEN, MAC), (MAC, TOKEN))
        for value, expected in (
            (TOKEN, None), (SHARE, "aabbccddeeff"), (SHARE.replace("/67/", "/68/"), None),
            (SHARE + "&token=extra", None), (SHARE.replace(TOKEN, "invalid"), MAC),
        ):
            with self.assertRaises(ValueError) as error:
                discovery.credentials(value, expected)
            self.assertNotIn(TOKEN, str(error.exception))

    async def test_resolve_again_after_network_change(self):
        azc = NS(async_get_service_info=AsyncMock(side_effect=[
            advertisement(), advertisement(ip="192.168.10.21"),
            advertisement("aabbccddeeff"), advertisement(ip="8.8.8.8"), None,
        ]))
        first = await discovery.resolve(azc, SERVICE, MAC)
        second = await discovery.resolve(azc, SERVICE, MAC)
        self.assertNotEqual(first.host, second.host)
        for _ in range(3):
            with self.assertRaises(protocol.SyncleoError):
                await discovery.resolve(azc, SERVICE, MAC)

    async def test_auto_discovery_and_token_renewal(self):
        flow = config_flow.ElectroluxFlow()
        other = advertisement()
        other.properties["devtype"] = "68"
        self.assertEqual(await flow.async_step_zeroconf(other), "unsupported")
        form = await flow.async_step_zeroconf(advertisement())
        self.assertEqual(form["step_id"], "confirm")
        self.assertEqual(form["description_placeholders"], {"device_id": MAC.upper()})
        self.assertEqual(flow.context["title_placeholders"], form["description_placeholders"])
        self.assertEqual(flow.unique_id, MAC)
        self.assertEqual(form["data_schema"]["secret"]["type"], "password")
        flow._abort_if_unique_id_configured.assert_called_once_with(updates={"service": SERVICE})
        failure = await flow.async_step_confirm({"secret": SHARE.replace(MAC, "aabbccddeeff")})
        self.assertNotIn(TOKEN, str(failure))
        self.assertEqual(failure["errors"], {"secret": "invalid_share"})

        @asynccontextmanager
        async def verify(peer, token):
            self.assertEqual(peer.host, "192.168.10.2")
            if token != bytes.fromhex(TOKEN):
                raise protocol.Rejected
            yield NS(endpoint=peer)

        ha_zc.async_get_async_instance.return_value = NS(
            async_get_service_info=AsyncMock(return_value=advertisement())
        )
        with patch.object(discovery, "connect", verify):
            invalid = await flow.async_step_confirm({"secret": "33" * 16})
            self.assertEqual(invalid["errors"], {"secret": "invalid_auth"})
            saved = await flow.async_step_confirm(
                {"secret": SHARE, "body_color": "black", "auto_turn_on": False}
            )
            self.assertEqual(saved["options"], {"body_color": "black", "auto_turn_on": False})
            self.assertEqual(saved["title"], f"ETV-16 · {MAC.upper()}")
            self.assertEqual(saved["data"], {"token": TOKEN, "service": SERVICE, "host": "192.168.10.2"})
            flow._get_reconfigure_entry = Mock(return_value=NS(unique_id=MAC, data=saved["data"]))
            flow.async_update_reload_and_abort = Mock()
            self.assertEqual(list((await flow.async_step_reconfigure())["data_schema"]), ["secret"])
            await flow.async_step_reconfigure({"secret": TOKEN})
            flow.async_update_reload_and_abort.assert_called_once()
            self.assertNotIn("options", flow.async_update_reload_and_abort.call_args.kwargs)

    async def test_per_device_setup_and_options(self):
        flow = config_flow.ElectroluxFlow()
        await flow.async_set_unique_id(MAC)
        for form in (await flow.async_step_confirm(), await flow.async_step_link()):
            self.assertEqual(form["data_schema"]["body_color"]["options"], ["white", "black"])
            self.assertIs(form["data_schema"]["auto_turn_on"], bool)
        entry = NS(options={"body_color": "black"})
        options = flow.async_get_options_flow(entry)
        options.config_entry = entry
        options.async_show_form = options.async_create_entry = lambda **kwargs: kwargs
        self.assertIs((await options.async_step_init())["data_schema"]["auto_turn_on"], bool)
        changed = await options.async_step_init({"auto_turn_on": False})
        self.assertEqual(changed["data"], {"body_color": "black", "auto_turn_on": False})

    async def test_manual_lookup_only_selects_one_matching_device(self):
        @asynccontextmanager
        async def browse(zeroconf, service, handlers):
            for name in ("other", "mine"):
                handlers[0](name=name, state_change="added", service_type=service, zeroconf=zeroconf)
            yield

        async def resolve(service, name):
            return advertisement(MAC if name == "mine" else "aabbccddeeff")

        with patch.object(discovery, "AsyncServiceBrowser", browse), patch.object(
            discovery.asyncio, "sleep", AsyncMock()
        ):
            azc = NS(zeroconf=object(), async_get_service_info=resolve)
            self.assertEqual(await discovery.find_service(azc, MAC), "mine")
            with self.assertRaises(protocol.SyncleoError):
                await discovery.find_service(azc, "001122334466")

    async def test_manual_form_can_retry_without_exposing_credentials(self):
        flow = config_flow.ElectroluxFlow()
        ha_zc.async_get_async_instance.return_value = NS(
            async_get_service_info=AsyncMock(return_value=advertisement())
        )
        with patch.object(config_flow, "find_service", AsyncMock(return_value=SERVICE)):
            with patch.object(discovery, "connect", side_effect=TimeoutError):
                failed = await flow.async_step_link({"secret": SHARE})
                self.assertEqual(failed["errors"], {"base": "cannot_connect"})
                self.assertNotIn(TOKEN, str(failed))
            retry = await flow.async_step_link({"secret": TOKEN})
            self.assertEqual(retry["errors"], {"secret": "invalid_share"})
            with patch.object(discovery, "connect") as verify:
                verify.return_value.__aenter__.return_value = NS(endpoint=NS(host="192.168.10.2"))
                configured = await flow.async_step_link({"secret": SHARE})
                verify.return_value.__aenter__.assert_awaited_once()
            self.assertEqual(configured["data"], {"token": TOKEN, "service": SERVICE, "host": "192.168.10.2"})
            self.assertEqual(configured["options"], {"body_color": "white", "auto_turn_on": True})

    async def test_mdns_before_saved_ip_and_recovery(self):
        saved = "192.168.10.9"
        token = bytes.fromhex(TOKEN)
        azc = NS(async_get_service_info=AsyncMock(side_effect=[
            advertisement(), None, TimeoutError(), advertisement(ip="192.168.10.21")
        ]))
        fallback = client.Endpoint(saved, 45555, bytes(32), "1.56")

        @asynccontextmanager
        async def handshake(endpoint, secret):
            self.assertEqual(secret, token)
            yield NS(endpoint=endpoint)

        with patch.object(discovery, "direct", AsyncMock(return_value=(MAC, SERVICE, fallback))) as direct, \
                patch.object(discovery, "connect", handshake):
            for expected, source in [("192.168.10.2", "mdns"), (saved, "saved_ip"),
                                     (saved, "saved_ip"), ("192.168.10.21", "mdns")]:
                async with discovery.session(azc, SERVICE, MAC, saved, token) as link:
                    self.assertEqual((link.endpoint.host, link.endpoint.source), (expected, source))
            self.assertEqual(direct.await_count, 2)
            self.assertEqual(azc.async_get_service_info.await_count, 4)

    async def test_fallback_only_for_startup_not_commands_or_rejected_token(self):
        saved = "192.168.10.9"
        azc = NS(async_get_service_info=AsyncMock(return_value=advertisement()))
        fallback = client.Endpoint(saved, 45555, bytes(32), "1.56")
        def start():
            return discovery.session(azc, SERVICE, MAC, saved, bytes.fromhex(TOKEN))

        @asynccontextmanager
        async def handshake(endpoint, secret):
            if endpoint.source == "mdns":
                raise TimeoutError
            yield NS(endpoint=endpoint)

        with patch.object(discovery, "direct", AsyncMock(return_value=(MAC, SERVICE, fallback))) as direct:
            with patch.object(discovery, "connect", handshake):
                async with start() as link:
                    self.assertEqual(link.endpoint.source, "saved_ip")
            with patch.object(discovery, "connect", side_effect=protocol.Rejected):
                with self.assertRaises(protocol.Rejected):
                    async with start():
                        self.fail()
            with patch.object(discovery, "connect"):
                with self.assertRaises(TimeoutError):
                    async with start():
                        raise TimeoutError
            direct.assert_awaited_once_with(saved)

    async def test_link_discovery_error_is_actionable(self):
        flow = config_flow.ElectroluxFlow()
        with patch.object(config_flow, "find_service", side_effect=protocol.SyncleoError):
            result = await flow.async_step_link({"secret": SHARE})
            self.assertEqual(result["errors"], {"base": "not_found"})
            self.assertNotIn(TOKEN, str(result))
        with patch.object(config_flow, "direct", side_effect=TimeoutError):
            result = await flow.async_step_user({"host": "192.168.10.4"})
            self.assertEqual(result["errors"], {"base": "cannot_find_ip"})

    async def test_only_private_unicast_networks(self):
        for address in ("192.168.10.2", "10.1.2.3", "172.31.0.10"):
            self.assertTrue(discovery._local(address))
        for address in ("0.0.0.1", "127.0.0.1", "169.254.1.2", "192.0.2.1",
                        "224.0.0.251", "255.255.255.255", "8.8.8.8", "::1"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                await discovery.direct(address)

    def test_device_id_is_complete_and_unambiguous(self):
        for value in ("00:11:22:33:44:55", "00-11-22-33-44-55", MAC):
            self.assertEqual(discovery.identity(advertisement(value).properties), MAC)
        for value in ("0011:22334455", "00:11-22:33:44:55", b"001122334455", None):
            with self.assertRaises(ValueError):
                discovery.identity(advertisement(value).properties)

    def test_invalid_endpoints_rejected(self):
        for port, key in [(None, "ab"*32), (65536, "ab"*32), (1, "ab"), (1, b"x"*64)]:
            with self.assertRaises(protocol.SyncleoError):
                discovery._endpoint("192.168.10.2", port, {"public": key})

    async def test_unicast_and_mac_guard(self):
        srv, txt = discovery.DNSService(), discovery.DNSText()
        srv.name = txt.name = SERVICE
        srv.port = 41122
        fields = [f"{k}={v}".encode() for k,v in advertisement().properties.items()]
        txt.text = b"".join(bytes([len(f)])+f for f in fields)
        host = "192.168.10.2"
        result = discovery._direct_info(host, [srv,txt])
        self.assertEqual(result[:2],(MAC,SERVICE))
        txt.text += bytes([len(fields[0])]) + fields[0]
        with self.assertRaises(protocol.SyncleoError):
            discovery._direct_info(host, [srv, txt])
        azc = NS(async_get_service_info=AsyncMock(return_value=None))
        with patch.object(discovery, "direct", AsyncMock(return_value=result)), patch.object(
            discovery, "connect"
        ) as connect:
            with self.assertRaises(protocol.SyncleoError):
                async with discovery.session(azc, SERVICE, "aabbccddeeff", host, bytes.fromhex(TOKEN)):
                    self.fail("A different device must not be used")
            connect.assert_not_called()
        with patch.object(config_flow, "direct", AsyncMock(return_value=result)):
            flow = config_flow.ElectroluxFlow()
            self.assertEqual((await flow.async_step_user({"host":host}))["step_id"], "confirm")
            self.assertEqual(flow.unique_id,MAC)
        with self.assertRaises(ValueError):
            await discovery.direct("8.8.8.8")


class ClimateAdapter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = NS(unique_id=MAC, data={"token": TOKEN, "service": SERVICE, "host": "192.168.10.2"}, title="ETV-16",
                        options={}, add_update_listener=Mock())
        self.entity = climate.FloorThermostat(self.entry, object())
        self.entity._client.endpoint = client.Endpoint("192.168.10.2", 41122, bytes(32), "1.56")

    async def test_picture_is_per_entry_and_static_paths_are_only_pngs(self):
        register = AsyncMock()
        await async_setup(NS(http=NS(async_register_static_paths=register)), {})
        paths = dict(register.call_args.args[0])
        self.assertEqual(set(paths), {"/electrolux_etv16/white.png", "/electrolux_etv16/black.png"})
        self.assertEqual(self.entity.entity_picture, "/electrolux_etv16/white.png")
        other = climate.FloorThermostat(NS(**{**vars(self.entry), "options": {}}), object())
        self.entry.options["body_color"] = "black"
        self.entity.async_write_ha_state = Mock()
        self.entity._client.set = AsyncMock()
        await self.entity._options_changed(None, self.entry)
        self.entity.async_write_ha_state.assert_called_once()
        self.entity._client.set.assert_not_called()
        self.assertEqual(self.entity.entity_picture, "/electrolux_etv16/black.png")
        self.assertEqual(other.entity_picture, "/electrolux_etv16/white.png")
        from pathlib import Path
        images = [Path(p).read_bytes() for p in paths.values()]
        self.assertTrue(all(i.startswith(b"\x89PNG") for i in images))
        self.assertNotEqual(*images)

    async def test_persist_new_address_only_on_verified_state(self):
        device = self.entity
        update = Mock()
        device.hass = NS(config_entries=NS(async_update_entry=update))
        device._client.endpoint = client.Endpoint("192.168.10.21", 41122, bytes(32), "1.56")
        device._update(None)
        update.assert_not_called()
        state = protocol.State(7, 25.5, 25.1, 0, 0)
        device._update(state)
        update.assert_called_once_with(self.entry, data={**self.entry.data, "host": "192.168.10.21"})
        self.assertEqual(device._attr_extra_state_attributes["address_source"], "mdns")
        self.entry.data = update.call_args.kwargs["data"]
        device._update(state)
        update.assert_called_once()

    async def test_reports_only_device_updates(self):
        device = self.entity
        self.assertFalse(device._attr_available)
        device._update(protocol.State(7, 25.5, 25.1, 0, 0))
        self.assertEqual((device._attr_current_temperature, device._attr_target_temperature), (25.1, 25.5))
        self.assertEqual(device._attr_target_temperature_step, .5)
        self.assertEqual(device._attr_hvac_mode, "heat")
        self.assertNotIn(TOKEN, str(device._attr_extra_state_attributes))
        device._client.set = AsyncMock()
        await device.async_set_temperature(temperature=26)
        device._client.set.assert_awaited_once_with(heat=None, target=26, auto_turn_on=True)
        self.assertEqual(device._attr_target_temperature, 25.5)
        await device.async_turn_off()
        device._client.set.assert_awaited_with(heat=False, target=None, auto_turn_on=True)
        await device.async_turn_on()
        device._client.set.assert_awaited_with(heat=True, target=None, auto_turn_on=True)
        device._update(None)
        self.assertFalse(device._attr_available)

    async def test_auto_turn_on_is_per_device_and_never_restores_a_target(self):
        other = climate.FloorThermostat(NS(**{**vars(self.entry), "unique_id": "other"}), object())
        self.entry.options = {"auto_turn_on": False}
        for device, enabled in ((self.entity, False), (other, True)):
            device._client.set = AsyncMock()
            device._client.endpoint = self.entity._client.endpoint
            device._update(protocol.State(7, 25.5, 25.1, 0))
            device._update(None)
            device._update(protocol.State(0, None, 25.1, 0))
            self.assertIsNone(device._attr_target_temperature)
            device._client.set.assert_not_called()
            await device.async_set_temperature(temperature=24)
            device._client.set.assert_awaited_once_with(heat=None, target=24, auto_turn_on=enabled)

    async def test_unavailable_fails_without_waiting(self):
        with self.assertRaisesRegex(HAError, "invalid_mode"):
            await self.entity.async_set_hvac_mode("cool")
        with self.assertRaisesRegex(HAError, "unconfirmed"):
            await self.entity.async_turn_on()
        with self.assertRaisesRegex(HAError, "invalid_target"):
            await self.entity.async_set_temperature(temperature=25.3)

    async def test_unload_stops_background_task(self):
        self.entry.async_create_background_task = lambda hass, coro, name: asyncio.create_task(coro)
        self.entity.hass = object()
        self.entity._client.run = lambda: asyncio.sleep(30)
        await self.entity.async_added_to_hass()
        self.entry.add_update_listener.assert_called_once_with(self.entity._options_changed)
        await self.entity.async_will_remove_from_hass()
        self.assertTrue(self.entity._task.cancelled())


class Packaging(unittest.TestCase):
    def test_brand_images(self):
        def dimensions(png):
            return struct.unpack_from(">II", png, 16)  # PNG IHDR width and height

        brand = COMPONENT / "brand"
        for suffix, scale in (("", 1), ("@2x", 2)):
            icon = (brand / f"icon{suffix}.png").read_bytes()
            self.assertEqual(dimensions(icon), (256 * scale,) * 2)
            self.assertFalse((brand / f"dark_icon{suffix}.png").exists())
            light = (brand / f"logo{suffix}.png").read_bytes()
            dark = (brand / f"dark_logo{suffix}.png").read_bytes()
            self.assertNotEqual(light, dark)
            self.assertEqual(dimensions(light), dimensions(dark))
            short_side = min(dimensions(light))
            self.assertTrue(128 * scale <= short_side <= 256 * scale)

    def test_translations_match(self):
        def keys(node):
            return {k: keys(v) for k, v in node.items()} if isinstance(node, dict) else None

        def load(path):
            return json.loads((COMPONENT / path).read_text(encoding="utf-8"))

        self.assertEqual(keys(load("translations/ru.json")), keys(load("translations/en.json")))
        manifest = load("manifest.json")
        self.assertEqual(manifest["domain"], COMPONENT.name)
        self.assertEqual(manifest["zeroconf"][0]["type"], discovery.SERVICE)
        self.assertEqual(manifest["requirements"], [])
