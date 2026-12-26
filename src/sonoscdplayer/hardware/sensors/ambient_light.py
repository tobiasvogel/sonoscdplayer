"""Optional APDS9306 lux reader and smooth brightness control.

This module never touches I2C, Sonos or GPIO. Sensor access occurs only
on an opt-in, short-timeout Unix socket read. Unknown formats fail closed.
"""
from __future__ import annotations
import re
import math
import socket
from dataclasses import dataclass

@dataclass(frozen=True)
class AmbientConfig:
    """Light sensor socket, lux range and brightness curve for the LEDs."""
    enabled: bool = False
    socket_path: str = '/run/apds9306.sock'
    request: str = ''  # optional documented daemon command, terminated by LF
    timeout_ms: int = 150
    poll_ms: int = 1000
    min_brightness: float = 0.08
    max_brightness: float = 0.85
    fallback_brightness: float = 0.7
    lux_dark: float = 1.0
    lux_bright: float = 300.0
    smoothing_ms: int = 2000
    stale_ms: int = 5000

    def __post_init__(self):
        if type(self.enabled) is not bool: raise ValueError('enabled must be boolean')
        if not isinstance(self.socket_path,str) or not self.socket_path.startswith('/') or '\x00' in self.socket_path: raise ValueError('socket_path must be absolute')
        if not isinstance(self.request,str) or '\n' in self.request or '\r' in self.request or len(self.request)>128 or not self.request.isascii(): raise ValueError('invalid request')
        for field_name,lowest,highest in [('timeout_ms',10,1000),('poll_ms',100,60000),('smoothing_ms',0,60000),('stale_ms',100,120000)]:
            field_value=getattr(self,field_name)
            if type(field_value) is not int or not lowest<=field_value<=highest:
                raise ValueError(field_name+' invalid')
        if self.stale_ms < self.poll_ms: raise ValueError('stale_ms must be >= poll_ms')
        for field_name in ('min_brightness','max_brightness','fallback_brightness'):
            field_value=getattr(self,field_name)
            if type(field_value) not in (float,int) or not math.isfinite(field_value) or not 0<=field_value<=1: raise ValueError(field_name+' must be 0..1')
        if self.min_brightness>self.max_brightness: raise ValueError('min brightness exceeds max')
        for field_name in ('lux_dark','lux_bright'):
            field_value=getattr(self,field_name)
            if type(field_value) not in (float,int) or not math.isfinite(field_value) or field_value<0: raise ValueError(field_name+' invalid')
        if self.lux_bright<=self.lux_dark: raise ValueError('lux_bright must exceed lux_dark')


_DECIMAL_LUX = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
_DAEMON_ERROR = re.compile(r"ERR [a-z0-9-]{1,32}")


class SensorUnavailable(ValueError):
    """The daemon answered, but has no current value (not-ready, stale, i2c)."""


def parse_lux(reply_bytes: bytes) -> float:
    """Parse the APDS9306 daemon's single unitless, nonnegative decimal lux value.

    Whitespace (including a trailing newline) is permitted; JSON, units,
    exponent notation, NaN/Inf, and multi-value replies are rejected.
    """
    if len(reply_bytes) > 2048:
        raise ValueError('sensor reply too long')
    text = reply_bytes.decode('ascii', errors='strict').strip()
    if _DAEMON_ERROR.fullmatch(text):
        # Callers fall back as for any failed read; the reason helps diagnosis.
        raise SensorUnavailable('sensor ' + text[4:])
    if not _DECIMAL_LUX.fullmatch(text):
        raise ValueError('sensor reply must be a single decimal lux number')
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('invalid lux reading')
    return value


def read_lux(config: AmbientConfig) -> float:
    """Current lux value from the sensor daemon; raises SensorUnavailable."""
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(config.timeout_ms/1000)
        sock.connect(config.socket_path)
        if config.request: sock.sendall((config.request+'\n').encode('ascii'))
        chunks=bytearray()
        while len(chunks)<=2048 and b'\n' not in chunks:
            part=sock.recv(min(512,2049-len(chunks)))
            if not part: break
            chunks.extend(part)
    return parse_lux(bytes(chunks).split(b'\n',1)[0])


def lux_to_brightness(lux: float,config: AmbientConfig) -> float:
    """LED brightness (0..1) for a lux value, by the configured curve."""
    if not math.isfinite(lux) or lux<0: raise ValueError('invalid lux')
    # Logarithmic response better matches visual perception; clamp to endpoints.
    position=(math.log1p(lux)-math.log1p(config.lux_dark))/(math.log1p(config.lux_bright)-math.log1p(config.lux_dark))
    position=min(1.0,max(0.0,position))
    return config.min_brightness+(config.max_brightness-config.min_brightness)*position

class BrightnessSmoother:
    """Changes the brightness gradually instead of jumping."""
    def __init__(self,config:AmbientConfig):
        self.config=config
        self.value=float(config.fallback_brightness)
        self.last_ms=None
    def tick(self,target_brightness:float,now_ms:float)->float:
        """Brightness for ``now_ms``, moving towards ``target``."""
        if not 0<=target_brightness<=1 or not math.isfinite(target_brightness) or not math.isfinite(now_ms): raise ValueError('invalid target/time')
        if self.last_ms is not None and now_ms<self.last_ms: raise ValueError('clock moved backwards')
        elapsed_ms=0 if self.last_ms is None else now_ms-self.last_ms
        self.last_ms=now_ms
        alpha = (1.0 if self.config.smoothing_ms == 0
                 else 1 - math.exp(-elapsed_ms / self.config.smoothing_ms))
        self.value+=(target_brightness-self.value)*alpha
        return self.value
