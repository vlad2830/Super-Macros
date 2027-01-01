from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal
import re

from .advanced import AdvancedOptions

NS = 1_000_000_000
KEY_KINDS = ("key_down", "key_up")
CLICK_SCROLL_KINDS = ("button_down", "button_up", "wheel")
POSITIONED_MOUSE_KINDS = ("move",) + CLICK_SCROLL_KINDS
MOUSE_KINDS = POSITIONED_MOUSE_KINDS + ("move_relative",)
ACTION_KINDS = ("text", "invoke", "toggle", "select")
KINDS = KEY_KINDS + MOUSE_KINDS + ACTION_KINDS
LONG_MIN, LONG_MAX = -(2**31), 2**31 - 1
BUTTON_NAMES = {1: "Left", 2: "Right", 3: "Middle", 4: "X1", 5: "X2"}
KEY_NAMES = {
    8: "Backspace", 9: "Tab", 13: "Enter", 19: "Pause", 20: "Caps Lock",
    27: "Esc", 32: "Space", 33: "Page Up", 34: "Page Down", 35: "End",
    36: "Home", 37: "Left", 38: "Up", 39: "Right", 40: "Down",
    44: "Print Screen", 45: "Insert", 46: "Delete", 91: "Left Win",
    92: "Right Win", 160: "Left Shift", 161: "Right Shift", 162: "Left Ctrl",
    163: "Right Ctrl", 164: "Left Alt", 165: "Right Alt", 231: "Unicode",
    **{code: chr(code) for code in (*range(48, 58), *range(65, 91))},
    **{111 + index: f"F{index}" for index in range(1, 25)},
    **{96 + index: f"Numpad {index}" for index in range(10)},
}


@dataclass(frozen=True, slots=True)
class Event:
    t_ns: int
    kind: str
    code: int = 0
    scan: int = 0
    extended: bool = False
    x: int = 0
    y: int = 0
    dx: int = 0
    dy: int = 0
    text: str = ""
    at_cursor: bool = False

    def __post_init__(self):
        if self.kind not in KINDS or type(self.extended) is not bool:
            raise ValueError("Invalid event type or extended flag")
        if type(self.at_cursor) is not bool or (self.at_cursor and self.kind not in CLICK_SCROLL_KINDS):
            raise ValueError("Only mouse buttons and wheels can use the current cursor position")
        delta_low, delta_high = (LONG_MIN, LONG_MAX) if self.kind == "move_relative" else (-32768, 32767)
        for name, low, high in (
            ("t_ns", 0, 2**63 - 1), ("code", 0, 255), ("scan", 0, 65535),
            ("x", LONG_MIN, LONG_MAX), ("y", LONG_MIN, LONG_MAX),
            ("dx", delta_low, delta_high), ("dy", delta_low, delta_high),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Invalid event field: {name}")
        if self.kind in KEY_KINDS and not (self.code or self.scan):
            raise ValueError("A keyboard event requires a virtual key or scan code")
        if self.kind.startswith("button") and self.code not in BUTTON_NAMES:
            raise ValueError("Invalid mouse button")
        if self.kind == "wheel" and not (self.dx or self.dy):
            raise ValueError("A wheel event requires a nonzero delta")
        if self.kind == "move_relative" and not (self.dx or self.dy):
            raise ValueError("A relative move requires a nonzero delta")
        if not isinstance(self.text, str) or len(self.text) > 1024 or "\x00" in self.text:
            raise ValueError("Invalid text event (maximum 1024 characters)")
        if self.kind != "text" and self.text:
            raise ValueError("Only text events carry text")

    @property
    def has_position(self):
        return self.kind in POSITIONED_MOUSE_KINDS and not self.at_cursor

    @property
    def name(self):
        if self.kind == "text":
            return self.text
        if self.kind in KEY_KINDS:
            return KEY_NAMES.get(self.code, f"VK 0x{self.code:02X}")
        if self.kind.startswith("button"):
            return BUTTON_NAMES[self.code]
        return f"{self.dx:+d}, {self.dy:+d}" if self.kind in ("wheel", "move_relative") else ""

    def to_dict(self):
        values = asdict(self)
        if not self.at_cursor:
            del values["at_cursor"]
        return values

    @classmethod
    def field_names(cls):
        return tuple(field.name for field in fields(cls))


@dataclass(frozen=True, slots=True)
class PlaybackOptions:
    speed: float = 1.0
    repeats: int = 1
    lead_ms: int = 800
    gap_ms: int = 250
    relative: bool = False
    advanced: AdvancedOptions = field(default_factory=AdvancedOptions)

    def __post_init__(self):
        if type(self.speed) not in (int, float) or not 0.1 <= self.speed <= 10:
            raise ValueError("Speed must be between 0.1 and 10")
        for name, maximum in (("repeats", 1_000_000), ("lead_ms", 3_600_000), ("gap_ms", 3_600_000)):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError(f"Invalid playback option: {name}")
        if type(self.relative) is not bool:
            raise ValueError("Invalid relative coordinates option")
        if isinstance(self.advanced, dict):
            object.__setattr__(self, "advanced", AdvancedOptions(**self.advanced))
        if not isinstance(self.advanced, AdvancedOptions):
            raise ValueError("Invalid advanced playback options")


def validate_sequence(events):
    if any(first.t_ns > second.t_ns for first, second in zip(events, events[1:])):
        raise ValueError("Event timestamps must be in ascending order")


def ns_text(value):
    return f"{value // NS}.{value % NS:09d}"


def parse_seconds(value):
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,9})?", value.strip()):
        raise ValueError("Use seconds with up to 9 decimal places")
    result = int(Decimal(value.strip()) * NS)
    if result >= 2**63:
        raise ValueError("Timestamp is too large")
    return result
