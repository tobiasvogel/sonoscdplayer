"""Support information: what a helper needs to know about a device ("About").

Used by the web client (Settings, About: everything, a copy-as-text button
and a log download) and by the display menu (Settings, About: a short
selection). Standard library only: the display service runs on the system
Python. Every reading is optional; one that fails becomes "unknown" and
never stops the others. Nothing here changes the system.

Deliberately left out, because users pass this on: names and IDs of Sonos
speakers, the household, WLAN names, user names and home paths. The log
download replaces speaker IDs and home paths (sanitize_log_line); speaker
names can still appear in it, which the web client says.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import time
import tomllib

from sonoscdplayer.system.private_details import without_private_details

COMMAND_SECONDS = 2.0
INTERNET_CHECK_HOST = ('musicbrainz.org', 443)
INTERNET_CHECK_SECONDS = 3.0
LOG_LINES = 500
LOG_COMMAND_SECONDS = 10
# Units of a complete installation; the ones not installed show as such.
SERVICES = ('sonoscdplayer-player.service', 'sonoscdplayer-oled.service',
            'sonoscdplayer-buttons.service', 'sonoscdplayer-led.service',
            'sonoscdplayer-web.service', 'sonoscdplayer-port80.service',
            'apds9306d.service')
# Bits of the firmware's throttled value (as vcgencmd get_throttled).
UNDERVOLTAGE_NOW, THROTTLED_NOW = 0x1, 0x4
UNDERVOLTAGE_SINCE_BOOT, THROTTLED_SINCE_BOOT = 0x10000, 0x40000
THROTTLED_FILE = Path('/sys/devices/platform/soc/soc:firmware/get_throttled')


def _read(path, default=None):
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace').strip('\x00 \n\t')
    except OSError:
        return default


def _run(command, runner=subprocess.run):
    try:
        # errors='replace': one byte that is not UTF-8 must not lose the whole reading.
        result = runner(command, capture_output=True, text=True, errors='replace',
                        timeout=COMMAND_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _toml(path):
    try:
        with open(path, 'rb') as stream:
            return tomllib.load(stream)
    except (OSError, ValueError):
        return {}


# -- single readings ---------------------------------------------------------
def pi_model(root=Path('/')):
    """The Raspberry Pi model from the device tree, or None."""
    return _read(root / 'proc/device-tree/model')


def os_release(root=Path('/')):
    """The operating system's PRETTY_NAME from /etc/os-release, or None."""
    text = _read(root / 'etc/os-release') or ''
    match = re.search(r'^PRETTY_NAME="?([^"\n]*)"?', text, re.MULTILINE)
    return match.group(1) if match else None


def kernel():
    """Kernel release and machine, e.g. ``6.12.25 (aarch64)``."""
    uname = platform.uname()
    return f'{uname.release} ({uname.machine})'


def uptime_seconds(root=Path('/')):
    """Seconds since boot, or None if unknown."""
    text = _read(root / 'proc/uptime')
    try:
        return int(float(text.split()[0]))
    except (AttributeError, IndexError, ValueError):
        return None


def cpu_temperature(root=Path('/')):
    """CPU temperature in degrees Celsius (one decimal), or None."""
    text = _read(root / 'sys/class/thermal/thermal_zone0/temp')
    try:
        return round(int(text) / 1000, 1)
    except (TypeError, ValueError):
        return None


def throttled(path=THROTTLED_FILE):
    """The firmware's throttled bits, or None (not a Raspberry Pi, no access)."""
    text = _read(path)
    try:
        return int(text, 16) if text is not None else None
    except ValueError:
        return None


def memory_mib(root=Path('/')):
    """(available, total) MiB."""
    values = {}
    for line in (_read(root / 'proc/meminfo') or '').splitlines():
        name, _, rest = line.partition(':')
        if name in ('MemTotal', 'MemAvailable'):
            try:
                values[name] = int(rest.split()[0]) // 1024
            except (IndexError, ValueError):
                pass
    if len(values) != 2:
        return None
    return values['MemAvailable'], values['MemTotal']


def disk_gib(path='/'):
    """(free, total) GiB of the file system holding ``path``."""
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return round(usage.free / 2 ** 30, 1), round(usage.total / 2 ** 30, 1)


def clock_synchronized(runner=subprocess.run):
    """True if the clock is synchronized by NTP, None if unknown."""
    command_output = _run(['timedatectl', 'show', '--property=NTPSynchronized', '--value'], runner)
    if command_output is None:
        return None
    return command_output.strip() == 'yes'


