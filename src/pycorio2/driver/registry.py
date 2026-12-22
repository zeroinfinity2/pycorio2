"""Typed CORIO2 function registry.

Every function the driver can address is described here once: its code, scope,
access, payload type, range, safety class, documentation reference and how far it
has been validated. Driver code addresses functions through this registry, never
through bare hexadecimal constants.

Documentation references give the printed page of the tvONE C2-6104A User Guide
v2.22 (MNL-C2-6104A-V2.22, March 2019) and the menu text used there. The guide
covers the CORIO2 family, so a documented function is not necessarily supported by
a given unit or firmware. ``validation`` records what has actually been observed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Iterable, Mapping

from .errors import UnknownFunction, ValidationError
from .protocol import Address


MANUAL = "MNL-C2-6104A-V2.22"


class Scope(str, Enum):
    """How a function is addressed."""

    SYSTEM = "system"          # Unit-wide. Sent as channel 0, window A, output 1, as observed.
    OUTPUT = "output"          # Per output, in the OUTFH nibble. Sent with window A.
    WINDOW = "window"          # Per window letter, on an output.
    SOURCE = "source"          # Per source, in the channel byte. Sent with window A, output 1.
    RESOLUTION = "resolution"  # The entry chosen by the "image to adjust" selector.


class Access(str, Enum):
    READ = "read"              # Read only.
    READ_WRITE = "read_write"
    TRIGGER = "trigger"        # Write 1 to act; the device resets it to 0.


class Kind(str, Enum):
    UNSIGNED = "unsigned"
    SIGNED = "signed"
    ENUM = "enum"
    BOOLEAN = "boolean"
    SOURCE = "source"          # A source connector code such as 0x10 for RGB1.
    RESOLUTION_ID = "resolution_id"
    BITMASK = "bitmask"


class Safety(IntEnum):
    """What a write could do. The write policy decides which classes may be sent."""

    READ_ONLY = 0
    REVERSIBLE = 1   # An ordinary setting that can be written back.
    SELECTOR = 2     # Changes which entry other functions act on, such as "image to adjust".
    ACTION = 3       # Triggers device behaviour: preset load, autoset, standby, take.
    PERSISTENT = 4   # Writes non-volatile memory: preset store or erase, power-on store. Blocked.
    PROTECTED = 5    # Never written by this driver: timing database, baud rate, button emulation.


class Persistence(str, Enum):
    UNKNOWN = "unknown"
    READ_ONLY = "read_only"
    MOMENTARY = "momentary"            # A trigger that resets itself.
    NONVOLATILE = "nonvolatile"        # Stored immediately (documented for the resolution database).
    STORED = "stored"                  # Writes stored settings or presets.


class Validation(IntEnum):
    """Evidence, weakest first. Only the maintainer's confirmation makes HARDWARE_VALIDATED."""

    DOCUMENTED = 0          # In the manual only.
    NO_REPLY_OBSERVED = 1   # A read was sent to the C2-6104A and it has only ever timed out.
    READ_OBSERVED = 2       # A read got a valid reply from the C2-6104A.
    WRITE_OBSERVED = 3      # A write was acknowledged and read back.
    HARDWARE_VALIDATED = 4  # Accepted on the RackIO setup by the maintainer.


class Poll(str, Enum):
    """How often a synchronized client reads the function."""

    NONE = "none"            # On request only.
    STATIC = "static"        # Once per connection.
    FAST = "fast"            # Operational state.
    SLOW = "slow"            # Scaling configuration, normally kept current by events.
    TELEMETRY = "telemetry"  # Temperatures and counters.


@dataclass(frozen=True)
class DocRef:
    page: int
    item: str
    manual: str = MANUAL

    def __str__(self) -> str:
        return f'{self.manual} p.{self.page} "{self.item}"'


WINDOW_LETTERS = "ABCDZ"

SOURCE_GROUPS = ((0x10, "RGB"), (0x30, "CV"), (0x40, "YC"), (0x50, "SDI"))


def source_label(code: int) -> str:
    """The manual's name for a source code, such as RGB2 for 0x11."""
    for base, name in SOURCE_GROUPS:
        if base <= code <= base + 0x0F:
            return f"{name}{code - base + 1}"
    if code in (0xD0, 0xD1):
        return f"OUT{code - 0xCF}"
    if 0xE0 <= code <= 0xEF:
        return f"U{code - 0xDF}"
    if 0xF0 <= code <= 0xFF:
        return f"TC{code - 0xEF}"
    return f"0x{code:02X}"


