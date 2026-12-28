"""Case fan: [fan] in player.toml becomes one gpio-fan line in config.txt."""
from pathlib import Path
import tomllib

import pytest

from sonoscdplayer.hardware.fan import FanConfig, fan_config
from tools import fan_config as tool
from tools import update_installation as updater
from tools.configure_hardware import configure, show_wiring
from tools.display_preflight import preflight_lines

ROOT = Path(__file__).resolve().parents[2]
PLAYER = (ROOT / 'config/player.example.toml').read_text(encoding='utf-8')
INTERFACE = (ROOT / 'config/interface.example.toml').read_text(encoding='utf-8')
LINE = 'dtoverlay=gpio-fan,gpiopin=23,temp=55000,hyst=10000'


def test_settings_and_overlay_line():
    assert fan_config({}) == FanConfig()
    assert fan_config(tomllib.loads(PLAYER)).enabled is False
    fan = fan_config({'fan': {'enabled': True, 'pin': 23}})
    assert fan.overlay_line() == LINE
    fan = fan_config({'fan': {'enabled': True, 'pin': 4, 'on_celsius': 60, 'off_celsius': 52}})
    assert fan.overlay_line() == 'dtoverlay=gpio-fan,gpiopin=4,temp=60000,hyst=8000'
    assert FanConfig().overlay_line() is None


@pytest.mark.parametrize('section, message', [
    ({'enabled': True}, 'fan.pin'),
    ({'enabled': True, 'pin': 28}, 'fan.pin'),
    ({'enabled': 'yes', 'pin': 23}, 'fan.enabled'),
    ({'enabled': True, 'pin': 23, 'on_celsius': 90}, 'on_celsius'),
    ({'enabled': True, 'pin': 23, 'on_celsius': 50, 'off_celsius': 50}, 'lower'),
    ({'speed': 3}, 'unknown'),
])
def test_invalid_settings_are_named(section, message):
    with pytest.raises(ValueError, match=message):
        fan_config({'fan': section})


def test_block_added_replaced_and_removed():
    base = 'dtparam=spi=on\n[all]\n'
    added = tool.update(base, LINE)
    assert added.endswith(f'\n{tool.BEGIN}\n[all]\n{LINE}\n{tool.END}\n')
    assert tool.update(added, LINE) == added
    other = LINE.replace('23', '19')
    changed = tool.update(added, other)
    assert other in changed and LINE not in changed and changed.count(tool.BEGIN) == 1
    removed = tool.update(added, None)
    assert tool.BEGIN not in removed and removed.startswith('dtparam=spi=on')
    assert tool.update('no newline at end', None) == 'no newline at end'


def test_own_fan_lines_are_moved_or_reported():
    moved = tool.update(f'{LINE}\ndtparam=audio=on\n', LINE)
    assert moved.count(LINE) == 1 and moved.index('dtparam') < moved.index(tool.BEGIN)
    with pytest.raises(tool.ConflictError, match='differently'):
        tool.update('dtoverlay=gpio-fan,gpiopin=14\n', LINE)
    assert tool.update('# dtoverlay=gpio-fan,gpiopin=14\n', LINE).count('gpiopin=14') == 1
    kept = 'dtoverlay=gpio-fan,gpiopin=14\n'
    assert tool.update(kept, None) == kept          # a manual setup without [fan] stays
    with pytest.raises(tool.ConflictError, match='not closed'):
        tool.update(f'{tool.BEGIN}\n{LINE}\n', LINE)


def player_with_fan(pin):
    return tomllib.loads(PLAYER.replace('enabled = false\n# pin = 23',
                                        f'enabled = true\npin = {pin}'))


def test_pin_check_against_everything_configured():
    interface = tomllib.loads(INTERFACE)
    assert tool.pin_problems(player_with_fan(23), interface) == []
    assert 'buttons.skip' in tool.pin_problems(player_with_fan(16), interface)[0]
    assert 'led_outputs.power_pin' in tool.pin_problems(player_with_fan(12), interface)[0]
    assert 'SPI0' in tool.pin_problems(player_with_fan(10), interface)[0]
    assert 'I2C1' in tool.pin_problems(player_with_fan(3), interface)[0]
    assert 'dc_pin' in tool.pin_problems(player_with_fan(25), interface)[0]
    report = preflight_lines(player_with_fan(16), interface, 'ssd1327')
    assert any('fan.pin' in line and 'CONFLICT' in line for line in report)


