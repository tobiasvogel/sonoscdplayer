#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Update an installation in /opt/sonoscdplayer; does not upgrade the OS.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
INSTALL_ROOT=/opt/sonoscdplayer
VENV="$INSTALL_ROOT/.venv"
export PYTHONDONTWRITEBYTECODE=1
umask 022

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/update.sh [--add web|sensor]... [--fan PIN|off]
                                   [--dry-run] [--yes] [--color auto|always|never]

From a new release (unpacked software ZIP):
  sudo bash SonosCDPlayer-vX.Y.Z-software/scripts/update.sh
  replaces the program in /opt/sonoscdplayer (the Python environment, the
  configuration in /etc/sonoscdplayer and the CD library are kept), then
  brings everything else up to date.

From the installation itself (for example after git pull in a Git checkout):
  sudo bash /opt/sonoscdplayer/scripts/update.sh
  only brings everything else up to date.

"Everything else": missing operating-system packages, Python packages,
services and polkit rules of the installed components, the light sensor
helpers, the boot and shutdown screens; then the services are restarted.
--dry-run shows the plan and changes nothing. --yes skips the confirmation.

Adding a component that setup left out (works with both forms above):
  --add web      the web client, port 80, display keep/restore, avahi
  --add sensor   the APDS9306 light sensor service; turns on automatic
                 display and LED brightness and enables I2C if needed
                 (then a restart is required)

Case fan (switched by the Raspberry Pi kernel by the CPU temperature):
  --fan 16       turn it on at BCM pin 16 (checked against all other pins)
  --fan off      turn it off
  The fan line in config.txt always follows [fan] in player.toml; a change
  takes effect after a restart. See docs/FAN.md.
EOF
}

DRY_RUN=no YES=no COLOR=auto AFTER_COPY=no FAN=''
ADD=()
while (($#)); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --dry-run) DRY_RUN=yes; shift ;;
    --yes) YES=yes; shift ;;
    --color) COLOR="${2:?}"; shift 2 ;;
    --add)
      case "${2:-}" in
        web|sensor) ADD+=("$2") ;;
        *) echo "Unknown component for --add: ${2:-} (web or sensor)" >&2; exit 2 ;;
      esac
      shift 2 ;;
    --fan)
      [[ "${2:-}" =~ ^([0-9]|1[0-9]|2[0-7]|off)$ ]] || { echo "--fan takes a BCM pin (0..27) or off" >&2; exit 2; }
      FAN="$2"; shift 2 ;;
    --after-copy) AFTER_COPY=yes; shift ;;   # internal: run by the copied program
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
case "$COLOR" in auto|always|never) ;; *) echo 'Invalid --color' >&2; exit 2 ;; esac
if [[ "$COLOR" == always || ( "$COLOR" == auto && -t 1 && -z "${NO_COLOR+x}" && "${TERM:-dumb}" != dumb ) ]]; then
  BLUE=$'\033[1;34m' GREEN=$'\033[1;32m' YELLOW=$'\033[1;33m' RED=$'\033[1;31m' RESET=$'\033[0m'
  BOLD=$'\033[1m' CYAN=$'\033[1;36m'
else
  BLUE='' GREEN='' YELLOW='' RED='' RESET='' BOLD='' CYAN=''
fi
ADD_ARGS=()
for component in "${ADD[@]}"; do ADD_ARGS+=(--add "$component"); done
FAN_ARGS=()
[[ -n "$FAN" ]] && FAN_ARGS=(--fan "$FAN")
adding() { local c; for c in "${ADD[@]}"; do [[ "$c" == "$1" ]] && return 0; done; return 1; }
info() { printf '%s[INFO]%s %s\n' "$BLUE" "$RESET" "$*"; }
ok() { printf '%s[ OK ]%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s[WARN]%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
fail() { printf '%s[FAIL]%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }
section() { printf '\n%s== %s ==%s\n' "$CYAN" "$*" "$RESET"; }

[[ $EUID -eq 0 ]] || fail 'The update needs root privileges: sudo bash scripts/update.sh'
# shellcheck source=download_check.sh
source "$ROOT/scripts/download_check.sh"
[[ -d "$INSTALL_ROOT" && -x "$VENV/bin/python" ]] || fail "No installation in $INSTALL_ROOT; use scripts/setup.sh"

confirm() {
  [[ "$DRY_RUN" == no && "$YES" == no ]] || return 0
  [[ -t 0 ]] || fail 'Non-interactive update requires --yes'
  local answer
  while true; do
    read -r -p "${BOLD}$1 [y/n]:${RESET} " answer || fail 'Input closed'
    case "$answer" in
      y|Y|yes|YES) return 0 ;;
      n|N|no|NO) fail 'Update cancelled; nothing changed.' ;;
      *) warn 'Please answer y or n.' ;;
    esac
  done
}

