# Code from eufy-clean

This folder holds the map code from [jeppesens/eufy-clean](https://github.com/jeppesens/eufy-clean) (commit 2706d1a21a70c90a1cd38455d9d28272cbcd04ae), a fork of [martijnpoppen/eufy-clean](https://github.com/martijnpoppen/eufy-clean). It is covered by [LICENSE.md](LICENSE.md), not by the license of the rest of this repository.

Changes from the original:

- Only the files needed for the floor map, room commands, base station and robot settings are included. Camera video, the MQTT transport and everything else are left out.
- `__init__.py` files were added, and are empty except for `api/p2p`.
- The files are otherwise unmodified.