def run_tool(tmp_path, player_text, config_text, *extra):
    player = tmp_path / 'player.toml'
    player.write_text(player_text, encoding='utf-8')
    interface = tmp_path / 'interface.toml'
    interface.write_text(INTERFACE, encoding='utf-8')
    config = tmp_path / 'config.txt'
    config.write_text(config_text, encoding='utf-8')
    code = tool.main(['--player-config', str(player), '--interface-config', str(interface),
                      '--config-txt', str(config), *extra])
    return code, config.read_text(encoding='utf-8')


def test_tool_reports_then_applies_with_backup(tmp_path, capsys):
    text = PLAYER.replace('enabled = false\n# pin = 23', 'enabled = true\npin = 23')
    code, after = run_tool(tmp_path, text, '[all]\n')
    assert (code, after, capsys.readouterr().out) == (0, '[all]\n', 'changed\n')
    code, after = run_tool(tmp_path, text, '[all]\n', '--apply')
    assert code == 0 and LINE in after
    assert (tmp_path / 'config.txt.sonoscdplayer.bak').read_text() == '[all]\n'
    code, _ = run_tool(tmp_path, PLAYER, '[all]\n', '--apply')
    assert code == 0 and capsys.readouterr().out.endswith('unchanged\n')


def test_tool_refuses_used_pins_and_invalid_settings(tmp_path, capsys):
    code, after = run_tool(tmp_path, PLAYER.replace('enabled = false\n# pin = 23',
                                                    'enabled = true\npin = 16'), '[all]\n', '--apply')
    assert code == 3 and after == '[all]\n' and 'buttons.skip' in capsys.readouterr().err
    code, _ = run_tool(tmp_path, PLAYER.replace('enabled = false', 'enabled = true'), '', '--apply')
    assert code == 2


def test_update_installation_sets_and_checks_the_pin(tmp_path, monkeypatch):
    player = tmp_path / 'player.toml'
    player.write_text(PLAYER, encoding='utf-8')
    interface = tmp_path / 'interface.toml'
    interface.write_text(INTERFACE, encoding='utf-8')
    assert updater.set_fan(player, 23, interface=interface, now=0)
    assert tomllib.loads(player.read_text())['fan'] == {
        'enabled': True, 'pin': 23, 'on_celsius': 55, 'off_celsius': 45}
    assert not updater.set_fan(player, 23, interface=interface, now=1)
    with pytest.raises(ValueError, match='buttons.skip'):
        updater.set_fan(player, 16, interface=interface, now=2)
    assert tomllib.loads(player.read_text())['fan']['pin'] == 23
    assert updater.set_fan(player, None, interface=interface, now=3)
    assert tomllib.loads(player.read_text())['fan']['enabled'] is False
    assert not updater.set_fan(player, None, interface=interface, now=4)


def test_fan_cannot_take_the_lcd_backlight_pin(tmp_path):
    from sonoscdplayer.hardware.displays.pins import load_display_pins

    player = tmp_path / 'player.toml'
    text = PLAYER.replace('controller = "ssd1327"',
                          'controller = "gc9a01"\nbacklight_pin = 23')
    player.write_text(text, encoding='utf-8')
    assert load_display_pins(player).backlight_pin == 23
    interface = tmp_path / 'interface.toml'
    interface.write_text(INTERFACE, encoding='utf-8')
    with pytest.raises(ValueError, match='backlight_pin'):
        updater.set_fan(player, 23, interface=interface, now=0)
    assert player.read_text(encoding='utf-8') == text


def test_update_installation_fan_option(tmp_path, monkeypatch, capsys):
    player = tmp_path / 'player.toml'
    player.write_text(PLAYER, encoding='utf-8')
    interface = tmp_path / 'interface.toml'
    interface.write_text(INTERFACE, encoding='utf-8')
    monkeypatch.setenv('SONOSCDPLAYER_CONFIG_DIR', str(tmp_path))
    assert updater.main(['--fan', '23', str(player)]) == 0
    assert 'Case fan on BCM23' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        updater.main(['--fan', 'fast', str(player)])