printf '%sSonosCDPlayer update%s\n' "$CYAN" "$RESET"
if [[ "$ROOT" != "$INSTALL_ROOT" ]]; then
  # A new release: replace the program first, then let the new program
  # bring the rest up to date (it knows its own services and rules).
  section 'Program'
  info "New software: $ROOT ($(cat "$ROOT/VERSION" 2>/dev/null || echo unknown))"
  info "Installed: $INSTALL_ROOT ($(cat "$INSTALL_ROOT/VERSION" 2>/dev/null || echo unknown))"
  python3 -I -B "$ROOT/tools/install_program.py" --source "$ROOT" --update || fail 'Update not possible'
  if [[ "$DRY_RUN" == yes ]]; then
    section 'Services and rules (as they would be after the update)'
    python3 -B "$ROOT/tools/update_installation.py" --program "$ROOT" --install-root "$INSTALL_ROOT" "${ADD_ARGS[@]}"
    ok 'Preview only; nothing changed.'
    exit 0
  fi
  confirm 'Replace the program and update the installation now?'
  # Before the program is replaced: can the downloads it needs be made?
  check_downloads_possible "$ROOT/scripts/packages.lst" "$ROOT/requirements.txt" "$VENV/bin/python"
  python3 -I -B "$ROOT/tools/install_program.py" --source "$ROOT" --update --apply || fail 'Program update failed; the previous program is still in place'
  exec bash "$INSTALL_ROOT/scripts/update.sh" --after-copy --yes --color "$COLOR" "${ADD_ARGS[@]}" "${FAN_ARGS[@]}"
fi

if [[ -d "$INSTALL_ROOT/.git" && "$AFTER_COPY" == no ]]; then
  info "Git checkout: $(git -C "$INSTALL_ROOT" log -1 --format='%h %s' 2>/dev/null || echo unknown)"
fi
section 'Plan'
# The services run code from here as root: it must stay root-owned.
python3 -I -B "$ROOT/tools/install_program.py" --source "$INSTALL_ROOT" >/dev/null || fail "Program files in $INSTALL_ROOT must be root-owned and not writable by others (use sudo git ...)"
python3 -B "$ROOT/tools/update_installation.py" --plan "${ADD_ARGS[@]}" || fail 'Services cannot be updated'
I2C_DEVICE=/dev/i2c-1
if adding sensor; then
  [[ -e "$I2C_DEVICE" ]] || info 'The light sensor needs I2C: it will be enabled; restart afterwards'
  info 'Automatic display and LED brightness will be turned on in player.toml'
fi
if [[ "$FAN" == off ]]; then
  info 'The case fan will be turned off (player.toml, config.txt); restart afterwards'
elif [[ -n "$FAN" ]]; then
  info "The case fan will be switched on BCM$FAN (player.toml, config.txt); restart afterwards"
fi
if [[ "$DRY_RUN" == yes ]]; then
  ok 'Preview only; nothing changed.'
  exit 0
fi
confirm 'Update the installation now?'
check_downloads_possible "$ROOT/scripts/packages.lst" "$ROOT/requirements.txt" "$VENV/bin/python"

