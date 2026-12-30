# Erhai Battery Manager

A lightweight native GNOME/Libadwaita battery monitor. It works with standard Linux power-supply sysfs and the Erhai QBG driver used on the OnePlus Pad 2 Pro / Pad 3. Unsupported device-specific features are hidden automatically.

## Features

- Battery percentage, net battery power and temperature, when the driver exposes them.
- SQLite history (14-day rolling retention, bounded size), battery energy estimates, wake sources, suspend duration and estimated unplugged endpoint battery drain.
- Battery health and cycle count only when reported; known full/design capacity can provide a labeled estimate.
- Observed USB protocol and, on Erhai, explicit driver-journal PPS/SuperVOOC events. These are not measured adapter wattage.
- Adaptive native sidebar, system light/dark theme and configurable live refresh.
- Optional Erhai state telemetry for bypass, caps, cooling and thermal votes. Hardware controls are deliberately preview-only unless an independently validated integration is installed.

A generic system with multiple batteries displays one deterministic primary battery (BAT0 preferred), not an invented total. Generic unsigned current/power uses the reported charging/discharging status; unknown direction remains unknown.

## Install with Debian package

```sh
./build-deb.sh 0.4.1
sudo apt install ./dist/erhai-battery-manager_0.4.1_all.deb
systemctl --user daemon-reload
systemctl --user enable --now erhai-telemetry.timer
```

If upgrading the old user-local install, use `./switch-to-deb.sh` instead of separately enabling the timer. It preserves the existing SQLite database and backs up the old launcher/unit overrides. No package maintainer script modifies charging, installs a kernel, or enables an extra service.

Open **Erhai Battery Manager** from Applications or run `erhai-battery-manager`.

Alternatively, a development install is available with `./install-ui.sh` and `./install.sh` (no sudo). Do not mix the packaged and development installations.

## Development and tests

```sh
python3 -m unittest discover -s tests -v
/usr/bin/python3 ui/power_manager.py --smoke-test
```

The smoke test uses simulated data, closes automatically and does not touch power controls. The UI requires Python 3.10+, PyGObject, pycairo, GTK 4.10+ and Libadwaita 1.4+.

See [Telemetry](TELEMETRY.md) for sampling and retention details. Battery energy values are estimates from valid, fully contained intervals, not charger consumption. A sleep span is not proof of unplugged operation throughout.

The separately staged [settings API](settings/README.md) and [observer design](safety/OBSERVER.md) are not included in the Debian package. Neither is required on vanilla Linux. No hidden usage/network tracking is implemented.

## Privacy

History is local at `~/.local/state/erhai-telemetry/telemetry.sqlite3`; old JSONL migration files are retained as backups. Nothing is uploaded by the app. Export or share history only intentionally.
