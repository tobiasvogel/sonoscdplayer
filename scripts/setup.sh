#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Interactive, explicit first-install orchestration; does not upgrade the OS.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
INSTALL_ROOT=/opt/sonoscdplayer
export PYTHONDONTWRITEBYTECODE=1
umask 022
# Same override as the player (src/sonoscdplayer/system/config_paths.py).
CONFIG_DIR="${SONOSCDPLAYER_CONFIG_DIR:-/etc/sonoscdplayer}"
PACKAGES="$ROOT/scripts/packages.lst"

usage() {
  cat <<'EOF'
Usage: bash scripts/setup.sh [--apply|--dry-run] [--service-user NAME]
  [--packages yes|no] [--spi yes|no] [--i2c yes|no]
  [--config yes|no] [--sensor yes|no] [--services yes|no] [--early-led yes|no]
  [--power-actions yes|no] [--drive-activity-events yes|no]
  [--connect-gestures yes|no] [--network-setup yes|no] [--web yes|no]
  [--screens yes|no] [--shutdown-services yes|no] [--splash-assembler yes|no]
  [--enable-services yes|no] [--start-services yes|no]
  [--start-buffer yes|no] [--hostname yes|no] [--yes] [--color auto|always|never]

Ordinary setup installs to /opt/sonoscdplayer with its own .venv.
An existing installation is never replaced by a different source tree.
--dry-run prints a plan and makes no system changes.
Missing choices are asked interactively; without a terminal they are errors.
Interactively, one question offers the complete installation (every component);
otherwise each component is asked separately. All suggestions are "yes".
--apply always ends with one yes/no confirmation. --yes (for scripts) answers it
and accepts the configured wiring after its pin check, without editing.
Existing configuration is retained unless initial hardware editing is confirmed.
Different service files are never overwritten.
--hostname yes renames the Pi to "sonoscdplayer" (sonoscdplayer.local in the network).
--start-buffer yes reads the start of the selected track in advance, so PLAY
starts within about two seconds (the drive reads after a CD, STOP or a track
change; needs the player services).
The setup does not run full-upgrade or reboot.
EOF
}

APPLY='' COLOR=auto CONFIRM_APPLY=no CONFIRM_HARDWARE=no
SERVICE_USER=''
PACKAGES_OPT='' SPI='' I2C='' CONFIG='' SENSOR='' SERVICES='' EARLY='' POWER='' WAKE='' CONNECT='' NETWORK='' WEB='' SCREENS='' SHUTDOWN='' ASSEMBLER='' ENABLE='' START='' HOSTNAME_OPT='' BUFFER=''
while (($#)); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --yes) CONFIRM_APPLY=yes CONFIRM_HARDWARE=yes; shift ;;
    --apply) [[ -z "$APPLY" ]] || { echo "Choose exactly one mode" >&2; exit 2; }; APPLY=yes; shift ;;
    --dry-run) [[ -z "$APPLY" ]] || { echo "Choose exactly one mode" >&2; exit 2; }; APPLY=no; shift ;;
    --service-user) SERVICE_USER="${2:?Missing service user}"; shift 2 ;;
    --packages) PACKAGES_OPT="${2:?}"; shift 2 ;;
    --spi) SPI="${2:?}"; shift 2 ;;
    --i2c) I2C="${2:?}"; shift 2 ;;
    --config) CONFIG="${2:?}"; shift 2 ;;
    --sensor) SENSOR="${2:?}"; shift 2 ;;
    --services) SERVICES="${2:?}"; shift 2 ;;
    --early-led) EARLY="${2:?}"; shift 2 ;;
    --power-actions) POWER="${2:?}"; shift 2 ;;
    --drive-activity-events) WAKE="${2:?}"; shift 2 ;;
    --connect-gestures) CONNECT="${2:?}"; shift 2 ;;
    --network-setup) NETWORK="${2:?}"; shift 2 ;;
    --web) WEB="${2:?}"; shift 2 ;;
    --screens) SCREENS="${2:?}"; shift 2 ;;
    --shutdown-services) SHUTDOWN="${2:?}"; shift 2 ;;
    --splash-assembler) ASSEMBLER="${2:?}"; shift 2 ;;
    --enable-services) ENABLE="${2:?}"; shift 2 ;;
    --start-services) START="${2:?}"; shift 2 ;;
    --hostname) HOSTNAME_OPT="${2:?}"; shift 2 ;;
    --start-buffer) BUFFER="${2:?}"; shift 2 ;;
    --color) COLOR="${2:?}"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
