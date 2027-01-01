from dataclasses import dataclass

MODES = ("global", "background", "uia", "auto")
METHODS = ("auto", "post", "send")
COORDINATES = ("screen", "client", "scaled", "cursor")


@dataclass(frozen=True, slots=True)
class TargetSpec:
    executable: str
    window_class: str = ""
    title: str = ""
    child: tuple = ()
    automation_id: str = ""
    automation_name: str = ""
    automation_type: int = 0

    def __post_init__(self):
        if not isinstance(self.executable, str) or not self.executable.strip():
            raise ValueError("A target executable is required")
        for value in (self.window_class, self.title, self.automation_id, self.automation_name):
            if not isinstance(value, str) or len(value) > 32768:
                raise ValueError("Invalid target selector")
        child = tuple(tuple(part) for part in self.child)
        for part in child:
            if len(part) != 3 or not isinstance(part[0], str) or any(type(n) is not int for n in part[1:]):
                raise ValueError("Invalid child window selector")
        object.__setattr__(self, "child", child)
        if type(self.automation_type) is not int or self.automation_type < 0:
            raise ValueError("Invalid automation control type")

    @property
    def has_element(self):
        return bool(self.automation_type or self.automation_id or self.automation_name)


@dataclass(frozen=True, slots=True)
class AdvancedOptions:
    mode: str = "global"
    method: str = "auto"
    coordinates: str = "screen"
    target: TargetSpec | None = None
    allow_minimized: bool = True
    activate: bool = False
    preserve_cursor: bool = False
    reconnect: bool = False
    wait_for_window: bool = False
    stop_on_close: bool = True
    timeout_ms: int = 3000
    retries: int = 2
    record_relative: bool = False
    origin: tuple | None = None

    def __post_init__(self):
        if self.mode not in MODES or self.method not in METHODS or self.coordinates not in COORDINATES:
            raise ValueError("Invalid playback mode, transport or coordinate mode")
        if isinstance(self.target, dict):
            object.__setattr__(self, "target", TargetSpec(**self.target))
        if self.target is not None and not isinstance(self.target, TargetSpec):
            raise ValueError("Invalid target selector")
        for key in ("allow_minimized", "activate", "preserve_cursor", "reconnect",
                    "wait_for_window", "stop_on_close", "record_relative"):
            if type(getattr(self, key)) is not bool:
                raise ValueError(f"Invalid option: {key}")
        if type(self.timeout_ms) is not int or not 50 <= self.timeout_ms <= 60_000:
            raise ValueError("Timeout must be between 50 and 60,000 ms")
        if type(self.retries) is not int or not 0 <= self.retries <= 20:
            raise ValueError("Retries must be between 0 and 20")
        if self.origin is not None:
            value = tuple(self.origin)
            if len(value) != 5 or any(type(n) is not int for n in value) or min(value[2:]) < 1:
                raise ValueError("Invalid recording geometry")
            object.__setattr__(self, "origin", value)

    def effective_mode(self, events):
        if self.mode != "auto":
            return self.mode
        semantic = any(event.kind in ("invoke", "toggle", "select") for event in events)
        text_only = any(event.kind == "text" for event in events) and all(event.kind == "text" for event in events)
        if semantic or (self.target and self.target.has_element and text_only):
            return "uia"
        return "background"
