"""Phase 3A: READ-ONLY HID enumeration for VID 36B0 / PID 3021 (Windows).

SAFETY: this module never reads or writes reports. It uses only:
  * hid.enumerate()                        (metadata; never calls hid.device().open)
  * CreateFileW(dwDesiredAccess=0)         (query-only handle: no read/write rights)
  * HidD_GetPreparsedData / HidP_GetCaps / HidP_GetValueCaps / HidP_GetButtonCaps
No WriteFile, ReadFile, HidD_SetOutputReport, HidD_GetFeature/SetFeature, DeviceIoControl.
"""
from __future__ import annotations

import ctypes
import re
from ctypes import wintypes
from dataclasses import dataclass, field

VID, PID = 0x36B0, 0x3021
REPORT_TYPES = {0: "input", 1: "output", 2: "feature"}


# ---------- pure helpers (unit-tested without hardware) ----------
def parse_path(path: str) -> dict:
    """Extract VID/PID/MI/Col from a Windows HID device path."""
    s = path.lower()
    g = lambda pat: (m.group(1) if (m := re.search(pat, s)) else None)
    mi, col = g(r"mi_([0-9a-f]{2})"), g(r"&col([0-9a-f]{2})")
    return dict(
        vid=int(g(r"vid_([0-9a-f]{4})"), 16) if g(r"vid_([0-9a-f]{4})") else None,
        pid=int(g(r"pid_([0-9a-f]{4})"), 16) if g(r"pid_([0-9a-f]{4})") else None,
        mi=int(mi, 16) if mi else None,
        col=int(col, 16) if col else None,
    )


# ---------- Windows structures ----------
USHORT, UCHAR, ULONG, LONG = ctypes.c_ushort, ctypes.c_ubyte, ctypes.c_ulong, ctypes.c_long


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", USHORT), ("UsagePage", USHORT),
                ("InputReportByteLength", USHORT), ("OutputReportByteLength", USHORT),
                ("FeatureReportByteLength", USHORT), ("Reserved", USHORT * 17),
                ("NumberLinkCollectionNodes", USHORT),
                ("NumberInputButtonCaps", USHORT), ("NumberInputValueCaps", USHORT), ("NumberInputDataIndices", USHORT),
                ("NumberOutputButtonCaps", USHORT), ("NumberOutputValueCaps", USHORT), ("NumberOutputDataIndices", USHORT),
                ("NumberFeatureButtonCaps", USHORT), ("NumberFeatureValueCaps", USHORT), ("NumberFeatureDataIndices", USHORT)]


class _Range(ctypes.Structure):
    _fields_ = [("UsageMin", USHORT), ("UsageMax", USHORT), ("StringMin", USHORT), ("StringMax", USHORT),
                ("DesignatorMin", USHORT), ("DesignatorMax", USHORT), ("DataIndexMin", USHORT), ("DataIndexMax", USHORT)]


class _NotRange(ctypes.Structure):
    _fields_ = [("Usage", USHORT), ("Reserved1", USHORT), ("StringIndex", USHORT), ("Reserved2", USHORT),
                ("DesignatorIndex", USHORT), ("Reserved3", USHORT), ("DataIndex", USHORT), ("Reserved4", USHORT)]


class _U(ctypes.Union):
    _fields_ = [("Range", _Range), ("NotRange", _NotRange)]


class HIDP_BUTTON_CAPS(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("UsagePage", USHORT), ("ReportID", UCHAR), ("IsAlias", UCHAR), ("BitField", USHORT),
                ("LinkCollection", USHORT), ("LinkUsage", USHORT), ("LinkUsagePage", USHORT),
                ("IsRange", UCHAR), ("IsStringRange", UCHAR), ("IsDesignatorRange", UCHAR), ("IsAbsolute", UCHAR),
                ("Reserved", ULONG * 10), ("u", _U)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("UsagePage", USHORT), ("ReportID", UCHAR), ("IsAlias", UCHAR), ("BitField", USHORT),
                ("LinkCollection", USHORT), ("LinkUsage", USHORT), ("LinkUsagePage", USHORT),
                ("IsRange", UCHAR), ("IsStringRange", UCHAR), ("IsDesignatorRange", UCHAR), ("IsAbsolute", UCHAR),
                ("HasNull", UCHAR), ("Reserved", UCHAR), ("BitSize", USHORT), ("ReportCount", USHORT),
                ("Reserved2", USHORT * 5), ("UnitsExp", ULONG), ("Units", ULONG),
                ("LogicalMin", LONG), ("LogicalMax", LONG), ("PhysicalMin", LONG), ("PhysicalMax", LONG),
                ("u", _U)]


assert ctypes.sizeof(HIDP_BUTTON_CAPS) == 72 and ctypes.sizeof(HIDP_VALUE_CAPS) == 72


