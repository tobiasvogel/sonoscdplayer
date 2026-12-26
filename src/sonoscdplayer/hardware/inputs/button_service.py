#!/usr/bin/env python3
"""The button service (sonoscdplayer-buttons.service).

Started with ``python3 -m sonoscdplayer.hardware.inputs.button_service``.
It samples the buttons and the rotary encoder (directly on GPIO or through
74HC165 shift registers), debounces them and detects long presses. Playback
buttons become one command each to the player service; encoder, CONNECT and
POWER events go to the display service as UI events (``--ui-events-socket``).
Commands are only sent with ``--execute --selected-target-execute``, as in
the installed unit; otherwise it only prints what it detects.
"""
import argparse
import queue
import json
import threading
import time
from pathlib import Path

from sonoscdplayer.hardware.inputs.event_engine import load_config, InputEngine
from sonoscdplayer.hardware.inputs.button_commands import map_event
from sonoscdplayer.hardware.inputs.play_button_preview import SelectedPlaybackTargetPreview
from sonoscdplayer.hardware.inputs.play_button_execute import SelectedPlaybackTargetExecutor, restart_player_service
from sonoscdplayer.hardware.inputs.power_gesture import PowerCoordinator
from sonoscdplayer.hardware.inputs.volume_buttons import VolumeExecutor, VolumeRepeat, NoPlaybackTargetSelected
from sonoscdplayer.hardware.inputs.connect_gesture import ConnectGesture

from sonoscdplayer.system import config_paths
from sonoscdplayer.system.player_socket import request_player

DEFAULT_SOCKET = config_paths.PLAYER_CONTROL_SOCKET

# PLAY can spend up to 120 seconds prebuffering before acknowledging.
# Response deadlines are total wall-clock bounds; no request is retried.
TRANSPORT_RESPONSE_TIMEOUTS = {
    'play-selected': 130.0,
    'pause': 10.0,
    'resume': 10.0,
    'stop': 10.0,
    'next': 130.0,
    'previous': 130.0,
    'eject': 10.0,
    'drive-activity': 30.0,
}
DEFAULT_COMMAND_RESPONSE_TIMEOUT = 1.0
REPLY_LIMIT_BYTES = 16384
# The first volume step on a stopped target may discover the speakers (~5 s).
VOLUME_RESPONSE_TIMEOUT = 15.0


def send_command(socket_path, command):
    """One attempt only: never queue or replay a hardware event."""
    request_reply(socket_path, command)
    return True


def request_reply(socket_path, command):
    """Like send_command, but return the player's reply dict."""
    response_timeout = (VOLUME_RESPONSE_TIMEOUT if command.startswith('volume ')
                        else TRANSPORT_RESPONSE_TIMEOUTS.get(
                            command, DEFAULT_COMMAND_RESPONSE_TIMEOUT))
    # Fail quickly on connect/send; allow bounded time for player work.
    reply = request_player({'command': command}, socket_path=socket_path,
                           connect_timeout_seconds=1.0, timeout_seconds=response_timeout,
                           max_reply_bytes=REPLY_LIMIT_BYTES)
    if (command.startswith('volume ')
            and reply.get('ok') is False
            and reply.get('error') == 'ValueError: no confirmed target'):
        raise NoPlaybackTargetSelected('no confirmed target')
    if reply.get('ok') is not True:
        raise ValueError('player rejected command')
    return reply


class DriveActivityPublisher:
    """Bounded, best-effort activity RPC; no GPIO-thread socket I/O."""

    def __init__(self, socket_path, *, sender=send_command,
                 max_pending=32):
        self.socket_path = socket_path
        self.sender = sender
        self._queue = queue.Queue(maxsize=max_pending)
        self._closed = threading.Event()
        self._thread = None

    def start(self):
        """Start the background sender."""
        if self._thread is not None:
            raise RuntimeError('drive activity publisher already started')
        self._thread = threading.Thread(
            target=self._run,
            name='drive-activity',
            daemon=True,
        )
        self._thread.start()

    def enqueue(self):
        """Note a button press that will use the drive (non-blocking)."""
        if self._closed.is_set():
            return False
        try:
            self._queue.put_nowait(None)
            return True
        except queue.Full:
            return False

    def _run(self):
        while not self._closed.is_set():
            try:
                self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._closed.is_set():
                break
            try:
                self.sender(self.socket_path, 'drive-activity')
            except Exception as exc:
                print(
                    'drive activity: unavailable ('
                    + type(exc).__name__ + '); not retrying',
                    flush=True,
                )

    def close(self):
        """Stop the background sender."""
        self._closed.set()


