#!/bin/bash
# User-local developer install. Do not shadow an installed Debian package.
set -euo pipefail
cd "$(dirname "$0")"
if dpkg-query -W -f='${db:Status-Status}\n' erhai-battery-manager 2>/dev/null | grep -qx installed; then
  echo "Debian package already installed. Upgrade the package instead." >&2
  exit 1
fi
dest="$HOME/.local/lib/erhai-telemetry"
units="$HOME/.config/systemd/user"
backup="$HOME/.local/state/erhai-telemetry/installer-backup-$(date +%Y%m%d-%H%M%S)-$$"
paths=("$dest/telemetry.py" "$dest/battery_source.py" "$dest/temperature_alarm.py" "$dest/temperature_prompt.py" "$units/erhai-telemetry.service" "$units/erhai-telemetry.timer")
existed=(); created=()
was_active=0; systemctl --user is-active --quiet erhai-telemetry.timer && was_active=1 || true
rollback() {
  trap - ERR
  set +e
  systemctl --user stop erhai-telemetry.timer
  for p in "${existed[@]}"; do cp -p "$backup/${p##*/}" "$p"; done
  for p in "${created[@]}"; do rm -f -- "$p"; done
  systemctl --user daemon-reload
  if (( was_active )); then systemctl --user start erhai-telemetry.timer; fi
  echo "Install failed; previous collector restored where present." >&2
}
trap rollback ERR
systemctl --user stop erhai-telemetry.timer 2>/dev/null || true
for ((i=0;i<20;i++)); do systemctl --user is-active --quiet erhai-telemetry.service || break; sleep 1; done
if systemctl --user is-active --quiet erhai-telemetry.service; then echo "Collector busy; no changes made."; false; fi
install -d -m 700 "$dest" "$backup"
install -d -m 755 "$units"
for p in "${paths[@]}"; do
  if [[ -f "$p" ]]; then cp -p "$p" "$backup/${p##*/}"; existed+=("$p"); else created+=("$p"); fi
done
install -m 700 telemetry.py "$dest/"
install -m 644 battery_source.py temperature_alarm.py temperature_prompt.py "$dest/"
install -m 644 systemd/erhai-telemetry.service systemd/erhai-telemetry.timer "$units/"
systemctl --user daemon-reload
systemctl --user enable --now erhai-telemetry.timer
trap - ERR