case "$COLOR" in auto|always|never) ;; *) echo 'Invalid --color' >&2; exit 2 ;; esac
if [[ "$COLOR" == always || ( "$COLOR" == auto && -t 1 && -z "${NO_COLOR+x}" && "${TERM:-dumb}" != dumb ) ]]; then
  BLUE=$'\033[1;34m' GREEN=$'\033[1;32m' YELLOW=$'\033[1;33m' RED=$'\033[1;31m' RESET=$'\033[0m'
  BOLD=$'\033[1m' CYAN=$'\033[1;36m' DIM=$'\033[2m'
  export SONOSCDPLAYER_COLOR=1  # the Python helpers colour their output too
else
  BLUE='' GREEN='' YELLOW='' RED='' RESET='' BOLD='' CYAN='' DIM=''
  export SONOSCDPLAYER_COLOR=0
fi
info() { printf '%s[INFO]%s %s\n' "$BLUE" "$RESET" "$*"; }
ok() { printf '%s[ OK ]%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s[WARN]%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
fail() { printf '%s[FAIL]%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }
section() { printf '\n%s== %s ==%s\n' "$CYAN" "$*" "$RESET"; }

# Suggestions apply only to interactive answers. CLI arguments are never inferred.
# Pressing Enter explicitly accepts the displayed suggestion.
ask_yes_no() {
  local name="$1" question="$2" value="${!1}" suggested="${3:-yes}" answer choice
  case "$suggested" in
    yes) choice='Y/n' ;;
    no) choice='y/N' ;;
    *) fail "Invalid suggested answer for $question: $suggested" ;;
  esac
  if [[ -z "$value" ]]; then
    [[ -t 0 ]] || fail "Missing --${name,,} selection for non-interactive setup: $question"
    while true; do
      read -r -p "${BOLD:-}$question${RESET:-} [$choice]: " answer || fail 'Input closed'
      case "$answer" in
        '') value="$suggested"; break ;;
        y|Y|yes|YES) value=yes; break ;;
        n|N|no|NO) value=no; break ;;
        *) warn 'Please answer y or n, or press Enter to accept the suggestion.' ;;
      esac
    done
  fi
  case "$value" in yes|no) ;; *) fail "Invalid value for $question: $value (expected yes or no)" ;; esac
  printf -v "$name" '%s' "$value"
}
ask_text() {
  local name="$1" question="$2" value="${!1}" suggested="${3:-}" answer
  if [[ -z "$value" ]]; then
    [[ -t 0 ]] || fail "Missing required value: $question"
    if [[ -n "$suggested" ]]; then
      read -r -p "${BOLD:-}$question${RESET:-} [$suggested]: " answer || fail 'Input closed'
    else
      read -r -p "${BOLD:-}$question${RESET:-}: " answer || fail 'Input closed'
    fi
    value="${answer:-$suggested}"
  fi
  [[ -n "$value" ]] || fail "Empty value: $question"
  printf -v "$name" '%s' "$value"
}

info 'SonosCDPlayer setup: installs the CD player on this Raspberry Pi.'
if [[ -z "$APPLY" ]]; then
  [[ -t 0 ]] || fail 'Specify --apply or --dry-run in non-interactive mode'
  while true; do
    read -r -p 'Choose mode: [p]review or [i]nstall: ' mode || fail 'Input closed'
    case "$mode" in p|P) APPLY=no; break;; i|I) APPLY=yes; break;; *) warn 'Choose p or i (no default).';; esac
  done
fi
# A real install also needs root privileges to inspect protected Polkit files.
# Fail before questions or preflight instead of reporting a false unit conflict.
if [[ "$APPLY" == yes && $EUID -ne 0 ]]; then
  fail 'Installation requires root privileges: sudo bash scripts/setup.sh --apply'