def ip_addresses(runner=subprocess.run):
    """[(interface, address)] of IPv4 and global IPv6 addresses, loopback left out."""
    command_output = _run(['ip', '-json', 'address', 'show'], runner)
    try:
        interfaces = json.loads(command_output) if command_output else []
    except ValueError:
        return []
    addresses = []
    for interface in interfaces:
        name = interface.get('ifname')
        if not isinstance(name, str) or name == 'lo':
            continue
        for entry in interface.get('addr_info') or ():
            if entry.get('family') == 'inet' or (entry.get('family') == 'inet6'
                                                 and entry.get('scope') == 'global'):
                if isinstance(entry.get('local'), str):
                    addresses.append((name, entry['local']))
    return addresses


def wifi_signal(root=Path('/')):
    """{interface: signal in dBm} from /proc/net/wireless."""
    signals = {}
    for line in (_read(root / 'proc/net/wireless') or '').splitlines()[2:]:
        parts = line.split()
        try:
            signals[parts[0].rstrip(':')] = int(float(parts[3]))
        except (IndexError, ValueError):
            pass
    return signals


def internet_reachable(host=INTERNET_CHECK_HOST, timeout=INTERNET_CHECK_SECONDS,
                       connect=socket.create_connection):
    """Name lookup and a TCP connection to the metadata server (no data sent)."""
    try:
        connection = connect(host, timeout=timeout)
    except OSError:
        return False
    connection.close()
    return True


def service_states(runner=subprocess.run, units=SERVICES):
    """{unit: active state} ('active', 'failed', 'inactive', ... or 'not-found')."""
    command_output = _run(['systemctl', 'show', '--property=Id,LoadState,ActiveState', *units],
                          runner)
    states = {unit: 'unknown' for unit in units}
    if command_output is None:
        return states
    for block in command_output.strip().split('\n\n'):
        fields = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        unit = fields.get('Id')
        if unit in states:
            states[unit] = ('not-found' if fields.get('LoadState') == 'not-found'
                            else fields.get('ActiveState', 'unknown'))
    return states


def drive(device=None, root=Path('/')):
    """Name, firmware, USB ID and bus position of the optical drive."""
    blocks = sorted((root / 'sys/block').glob('sr*'))
    name = Path(device).name if device else (blocks[0].name if blocks else None)
    if name is None:
        return None
    block = root / 'sys/block' / name
    drive_facts = {'device': '/dev/' + name, 'present': block.exists()}
    vendor = _read(block / 'device/vendor')
    model = _read(block / 'device/model')
    drive_facts['name'] = ' '.join(part for part in (vendor, model) if part) or None
    drive_facts['firmware'] = _read(block / 'device/rev')
    try:
        real = (block / 'device').resolve()
    except OSError:
        real = None
    drive_facts['usb_id'] = drive_facts['bus'] = None
    for parent in ([real, *real.parents] if real is not None else ()):
        vendor_id, product_id = _read(parent / 'idVendor'), _read(parent / 'idProduct')
        if vendor_id and product_id:
            drive_facts['usb_id'] = f'{vendor_id}:{product_id}'
            speed = _read(parent / 'speed')
            drive_facts['bus'] = 'USB ' + parent.name + (f', {speed} Mbit/s' if speed else '')
            break
    return drive_facts


# Defaults of the hardware modules, repeated here so that this module stays
# free of hardware imports; tests/system/test_support_info.py checks that
# they still match (hardware/displays/pins.py, hardware/leds/led_service.py,
# hardware/fan.py).
DEFAULT_DISPLAY_CONTROLLER = 'ssd1327'
DEFAULT_DISPLAY_DC_PIN = 25
DEFAULT_DISPLAY_RESET_PIN = 24
DEFAULT_CHARACTER_DISPLAY_I2C_BUS = 1
DEFAULT_CHARACTER_DISPLAY_I2C_ADDRESS = 0x27
DEFAULT_POWER_LED_PIN = 12
DEFAULT_CONNECTION_LED_PIN = 13
DEFAULT_FAN_ON_CELSIUS = 55
DEFAULT_FAN_OFF_CELSIUS = 45


