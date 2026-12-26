"""Support information (Settings, About): readings, privacy, text, log, web endpoints."""
import json
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import threading
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from sonoscdplayer.system import support_info as info
from sonoscdplayer.ui.i18n import Translator

ROOT = Path(__file__).resolve().parents[2]
# A home path as the player might log it (built here: no such literal in the repository).
HOME_PATH = '/' + 'home/someone/x'
STATUS = {'ok': True, 'state': {
    'player': {'mode': 'STOPPED', 'error': f'lost RINCON_ABC123 at 10.0.0.7 {HOME_PATH}'},
    'disc': {'mode': 'READY', 'device': '/dev/sr0', 'track_count': 12},
    'sonos': {'owned': False, 'target_uid': 'RINCON_ABC123', 'transport': 'STOPPED'},
    'metadata': {'cdtext_status': 'available', 'match_status': 'unique',
                 'album': 'Private Album'}}}
IP_JSON = json.dumps([
    {'ifname': 'lo', 'addr_info': [{'family': 'inet', 'local': '127.0.0.1'}]},
    {'ifname': 'eth0', 'addr_info': [{'family': 'inet', 'local': '10.0.0.20'},
                                     {'family': 'inet6', 'scope': 'link', 'local': 'fe80::1'}]}])
SYSTEMCTL = ('Id=sonoscdplayer-player.service\nLoadState=loaded\nActiveState=active\n\n'
             'Id=sonoscdplayer-oled.service\nLoadState=loaded\nActiveState=failed\n\n'
             'Id=apds9306d.service\nLoadState=not-found\nActiveState=inactive\n')


def runner(command, **kwargs):
    assert kwargs.get('timeout')
    outputs = {'ip': IP_JSON, 'systemctl': SYSTEMCTL, 'timedatectl': 'yes\n'}
    return subprocess.CompletedProcess(command, 0, outputs.get(command[0], ''), '')


