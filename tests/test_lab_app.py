"""The whole light lab through the web app, on a fake camera and mock GPIO.

Runs tests/lab_flow.py in a fresh process for each libcamera exposure API
(old AeEnable, new ExposureTimeMode). Needs flask, gpiozero, numpy, Pillow.
"""
import os, sys, subprocess, unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class LabFlow(unittest.TestCase):
    def run_flow(self, new_ae):
        env = dict(os.environ, SOLASUV_FAKE_NEW_AE="1" if new_ae else "0")
        p = subprocess.run([sys.executable, os.path.join(HERE, "lab_flow.py")], env=env,
                           capture_output=True, text=True, timeout=900)
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-3000:])
        self.assertIn("ALL OK", p.stdout)

    def test_old_libcamera(self):
        self.run_flow(False)

    def test_new_libcamera(self):
        self.run_flow(True)


if __name__ == "__main__":
    unittest.main()