def source_code(value: int | str) -> int:
    """Parse RGB2, CV1, OUT1, TC1, U3, 0x11 or 17 into a source code."""
    if type(value) is int:
        code = value
    elif isinstance(value, str):
        text = value.strip().upper()
        try:
            code = int(text, 0)
        except ValueError:
            code = None
            prefixes = {name: base for base, name in SOURCE_GROUPS}
            prefixes.update({"OUT": 0xCF, "U": 0xDF, "TC": 0xEF})
            for prefix in sorted(prefixes, key=len, reverse=True):
                if text.startswith(prefix) and text[len(prefix):].isdigit():
                    number = int(text[len(prefix):])
                    base = prefixes[prefix]
                    code = base + number - (0 if prefix in ("OUT", "U", "TC") else 1)
                    break
            if code is None:
                raise ValidationError(f"unknown source {value!r}") from None
    else:
        raise ValidationError(f"unknown source {value!r}")
    if not 0 <= code <= 0xFF or source_label(code).startswith("0x"):
        raise ValidationError(f"source {value!r} is not a documented source code")
    return code


def window_code(window: str | int) -> int:
    if isinstance(window, str) and len(window) == 1 and window.upper() in WINDOW_LETTERS:
        return ord(window.upper())
    if type(window) is int and chr(window) in WINDOW_LETTERS:
        return window
    raise ValidationError(f"window {window!r} is not one of {', '.join(WINDOW_LETTERS)}")


@dataclass(frozen=True)
class FunctionDef:
    key: str
    name: str
    function: int
    scope: Scope
    access: Access
    kind: Kind
    doc: DocRef
    minimum: int | None = None
    maximum: int | None = None
    unit: str = ""
    enum: Mapping[int, str] = field(default_factory=dict)
    safety: Safety = Safety.READ_ONLY
    persistence: Persistence = Persistence.UNKNOWN
    validation: Validation = Validation.DOCUMENTED
    observed: str = ""
    notes: str = ""
    poll: Poll = Poll.NONE
    high_impact: bool = False
    audible: bool = False   # Reading it makes the C2-6104A beep, so a session refuses to by default.

    def __post_init__(self):
        if self.access is Access.READ and self.safety is not Safety.READ_ONLY:
            raise ValueError(f"{self.key}: a read-only function has no write safety class")
        if self.access is not Access.READ and self.safety is Safety.READ_ONLY:
            raise ValueError(f"{self.key}: a writable function needs a safety class")

    @property
    def signed(self) -> bool:
        return self.kind is Kind.SIGNED or (self.minimum is not None and self.minimum < 0)

    @property
    def readable(self) -> bool:
        return self.access is not Access.TRIGGER

    @property
    def writable(self) -> bool:
        return self.access is not Access.READ

    def address(self, *, window: str | int = "A", output: int = 1, source: int | str | None = None) -> Address:
        """The address for this function. output is one-based, as on the front panel."""
        if type(output) is not int or not 1 <= output <= 16:
            raise ValidationError(f"output {output!r} must be 1-16")
        if self.scope is Scope.SOURCE:
            if source is None:
                raise ValidationError(f"{self.key} needs a source")
            return Address(source_code(source), ord("A"), 0, self.function)
        if source is not None:
            raise ValidationError(f"{self.key} is not a source setting")
        if self.scope is Scope.WINDOW:
            return Address(0, window_code(window), output - 1, self.function)
        if self.scope is Scope.OUTPUT:
            return Address(0, ord("A"), output - 1, self.function)
        return Address(0, ord("A"), 0, self.function)

    def check(self, value: int) -> int:
        """Validate a value to write and return it unchanged. Refuses anything out of range."""
        if type(value) is not int:
            raise ValidationError(f"{self.key} needs an integer")
        if self.kind in (Kind.ENUM,) and self.enum and value not in self.enum:
            raise ValidationError(f"{self.key}: {value} is not one of {sorted(self.enum)}")
        if self.kind is Kind.BOOLEAN and value not in (0, 1):
            raise ValidationError(f"{self.key}: {value} is not 0 or 1")
        if self.kind is Kind.SOURCE:
            source_code(value)
        if self.minimum is not None and value < self.minimum:
            raise ValidationError(f"{self.key}: {value} is below {self.minimum}")
        if self.maximum is not None and value > self.maximum:
            raise ValidationError(f"{self.key}: {value} is above {self.maximum}")
        return value

    def describe(self, value: int | None) -> str:
        """A readable value, such as 'Fill', 'RGB2', 'On' or '22'."""
        if value is None:
            return "unknown"
        if self.enum and value in self.enum:
            return self.enum[value]
        if self.kind is Kind.BOOLEAN and value in (0, 1):
            return ("Off", "On")[value]
        if self.kind is Kind.SOURCE:
            return source_label(value)
        if self.kind is Kind.BITMASK:
            return f"0x{value:06X}"
        return f"{value} {self.unit}".strip()


