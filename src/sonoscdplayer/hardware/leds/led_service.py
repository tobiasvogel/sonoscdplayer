"""The LED service (sonoscdplayer-led.service): power and connection LED.

Started with ``python3 -m sonoscdplayer.hardware.leds.led_service``. It reads
the player status and the network state, turns them into LED patterns
(leds/model.py, leds/patterns.py) and drives both LEDs with PWM, dimmed by
the ambient light if enabled.

RPi.GPIO.PWM is *software timed PWM*, even on hardware-PWM-capable BCM12/13.
A future pigpio/backend can supply DMA/hardware timing without changing this model.
"""
from __future__ import annotations
import argparse
from sonoscdplayer.system import config_paths
from sonoscdplayer.system.gpio_settings import apply_gpio_warnings, gpio_warnings_enabled
from sonoscdplayer.system.player_socket import request_player
import json
import math
import subprocess
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from sonoscdplayer.hardware.sensors.ambient_light import AmbientConfig, read_lux, lux_to_brightness, BrightnessSmoother
from dataclasses import dataclass

from sonoscdplayer.hardware.leds.model import LedState, Led, Network, Pattern, classify_network, derive_led_state
from sonoscdplayer.hardware.leds.patterns import PatternConfig, ErrorHold, intensity


@dataclass(frozen=True)
class OutputConfig:
    """``[led_outputs]``: pins, PWM frequency, brightness and the ambient light settings."""
    power_pin: int = 12
    connection_pin: int = 13
    pwm_hz: int = 200
    tick_ms: int = 25
    brightness: float = 0.7
    active_high: bool = True
    error_hold_ms: int = 3000
    # Power LED in standby: as dim as still visible; not scaled by ambient light.
    standby_brightness: float = 0.02
    ambient: AmbientConfig = AmbientConfig()

    def __post_init__(self):
        if type(self.power_pin) is not int or type(self.connection_pin) is not int:
            raise ValueError('pins must be integers')
        if {self.power_pin, self.connection_pin} != {12, 13}:
            raise ValueError('LED outputs must use BCM12 and BCM13 exactly once')
        if type(self.pwm_hz) is not int or not 50 <= self.pwm_hz <= 1000:
            raise ValueError('pwm_hz outside 50..1000')
        if type(self.tick_ms) is not int or not 10 <= self.tick_ms <= 250:
            raise ValueError('tick_ms outside 10..250')
        if type(self.brightness) not in (int, float) or not math.isfinite(self.brightness) or not 0 <= self.brightness <= 1:
            raise ValueError('brightness outside 0..1')
        if type(self.active_high) is not bool:
            raise ValueError('active_high must be boolean')
        if type(self.error_hold_ms) is not int or not 0 <= self.error_hold_ms <= 60000:
            raise ValueError('error_hold_ms outside 0..60000')
        if (type(self.standby_brightness) not in (int, float) or not math.isfinite(self.standby_brightness)
                or not 0 <= self.standby_brightness <= 1):
            raise ValueError('standby_brightness outside 0..1')


def load_config(path: str) -> OutputConfig:
    """Read and validate ``[led_outputs]``; raises ValueError."""
    import tomllib
    with open(path, 'rb') as config_file:
        doc = tomllib.load(config_file)
    section = doc.get('led_outputs', {})
    if not isinstance(section, dict):
        raise ValueError('led_outputs must be a TOML table')
    ambient = section.pop('ambient', {})
    if not isinstance(ambient, dict): raise ValueError('led_outputs.ambient must be a TOML table')
    extra = set(ambient) - set(AmbientConfig.__dataclass_fields__)
    if extra: raise ValueError('unknown ambient keys: '+','.join(sorted(extra)))
    allowed = set(OutputConfig.__dataclass_fields__) - {'ambient'}
    unknown = set(section) - allowed
    if unknown:
        raise ValueError('unknown led_outputs keys: ' + ','.join(sorted(unknown)))
    return OutputConfig(**section, ambient=AmbientConfig(**ambient))


STATUS_REPLY_LIMIT_BYTES = 8192


def read_status(socket_path: str, timeout: float = 0.35) -> dict:
    """Read-only `status` via local owner-only control socket; never issue PLAY/STOP."""
    result = request_player({'command': 'status'}, socket_path=socket_path,
                            timeout_seconds=timeout, max_reply_bytes=STATUS_REPLY_LIMIT_BYTES)
    if not result.get('ok') or not isinstance(result.get('state'), dict):
        raise ValueError('status unavailable')
    return result['state']


