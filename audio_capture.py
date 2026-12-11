import ctypes
from ctypes import wintypes
import logging
import queue
import sys
import threading
import time
import numpy as np
import pyaudiowpatch as pyaudio

log = logging.getLogger("LiveTranslate.Audio")

DEVICE_CHECK_INTERVAL = 2.0  # seconds (fallback poll alongside Core Audio callbacks)
HOTPLUG_DEBOUNCE_SEC = 0.35  # coalesce bursty Windows PnP/Core Audio events
STREAM_RETRY_MIN_SEC = 1.0
STREAM_RETRY_MAX_SEC = 3.0

# ---------------------------------------------------------------------------
# Windows Core Audio (MMDevice API) helpers via pure ctypes
# ---------------------------------------------------------------------------
# PortAudio maintains a process-global initialization refcount, so constructing
# a second PyAudio() while self._pa is alive does NOT re-enumerate WASAPI
# endpoints. Querying Windows IMMDeviceEnumerator directly bypasses PortAudio's
# cache and IMMNotificationClient gives instant push notifications on hotplug
# (including unplugging and re-plugging the same device into the same port).

_E_RENDER = 0
_E_CAPTURE = 1
_E_CONSOLE = 0
_E_MULTIMEDIA = 1
_DEVICE_STATE_ACTIVE = 0x00000001
_STGM_READ = 0x00000000
_VT_LPWSTR = 31
_COINIT_MULTITHREADED = 0x0
_CLSCTX_ALL = 0x17
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_E_NOINTERFACE = -2147467262  # 0x80004002
_E_POINTER = -2147467261  # 0x80004003


if sys.platform == "win32":
    # Use a private WinDLL handle (not oledll) so non-fatal COM HRESULTs like
    # RPC_E_CHANGED_MODE on Qt's STA thread or ERROR_NOT_FOUND return as c_long
    # instead of raising OSError before we inspect them.
    _ole32 = ctypes.WinDLL("ole32")

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text: str):
            parts = text.strip("{}").split("-")
            d4 = bytes.fromhex(parts[3] + parts[4])
            return cls(
                int(parts[0], 16),
                int(parts[1], 16),
                int(parts[2], 16),
                (ctypes.c_ubyte * 8)(*d4),
            )

    class _PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]

    class _PROPVARIANT(ctypes.Structure):
        # 24 bytes on x64 (vt + 3 WORDs + two pointers), 16 bytes on x86
        _fields_ = [
            ("vt", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
            ("wReserved2", wintypes.WORD),
            ("wReserved3", wintypes.WORD),
            ("pwszVal", ctypes.c_void_p),
            ("pad", ctypes.c_void_p),
        ]

    _CLSID_MMDeviceEnumerator = _GUID.from_str(
        "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    )
    _IID_IMMDeviceEnumerator = _GUID.from_str(
        "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    )
    _IID_IUnknown = _GUID.from_str("{00000000-0000-0000-C000-000000000046}")
    _IID_IMMNotificationClient = _GUID.from_str(
        "{7991EEC9-7E89-4D85-8390-6C703CEC60C0}"
    )
    _PKEY_Device_FriendlyName = _PROPERTYKEY(
        _GUID.from_str("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14
    )

    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None
    _ole32.PropVariantClear.argtypes = [ctypes.POINTER(_PROPVARIANT)]
    _ole32.PropVariantClear.restype = ctypes.c_long

    _QI_FUNC = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )
    _ADDREF_FUNC = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    _RELEASE_FUNC = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    _STATE_FUNC = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD
    )
    _DEV_FUNC = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.LPCWSTR
    )
    _DEFAULT_FUNC = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPCWSTR,
    )
    _PROP_FUNC = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.LPCWSTR, _PROPERTYKEY
    )

    class _IMMNotificationClientVTable(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", _QI_FUNC),
            ("AddRef", _ADDREF_FUNC),
            ("Release", _RELEASE_FUNC),
            ("OnDeviceStateChanged", _STATE_FUNC),
            ("OnDeviceAdded", _DEV_FUNC),
            ("OnDeviceRemoved", _DEV_FUNC),
            ("OnDefaultDeviceChanged", _DEFAULT_FUNC),
            ("OnPropertyValueChanged", _PROP_FUNC),
        ]

    class _IMMNotificationClient(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(_IMMNotificationClientVTable))]