def _f(key, name, function, scope, access, kind, page, item, **options) -> FunctionDef:
    return FunctionDef(key, name, function, scope, access, kind, DocRef(page, item), **options)


S, O, W, C, R = Scope.SYSTEM, Scope.OUTPUT, Scope.WINDOW, Scope.SOURCE, Scope.RESOLUTION
RD, RW, TR = Access.READ, Access.READ_WRITE, Access.TRIGGER
OFF_ON = {0: "Off", 1: "On"}
SOURCE_RANGE = "0x10-0x1F RGB1-16, 0x30 CV, 0x40 YC, 0x50 SDI, 0xD0 OUT, 0xF0 TC"

_TIMING_NOTE = ("Timing database entry chosen by image_to_adjust. The manual says changes take effect "
                "instantly and are stored in non-volatile memory, so the driver never writes it.")

FUNCTIONS: tuple[FunctionDef, ...] = (
    # Identification and telemetry.
    _f("firmware_version", "Software version", 0x0D2, S, RD, Kind.UNSIGNED, 53, "SW (Software version)",
       validation=Validation.READ_OBSERVED, observed="0x23A (570)", poll=Poll.STATIC,
       notes="Reported as a plain integer; how it maps to the displayed version is not confirmed."),
    _f("product_type", "Product type", 0x0C4, S, RD, Kind.UNSIGNED, 53, "PT (Product type)", poll=Poll.STATIC,
       notes="Timed out in the first standalone tests; the cause is unknown.",
       validation=Validation.READ_OBSERVED, observed="118"),
    _f("board_type", "Board type", 0x0C2, S, RD, Kind.UNSIGNED, 53, "BT (Board type)", poll=Poll.STATIC,
       validation=Validation.READ_OBSERVED, observed="94"),
    _f("resolution_count", "Resolutions in database", 0x0D8, S, RD, Kind.UNSIGNED, 54, "Resolutions",
       poll=Poll.STATIC, notes="The manual's example screen shows 88.",
       validation=Validation.READ_OBSERVED, observed="68"),
    _f("still_image_count", "Still images / testcards", 0x0D9, S, RD, Kind.UNSIGNED, 54,
       "Number of Still Images / Testcards"),
    _f("power_cycles", "Power cycles", 0x0D6, S, RD, Kind.UNSIGNED, 54, "Power cycles", poll=Poll.STATIC,
       notes="Timed out in the first standalone tests; the cause is unknown.",
       validation=Validation.READ_OBSERVED, observed="67, then 68"),
    _f("firmware_updates", "Firmware updates", 0x0DD, S, RD, Kind.UNSIGNED, 54, "Firmware updates",
       poll=Poll.STATIC,
       validation=Validation.READ_OBSERVED, observed="3"),
    _f("hours_in_use", "Hours in use", 0x0D7, S, RD, Kind.UNSIGNED, 54, "Hours in use", unit="h",
       validation=Validation.READ_OBSERVED, observed="0x01629F (90783)", poll=Poll.TELEMETRY,
       notes="The observed value is large for hours; the unit is unconfirmed."),
    _f("board_temperature", "Board temperature", 0x0CD, S, RD, Kind.SIGNED, 54, "Board temp. (deg.C)",
       unit="C",
       notes="Timed out in the first standalone tests; the cause is unknown.",
       validation=Validation.READ_OBSERVED, observed="36"),
    _f("air_temperature", "Air temperature", 0x148, S, RD, Kind.SIGNED, 54, "Air temp. (deg.C)", unit="C",
       validation=Validation.READ_OBSERVED, observed="30", poll=Poll.TELEMETRY),
    _f("regulator_temperature", "Regulators temperature", 0x147, S, RD, Kind.SIGNED, 54,
       "Regulators temp.(deg.C)", unit="C", validation=Validation.READ_OBSERVED, observed="38"),
    _f("pld_temperature", "PLD temperature", 0x111, S, RD, Kind.SIGNED, 54, "PLD temp. (deg.C)", unit="C",
       validation=Validation.READ_OBSERVED, observed="31"),
    _f("fan_speed", "Fan speed", 0x0CE, S, RD, Kind.UNSIGNED, 54, "Fan speed (rpm)", unit="rpm",
       notes="Timed out in the first standalone tests; the cause is unknown.",
       validation=Validation.READ_OBSERVED, observed="6272"),
    _f("fan1_status", "Fan 1 status", 0x271, S, RD, Kind.ENUM, 54, "Fan 1 status",
       enum={0: "OK", 1: "Fast", 2: "Slow", 3: "STOP"}, validation=Validation.READ_OBSERVED,
       observed="0, with a beep", audible=True,
       notes="Each read makes the C2-6104A beep once (2026-12-20), so it is refused unless the caller allows it."),
    _f("psu1_status", "PSU 1 status", 0x27F, S, RD, Kind.ENUM, 54, "PSU 1 status",
       enum={0: "Fault", 1: "NoPower", 2: "OK", 3: "Missing"}, validation=Validation.READ_OBSERVED,
       observed="0, with a beep", audible=True,
       notes="Each read makes the C2-6104A beep once (2026-12-20), so it is refused unless the caller allows it."),
    _f("options_installed", "Options installed", 0x264, S, RD, Kind.BITMASK, 55,
       "Options installed or attached", poll=Poll.STATIC, notes="Bit 15 is Ethernet."),
    _f("standby", "System standby", 0x281, S, RW, Kind.BOOLEAN, 55, "System STANDBY",
       enum={0: "Operating", 1: "Standby"}, safety=Safety.ACTION, poll=Poll.FAST, high_impact=True,
       notes="Writing it changes the power state. Not part of the menu system."),
    _f("front_panel_lock", "Front panel lock", 0x0FC, S, RW, Kind.BOOLEAN, 55, "Front panel lock",
       enum={0: "Unlocked", 1: "Locked"}, safety=Safety.ACTION),
    _f("mode", "Top level mode", 0x109, S, RD, Kind.ENUM, 44, "Top level / Mode",
       enum={0: "Switcher", 1: "Independent", 2: "Dual PIP"},
       notes="Dual-channel units only. Documented as adjustable; read only here."),
    _f("buzzer", "Buzzer", 0x0CB, S, RW, Kind.BOOLEAN, 54, "Buzzer", enum=OFF_ON, safety=Safety.REVERSIBLE,
       notes="From the manual, not tried. Off also silences front-panel confirmations (p. 39). The manual does "
             "not say whether it outlasts a power cycle without Store."),
    _f("store_settings", "Store settings", 0x0C8, S, TR, Kind.UNSIGNED, 54, "Store", minimum=1, maximum=1,
       safety=Safety.PERSISTENT, persistence=Persistence.STORED,
       notes="Stores the power-on settings and the macro 5 restore state."),
    _f("baud_rate", "RS232 baud rate", 0x0AB, S, RW, Kind.ENUM, 54, "RS232 Baud rate",
       enum={0: "9600", 1: "19200", 2: "28800", 3: "33600", 4: "38400", 5: "57600", 6: "115200"},
       safety=Safety.PROTECTED),
    _f("emulate_button", "Emulate button press", 0x24F, S, TR, Kind.UNSIGNED, 55, "Emulate button press",
       safety=Safety.PROTECTED, notes="Payloads include power down and factory reset."),

    # Presets.
    _f("preset_number", "Preset number", 0x225, S, RW, Kind.UNSIGNED, 44, "Preset number", minimum=1,
       maximum=10, safety=Safety.SELECTOR, validation=Validation.READ_OBSERVED, observed="1", poll=Poll.FAST,
       notes="The function table gives 1-10; the specifications mention 50 presets. Unconfirmed."),
    _f("preset_load", "Preset load", 0x226, S, TR, Kind.UNSIGNED, 44, "Preset load", minimum=1, maximum=1,
       safety=Safety.ACTION, persistence=Persistence.MOMENTARY, high_impact=True,
       notes="Loads the preset chosen by preset_number. Which settings a preset holds is unverified."),
    _f("preset_store", "Preset store", 0x227, S, TR, Kind.UNSIGNED, 44, "Preset store", minimum=1, maximum=1,
       safety=Safety.PERSISTENT, persistence=Persistence.STORED),
    _f("preset_erase", "Preset erase", 0x228, S, TR, Kind.UNSIGNED, 44, "Preset erase", minimum=1, maximum=1,
       safety=Safety.PERSISTENT, persistence=Persistence.STORED),

    # Outputs.
    _f("output_enable", "Output enable", 0x170, O, RW, Kind.BOOLEAN, 44, "Output enable",
       enum={0: "Blanked", 1: "Active"}, safety=Safety.REVERSIBLE, validation=Validation.READ_OBSERVED,
       observed="1", poll=Poll.FAST, high_impact=True),
    _f("output_resolution", "Output resolution", 0x083, O, RW, Kind.RESOLUTION_ID, 44, "Output resolution",
       minimum=1, maximum=1000, safety=Safety.REVERSIBLE, validation=Validation.READ_OBSERVED, observed="5",
       poll=Poll.FAST, high_impact=True,
       notes="Selects an existing resolution database entry. It does not edit the entry."),
    _f("output_image_type", "Output image type", 0x0E2, O, RW, Kind.ENUM, 44, "Output image type",
       enum={0: "RGBHV", 1: "RGBS", 2: "RGsB", 3: "YUV", 4: "tlYUV", 7: "tlRGB"}, safety=Safety.REVERSIBLE,
       validation=Validation.READ_OBSERVED, observed="1 (RGBS)", poll=Poll.FAST, high_impact=True,
       notes="The manual says the value is remembered per resolution."),
    _f("output_image_type_digital", "Output image type digital", 0x16C, O, RW, Kind.ENUM, 45,
       "Output image type digital", enum={0: "RGBHV", 3: "YUV"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("lock_source", "Lock source", 0x149, O, RW, Kind.SOURCE, 44, "Lock source (connector)",
       safety=Safety.REVERSIBLE, poll=Poll.SLOW, high_impact=True, notes=SOURCE_RANGE),
    _f("lock_h_shift", "Lock H shift", 0x14A, O, RW, Kind.SIGNED, 44, "Lock H Shift", minimum=-4096,
       maximum=4096, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("lock_v_shift", "Lock V shift", 0x14B, O, RW, Kind.SIGNED, 44, "Lock V Shift", minimum=-4096,
       maximum=4096, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("hdcp_required", "HDCP required", 0x233, O, RD, Kind.BOOLEAN, 45, "HDCP required",
       notes="Documented as adjustable; read only here."),
    _f("hdcp_status", "HDCP status", 0x234, O, RD, Kind.ENUM, 45, "HDCP status",
       enum={0: "Unavailable", 1: "Supported", 2: "Active", 3: "Repeater supported", 4: "Repeater active",
             5: "No display"}),
    _f("output_standard", "Output standard", 0x101, O, RW, Kind.ENUM, 45, "Output Standard",
       enum={0: "NTSC/PAL", 1: "PAL-M/PAL-N", 2: "SECAM"}, safety=Safety.REVERSIBLE),

    # Windows.
    _f("window_source", "Window source", 0x082, W, RW, Kind.SOURCE, 46,
       "Program source / Window source (connector)", safety=Safety.REVERSIBLE,
       validation=Validation.READ_OBSERVED, observed="0x11 (RGB2) on window A", poll=Poll.FAST,
       high_impact=True, notes=SOURCE_RANGE),
    _f("source_resolution", "Source resolution", 0x0F8, W, RD, Kind.RESOLUTION_ID, 46, "Source resolution",
       validation=Validation.READ_OBSERVED, observed="10 on window A", poll=Poll.FAST,
       notes="The detected input timing's database entry. The source sets it, not the driver."),
    _f("window_enable", "Window enable", 0x12B, W, RW, Kind.BOOLEAN, 46, "Window Enable",
       safety=Safety.REVERSIBLE, validation=Validation.READ_OBSERVED, observed="1 on window A",
       poll=Poll.FAST, high_impact=True),
    _f("zoom", "Zoom level", 0x086, W, RW, Kind.UNSIGNED, 46, "Zoom level %", minimum=100, maximum=1000,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("zoom_h", "Zoom level H", 0x103, W, RW, Kind.UNSIGNED, 46, "Zoom level H %", minimum=100,
       maximum=1000, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       notes="Used only in Advanced aspect adjust mode.",
       validation=Validation.WRITE_OBSERVED, observed="132, set 137, restored 132, both seen on screen"),
    _f("zoom_v", "Zoom level V", 0x105, W, RW, Kind.UNSIGNED, 47, "Zoom level V %", minimum=100,
       maximum=1000, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       notes="Used only in Advanced aspect adjust mode.",
       validation=Validation.WRITE_OBSERVED, observed="127, set 132, restored 127, both seen on screen"),
    _f("aspect_ratio_in", "Aspect ratio in", 0x107, W, RD, Kind.UNSIGNED, 47, "Aspect ratio in",
       notes="Documented as 0.1:1-9.99:1; the payload scaling is unconfirmed."),
    _f("pan_h", "Zoom pan H", 0x09F, W, RW, Kind.UNSIGNED, 47, "H/V zoom pan % (H)", minimum=0, maximum=100,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("pan_v", "Zoom pan V", 0x0A0, W, RW, Kind.UNSIGNED, 47, "H/V zoom pan % (V)", minimum=0, maximum=100,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("freeze", "Image freeze", 0x09C, W, RW, Kind.BOOLEAN, 47, "Image freeze", safety=Safety.REVERSIBLE,
       poll=Poll.SLOW),
    _f("crop_h", "Crop H", 0x223, W, RW, Kind.UNSIGNED, 47, "H/V crop % (H)", minimum=0, maximum=100,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("crop_v", "Crop V", 0x224, W, RW, Kind.UNSIGNED, 47, "H/V crop % (V)", minimum=0, maximum=100,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("h_shift", "Output shift H", 0x0AD, W, RW, Kind.SIGNED, 47, "H/V out shift (H)", minimum=-4096,
       maximum=4096, safety=Safety.REVERSIBLE, validation=Validation.WRITE_OBSERVED,
       observed="Read 72, set 82, read back 82, restored 72; front-panel changes reported", poll=Poll.SLOW),
    _f("v_shift", "Output shift V", 0x0AE, W, RW, Kind.SIGNED, 47, "H/V out shift (V)", minimum=-4096,
       maximum=4096, safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       validation=Validation.WRITE_OBSERVED, observed="5, set 10, restored 5; the restore was seen"),
    _f("shrink", "Shrink level", 0x087, W, RW, Kind.UNSIGNED, 47, "Shrink level %", minimum=10, maximum=100,
       unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("shrink_h", "Shrink level H", 0x104, W, RW, Kind.UNSIGNED, 47, "Shrink level H %", minimum=10,
       maximum=100, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       notes="With shrink_enable off it reads back but the picture does not change. "
             "Used only in Advanced aspect adjust mode.",
       validation=Validation.WRITE_OBSERVED, observed="100, set 80, restored 100; seen with shrink on"),
    _f("shrink_v", "Shrink level V", 0x106, W, RW, Kind.UNSIGNED, 47, "Shrink level V %", minimum=10,
       maximum=100, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       notes="Not written with shrink_enable off. "
             "Used only in Advanced aspect adjust mode.",
       validation=Validation.WRITE_OBSERVED, observed="100, set 80, restored 100, with shrink on"),
    _f("shrink_enable", "Shrink enable", 0x18E, W, RW, Kind.BOOLEAN, 47, "Shrink enable",
       safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       validation=Validation.WRITE_OBSERVED, observed="0, set 1 with both shrinks at 100, restored 0"),
    _f("shrink_pos_h", "Shrink position H", 0x0DA, W, RW, Kind.UNSIGNED, 47, "H/V shr. pos.% (H)", minimum=0,
       maximum=100, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("shrink_pos_v", "Shrink position V", 0x0DB, W, RW, Kind.UNSIGNED, 47, "H/V shr. pos.% (V)", minimum=0,
       maximum=100, unit="%", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("aspect_change", "Aspect change", 0x190, W, RW, Kind.ENUM, 47, "Aspect change",
       enum={0: "Normal", 1: "Letterbox", 2: "Pillarbox"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       validation=Validation.READ_OBSERVED, observed="0"),
    _f("aspect_adjust", "Aspect adjust mode", 0x102, W, RW, Kind.ENUM, 47, "Aspect adjust",
       enum={0: "Simple", 1: "Advanced", 2: "Pixel"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       notes="Advanced enables the separate H and V zoom and shrink levels.",
       validation=Validation.READ_OBSERVED, observed="1 (Advanced)"),
    _f("flicker_reduction", "Flicker reduction", 0x092, W, RW, Kind.ENUM, 47, "Flicker reduction",
       enum={0: "Off", 1: "Low", 2: "Med", 3: "High"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("smoothing", "Image smoothing", 0x0A1, W, RW, Kind.ENUM, 47, "Image smoothing",
       enum={0: "Off", 1: "Med", 2: "High", 3: "Auto"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW,
       validation=Validation.WRITE_OBSERVED, observed="3, set 0, restored 3; no visible effect noted"),
    _f("flip", "Image flip", 0x095, W, RW, Kind.ENUM, 47, "Image flip",
       enum={0: "Off", 1: "Horiz.", 2: "Vertical", 3: "H & V"}, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("temporal_interpolation", "Temporal interpolation", 0x229, W, RW, Kind.BOOLEAN, 47,
       "Temporal interpolation", safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("layer_priority", "Layer priority", 0x144, W, RW, Kind.UNSIGNED, 48, "Layer priority", minimum=0,
       maximum=5, safety=Safety.REVERSIBLE, notes="Other layers move automatically."),
    _f("transition_type", "Transition type", 0x112, W, RW, Kind.ENUM, 52, "Transition type",
       enum={0: "Cut", 1: "Fade", 2: "Wipe", 3: "Push"}, safety=Safety.REVERSIBLE,
       validation=Validation.WRITE_OBSERVED, observed="Wipe sent and acknowledged (docs/PROTOCOL.md)"),
    _f("take", "Take", 0x11E, W, TR, Kind.UNSIGNED, 46, "Take", minimum=1, maximum=1, safety=Safety.ACTION,
       persistence=Persistence.MOMENTARY, high_impact=True),

    # Sources, addressed by the channel byte.
    _f("aspect_correct", "Aspect correct", 0x240, C, RW, Kind.ENUM, 50, "Aspect correct",
       enum={0: "Fill", 1: "Aspect", 2: "H-fit", 3: "V-fit", 4: "1:1"}, safety=Safety.REVERSIBLE,
       poll=Poll.SLOW,
       notes="Per source (CHA 0x10-0x5F). Reportedly not retained across preset recall or power cycles.",
       validation=Validation.WRITE_OBSERVED, observed="Fill, Aspect, Fill on RGB2 only"),
    _f("tl_left", "TL position adjust left", 0x0B6, C, RW, Kind.SIGNED, 50, "TL pos. adj. (left)",
       minimum=-100, maximum=100, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("tl_top", "TL position adjust top", 0x0B7, C, RW, Kind.SIGNED, 50, "TL pos. adj. (top)", minimum=-100,
       maximum=100, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("br_right", "BR size adjust right", 0x0DE, C, RW, Kind.SIGNED, 50, "BR size adj. (right)",
       minimum=-100, maximum=100, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("br_bottom", "BR size adjust bottom", 0x0DF, C, RW, Kind.SIGNED, 50, "BR size adj. (bottom)",
       minimum=-100, maximum=100, safety=Safety.REVERSIBLE, poll=Poll.SLOW),
    _f("hdcp_advertise", "HDCP advertise (DVI)", 0x237, C, RD, Kind.BOOLEAN, 50, "HDCP advertise (DVI)",
       notes="Documented as adjustable (CHA 0x10-0x1F); read only until validated."),
    _f("hdcp_status_dvi", "HDCP status (DVI)", 0x238, C, RD, Kind.ENUM, 50, "HDCP status (DVI)",
       enum={0: "Inactive", 1: "Active"}),
    _f("rgb_input_type", "RGB input type", 0x0C1, C, RW, Kind.ENUM, 51, "RGB input type",
       enum={5: "CV/YC", 6: "D-RGB", 8: "Auto", 10: "A-RGB", 11: "D-YUV", 12: "A-YUV", 13: "CV", 14: "YC",
             15: "B-RGB", 16: "B-YUV", 17: "B-CV", 18: "B-YC"},
       safety=Safety.REVERSIBLE, poll=Poll.SLOW, high_impact=True),
    _f("on_source_loss", "On source loss", 0x0A3, C, RW, Kind.ENUM, 50, "On source loss",
       enum={0: "Show", 1: "Freeze", 2: "Blue", 3: "Black", 4: "Remove"}, safety=Safety.REVERSIBLE),
    _f("source_stable", "Source stable", 0x22A, C, RD, Kind.BOOLEAN, 51, "Source stable (read only)",
       enum={0: "Unstable", 1: "Stable"}, notes="The manual gives no CHA range; addressed per source here."),
    _f("pixel_phase", "Input pixel phase", 0x091, C, RW, Kind.UNSIGNED, 51, "Input pixel phase", minimum=0,
       maximum=31, safety=Safety.REVERSIBLE),
    _f("autoset", "Autoset", 0x0FE, C, TR, Kind.UNSIGNED, 50, "Autoset", minimum=1, maximum=1,
       safety=Safety.ACTION, persistence=Persistence.MOMENTARY, high_impact=True),

    # Resolution database. Read only: every entry is PROTECTED or the selector.
    _f("image_to_adjust", "Image to adjust", 0x081, R, RW, Kind.RESOLUTION_ID, 53, "Image to adjust",
       minimum=1, maximum=1000, safety=Safety.SELECTOR,
       notes="Selects the database entry the timing functions read. Shared with the front-panel menu."),
    _f("interlaced", "Interlaced", 0x0CA, R, RW, Kind.BOOLEAN, 53, "Interlaced", safety=Safety.PROTECTED,
       persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("h_freq_coarse", "H frequency coarse", 0x0BE, R, RW, Kind.UNSIGNED, 53, "H.freq.crse",
       minimum=10000, maximum=200000, unit="Hz", safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE,
       notes=_TIMING_NOTE),
    _f("h_freq_fine", "H frequency fine", 0x0BF, R, RW, Kind.UNSIGNED, 53, "H.freq.fine", minimum=10000,
       maximum=200000, unit="Hz", safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE,
       notes=_TIMING_NOTE),
    _f("h_active", "H active", 0x096, R, RW, Kind.UNSIGNED, 53, "H/V active (H)", minimum=64, maximum=2047,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("v_active", "V active", 0x097, R, RW, Kind.UNSIGNED, 53, "H/V active (V)", minimum=64, maximum=2047,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("h_start", "H start", 0x08B, R, RW, Kind.UNSIGNED, 53, "H/V start (H)", minimum=0, maximum=1023,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("v_start", "V start", 0x08C, R, RW, Kind.UNSIGNED, 53, "H/V start (V)", minimum=0, maximum=1023,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("clocks_per_line", "Clocks per line", 0x08D, R, RW, Kind.UNSIGNED, 53, "Clks/l", minimum=64,
       maximum=4095, safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("lines_per_frame", "Lines per frame", 0x08E, R, RW, Kind.UNSIGNED, 53, "Lines/f", minimum=64,
       maximum=2047, safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("h_sync", "H sync width", 0x08F, R, RW, Kind.UNSIGNED, 53, "H/V sync (H)", minimum=8, maximum=1023,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("v_sync", "V sync width", 0x090, R, RW, Kind.UNSIGNED, 53, "H/V sync (V)", minimum=1, maximum=1023,
       safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE, notes=_TIMING_NOTE),
    _f("sync_polarity", "Sync polarity", 0x094, R, RW, Kind.ENUM, 53, "Sync polarity",
       enum={0: "++", 1: "+-", 2: "-+", 3: "--"}, safety=Safety.PROTECTED, persistence=Persistence.NONVOLATILE,
       notes=_TIMING_NOTE),
)

TIMING_KEYS = ("interlaced", "h_freq_coarse", "h_freq_fine", "h_active", "v_active", "h_start", "v_start",
               "clocks_per_line", "lines_per_frame", "h_sync", "v_sync", "sync_polarity")


class Registry:
    """Lookup by key, and by address for decoding received packets."""

    def __init__(self, functions: Iterable[FunctionDef]):
        self._by_key: dict[str, FunctionDef] = {}
        self._by_code: dict[tuple[int, bool], FunctionDef] = {}
        for item in functions:
            if item.key in self._by_key:
                raise ValueError(f"duplicate key {item.key}")
            self._by_key[item.key] = item
            slot = (item.function, item.scope is Scope.SOURCE)
            if slot in self._by_code:
                raise ValueError(f"duplicate function 0x{item.function:03X} for {item.key}")
            self._by_code[slot] = item

    def __iter__(self):
        return iter(self._by_key.values())

    def __len__(self):
        return len(self._by_key)

    def __contains__(self, key):
        return key in self._by_key

    def get(self, key: str | FunctionDef) -> FunctionDef:
        if isinstance(key, FunctionDef):
            return key
        try:
            return self._by_key[key]
        except KeyError:
            raise UnknownFunction(f"no CORIO function named {key!r}") from None

    def for_address(self, address: Address) -> FunctionDef | None:
        """The function a packet refers to, or None. Logo windows (a-d) are not described."""
        if address.window >= 0x61:
            return None
        return self._by_code.get((address.function, address.channel != 0))

    def by_poll(self, poll: Poll) -> tuple[FunctionDef, ...]:
        return tuple(item for item in self if item.poll is poll)


REGISTRY = Registry(FUNCTIONS)

# Matched by function code, so no window, output or channel byte gets around the refusal.
AUDIBLE_FUNCTIONS = frozenset(item.function for item in FUNCTIONS if item.audible)
