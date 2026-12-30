#!/bin/sh
set -eu
cd "$(dirname "$0")"
if dpkg-query -W -f='${db:Status-Status}\n' erhai-battery-manager 2>/dev/null | grep -qx installed; then echo "Debian package already installed; upgrade the package instead." >&2; exit 1; fi
/usr/bin/python3 -c 'import gi,cairo; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1")'
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
dest="$HOME/.local/lib/erhai-power-manager"
desktop="$HOME/.local/share/applications/io.erhai.PowerManager.desktop"
icon="$HOME/.local/share/icons/hicolor/scalable/apps/io.erhai.PowerManager.svg"
backup="$HOME/.local/state/erhai-power-manager/backup-$(date +%Y%m%d-%H%M%S)"
for f in "$dest" "$desktop" "$icon"; do
 if [ -e "$f" ]; then mkdir -p "$backup"; cp -a "$f" "$backup/"; fi
done
install -d -m 755 "$dest" "$(dirname "$desktop")" "$(dirname "$icon")"
install -m 755 ui/power_manager.py "$dest/"
install -m 644 ui/model.py "$dest/"
install -m 644 battery_source.py charge_control.py temperature_alarm.py temperature_prompt.py "$dest/"
install -m 644 ui/assets/io.erhai.PowerManager.svg "$icon"
cat > "$desktop" <<DESKTOP
[Desktop Entry]
Name=Erhai Battery Manager
Comment=Battery history, charging, thermal and wakeup analytics
Exec=/usr/bin/python3 "$dest/power_manager.py"
Icon=io.erhai.PowerManager
Terminal=false
Type=Application
Categories=System;Monitor;
StartupNotify=true
DESKTOP
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$desktop"; fi
if command -v update-desktop-database >/dev/null; then update-desktop-database "$(dirname "$desktop")"; fi
echo "Installed Erhai Battery Manager application launcher (no hardware writes)."
