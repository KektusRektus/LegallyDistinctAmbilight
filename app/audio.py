"""Listens to what the PC is playing (WASAPI loopback, no microphone)."""
import logging
import threading
import time

import numpy as np

log = logging.getLogger(__name__)
RATE = 48000
HOP = 800          # 60 updates per second
WINDOW = 2048
BANDS = 16


class Envelope:
    """Fast rise, slow fall. With the limiter on, a level can start rising
    at most 3 times per second, so it can never turn into a strobe."""

    GAP = 0.34
    RISE = 0.08

    def __init__(self, size):
        self.level = np.zeros(size)
        self.onset = np.full(size, -10.0)

    def update(self, target, now, dt, release, limit):
        rising = target > self.level + 0.02
        if limit:
            start = rising & (now - self.onset >= self.GAP)
            self.onset[start] = now
            rising &= now - self.onset < self.RISE
        up = 1 - np.exp(-dt / 0.02)
        down = 1 - np.exp(-dt / max(release, 0.02))
        self.level = np.where(rising, self.level + (target - self.level) * up,
                              self.level + (np.minimum(target, self.level) - self.level) * down)
        return self.level


class Analyser:
    """Audio blocks in, normalised band / bass / volume levels out."""

    def __init__(self):
        self.buf = np.zeros(WINDOW)
        self.window = np.hanning(WINDOW)
        freqs = np.fft.rfftfreq(WINDOW, 1 / RATE)
        self.freqs = freqs
        edges = np.geomspace(40, 12000, BANDS + 1)
        idx = [np.flatnonzero((freqs >= a) & (freqs < b)) for a, b in zip(edges, edges[1:])]
        # Narrow low bands may contain no FFT bin: use the nearest one.
        self.bins = [i if len(i) else np.array([np.argmin(abs(freqs - (a + b) / 2))])
                     for i, a, b in zip(idx, edges, edges[1:])]
        self.peak_bands = self.peak_bass = self.peak_vol = 0.0
        self.env = Envelope(BANDS + 2)
        self.silent_for = 0.0

    @staticmethod
    def _gain(value, peak, dt):
        """Automatic gain: follow the loudest recent level, forget over ~10 s."""
        peak = max(value, peak * float(np.exp(-dt / 10)), 1e-3)
        return peak

    def feed(self, mono, now, dt, bass_hz=150, sensitivity=1.0, release=0.25, limit=True):
        n = min(len(mono), WINDOW)
        self.buf = np.concatenate([self.buf[n:], mono[-n:]]) if n else self.buf
        rms = float(np.sqrt(np.mean(mono ** 2))) if len(mono) else 0.0
        self.silent_for = 0.0 if rms > 1e-4 else self.silent_for + dt
        spec = np.abs(np.fft.rfft(self.buf * self.window)) / (WINDOW / 4)
        bands = np.array([spec[i].max() for i in self.bins])
        # Treble is naturally weaker than bass: tilt it up so it shows.
        bands = bands * np.linspace(1, 4, BANDS)
        bass = float(spec[(self.freqs >= 30) & (self.freqs <= bass_hz)].max())
        self.peak_bands = self._gain(float(bands.max()), self.peak_bands, dt)
        self.peak_bass = self._gain(bass, self.peak_bass, dt)
        self.peak_vol = self._gain(rms, self.peak_vol, dt)
        raw = np.concatenate([bands / self.peak_bands,
                              [bass / self.peak_bass, rms / self.peak_vol]])
        target = np.clip(raw * sensitivity, 0, 1) ** 1.5
        level = self.env.update(target, now, dt, release, limit)
        return {"bands": level[:BANDS].copy(), "bass": float(level[BANDS]),
                "volume": float(level[BANDS + 1]), "silent": self.silent_for > 1.0}


QUIET = {"bands": np.zeros(BANDS), "bass": 0.0, "volume": 0.0, "silent": True}


class AudioThread(threading.Thread):
    def __init__(self, settings):
        super().__init__(daemon=True, name="audio")
        self.settings = settings
        self.levels = QUIET
        self.status = "starting"
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            try:
                self._listen()
            except Exception as err:  # device unplugged, driver restart, ...
                self.levels = QUIET
                self.status = f"no sound: {err}"
                log.warning("audio: %s", err)
                self.stop.wait(3)

    def _listen(self):
        import soundcard as sc
        import warnings
        warnings.filterwarnings("ignore", message="data discontinuity")
        speaker = sc.default_speaker()
        mic = sc.get_microphone(speaker.id, include_loopback=True)
        analyser = Analyser()
        with mic.recorder(samplerate=RATE, blocksize=HOP) as rec:
            self.status = f"listening to {speaker.name}"
            last = checked = time.perf_counter()
            while not self.stop.is_set():
                block = rec.record(numframes=HOP)
                now = time.perf_counter()
                s = self.settings
                self.levels = analyser.feed(
                    block.mean(axis=1), now, min(now - last, 0.1), s["bass_hz"],
                    s["sensitivity"], s["sound_release"], s["limit_flashing"])
                last = now
                if now - checked > 3:  # follow the default output device
                    checked = now
                    if sc.default_speaker().id != speaker.id:
                        return