def test_hardware_review_asks_for_the_fan_pin():

    def read(prompt):
        if prompt.startswith('fan.pin'):
            return '23'
        return ''
    player, _ = configure(PLAYER, INTERFACE, sensor=False, read=read, out=lambda _: None)
    fan = tomllib.loads(player)['fan']
    assert (fan['enabled'], fan['pin']) == (True, 23)
    shown = []
    show_wiring(player, INTERFACE, out=shown.append)
    assert any('Case fan' in line for line in shown)
    off, _ = configure(player, INTERFACE, sensor=False,
                       read=lambda p: '-1' if p.startswith('fan.pin') else '',
                       out=lambda _: None)
    assert tomllib.loads(off)['fan']['enabled'] is False


def old_player_without_temperatures():
    """A player.toml from before the fan: [fan] with only enabled (as setup left it)."""
    start = PLAYER.index('[fan]')
    end = PLAYER.index('\n[', start + 1)
    return PLAYER[:start] + '[fan]\nenabled = false\n' + PLAYER[end:]


def test_turning_on_writes_missing_temperatures_and_keeps_own_ones(tmp_path):
    player = tmp_path / 'player.toml'
    player.write_text(old_player_without_temperatures(), encoding='utf-8')
    interface = tmp_path / 'interface.toml'
    interface.write_text(INTERFACE, encoding='utf-8')
    assert updater.set_fan(player, 23, interface=interface, now=0)
    assert tomllib.loads(player.read_text())['fan'] == {
        'enabled': True, 'pin': 23, 'on_celsius': 55, 'off_celsius': 45}
    own = player.read_text().replace('on_celsius = 55', 'on_celsius = 60')
    player.write_text(own, encoding='utf-8')
    assert updater.set_fan(player, 4, interface=interface, now=1)
    assert tomllib.loads(player.read_text())['fan']['on_celsius'] == 60


def test_hardware_review_writes_missing_temperatures():
    player, _ = configure(old_player_without_temperatures(), INTERFACE, sensor=False,
                          read=lambda p: '23' if p.startswith('fan.pin') else '',
                          out=lambda _: None)
    fan = tomllib.loads(player)['fan']
    assert (fan['on_celsius'], fan['off_celsius']) == (55, 45)


def test_fan_block_and_boot_block_stay_put_on_repeated_updates():
    """update.sh runs boot_config.py and then fan_config.py on every update;
    neither may move its existing block, or both rewrite config.txt each time."""
    from tools import boot_config
    fan_line = 'dtoverlay=gpio-fan,gpiopin=16,temp=55000,hyst=10000'
    config_text = 'dtparam=audio=on\n'
    config_text = tool.update(boot_config.update(config_text, ['dtparam=spi=on']), fan_line)
    after_boot_block_update = boot_config.update(config_text, ['dtparam=spi=on'])
    assert after_boot_block_update == config_text
    assert tool.update(after_boot_block_update, fan_line) == config_text


@pytest.mark.parametrize('fan', [False, True])
def test_nested_begin_cannot_consume_manual_config_lines(fan):
    from tools import boot_config
    module = tool if fan else boot_config
    # A missing END followed by a second block must not swallow user settings.
    damaged = (f'{module.BEGIN}\n[all]\narm_boost=1\n'
               f'{module.BEGIN}\n[all]\n{module.END}\n')
    with pytest.raises(module.ConflictError, match='not closed'):
        module.update(damaged, LINE if fan else ['dtparam=spi=on'])


def test_existing_fan_block_keeps_its_position_when_its_line_changes():
    old_text = ('dtparam=audio=on\n\n' + tool.BEGIN + '\n[all]\n'
                'dtoverlay=gpio-fan,gpiopin=16,temp=55000,hyst=10000\n'
                + tool.END + '\n\n[pi4]\narm_boost=1\n')
    new_text = tool.update(old_text, 'dtoverlay=gpio-fan,gpiopin=17,temp=55000,hyst=10000')
    assert new_text == old_text.replace('gpiopin=16', 'gpiopin=17')