def _vtable_call(com_ptr, index, restype, *argtypes):
    vtable = ctypes.cast(
        com_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    func_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return func_type(vtable[index])


def _com_release(com_ptr):
    if com_ptr and com_ptr.value:
        _vtable_call(com_ptr, 2, wintypes.ULONG)(com_ptr)
        com_ptr.value = None


def _com_init_mta():
    """Initialize COM on the current thread; returns (ok, should_uninit)."""
    hr = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
    if hr in (0, 1):  # S_OK, S_FALSE
        return True, True
    if hr == _RPC_E_CHANGED_MODE:
        # Thread already initialized COM (e.g. Qt STA thread); still usable.
        return True, False
    return False, False


def _create_mmdevice_enumerator():
    enum_ptr = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(
        ctypes.byref(_CLSID_MMDeviceEnumerator),
        None,
        _CLSCTX_ALL,
        ctypes.byref(_IID_IMMDeviceEnumerator),
        ctypes.byref(enum_ptr),
    )
    if hr < 0 or not enum_ptr.value:
        return None
    return enum_ptr


def _read_endpoint_info(dev_ptr):
    """Extract (endpoint_id, friendly_name) from an IMMDevice pointer."""
    pwstr_id = ctypes.c_void_p()
    dev_id = None
    hr = _vtable_call(
        dev_ptr, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
    )(dev_ptr, ctypes.byref(pwstr_id))
    if hr >= 0 and pwstr_id.value:
        dev_id = ctypes.wstring_at(pwstr_id.value)
        _ole32.CoTaskMemFree(pwstr_id)

    prop_store = ctypes.c_void_p()
    name = None
    hr = _vtable_call(
        dev_ptr, 4, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)
    )(dev_ptr, _STGM_READ, ctypes.byref(prop_store))
    if hr >= 0 and prop_store.value:
        try:
            pv = _PROPVARIANT()
            hr = _vtable_call(
                prop_store,
                5,
                ctypes.c_long,
                ctypes.POINTER(_PROPERTYKEY),
                ctypes.POINTER(_PROPVARIANT),
            )(prop_store, ctypes.byref(_PKEY_Device_FriendlyName), ctypes.byref(pv))
            if hr >= 0 and pv.vt == _VT_LPWSTR and pv.pwszVal:
                name = ctypes.wstring_at(pv.pwszVal)
            _ole32.PropVariantClear(ctypes.byref(pv))
        finally:
            _com_release(prop_store)
    return dev_id, name


def query_default_endpoint(flow: int = _E_RENDER):
    """Query live Windows default endpoint (endpoint_id, friendly_name) without PortAudio cache."""
    if sys.platform != "win32":
        return None, None
    ok, should_uninit = _com_init_mta()
    if not ok:
        return None, None
    try:
        enum_ptr = _create_mmdevice_enumerator()
        if enum_ptr is None:
            return None, None
        try:
            dev_ptr = ctypes.c_void_p()
            hr = _vtable_call(
                enum_ptr,
                4,
                ctypes.c_long,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
            )(enum_ptr, flow, _E_CONSOLE, ctypes.byref(dev_ptr))
            if hr < 0 or not dev_ptr.value:
                return None, None
            try:
                return _read_endpoint_info(dev_ptr)
            finally:
                _com_release(dev_ptr)
        finally:
            _com_release(enum_ptr)
    except Exception as e:
        log.debug(f"Core Audio default endpoint query failed: {e}")
        return None, None
    finally:
        if should_uninit:
            _ole32.CoUninitialize()


