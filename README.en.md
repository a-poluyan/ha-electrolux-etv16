# Electrolux ETV-16 Local

[Русский](README.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

<img src="custom_components/electrolux_etv16/brand/icon.png" width="104" alt="White ETV-16"> <img src="custom_components/electrolux_etv16/black.png" width="104" alt="Black ETV-16">

Control Wi-Fi floor thermostats from Home Assistant over your LAN. Each device has its own `climate` entity. Get a share link from Hommyn during setup. Routine operation uses local UDP and requires no cloud connection.

**Compatibility.** Electrolux Thermotronic ETV-16, RusClimate type 67, Syncleo v2. Reading device state and adjusting the setpoint were verified with the pilot on firmware 1.56. Version 0.4.0 is a public release candidate targeting Home Assistant Core 2026.7.3 or later. Other models are unverified.

> Using the private 0.3.0 pilot? Read [Migration](#migration) before installing.

## Install

[Add the repository to HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=a-poluyan&repository=ha-electrolux-etv16&category=integration) or open **HACS → ⋮ → Custom repositories**. Add `https://github.com/a-poluyan/ha-electrolux-etv16` as an **Integration**. Search for **Electrolux ETV-16 Local**, download the version you want, then restart Home Assistant.

For a manual installation, back up HA, extract the release source archive and copy only `custom_components/electrolux_etv16` into the `custom_components` directory next to `configuration.yaml`. Check for `/config/custom_components/electrolux_etv16/manifest.json` and restart HA.

## Connect a thermostat

1. In **Hommyn**, open the thermostat for the room, choose **Access control → Share** and copy the link. Get a separate link for each device.
2. In **Settings → Devices & services → Discovered**, find the ETV-16 with the same 12-character ID that follows `/rusclimate/67/` in the link. Select **Add**.
3. Paste the **entire link**. The integration extracts the token locally without opening the URL. If the device is already identified, you may paste just the 32 hexadecimal characters after `token=` up to `&` or the end of the link. Keep both the token and the link private. The token is stored in the HA config entry.
4. Choose a housing color, submit, assign an area and finish. Compare the temperature and mode with the thermostat. Use the entry's settings to change the color later. Cards supporting `entity_picture` display it. The shared icon stays white and the logo follows the theme.

**Manual discovery.** Use **Add integration → Electrolux ETV-16 Local** or **Add device** on its integration page. Select another instance if necessary. Leave IPv4 blank and paste the full link in the next step. If discovery fails, start again with the thermostat's private IPv4 address from your router. Check the ID before entering the link. Use **Reconfigure** on the existing entry to replace a token.

## Behavior and troubleshooting

- Set 5–45 °C in 0.5 °C increments. Heat mode does not report relay activity.
- **Turn on heating when setting a temperature** defaults to on for new and existing entries. Review automations that send a setpoint to an off thermostat. A temperature command now enables manual heat first and waits for confirmation before setting the temperature. Updating the integration or changing this setting alone never starts heating.
- Change this option for each thermostat during setup or in its settings. With it disabled, select manual heat first or specify `hvac_mode: heat` explicitly. Temperature-only requests never override active programs. If the device omits the target while off, the field stays blank. You can still send a value via `climate.set_temperature`.
- A combined mode and setpoint change happens in two steps. The first can succeed even if the second fails. Check the physical state before retrying. Writes are never automatically replayed.
- Check **Developer tools → States** for `address_source`. Each connection tries Zeroconf (`mdns`) first, then a direct query to the verified fallback address (`saved_ip`). The full Syncleo ID must match. Only RFC 1918 IPv4 destinations are supported.
- For missing devices, check power, Wi-Fi and `_syncleo._udp.local.` in the Zeroconf browser. If the address changed and multicast is unavailable, restore discovery or the old DHCP assignment. For a VM, check bridged networking.
- A nonzero `error_code` blocks writes except turning off. Check the thermostat display. Do not send duplicate commands through another integration.
- For upgrades, read the [changelog](CHANGELOG.md), back up HA, apply the update via HACS or replace the component directory from the matching release, and restart HA.

## Migration

The private pilot used `electrolux_local`. The new domain is `electrolux_etv16`. **There is no automatic migration.** Do not rename the folder or edit `.storage`. Confirm that the old integration is the ETV-16 pilot. Take a full backup, record entity IDs and device references, and obtain the share links. Disable one pilot entry before adding the same thermostat under the new domain. Compare readings and check dashboards, automations and scenes. History and device references may not carry over. For rollback, disable the new entry and re-enable the pilot. Verify one device before repeating.

## Development and attribution

See [checks and releases](CONTRIBUTING.md) and [security guidance](SECURITY.md). Protocol adapted from [samoswall/Syncleo](https://github.com/samoswall/Syncleo) under the [BSD-3-Clause license](LICENSE). Independent community project. Names and logos belong to their respective owners. No endorsement by Electrolux, Hommyn or Home Assistant is implied.
