"""Exercise the existing service installer without touching systemd or /etc."""
from types import SimpleNamespace

import pytest

from tools import install_runtime_services as installer


HEADER = (b'# Opt-in only; install as a reviewed drop-in before enabling the coordinator.\n'
          b'[Unit]\nConditionPathExists=/run/sonoscdplayer-display-gate/normal-ready\n')
SERVICE = HEADER + b'\n[Service]\nKillMode=control-group\nSendSIGKILL=yes\n'


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    rendered = tmp_path / 'rendered'
    rendered.mkdir()
    for name in (*installer.UNITS[:4], installer.WEB):
        (rendered / name).write_text('[Service]\nExecStart=/bin/true\n')
    target = tmp_path / installer.TARGET
    target.write_text('[Unit]\nDescription=Player\n')
    units = tmp_path / 'units'
    units.mkdir()
    polkit = tmp_path / 'rules'
    calls = []
    monkeypatch.setattr(installer.subprocess, 'run',
                        lambda args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 0)
    args = ['--rendered-dir', str(rendered), '--unit-dir', str(units),
            '--polkit-dir', str(polkit), '--target-unit', str(target), '--web']
    return units, args, calls


def old_gate(units, unit, data=None):
    path = units / (unit + '.d') / '50-display-transition-gate.conf'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((HEADER if unit == installer.TARGET else SERVICE) if data is None else data)
    return path


def test_preview_and_apply_remove_only_exact_obsolete_gates(deployment, capsys):
    units, args, calls = deployment
    obsolete = [old_gate(units, unit) for unit in (installer.TARGET, installer.UNITS[0], installer.WEB)]
    # A different target override is not a retired gate; never delete it.
    unrelated = obsolete[0].with_name('60-local.conf')
    unrelated.write_text('[Unit]\nDescription=Local override\n')
    assert installer.main(args) == 0
    assert all(p.exists() for p in obsolete)
    assert capsys.readouterr().out.count('Would remove obsolete display gate:') == 3
    assert not calls
    assert installer.main([*args, '--apply']) == 0
    assert not any(p.exists() for p in obsolete)
    assert unrelated.exists()
    assert calls == [['systemctl', 'daemon-reload']]
    # Repeat installation without any stale gate.
    assert installer.main([*args, '--apply']) == 0
    assert unrelated.exists()


@pytest.mark.parametrize('unit', [installer.TARGET, installer.UNITS[0], installer.WEB])
def test_modified_gate_aborts_before_any_install(deployment, unit):
    units, args, calls = deployment
    path = old_gate(units, unit, b'# local changes\n')
    other = old_gate(units, installer.UNITS[0] if unit != installer.UNITS[0] else installer.WEB)
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert path.read_bytes() == b'# local changes\n'
    assert other.exists()
    assert not list(units.glob('*.service'))
    assert not calls


def test_other_service_override_still_blocks(deployment):
    units, args, calls = deployment
    path = old_gate(units, installer.UNITS[0])
    other = path.with_name('70-local.conf')
    other.write_text('[Service]\nRestart=no\n')
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert path.exists() and other.exists() and not calls


@pytest.mark.parametrize('directory_link', [False, True])
def test_symlink_gate_refused(deployment, tmp_path, directory_link):
    units, args, calls = deployment
    external = tmp_path / 'outside'
    external.mkdir()
    target = external / '50-display-transition-gate.conf'
    target.write_bytes(SERVICE)
    directory = units / (installer.WEB + '.d')
    if directory_link:
        directory.symlink_to(external, target_is_directory=True)
    else:
        directory.mkdir()
        (directory / target.name).symlink_to(target)
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert target.read_bytes() == SERVICE and not calls


def test_web_only_does_not_touch_player_or_target(deployment):
    units, args, calls = deployment
    old = [old_gate(units, unit) for unit in (installer.TARGET, installer.UNITS[0], installer.WEB)]
    web_args = args[:-3] + ['--web-only', '--apply']
    assert installer.main(web_args) == 0
    assert old[0].exists() and old[1].exists() and not old[2].exists()
    assert calls == [['systemctl', 'daemon-reload']]


def test_unprivileged_apply_cannot_remove_gates(deployment, monkeypatch):
    units, args, calls = deployment
    path = old_gate(units, installer.UNITS[0])
    monkeypatch.setattr(installer.os, 'geteuid', lambda: 1000)
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert path.exists() and not calls


def test_hardware_gate_not_removed(deployment):
    units, args, calls = deployment
    path = old_gate(units, 'sonoscdplayer-oled.service')
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert path.exists() and not calls


def test_setup_preflight_reports_removal_without_writes(deployment, tmp_path, monkeypatch):
    from pathlib import Path
    import shutil
    from tools import setup_preflight as preflight

    units, _, calls = deployment
    path = old_gate(units, installer.UNITS[0])
    repo = tmp_path / 'repo'
    (repo / 'tools').mkdir(parents=True)
    (repo / 'systemd').mkdir()
    shutil.copyfile(installer.__file__, repo / 'tools/install_runtime_services.py')
    (repo / 'tools/render_runtime_units.py').touch()
    (repo / 'systemd' / installer.TARGET).write_text('[Unit]\nDescription=Player\n')

    def fake_render(args, **kwargs):
        output = Path(args[args.index('--output-dir') + 1])
        for name in installer.UNITS[:4]:
            (output / name).write_text('[Service]\nExecStart=/bin/true\n')
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def redirect(value):
        if value == '/etc/systemd/system':
            return units
        if value == '/etc/polkit-1/rules.d':
            return tmp_path / 'rules'
        return Path(value)

    monkeypatch.setattr(preflight, 'Path', redirect)
    monkeypatch.setattr(preflight.subprocess, 'run', fake_render)
    errors, warnings = [], []
    preflight.inspect_runtime_units(repo, 'pi', tmp_path / 'venv', {},
                                   False, False, False, errors, warnings, True)
    assert not errors
    assert warnings == [f'Service installation will remove obsolete display gate: {path}']
    assert path.read_bytes() == SERVICE and not list(units.glob('*.service'))
    assert not calls


def test_changed_gate_during_install_is_not_deleted(deployment, monkeypatch):
    units, args, calls = deployment
    path = old_gate(units, installer.WEB)
    other = old_gate(units, installer.TARGET)
    original = installer.install_files

    def change_after_install(files):
        original(files)
        path.write_bytes(b'# modified after planning\n')

    monkeypatch.setattr(installer, 'install_files', change_after_install)
    with pytest.raises(SystemExit):
        installer.main([*args, '--apply'])
    assert path.read_bytes() == b'# modified after planning\n'
    assert other.exists() and not calls