fi
# Raspberry Pi OS does not guarantee that an account named 'pi' exists.
# Prefer the account invoking sudo; fall back to 'pi' only if it exists.
suggested_user=''
if [[ "${SUDO_USER:-}" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "${SUDO_USER:-}" != root ]] && getent passwd "$SUDO_USER" >/dev/null; then
  suggested_user="$SUDO_USER"
elif getent passwd pi >/dev/null; then
  suggested_user=pi
fi
ask_text SERVICE_USER 'Existing non-root service account' "$suggested_user"
[[ "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$SERVICE_USER" != root ]] || fail 'Invalid service account name'
getent passwd "$SERVICE_USER" >/dev/null || fail 'Service account does not exist; create it explicitly before setup'
VENV="$INSTALL_ROOT/.venv"
# A new device normally needs everything. One question replaces the list;
# options given on the command line are always kept as they are.
DEVICE_NAME=sonoscdplayer
# Already named like this: nothing to ask or change.
[[ "$(hostname)" != "$DEVICE_NAME" ]] || HOSTNAME_OPT="${HOSTNAME_OPT:-no}"
# Scripted installs keep their host name unless --hostname yes is given.
[[ -t 0 ]] || HOSTNAME_OPT="${HOSTNAME_OPT:-no}"
OPTIONS=(PACKAGES_OPT SPI I2C CONFIG SENSOR SERVICES WEB EARLY POWER WAKE CONNECT NETWORK BUFFER ENABLE START SCREENS ASSEMBLER SHUTDOWN HOSTNAME_OPT)
FULL='' missing=no
for option in "${OPTIONS[@]}"; do [[ -n "${!option}" ]] || missing=yes; done
if [[ -t 0 && "$missing" == yes ]]; then
  section 'Components'
  ask_yes_no FULL 'Install everything (recommended for a new device)?'
  if [[ "$FULL" == yes ]]; then
    for option in "${OPTIONS[@]}"; do [[ -n "${!option}" ]] || printf -v "$option" yes; done
  fi
fi
ask_yes_no PACKAGES_OPT 'Install operating-system packages?'
ask_yes_no SPI 'Enable SPI interface (display)?'
ask_yes_no I2C 'Enable I2C interface (light sensor, character LCD)?'
ask_yes_no CONFIG 'Create missing configuration files?'
ask_yes_no SENSOR 'Build and install the APDS9306 light sensor service?'
ask_yes_no SERVICES 'Install the player services (systemd units and polkit rules)?'
if [[ "$SERVICES" == yes ]]; then
  ask_yes_no WEB 'Install the web client (browser, port 80 and 8081)?'
  ask_yes_no EARLY 'Switch the power LED on early during boot?'
  ask_yes_no POWER 'Allow the POWER button to shut down and restart?'
  ask_yes_no WAKE 'Wake the optical drive when a button is pressed?'
  ask_yes_no CONNECT 'Enable CONNECT button gestures (speaker selection)?'
  ask_yes_no NETWORK 'Enable WLAN setup from the device?'
  ask_yes_no BUFFER 'Read the start of the selected track in advance, so PLAY starts at once (recommended)?'
  ask_yes_no ENABLE 'Start the services automatically at boot?'
  ask_yes_no START 'Start the services right after installation?'
else
  for unwanted in EARLY POWER WAKE CONNECT NETWORK WEB BUFFER ENABLE START; do
    [[ -z "${!unwanted}" || "$FULL" == yes ]] || fail "--services no conflicts with option $unwanted"
  done
  EARLY=no POWER=no WAKE=no CONNECT=no NETWORK=no WEB=no BUFFER=no ENABLE=no START=no
fi
if [[ "$SENSOR" == yes && "$SERVICES" != yes ]]; then
  fail 'APDS9306 sensor service requires --services yes; no binaries have been installed.'
fi
ask_yes_no SCREENS 'Install boot and shutdown screens for the configured display?'
if [[ "$SCREENS" == yes ]]; then
  ask_yes_no ASSEMBLER 'Download the Raspberry Pi splash assembler (pinned version) for the boot screen?'
  if [[ "$SERVICES" == yes ]]; then
    ask_yes_no SHUTDOWN 'Show the shutdown screen early during shutdown?'
  else
    [[ -z "$SHUTDOWN" || "$FULL" == yes ]] || fail '--shutdown-services conflicts with --services no'
    SHUTDOWN=no
    warn 'Optional shutdown services require --services yes.'
  fi
