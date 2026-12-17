"""Fake picamera2 for tests off the Pi: renders a synthetic egg (tests/synth_egg.py)
lit by whatever the app's lights are set to, and honours exposure / white
balance controls, including the stripes PWM-dimmed light makes when the
exposure isn't a whole number of pulses.

Set Picamera2.levels_hook to a function returning {light: 0-100}.
SOLASUV_FAKE_NEW_AE=1 pretends to be libcamera 0.5+ (ExposureTimeMode)."""
import os, sys, threading
import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import synth_egg  # noqa: E402

PWM_PERIOD_US = 1000
UNIT_US = 10000          # synth exposure 1.0 == 10 ms
H, W = 432, 768


class _Request:
    def __init__(self, img, meta):
        self.img, self.meta = img, meta

    def save(self, name, path):
        Image.fromarray(self.img).save(path, quality=92)

    def get_metadata(self):
        return dict(self.meta)

    def release(self):
        pass


class Picamera2:
    levels_hook = staticmethod(lambda: {})
    scene = None
    log = []

    def __init__(self):
        self.new_ae = os.environ.get("SOLASUV_FAKE_NEW_AE") == "1"
        self.camera_controls = {"LensPosition": (0.0, 32.0, 1.0), "AfMode": (0, 2, 0),
                                "ExposureTime": (100, 1000000, 10000),
                                "AnalogueGain": (1.0, 16.0, 1.0), "AwbEnable": (False, True, True)}
        if self.new_ae:
            self.camera_controls.update(ExposureTimeMode=(0, 1, 0), AnalogueGainMode=(0, 1, 0))
        else:
            self.camera_controls["AeEnable"] = (False, True, True)
        self.camera_properties = {"ScalerCropMaximum": (0, 0, 4608, 2592)}
        self.ctrl = {"auto_exp": True, "awb": True, "exp": None, "gain": None}
        self.lock = threading.Lock()
        if Picamera2.scene is None:
            Picamera2.scene = synth_egg.egg_scene(h=H, w=W)
        self.seed = 0

    def create_video_configuration(self, **kw):
        return kw

    def configure(self, cfg):
        pass

    def start_recording(self, encoder, output):
        pass

    def autofocus_cycle(self):
        return True

    def set_controls(self, c):
        with self.lock:
            Picamera2.log.append(dict(c))
            if self.new_ae:
                if "ExposureTimeMode" in c:
                    self.ctrl["auto_exp"] = c["ExposureTimeMode"] == 0
            elif "AeEnable" in c:
                self.ctrl["auto_exp"] = bool(c["AeEnable"])
                if c.get("ExposureTime") == 0:
                    self.ctrl["exp"] = None
            if "ExposureTime" in c and c["ExposureTime"]:
                self.ctrl["exp"] = int(c["ExposureTime"])
                if not self.new_ae:          # old rpi IPA: a fixed shutter disables AE for it
                    self.ctrl["auto_exp"] = False
            if "AnalogueGain" in c and c["AnalogueGain"]:
                self.ctrl["gain"] = float(c["AnalogueGain"])
            if "AwbEnable" in c:
                self.ctrl["awb"] = bool(c["AwbEnable"])

    def _settings(self, levels):
        if self.ctrl["auto_exp"]:
            e, g = synth_egg.auto_expose(Picamera2.scene, levels) if any(levels.values()) else (4.0, 16.0)
            return int(e * UNIT_US), g
        return self.ctrl["exp"] or 10000, self.ctrl["gain"] or 1.0

    def capture_metadata(self):
        exp, gain = self._settings(self.levels_hook())
        return {"ExposureTime": exp, "AnalogueGain": gain, "Lux": 1.0}

    def capture_request(self):
        levels = self.levels_hook()
        exp, gain = self._settings(levels)
        # Partly-on lights pulse; an exposure that isn't whole pulses catches an
        # uneven number of them per row -> stripes.
        frac = (exp % PWM_PERIOD_US) / PWM_PERIOD_US
        pwm = any(0 < v < 100 for v in levels.values())
        band = 0.3 * min(frac, 1 - frac) * PWM_PERIOD_US / max(exp, 1) if pwm else 0.0
        self.seed += 1
        img = synth_egg.render(Picamera2.scene, levels, exposure=exp / UNIT_US, gain=gain,
                               seed=self.seed, banding=band, band_period=24)
        return _Request(img, {"ExposureTime": exp, "AnalogueGain": gain})
