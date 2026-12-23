"""Windows integration: tray icon, start with Windows, one running copy."""
import logging
import queue
import sys
import threading
from pathlib import Path

log = logging.getLogger(__name__)
NAME = "LegallyDistinctAmbilight"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS = sys.platform == "win32"


# ---- start with Windows ---------------------------------------------------
def start_command():
    """What Windows runs at sign-in: no console, straight to the tray."""
    python = Path(sys.executable).with_name("pythonw.exe")
    return f'"{python}" "{Path(__file__).resolve().with_name("main.py")}" --tray'


def autostart():
    """The command registered for this user, or None."""
    if not WINDOWS:
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except FileNotFoundError:
        return None


def set_autostart(on):
    if not WINDOWS:
        return
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, start_command())
        else:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass


def repair_autostart():
    """The project folder was moved: point Windows at the new place."""
    if autostart() not in (None, start_command()):
        set_autostart(True)


# ---- one running copy -----------------------------------------------------
class SingleInstance:
    """Two copies would fight over the USB port. The second one only asks the
    first to show its window."""

    def __init__(self, name=NAME):
        self.first, self._event = True, None
        if not WINDOWS:
            return
        import ctypes
        from ctypes import wintypes
        self._k32 = k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._event = k32.CreateEventW(None, False, False, f"Local\\{name}-show")
        self.first = ctypes.get_last_error() != 183     # ERROR_ALREADY_EXISTS

    def ask_to_show(self):
        if self._event:
            self._k32.SetEvent(self._event)

    def asked(self):
        """True once after another copy was started."""
        return bool(self._event) and self._k32.WaitForSingleObject(self._event, 0) == 0


# ---- tray -----------------------------------------------------------------
def picture(size=64):
    """The app icon: a dark screen with a coloured glow around it."""
    from PIL import Image, ImageDraw
    big = size * 4
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    u = big / 16
    for box, colour in (((2, 1, 14, 5), "#ff9a3c"), ((2, 11, 14, 15), "#3c7bff"),
                        ((0, 3, 4, 13), "#ff3c6e"), ((12, 3, 16, 13), "#3cffb0")):
        draw.rounded_rectangle([v * u for v in box], radius=1.5 * u, fill=colour)
    draw.rounded_rectangle([2 * u, 3 * u, 14 * u, 13 * u], radius=u, fill="#161412")
    return image.resize((size, size), Image.LANCZOS)


class Tray:
    """Runs in its own thread, so it only puts requests into a queue.
    The window picks them up: tkinter must not be touched from here."""

    def __init__(self, lights_on):
        self.requests = queue.Queue()
        self.icon = None
        self._title = NAME
        try:
            import pystray
            ready = threading.Event()

            def ask(what):
                return lambda *_args: self.requests.put(what)

            def setup(icon):
                icon.visible = True
                ready.set()

            icon = pystray.Icon(NAME, picture(), NAME, pystray.Menu(
                pystray.MenuItem("Open", ask("show"), default=True),
                pystray.MenuItem("Lights on", ask("lights"), checked=lambda _item: lights_on()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", ask("quit"))))
            icon.run_detached(setup)
            if ready.wait(5):
                self.icon = icon
            else:
                log.warning("tray icon did not start")
        except Exception as err:    # the app still works without it
            log.warning("no tray icon: %s", err)

    def update(self, status):
        """Refresh the tooltip and the tick next to "Lights on"."""
        title = f"{NAME}\n{status}"[:120]
        if self.icon and title != self._title:
            self._title = title
            self.icon.title = title

    def refresh_menu(self):
        if self.icon:
            self.icon.update_menu()

    def say(self, text):
        if self.icon:
            try:
                self.icon.notify(text, NAME)
            except Exception as err:
                log.info("no notification: %s", err)

    def close(self):
        if self.icon:
            self.icon.stop()
            self.icon = None
