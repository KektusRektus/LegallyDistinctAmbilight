"""Pure colour maths: screen edges -> zone colours, effects, LED order.

Colours are linear light (0..1) everywhere except the captured image itself.
WS2811 PWM is linear too, so no extra gamma step is needed on the way out.
"""
import cv2
import numpy as np

SIDES = ("top", "right", "bottom", "left")
CORNERS = ("top-left", "top-right", "bottom-right", "bottom-left")
ORDERS = ("RGB", "RBG", "GRB", "GBR", "BRG", "BGR")
MA_PER_COLOUR = 20

_LINEAR = ((np.arange(256) / 255.0) ** 2.2).astype(np.float32)


def brightest(small):
    """Largest of the three channels for every pixel."""
    b, g, r = cv2.split(small)
    return cv2.max(cv2.max(b, g), r)


def panel_size(diagonal_inch, aspect):
    """Width and height in cm of a flat screen, aspect = width / height."""
    height = diagonal_inch * 2.54 / (1 + aspect ** 2) ** 0.5
    return round(height * aspect, 1), round(height, 1)


def zones_that_fit(length_cm, leds_per_m, leds_per_zone):
    """Whole zones that fit along one side of a screen."""
    return int(length_cm / 100 * leds_per_m / leds_per_zone + 1e-6)


def layout(counts, corner, clockwise):
    """Zones in wiring order as (side, start, end), seen from the front.

    start/end are 0..1 along the side: left to right, or top to bottom.
    """
    first = CORNERS.index(corner)
    if clockwise:
        sides = [SIDES[(first + i) % 4] for i in range(4)]
    else:
        sides = [SIDES[(first - 1 - i) % 4] for i in range(4)]
    zones = []
    for side in sides:
        n = int(counts[side])
        spans = [(side, i / n, (i + 1) / n) for i in range(n)]
        forward = clockwise == (side in ("top", "right"))
        zones += spans if forward else spans[::-1]
    return zones


def shrink(frame):
    """Cheap subsample to about 240 rows. BGRA/BGR uint8 in, view out."""
    step = max(1, min(frame.shape[0], frame.shape[1]) // 240)
    return frame[step // 2::step, step // 2::step, :3]


def is_black(small):
    """True when practically nothing is lit (what protected video looks like)."""
    return np.count_nonzero(brightest(small) > 1) < 0.01 * small.shape[0] * small.shape[1]


class BlackBars:
    """Ignores symmetric cinema bars.

    A dark scene also has dark edges, so darkness alone proves nothing: a bar
    must be truly black, end in a sharp line lit along most of its length, and
    stay the same for a while before anything changes.
    """

    def __init__(self, patience=90, release=20):
        self.patience = patience    # frames before bars are accepted
        self.release = release      # frames before they are dropped again
        self.bars = [0, 0]
        self.pending = [0, 0]
        self.count = [0, 0]
        self.shape = None

    def _find(self, bright, axis):
        """Bar size in lines, 0 if there is none, None if it is too dark to tell."""
        size = bright.shape[axis]
        lines = bright.mean(axis=1 - axis)
        inside = np.flatnonzero(lines > 0.01)
        if not len(inside):
            return None
        first, last = int(inside[0]), int(size - 1 - inside[-1])
        if first < 2 and last < 2:
            return 0
        if lines[inside[0]:inside[0] + 3].max() < 0.6 or lines[inside[-1] - 2:inside[-1] + 1].max() < 0.6:
            return None     # soft or partial edge: a dark scene, not a bar
        if abs(first - last) > 2 or min(first, last) > 0.3 * size:
            return 0
        return min(first, last)

    @property
    def settling(self):
        return any(self.count)

    def crop(self, small):
        if small.shape != self.shape:
            self.__init__(self.patience, self.release)
            self.shape = small.shape
        bright = brightest(small) > 12
        # Measure each axis only inside the other axis' accepted bars.
        y, x = self.bars
        h, w = bright.shape
        for axis, area in ((0, bright[:, x:w - x]), (1, bright[y:h - y])):
            bar = self._find(area, axis)
            if bar is None or abs(bar - self.bars[axis]) <= 1:
                self.count[axis] = 0
                continue
            if abs(bar - self.pending[axis]) > 1:
                self.pending[axis] = bar
                self.count[axis] = 0
            self.count[axis] += 1
            if self.count[axis] >= (self.patience if bar > self.bars[axis] else self.release):
                self.bars[axis] = self.pending[axis]
                self.count[axis] = 0
        return self._cut(small)

    def _cut(self, small):
        y, x = self.bars
        return small[y:small.shape[0] - y, x:small.shape[1] - x]


def sample(small, zones, depth):
    """Average colour of each zone's patch of screen edge -> (N, 3) RGB."""
    h, w = small.shape[:2]
    d = max(1, int(round(depth * min(h, w))))
    edges = {"top": lambda: small[:d], "bottom": lambda: small[h - d:],
             "left": lambda: small[:, :d], "right": lambda: small[:, w - d:]}
    sums = {}   # side -> running sum along the edge, so each zone is one subtraction
    out = np.zeros((len(zones), 3), np.float32)
    for i, (side, a, b) in enumerate(zones):
        if side not in sums:
            linear = cv2.LUT(cv2.merge(cv2.split(edges[side]())), _LINEAR)
            profile = linear.mean(axis=0 if side in ("top", "bottom") else 1, dtype=np.float64)
            sums[side] = np.vstack([np.zeros((1, 3)), np.cumsum(profile, axis=0)])
        run = sums[side]
        size = len(run) - 1
        lo = min(int(a * size), size - 1)
        hi = max(lo + 1, int(round(b * size)))
        out[i] = ((run[hi] - run[lo]) / (hi - lo))[::-1]
    return out


def limit_rise(old, new, step):
    """Zones may brighten by at most `step` per frame. Keeps their hue."""
    before = old.max(axis=1, keepdims=True)
    after = new.max(axis=1, keepdims=True)
    allowed = np.minimum(after, before + step)
    return new * np.where(after > 0, allowed / np.maximum(after, 1e-6), 1).astype(np.float32)


def saturate(rgb, amount):
    grey = (rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32))[:, None]
    return np.clip(grey + (rgb - grey) * amount, 0, 1)


def zone_x(zones):
    """Horizontal position of each zone, 0 = left edge, 1 = right edge."""
    fixed = {"left": 0.0, "right": 1.0}
    return np.array([fixed.get(s, (a + b) / 2) for s, a, b in zones], np.float32)


def hue(h):
    """Fully saturated colour wheel, h in 0..1."""
    h = np.asarray(h, np.float32)[..., None]
    return np.clip(np.abs((h + np.array([0, 2 / 3, 1 / 3])) % 1 * 6 - 3) - 1, 0, 1).astype(np.float32)


def spectrum(zones, bands):
    x = zone_x(zones)
    level = np.interp(x, np.linspace(0, 1, len(bands)), bands)
    return hue(x * 0.75) * level[:, None].astype(np.float32)


def hex_to_linear(text):
    return _LINEAR[[int(text[i:i + 2], 16) for i in (1, 3, 5)]]


def to_bytes(rgb, brightness, gains, order):
    """Final bytes in the strip's own colour order."""
    scaled = np.clip(rgb * np.asarray(gains, np.float32) * brightness, 0, 1)
    raw = np.rint(scaled * 255).astype(np.uint8)
    return raw[:, ["RGB".index(c) for c in order]].tobytes()


def milliamps(raw, limit):
    return min(limit, sum(raw) * MA_PER_COLOUR // 255)