def fake_root(tmp_path):
    root = tmp_path / 'root'
    files = {
        'proc/device-tree/model': 'Raspberry Pi 4 Model B Rev 1.5\x00',
        'etc/os-release': 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\n',
        'proc/uptime': '93784.12 1000.0\n',
        'sys/class/thermal/thermal_zone0/temp': '51634\n',
        'proc/meminfo': 'MemTotal: 3884000 kB\nMemFree: 1 kB\nMemAvailable: 3174400 kB\n',
        'proc/net/wireless': 'h1\nh2\n wlan0: 0000   55.  -61.  -256 0 0\n',
        'sys/devices/usb/1-1.2/idVendor': '152d\n',
        'sys/devices/usb/1-1.2/idProduct': '0583\n',
        'sys/devices/usb/1-1.2/speed': '480\n',
        'sys/devices/usb/1-1.2/host/target/0:0:0:0/vendor': 'ASUS    \n',
        'sys/devices/usb/1-1.2/host/target/0:0:0:0/model': 'SDRW-08U1MT     \n',
        'sys/devices/usb/1-1.2/host/target/0:0:0:0/rev': 'A103\n',
        'throttled': '50005\n',
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    block = root / 'sys/block/sr0'
    block.mkdir(parents=True)
    os.symlink(root / 'sys/devices/usb/1-1.2/host/target/0:0:0:0', block / 'device')
    return root


@pytest.fixture
def facts(tmp_path):
    fact_sources = info.FactSources(root=fake_root(tmp_path), runner=runner,
                                    connect=lambda *_a, **_k: open(os.devnull),
                                    throttled_file=tmp_path / 'root/throttled')
    player = tmp_path / 'player.toml'
    player.write_text('[display]\ncontroller = "gc9a01"\ndc_pin = 22\nrst_pin = 27\n'
                      'backlight_pin = 9\n\n[fan]\nenabled = true\npin = 16\n',
                      encoding='utf-8')
    return info.collect(status=STATUS, player_config=player,
                        interface_config=ROOT / 'config/interface.example.toml',
                        ui_config=ROOT / 'config/ui.example.toml', fact_sources=fact_sources)


def test_readings(facts):
    system, network = facts['system'], facts['network']
    assert system['model'] == 'Raspberry Pi 4 Model B Rev 1.5'
    assert system['os'] == 'Debian GNU/Linux 13 (trixie)'
    assert (system['uptime'], system['temperature']) == (93784, 51.6)
    assert system['memory'] == (3100, 3792) and system['clock_synchronized'] is True
    assert network['addresses'] == [('eth0', '10.0.0.20')]
    assert network['wifi_signal'] == {'wlan0': -61} and network['internet'] is True
    assert facts['drive'] == {'device': '/dev/sr0', 'present': True,
                              'name': 'ASUS SDRW-08U1MT', 'firmware': 'A103',
                              'usb_id': '152d:0583', 'bus': 'USB 1-1.2, 480 Mbit/s'}
    services = facts['software']['services']
    assert services['sonoscdplayer-oled.service'] == 'failed'
    assert services['apds9306d.service'] == 'not-found'
    assert facts['pins']['display'] == 'DC 22, RST 27, BL 9'
    assert facts['pins']['fan'] == '16 (55/45 °C)'
    assert facts['pins']['encoder'] == 'A 6, B 26, SW 5'


def test_text_holds_no_private_data_and_names_problems(facts):
    text = info.about_text(facts, Translator('en').translate)
    for private in ('RINCON', '10.0.0.7', '/home/', 'Private Album'):
        assert private not in text
    assert '10.0.0.20 (eth0)' in text                      # own LAN address stays
    assert 'Under-voltage!' in text                        # bit 0 of 0x50005
    assert 'oled (failed)' in text and 'apds9306d' not in text
    assert 'CD-TEXT: available, match: unique' in text
    assert '12 tracks' in text and '1 d 2 h 3 min' in text


def test_power_bits():
    translate = Translator('en').translate
    assert info.power_text(0, translate) == 'ok'
    assert info.power_text(0x10000, translate) == 'Under-voltage since start'
    assert info.power_text(0x40000, translate) == 'throttled'
    assert info.power_text(None, translate) is None


def test_display_selection(facts):
    rows = dict(info.display_rows(facts, Translator('de').translate))
    assert rows['Modell'] == 'Pi 4 Model B Rev 1.5'
    assert rows['IP-Adressen'] == '10.0.0.20'
    assert rows['Temperatur · Strom'] == '52 °C · Unterspannung!'


def test_failing_readings_give_unknown(tmp_path):
    def broken(command, **_):
        raise OSError('missing')
    fact_sources = info.FactSources(root=tmp_path, runner=broken, throttled_file=tmp_path / 'none',
                                    connect=lambda *_a, **_k: (_ for _ in ()).throw(OSError()))
    facts = info.collect(player_config=tmp_path / 'none.toml', fact_sources=fact_sources,
                         interface_config=tmp_path / 'none.toml', ui_config=tmp_path / 'x')
    text = info.about_text(facts, Translator('de').translate)
    assert 'Modell: —' in text and 'MusicBrainz erreichbar: nein' in text


def test_log_is_sanitized_and_missing_journal_is_reported():
    def journal(command, **_):
        assert command[0] == 'journalctl' and '--unit' in command
        return subprocess.CompletedProcess(command, 0, (
            f'player: target RINCON_ABC123 in Sonos_HH1.2 from {HOME_PATH}\n'), '')
    log = info.service_log(runner=journal)
    assert 'RINCON' not in log and 'Sonos_HH' not in log and '/home/' not in log
    assert '<speaker>' in log and '<household>' in log

    def denied(command, **_):
        return subprocess.CompletedProcess(command, 0, '-- No entries --\n', '')
    assert info.service_log(runner=denied) is None


def test_web_endpoints(tmp_path, monkeypatch, facts):
    from sonoscdplayer.web.server import make_handler
    from sonoscdplayer.web.state import WebPreferences

    class Player:
        def request(self, payload, timeout):
            assert payload == {'command': 'status'}
            return STATUS
    monkeypatch.setattr(info, 'collect', lambda **kwargs: facts)
    monkeypatch.setattr(info, 'service_log', lambda: 'line one\n')
    http = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(Player(), WebPreferences(tmp_path)))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        port = http.server_address[1]
        body = json.load(urlopen(f'http://127.0.0.1:{port}/api/about', timeout=5))
        assert body['ok'] is True and body['log_lines'] == info.LOG_LINES
        assert body['sections'][0]['rows'][0][1].startswith('0.9') or body['text']
        assert 'RINCON' not in json.dumps(body)
        reply = urlopen(f'http://127.0.0.1:{port}/api/about/log', timeout=5)
        assert reply.read() == b'line one\n'
        assert 'attachment' in reply.headers['Content-Disposition']
        monkeypatch.setattr(info, 'service_log', lambda: None)
        with pytest.raises(HTTPError) as error:
            urlopen(f'http://127.0.0.1:{port}/api/about/log', timeout=5)
        assert error.value.code == 503
    finally:
        http.shutdown()


