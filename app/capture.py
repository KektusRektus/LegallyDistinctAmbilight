"""Screen capture. DXGI (fast) on Windows, plain GDI via mss as fallback."""
import logging
import threading
import time

import numpy as np

import colors
import settings as cfg

log = logging.getLogger(__name__)


class DxSource:
    name = "DXGI"

    def __init__(self, device):
        from dxcam import Device, DXCamera, Output
        from dxcam.util.io import enum_dxgi_adapters
        # A graphics device of its own for every monitor: they are used from
        # different threads, and one shared device is not safe for that.
        # Looking adapters up each time also finds a TV switched on later.
        for adapter in enum_dxgi_adapters():
            gpu = Device(adapter)
            for pointer in gpu.enum_outputs():
                output = Output(pointer)
                if output.devicename == device:
                    self.cam = DXCamera(output=output, device=gpu, region=None, output_color="BGRA")
                    return
        raise RuntimeError(f"{device} not found")

    def grab(self):
        return self.cam.grab(copy=False)

    def close(self):
        self.cam.release()


class MssSource:
    name = "GDI"

    def __init__(self, rect):
        import mss
        self.sct = mss.mss()
        self.rect = rect

    def grab(self):
        shot = self.sct.grab(self.rect)
        return np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4)

    def close(self):
        self.sct.close()


def list_monitors():
    """[{device, label, rect}] - device names stay the same between runs."""
    import sys
    if sys.platform != "win32":  # development only
        import mss
        with mss.mss() as sct:
            return [{"device": f"mss{i}", "label": f"{m['width']}x{m['height']}", "rect": dict(m)}
                    for i, m in enumerate(sct.monitors[1:])]
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    user32 = ctypes.WinDLL("user32")
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                               ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(Info)]
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                           proto, wintypes.LPARAM]
    found = []

    def add(handle, _dc, _rect, _param):
        info = Info(cbSize=ctypes.sizeof(Info))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            r = info.rcMonitor
            w, h = r.right - r.left, r.bottom - r.top
            main = ", main" if info.dwFlags & 1 else ""
            found.append({"device": info.szDevice, "label": f"{w}x{h}{main} ({info.szDevice[4:]})",
                          "rect": {"left": r.left, "top": r.top, "width": w, "height": h}})
        return True

    user32.EnumDisplayMonitors(None, None, proto(add), 0)
    return found


def physical_size(monitor):
    """(width, height) in cm as the monitor reports it, or None if implausible."""
    import sys
    if sys.platform != "win32":
        return None
    import ctypes
    gdi32 = ctypes.WinDLL("gdi32")
    gdi32.CreateDCW.restype = ctypes.c_void_p
    gdi32.CreateDCW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
    gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    dc = gdi32.CreateDCW(monitor["device"], None, None, None)
    if not dc:
        return None
    try:
        width, height = gdi32.GetDeviceCaps(dc, 4) / 10, gdi32.GetDeviceCaps(dc, 6) / 10
    finally:
        gdi32.DeleteDC(dc)
    return checked_size(width, height, monitor["rect"])


def checked_size(width, height, rect):
    """Some monitors report nonsense: the shape must match the resolution."""
    if width < 10 or height < 5 or width > 500 or height > 500:
        return None
    shape = (width / height) / (rect["width"] / rect["height"])
    return (width, height) if 0.9 < shape < 1.1 else None


class CaptureThread(threading.Thread):
    """Watches the monitor of one strip."""
    FPS = 60

    def __init__(self, settings, pin):
        super().__init__(daemon=True, name=f"capture-{pin}")
        self.settings, self.pin = settings, pin
        self.colours = None      # (zones, Nx3) from the newest frame
        self.black_since = None  # when the picture went black
        self.bars = (0, 0)
        self.status = "off"
        self.stop = threading.Event()

    @property
    def screen(self):
        """This strip's settings, or None when the monitor was removed."""
        return self.settings["screens"].get(self.pin)

    def _open(self, monitor):
        try:
            return DxSource(monitor["device"])
        except Exception as err:
            log.warning("%s: DXGI capture unavailable (%s), using GDI", self.pin, err)
            return MssSource(monitor["rect"])

    def _say(self, status):
        if status != self.status:
            log.info("%s: %s", self.pin, status)
            self.status = status

    def run(self):
        while not self.stop.is_set():
            if not cfg.zones_of(self.screen):
                self.status = "off"
                self.colours = None
                self.stop.wait(0.2)
                continue
            source = None
            try:
                wanted = (self.screen or cfg.SCREEN)["monitor"]
                monitor = next((m for m in list_monitors() if m["device"] == wanted), None)
                if monitor is None:
                    self._say("monitor is off or unplugged")
                    self.stop.wait(2)
                    continue
                source = self._open(monitor)
                self._say(f"{monitor['label']} via {source.name}")
                self._loop(source, wanted)
            except Exception as err:  # lock screen, UAC, resolution change, ...
                self._say(f"paused: {err}")
                self.stop.wait(1)
            finally:
                self.colours = self.black_since = None
                if source:
                    try:
                        source.close()
                    except Exception:
                        log.debug("close failed", exc_info=True)

    def _loop(self, source, wanted):
        bars = colors.BlackBars()
        small = view = done = None
        history = []
        checked = time.perf_counter()
        while not self.stop.is_set():
            start = time.perf_counter()
            screen, s = self.screen, self.settings
            zones = cfg.zones_of(screen)
            if not zones or screen["monitor"] != wanted:
                return
            if start - checked > 3:     # unplugged monitors do not always raise
                checked = start
                if all(m["device"] != wanted for m in list_monitors()):
                    return
            frame = source.grab()
            if frame is not None:  # None = nothing on screen changed
                small = colors.shrink(frame).copy()
                if not colors.is_black(small):
                    self.black_since = None
                elif self.black_since is None:
                    self.black_since = start
            # Skip the maths while neither the picture nor the settings change.
            setup = (zones, s["depth"], s["skip_bars"])
            if small is not None and (frame is not None or bars.settling or setup != done):
                view = bars.crop(small) if s["skip_bars"] else small
                fresh = colors.sample(view, zones, s["depth"])
                if done is None or zones != done[0]:
                    history = []
                done = setup
                self.bars = tuple(bars.bars) if s["skip_bars"] else (0, 0)
            if done:
                history = history[-2:] + [fresh]
                # Median of three: one odd frame alone can never get through.
                self.colours = (zones, np.median(history, axis=0).astype(np.float32))
            time.sleep(max(0.001, 1 / self.FPS - (time.perf_counter() - start)))