def pin_summary(player, interface):
    """Short pin lists, e.g. {'display': 'DC 22, RST 27, BL 9', 'buttons': '14, 15, ...'}."""
    display = player.get('display', {}) if isinstance(player.get('display'), dict) else {}
    summary = {}
    controller = display.get('controller', DEFAULT_DISPLAY_CONTROLLER)
    if isinstance(controller, str) and controller.startswith('hd44780_'):
        address = display.get('i2c_address', DEFAULT_CHARACTER_DISPLAY_I2C_ADDRESS)
        summary['display'] = (f'I2C {display.get("i2c_bus", DEFAULT_CHARACTER_DISPLAY_I2C_BUS)}, '
                              + (f'0x{address:02X}' if type(address) is int else '?'))
    else:
        parts = [f'DC {display.get("dc_pin", DEFAULT_DISPLAY_DC_PIN)}',
                 f'RST {display.get("rst_pin", DEFAULT_DISPLAY_RESET_PIN)}']
        if display.get('backlight_pin', -1) not in (-1, None):
            parts.append(f'BL {display["backlight_pin"]}')
        summary['display'] = ', '.join(parts)
    buttons = interface.get('buttons', {}) if isinstance(interface.get('buttons'), dict) else {}
    summary['buttons'] = ', '.join(f'{name} {pin}' for name, pin in buttons.items()
                                   if type(pin) is int and pin >= 0) or None
    encoder = interface.get('encoder', {}) if isinstance(interface.get('encoder'), dict) else {}
    pins = [encoder.get(setting) for setting in ('encoder_a', 'encoder_b', 'encoder_sw')]
    summary['encoder'] = ('A {}, B {}, SW {}'.format(*pins)
                          if all(type(pin) is int for pin in pins) else None)
    leds = player.get('led_outputs', {}) if isinstance(player.get('led_outputs'), dict) else {}
    summary['leds'] = (f'{leds.get("power_pin", DEFAULT_POWER_LED_PIN)}, '
                       f'{leds.get("connection_pin", DEFAULT_CONNECTION_LED_PIN)}')
    fan = player.get('fan', {}) if isinstance(player.get('fan'), dict) else {}
    summary['fan'] = (f'{fan.get("pin")} ({fan.get("on_celsius", DEFAULT_FAN_ON_CELSIUS)}/'
                      f'{fan.get("off_celsius", DEFAULT_FAN_OFF_CELSIUS)} °C)'
                      if fan.get('enabled') else None)
    return summary


def configuration(player, ui_settings):
    """The few settings support needs: display, theme, drive spin-down and
    persistent log.
    """
    display = player.get('display', {}) if isinstance(player.get('display'), dict) else {}
    service = player.get('service', {}) if isinstance(player.get('service'), dict) else {}
    power = player.get('drive_power', {}) if isinstance(player.get('drive_power'), dict) else {}
    ui_section = (ui_settings.get('ui', {}) if isinstance(ui_settings.get('ui'), dict)
                  else {})
    return {'display': display.get('controller', DEFAULT_DISPLAY_CONTROLLER),
            'theme': ui_section.get('theme', 'default'),
            'drive_spin_down': power.get('idle_spin_down_seconds'),
            'persistent_log': service.get('persistent_log', True)}


def _sanitized(text):
    """Text from the player without speaker IDs, addresses and home paths."""
    if not isinstance(text, str) or not text:
        return None
    return without_private_details(text)[:200]


def player_facts(status):
    """What the about page uses from the player's status reply (no names, no IDs)."""
    state = status.get('state') if isinstance(status, dict) else None
    if not isinstance(state, dict):
        return None
    player = state.get('player') if isinstance(state.get('player'), dict) else {}
    disc = state.get('disc') if isinstance(state.get('disc'), dict) else {}
    sonos = state.get('sonos') if isinstance(state.get('sonos'), dict) else {}
    metadata = state.get('metadata') if isinstance(state.get('metadata'), dict) else {}
    return {'mode': player.get('mode'), 'error': _sanitized(player.get('error')),
            'disc_mode': disc.get('mode'), 'disc_device': disc.get('device'),
            'track_count': disc.get('track_count'),
            'cdtext': metadata.get('cdtext_status'), 'match': metadata.get('match_status'),
            'sonos_connected': sonos.get('owned') is True,
            'sonos_transport': sonos.get('transport')}


def _reading_or_unknown(read, *arguments, unknown=None):
    """``read(*arguments)``, or ``unknown`` if it fails for any reason.

    The configuration files and the player's reply come from outside; a
    value of an unexpected type must cost only its own row, never the page.
    """
    try:
        return read(*arguments)
    except Exception:
        return unknown


@dataclass
class FactSources:
    """Where the readings come from; tests replace them."""
    root: Path = Path('/')
    runner: object = subprocess.run
    connect: object = socket.create_connection
    throttled_file: Path = THROTTLED_FILE