def test_web_unit_may_read_the_journal():
    unit = (ROOT / 'systemd/sonoscdplayer-web.service').read_text()
    assert 'SupplementaryGroups=systemd-journal' in unit


def _real_command_printing(raw_bytes):
    """A runner that runs a real program (printf) with the caller's options."""
    def run(_command, **options):
        return subprocess.run(['printf', raw_bytes], **options)
    return run


def test_log_download_survives_bytes_that_are_not_utf8():
    # The journal can hold such bytes, e.g. from a speaker name in another encoding.
    log = info.service_log(runner=_real_command_printing(r'player: caf\351 ok\n'))
    assert log == 'player: caf\ufffd ok\n'


def test_command_readings_survive_bytes_that_are_not_utf8():
    assert info._run(['ignored'], runner=_real_command_printing(r'yes\377\n')) == 'yes\ufffd\n'


def test_values_of_unexpected_type_cost_only_their_own_rows(tmp_path):
    # A hand-edited player.toml and an unusual player reply: the page still comes.
    player = tmp_path / 'player.toml'
    player.write_text('display = 5\n[led_outputs]\npower_pin = "twelve"\n'
                      '[drive_power]\nidle_spin_down_seconds = "never"\n', encoding='utf-8')
    odd_display = tmp_path / 'odd-display.toml'
    odd_display.write_text('[display]\ncontroller = 7\n', encoding='utf-8')
    odd_status = {'ok': True, 'state': {'player': {'mode': 'STOPPED'},
                                        'disc': {'mode': 'READY', 'device': 42}}}
    fact_sources = info.FactSources(root=fake_root(tmp_path), runner=runner,
                                    connect=lambda *_a, **_k: open(os.devnull),
                                    throttled_file=tmp_path / 'root/throttled')
    for config, status in ((player, STATUS), (odd_display, odd_status)):
        facts = info.collect(status=status, player_config=config,
                             interface_config=ROOT / 'config/interface.example.toml',
                             ui_config=ROOT / 'config/ui.example.toml', fact_sources=fact_sources)
        text = info.about_text(facts, Translator('de').translate)
        assert 'Modell: Raspberry Pi 4 Model B Rev 1.5' in text
        assert info.display_rows(facts, Translator('de').translate)


def test_a_failing_reading_becomes_unknown():
    def broken(*_arguments):
        raise AttributeError('unexpected type')
    assert info._reading_or_unknown(broken, 1, unknown={}) == {}
    assert info._reading_or_unknown(broken) is None


def test_pin_defaults_match_the_hardware_modules():
    # support_info repeats them to stay free of hardware imports; they must not drift.
    from sonoscdplayer.hardware import fan
    from sonoscdplayer.hardware.displays.pins import DisplayPins
    from sonoscdplayer.hardware.leds.led_service import OutputConfig
    display = DisplayPins()
    leds = OutputConfig()
    assert info.DEFAULT_DISPLAY_CONTROLLER == display.controller
    assert info.DEFAULT_DISPLAY_DC_PIN == display.dc_pin
    assert info.DEFAULT_DISPLAY_RESET_PIN == display.rst_pin
    assert info.DEFAULT_CHARACTER_DISPLAY_I2C_BUS == display.i2c_bus
    assert info.DEFAULT_CHARACTER_DISPLAY_I2C_ADDRESS == display.i2c_address
    assert info.DEFAULT_POWER_LED_PIN == leds.power_pin
    assert info.DEFAULT_CONNECTION_LED_PIN == leds.connection_pin
    assert info.DEFAULT_FAN_ON_CELSIUS == fan.DEFAULT_ON
    assert info.DEFAULT_FAN_OFF_CELSIUS == fan.DEFAULT_OFF