@dataclass
class CapEntry:
    kind: str            # "button" | "value"
    report_type: str     # input/output/feature
    report_id: int
    usage_page: int
    usage: str           # single usage or range
    bit_size: int | None = None
    report_count: int | None = None


@dataclass
class InterfaceInfo:
    path: str
    interface_number: int | None
    usage_page: int
    usage: int
    manufacturer: str
    product: str
    serial: str
    release: int
    path_fields: dict
    caps_error: str | None = None
    input_len: int | None = None
    output_len: int | None = None
    feature_len: int | None = None
    counts: dict = field(default_factory=dict)
    entries: list[CapEntry] = field(default_factory=list)

    @property
    def report_ids(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for e in self.entries:
            out.setdefault(e.report_type, [])
            if e.report_id not in out[e.report_type]:
                out[e.report_type].append(e.report_id)
        return {k: sorted(v) for k, v in out.items()}


def enumerate_devices() -> list[dict]:
    import hid
    return list(hid.enumerate(VID, PID))   # metadata only; opens nothing for I/O


def _setup_winapi():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hd = ctypes.WinDLL("hid", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    hd.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hd.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
    hd.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hd.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
    hd.HidP_GetCaps.restype = ctypes.c_long
    for fn, st in (("HidP_GetButtonCaps", HIDP_BUTTON_CAPS), ("HidP_GetValueCaps", HIDP_VALUE_CAPS)):
        f = getattr(hd, fn)
        f.argtypes = [ctypes.c_int, ctypes.POINTER(st), ctypes.POINTER(USHORT), ctypes.c_void_p]
        f.restype = ctypes.c_long
    return k32, hd


def _usage_str(c) -> str:
    if c.IsRange:
        return f"0x{c.Range.UsageMin:02X}-0x{c.Range.UsageMax:02X}"
    return f"0x{c.NotRange.Usage:02X}"


def query_caps(path: str, info: InterfaceInfo) -> None:
    """Fill info with HID caps. Query-only handle (access 0): cannot read or write reports."""
    k32, hd = _setup_winapi()
    INVALID = ctypes.c_void_p(-1).value
    h = k32.CreateFileW(path, 0, 0x1 | 0x2, None, 3, 0, None)   # access 0, share R|W, OPEN_EXISTING
    if h is None or h == INVALID:
        info.caps_error = f"CreateFileW(access=0) failed, WinError {ctypes.get_last_error()}"
        return
    try:
        pp = ctypes.c_void_p()
        if not hd.HidD_GetPreparsedData(h, ctypes.byref(pp)):
            info.caps_error = f"HidD_GetPreparsedData failed, WinError {ctypes.get_last_error()}"
            return
        try:
            caps = HIDP_CAPS()
            if hd.HidP_GetCaps(pp, ctypes.byref(caps)) != 0x110000:
                info.caps_error = "HidP_GetCaps failed"
                return
            info.input_len, info.output_len, info.feature_len = (
                caps.InputReportByteLength, caps.OutputReportByteLength, caps.FeatureReportByteLength)
            info.counts = {n: getattr(caps, n) for n, _ in HIDP_CAPS._fields_
                           if n.startswith("Number")}
            for rt, rname in REPORT_TYPES.items():
                for kind, st, fn, cnt in (
                        ("button", HIDP_BUTTON_CAPS, hd.HidP_GetButtonCaps, getattr(caps, f"Number{rname.capitalize()}ButtonCaps")),
                        ("value", HIDP_VALUE_CAPS, hd.HidP_GetValueCaps, getattr(caps, f"Number{rname.capitalize()}ValueCaps"))):
                    if not cnt:
                        continue
                    arr = (st * cnt)()
                    n = USHORT(cnt)
                    if fn(rt, arr, ctypes.byref(n), pp) != 0x110000:
                        continue
                    for c in arr[: n.value]:
                        info.entries.append(CapEntry(
                            kind, rname, c.ReportID, c.UsagePage, _usage_str(c),
                            getattr(c, "BitSize", None), getattr(c, "ReportCount", None)))
        finally:
            hd.HidD_FreePreparsedData(pp)
    finally:
        k32.CloseHandle(h)


def collect() -> list[InterfaceInfo]:
    out = []
    for d in sorted(enumerate_devices(), key=lambda d: d["path"]):
        path = d["path"].decode() if isinstance(d["path"], bytes) else d["path"]
        info = InterfaceInfo(path, d.get("interface_number"), d["usage_page"], d["usage"],
                             d.get("manufacturer_string", ""), d.get("product_string", ""),
                             d.get("serial_number", ""), d.get("release_number", 0), parse_path(path))
        query_caps(path, info)
        out.append(info)
    return out
