# Changelog

## 0.4.1 — 2026-12-17

- Clarified in English and Russian when changing the target temperature turns on floor heating, including changes made by automations. Thermostat behavior and saved settings are unchanged.

## 0.4.0 — 2026-12-17

First public release for Electrolux Thermotronic ETV-16 thermostats.

- New domain `electrolux_etv16`. Earlier private installations require a separate migration.
- Local Syncleo v2 control with Zeroconf discovery and a verified last-known IPv4 fallback.
- Full device ID during setup, per-device housing color and English and Russian translations.
- Setting a temperature while off now enables manual heat by default, including for automation calls. Each thermostat has its own opt-out. Temperature-only commands leave active programs untouched.
- Only private IPv4 destinations. Stricter device and endpoint validation.
- Discard buffered updates when a connection closes and block writes to closed links.
- HACS metadata, offline tests and GitHub release drafts after validation.
