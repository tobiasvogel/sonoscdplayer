"""Offline tests: never invoke the host service manager or hardware."""
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from tools import display_service_gate as gate


@pytest.fixture
def fixture(tmp_path):
    directory = tmp_path / 'gate'
    directory.mkdir(mode=0o700)
    permit = directory / gate.PERMIT
    permit.touch()
    cgroups = tmp_path / 'cgroups'
    cgroups.mkdir()
    (cgroups / 'cgroup.controllers').touch()
    calls = []
    overrides = {}

    def run(args, **kwargs):
        assert not permit.exists()  # must be closed before every systemctl call
        calls.append((args, kwargs))
        if args[1] == 'stop':
            return SimpleNamespace(returncode=0, stdout='')
        unit = args[-1]
        values = dict(LoadState='loaded', ActiveState='inactive', Job='0',
                      MainPID='0', ControlPID='0', ControlGroup='',
                      KillMode='control-group', SendSIGKILL='yes',
                      DropInPaths=f'/etc/systemd/system/{unit}.d/50-display-transition-gate.conf')
        values.update(overrides.get(unit, {}))
        return SimpleNamespace(returncode=0, stdout='\n'.join(
            f'{key}={value}' for key, value in values.items()))

    return gate.ServiceGate(directory=directory, cgroups=cgroups, run=run), permit, calls, overrides


def test_gate_closes_before_stop_and_verifies_all(fixture):
    adapter, permit, calls, _ = fixture
    assert adapter.quiesce()
    assert not permit.exists()
    assert [args[1] for args, _ in calls] == ['show'] * len(gate.UNITS) + ['stop'] + ['show'] * len(gate.UNITS)
    assert calls[len(gate.UNITS)][0][2:] == list(gate.UNITS)
    assert calls[len(gate.UNITS)][1]['timeout'] == 60
    assert adapter.quiesce()  # idempotent


@pytest.mark.parametrize('field,value', [('ActiveState', 'active'), ('Job', '42'),
    ('MainPID', '123'), ('ControlPID', '456'), ('KillMode', 'process'),
    ('SendSIGKILL', 'no'), ('DropInPaths', ''), ('LoadState', 'not-found')])
def test_unsafe_required_service_denies_quiescence(fixture, field, value):
    adapter, permit, _, overrides = fixture
    overrides['sonoscdplayer-oled.service'] = {field: value}
    assert not adapter.quiesce()
    assert not permit.exists()


def test_absent_optional_unit(fixture):
    adapter, _, calls, overrides = fixture
    unit = 'sonoscdplayer-shutdown-screen.service'
    overrides[unit] = {'LoadState': 'not-found'}
    assert adapter.quiesce()
    assert unit not in next(args for args, _ in calls if args[1] == 'stop')


@pytest.mark.parametrize('populated,expected', [('0', True), ('1', False), ('2', False)])
def test_cgroup_population(fixture, populated, expected):
    adapter, _, _, overrides = fixture
    group = adapter.cgroups / 'system.slice/oled.service'
    group.mkdir(parents=True)
    (group / 'cgroup.events').write_text(f'populated {populated}\nfrozen 0\n')
    overrides['sonoscdplayer-oled.service'] = {'ControlGroup': '/system.slice/oled.service'}
    assert adapter.quiesce() is expected


def test_timeout_leaves_gate_closed(fixture):
    adapter, permit, _, _ = fixture
    adapter.run = lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired('systemctl', 5))
    assert not adapter.quiesce()
    assert not permit.exists()


def test_bad_directory_never_runs_systemctl(fixture):
    adapter, _, calls, _ = fixture
    adapter.directory.chmod(0o777)
    assert not adapter.quiesce()
    assert not calls


def test_symlink_directory_refused(fixture, tmp_path):
    adapter, permit, calls, _ = fixture
    link = tmp_path / 'link'
    link.symlink_to(adapter.directory, target_is_directory=True)
    adapter.directory = link
    assert not adapter.quiesce()
    assert permit.exists()
    assert not calls


def test_no_cgroup_v2_denied(fixture):
    adapter, permit, calls, _ = fixture
    (adapter.cgroups / 'cgroup.controllers').unlink()
    assert not adapter.quiesce()
    assert not permit.exists()
    assert not calls


def test_reviewed_dropins_cover_every_consumer():
    root = Path(__file__).resolve().parents[2] / 'systemd/display-transition-gate'
    files = list(root.glob('*.d/*.conf'))
    assert {p.parent.name.removesuffix('.d') for p in files} == set(gate.UNITS)
    for path in files:
        text = path.read_text()
        assert 'ConditionPathExists=/run/sonoscdplayer-display-gate/normal-ready\n' in text
        assert 'KillMode=control-group\n' in text
        assert 'SendSIGKILL=yes\n' in text
        assert 'return_wait' not in text
        if path.parent.name in ('sonoscdplayer-shutdown-screen.service.d',
                                'sonoscdplayer-oled-shutdown-sentinel.service.d'):
            assert 'ExecStop=\n' in text
            assert "if [ -f /run/sonoscdplayer-display-gate/normal-ready ]; then exec " in text


@pytest.mark.parametrize('unit', ['sonoscdplayer.target', 'sonoscdplayer-player.service',
                                  'sonoscdplayer-web.service', 'ssh.service'])
def test_independent_services_never_touched(fixture, unit):
    adapter, permit, calls, overrides = fixture
    overrides[unit] = {'LoadState': 'not-found', 'ActiveState': 'active'}
    assert adapter.quiesce()
    assert not permit.exists()
    assert unit not in gate.UNITS
    assert all(unit not in args for args, _ in calls)