else
  [[ ( -z "$ASSEMBLER" && -z "$SHUTDOWN" ) || "$FULL" == yes ]] || fail 'Splash assembler and shutdown services require --screens yes'
  ASSEMBLER=no SHUTDOWN=no
fi
ask_yes_no HOSTNAME_OPT "Rename this Pi to '$DEVICE_NAME' (web client at http://$DEVICE_NAME.local)?"

show_choice() {
  local label="$1" value="$2"
  if [[ "$value" == yes ]]; then printf '  %-44s %syes%s\n' "$label" "$GREEN" "$RESET"
  else printf '  %-44s %sno%s\n' "$label" "$DIM" "$RESET"; fi
}
section 'Summary'
printf '  %-44s %s\n' 'Software source' "$ROOT" 'Program installation' "$INSTALL_ROOT" \
  'Service account' "$SERVICE_USER" 'Python environment' "$VENV"
show_choice 'Operating-system packages' "$PACKAGES_OPT"
show_choice 'SPI interface (display)' "$SPI"
show_choice 'I2C interface (light sensor, character LCD)' "$I2C"
if [[ "$(hostname)" == "$DEVICE_NAME" ]]; then
  printf '  %-44s %s\n' 'Host name' "$DEVICE_NAME (unchanged)"
else
  show_choice "Rename to $DEVICE_NAME (now: $(hostname))" "$HOSTNAME_OPT"
fi
show_choice 'Missing configuration files' "$CONFIG"
show_choice 'Light sensor service' "$SENSOR"
show_choice 'Player services' "$SERVICES"
show_choice '  Web client (port 80 and 8081)' "$WEB"
show_choice '  Power LED early at boot' "$EARLY"
show_choice '  POWER button shuts down / restarts' "$POWER"
show_choice '  Wake drive on button press' "$WAKE"
show_choice '  CONNECT gestures' "$CONNECT"
show_choice '  WLAN setup' "$NETWORK"
show_choice '  Start buffer (PLAY starts at once)' "$BUFFER"
show_choice '  Start at boot' "$ENABLE"
show_choice '  Start after installation' "$START"
show_choice 'Boot and shutdown screens' "$SCREENS"
show_choice '  Splash assembler download' "$ASSEMBLER"
show_choice '  Early shutdown screen' "$SHUTDOWN"
if [[ "$SERVICES" == yes ]]; then
  info "Hardware access: missing gpio, spi and cdrom groups are added to $SERVICE_USER"
fi
# The preflight is read-only. It also checks rendered units against installed files.
preflight=(python3 -B "$ROOT/tools/setup_preflight.py" --repo "$ROOT"
  --service-user "$SERVICE_USER" --venv "$VENV"
  --mode "$( [[ "$APPLY" == yes ]] && printf apply || printf preview )"
  --packages "$PACKAGES_OPT" --spi "$SPI" --i2c "$I2C"
  --config "$CONFIG" --sensor "$SENSOR" --services "$SERVICES"
  --screens "$SCREENS" --assembler "$ASSEMBLER"
  --early-led "$EARLY" --shutdown-services "$SHUTDOWN"
  --power-actions "$POWER" --drive-activity-events "$WAKE"
  --connect-gestures "$CONNECT" --network-setup "$NETWORK" --web "$WEB")
if [[ "$APPLY" == no && "$CONFIRM_APPLY" == yes ]]; then
  fail '--yes requires --apply'
fi
if [[ "$APPLY" == yes && "$CONFIRM_APPLY" != yes && ! -t 0 ]]; then
  fail 'Non-interactive setup requires --yes after reviewing the actual wiring'
fi
section 'Checks'
info 'Running read-only preflight checks'
"${preflight[@]}" || fail 'Preflight failed; no installation steps were started.'
python3 -I -B "$ROOT/tools/install_program.py" --source "$ROOT" || fail 'Program installation preflight failed'
if [[ "$APPLY" == no ]]; then
  ok 'Preview only; no system modifications performed. Rerun with --apply to install.'
  exit 0