def should_publish_drive_activity(name, event, *, safe_executor):
    """Avoid duplicate activity for PLAY/PAUSE with synchronous preflight."""
    physical = (
        event == 'pressed'
        or (name == 'encoder' and event in ('left', 'right'))
    )
    if not physical:
        return False
    command = map_event(name, event)

    # Every physical press, including VOL+/VOL-, counts as drive activity.
    # The async publisher never waits in the GPIO loop; the volume executor
    # independently drops repeats while a player request is in flight.
    # The one exception is EJECT: a sleeping drive opens the tray without
    # spinning up, so EJECT never wakes it (the player checks the drive).
    if command == 'eject':
        return False
    # Safe executor performs synchronous wake before every mapped
    # transport action. Other physical inputs use the async publisher.
    return not (
        safe_executor
        and command in (
            'playpause', 'stop', 'next', 'previous'
        )
    )


def handle_event(name, event, *, commands=False, execute=False, playback_target_preview=None,
                 playback_target_executor=None):
    """Turn one button event into a player command (if commands are enabled)."""
    command = map_event(name, event)
    print(f'{name}: {event}' + (f' -> {command}' if command else ''), flush=True)
    if not command or not commands:
        return
    if not execute:
        if command == 'playpause' and playback_target_preview is not None:
            playback_target_preview.submit()
        else:
            print(f'command preview: {command}', flush=True)
        return
    if playback_target_executor is None:
        raise RuntimeError('executing commands requires the selected-target executor')
    # Explicitly allow only policy-checked transport actions. Other hardware
    # buttons remain blocked in safe execute mode.
    if command == 'playpause':
        playback_target_executor.submit()
    elif command in ('stop', 'next', 'previous', 'eject'):
        playback_target_executor.submit(command)
    else:
        print(f'command skipped in safe execute mode: {command}', flush=True)



def make_power_shutdown(enabled, requester=None, start=None):
    """Return the long-press callback; it never blocks the GPIO sampling loop."""
    if enabled and requester is None:
        from sonoscdplayer.system.power_action import PowerRequester
        requester = PowerRequester()
    start = start or (lambda shutdown_step: threading.Thread(
        target=shutdown_step, name='power-shutdown', daemon=True).start())

    def shutdown():
        if not enabled:
            print('power button held: shutdown preview only (--power-actions not set)', flush=True)
            return False
        print('power button held: requesting poweroff', flush=True)
        start(lambda: requester.request('poweroff'))
        return True
    return shutdown


def publish_connect_event(gesture, name, event, now_ms, publish, *,
                          separate_speaker_button=False):
    """Publish UI-only semantic gestures, never a network or Sonos action."""
    if name == 'speaker_select':
        if event == 'pressed' and separate_speaker_button:
            publish('speaker_select', 'pressed')
        return name == 'speaker_select'
    if name != 'connect':
        return False
    if event == 'pressed':
        gesture.press(now_ms)
        return True
    if event == 'released':
        action = gesture.release(now_ms)
        if action is not None:
            if action == 'status' and not separate_speaker_button:
                publish('speaker_select', 'pressed')
            else:
                publish('connect', action)
        return True
    return False


def tick_connect_event(gesture, now_ms, publish):
    """Emit bounded countdown updates while the CONNECT button is held."""
    action = gesture.tick(now_ms)
    if action is not None:
        publish('connect', action)
    return action


def pins_for(config):
    """GPIO pins of all buttons and the encoder from the configuration."""
    return {button_config.pin: button_config.pull for button_config in config.buttons.values()
            if isinstance(button_config.pin, int)} | {
        config.encoder.channel_a_pin: config.encoder.pull,
        config.encoder.channel_b_pin: config.encoder.pull,
        config.encoder.switch.pin: config.encoder.switch.pull}


def input_sources(config):
    """Where each input is read from: a GPIO pin or a shift-register channel."""
    return set(pins_for(config)) | {
        button.pin for button in config.buttons.values()
        if isinstance(button.pin, str)
    }


def run_sim(config, input_file):
    """JSON Lines input levels keyed by BCM pin or 'sr0:0'; first snapshot full."""
    engine = None
    levels = {}
    with open(input_file, encoding='utf8') as simulation_file:
        for line in simulation_file:
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            step = json.loads(line)
            levels.update({(int(input_source) if input_source.isdecimal() else input_source):
                           int(level) for input_source, level in step['levels'].items()})
            if not input_sources(config).issubset(levels):
                raise ValueError('First simulation sample must include all configured input sources')
            if any(level not in (0, 1) for level in levels.values()):
                raise ValueError('Simulation levels must be 0 or 1')
            if engine is None:
                engine = InputEngine(config, levels, step['ms'])
            else:
                for name, event in engine.sample(levels, step['ms']):
                    print(f'{step["ms"]}ms {name}: {event}', flush=True)


