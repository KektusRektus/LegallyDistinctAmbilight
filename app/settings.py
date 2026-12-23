"""Settings with range checks. Bad or missing values fall back to defaults."""
import json
import logging
import os
from pathlib import Path

import colors

log = logging.getLogger(__name__)
PATH = Path(__file__).resolve().parent.parent / "settings.json"
MODES = ("Screen", "Screen + bass", "Spectrum", "Pulse", "Static colour")
TIMINGS = ("A - short pulses", "B - medium pulses", "C - slow (400 kHz)")
WHEN_BLACK = ("Follow the sound", "Static colour", "Stay dark")

DEFAULTS = {
    "port": "", "auto_connect": False, "close_to_tray": True, "tray_hint": True,
    "order": "GRB",
    "timing": TIMINGS[1],
    "mode": "Screen + bass", "when_black": "Follow the sound", "colour": "#ff9a3c",
    "brightness": 0.6, "saturation": 1.2, "smoothing": 0.08, "depth": 0.12, "skip_bars": True,
    "soft_flashes": True,
    "gain_r": 1.0, "gain_g": 1.0, "gain_b": 1.0, "limit_ma": 1000,
    "sensitivity": 1.0, "bass_hz": 150, "bass_punch": 0.6, "sound_release": 0.25,
    "limit_flashing": True,
}
RANGES = {
    "brightness": (0, 1), "saturation": (0, 2), "smoothing": (0, 0.6), "depth": (0.02, 0.4),
    "gain_r": (0, 1), "gain_g": (0, 1), "gain_b": (0, 1), "limit_ma": (100, 20000),
    "sensitivity": (0.2, 3), "bass_hz": (60, 300), "bass_punch": (0, 1), "sound_release": (0.05, 1),
}
CHOICES = {"corner": colors.CORNERS, "order": colors.ORDERS, "mode": MODES,
           "when_black": WHEN_BLACK, "timing": TIMINGS}
OUTPUTS = ("D2", "D3", "D4", "D5", "D6", "D7")   # one strip each, so 6 monitors
SCREEN = {"on": True, "name": "", "monitor": "",
          "width_cm": 0.0, "height_cm": 0.0,     # 0 = not measured yet
          "leds_per_m": 60, "leds_per_zone": 3,  # 3 = 12 V WS2811, 1 = WS2812B or WS2815
          "counts": {"top": 0, "right": 0, "bottom": 0, "left": 0},
          "corner": "top-left", "clockwise": True, "level": 1.0}
SCREEN_RANGES = {"width_cm": (0, 500), "height_cm": (0, 500), "leds_per_m": (10, 332),
                 "leds_per_zone": (1, 24), "level": (0, 1)}
MAX_PER_SIDE = 200
MAX_ZONES = 400     # all strips together, fixed by the Nano's memory


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def clean_screen(data):
    out = json.loads(json.dumps(SCREEN))
    if not isinstance(data, dict):
        return out
    for key in ("on", "clockwise"):
        if isinstance(data.get(key), bool):
            out[key] = data[key]
    if isinstance(data.get("monitor"), str):
        out["monitor"] = data["monitor"]
    if isinstance(data.get("name"), str):
        out["name"] = data["name"][:24]
    if data.get("corner") in colors.CORNERS:
        out["corner"] = data["corner"]
    for key, (lo, hi) in SCREEN_RANGES.items():
        if _number(data.get(key)):
            out[key] = type(SCREEN[key])(min(max(data[key], lo), hi))
    counts = data.get("counts")
    if isinstance(counts, dict):
        for side in colors.SIDES:
            if _number(counts.get(side)):
                out["counts"][side] = int(min(max(counts[side], 0), MAX_PER_SIDE))
    return out


def clean(data):
    out = json.loads(json.dumps(DEFAULTS))
    if not isinstance(data, dict):
        data = {}
    screens = data.get("screens")
    if not isinstance(screens, dict):
        screens = {}
        if "counts" in data:  # settings from version 1: one strip
            pin = data.get("output") if data.get("output") in OUTPUTS else "D3"
            screens[pin] = {**data, "on": True}
    out["screens"] = {pin: clean_screen(screens[pin]) for pin in OUTPUTS if pin in screens}
    for key, default in DEFAULTS.items():
        value = data.get(key)
        if key in RANGES:
            if _number(value):
                lo, hi = RANGES[key]
                out[key] = type(default)(min(max(value, lo), hi))
        elif key in CHOICES:
            if value in CHOICES[key]:
                out[key] = value
        elif key == "colour":
            if isinstance(value, str) and len(value) == 7 and value[0] == "#":
                try:
                    int(value[1:], 16)
                    out[key] = value
                except ValueError:
                    pass
        elif type(value) is type(default):
            out[key] = value
    return out


def load(path=PATH):
    try:
        return clean(json.loads(Path(path).read_text("utf-8")))
    except FileNotFoundError:
        return clean({})
    except (OSError, ValueError) as err:
        log.warning("settings unreadable (%s), using defaults", err)
        return clean({})


def zones_of(screen):
    """Zones of one strip in wiring order. Empty without a strip, or when it is off."""
    if not screen or not screen["on"]:
        return []
    return colors.layout(screen["counts"], screen["corner"], screen["clockwise"])


def save(data, path=PATH):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    os.replace(tmp, path)  # atomic: a crash never leaves half a file