def collect(*, status=None, player_config=None, interface_config=None, ui_config=None,
            internet=True, fact_sources=None):
    """All facts as a plain dict (JSON-able). ``status``: the player's status reply."""
    from sonoscdplayer.system import config_paths
    from sonoscdplayer.system.version import version_and_commit
    fact_sources = fact_sources or FactSources()
    root = fact_sources.root
    player = _toml(player_config or config_paths.player_config())
    interface = _toml(interface_config or config_paths.interface_config())
    ui_settings = _toml(ui_config or config_paths.ui_config())
    facts_player = _reading_or_unknown(player_facts, status)
    version = version_and_commit()
    return {
        'collected': time.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'system': {
            'model': pi_model(root), 'os': os_release(root), 'kernel': kernel(),
            'hostname': socket.gethostname(), 'uptime': uptime_seconds(root),
            'temperature': cpu_temperature(root),
            'throttled': throttled(fact_sources.throttled_file),
            'memory': memory_mib(root), 'disk': disk_gib(str(root)),
            'clock_synchronized': clock_synchronized(fact_sources.runner),
        },
        'network': {
            'addresses': ip_addresses(fact_sources.runner), 'wifi_signal': wifi_signal(root),
            'internet': internet_reachable(connect=fact_sources.connect) if internet else None,
        },
        'software': {
            'version': version.get('version'), 'commit': version.get('commit'),
            'python': platform.python_version(),
            'services': service_states(fact_sources.runner),
        },
        'drive': _reading_or_unknown(
            drive, facts_player.get('disc_device') if facts_player else None, root),
        'player': facts_player,
        'configuration': _reading_or_unknown(configuration, player, ui_settings, unknown={}),
        'pins': _reading_or_unknown(pin_summary, player, interface, unknown={}),
    }


