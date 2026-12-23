"""Mixes screen and sound into LED colours for all strips, 60 times per second."""
import logging
import threading
import time

import numpy as np

import colors
import settings as cfg
from audio import QUIET

log = logging.getLogger(__name__)
SOFT_RISE = 2.0      # brightness per second with "soften sudden flashes"
JUMP = 0.35          # perceived brightness step within 0.1 s worth recording
BLACK_DELAY = 1.5    # seconds of black before the fallback glow starts


class Strip:
    """What the engine remembers about one strip between frames."""

    def __init__(self):
        self.current = np.zeros((0, 3), np.float32)
        self.recent = []
        self.fallback = False
        self.preview = ([], self.current)


class Engine(threading.Thread):
    FPS = 60

    def __init__(self, settings, captures, audio, link):
        super().__init__(daemon=True, name="engine")
        self.settings, self.captures, self.audio, self.link = settings, captures, audio, link
        self.strips = {pin: Strip() for pin in cfg.OUTPUTS}
        self.test = None        # None, ("zone", pin, i) or ("fill", (r, g, b))
        self.enabled = True
        self.milliamps = 0
        self.zone_count = 0
        self.jumps = 0          # flashes that really came from the app
        self.last_jump = ""
        self._jump_time = 0.0
        self.stop = threading.Event()

    def compose(self, pin, zones, now):
        """Target colours of one strip for this moment, before smoothing."""
        s, capture, strip = self.settings, self.captures[pin], self.strips[pin]
        n = len(zones)
        sound = self.audio.levels if self.audio else QUIET
        mode = s["mode"]
        strip.fallback = False
        if mode == "Static colour":
            return np.tile(colors.hex_to_linear(s["colour"]), (n, 1))
        if mode == "Spectrum":
            return colors.spectrum(zones, sound["bands"])
        if mode == "Pulse":
            return self._pulse(n, sound)
        since = capture.black_since
        if since is not None and now - since > BLACK_DELAY:
            strip.fallback = True
            if s["when_black"] == "Stay dark":
                return np.zeros((n, 3), np.float32)
            if s["when_black"] == "Static colour":
                return np.tile(colors.hex_to_linear(s["colour"]), (n, 1)) * 0.4
            return self._pulse(n, sound)
        latest = capture.colours
        if latest is None or latest[0][:n] != zones:
            return np.zeros((n, 3), np.float32)
        rgb = colors.saturate(latest[1][:n], s["saturation"])
        if mode == "Screen + bass" and not sound["silent"]:
            rgb = rgb * (1 - s["bass_punch"] * (1 - sound["bass"]))
        return rgb

    def _pulse(self, n, sound):
        level = 0.12 + 0.88 * max(sound["bass"], 0.7 * sound["volume"])
        return np.tile(colors.hex_to_linear(self.settings["colour"]) * level, (n, 1))

    def _next(self, pin, zones, test, now, dt):
        """Colours to send to one strip: a test pattern or the smoothed picture."""
        s, strip, n = self.settings, self.strips[pin], len(zones)
        if test:
            rgb = np.zeros((n, 3), np.float32)
            if test[0] == "fill":
                rgb[:] = test[1]
            elif test[1] == pin and n:
                rgb[test[2] % n] = 1
            return rgb
        old = strip.current if len(strip.current) == n else np.zeros((n, 3), np.float32)
        target = self.compose(pin, zones, now) if self.enabled else np.zeros_like(old)
        blend = 1 - np.exp(-dt / s["smoothing"]) if s["smoothing"] > 0.005 else 1.0
        new = old + (target - old) * blend
        if s["soft_flashes"] and s["mode"].startswith("Screen"):
            new = colors.limit_rise(old, new, SOFT_RISE * dt)
        return new

    def step(self, now, dt):
        s, test = self.settings, self.test
        gains = (1, 1, 1) if test else (s["gain_r"], s["gain_g"], s["gain_b"])
        raw, counts, wanted = b"", [], 0
        for pin in cfg.OUTPUTS:
            screen, strip = s["screens"].get(pin), self.strips[pin]
            zones = cfg.zones_of(screen)
            wanted += len(zones)
            zones = zones[:cfg.MAX_ZONES - sum(counts)]     # the Nano has no room for more
            strip.current = self._next(pin, zones, test, now, dt)
            strip.preview = (zones, strip.current)
            level = s["brightness"] * (1 if test or not screen else screen["level"])
            raw += colors.to_bytes(strip.current, level, gains, s["order"])
            counts.append(len(zones))
            self._watch(pin, strip.current * level, zones, now)
        self.zone_count = wanted
        self.milliamps = colors.milliamps(raw, s["limit_ma"])
        self.link.submit(counts, s["limit_ma"], cfg.TIMINGS.index(s["timing"]), raw)

    def _watch(self, pin, sent, zones, now):
        """Records sudden jumps, to tell app flashes from electrical ones."""
        strip = self.strips[pin]
        level = sent.max(axis=1) ** (1 / 2.2) if len(sent) else np.zeros(0)
        if self.test or (strip.recent and len(strip.recent[0]) != len(level)):
            strip.recent = []
            return
        strip.recent = strip.recent[-5:] + [level]
        rise = level - strip.recent[0]
        if len(rise) and rise.max() > JUMP and now - self._jump_time > 0.5:
            self._jump_time = now
            self.jumps += 1
            self.last_jump = time.strftime("%H:%M:%S")
            i = int(rise.argmax())
            log.info("jump on %s: %d zones, worst #%d %s %.2f -> %.2f, bars=%s fallback=%s",
                     pin, int((rise > JUMP).sum()), i + 1, zones[i][0], strip.recent[0][i],
                     level[i], self.captures[pin].bars, strip.fallback)

    def run(self):
        last = time.perf_counter()
        while not self.stop.is_set():
            now = time.perf_counter()
            try:
                self.step(now, min(now - last, 0.1))
            except Exception:
                log.exception("engine step failed")
                self.stop.wait(0.5)
            last = now
            time.sleep(max(0.001, 1 / self.FPS - (time.perf_counter() - now)))