def run_gpio(config, *, commands=False, execute=False, socket_path=DEFAULT_SOCKET,
             ui_events_socket=None, playback_target_preview_enabled=False,
             playback_target_execute_enabled=False,
             drive_activity_enabled=False, power_actions=False,
             connect_gestures=False, gpio_warnings=False):
    """Main loop: sample the inputs, detect presses and gestures, send commands and UI events."""
    try:
        import RPi.GPIO as GPIO
    except ImportError as exc:
        raise RuntimeError('RPi.GPIO not installed; use --simulate FILE on other systems') from exc
    pulls = {'off': GPIO.PUD_OFF, 'up': GPIO.PUD_UP, 'down': GPIO.PUD_DOWN}
    pins = pins_for(config)
    from sonoscdplayer.hardware.inputs.shift_register_74hc165 import ShiftRegisterReader
    shift_register_reader = ShiftRegisterReader(GPIO, config.shift_registers)
    # Optional UI transport is started once, outside the GPIO sampling loop.
    # The producer uses put_nowait only; the worker owns all socket I/O.
    publisher = None
    activity_publisher = (
        DriveActivityPublisher(socket_path)
        if drive_activity_enabled else None
    )
    if ui_events_socket is not None:
        from sonoscdplayer.ui.menu.ui_event_bridge import AsyncEventPublisher
        publisher = AsyncEventPublisher(ui_events_socket)
    try:
        GPIO.setwarnings(bool(gpio_warnings))
        GPIO.setmode(GPIO.BCM)
        for pin, pull in pins.items():
            GPIO.setup(pin, GPIO.IN, pull_up_down=pulls[pull])
        shift_register_reader.setup()
        def sample():
            return {pin: GPIO.input(pin) for pin in pins} | shift_register_reader.sample()
        engine = InputEngine(config, sample(), time.monotonic_ns() // 1_000_000)
        playback_target_preview = (SelectedPlaybackTargetPreview(socket_path)
                                   if playback_target_preview_enabled else None)
        playback_target_executor = (
            SelectedPlaybackTargetExecutor(
                socket_path,
                sender=send_command,
                activity_before_read=drive_activity_enabled,
                notify=((lambda event: publisher.enqueue('play', event))
                        if publisher is not None else None),
                restart_player=restart_player_service,
            )
            if playback_target_execute_enabled else None
        )
        if publisher is not None:
            publisher.start()
        if activity_publisher is not None:
            activity_publisher.start()
        power = PowerCoordinator(
            config.power_hold_ms,
            publish=(publisher.enqueue if publisher is not None else (lambda *_: False)),
            shutdown=make_power_shutdown(power_actions))
        connect = ConnectGesture() if connect_gestures else None
        # Volume buttons act only in the safe selected-target execute mode;
        # otherwise their presses are merely logged like other diagnostics.
        volume_repeat = VolumeRepeat(config.volume_repeat_delay_ms,
                                     config.volume_repeat_interval_ms)
        volume = (
            VolumeExecutor(socket_path, sender=request_reply,
                           publish=(publisher.enqueue if publisher is not None else None))
            if execute and playback_target_executor is not None else None
        )
        separate_speaker_button = 'speaker_select' in config.buttons
        print('GPIO command mode active.' if execute else 'GPIO diagnostics active; Ctrl+C to exit. No Sonos commands.', flush=True)
        while True:
            now_ms = time.monotonic_ns() // 1_000_000
            for name, event in engine.sample(sample(), now_ms):
                power.event(name, event, now_ms)
                if connect is not None and name in ('connect', 'speaker_select'):
                    publish_connect_event(
                        connect, name, event, now_ms,
                        publisher.enqueue if publisher is not None
                        else (lambda *_: False),
                        separate_speaker_button=separate_speaker_button)
                elif publisher is not None:
                    publisher.enqueue(name, event)
                if (
                    activity_publisher is not None
                    and should_publish_drive_activity(
                        name, event,
                        safe_executor=playback_target_executor is not None,
                    )
                ):
                    activity_publisher.enqueue()
                handle_event(name, event, commands=commands, execute=execute,
                             playback_target_preview=playback_target_preview,
                             playback_target_executor=playback_target_executor)
                step = volume_repeat.event(name, event, now_ms)
                if volume is not None:
                    volume.submit(step)
            tick_ms = time.monotonic_ns() // 1_000_000
            power.tick(tick_ms)
            step = volume_repeat.tick(tick_ms)
            if volume is not None:
                volume.submit(step)
            if connect is not None:
                tick_connect_event(
                    connect, tick_ms,
                    publisher.enqueue if publisher is not None
                    else (lambda *_: False))
            time.sleep(config.poll_interval_ms / 1000)
    except KeyboardInterrupt:
        pass
    finally:
        if publisher is not None:
            publisher.close()
        if activity_publisher is not None:
            activity_publisher.close()
        GPIO.cleanup()


def main():
    """Command line of the button service (sonoscdplayer-buttons.service)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=None,
                        help='interface TOML (default: interface.toml in the standard config directory)')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--gpio', action='store_true')
    group.add_argument('--simulate', type=Path, metavar='JSONL')
    parser.add_argument('--commands', action='store_true', help='show allowed command mappings')
    parser.add_argument('--execute', action='store_true', help='execute safe PLAY/PAUSE, STOP, track changes and idle-only EJECT (requires --selected-target-execute)')
    parser.add_argument('--selected-target-preview', action='store_true',
                        help='read-only status/get-target planning for PLAY/PAUSE; never sends transport')
    parser.add_argument('--selected-target-execute', action='store_true',
                        help='with --execute: safe state-checked one-shot transport actions')
    parser.add_argument('--socket', default=DEFAULT_SOCKET)
    parser.add_argument(
        '--drive-activity-events',
        action='store_true',
        help='opt-in asynchronous physical activity RPC for idle drive wake',
    )
    parser.add_argument('--connect-gestures', action='store_true',
                        help='opt-in semantic CONNECT/network UI gestures; no network writes')
    parser.add_argument('--power-actions', action='store_true',
                        help='with --gpio: holding the power button really powers the system off '
                        '(needs the polkit rule from docs/POWER_BUTTON.md); otherwise preview only')
    parser.add_argument('--ui-events-socket', default=None,
                        help='optional nonblocking read-only UI event observer')
    args = parser.parse_args()
    if args.config is None:
        args.config = config_paths.interface_config()
    if args.execute and (not args.commands or not args.gpio):
        parser.error('--execute requires --commands --gpio')
    if args.selected_target_preview and (not args.gpio or not args.commands or args.execute):
        parser.error('--selected-target-preview requires --gpio --commands without --execute')
    if args.execute and not args.selected_target_execute:
        parser.error('--execute requires --selected-target-execute (legacy dispatch disabled)')
    if args.selected_target_execute and (not args.gpio or not args.commands or
                                         not args.execute or args.selected_target_preview):
        parser.error('--selected-target-execute requires --gpio --commands --execute without --selected-target-preview')
    if args.drive_activity_events and not args.gpio:
        parser.error('--drive-activity-events requires --gpio')
    if args.connect_gestures and (not args.gpio or args.ui_events_socket is None):
        parser.error('--connect-gestures requires --gpio and --ui-events-socket')
    if args.power_actions and not args.gpio:
        parser.error('--power-actions requires --gpio')
    if args.ui_events_socket is not None and not args.gpio:
        parser.error('--ui-events-socket requires --gpio')
    config = load_config(args.config)
    if args.gpio:
        # Only the physical service consumes the validated staged input tuning.
        # Simulation continues to exercise the original interface.toml.
        from sonoscdplayer.hardware.inputs.input_settings import merged_settings
        config = merged_settings(config)
    if args.simulate:
        run_sim(config, args.simulate)
    else:
        from sonoscdplayer.system.gpio_settings import gpio_warnings_enabled
        try:
            # GPIO library settings are shared with the other services in player.toml.
            gpio_warnings = gpio_warnings_enabled()
        except (OSError, ValueError) as exc:
            parser.error(f'invalid [gpio] settings in {config_paths.player_config()}: {exc}')
        run_gpio(config, commands=args.commands, execute=args.execute, socket_path=args.socket,
                 ui_events_socket=args.ui_events_socket,
                 playback_target_preview_enabled=args.selected_target_preview,
                 playback_target_execute_enabled=args.selected_target_execute,
                 drive_activity_enabled=args.drive_activity_events,
                 power_actions=args.power_actions,
                 connect_gestures=args.connect_gestures,
                 gpio_warnings=gpio_warnings)


if __name__ == '__main__':
    main()
