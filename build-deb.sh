#!/bin/sh
# Reproducible local package builder. No sudo, installs, or charger writes.
set -eu
umask 022
cd "$(dirname "$0")"
version="${1:-0.6.3}"
architecture="${2:-all}"
if [ "$#" -gt 2 ]; then echo "Usage: $0 [version] [all|arm64|amd64]" >&2; exit 2; fi
case "$architecture" in all|arm64|amd64) ;; *) echo "Unsupported package architecture: $architecture" >&2; exit 2;; esac
case "$version" in ''|*[!0-9A-Za-z.+~:-]*|[!0-9]*) echo "Invalid Debian version"; exit 2;; esac
# Restrict filename to versions without epoch, to avoid ambiguity.
case "$version" in *:*) echo "Epoch versions are not supported by this local builder"; exit 2;; esac
dpkg --validate-version "$version"
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest discover -s tests
stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT HUP INT TERM
pkg=erhai-battery-manager
app="$stage/usr/lib/$pkg"
install -d "$stage/DEBIAN" "$stage/usr/bin" "$app/ui" "$stage/usr/share/applications" "$stage/usr/share/icons/hicolor/scalable/apps" "$stage/usr/lib/systemd/user" "$stage/usr/share/doc/$pkg"
install -m 0755 ui/power_manager.py "$app/ui/"
install -m 0644 ui/model.py "$app/ui/"
install -m 0755 telemetry.py charge_control.py "$app/"
install -m 0644 charge_control.py "$app/ui/"
install -m 0644 battery_source.py temperature_alarm.py temperature_prompt.py "$app/"
install -m 0644 battery_source.py temperature_alarm.py temperature_prompt.py "$app/ui/"
install -m 0644 ui/assets/io.erhai.PowerManager.svg "$stage/usr/share/icons/hicolor/scalable/apps/io.erhai.PowerManager.svg"
install -m 0644 systemd/erhai-telemetry.timer "$stage/usr/lib/systemd/user/"
sed 's|^ExecStart=.*|ExecStart=/usr/lib/erhai-battery-manager/telemetry.py sample|' systemd/erhai-telemetry.service > "$stage/usr/lib/systemd/user/erhai-telemetry.service"
cat > "$stage/usr/bin/erhai-battery-manager" <<'WRAPPER'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/erhai-battery-manager/ui/power_manager.py "$@"
WRAPPER
chmod 0755 "$stage/usr/bin/erhai-battery-manager"
cat > "$stage/usr/share/applications/io.erhai.PowerManager.desktop" <<'DESKTOP'
[Desktop Entry]
Name=Erhai Battery Manager
Comment=Battery history, charging, thermal and wakeup analytics
Exec=erhai-battery-manager
Icon=io.erhai.PowerManager
Terminal=false
Type=Application
Categories=System;Monitor;
StartupNotify=true
DESKTOP
install -m 0644 TELEMETRY.md "$stage/usr/share/doc/$pkg/"
cat > "$stage/usr/share/doc/$pkg/README.Debian" <<'DOC'
Erhai Battery Manager for GNOME/Linux.
The native app, read-only telemetry collector and explicit authenticated charge
settings helper are packaged. No automatic charging writes, service changes,
kernel installs, or experimental thermal enforcement are performed on installation.
Enable the existing user timer from a normal desktop session:
  systemctl --user daemon-reload
  systemctl --user enable --now erhai-telemetry.timer
Telemetry remains in ~/.local/state/erhai-telemetry, including the existing SQLite
DB. A previous user-local installation must be switched to the packaged units
using switch-to-deb.sh from the project source; systemd unit names are identical.
DOC
cat > "$stage/usr/share/doc/$pkg/copyright" <<'COPYRIGHT'
Erhai Battery Manager.
Source is publicly viewable; no redistribution license is asserted.
COPYRIGHT
size="$(du -sk "$stage/usr" | cut -f1)"
cat > "$stage/DEBIAN/control" <<CONTROL
Package: $pkg
Version: $version
Section: utils
Priority: optional
Architecture: $architecture
Maintainer: Erhai local build <local@example.invalid>
Installed-Size: $size
Recommends: pkexec, libnotify-bin
Depends: python3 (>= 3.10), python3-gi, python3-cairo, gir1.2-gtk-4.0 (>= 4.10), gir1.2-adw-1 (>= 1.4), systemd
Description: Erhai battery and power monitor for GNOME
 Native read-only battery history, wake sources, sleep estimates and
 charging protocol observations and capability-checked charge limits.
 Administrator authentication is requested only for explicit settings changes.
CONTROL
# Package metadata check, never installs.
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$stage/usr/share/applications/io.erhai.PowerManager.desktop"; fi
mkdir -p dist
out="dist/${pkg}_${version}_${architecture}.deb"
test ! -e "$out" || { echo "Already exists: $out (choose a new version)"; exit 1; }
dpkg-deb --build --root-owner-group "$stage" "$out"
dpkg-deb --info "$out"
(cd dist && sha256sum "${out##*/}") > "$out.sha256"
echo "Built: $out"
