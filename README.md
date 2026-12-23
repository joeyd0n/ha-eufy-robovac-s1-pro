# Eufy RoboVac S1 Pro for Home Assistant

A custom integration for the Eufy RoboVac S1 Pro (T2080). It signs in to your Eufy account at startup to get the device key and starting values, then talks to the vacuum over your local network. You can set the vacuum's IP address by hand, so it also works across VLANs.

## Entities

- Vacuum: start, pause, return to dock, fan speed
- Sensors: battery, running status, total cleaning count, total cleaning area
- Selects: cleaning mode, suction power, water level
- Buttons: start, pause, resume, return to dock
- Switch: auto-return cleaning

## Install

Requires Home Assistant 2025.1 or later.

**HACS:** add this repository as a custom repository of type Integration, install it, then restart Home Assistant. HACS can only read public repositories.

**Manual:** copy the contents of this repository into `config/custom_components/eufy_robovac_s1_pro/`, then restart Home Assistant.

Then go to Settings > Devices & services > Add integration and choose Eufy RoboVac S1 Pro.

## If a sensor shows unknown

The vacuum only sends its running status, cleaning mode and totals when they change. The integration fills them in at startup from the Tuya device list, then from the last saved values. With debug logging on, look for `Starting values for push-only DPS` to see which were found. Running one cleaning cycle should fill in any that are missing.

Logs contain your device ID and local IP addresses. Remove them before posting a log publicly.

## Credits

Based on [dracoqcca/ha-eufy-robovac-s1-pro-vlan](https://github.com/dracoqcca/ha-eufy-robovac-s1-pro-vlan), [tkoba1974/ha-eufy-robovac-s1-pro](https://github.com/tkoba1974/ha-eufy-robovac-s1-pro) and [Rjevski/ha-eufy-robovac-g10-hybrid](https://github.com/Rjevski/ha-eufy-robovac-g10-hybrid). Released under the [MIT License](LICENSE). Not affiliated with Anker or Eufy.