section 'Packages'
mapfile -t wanted < <(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$ROOT/scripts/packages.lst")
missing=()
for package in "${wanted[@]}"; do
  dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'install ok installed' || missing+=("$package")
done
if ((${#missing[@]})); then
  info "Installing missing packages: ${missing[*]}"
  apt-get update; apt-get install -y "${missing[@]}"
else
  ok 'All operating-system packages are installed'
fi
info 'Updating Python packages'
"$VENV/bin/python" -m pip install --quiet -r "$ROOT/requirements.txt"

section 'Services and rules'
python3 -B "$ROOT/tools/update_installation.py" --apply "${ADD_ARGS[@]}" || fail 'Updating services failed'

RESTART_NEEDED=no
if adding sensor; then
  section 'I2C and automatic brightness'
  if [[ ! -e "$I2C_DEVICE" ]]; then
    command -v raspi-config >/dev/null || fail 'raspi-config is required to enable I2C'
    info 'Enabling I2C'
    raspi-config nonint do_i2c 0
    [[ -e "$I2C_DEVICE" ]] || RESTART_NEEDED=yes
  fi
  python3 -B "$ROOT/tools/update_installation.py" \
    --enable-ambient "${SONOSCDPLAYER_CONFIG_DIR:-/etc/sonoscdplayer}/player.toml" \
    || fail 'Turning on automatic brightness failed'
fi

if [[ -x /usr/local/bin/apds9306d ]] || adding sensor; then
  section 'Light sensor'
  SENSOR_DIR="$ROOT/src/native/apds9306/service"
  make -C "$SENSOR_DIR" service
  install -m 0755 "$SENSOR_DIR/apds9306d" /usr/local/bin/apds9306d
  install -m 0755 "$SENSOR_DIR/apds9306" /usr/local/bin/apds9306
fi

if [[ -e /usr/local/libexec/sonoscdplayer-shutdown-display ]]; then
  section 'Boot and shutdown screens'
  PYTHON="$VENV/bin/python" sh "$ROOT/tools/install_screens.sh"
fi

CONFIG_DIR="${SONOSCDPLAYER_CONFIG_DIR:-/etc/sonoscdplayer}"
if [[ -n "$FAN" ]]; then
  section 'Case fan'
  python3 -B "$ROOT/tools/update_installation.py" --fan "$FAN" "$CONFIG_DIR/player.toml" \
    || fail 'Case fan not changed'
fi
# config.txt follows [fan] in player.toml; read by the firmware at the next start.
if fan_state="$(python3 -B "$ROOT/tools/fan_config.py" --player-config "$CONFIG_DIR/player.toml" --apply)"; then
  [[ "$fan_state" == changed ]] && { info 'config.txt: case fan line updated'; RESTART_NEEDED=yes; }
else
  [[ -n "$FAN" ]] && fail 'Case fan: config.txt not changed (see above)'
  warn 'Case fan: config.txt not changed (see above)'
fi

# The journal keeps the log on the SD card unless [service] persistent_log = false.
if log_state="$(python3 -B "$ROOT/tools/journal_config.py" --player-config "$CONFIG_DIR/player.toml" --apply)"; then
  [[ "$log_state" == changed ]] && info 'System log storage updated ([service] persistent_log)'
else
  warn 'System log storage not changed (see above)'
fi

section 'Restart'
systemctl daemon-reload
for unit in sonoscdplayer.target sonoscdplayer-web.service sonoscdplayer-port80.service apds9306d.service; do
  systemctl try-restart "$unit" 2>/dev/null || true
done
# Enabled units that are not running yet (port 80, an added web client or sensor).
for unit in apds9306d.service sonoscdplayer-web.service sonoscdplayer-port80.service; do
  [[ "$unit" != apds9306d.service || -e "$I2C_DEVICE" ]] || continue
  if systemctl is-enabled --quiet "$unit" 2>/dev/null && ! systemctl is-active --quiet "$unit"; then
    systemctl start "$unit" || warn "$unit did not start"
  fi
done
ok "Update completed: $(cat "$ROOT/VERSION" 2>/dev/null || echo unknown). Boot screen changes take effect at the next start."
if adding web; then
  info "Web client: http://$(hostname).local/"
fi
if [[ "$RESTART_NEEDED" == yes ]]; then
  warn 'Restart now (sudo reboot): I2C or the case fan only take effect after a restart.'
fi
