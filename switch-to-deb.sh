#!/bin/bash
# Migration from the previous user-local install. Run as regular desktop user.
set -euo pipefail
if (( EUID == 0 )); then echo "Run without sudo"; exit 1; fi
dpkg-query -W -f='${db:Status-Status}\n' erhai-battery-manager | grep -qx installed
test -x /usr/bin/erhai-battery-manager
test -f /usr/lib/systemd/user/erhai-telemetry.service
test -f /usr/lib/systemd/user/erhai-telemetry.timer
test -f /usr/share/applications/io.erhai.PowerManager.desktop
backup="$HOME/.local/state/erhai-battery-manager/legacy-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
shim="$HOME/.local/lib/erhai-power-manager/power_manager.py"
shim_written=0
paths=(
 "$shim"
 "$HOME/.local/share/applications/io.erhai.PowerManager.desktop"
 "$HOME/.local/share/icons/hicolor/scalable/apps/io.erhai.PowerManager.svg"
 "$HOME/.config/systemd/user/erhai-telemetry.service"
 "$HOME/.config/systemd/user/erhai-telemetry.timer"
)
# Back up precisely the old files; never touch the database or settings.
moved=()
rollback() {
  trap - ERR
  set +e
  systemctl --user stop erhai-telemetry.timer
  if (( shim_written )); then rm -f -- "$shim"; fi
  for p in "${moved[@]}"; do mkdir -p "$(dirname "$p")"; mv -- "$backup/${p##*/}" "$p"; done
  systemctl --user daemon-reload
  systemctl --user enable --now erhai-telemetry.timer
  echo "Migration reverted; backup: $backup" >&2
}
trap rollback ERR
systemctl --user stop erhai-telemetry.timer
for ((i=0;i<20;i++)); do systemctl --user is-active --quiet erhai-telemetry.service || break; sleep 1; done
if systemctl --user is-active --quiet erhai-telemetry.service; then echo "Collector busy; migration aborted"; false; fi
for p in "${paths[@]}"; do if [[ -f "$p" || -L "$p" ]]; then mv -- "$p" "$backup/${p##*/}"; moved+=("$p"); fi; done
# GNOME may cache the former desktop Exec until the shell reloads. Retain
# only a small forwarder, never the legacy application itself.
mkdir -p "$(dirname "$shim")"
tmp="$(mktemp "$(dirname "$shim")/.forwarder-XXXXXX")"
cat > "$tmp" <<'PYTHON'
import os, sys
os.execv("/usr/bin/erhai-battery-manager", ["/usr/bin/erhai-battery-manager", *sys.argv[1:]])
PYTHON
chmod 755 "$tmp"
mv -f -- "$tmp" "$shim"
shim_written=1
systemctl --user daemon-reload
systemctl --user reenable erhai-telemetry.timer
systemctl --user start erhai-telemetry.timer
systemctl --user start erhai-telemetry.service
[[ $(systemctl --user show -p FragmentPath --value erhai-telemetry.service) == /usr/lib/systemd/user/erhai-telemetry.service ]]
systemctl --user is-active --quiet erhai-telemetry.timer
trap - ERR
echo "Using packaged launcher and the same telemetry timer. Database untouched; previous files saved at $backup."
