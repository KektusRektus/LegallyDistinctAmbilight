"""Run with:  .venv\\Scripts\\python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import audio
import capture
import colors
import engine
import protocol
import settings


class Layout(unittest.TestCase):
    counts = {"top": 2, "right": 1, "bottom": 2, "left": 1}

    def test_directions(self):
        def path(corner, clockwise):
            return [(s, a) for s, a, _b in colors.layout(self.counts, corner, clockwise)]
        self.assertEqual(path("top-left", True), [("top", 0), ("top", .5), ("right", 0),
                                                  ("bottom", .5), ("bottom", 0), ("left", 0)])
        self.assertEqual(path("bottom-right", False), [("right", 0), ("top", .5), ("top", 0),
                                                       ("left", 0), ("bottom", 0), ("bottom", .5)])
        for corner in colors.CORNERS:  # same strip walked from the other end
            self.assertEqual(path(corner, True), path(corner, False)[::-1])


class Size(unittest.TestCase):
    def test_from_diagonal(self):
        self.assertEqual(colors.panel_size(27, 16 / 9), (59.8, 33.6))
        w, h = colors.panel_size(34, 3440 / 1440)
        self.assertAlmostEqual((w * w + h * h) ** .5 / 2.54, 34, places=1)

    def test_zones_that_fit(self):
        self.assertEqual(colors.zones_that_fit(59.8, 60, 3), 11)    # 5 cm each
        self.assertEqual(colors.zones_that_fit(100, 60, 1), 60)
        self.assertEqual(colors.zones_that_fit(0, 60, 3), 0)

    def test_reported_size_is_checked(self):
        rect = {"width": 3440, "height": 1440}
        self.assertEqual(capture.checked_size(79.7, 33.4, rect), (79.7, 33.4))
        self.assertIsNone(capture.checked_size(0, 0, rect))
        self.assertIsNone(capture.checked_size(16, 9, rect))


class Sampling(unittest.TestCase):
    def test_edges_and_channel_order(self):
        img = np.zeros((1440, 3440, 4), np.uint8)
        img[:300, :1720] = (0, 0, 255, 255)   # BGRA red, top left
        img[:300, 1720:] = (255, 0, 0, 255)   # blue, top right
        img[-300:] = (0, 255, 0, 255)         # green, bottom
        zones = [("top", 0, .5), ("top", .5, 1), ("bottom", 0, 1), ("left", .4, .6)]
        out = colors.sample(colors.shrink(img), zones, 0.12)
        np.testing.assert_allclose(out, [[1, 0, 0], [0, 0, 1], [0, 1, 0], [0, 0, 0]], atol=.02)

    def test_byte_order(self):
        rgb = np.array([[1, .5, 0]], np.float32)
        self.assertEqual(colors.to_bytes(rgb, 1, (1, 1, 1), "GRB"), bytes([128, 255, 0]))

    def test_black_bars(self):
        img = np.zeros((240, 573, 3), np.uint8)
        img[:, 73:500] = 200
        bars = colors.BlackBars(patience=5, release=3)
        for _ in range(8):
            cut = bars.crop(img)
        self.assertEqual(cut.shape[1], 427)
        for _ in range(4):
            cut = bars.crop(np.full_like(img, 90))
        self.assertEqual(cut.shape, img.shape)

    def test_dark_scene_is_not_bars(self):
        """Regression: bright centre in a dark scene made the LEDs flash."""
        img = np.full((240, 573, 3), 4, np.uint8)
        img[80:160, 180:400] = 230
        bars = colors.BlackBars()
        for _ in range(300):
            self.assertEqual(bars.crop(img).shape, img.shape)

    def test_subtitle_does_not_reset_bars(self):
        img = np.zeros((240, 427, 3), np.uint8)
        img[30:210] = 120
        bars = colors.BlackBars(patience=5)
        for _ in range(8):
            bars.crop(img)
        self.assertEqual(bars.bars, [30, 0])
        img[220:226, 150:280] = 255
        for _ in range(100):
            bars.crop(img)
        self.assertEqual(bars.bars, [30, 0])

    def test_rise_limit_keeps_hue(self):
        old = np.zeros((2, 3), np.float32)
        new = np.array([[1, .5, 0], [0, 0, 0]], np.float32)
        np.testing.assert_allclose(colors.limit_rise(old, new, .1), [[.1, .05, 0], [0, 0, 0]], atol=1e-6)

    def test_black_detection(self):
        img = np.zeros((240, 427, 3), np.uint8)
        self.assertTrue(colors.is_black(img))
        img[100:140] = 90
        self.assertFalse(colors.is_black(img))


class Sound(unittest.TestCase):
    def run_tone(self, hz, seconds=1.0, **kw):
        a, t, out = audio.Analyser(), 0.0, None
        for i in range(int(seconds * 60)):
            n = np.arange(audio.HOP) + i * audio.HOP
            out = a.feed(.3 * np.sin(2 * np.pi * hz * n / audio.RATE), t, 1 / 60, **kw)
            t += 1 / 60
        return out

    def test_bass_versus_treble(self):
        low, high = self.run_tone(60), self.run_tone(6000)
        self.assertLess(int(np.argmax(low["bands"])), 4)
        self.assertGreater(int(np.argmax(high["bands"])), 11)

    def test_silence(self):
        out = self.run_tone(0, 2)
        self.assertTrue(out["silent"])
        self.assertEqual(out["bass"], 0)

    def test_flash_limit(self):
        def rises(limit):
            env, count, up, t = audio.Envelope(1), 0, False, 0.0
            for i in range(600):  # 10 s of a 10 Hz strobe
                before = env.level[0]
                env.update(np.array([1.0 if i % 6 < 3 else 0.0]), t, 1 / 60, .05, limit)
                now_up = env.level[0] > before
                count += now_up and not up
                up, t = now_up, t + 1 / 60
            return count
        self.assertLessEqual(rises(True), 31)
        self.assertGreater(rises(False), 90)


class Safety(unittest.TestCase):
    def test_bad_settings(self):
        s = settings.clean({"brightness": 99, "mode": "x", "colour": "#zzzzzz",
                            "limit_ma": float("nan"), "skip_bars": 1,
                            "screens": {"D3": {"on": True, "counts": {"top": -4, "left": 1e9}, "leds_per_zone": 0},
                                        "D4": 7, "D99": {}}})
        self.assertEqual((s["brightness"], s["mode"], s["colour"], s["limit_ma"], s["skip_bars"]),
                         (1, settings.DEFAULTS["mode"], "#ff9a3c", 1000, True))
        self.assertEqual(s["screens"]["D3"]["counts"], {"top": 0, "right": 0, "bottom": 0, "left": 200})
        self.assertEqual(s["screens"]["D3"]["leds_per_zone"], 1)
        self.assertEqual(s["screens"]["D4"], settings.SCREEN)
        self.assertEqual(list(s["screens"]), ["D3", "D4"])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text("{broken")
            self.assertEqual(settings.load(p), settings.clean({}))
            settings.save(s, p)
            self.assertEqual(settings.load(p), s)

    def test_version_1_settings_move_over(self):
        s = settings.clean({"monitor": "", "output": "D3", "corner": "top-right", "clockwise": True,
                            "counts": {"top": 0, "right": 3, "bottom": 7, "left": 3}, "limit_ma": 567})
        self.assertEqual(s["limit_ma"], 567)
        self.assertTrue(s["screens"]["D3"]["on"])
        self.assertEqual(len(settings.zones_of(s["screens"]["D3"])), 13)
        self.assertEqual(list(s["screens"]), ["D3"])

    def test_version_2_settings_move_over(self):
        old = {"on": True, "monitor": "X", "corner": "top-right", "clockwise": True, "level": 0.5,
               "counts": {"top": 0, "right": 3, "bottom": 7, "left": 3}}
        s = settings.clean({"screens": {"D3": old, "D5": {**old, "on": False}}})
        self.assertEqual({k: s["screens"]["D3"][k] for k in old}, old)
        self.assertFalse(s["screens"]["D5"]["on"])

    def test_zone_limit_and_order(self):
        sent = {}

        class Link:
            def submit(self, counts, limit, timing, raw):
                sent.update(counts=counts, raw=raw)

        def screen(n):
            return {"on": True, "counts": {side: n for side in colors.SIDES}}
        s = settings.clean({"brightness": 1, "order": "RGB",
                            "screens": {"D3": screen(2), "D4": screen(75), "D7": screen(50)}})
        e = engine.Engine(s, {}, None, Link())
        e.test = ("zone", "D4", 0)
        e.step(0, .016)
        self.assertEqual(sent["counts"], [0, 8, 300, 0, 0, 92])
        self.assertEqual(len(sent["raw"]), 1200)
        self.assertEqual([i for i, b in enumerate(sent["raw"]) if b], [24, 25, 26])

    def test_packet(self):
        self.assertEqual(protocol.packet(b"H"), b"LDH\0\0" + protocol.packet(b"H")[-2:])


if __name__ == "__main__":
    unittest.main()
