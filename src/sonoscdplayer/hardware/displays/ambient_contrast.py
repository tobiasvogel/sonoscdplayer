"""Optional APDS9306-controlled SSD1327 contrast.

Own, independent lux curve; no Sonos or LED control. The sensor is accessed
only through the existing read-only Unix socket protocol.
"""
from __future__ import annotations
from dataclasses import dataclass
import math
from sonoscdplayer.hardware.sensors.ambient_light import AmbientConfig, read_lux

CURVE = ((0.0,20),(1.0,32),(5.0,64),(18.0,128),
         (50.0,176),(100.0,208),(200.0,224))


def contrast_for_lux(lux: float) -> int:
    """Piecewise interpolation in log(1+lux); exact at measured calibration points."""
    if not math.isfinite(lux) or lux < 0:
        raise ValueError('lux must be finite and nonnegative')
    if lux <= CURVE[0][0]: return CURVE[0][1]
    # Consecutive pairs of calibration points: the second list is one shorter
    # on purpose, so zip() must not be strict here.
    for (low, low_contrast), (high, high_contrast) in zip(CURVE,CURVE[1:]):
        if lux <= high:
            fraction=(math.log1p(lux)-math.log1p(low))/(math.log1p(high)-math.log1p(low))
            return round(low_contrast+(high_contrast-low_contrast)*fraction)
    return CURVE[-1][1]


@dataclass(frozen=True)
class OLEDAmbientConfig:
    """Light sensor socket, timing and fallback contrast for the OLED."""
    socket_path: str = '/run/apds9306.sock'
    timeout_ms: int = 150
    poll_ms: int = 1000
    stale_ms: int = 5000
    smoothing_ms: int = 2000
    fallback_contrast: int = 128

    def __post_init__(self):
        # Reuse input validation and socket protocol from the existing sensor module.
        AmbientConfig(socket_path=self.socket_path,timeout_ms=self.timeout_ms,
                      poll_ms=self.poll_ms,stale_ms=self.stale_ms,
                      smoothing_ms=self.smoothing_ms)
        if type(self.fallback_contrast) is not int or not 0 <= self.fallback_contrast <= 255:
            raise ValueError('fallback contrast must be 0..255')


class OLEDContrastControl:
    """On transient failures retain the last lux target; after stale_ms use fallback.

    clock argument is monotonic milliseconds, supplied by the caller. Never blocks
    more than sensor timeout for a poll; errors only affect OLED contrast.
    """
    def __init__(self, config: OLEDAmbientConfig, read_light_sensor=None):
        self.config=config
        self.read_light_sensor=read_light_sensor or self._read
        self.value=float(config.fallback_contrast)
        self.target_contrast=float(config.fallback_contrast)
        self.last_update_ms=None
        self.last_poll_ms=None
        self.last_good_ms=None

    def _read(self):
        config=self.config
        return read_lux(AmbientConfig(socket_path=config.socket_path,timeout_ms=config.timeout_ms,
                                     poll_ms=config.poll_ms,stale_ms=config.stale_ms,
                                     smoothing_ms=config.smoothing_ms))

    def tick(self, now_ms: float) -> int:
        """The contrast to use now (0..255), from the latest lux reading."""
        if not math.isfinite(now_ms): raise ValueError('invalid clock')
        if self.last_update_ms is not None and now_ms < self.last_update_ms:
            raise ValueError('clock moved backwards')
        if self.last_poll_ms is None or now_ms-self.last_poll_ms>=self.config.poll_ms:
            self.last_poll_ms=now_ms
            try:
                self.target_contrast=float(contrast_for_lux(self.read_light_sensor()))
                self.last_good_ms=now_ms
            except (OSError,ValueError,TypeError,OverflowError):
                pass
        if self.last_good_ms is None or now_ms-self.last_good_ms >= self.config.stale_ms:
            self.target_contrast=float(self.config.fallback_contrast)
        elapsed=0 if self.last_update_ms is None else now_ms-self.last_update_ms
        self.last_update_ms=now_ms
        alpha=1.0 if self.config.smoothing_ms==0 else -math.expm1(-elapsed/self.config.smoothing_ms)
        self.value += alpha*(self.target_contrast-self.value)
        return max(0,min(255,round(self.value)))
