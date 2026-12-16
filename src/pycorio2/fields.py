"""Named settings observed on C2-6104A firmware 570."""
from dataclasses import dataclass
from enum import IntEnum
from types import MappingProxyType

from .protocol import Address


class SourceAspect(IntEnum):
    FILL = 0
    ASPECT = 1
    H_FIT = 2
    V_FIT = 3
    ONE_TO_ONE = 4


@dataclass(frozen=True)
class Field:
    function: int
    signed: bool = False
    source_addressed: bool = False

    def address(self, source: int | None = None) -> Address:
        if self.source_addressed:
            if source is None:
                raise ValueError("source address required")
            return Address(self.function, channel=source)
        return Address(self.function)


FIELDS = MappingProxyType({
    "firmware": Field(0x0D2),
    "product_id": Field(0x0C4),
    "board_id": Field(0x0C2),
    "power_cycles": Field(0x0D6),
    "hours_in_use": Field(0x0D7),
    "board_temperature": Field(0x0CD),
    "air_temperature": Field(0x148),
    "fan_speed": Field(0x0CE),
    "resolution_count": Field(0x0D8),
    "firmware_updates": Field(0x0DD),
    "output_resolution_id": Field(0x083),
    "output_type": Field(0x0E2),
    "output_enabled": Field(0x170),
    "window_source": Field(0x082),
    "input_resolution_id": Field(0x0F8),
    "window_enabled": Field(0x12B),
    "aspect_mode": Field(0x102),
    "aspect_change": Field(0x190),
    "horizontal_shift": Field(0x0AD, signed=True),
    "vertical_shift": Field(0x0AE, signed=True),
    "shrink_enable": Field(0x18E),
    "horizontal_shrink": Field(0x104),
    "vertical_shrink": Field(0x106),
    "horizontal_zoom": Field(0x103),
    "vertical_zoom": Field(0x105),
    "smoothing": Field(0x0A1),
    "freeze": Field(0x09C),
    "hdcp_required": Field(0x233),
    "hdcp_status": Field(0x234),
    "source_aspect": Field(0x240, source_addressed=True),
    "preset_selector": Field(0x225),
})

IDENTITY_FIELDS = ("product_id", "board_id", "firmware")
CONTEXT_FIELDS = ("window_source", "input_resolution_id", "output_resolution_id",
                  "output_type", "output_enabled", "window_enabled", "aspect_mode")
GEOMETRY_FIELDS = ("aspect_change", "horizontal_shift", "vertical_shift",
                   "shrink_enable", "horizontal_shrink", "vertical_shrink",
                   "horizontal_zoom", "vertical_zoom", "smoothing", "source_aspect")

# Documented C2-6104A values. Only horizontal shift was hardware-validated
# before 0.2. Experimental controls require an additional opt-in.
GEOMETRY_WRITE_RANGES = MappingProxyType({
    "horizontal_shift": (-4096, 4096),
    "vertical_shift": (-4096, 4096),
    "horizontal_zoom": (100, 1000),
    "vertical_zoom": (100, 1000),
    "shrink_enable": (0, 1),
    "horizontal_shrink": (10, 100),
    "vertical_shrink": (10, 100),
    "smoothing": (0, 3),
})
