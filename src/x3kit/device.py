"""Screen profiles for Xteink readers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DeviceProfile:
    name: str
    width: int   # portrait width in pixels
    height: int  # portrait height in pixels

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)


X3 = DeviceProfile("X3", 528, 792)
X4 = DeviceProfile("X4", 480, 800)

DEVICES = {"x3": X3, "x4": X4}

# CrossPoint looks for sleep images here (relative to the SD card root).
SLEEP_DIR = ".sleep"           # any number of .bmp files, one picked at random
SLEEP_DIR_FALLBACK = "sleep"   # also accepted by CrossPoint
SLEEP_SINGLE = "sleep.bmp"     # single image; takes priority over the folders


def get_device(name: str) -> DeviceProfile:
    try:
        return DEVICES[name.lower()]
    except KeyError:
        raise ValueError(f"unknown device {name!r}; choose from {', '.join(DEVICES)}") from None
