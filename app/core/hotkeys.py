from .events import KEY_NAMES

DEFAULTS = {"record": "F6", "play": "F7", "pause": "F8", "stop": "F9", "panic": "F12"}
MOD_CODES = {16: "Shift", 17: "Ctrl", 18: "Alt", 91: "Win", 92: "Win",
             160: "Shift", 161: "Shift", 162: "Ctrl", 163: "Ctrl", 164: "Alt", 165: "Alt"}
MODS = ("Ctrl", "Alt", "Shift", "Win")
NAME_TO_KEY = {name.casefold(): code for code, name in KEY_NAMES.items() if code not in MOD_CODES}
NAME_TO_KEY.update({"escape": 27, "return": 13, "ins": 45, "del": 46})
NAME_TO_KEY.pop("unicode")


def parse_hotkey(value):
    if not value.strip():
        return None
    parts = [part.strip().casefold() for part in value.split("+")]
    key = NAME_TO_KEY.get(parts[-1])
    if key is None:
        raise ValueError(f"Unknown hotkey: {value}")
    modifiers = frozenset(part for part in MODS if part.casefold() in parts[:-1])
    if len(modifiers) != len(parts) - 1:
        raise ValueError(f"Invalid hotkey modifiers: {value}")
    if not modifiers and (48 <= key <= 90 or 96 <= key <= 105):
        raise ValueError("Letters and digits require a modifier")
    return modifiers, key


def bindings(entries):
    result = {}
    for action, value in entries.items():
        key = parse_hotkey(value)
        if key is None:
            continue
        if key in result:
            raise ValueError(f"Hotkey conflict: {value} ({result[key]} / {action})")
        result[key] = action
    return result
