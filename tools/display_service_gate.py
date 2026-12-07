"""Opt-in systemd gate primitives for the display transition coordinator.

Requires the reviewed drop-ins in systemd/display-transition-gate to have
been installed and daemon-reloaded before use. The privileged caller owns
coordinator_lock and must serialize all configuration/install operations.
No normal-service release, install, shutdown or hardware access occurs here.
The gate is not a security boundary against administrators or direct GPIO I/O.
"""
from pathlib import Path
import os
import stat
import subprocess

GATE_DIRECTORY = Path('/run/sonoscdplayer-display-gate')
PERMIT = 'normal-ready'
# Only hardware consumers: never stop the target (PartOf propagates stops),
# player or web service. Configurable GPIO pins can overlap LED/I2C pins.
REQUIRED = ('sonoscdplayer-oled.service', 'sonoscdplayer-buttons.service',
            'sonoscdplayer-led.service')
OPTIONAL = ('sonoscdplayer-early-power-led.service',
            'sonoscdplayer-oled-shutdown-sentinel.service',
            'sonoscdplayer-shutdown-screen.service', 'sonoscdplayer-exitrd.service',
            'apds9306d.service')
UNITS = REQUIRED + OPTIONAL


class ServiceGate:
    """Close the boot-local permit, stop consumers and verify their exit.

    A missing permit denies new starts via ConditionPathExists. A permit is
    never recreated by this module, including on error. The stop check assumes
    systemd's cgroup v2 hierarchy, as on the supported Raspberry Pi OS setup.
    A caller must still stop/reap the separate trial process and suppress
    late native system-shutdown hooks before changing installed artifacts.
    """

    def __init__(self, *, directory=GATE_DIRECTORY, cgroups=Path('/sys/fs/cgroup'),
                 run=subprocess.run):
        self.directory = Path(directory)
        self.cgroups = Path(cgroups)
        self.run = run

    def close(self):
        """Remove the permit before stopping any units; refuse unsafe paths."""
        self.directory.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError('unsafe display gate directory')
            try:
                os.unlink(PERMIT, dir_fd=fd)
            except FileNotFoundError:
                pass
        finally:
            os.close(fd)

    def _systemctl(self, *args, timeout=5):
        return self.run(['/usr/bin/systemctl', *args], capture_output=True,
                        text=True, timeout=timeout, check=False)

    def _properties(self, unit):
        result = self._systemctl('show', '--no-pager', '--all',
            '--property=LoadState,ActiveState,Job,MainPID,ControlPID,ControlGroup,KillMode,SendSIGKILL,DropInPaths,NeedDaemonReload',
            unit)
        values = {}
        for line in result.stdout.splitlines():
            key, sep, value = line.partition('=')
            if not sep or key in values:
                raise ValueError('invalid systemctl property response')
            values[key] = value
        # systemctl may return 1 for an absent optional unit. Do not treat
        # arbitrary command errors or an incomplete response as absence.
        if values.get('LoadState') == 'not-found' and unit in OPTIONAL:
            if result.returncode in (0, 1) and values.get('ActiveState') == 'inactive' and values.get('Job') == '0':
                return None
        if result.returncode or values.get('LoadState') not in ('loaded', 'masked'):
            raise ValueError('cannot inspect unit: ' + unit)
        return values

    def _empty_cgroup(self, name):
        if not name:
            return True  # systemd reports no assigned control group
        path = Path(name)
        if not path.is_absolute() or '..' in path.parts or path == Path('/'):
            return False
        directory = self.cgroups.joinpath(*path.parts[1:])
        try:
            events = (directory / 'cgroup.events').read_text(encoding='ascii')
        except FileNotFoundError:
            return not directory.exists()
        return [line for line in events.splitlines() if line.startswith('populated ')] == ['populated 0']

    def quiesce(self):
        """Return True only after the gate is closed and hardware consumers stopped.

        The caller must keep the gate closed on False or exception. systemd
        stop is bounded; a timed-out or unkillable consumer is NOT quiesced.
        A previously queued start is superseded by the stop transaction.
        Reviewed drop-ins must remain installed throughout the operation.
        """
        try:
            self.close()
            if not (self.cgroups / 'cgroup.controllers').is_file():
                return False
            installed = []
            for unit in UNITS:
                values = self._properties(unit)
                if values is None:
                    continue
                # A mask also prevents manual starts; otherwise require the
                # expected reviewed drop-in to be loaded by systemd.
                expected = f'/{unit}.d/50-display-transition-gate.conf'
                if values['LoadState'] != 'masked' and not any(
                        path.endswith(expected) for path in values.get('DropInPaths', '').split()):
                    return False
                installed.append(unit)
            if self._systemctl('stop', *installed, timeout=60).returncode:
                return False
            for unit in installed:
                values = self._properties(unit)
                if values is None:
                    return False
                if values.get('ActiveState') not in ('inactive', 'failed') or values.get('Job') != '0':
                    return False
                if (values.get('MainPID') != '0' or values.get('ControlPID') != '0' or
                        values.get('KillMode') != 'control-group' or values.get('SendSIGKILL') != 'yes' or
                        'ControlGroup' not in values or not self._empty_cgroup(values['ControlGroup'])):
                    return False
            return True
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