def list_active_endpoints(flow: int = _E_RENDER):
    """Query live active Windows endpoints [(endpoint_id, friendly_name), ...] without PortAudio."""
    if sys.platform != "win32":
        return None
    ok, should_uninit = _com_init_mta()
    if not ok:
        return None
    try:
        enum_ptr = _create_mmdevice_enumerator()
        if enum_ptr is None:
            return None
        try:
            col_ptr = ctypes.c_void_p()
            hr = _vtable_call(
                enum_ptr,
                3,
                ctypes.c_long,
                wintypes.UINT,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
            )(enum_ptr, flow, _DEVICE_STATE_ACTIVE, ctypes.byref(col_ptr))
            if hr < 0 or not col_ptr.value:
                return []
            try:
                count = wintypes.UINT()
                hr = _vtable_call(
                    col_ptr, 3, ctypes.c_long, ctypes.POINTER(wintypes.UINT)
                )(col_ptr, ctypes.byref(count))
                if hr < 0:
                    return []
                results = []
                for idx in range(count.value):
                    dev_ptr = ctypes.c_void_p()
                    hr = _vtable_call(
                        col_ptr,
                        4,
                        ctypes.c_long,
                        wintypes.UINT,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(col_ptr, idx, ctypes.byref(dev_ptr))
                    if hr >= 0 and dev_ptr.value:
                        try:
                            dev_id, name = _read_endpoint_info(dev_ptr)
                            if name:
                                results.append((dev_id, name))
                        finally:
                            _com_release(dev_ptr)
                return results
            finally:
                _com_release(col_ptr)
        finally:
            _com_release(enum_ptr)
    except Exception as e:
        log.debug(f"Core Audio endpoint enumeration failed: {e}")
        return None
    finally:
        if should_uninit:
            _ole32.CoUninitialize()


class _AudioDeviceNotificationMonitor:
    """Subscribes to Windows IMMNotificationClient events on the calling thread."""

    def __init__(
        self,
        on_default_changed=None,
        on_device_state_changed=None,
        on_device_added=None,
        on_device_removed=None,
    ):
        self._on_default_changed = on_default_changed
        self._on_device_state_changed = on_device_state_changed
        self._on_device_added = on_device_added
        self._on_device_removed = on_device_removed
        self._should_uninit = False
        self._enum_ptr = None
        self._registered = False
        self._refcount = 1
        self._callbacks = None
        self._vtable = None
        self._client = None

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        ok, should_uninit = _com_init_mta()
        if not ok:
            return False
        self._should_uninit = should_uninit
        try:
            enum_ptr = _create_mmdevice_enumerator()
            if enum_ptr is None:
                self.stop()
                return False
            self._enum_ptr = enum_ptr

            iid_unknown = bytes(_IID_IUnknown)
            iid_client = bytes(_IID_IMMNotificationClient)

            def _qi(this, riid, ppv):
                try:
                    if not ppv:
                        return _E_POINTER
                    g = bytes(riid.contents)
                    if g in (iid_unknown, iid_client):
                        ppv[0] = this
                        self._refcount += 1
                        return 0
                    ppv[0] = 0
                    return _E_NOINTERFACE
                except Exception:
                    return _E_NOINTERFACE

            def _addref(this):
                self._refcount += 1
                return self._refcount

            def _release(this):
                self._refcount = max(0, self._refcount - 1)
                return self._refcount

            def _on_state(this, pwstr_id, new_state):
                try:
                    if self._on_device_state_changed:
                        self._on_device_state_changed(pwstr_id, int(new_state))
                except Exception:
                    pass
                return 0

            def _on_added(this, pwstr_id):
                try:
                    if self._on_device_added:
                        self._on_device_added(pwstr_id)
                except Exception:
                    pass
                return 0

            def _on_removed(this, pwstr_id):
                try:
                    if self._on_device_removed:
                        self._on_device_removed(pwstr_id)
                except Exception:
                    pass
                return 0

            def _on_default(this, flow, role, pwstr_id):
                try:
                    if self._on_default_changed:
                        self._on_default_changed(int(flow), int(role), pwstr_id)
                except Exception:
                    pass
                return 0

            def _on_prop(this, pwstr_id, key):
                return 0

            # Hold strong references until stop() finishes unregistering.
            self._callbacks = (
                _QI_FUNC(_qi),
                _ADDREF_FUNC(_addref),
                _RELEASE_FUNC(_release),
                _STATE_FUNC(_on_state),
                _DEV_FUNC(_on_added),
                _DEV_FUNC(_on_removed),
                _DEFAULT_FUNC(_on_default),
                _PROP_FUNC(_on_prop),
            )
            self._vtable = _IMMNotificationClientVTable(*self._callbacks)
            self._client = _IMMNotificationClient(ctypes.pointer(self._vtable))

            hr = _vtable_call(
                self._enum_ptr, 6, ctypes.c_long, ctypes.c_void_p
            )(self._enum_ptr, ctypes.byref(self._client))
            if hr < 0:
                log.warning(
                    f"Failed to register Core Audio hotplug monitor: hr=0x{hr & 0xFFFFFFFF:08x}"
                )
                self.stop()
                return False
            self._registered = True
            log.debug("Core Audio hotplug notification monitor registered")
            return True
        except Exception as e:
            log.warning(f"Core Audio hotplug monitor init failed: {e}")
            self.stop()
            return False

    def stop(self):
        if self._enum_ptr is not None:
            if self._registered and self._client is not None:
                try:
                    _vtable_call(
                        self._enum_ptr, 7, ctypes.c_long, ctypes.c_void_p
                    )(self._enum_ptr, ctypes.byref(self._client))
                except Exception:
                    pass
                self._registered = False
            try:
                _com_release(self._enum_ptr)
            except Exception:
                pass
            self._enum_ptr = None
        self._client = None
        self._vtable = None
        self._callbacks = None
        if self._should_uninit:
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass
            self._should_uninit = False


def list_output_devices():
    """Return live list of active WASAPI output device names."""
    endpoints = list_active_endpoints(_E_RENDER)
    if endpoints is not None:
        return [name for _, name in endpoints]

    pa = pyaudio.PyAudio()
    devices = []
    try:
        wasapi_idx = None
        for i in range(pa.get_host_api_count()):
            info = pa.get_host_api_info_by_index(i)
            if "WASAPI" in info["name"]:
                wasapi_idx = info["index"]
                break
        if wasapi_idx is not None:
            for i in range(pa.get_device_count()):
                dev = pa.get_device_info_by_index(i)
                if (
                    dev["hostApi"] == wasapi_idx
                    and dev["maxOutputChannels"] > 0
                    and not dev.get("isLoopbackDevice", False)
                ):
                    devices.append(dev["name"])
    finally:
        pa.terminate()
    return devices


def list_input_devices():
    """Return live list of active WASAPI input (microphone) device names."""
    endpoints = list_active_endpoints(_E_CAPTURE)
    if endpoints is not None:
        return [name for _, name in endpoints]

    pa = pyaudio.PyAudio()
    devices = []
    try:
        wasapi_idx = None
        for i in range(pa.get_host_api_count()):
            info = pa.get_host_api_info_by_index(i)
            if "WASAPI" in info["name"]:
                wasapi_idx = info["index"]
                break
        if wasapi_idx is not None:
            for i in range(pa.get_device_count()):
                dev = pa.get_device_info_by_index(i)
                if (
                    dev["hostApi"] == wasapi_idx
                    and dev["maxInputChannels"] > 0
                    and not dev.get("isLoopbackDevice", False)
                ):
                    devices.append(dev["name"])
    finally:
        pa.terminate()
    return devices


def _strip_loopback_suffix(name: str | None) -> str | None:
    if not name:
        return name
    suffix = " [Loopback]"
    if name.endswith(suffix):
        return name[: -len(suffix)]
    return name


class AudioCapture:
    """Capture system audio via WASAPI loopback using pyaudiowpatch."""

    def __init__(self, device=None, sample_rate=16000, chunk_duration=0.5):
        self.sample_rate = sample_rate
        self.chunk_duration = chunk_duration
        self.audio_queue = queue.Queue(maxsize=100)
        self._stream = None
        self._running = False
        self._device_name = device
        self._pa = None
        self._read_thread = None
        self._native_channels = 2
        self._native_rate = 44100
        self._current_device_name = None
        self._current_output_name = None
        self._current_endpoint_id = None
        self._matched_requested_device = True
        self._loopback_disabled = False
        self._lock = threading.Lock()
        self._restart_event = threading.Event()
        # Hotplug debounce state (updated from COM callback thread)
        self._hotplug_lock = threading.Lock()
        self._hotplug_loopback_due = None
        self._hotplug_mic_due = None
        self._hotplug_reason = ""
        # Microphone input
        self._mic_device_name = None
        self._mic_stream = None
        self._mic_native_rate = 44100
        self._mic_native_channels = 1
        self._mic_current_device_name = None
        self._mic_endpoint_id = None
        self._mic_restart_event = threading.Event()
        self._mic_buf = np.array([], dtype=np.float32)

    def _ensure_pa(self):
        if self._pa is None:
            self._pa = pyaudio.PyAudio()
        return self._pa

    def _terminate_pa(self):
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def _drain_audio_queue(self):
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                break

    def _get_wasapi_info(self):
        pa = self._ensure_pa()
        for i in range(pa.get_host_api_count()):
            info = pa.get_host_api_info_by_index(i)
            if "WASAPI" in info["name"]:
                return info
        return None

    @staticmethod
    def _query_current_default():
        """Query the live system default render output name (bypasses PortAudio cache)."""
        _, name = query_default_endpoint(_E_RENDER)
        return name

    @staticmethod
    def _resolve_endpoint_id(flow: int, device_name: str | None, prefer_default: bool = False):
        if prefer_default:
            default_id, default_name = query_default_endpoint(flow)
            if default_id and (not device_name or default_name == device_name):
                return default_id
        if device_name:
            endpoints = list_active_endpoints(flow)
            if endpoints:
                for dev_id, name in endpoints:
                    if name == device_name:
                        return dev_id
                for dev_id, name in endpoints:
                    if device_name in name or name in device_name:
                        return dev_id
        return None

    def _find_loopback_device(self):
        """Find WASAPI loopback device for the target or default output."""
        pa = self._ensure_pa()
        wasapi_info = self._get_wasapi_info()
        if wasapi_info is None:
            raise RuntimeError("WASAPI host API not found")

        default_output_idx = wasapi_info.get("defaultOutputDevice", -1)
        default_output_name = None
        if default_output_idx >= 0:
            default_output = pa.get_device_info_by_index(default_output_idx)
            default_output_name = default_output["name"]
            log.info(f"Default output: {default_output_name}")

        if self._device_name is None:
            self._matched_requested_device = True
            # Prefer pyaudiowpatch's direct default-loopback lookup when available
            if hasattr(pa, "get_default_wasapi_loopback"):
                try:
                    return pa.get_default_wasapi_loopback()
                except Exception as e:
                    log.debug(f"get_default_wasapi_loopback fallback: {e}")
            target_name = default_output_name
        else:
            target_name = self._device_name

        loopbacks = []
        for i in range(pa.get_device_count()):
            dev = pa.get_device_info_by_index(i)
            if dev["hostApi"] == wasapi_info["index"] and dev.get(
                "isLoopbackDevice", False
            ):
                loopbacks.append(dev)

        if target_name:
            expected_exact = f"{target_name} [Loopback]"
            for dev in loopbacks:
                if dev["name"] == expected_exact or dev["name"] == target_name:
                    self._matched_requested_device = True
                    return dev
            for dev in loopbacks:
                if target_name in dev["name"]:
                    self._matched_requested_device = True
                    return dev

        # Fallback: any loopback device
        if loopbacks:
            if self._device_name is not None:
                self._matched_requested_device = False
                log.warning(
                    f"Requested output device '{self._device_name}' not found; "
                    f"temporarily using '{loopbacks[0]['name']}'"
                )
            return loopbacks[0]

        for i in range(pa.get_device_count()):
            dev = pa.get_device_info_by_index(i)
            if dev.get("isLoopbackDevice", False):
                if self._device_name is not None:
                    self._matched_requested_device = False
                return dev

        raise RuntimeError("No WASAPI loopback device found")

    def _open_stream(self):
        """Open stream for current target/default loopback device."""
        pa = self._ensure_pa()
        loopback_dev = self._find_loopback_device()
        self._native_channels = loopback_dev["maxInputChannels"]
        self._native_rate = int(loopback_dev["defaultSampleRate"])
        self._current_device_name = loopback_dev["name"]
        self._current_output_name = _strip_loopback_suffix(loopback_dev["name"])
        self._current_endpoint_id = self._resolve_endpoint_id(
            _E_RENDER,
            self._current_output_name,
            prefer_default=(self._device_name is None),
        )

        log.info(f"Loopback device: {loopback_dev['name']}")
        log.info(
            f"Native: {self._native_rate}Hz, {self._native_channels}ch -> {self.sample_rate}Hz mono"
        )

        native_chunk = int(self._native_rate * self.chunk_duration)

        self._stream = pa.open(
            format=pyaudio.paFloat32,
            channels=self._native_channels,
            rate=self._native_rate,
            input=True,
            input_device_index=loopback_dev["index"],
            frames_per_buffer=native_chunk,
        )

    def _close_stream(self):
        if self._stream:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _find_mic_device(self):
        """Find WASAPI input device matching _mic_device_name, or system default."""
        pa = self._ensure_pa()
        wasapi_info = self._get_wasapi_info()
        if wasapi_info is None:
            raise RuntimeError("WASAPI host API not found")
        if self._mic_device_name in ("__default__", "default"):
            default_idx = wasapi_info.get("defaultInputDevice", -1)
            if default_idx < 0:
                raise RuntimeError("No default WASAPI input device available")
            dev = pa.get_device_info_by_index(default_idx)
            if dev["maxInputChannels"] > 0:
                return dev
            raise RuntimeError("Default input device has no input channels")
        for i in range(pa.get_device_count()):
            dev = pa.get_device_info_by_index(i)
            if (
                dev["hostApi"] == wasapi_info["index"]
                and dev["maxInputChannels"] > 0
                and not dev.get("isLoopbackDevice", False)
                and dev["name"] == self._mic_device_name
            ):
                return dev
        raise RuntimeError(f"Mic device not found: {self._mic_device_name}")

    def _open_mic_stream(self):
        """Open microphone input stream."""
        pa = self._ensure_pa()
        dev = self._find_mic_device()
        self._mic_native_channels = dev["maxInputChannels"]
        self._mic_native_rate = int(dev["defaultSampleRate"])
        self._mic_current_device_name = dev["name"]
        self._mic_endpoint_id = self._resolve_endpoint_id(
            _E_CAPTURE,
            dev["name"],
            prefer_default=(self._mic_device_name in ("__default__", "default")),
        )
        native_chunk = int(self._mic_native_rate * self.chunk_duration)
        log.info(
            f"Mic device: {dev['name']} ({self._mic_native_rate}Hz, {self._mic_native_channels}ch)"
        )
        self._mic_stream = pa.open(
            format=pyaudio.paFloat32,
            channels=self._mic_native_channels,
            rate=self._mic_native_rate,
            input=True,
            input_device_index=dev["index"],
            frames_per_buffer=native_chunk,
        )

    def _close_mic_stream(self):
        if self._mic_stream:
            try:
                self._mic_stream.stop_stream()
                self._mic_stream.close()
            except Exception:
                pass
            self._mic_stream = None

    def set_mic_device(self, device_name):
        """Change mic device at runtime. None = disabled."""
        if device_name == self._mic_device_name:
            return
        log.info(f"Mic device changed: {self._mic_device_name} -> {device_name}")
        self._mic_device_name = device_name
        if self._running:
            self._mic_restart_event.set()

    def set_device(self, device_name):
        """Change capture device at runtime. None = system default, '__disabled__' = off."""
        if device_name == self._device_name:
            return
        log.info(f"Audio device changed: {self._device_name} -> {device_name}")
        self._device_name = device_name
        self._loopback_disabled = device_name == "__disabled__"
        if self._running:
            self._restart_event.set()

    def _resample_to_mono(self, data, native_channels, native_rate):
        """Convert raw bytes to mono float32 at self.sample_rate."""
        audio = np.frombuffer(data, dtype=np.float32)
        if native_channels > 1:
            audio = audio.reshape(-1, native_channels).mean(axis=1)
        if native_rate != self.sample_rate:
            ratio = self.sample_rate / native_rate
            n_out = int(len(audio) * ratio)
            indices = np.arange(n_out) / ratio
            indices = np.clip(indices, 0, len(audio) - 1)
            idx_floor = indices.astype(np.int64)
            idx_ceil = np.minimum(idx_floor + 1, len(audio) - 1)
            frac = (indices - idx_floor).astype(np.float32)
            audio = audio[idx_floor] * (1 - frac) + audio[idx_ceil] * frac
        return audio

    def _schedule_hotplug_restart(
        self, loopback: bool = False, mic: bool = False, reason: str = ""
    ):
        due = time.monotonic() + HOTPLUG_DEBOUNCE_SEC
        with self._hotplug_lock:
            if loopback:
                self._hotplug_loopback_due = due
            if mic:
                self._hotplug_mic_due = due
            if reason:
                self._hotplug_reason = reason

    def _on_core_audio_default_changed(self, flow: int, role: int, device_id: str | None):
        if role not in (_E_CONSOLE, _E_MULTIMEDIA):
            return
        if flow == _E_RENDER and not self._loopback_disabled and self._device_name is None:
            self._schedule_hotplug_restart(
                loopback=True, reason="system default output changed"
            )
        elif flow == _E_CAPTURE and self._mic_device_name in ("__default__", "default"):
            self._schedule_hotplug_restart(
                mic=True, reason="system default input changed"
            )

    def _on_core_audio_device_state_changed(self, device_id: str | None, new_state: int):
        if not device_id:
            return
        need_loopback = False
        need_mic = False
        if not self._loopback_disabled:
            if device_id == self._current_endpoint_id:
                # Current captured endpoint was unplugged, disabled, or re-activated
                # (handles unplug + re-plug into the same USB port with same name/ID).
                need_loopback = True
            elif new_state == _DEVICE_STATE_ACTIVE and (
                self._stream is None or not self._matched_requested_device
            ):
                need_loopback = True
        if self._mic_device_name:
            if device_id == self._mic_endpoint_id or (
                new_state == _DEVICE_STATE_ACTIVE and self._mic_stream is None
            ):
                need_mic = True
        if need_loopback or need_mic:
            self._schedule_hotplug_restart(
                loopback=need_loopback,
                mic=need_mic,
                reason=f"audio endpoint state changed (state={new_state})",
            )

    def _on_core_audio_device_added(self, device_id: str | None):
        if not device_id:
            return
        need_loopback = not self._loopback_disabled and (
            self._stream is None or not self._matched_requested_device
        )
        need_mic = bool(self._mic_device_name) and self._mic_stream is None
        if need_loopback or need_mic:
            self._schedule_hotplug_restart(
                loopback=need_loopback,
                mic=need_mic,
                reason="audio endpoint added",
            )

    def _on_core_audio_device_removed(self, device_id: str | None):
        if not device_id:
            return
        need_loopback = (
            not self._loopback_disabled and device_id == self._current_endpoint_id
        )
        need_mic = bool(self._mic_device_name) and device_id == self._mic_endpoint_id
        if need_loopback or need_mic:
            self._schedule_hotplug_restart(
                loopback=need_loopback,
                mic=need_mic,
                reason="active audio endpoint removed",
            )

    def _restart_stream(self, reason: str = ""):
        """Close streams, re-initialize PortAudio to refresh WASAPI endpoints, and reopen."""
        if reason:
            log.info(f"Restarting audio capture ({reason})...")
        with self._lock:
            self._close_stream()
            self._close_mic_stream()
            self._mic_buf = np.array([], dtype=np.float32)
            self._drain_audio_queue()
            self._current_device_name = None
            self._current_output_name = None
            self._current_endpoint_id = None
            self._mic_current_device_name = None
            self._mic_endpoint_id = None
            self._terminate_pa()
            self._pa = pyaudio.PyAudio()
            if not self._loopback_disabled:
                self._open_stream()
            else:
                log.info("Loopback disabled (mic-only mode)")
            # Re-open mic if active
            if self._mic_device_name:
                try:
                    self._open_mic_stream()
                except Exception as e:
                    log.warning(f"Failed to re-open mic after restart: {e}")

    def _check_devices_fallback(self):
        """Periodic Core Audio check as belt-and-suspenders alongside push notifications."""
        if not self._loopback_disabled:
            if self._device_name is None:
                cur_id, cur_name = query_default_endpoint(_E_RENDER)
                if cur_id or cur_name:
                    changed = False
                    if self._current_endpoint_id and cur_id:
                        changed = cur_id != self._current_endpoint_id
                    elif self._current_output_name and cur_name:
                        changed = cur_name != self._current_output_name
                    if changed:
                        log.info(
                            f"System default output changed: "
                            f"{self._current_output_name} -> {cur_name}"
                        )
                        return "default output changed"
            elif not self._matched_requested_device:
                endpoints = list_active_endpoints(_E_RENDER)
                if endpoints and any(
                    name == self._device_name for _, name in endpoints
                ):
                    log.info(
                        f"Requested output device reconnected: {self._device_name}"
                    )
                    return "requested output reconnected"

        if self._mic_device_name in ("__default__", "default"):
            mic_id, mic_name = query_default_endpoint(_E_CAPTURE)
            if mic_id or mic_name:
                if self._mic_stream is None:
                    return "default input available"
                if self._mic_endpoint_id and mic_id and mic_id != self._mic_endpoint_id:
                    log.info(
                        f"System default input changed: "
                        f"{self._mic_current_device_name} -> {mic_name}"
                    )
                    return "default input changed"
        return None

    def _read_loop(self):
        """Synchronous read loop in a background thread."""
        last_device_check = time.monotonic()
        retry_backoff = STREAM_RETRY_MIN_SEC
        next_retry_at = 0.0

        monitor = _AudioDeviceNotificationMonitor(
            on_default_changed=self._on_core_audio_default_changed,
            on_device_state_changed=self._on_core_audio_device_state_changed,
            on_device_added=self._on_core_audio_device_added,
            on_device_removed=self._on_core_audio_device_removed,
        )
        monitor.start()

        try:
            while self._running:
                now = time.monotonic()

                # 1. Handle explicit loopback device change request
                if self._restart_event.is_set():
                    self._restart_event.clear()
                    with self._hotplug_lock:
                        self._hotplug_loopback_due = None
                        self._hotplug_mic_due = None
                    try:
                        self._restart_stream("device selection changed")
                        retry_backoff = STREAM_RETRY_MIN_SEC
                        next_retry_at = 0.0
                        log.info(
                            f"Audio capture restarted on: {self._current_device_name}"
                        )
                    except Exception as e:
                        log.error(f"Restart after device change failed: {e}")
                        next_retry_at = time.monotonic() + retry_backoff
                        retry_backoff = min(retry_backoff * 1.5, STREAM_RETRY_MAX_SEC)
                    continue

                # 2. Handle debounced Core Audio hotplug events
                hotplug_reason = None
                with self._hotplug_lock:
                    lb_ready = (
                        self._hotplug_loopback_due is not None
                        and now >= self._hotplug_loopback_due
                    )
                    mic_ready = (
                        self._hotplug_mic_due is not None
                        and now >= self._hotplug_mic_due
                    )
                    if lb_ready or mic_ready:
                        hotplug_reason = self._hotplug_reason or "audio device hotplug"
                        self._hotplug_loopback_due = None
                        self._hotplug_mic_due = None
                        self._hotplug_reason = ""
                if hotplug_reason is not None:
                    try:
                        self._restart_stream(hotplug_reason)
                        retry_backoff = STREAM_RETRY_MIN_SEC
                        next_retry_at = 0.0
                        log.info(
                            f"Audio capture restarted on: {self._current_device_name}"
                        )
                    except Exception as e:
                        log.warning(
                            f"Hotplug restart failed ({hotplug_reason}), will retry: {e}"
                        )
                        next_retry_at = time.monotonic() + retry_backoff
                        retry_backoff = min(retry_backoff * 1.5, STREAM_RETRY_MAX_SEC)
                    continue

                # 3. Handle explicit mic device change
                if self._mic_restart_event.is_set():
                    self._mic_restart_event.clear()
                    with self._lock:
                        self._close_mic_stream()
                        self._mic_buf = np.array([], dtype=np.float32)
                        self._mic_current_device_name = None
                        self._mic_endpoint_id = None
                    if self._mic_device_name:
                        try:
                            with self._lock:
                                self._open_mic_stream()
                            log.info(f"Mic stream opened: {self._mic_current_device_name}")
                        except Exception:
                            # Newly plugged mic may not be in PortAudio's cached list yet;
                            # re-initialize PortAudio cleanly to pick it up.
                            try:
                                self._restart_stream("mic device refresh")
                                log.info(
                                    f"Audio capture restarted with mic: {self._mic_current_device_name}"
                                )
                            except Exception as e:
                                log.error(f"Failed to open mic: {e}")
                    else:
                        log.info("Mic disabled")

                # 4. Automatic recovery if loopback stream is missing (e.g. transient hotplug failure)
                if (
                    not self._loopback_disabled
                    and self._stream is None
                    and now >= next_retry_at
                ):
                    try:
                        self._restart_stream("stream recovery")
                        retry_backoff = STREAM_RETRY_MIN_SEC
                        next_retry_at = 0.0
                        log.info(
                            f"Audio capture recovered on: {self._current_device_name}"
                        )
                    except Exception as e:
                        log.debug(f"Stream recovery attempt failed: {e}")
                        next_retry_at = time.monotonic() + retry_backoff
                        retry_backoff = min(retry_backoff * 1.5, STREAM_RETRY_MAX_SEC)
                    continue

                # 5. Periodic Core Audio check (fallback in case a notification was missed)
                if now - last_device_check > DEVICE_CHECK_INTERVAL:
                    last_device_check = now
                    try:
                        reason = self._check_devices_fallback()
                        if reason:
                            self._restart_stream(reason)
                            retry_backoff = STREAM_RETRY_MIN_SEC
                            next_retry_at = 0.0
                            log.info(
                                f"Audio capture restarted on: {self._current_device_name}"
                            )
                            continue
                    except Exception as e:
                        log.warning(f"Device check error: {e}")
                        next_retry_at = time.monotonic() + retry_backoff
                        retry_backoff = min(retry_backoff * 1.5, STREAM_RETRY_MAX_SEC)

                # 6. Read loopback chunk or generate silence for mic-only mode
                loopback_audio = None
                if self._loopback_disabled:
                    time.sleep(self.chunk_duration)
                    n_samples = int(self.sample_rate * self.chunk_duration)
                    loopback_audio = np.zeros(n_samples, dtype=np.float32)
                else:
                    native_chunk = int(self._native_rate * self.chunk_duration)
                    try:
                        data = None
                        with self._lock:
                            if not self._stream:
                                time.sleep(0.05)
                                continue
                            if (
                                not self._stream.is_active()
                                or self._stream.is_stopped()
                            ):
                                raise OSError(
                                    "WASAPI loopback stream is no longer active"
                                )
                            avail = self._stream.get_read_available()
                            if avail < 0:
                                raise OSError(
                                    f"WASAPI loopback stream error (avail={avail})"
                                )
                            if avail >= native_chunk:
                                data = self._stream.read(
                                    native_chunk, exception_on_overflow=False
                                )
                        if data is not None:
                            loopback_audio = self._resample_to_mono(
                                data, self._native_channels, self._native_rate
                            )
                    except Exception as e:
                        if self._restart_event.is_set():
                            continue
                        log.warning(f"Read error (device may have changed): {e}")
                        try:
                            time.sleep(HOTPLUG_DEBOUNCE_SEC)
                            self._restart_stream("read error recovery")
                            retry_backoff = STREAM_RETRY_MIN_SEC
                            next_retry_at = 0.0
                            log.info(
                                f"Stream restarted after read error on: {self._current_device_name}"
                            )
                        except Exception as re:
                            log.error(f"Restart failed, will retry: {re}")
                            next_retry_at = time.monotonic() + retry_backoff
                            retry_backoff = min(
                                retry_backoff * 1.5, STREAM_RETRY_MAX_SEC
                            )
                        continue

                # 7. Drain all available mic data into buffer
                if self._mic_stream:
                    try:
                        with self._lock:
                            if self._mic_stream:
                                if (
                                    not self._mic_stream.is_active()
                                    or self._mic_stream.is_stopped()
                                ):
                                    raise OSError("Mic stream is no longer active")
                                avail = self._mic_stream.get_read_available()
                                if avail < 0:
                                    raise OSError(f"Mic stream error (avail={avail})")
                                mic_data = (
                                    self._mic_stream.read(
                                        avail, exception_on_overflow=False
                                    )
                                    if avail > 0
                                    else None
                                )
                            else:
                                mic_data = None
                        if mic_data is not None:
                            mic_16k = self._resample_to_mono(
                                mic_data,
                                self._mic_native_channels,
                                self._mic_native_rate,
                            )
                            self._mic_buf = np.concatenate([self._mic_buf, mic_16k])
                    except Exception as e:
                        log.warning(f"Mic read error (will recover): {e}")
                        with self._lock:
                            self._close_mic_stream()
                        self._schedule_hotplug_restart(
                            mic=True, reason="mic read error recovery"
                        )

                if loopback_audio is None:
                    time.sleep(0.005)
                    continue

                # Mix: take matching length from mic buffer
                audio = loopback_audio
                mic_rms = None
                if len(self._mic_buf) > 0:
                    n = len(loopback_audio)
                    if len(self._mic_buf) >= n:
                        mic_chunk = self._mic_buf[:n]
                        self._mic_buf = self._mic_buf[n:]
                    else:
                        mic_chunk = np.zeros(n, dtype=np.float32)
                        mic_chunk[: len(self._mic_buf)] = self._mic_buf
                        self._mic_buf = np.array([], dtype=np.float32)
                    mic_rms = float(np.sqrt(np.mean(mic_chunk**2)))
                    audio = loopback_audio + mic_chunk

                try:
                    self.audio_queue.put_nowait((audio, mic_rms))
                except queue.Full:
                    self.audio_queue.get_nowait()
                    self.audio_queue.put_nowait((audio, mic_rms))
        finally:
            monitor.stop()

    def start(self):
        self._loopback_disabled = self._device_name == "__disabled__"
        self._ensure_pa()
        if not self._loopback_disabled:
            try:
                self._open_stream()
            except Exception as e:
                log.warning(
                    f"Initial audio stream open failed (will auto-recover when device is available): {e}"
                )
        else:
            log.info("Loopback disabled (mic-only mode)")
        if self._mic_device_name:
            try:
                self._open_mic_stream()
            except Exception as e:
                log.warning(f"Failed to open mic on start: {e}")
        self._running = True
        self._read_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._read_thread.start()
        log.info("Audio capture started")

    def stop(self):
        self._running = False
        if self._read_thread:
            self._read_thread.join(timeout=3)
            self._read_thread = None
        with self._lock:
            self._close_stream()
            self._close_mic_stream()
            self._terminate_pa()
        log.info("Audio capture stopped")

    def get_audio(self, timeout=1.0):
        try:
            return self.audio_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def __del__(self):
        self._terminate_pa()