# -- localized rows ---------------------------------------------------------
def _duration(seconds, translate):
    if seconds is None:
        return None
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    return translate('about.value.uptime', days=days, hours=hours, minutes=rest // 60)


def power_text(bits, translate):
    """'ok', 'under-voltage now', ... from the throttled bits."""
    if bits is None:
        return None
    if bits & UNDERVOLTAGE_NOW:
        return translate('about.value.undervoltage_now')
    if bits & UNDERVOLTAGE_SINCE_BOOT:
        return translate('about.value.undervoltage_since_boot')
    if bits & (THROTTLED_NOW | THROTTLED_SINCE_BOOT):
        return translate('about.value.throttled')
    return translate('about.value.power_ok')


def services_text(states, translate):
    """'all running' or the units that are not (installed units only)."""
    installed = {unit: state for unit, state in states.items()
                 if state not in ('not-found', 'unknown')}
    if not installed:
        return None
    problems = [unit.removeprefix('sonoscdplayer-').removesuffix('.service') + f' ({state})'
                for unit, state in installed.items() if state != 'active']
    return (translate('about.value.services_ok', count=len(installed)) if not problems
            else ', '.join(problems))


def version_text(software):
    """Version with the git commit in brackets when known."""
    version = software.get('version') or '?'
    return version + (f' ({software["commit"]})' if software.get('commit') else '')


def _yes_no(value, translate):
    return None if value is None else translate('about.value.yes' if value else 'about.value.no')


def about_sections(facts, translate):
    """[(heading, [(label, value)])] with every value as text ('—' when unknown)."""
    system, network, software = facts['system'], facts['network'], facts['software']
    drive_facts, player = facts.get('drive') or {}, facts.get('player') or {}
    config, pins = facts['configuration'], facts['pins']
    temperature = system.get('temperature')
    memory, disk = system.get('memory'), system.get('disk')
    signals = network.get('wifi_signal') or {}
    addresses = ', '.join(f'{address} ({name})' for name, address in network.get('addresses') or ())
    if player.get('cdtext') or player.get('match'):
        names = translate('about.value.names_from', cdtext=player.get('cdtext') or '—',
                          match=player.get('match') or '—')
    else:
        names = None
    sections = [
        ('about.section.software', [
            ('about.version', version_text(software)),
            ('about.services', services_text(software.get('services') or {}, translate)),
            ('about.python', software.get('python')),
        ]),
        ('about.section.system', [
            ('about.model', system.get('model')),
            ('about.os', system.get('os')),
            ('about.kernel', system.get('kernel')),
            ('about.temperature', f'{temperature:.1f} °C' if temperature is not None else None),
            ('about.power', power_text(system.get('throttled'), translate)),
            ('about.memory', translate('about.value.memory', available=memory[0], total=memory[1])
             if memory else None),
            ('about.disk', (translate('about.value.disk', free=disk[0], total=disk[1])
                            if disk else None)),
            ('about.uptime', _duration(system.get('uptime'), translate)),
            ('about.clock', _yes_no(system.get('clock_synchronized'), translate)),
        ]),
        ('about.section.network', [
            ('about.hostname', system.get('hostname')),
            ('about.addresses', addresses or None),
            ('about.wifi_signal', ', '.join(f'{name} {dbm} dBm' for name, dbm in signals.items())
             or None),
            ('about.internet', _yes_no(network.get('internet'), translate)),
        ]),
        ('about.section.drive', [
            ('about.drive', drive_facts.get('name')),
            ('about.drive_firmware', drive_facts.get('firmware')),
            ('about.drive_device', drive_facts.get('device')),
            ('about.drive_usb', ', '.join(part for part in (drive_facts.get('usb_id'),
                                                           drive_facts.get('bus')) if part)
             or None),
            ('about.disc', (translate('about.value.tracks', count=player['track_count'])
                            if player.get('track_count') else player.get('disc_mode'))),
            ('about.names', names),
        ]),
        ('about.section.player', [
            ('about.player_mode', player.get('mode')),
            ('about.player_error', player.get('error')),
            ('about.sonos', (translate('about.value.sonos_connected',
                                       transport=player.get('sonos_transport') or '—')
                             if player.get('sonos_connected') else
                             translate('about.value.sonos_idle')) if player else None),
        ]),
        ('about.section.configuration', [
            ('about.display', config.get('display')),
            ('about.theme', config.get('theme')),
            ('about.drive_spin_down',
             (translate('about.value.seconds', seconds=config['drive_spin_down'])
              if config.get('drive_spin_down') else translate('about.value.off'))),
            ('about.persistent_log', _yes_no(config.get('persistent_log'), translate)),
        ]),
        ('about.section.pins', [
            ('about.pins_display', pins.get('display')),
            ('about.pins_buttons', pins.get('buttons')),
            ('about.pins_encoder', pins.get('encoder')),
            ('about.pins_leds', pins.get('leds')),
            ('about.pins_fan', pins.get('fan') or translate('about.value.off')),
        ]),
    ]
    return [(translate(heading), [(translate(label), value if value not in (None, '') else '—')
                                  for label, value in rows]) for heading, rows in sections]


def about_text(facts, translate):
    """Plain text for support requests (the web client's copy button)."""
    lines = [f'SonosCDPlayer – {translate("about.title")} – {facts.get("collected", "")}']
    for heading, rows in about_sections(facts, translate):
        lines += ['', heading]
        lines += [f'  {label}: {value}' for label, value in rows]
    return '\n'.join(lines) + '\n'


def display_rows(facts, translate):
    """The short selection for the device display: [(label, value)]."""
    system, software = facts['system'], facts['software']
    addresses = [address for _, address in facts['network'].get('addresses') or ()
                 if ':' not in address]
    model = (system.get('model') or '').replace('Raspberry Pi', 'Pi').strip() or None
    temperature = system.get('temperature')
    power = power_text(system.get('throttled'), translate)
    health = ' · '.join(part for part in (f'{temperature:.0f} °C' if temperature is not None
                                          else None, power) if part) or None
    rows = [('about.version', version_text(software)),
            ('about.addresses', ', '.join(addresses) or None),
            ('about.model', model),
            ('about.drive', (facts.get('drive') or {}).get('name')),
            ('about.health', health),
            ('about.services', services_text(software.get('services') or {}, translate))]
    return [(translate(label), value or '—') for label, value in rows]


# -- log download --------------------------------------------------------------
def sanitize_log_line(line):
    """A log line without speaker and household IDs or home paths (addresses stay)."""
    return without_private_details(line, hide_addresses=False)


def service_log(lines=LOG_LINES, runner=subprocess.run):
    """The last ``lines`` journal lines of the SonosCDPlayer services, sanitized.

    Returns None when the journal cannot be read (the web service is in the
    systemd-journal group through its unit).
    """
    command = ['journalctl', '--no-pager', '--output=short-iso', f'--lines={lines}']
    for unit in SERVICES:
        command += ['--unit', unit]
    try:
        # The journal can hold bytes that are not UTF-8 (e.g. from a speaker
        # name); they become U+FFFD instead of failing the whole download.
        result = runner(command, capture_output=True, text=True, errors='replace',
                        timeout=LOG_COMMAND_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip() or result.stdout.startswith('-- No entries'):
        return None
    return '\n'.join(sanitize_log_line(line) for line in result.stdout.splitlines()) + '\n'
