# Erhai Battery Manager

A lightweight native GNOME/Libadwaita battery monitor. It works with standard Linux power-supply sysfs and the Erhai QBG driver used on the OnePlus Pad 2 Pro / Pad 3. Unsupported device-specific features are hidden automatically.

## Screenshots

All screenshots use simulated data. The interface follows the system light or dark theme.

| Battery | Activity |
| --- | --- |
| [![Battery overview with runtime, temperature and power history](docs/screenshots/battery-dark.png)](docs/screenshots/battery-dark.png) | [![Energy flow, suspend and sleep history](docs/screenshots/activity-dark.png)](docs/screenshots/activity-dark.png) |
| **Apps** | **Protection** |
| [![Daily CPU-time rankings by application](docs/screenshots/apps-dark.png)](docs/screenshots/apps-dark.png) | [![Charge settings and temperature alarms](docs/screenshots/protection-dark.png)](docs/screenshots/protection-dark.png) |

[View the light theme](docs/screenshots/battery-light.png).

## Features

- Battery percentage, estimated remaining runtime (UPower, with a recent-discharge fallback), net battery power and temperature, when the driver exposes them.
- Calendar-day app activity rankings with CPU time and CPU share (a proxy, not true per-app battery energy).
- SQLite history (14-day rolling retention, bounded size), battery energy estimates, wake sources, suspend duration and estimated unplugged endpoint battery drain.
- Battery health and cycle count only when reported; known full/design capacity can provide a labeled estimate.
- Observed USB protocol and, on Erhai, explicit driver-journal PPS/SuperVOOC events. These are not measured adapter wattage.
- Adaptive native sidebar, system light/dark theme and configurable live refresh.
- Configurable low/high battery temperature notifications (default 5°C/42°C), test notifications, and hysteresis. The existing awake-only telemetry timer checks them; an acknowledgement window is launched only on a threshold crossing or explicit test, with critical desktop notification fallback. GNOME controls window placement. No additional continuous daemon or thermal-control writes.
- Optional Erhai state telemetry for bypass, caps, cooling and thermal votes. Charge limits are editable only when the running kernel exposes supported controls, and administrator authorization is requested when needed. Fast charging and bypass remain read-only until a coordinated kernel policy is validated.

A generic system with multiple batteries displays one deterministic primary battery (BAT0 preferred), not an invented total. Generic unsigned current/power uses the reported charging/discharging status; unknown direction remains unknown.

## Install with Debian package

Download the appropriate `.deb` and `SHA256SUMS` from the [GitHub Releases](https://github.com/dheroefic/erhai-battery-manager/releases/latest). Choose `arm64` for ARM64 devices (including Erhai) or `amd64` for x86-64. The application is Python/GTK; the same source is packaged for both architectures. ARM64 has been exercised on Erhai; AMD64 package creation is verified, but physical AMD64 runtime is not yet tested.

```sh
# Run in the directory containing the downloaded files.
sha256sum --check --ignore-missing SHA256SUMS
sudo apt install ./erhai-battery-manager_0.6.4_arm64.deb
systemctl --user daemon-reload
systemctl --user enable --now erhai-telemetry.timer
```

For AMD64, substitute `erhai-battery-manager_0.6.4_amd64.deb`. Upgrades preserve the user-local database; do not uninstall or delete history before upgrading. To build locally, run `./build-deb.sh 0.6.4 arm64` (or `amd64`; omit architecture for a portable `all` package).

If upgrading the old user-local install, use `./switch-to-deb.sh` instead of separately enabling the timer. It preserves the existing SQLite database and backs up the old launcher/unit overrides. No package maintainer script modifies charging, installs a kernel, or enables an extra service.

Open **Erhai Battery Manager** from Applications or run `erhai-battery-manager`.

Alternatively, a development install is available with `./install-ui.sh` and `./install.sh` (no sudo). Do not mix the packaged and development installations.

## Development and tests

```sh
python3 -m unittest discover -s tests -v
/usr/bin/python3 ui/power_manager.py --smoke-test
```

The smoke test uses simulated data, closes automatically and does not touch power controls. The UI requires Python 3.10+, PyGObject, pycairo, GTK 4.10+ and Libadwaita 1.4+.

The UI lets GTK select its native renderer by default instead of forcing Cairo, so GTK can select the appropriate rendering backend for the display. For renderer troubleshooting, launch explicitly with `GSK_RENDERER=cairo erhai-battery-manager` to compare the software renderer.

See [Telemetry](TELEMETRY.md) for sampling and retention details. Battery energy values are estimates from valid, fully contained intervals, not charger consumption. A sleep span is not proof of unplugged operation throughout.

The packaged charge settings helper reuses a recognized existing Erhai charging-limits service for persistent changes; on first explicit authenticated Apply it creates the same service if none is installed. On legacy Erhai, unplug the charger and turn bypass off before applying; do not change the same settings through other tools at the same time. Fixed PD 2 A is the upstream default; higher values require suitable, validated hardware. The reset button selects TheMojoMan upstream defaults (80% / 2000 mA), then requires Apply. Unsupported/unvalidated policies are refused. The separately staged [unified settings API](settings/README.md) and [observer design](safety/OBSERVER.md) are not automatically installed. A validated unified integration is recognized rather than overwritten. Neither is required on vanilla Linux. No hidden usage/network tracking is implemented.

## Privacy

History is local at `~/.local/state/erhai-telemetry/telemetry.sqlite3`; old JSONL migration files are retained as backups. Nothing is uploaded by the app. Export or share history only intentionally.

## License

[MIT License](LICENSE).
