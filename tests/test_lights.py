"""Light levels, PWM and sweep plans (gpiozero mock pins, no Pi needed)."""
import os, sys, unittest

os.environ.setdefault("GPIOZERO_PIN_FACTORY", "mock")
os.environ.setdefault("GPIOZERO_MOCK_PIN_CLASS", "mockpwmpin")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lights as L   # noqa: E402


class Plans(unittest.TestCase):
    def test_mix_adds_to_100(self):
        p = L.sweep_plan("mix", 10)
        self.assertEqual(len(p), 11)
        self.assertTrue(all(sum(x.values()) == 100 for x in p))
        self.assertIn({"green": 90, "red": 10}, p)
        self.assertEqual(p[0], {"green": 100, "red": 0})

    def test_grid_and_solo(self):
        self.assertEqual(len(L.sweep_plan("grid", 25)), 5 * 5 - 1)
        solo = L.sweep_plan("solo", 20)
        self.assertEqual(len(solo), 10)
        self.assertTrue(all(min(x.values()) == 0 for x in solo))

    def test_odd_step_still_ends_at_100(self):
        vals = {x["green"] for x in L.sweep_plan("solo", 30)}
        self.assertIn(100, vals)

    def test_three_lights(self):
        keys = ("green", "red", "white")
        p = L.sweep_plan("mix", 50, keys)
        self.assertEqual(len(p), 6)

    def test_clean_levels(self):
        self.assertEqual(L.clean_levels('{"red": 150, "green": "9.6", "x": 3}'), {"green": 10, "red": 100})
        self.assertEqual(L.clean_levels("junk"), {"green": 0, "red": 0})
        self.assertEqual(L.describe({"green": 90, "red": 10}), "90% green + 10% red")
        self.assertEqual(L.describe({"green": 100, "red": 0}), "green only")

    def test_exposure_rounded_to_whole_pulses(self):
        e, g = L.pwm_safe_exposure(12345, 2.0)
        self.assertEqual(e % L.PWM_PERIOD_US, 0)
        self.assertAlmostEqual(e * g, 12345 * 2.0, delta=1)
        e, g = L.pwm_safe_exposure(300, 1.0)
        self.assertEqual((e, g), (L.PWM_PERIOD_US, 1.0))


class Pins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bank = L.Lights()

    @classmethod
    def tearDownClass(cls):
        cls.bank.close()

    def tearDown(self):
        self.bank.off()

    def test_full_and_off_are_plain_switching(self):
        self.bank.set({"green": 100, "red": 0})
        g, r = self.bank["green"].dev.pin, self.bank["red"].dev.pin
        self.assertIsNone(g.frequency)
        self.assertEqual(g.state, 1)
        self.assertEqual(r.state, 0)

    def test_dimmed_is_pwm_at_the_right_duty(self):
        self.bank.set({"green": 29, "red": 71})
        for key, want in (("green", 29), ("red", 71)):
            pin = self.bank[key].dev.pin
            self.assertEqual(pin.frequency, L.PWM_HZ)
            self.assertEqual(int(pin.state * 100), want)   # what lgpio does with it
        self.assertEqual(self.bank.levels(), {"green": 29, "red": 71})

    def test_back_to_full_drops_pwm(self):
        self.bank.set({"green": 40})
        self.bank["green"].on()
        self.assertIsNone(self.bank["green"].dev.pin.frequency)
        self.assertEqual(self.bank["green"].value, 1.0)


if __name__ == "__main__":
    unittest.main()
