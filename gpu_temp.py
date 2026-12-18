"""Read up to two physical GPU temperatures via Windows D3DKMT (no downloads)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

KMTQAITYPE_ADAPTERADDRESS = 6
KMTQAITYPE_ADAPTERPERFDATA = 62
STATUS_SUCCESS = 0
INVALID_BUS = 0xFFFFFFFF
INVALID_DEVICE = 0xFFFF


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", ctypes.c_long)]


class _ADAPTERINFO(ctypes.Structure):
    _fields_ = [
        ("hAdapter", wintypes.UINT),
        ("AdapterLuid", _LUID),
        ("NumOfSources", wintypes.UINT),
        ("bPresentMoveRegionsPreferred", wintypes.BOOL),
    ]


class _ENUMADAPTERS2(ctypes.Structure):
    _fields_ = [
        ("NumAdapters", wintypes.ULONG),
        ("pAdapters", ctypes.POINTER(_ADAPTERINFO)),
    ]


class _QUERYADAPTERINFO(ctypes.Structure):
    _fields_ = [
        ("hAdapter", wintypes.UINT),
        ("Type", wintypes.UINT),
        ("pPrivateDriverData", ctypes.c_void_p),
        ("PrivateDriverDataSize", wintypes.UINT),
    ]


class _ADAPTERADDRESS(ctypes.Structure):
    _fields_ = [
        ("BusNumber", wintypes.UINT),
        ("DeviceNumber", wintypes.UINT),
        ("FunctionNumber", wintypes.UINT),
    ]


class _ADAPTER_PERFDATA(ctypes.Structure):
    _fields_ = [
        ("PhysicalAdapterIndex", wintypes.UINT),
        ("MemoryFrequency", ctypes.c_ulonglong),
        ("MaxMemoryFrequency", ctypes.c_ulonglong),
        ("MaxMemoryFrequencyOC", ctypes.c_ulonglong),
        ("MemoryBandwidth", ctypes.c_ulonglong),
        ("PCIEBandwidth", ctypes.c_ulonglong),
        ("FanRPM", wintypes.ULONG),
        ("Power", wintypes.ULONG),
        ("Temperature", wintypes.ULONG),
        ("PowerStateOverride", ctypes.c_ubyte),
    ]


_GDI32 = None


def _api():
    global _GDI32
    if _GDI32 is not None:
        return _GDI32
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi.D3DKMTEnumAdapters2.argtypes = [ctypes.POINTER(_ENUMADAPTERS2)]
    gdi.D3DKMTEnumAdapters2.restype = ctypes.c_long
    gdi.D3DKMTQueryAdapterInfo.argtypes = [ctypes.POINTER(_QUERYADAPTERINFO)]
    gdi.D3DKMTQueryAdapterInfo.restype = ctypes.c_long
    gdi.D3DKMTCloseAdapter.argtypes = [wintypes.UINT]
    gdi.D3DKMTCloseAdapter.restype = ctypes.c_long
    _GDI32 = gdi
    return gdi


def _deci_to_celsius(value) -> int:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        return 0
    if raw <= 0 or raw > 1500:
        return 0
    return int((raw + 5) // 10)


def _slot_temperatures(values) -> tuple[int, int]:
    temps = [_deci_to_celsius(v) for v in list(values)[:2]]
    while len(temps) < 2:
        temps.append(0)
    return temps[0], temps[1]


def _query_address(gdi, handle):
    data = _ADAPTERADDRESS()
    qi = _QUERYADAPTERINFO(handle, KMTQAITYPE_ADAPTERADDRESS, ctypes.addressof(data), ctypes.sizeof(data))
    status = gdi.D3DKMTQueryAdapterInfo(ctypes.byref(qi))
    if status != STATUS_SUCCESS:
        return None
    return data.BusNumber, data.DeviceNumber, data.FunctionNumber


def _query_perf(gdi, handle):
    data = _ADAPTER_PERFDATA()
    qi = _QUERYADAPTERINFO(handle, KMTQAITYPE_ADAPTERPERFDATA, ctypes.addressof(data), ctypes.sizeof(data))
    status = gdi.D3DKMTQueryAdapterInfo(ctypes.byref(qi))
    if status != STATUS_SUCCESS:
        return 0
    return int(data.Temperature)


def read_gpu_temperatures() -> tuple[int, int]:
    """Return (GPU0, GPU1) in degrees Celsius; absent/disabled GPUs are 0."""
    try:
        gdi = _api()
    except (AttributeError, OSError):
        return 0, 0

    enum = _ENUMADAPTERS2(0, None)
    try:
        status = gdi.D3DKMTEnumAdapters2(ctypes.byref(enum))
        count = int(enum.NumAdapters)
        if status != STATUS_SUCCESS or count <= 0:
            return 0, 0
        adapters = (_ADAPTERINFO * count)()
        enum.pAdapters = adapters
        status = gdi.D3DKMTEnumAdapters2(ctypes.byref(enum))
        if status != STATUS_SUCCESS:
            return 0, 0
        actual = min(int(enum.NumAdapters), count)
        values = []
        for index in range(actual):
            handle = int(adapters[index].hAdapter)
            if not handle:
                continue
            try:
                addr = _query_address(gdi, handle)
                if addr is None:
                    continue
                bus, device, _function = addr
                if bus == INVALID_BUS or device == INVALID_DEVICE:
                    continue  # virtual/software adapter
                values.append(_query_perf(gdi, handle))
            finally:
                try:
                    gdi.D3DKMTCloseAdapter(handle)
                except Exception:
                    pass
        return _slot_temperatures(values)
    except Exception:
        return 0, 0
