from contextlib import contextmanager
from threading import Lock

import comtypes
import comtypes.client

from .targets import TargetUnavailable

MODULE_LOCK = Lock()
PATTERNS = {
    "invoke": (10000, "IUIAutomationInvokePattern", "Invoke"),
    "text": (10002, "IUIAutomationValuePattern", "SetValue"),
    "toggle": (10015, "IUIAutomationTogglePattern", "Toggle"),
    "select": (10010, "IUIAutomationSelectionItemPattern", "Select"),
}


@contextmanager
def automation(timeout_ms):
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    client = None
    try:
        with MODULE_LOCK:
            module = comtypes.client.GetModule("UIAutomationCore.dll")
        client = comtypes.client.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation2)
        client.ConnectionTimeout = timeout_ms
        client.TransactionTimeout = timeout_ms
        yield client, module
    finally:
        client = None
        comtypes.CoUninitialize()


def control_properties(element):
    return element.CurrentAutomationId or "", element.CurrentName or "", element.CurrentControlType


def descendants(client, element):
    items = element.FindAll(4, client.CreateTrueCondition())
    return (items.GetElement(index) for index in range(items.Length))


def inspect_elements(hwnd, timeout=1000):
    with automation(timeout) as (client, _):
        return [control_properties(item) for item in descendants(client, client.ElementFromHandle(hwnd))]


def find_element(client, root, spec):
    if not spec.has_element:
        return root
    matches = [
        item for item in descendants(client, root)
        if element_matches(control_properties(item), spec)
    ]
    if len(matches) != 1:
        raise TargetUnavailable(f"UI Automation selector matched {len(matches)} elements. Choose a unique control.")
    return matches[0]


def element_matches(properties, spec):
    automation_id, name, kind = properties
    return ((not spec.automation_id or spec.automation_id == automation_id)
            and (not spec.automation_name or spec.automation_name == name)
            and (not spec.automation_type or spec.automation_type == kind))


def pattern(element, module, action):
    pattern_id, interface, _ = PATTERNS[action]
    unknown = element.GetCurrentPattern(pattern_id)
    return unknown.QueryInterface(getattr(module, interface)) if unknown else None


def invoke(element, module, action, text=""):
    provider = pattern(element, module, action)
    if provider is None:
        raise ValueError(f"The selected UI Automation element does not expose the {action} pattern")
    if not element.CurrentIsEnabled:
        raise ValueError("The UI Automation element is disabled")
    if action == "text":
        if provider.CurrentIsReadOnly:
            raise ValueError("The UI Automation value is read-only")
        provider.SetValue(text)
        try:
            return provider.CurrentValue == text
        except (comtypes.COMError, OSError):
            return False
    getattr(provider, PATTERNS[action][2])()
    return False