class PwmOutputs:
    """Owns ONLY the configured BCM12/13 pins, releases and drives off on shutdown.

    `gpio_module` can be a fake in tests. Set-up failure also cleans up pins.
    """
    def __init__(self, config: OutputConfig, gpio_module=None, *, gpio_warnings=False):
        self.config = config
        self.gpio = gpio_module
        self.gpio_warnings = gpio_warnings
        self._pwm = []
        self._initialized = False

    def open(self):
        """Take both LED pins as PWM outputs."""
        if self._initialized:
            raise RuntimeError('PWM already opened')
        if self.gpio is None:
            import RPi.GPIO as GPIO
            self.gpio = GPIO
        gpio = self.gpio
        try:
            apply_gpio_warnings(gpio, self.gpio_warnings)
            gpio.setmode(gpio.BCM)
            for pin in (self.config.power_pin, self.config.connection_pin):
                gpio.setup(pin, gpio.OUT,
                           initial=gpio.LOW if self.config.active_high else gpio.HIGH)
                pwm_channel = gpio.PWM(pin, self.config.pwm_hz)
                pwm_channel.start(0 if self.config.active_high else 100)
                self._pwm.append(pwm_channel)
            self._initialized = True
        except BaseException:
            self.close()
            raise
        return self

    def write(self, power: float, connection: float):
        """Set the duty cycles (0..1) of the power and connection LED."""
        if not self._initialized:
            raise RuntimeError('PWM not opened')
        for pwm_channel, amount in zip(self._pwm, (power, connection), strict=True):
            if not math.isfinite(amount) or not 0 <= amount <= 1:
                raise ValueError('duty outside 0..1')
            pwm_channel.ChangeDutyCycle((amount if self.config.active_high else 1-amount)*100)

    def close(self):
        """LEDs off and release the pins."""
        for pwm_channel in self._pwm:
            try:
                pwm_channel.ChangeDutyCycle(0 if self.config.active_high else 100)
                pwm_channel.stop()
            except Exception:
                pass
        self._pwm.clear()
        if self.gpio is not None:
            for pin in (self.config.power_pin, self.config.connection_pin):
                try:
                    self.gpio.output(pin, self.gpio.LOW if self.config.active_high else self.gpio.HIGH)
                except Exception:
                    pass
            try:
                self.gpio.cleanup((self.config.power_pin, self.config.connection_pin))
            except Exception:
                pass
        self._initialized = False

    def __enter__(self):
        return self.open()

    def __exit__(self, *_):
        self.close()


class LedRenderer:
    """Turns the LedState into duty cycles over time (blinking, breathing)."""
    def __init__(self, config: OutputConfig):
        self.config = config
        self.pattern_config = PatternConfig(brightness=config.brightness, error_hold_ms=config.error_hold_ms)
        self.hold = ErrorHold(self.pattern_config)
        self._last = (None, None)
        self._since = [0.0, 0.0]

    def tick(self, state: LedState, now_ms: float, brightness: float | None = None):
        """Duty cycles for ``now_ms``, scaled by ``brightness``."""
        state = self.hold.update(state, now_ms)
        if brightness is not None and (not math.isfinite(brightness) or not 0<=brightness<=1): raise ValueError('invalid brightness')
        result = []
        for i, led in enumerate((state.power, state.connection)):
            identity = (led.pattern, led.reason)
            if identity != self._last[i]:
                self._since[i] = now_ms
                old = list(self._last)
                old[i] = identity
                self._last = tuple(old)
            if led.reason == 'standby':
                result.append(float(self.config.standby_brightness) if led.pattern == Pattern.STEADY else 0.0)
                continue
            base = intensity(led.pattern, now_ms-self._since[i], self.pattern_config)
            result.append(base if brightness is None or self.config.brightness == 0 else base * brightness / self.config.brightness)
        return tuple(result)


NETWORK_POLL_SECONDS = 5.0
# Until the player answers for the first time, an unreachable player is still
# starting (breathing), not an error; only after this time does the LED blink.
STARTUP_GRACE_SECONDS = 120.0
SYSTEM_POLL_SECONDS = 2.0


