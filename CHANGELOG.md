# Changelog

## 0.4.0 — Unreleased

First public candidate for Electrolux Thermotronic ETV-16 thermostats.

- New domain `electrolux_etv16`. Earlier private installations require a separate migration.
- Local Syncleo v2 control with Zeroconf discovery and a verified last-known IPv4 fallback.
- Full device ID during setup, per-device housing color and English and Russian translations.
- Only private IPv4 destinations. Stricter device and endpoint validation.
- Discard buffered updates when a connection closes and block writes to closed links.
- HACS metadata, offline tests and GitHub release drafts after validation.