fi
[[ $EUID -eq 0 ]] || fail 'Use sudo for --apply (only after reviewing the plan).'
if [[ "$CONFIRM_APPLY" != yes ]]; then
  [[ -t 0 ]] || fail 'Non-interactive --apply requires --yes'
  # One explicit answer, without a suggestion: Enter alone asks again.
  while true; do
    answer=''
    read -r -p "${BOLD}Install now with these choices? [y/n]:${RESET} " answer || fail 'Input closed'
    case "$answer" in
      y|Y|yes|YES) break ;;
      n|N|no|NO) fail 'Installation not confirmed; nothing changed.' ;;
      *) warn 'Please answer y or n.' ;;
    esac
  done
fi
section 'Installation'
command -v python3 >/dev/null || fail 'python3 is required'
if [[ "$SPI" == yes || "$I2C" == yes || "$HOSTNAME_OPT" == yes ]]; then
  command -v raspi-config >/dev/null || fail 'raspi-config is required to configure SPI, I2C or the host name'
fi

# All subsequent helpers, builds and services use the final program tree.
python3 -I -B "$ROOT/tools/install_program.py" --source "$ROOT" --apply || fail 'Program installation failed'
ROOT="$INSTALL_ROOT"
cd -- "$ROOT"
PACKAGES="$ROOT/scripts/packages.lst"