def read_shutting_down():
    """True while systemd stops the system (poweroff/reboot), read-only."""
    try:
        result = subprocess.run(['/usr/bin/systemctl', 'is-system-running'],
                                capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.stdout.strip() == 'stopping'


def unavailable_status(started, now, last_good_at):
    """Status to show when the player cannot be read."""
    if last_good_at is None and now - started < STARTUP_GRACE_SECONDS:
        return {'schema_version': 1, 'player': {'mode': 'STARTING'}}, 'waiting_for_player'
    return {'schema_version': 1, 'player': {'mode': 'ERROR'}}, 'status_unavailable'


def read_network() -> Network:
    """Read-only NetworkManager snapshot reduced to the connection-LED state."""
    from sonoscdplayer.ui.menu.network_status import read_network_status
    network = classify_network(read_network_status())
    if network == Network.CONNECTED:
        # The setup hotspot also counts as a connected WLAN device.
        try:
            from sonoscdplayer.network_setup.nm import NetworkManagerCommands
            if NetworkManagerCommands(timeout=2).hotspot_active():
                return Network.HOTSPOT
        except Exception:
            pass
    return network


def main(argv=None):
    """Command line of the LED service (sonoscdplayer-led.service)."""
    parser = argparse.ArgumentParser(description='Read-only LED PWM monitor (configurable BCM12/13 mapping). Dry-run by default.')
    parser.add_argument('--config', default=str(config_paths.player_config()))
    parser.add_argument('--socket', default=config_paths.PLAYER_CONTROL_SOCKET)
    parser.add_argument('--gpio', action='store_true', help='explicitly enable GPIO backend')
    parser.add_argument('--execute', action='store_true', help='required with --gpio for real output')
    parser.add_argument('--seconds', type=float, default=10.0, help='0 for continuous; default 10s')
    parser.add_argument('--ambient-probe', action='store_true', help='read sensor once, no GPIO/Player')
    parser.add_argument('--self-test', action='store_true', help='run pin/pattern checks without service or Sonos')
    parser.add_argument('--verbose', action='store_true', help='print status source and PWM values even with GPIO')
    parser.add_argument('--network', choices=['auto'] + [network.value for network in Network],
                        default='auto',
                        help='connection LED: auto reads the network state from NetworkManager '
                             '(read-only, every %g s); other values simulate it' % NETWORK_POLL_SECONDS)
    args = parser.parse_args(argv)
    if args.execute != args.gpio:
        parser.error('real GPIO output requires BOTH --gpio and --execute')
    if not math.isfinite(args.seconds) or args.seconds < 0:
        parser.error('seconds must be finite and nonnegative')
    config = load_config(args.config)
    if args.ambient_probe:
        try:
            measured = read_lux(config.ambient)
            print(json.dumps({'lux': measured, 'target_brightness': round(lux_to_brightness(measured,config.ambient),4)}))
            return 0
        except (OSError, ValueError, UnicodeError) as exc:
            print(json.dumps({'sensor_error': type(exc).__name__+': '+str(exc), 'fallback_brightness': config.ambient.fallback_brightness}))
            return 1
    renderer = LedRenderer(config)
    smoother = BrightnessSmoother(config.ambient)
    # Poll in a worker, never delay the PWM refresh or status polling on a sensor socket.
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ambient-lux') if config.ambient.enabled and not args.self_test else None
    sensor_future = None
    next_sensor_poll = 0.0
    # The network state comes from nmcli (subprocess, up to 2 s): poll it in its
    # own worker so it never delays PWM or status polling.
    network_executor = (ThreadPoolExecutor(max_workers=1, thread_name_prefix='network')
                        if args.network == 'auto' and not args.self_test else None)
    network_future = None
    next_network_poll = 0.0
    network = Network.UNKNOWN if args.network == 'auto' else Network(args.network)
    system_executor = (ThreadPoolExecutor(max_workers=1, thread_name_prefix='system')
                       if args.gpio and not args.self_test else None)
    system_future = None
    next_system_poll = 0.0
    shutting_down = False
    last_lux = None
    last_lux_at = None
    last_sensor_error = None
    from contextlib import nullcontext
    backend = PwmOutputs(config, gpio_warnings=gpio_warnings_enabled(args.config)) if args.gpio else None
    context = backend if backend is not None else nullcontext()
    started = time.monotonic()
    deadline = started+args.seconds if args.seconds else None
    last_status = None
    last_good_at = None
    last_error = None
    next_poll = 0.0
    last_print = None
    try:
        with context:
            while deadline is None or time.monotonic() < deadline:
                now = time.monotonic()
                if args.self_test:
                    # Each stage drives a unique, known pair of patterns. Neither
                    # status socket nor Sonos is accessed in this diagnostic mode.
                    animation_step = int((now - started) // 4) % 7
                    pairs = (
                        (Pattern.STEADY, Pattern.OFF),
                        (Pattern.OFF, Pattern.STEADY),
                        (Pattern.SLOW_BLINK, Pattern.OFF),
                        (Pattern.OFF, Pattern.DOUBLE_FLASH),
                        (Pattern.OFF, Pattern.TRIPLE_FLASH),
                        (Pattern.BREATHE, Pattern.BREATHE),
                        (Pattern.STEADY, Pattern.STEADY),
                    )
                    power_pattern, connection_pattern = pairs[animation_step]
                    state = LedState(Led(power_pattern, 'self_test'), Led(connection_pattern, 'self_test'))
                    source = 'self_test_stage_' + str(animation_step + 1)
                else:
                    if network_executor is not None:
                        if network_future is not None and network_future.done():
                            try:
                                network = network_future.result()
                            except Exception:
                                network = Network.UNKNOWN
                            network_future = None
                        if network_future is None and now >= next_network_poll:
                            network_future = network_executor.submit(read_network)
                            next_network_poll = now + NETWORK_POLL_SECONDS
                    if system_executor is not None:
                        if system_future is not None and system_future.done():
                            try:
                                shutting_down = bool(system_future.result())
                            except Exception:
                                pass
                            system_future = None
                        if system_future is None and now >= next_system_poll:
                            system_future = system_executor.submit(read_shutting_down)
                            next_system_poll = now + SYSTEM_POLL_SECONDS
                    if now >= next_poll:
                        try:
                            last_status = read_status(args.socket)
                            last_good_at = time.monotonic()
                            last_error = None
                        except (OSError, ValueError, json.JSONDecodeError) as exc:
                            # Single-threaded player_service can block status
                            # requests while waiting for CD spin-up (<=45s).
                            # Do not turn that transient into a false LED fault.
                            busy = isinstance(exc, (BlockingIOError, TimeoutError, socket.timeout))
                            grace = 50.0 if busy else 4.0
                            if last_good_at is None or time.monotonic() - last_good_at >= grace:
                                last_status = None
                            last_error = type(exc).__name__ + ': ' + str(exc)
                        next_poll = now + 0.5
                    if last_status is None:
                        # Make socket failure visible instead of silently masking
                        # caller-selected connection simulations - except while
                        # the player is still starting.
                        fallback, why = unavailable_status(started, now, last_good_at)
                        state = derive_led_state(fallback, network=network,
                                                 shutting_down=shutting_down)
                        source = why + ': ' + str(last_error)
                    else:
                        try:
                            state = derive_led_state(last_status, network=network,
                                                     shutting_down=shutting_down)
                            source = 'player_status'
                        except ValueError as exc:
                            state = derive_led_state({'schema_version': 1, 'player': {'mode': 'ERROR'}},
                                                     network=network, shutting_down=shutting_down)
                            source = 'status_invalid: ' + str(exc)
                if executor is not None:
                    if sensor_future is not None and sensor_future.done():
                        try:
                            last_lux = sensor_future.result()
                            last_lux_at = now
                            last_sensor_error = None
                        except (OSError, ValueError, UnicodeError) as exc:
                            last_sensor_error = type(exc).__name__+': '+str(exc)
                            last_lux = None
                        sensor_future = None
                    if now >= next_sensor_poll and sensor_future is None:
                        sensor_future = executor.submit(read_lux, config.ambient)
                        next_sensor_poll = now + config.ambient.poll_ms/1000
                current_brightness = None
                if executor is not None:
                    valid = last_lux is not None and last_lux_at is not None and (now-last_lux_at)*1000 <= config.ambient.stale_ms
                    target_brightness = lux_to_brightness(last_lux,config.ambient) if valid else config.ambient.fallback_brightness
                    current_brightness = smoother.tick(target_brightness,now*1000)
                duties = renderer.tick(state, now*1000, brightness=current_brightness)
                if backend is not None:
                    backend.write(*duties)
                if backend is None or args.verbose or args.self_test:
                    summary = (source, state.power.pattern.value, state.connection.pattern.value,
                               round(duties[0], 2), round(duties[1], 2))
                    # Avoid flooding on normal PWM ticks, but preserve transitions.
                    if summary != last_print and (args.verbose or args.self_test or backend is None):
                        print(json.dumps({'source': summary[0], 'power_pattern': summary[1],
                                          'connection_pattern': summary[2], 'power_duty': summary[3],
                                          'connection_duty': summary[4],
                                          'lux': last_lux if executor is not None else None,
                                          'ambient_error': last_sensor_error if executor is not None else None}), flush=True)
                        last_print = summary
                time.sleep(config.tick_ms/1000)
    except KeyboardInterrupt:
        pass
    finally:
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if network_executor is not None:
            network_executor.shutdown(wait=False, cancel_futures=True)
        if system_executor is not None:
            system_executor.shutdown(wait=False, cancel_futures=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
