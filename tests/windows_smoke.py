"""Runs the real app on Windows without a Nano: tray, autostart, second start.

Meant for the automatic checks. It restores the autostart entry afterwards.
"""
import logging
import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
import desktop
import main
import settings as cfg


def check(name, ok):
    print("ok  " if ok else "FAIL", name, flush=True)
    if not ok:
        sys.exit(1)


logging.basicConfig(level=logging.INFO)
before = desktop.autostart()
desktop.set_autostart(True)
check("autostart registered", desktop.autostart() == desktop.start_command())
check("autostart files exist", all(Path(p).exists() for p in desktop.start_command().split('"')[1:4:2]))
desktop.set_autostart(False)
check("autostart removed", desktop.autostart() is None)
if before:
    desktop.set_autostart(True)

cfg.save = lambda _data, path=None: None
instance = desktop.SingleInstance()
check("first copy", instance.first)
root = tk.Tk()
errors = []
root.report_callback_exception = lambda *e: errors.append(e)
app = main.App(root, cfg.clean({}), hidden=True, instance=instance)


def run(seconds):
    end = time.time() + seconds
    while time.time() < end and not app.closed:
        root.update()
        time.sleep(0.01)


run(2)
check("tray icon is up", app.tray.icon is not None)
check("starts hidden", root.state() == "withdrawn")
second = subprocess.run([sys.executable, str(APP / "main.py")], timeout=30)
run(1)
check("second start exits and shows the first", second.returncode == 0 and root.state() == "normal")
print("    capture:", {p: t.status for p, t in app.captures.items() if t.status != "off"})
app.window_closed()
run(0.5)
check("closing hides to the tray", root.state() == "withdrawn" and not app.closed)
app.tray.requests.put("lights")
run(0.5)
check("tray switches the lights", app.engine.enabled is False and app.on.get() is False)
app.tray.requests.put("quit")
run(3)
check("tray quits", app.closed)
check("no errors in the window", not errors)

# The whole program, started the way Windows starts it, must really end.
whole = subprocess.Popen([sys.executable, "-c", f"""
import sys; sys.path.insert(0, r'{APP}'); sys.argv = ['main.py', '--tray']
import desktop, main, settings, threading
settings.save = lambda _data, path=None: None
desktop.SingleInstance = lambda real=desktop.SingleInstance: real('smoke')
start = main.App.__init__
def begin(self, *a, **k):
    start(self, *a, **k)
    threading.Timer(3, self.tray.requests.put, ['quit']).start()
main.App.__init__ = begin
main.main()
"""])
check("the process ends after Quit", whole.wait(timeout=40) == 0)
sys.stdout.flush()
os._exit(0)
