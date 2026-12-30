#!/bin/sh
set -eu
systemctl --user disable --now erhai-telemetry.timer
systemctl --user stop erhai-telemetry.service
rm -f "$HOME/.config/systemd/user/erhai-telemetry.service" "$HOME/.config/systemd/user/erhai-telemetry.timer" "$HOME/.local/lib/erhai-telemetry/telemetry.py" "$HOME/.local/lib/erhai-telemetry/battery_source.py"
systemctl --user daemon-reload
