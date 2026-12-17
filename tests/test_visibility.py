"""The visibility score on fake eggs: does it go the right way?

    python3 -m unittest discover -s tests
"""
import os, sys, unittest
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
import visibility as v   # noqa: E402
import synth_egg as s    # noqa: E402

SCENE = s.egg_scene()
GREEN = {"green": 100}


def shot(levels=GREEN, scene=SCENE, over=1.0, under_gain=1.0, **kw):
    e, g = s.auto_expose(scene, levels)
    return s.render(scene, levels, exposure=e * over / under_gain, gain=g * under_gain, **kw)


class Visibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.good = v.score(shot())

    def test_good_picture_sees_most_of_the_egg(self):
        r = self.good
        self.assertTrue(r["egg_found"])
        self.assertGreater(r["visible_pct"], 80)
        self.assertGreater(r["exposed_pct"], 95)
        self.assertLess(r["banding_pct"], v.BANDING_WARN)
        self.assertEqual(r["warnings"], [])

    def test_finds_the_egg_where_it_is(self):
        sc = s.egg_scene(centre=(380, 600), axes=(260, 200))
        r = v.score(shot(scene=sc))
        cx, cy = r["egg_centre"]
        f = v.WORK_WIDTH / s.W
        self.assertAlmostEqual(cx, 600 * f, delta=8)
        self.assertAlmostEqual(cy, 380 * f, delta=8)
        self.assertAlmostEqual(r["egg_axes"][0], 260 * f, delta=10)

    def test_blown_out_scores_lower(self):
        r = v.score(shot(over=3))
        self.assertGreater(r["clipped_pct"], 40)
        self.assertLess(r["visible_pct"], self.good["visible_pct"] - 40)
        self.assertTrue(any("blown" in w for w in r["warnings"]))

    def test_too_dark_scores_lower(self):
        r = v.score(shot(over=1 / 12))
        self.assertLess(r["visible_pct"], self.good["visible_pct"] - 40)

    def test_more_noise_means_less_clarity(self):
        r = v.score(shot(under_gain=8))
        self.assertLess(r["clarity"], self.good["clarity"])

    def test_clear_egg_shows_nothing_but_light_gets_through(self):
        clear = s.egg_scene(veins=False, embryo=False)
        r = v.score(shot(scene=clear))
        self.assertLess(r["visible_pct"], 10)
        self.assertGreater(r["exposed_pct"], 95)

    def test_no_egg(self):
        r = v.score(np.full((864, 1536, 3), 3, np.uint8))
        self.assertFalse(r["egg_found"])
        self.assertEqual(r["visible_pct"], 0)

    def test_stripes_are_caught(self):
        r = v.score(shot(banding=0.05, band_period=48))
        self.assertGreaterEqual(r["banding_pct"], v.BANDING_WARN)
        self.assertTrue(any("Stripes" in w for w in r["warnings"]))

    def test_green_beats_red_for_veins(self):
        # In the fake egg, as in real ones, blood vessels absorb green far more than red.
        red = v.score(shot({"red": 100}))
        self.assertGreater(self.good["visible_pct"], red["visible_pct"])

    def test_same_scene_at_half_resolution_scores_alike(self):
        small = s.egg_scene(h=432, w=768)
        e, g = s.auto_expose(small, GREEN)
        r = v.score(s.render(small, GREEN, e, g))
        self.assertAlmostEqual(r["visible_pct"], self.good["visible_pct"], delta=12)

    def test_repeatable(self):
        a = v.score(shot(seed=5))
        b = v.score(shot(seed=6))
        self.assertAlmostEqual(a["visible_pct"], b["visible_pct"], delta=5)

    def test_two_frame_noise_is_not_fooled_by_jpeg(self):
        # JPEG smooths away fine noise, so a single frame overrates detail in a
        # noisy picture. The difference of two frames measures it properly.
        import io
        from PIL import Image
        def jpeg(a):
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=92)
            b.seek(0)
            return np.asarray(Image.open(b))
        red = {"red": 100}
        raw = v.score(shot(red, seed=1), noise_frame=shot(red, seed=2))
        two = v.score(jpeg(shot(red, seed=1)), noise_frame=jpeg(shot(red, seed=2)))
        one = v.score(jpeg(shot(red, seed=1)))
        self.assertEqual(two["noise_method"], "two frames")
        self.assertAlmostEqual(two["visible_pct"], raw["visible_pct"], delta=15)
        self.assertGreater(one["visible_pct"], two["visible_pct"] + 30)

    def test_map_and_rank(self):
        r = v.score(shot(), keep_cells=True)
        im = v.visibility_map(shot(), r)
        self.assertEqual(im.width, v.WORK_WIDTH)
        ranked = sorted([{"visible_pct": 50, "clarity": 9}, {"visible_pct": 80, "clarity": 3}],
                        key=v.rank_key)
        self.assertEqual(ranked[0]["visible_pct"], 80)


if __name__ == "__main__":
    unittest.main()
