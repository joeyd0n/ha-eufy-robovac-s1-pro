# Eufy RoboVac S1 Pro for Home Assistant

A custom integration for the Eufy RoboVac S1 Pro (T2080). It signs in to your Eufy account at startup to get the device key and starting values, then controls the vacuum over your local network. After a dropped connection, it looks up the running status in the cloud once. The live map also needs the Tuya cloud to open each connection. You can set the vacuum's IP address by hand, so it also works across VLANs.

## Entities

- Vacuum: start, pause, return to dock, fan speed
- Camera: live floor map with rooms, the vacuum's position and its cleaning path
- Sensors: battery, running status, total cleaning count, total cleaning area, clean and dirty water level
- Selects: cleaning mode, suction power, water level, drying time, auto empty frequency, mop wash frequency, height detection
- Number: volume
- Times: Do Not Disturb start and end
- Buttons: start, pause, resume, return to dock, one per room, and wash mop, dry mop, stop drying, empty dust bin and find robot
- Switches: auto-return cleaning, Do Not Disturb, visual anti-drop, BoostIQ, auto mop washing, auto empty, plus auto detergent and auto disinfectant if the station uses them

All entities are on one device page. Names start with `Base:`, `Robot:` or `Room:` so that Home Assistant lists related ones together. Entity ids don't include this.

## Install

Requires Home Assistant 2025.1 or later.

**HACS / Marketplace:** Home Assistant 2026.11 and later include the Marketplace, which replaces HACS.

- **Marketplace:** go to Settings > Marketplace, select **Add from link** and enter `https://github.com/joeyd0n/ha-eufy-robovac-s1-pro`. It asks you to connect a GitHub account if you haven't yet. Then open the repository in the list and select **Install**.
- **HACS (before 2026.11):** add the same link as a custom repository of type Integration, then download it.

Restart Home Assistant afterwards.

**Manual:** copy the contents of this repository into `config/custom_components/eufy_robovac_s1_pro/`, then restart Home Assistant.

Then go to Settings > Devices & services > Add integration and choose Eufy RoboVac S1 Pro.

## Map and room cleaning

The map code has been tested on the S1 Pro by the eufy-clean project, but not yet as part of this integration.

The rooms and their names come from the Eufy app, so save a map there first. The map camera and room buttons appear once the vacuum has sent its map. It refreshes about every 15 minutes while docked and every few seconds while cleaning. The camera's state is `streaming` while the vacuum is on the move and the map is live, and `idle` otherwise.

To clean several rooms in order, use their names or ids. The ids are in the map camera's `rooms` attribute.

```yaml
action: vacuum.send_command
target:
  entity_id: vacuum.eufy_robovac_s1_pro
data:
  command: room_clean
  params:
    rooms: [Kitchen, Hallway]
```

On Home Assistant 2026.3 or later you can also link rooms to Home Assistant areas and use its own area cleaning.

Good to know:

- Room cleaning and the map stay on your local network, but each new map connection first gets its credentials from the Tuya cloud.
- Home Assistant must be able to reach the vacuum on TCP port 6668, and exchange UDP traffic with it on varying ports. Across VLANs, the firewall has to allow both.
- If the vacuum refuses a map connection, the integration waits 30 minutes before trying again, because quick retries make it refuse for longer.
- Do not run another integration that opens the same map connection, such as eufy-clean, for the same vacuum.

## Base station

The base station controls have not been tested on a real S1 Pro yet. Stay nearby the first time you use them.

- The settings and water levels are unavailable until the station reports them. If they stay that way, change a station setting in the Eufy app.
- A changed setting shows right away. If the station does not confirm it within 30 seconds, it goes back to the last reported value.
- Mop wash frequency only changes what is counted: rooms, minutes or square metres. The number itself stays as set in the Eufy app, so check it there after switching.
- Auto detergent and auto disinfectant appear the first time the station reports them as on.

Eufy recommends Do Not Disturb for keeping the station from emptying the dust bin at set times, so expect no automatic emptying during it.

[dashboard_card.yaml](dashboard_card.yaml) is a ready-made card with the map, room buttons, station controls and robot settings.

## Robot settings

These have not been tested on a real S1 Pro yet. Do Not Disturb, visual anti-drop and height detection are unavailable until the vacuum reports them. If they stay that way, change the setting once in the Eufy app. Small Object Less Collision Mode and Activity Log Upload are not included, because how the vacuum reports them is not known.

## If a sensor shows unknown

The vacuum only sends its running status, cleaning mode and totals when they change. The integration fills them in at startup from the Tuya device list, then from the last saved values. With debug logging on, look for `Starting values for push-only DPS` to see which were found. Running one cleaning cycle should fill in any that are missing.

Logs contain your device ID and local IP addresses. Remove them before posting a log publicly. Debug logs from version 1.3.0 and earlier can also contain your vacuum's local key, so don't share those.

## Credits

Based on [dracoqcca/ha-eufy-robovac-s1-pro-vlan](https://github.com/dracoqcca/ha-eufy-robovac-s1-pro-vlan), [tkoba1974/ha-eufy-robovac-s1-pro](https://github.com/tkoba1974/ha-eufy-robovac-s1-pro) and [Rjevski/ha-eufy-robovac-g10-hybrid](https://github.com/Rjevski/ha-eufy-robovac-g10-hybrid). The map and base station message code in [eufy_clean](eufy_clean/README.md) comes from [jeppesens/eufy-clean](https://github.com/jeppesens/eufy-clean) and has [its own license](eufy_clean/LICENSE.md). Everything else is released under the [MIT License](LICENSE). Not affiliated with Anker or Eufy.
