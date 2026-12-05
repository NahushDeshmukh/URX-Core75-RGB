import ctypes
import inspect

from src import hid_enumerate as he


def test_parse_path_mi_and_col():
    p = he.parse_path(r"\?\HID#VID_36B0&PID_3021&MI_02&Col05#8&78637f8&0&0004#{4d1e55b2-f16f-11cf-88cb-001111000030}")
    assert p == dict(vid=0x36B0, pid=0x3021, mi=2, col=5)


def test_parse_path_no_col():
    p = he.parse_path(r"\?\HID#VID_36B0&PID_3021&MI_01#8&1ab65436&0&0000#{x}")
    assert p["mi"] == 1 and p["col"] is None


def test_struct_sizes_match_windows():
    assert ctypes.sizeof(he.HIDP_BUTTON_CAPS) == 72
    assert ctypes.sizeof(he.HIDP_VALUE_CAPS) == 72
    assert ctypes.sizeof(he.HIDP_CAPS) == 64


def test_module_has_no_write_or_feature_calls():
    """Safety guard: real code (not docstrings/comments) must not touch any I/O API."""
    import ast
    tree = ast.parse(inspect.getsource(he))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    used |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    used |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 40}
    forbidden = {"WriteFile", "ReadFile", "HidD_SetOutputReport", "HidD_GetFeature", "HidD_SetFeature",
                 "HidD_GetInputReport", "DeviceIoControl", "device", "write", "read", "send_feature_report",
                 "get_feature_report"}
    assert not (used & forbidden), used & forbidden
