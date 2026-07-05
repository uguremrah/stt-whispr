"""Capture-device pinning + WASAPI device-change notifications (PLAN D3).

D3 is the soul of this project. The predecessor degraded because a Bluetooth earbud
endpoint dropped off the device list and the app SILENTLY fell back to the laptop
far-field mic array -- audio dramatically worse for ASR. So here:

  * The capture device is PINNED by a case-insensitive substring match against WASAPI
    capture endpoint friendly names (default "JBL WAVE BEAM"). Never "current default".
  * Enumeration is done FRESH on every call (never cached at import): the JBL Bluetooth
    endpoint power-cycles off the list constantly (gotcha #2), so a cached list lies.
  * An IMMNotificationClient subscription re-evaluates pinned-device presence on every
    device event and fires explicit DeviceLost / DeviceRestored callbacks.
  * If the pinned device is absent/inactive, callers raise/report LOUDLY. There is no
    silent fallback anywhere in this module.

Enumeration + notifications use pycaw/comtypes (the real WASAPI COM API: IMMDeviceEnumerator
+ IMMNotificationClient). Actual capture uses sounddevice/PortAudio's WASAPI host API; the
two are bridged by matching the endpoint friendly name to the PortAudio device name.

No emoji anywhere in this file (project convention for .py).
"""
from dataclasses import dataclass

import comtypes
import sounddevice as sd
from pycaw.api.mmdeviceapi import IMMNotificationClient
from pycaw.constants import DEVICE_STATE, EDataFlow
from pycaw.utils import AudioUtilities


@dataclass
class Endpoint:
    id: str
    name: str
    state: str          # "Active" | "Disabled" | "NotPresent" | "Unplugged"
    is_active: bool
    matches_pin: bool


def enumerate_capture_endpoints(device_match=None):
    """Return all WASAPI capture endpoints, FRESH (never cached). D3/gotcha #2.

    device_match (if given) flags which endpoints match the pin.
    """
    comtypes.CoInitialize()
    out = []
    devices = AudioUtilities.GetAllDevices(
        EDataFlow.eCapture.value, DEVICE_STATE.MASK_ALL.value
    )
    for d in devices:
        try:
            name = d.FriendlyName
        except Exception:
            name = None
        name = name or "(unknown)"
        state = getattr(d.state, "name", str(d.state))
        matches = bool(device_match) and device_match.lower() in name.lower()
        out.append(
            Endpoint(
                id=d.id,
                name=name,
                state=state,
                is_active=(state == "Active"),
                matches_pin=matches,
            )
        )
    return out


def find_pinned_endpoint(device_match):
    """Return the pinned endpoint, preferring an ACTIVE match. D3.

    Returns the best matching Endpoint (active preferred; if a match exists but is
    not active it is returned with is_active=False so the caller can report "present
    but not active"), or None if nothing matches the pin at all.
    """
    matches = [e for e in enumerate_capture_endpoints(device_match) if e.matches_pin]
    if not matches:
        return None
    for e in matches:
        if e.is_active:
            return e
    return matches[0]


def _refresh_portaudio():
    """Force PortAudio to re-scan devices so hotplugged endpoints appear. gotcha #2."""
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


def resolve_capture_device(device_match):
    """Map the pinned endpoint to a sounddevice input index for capture.

    Returns (index, name, native_samplerate) preferring the WASAPI host API, or None
    if no input device matches the pin. Enumeration is refreshed first (gotcha #2).
    """
    _refresh_portaudio()
    try:
        hostapis = sd.query_hostapis()
        devices = sd.query_devices()
    except Exception:
        return None

    wasapi_first = []
    other = []
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) <= 0:
            continue
        name = dev.get("name", "")
        if device_match.lower() not in name.lower():
            continue
        row = (idx, name, float(dev.get("default_samplerate", 16000)))
        hostapi_name = hostapis[dev["hostapi"]]["name"] if dev.get("hostapi") is not None else ""
        if "WASAPI" in hostapi_name:
            wasapi_first.append(row)
        else:
            other.append(row)
    if wasapi_first:
        return wasapi_first[0]
    if other:
        return other[0]
    return None


class _NotificationClient(comtypes.COMObject):
    """IMMNotificationClient server: forwards every device event to a callback.

    Methods carry the COM `this` pointer as the first arg after self and must return
    an HRESULT (0 == S_OK). We do not act on the event details here -- any event just
    triggers a fresh re-evaluation of pinned-device presence in the owner.
    """

    _com_interfaces_ = [IMMNotificationClient]

    def __init__(self, on_change):
        self._on_change = on_change
        super().__init__()

    def _fire(self, device_id):
        try:
            self._on_change(device_id)
        except Exception:
            pass  # never let a callback exception propagate into COM

    def OnDeviceStateChanged(self, this, pwstrDeviceId, dwNewState):
        self._fire(pwstrDeviceId)
        return 0

    def OnDeviceAdded(self, this, pwstrDeviceId):
        self._fire(pwstrDeviceId)
        return 0

    def OnDeviceRemoved(self, this, pwstrDeviceId):
        self._fire(pwstrDeviceId)
        return 0

    def OnDefaultDeviceChanged(self, this, flow, role, pwstrDefaultDeviceId):
        self._fire(pwstrDefaultDeviceId)
        return 0

    def OnPropertyValueChanged(self, this, pwstrDeviceId, key):
        return 0


class DeviceMonitor:
    """Subscribe to WASAPI device events and report pinned-device loss/restore (D3).

    On any device event we re-evaluate whether the pinned device is currently an ACTIVE
    capture endpoint and fire on_lost / on_restored on a transition. Re-evaluation
    (rather than matching the event's device id) is robust to the Bluetooth endpoint
    reappearing under a fresh id. device_lost stays latched True once a loss is seen,
    so a caller can fail a recording that spanned a dropout even if it recovered.
    """

    def __init__(self, device_match, on_lost=None, on_restored=None):
        self._device_match = device_match
        self._on_lost = on_lost
        self._on_restored = on_restored
        self._present = None
        self._lost_flag = False
        self._enum = None
        self._client = None

    def _is_pinned_active(self):
        ep = find_pinned_endpoint(self._device_match)
        return bool(ep and ep.is_active)

    def start(self):
        comtypes.CoInitialize()
        self._present = self._is_pinned_active()
        self._enum = AudioUtilities.GetDeviceEnumerator()
        self._client = _NotificationClient(self._on_change)
        self._enum.RegisterEndpointNotificationCallback(self._client)
        return self

    def _on_change(self, _device_id):
        now = self._is_pinned_active()
        if self._present is None:
            self._present = now
            return
        if self._present and not now:
            self._present = False
            self._lost_flag = True
            if self._on_lost:
                self._on_lost()
        elif (not self._present) and now:
            self._present = True
            if self._on_restored:
                self._on_restored()

    @property
    def present(self):
        return bool(self._present)

    @property
    def device_lost(self):
        return self._lost_flag

    def stop(self):
        if self._enum is not None and self._client is not None:
            try:
                self._enum.UnregisterEndpointNotificationCallback(self._client)
            except Exception:
                pass
        self._enum = None
        self._client = None
