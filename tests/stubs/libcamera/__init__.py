"""Fake libcamera: just the enums app.py names."""
class _Enum:
    def __getattr__(self, name):
        return name


class controls:
    AfModeEnum = _Enum()
    AfMeteringEnum = _Enum()
    AfRangeEnum = _Enum()