if [[ "$PACKAGES_OPT" == yes ]]; then
  mapfile -t pkgs < <(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$PACKAGES")
  info 'Installing OS packages'; apt-get update; apt-get install -y "${pkgs[@]}"
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  info 'Creating Python environment'; python3 -m venv --system-site-packages "$VENV"
fi
info 'Installing Python runtime dependencies'
"$VENV/bin/python" -m pip install -r "$ROOT/requirements.txt"
export PYTHON="$VENV/bin/python"

if [[ "$CONFIG" == yes ]]; then
  info 'Creating only missing configuration files'
  python3 "$ROOT/tools/install_config.py" --service-user "$SERVICE_USER" --apply
fi
# Validate both files before any hardware setup, screen build or service start.
if [[ "$CONFIG" == yes || "$SCREENS" == yes || "$SERVICES" == yes ]]; then
  section 'Hardware'
  hardware=("$VENV/bin/python" -I -B "$ROOT/tools/configure.py" --initial-hardware --sensor "$SENSOR" --apply)
  [[ "$CONFIRM_HARDWARE" == yes ]] && hardware+=(--confirm-existing)
  "${hardware[@]}" || fail 'Hardware configuration not confirmed; no hardware setup or services started.'
fi
section 'Installation (continued)'
if [[ "$HOSTNAME_OPT" == yes ]]; then
  # raspi-config also updates /etc/hosts; avahi announces the new name.
  info "Renaming the Pi to $DEVICE_NAME"; raspi-config nonint do_hostname "$DEVICE_NAME"
fi
if [[ "$SPI" == yes ]]; then info 'Enabling SPI'; raspi-config nonint do_spi 0; fi
if [[ "$I2C" == yes ]]; then info 'Enabling I2C'; raspi-config nonint do_i2c 0; fi
if [[ "$SERVICES" == yes ]]; then
  info 'Checking hardware groups and runtime dependencies'
  python3 -I -B "$ROOT/tools/setup_runtime_access.py" --service-user "$SERVICE_USER" --venv "$VENV" --apply
fi
if [[ "$SENSOR" == yes ]]; then
  SENSOR_DIR="$ROOT/src/native/apds9306/service"
  info 'Compiling APDS9306 sensor helpers'
  make -C "$SENSOR_DIR" service
  install -m 0755 "$SENSOR_DIR/apds9306d" /usr/local/bin/apds9306d
  install -m 0755 "$SENSOR_DIR/apds9306" /usr/local/bin/apds9306
fi
if [[ "$SCREENS" == yes ]]; then
  [[ -f "$CONFIG_DIR/player.toml" ]] || fail 'Screens require the installed player.toml'
  if [[ "$ASSEMBLER" == yes ]]; then
    info 'Preparing pinned Raspberry Pi splash assembler'
    SPLASH_ASSEMBLER="$(bash "$ROOT/tools/prepare_splash_assembler.sh")"
    export SPLASH_ASSEMBLER
  fi
  info 'Building C shutdown display helper'
  sh "$ROOT/tools/build_shutdown_renderer.sh"
  info 'Installing C shutdown renderer and final shutdown hook'
  install -d -m 0755 /usr/local/libexec /usr/lib/systemd/system-shutdown
  install -m 0755 "$ROOT/build/shutdown/sonoscdplayer-shutdown-display" /usr/local/libexec/sonoscdplayer-shutdown-display
  install -m 0755 "$ROOT/systemd/sonoscdplayer-final-shutdown-hook" /usr/lib/systemd/system-shutdown/sonoscdplayer-final-screen
  info 'Updating configured boot and existing shutdown hooks'
  sh "$ROOT/tools/install_screens.sh" --renderer-installed
fi
if [[ "$SERVICES" == yes ]]; then
  [[ -f "$CONFIG_DIR/player.toml" ]] || fail 'Missing player.toml; create configuration before service installation'
  [[ -f "$CONFIG_DIR/interface.toml" ]] || fail 'Missing interface.toml; create configuration before service installation'
  [[ -x "$VENV/bin/python" ]] || fail 'Missing Python venv'
  info "Start buffer: $BUFFER"
  python3 -B "$ROOT/tools/update_installation.py" --start-buffer "$BUFFER" "$CONFIG_DIR/player.toml" \
    || fail 'Could not write the start buffer setting'
  out="$(mktemp -d)"
  trap 'rm -rf -- "${out:-}"' EXIT
  render=(python3 "$ROOT/tools/render_runtime_units.py" --output-dir "$out" --checkout "$ROOT/src" --python-venv "$VENV/bin/python" --service-user "$SERVICE_USER")
  for pair in "$POWER:power-actions" "$WAKE:drive-activity-events" "$CONNECT:connect-gestures" "$NETWORK:network-setup"; do
    value="${pair%%:*}"; name="${pair#*:}"
    [[ "$value" == yes ]] && render+=("--$name") || render+=("--no-$name")
  done
  info 'Rendering service files and rules'; "${render[@]}"
  install_cmd=(python3 "$ROOT/tools/install_runtime_services.py" --rendered-dir "$out" --target-unit "$ROOT/systemd/sonoscdplayer.target" --apply)
  [[ "$WEB" == yes ]] && install_cmd+=(--web --avahi-service "$ROOT/systemd/avahi/sonoscdplayer.service")
  [[ "$SENSOR" == yes ]] && install_cmd+=(--sensor-unit "$SENSOR_DIR/apds9306d.service")
  [[ "$SHUTDOWN" == yes ]] && install_cmd+=(--shutdown-units-dir "$ROOT/systemd")
  [[ "$ENABLE" == yes ]] && install_cmd+=(--enable)
  [[ "$START" == yes ]] && install_cmd+=(--start)
  if [[ "$EARLY" == yes ]]; then
    install_cmd+=(--early-led)
  fi
  info 'Installing reviewed service files'; "${install_cmd[@]}"
fi
if [[ -f "$CONFIG_DIR/player.toml" ]]; then
  # The kernel switches the case fan; config.txt follows [fan] in player.toml.
  if fan_state="$(python3 -B "$ROOT/tools/fan_config.py" --player-config "$CONFIG_DIR/player.toml" --apply)"; then
    [[ "$fan_state" == changed ]] && info 'config.txt: case fan set up; it works after the restart'
  else
    warn 'Case fan: config.txt not changed (see above); see docs/FAN.md'
  fi
fi
if [[ -f "$CONFIG_DIR/player.toml" ]]; then
  # Keep the system log on the SD card ([service] persistent_log, default true).
  if log_state="$(python3 -B "$ROOT/tools/journal_config.py" --player-config "$CONFIG_DIR/player.toml" --apply)"; then
    [[ "$log_state" == changed ]] && info 'System log is kept on the SD card (see docs/LOGS.md)'
  else
    warn 'System log storage not changed (see above)'
  fi
fi
ok 'Setup steps completed. No reboot initiated.'
if [[ "$WEB" == yes ]]; then
  name="$( [[ "$HOSTNAME_OPT" == yes ]] && printf '%s' "$DEVICE_NAME" || hostname )"
  info "After the restart (sudo reboot) the web client is at http://$name.local/"
fi
