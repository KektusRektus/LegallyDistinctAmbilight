"""LegallyDistinctAmbilight - control window. Run with run.bat."""
import logging
import logging.handlers
import os
import queue
import sys
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

import capture
import colors
import desktop
import settings as cfg
from audio import AudioThread
from engine import Engine
from link import Link, ports

BG, PANEL, TEXT, DIM, ACCENT = "#1b1a17", "#262420", "#eadfca", "#9a917f", "#ff9a3c"
SIDE_LABELS = {"top": "Top", "right": "Right", "bottom": "Bottom", "left": "Left"}


def to_screen(rgb):
    """Linear light to a #rrggbb the monitor shows correctly."""
    return "#%02x%02x%02x" % tuple(int(round(255 * float(c) ** (1 / 2.2))) for c in rgb)


class App:
    def __init__(self, root, settings, hidden=False, instance=None):
        self.root, self.s = root, settings
        self.monitors = capture.list_monitors()
        self._first_start()
        self.pin = next(iter(settings["screens"]), None)    # monitor being edited
        self.captures = {pin: capture.CaptureThread(settings, pin) for pin in cfg.OUTPUTS}
        self.audio = AudioThread(settings)
        self.link = Link()
        self.engine = Engine(settings, self.captures, self.audio, self.link)
        self.save_job = None
        self.ticks = 0
        self.test_zone = tk.IntVar(value=1)
        self._style()
        root.title("LegallyDistinctAmbilight")
        root.configure(bg=BG)
        try:
            from PIL import ImageTk
            self._icon = ImageTk.PhotoImage(desktop.picture())
            root.iconphoto(True, self._icon)
        except ImportError:
            logging.warning("Pillow is missing, no window icon")
        self._build()
        for thread in (*self.captures.values(), self.audio, self.link, self.engine):
            thread.start()
        # Started by Windows, nobody is there to press Connect.
        if settings["port"] and (settings["auto_connect"] or hidden):
            self.link.port = settings["port"]
        self.instance = instance
        self.tray = desktop.Tray(lambda: self.engine.enabled)
        root.protocol("WM_DELETE_WINDOW", self.window_closed)
        if hidden and self.tray.icon:
            root.withdraw()
        else:
            self.show()
        self.closed = False
        self.poll()
        self.refresh()

    # ---- look -----------------------------------------------------------
    def _style(self):
        st = ttk.Style()
        st.theme_use("clam")
        st.configure(".", background=PANEL, foreground=TEXT, fieldbackground=BG,
                     bordercolor="#3a372f", lightcolor=PANEL, darkcolor=PANEL,
                     troughcolor=BG, arrowcolor=TEXT, font=("Segoe UI", 10))
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", padding=(14, 6), background=BG, foreground=DIM)
        st.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", ACCENT)])
        st.configure("TButton", padding=(10, 5), background="#3a372f")
        st.map("TButton", background=[("active", "#4a463c")])
        st.map("TCheckbutton", background=[("active", PANEL)])
        st.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", TEXT)],
               selectbackground=[("readonly", BG)], selectforeground=[("readonly", TEXT)])
        st.configure("Dim.TLabel", foreground=DIM)
        for option, value in (("background", BG), ("foreground", TEXT),
                              ("selectBackground", ACCENT), ("selectForeground", BG)):
            self.root.option_add(f"*TCombobox*Listbox.{option}", value)

    # ---- monitors --------------------------------------------------------
    def _first_start(self):
        """Without any settings yet: one entry for every monitor in Windows."""
        if not self.s["screens"]:
            for pin, monitor in zip(cfg.OUTPUTS, self.monitors):
                self.s["screens"][pin] = self._new_screen(monitor)

    def _new_screen(self, monitor=None):
        screen = cfg.clean_screen({})
        if monitor:
            screen["monitor"] = monitor["device"]
            size = capture.physical_size(monitor)
            if size:
                screen["width_cm"], screen["height_cm"] = size
        return screen

    def title(self, pin):
        return self.s["screens"][pin]["name"] or pin

    def screen_changed(self, **values):
        # A new dict every time: other threads never see half a change.
        pin = self.pin
        self.changed("screens", {**self.s["screens"], pin: {**self.s["screens"][pin], **values}})

    def add_monitor(self):
        screens = self.s["screens"]
        pin = next((p for p in cfg.OUTPUTS if p not in screens), None)
        if pin:
            taken = {sc["monitor"] for sc in screens.values()}
            free = next((m for m in self.monitors if m["device"] not in taken), None)
            self._store({**screens, pin: self._new_screen(free)})
            self.select(pin)

    def remove_monitor(self):
        if messagebox.askyesno("Remove monitor", f"Remove {self.title(self.pin)} and its LED layout?"):
            left = {p: sc for p, sc in self.s["screens"].items() if p != self.pin}
            self._store(left)
            self.select(next(iter(left), None))

    def move_to_pin(self, pin):
        screens = dict(self.s["screens"])
        screens[pin] = screens.pop(self.pin)
        self._store(screens)
        self.select(pin)

    def _store(self, screens):
        self.changed("screens", {p: screens[p] for p in cfg.OUTPUTS if p in screens})

    def select(self, pin):
        self.pin = pin
        self.test(None)
        self.test_zone.set(1)
        for child in self.strip_tab.winfo_children():
            child.destroy()
        self._strip()

    # ---- small builders -------------------------------------------------
    def changed(self, key, value):
        self.s[key] = value
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(800, self.save)

    def save(self):
        self.save_job = None
        try:
            cfg.save(self.s)
        except OSError as err:
            logging.warning("could not save settings: %s", err)

    def row(self, tab, label):
        r = tab.grid_size()[1]
        ttk.Label(tab, text=label).grid(row=r, column=0, sticky="w", padx=(14, 10), pady=5)
        box = ttk.Frame(tab)
        box.grid(row=r, column=1, sticky="ew", padx=(0, 14), pady=5)
        tab.columnconfigure(1, weight=1)
        return box

    def slider(self, tab, label, key, show="{:.0%}"):
        box = self.row(tab, label)
        lo, hi = cfg.RANGES[key]
        kind = type(cfg.DEFAULTS[key])
        value = ttk.Label(box, width=8, anchor="e", text=show.format(self.s[key]))
        value.pack(side="right")

        def moved(text):
            v = kind(round(float(text), 3))
            value.config(text=show.format(v))
            self.changed(key, v)

        scale = ttk.Scale(box, from_=lo, to=hi, value=self.s[key], command=moved)
        scale.pack(side="left", fill="x", expand=True)
        return scale

    def choice(self, tab, label, key, values):
        box = self.row(tab, label)
        combo = ttk.Combobox(box, values=values, state="readonly")
        combo.set(self.s[key])
        combo.pack(fill="x")
        combo.bind("<<ComboboxSelected>>", lambda _e: self.changed(key, combo.get()))

    def check(self, tab, label, key):
        var = tk.BooleanVar(value=self.s[key])
        box = self.row(tab, "")
        ttk.Checkbutton(box, text=label, variable=var,
                        command=lambda: self.changed(key, var.get())).pack(anchor="w")

    def note(self, tab, text):
        box = self.row(tab, "")
        ttk.Label(box, text=text, style="Dim.TLabel", wraplength=360, justify="left").pack(anchor="w")

    # ---- window ---------------------------------------------------------
    def _build(self):
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", padx=14, pady=(12, 6))
        self.on = tk.BooleanVar(value=True)
        ttk.Style().configure("On.TCheckbutton", background=BG, font=("Segoe UI", 11, "bold"))
        ttk.Style().map("On.TCheckbutton", background=[("active", BG)])
        ttk.Checkbutton(top, text="Lights on", variable=self.on, style="On.TCheckbutton",
                        command=lambda: self.lights(self.on.get())).pack(side="left")
        self.port_status = tk.Label(top, bg=BG, fg=DIM, font=("Segoe UI", 10))
        self.port_status.pack(side="right")
        self.canvas = tk.Canvas(self.root, width=520, height=300, bg="#0c0b0a", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=14, pady=6)
        self.canvas.bind("<Button-1>", self._clicked)
        book = self.book = ttk.Notebook(self.root)
        book.pack(fill="x", padx=14, pady=6)
        tabs = {}
        for name in ("Lights", "Sound", "Monitors", "Colour", "Connection", "App"):
            tabs[name] = ttk.Frame(book, padding=(0, 8))
            if name == "Monitors":
                self.strip_tab = tabs[name]
            book.add(tabs[name], text=name)
        self._lights(tabs["Lights"])
        self._sound(tabs["Sound"])
        self._strip()
        self._colour(tabs["Colour"])
        self._connection(tabs["Connection"])
        self._app(tabs["App"])
        self.info = tk.Label(self.root, bg=BG, fg=DIM, anchor="w", justify="left", font=("Segoe UI", 9))
        self.info.pack(fill="x", padx=14, pady=(0, 10))
        book.bind("<<NotebookTabChanged>>", lambda _e: self.test(None))

    def _lights(self, tab):
        self.choice(tab, "Mode", "mode", cfg.MODES)
        self.slider(tab, "Brightness", "brightness")
        self.slider(tab, "Smoothing", "smoothing", "{:.2f} s")
        self.slider(tab, "Edge depth", "depth")
        self.check(tab, "Ignore black cinema bars", "skip_bars")
        self.check(tab, "Soften sudden flashes", "soft_flashes")
        self.choice(tab, "If the picture is black", "when_black", cfg.WHEN_BLACK)
        box = self.row(tab, "Pulse / static colour")
        swatch = tk.Button(box, bg=self.s["colour"], width=8, relief="flat", cursor="hand2")

        def pick():
            colour = colorchooser.askcolor(self.s["colour"], title="Colour")[1]
            if colour:
                swatch.config(bg=colour)
                self.changed("colour", colour)

        swatch.config(command=pick)
        swatch.pack(anchor="w")

    def _sound(self, tab):
        self.slider(tab, "Sensitivity", "sensitivity")
        self.slider(tab, "Bass punch", "bass_punch")
        self.slider(tab, "Bass goes up to", "bass_hz", "{:.0f} Hz")
        self.slider(tab, "Fade after a beat", "sound_release", "{:.2f} s")
        self.check(tab, "Limit fast flashing (max 3 per second)", "limit_flashing")
        self.sound_status = ttk.Label(self.row(tab, "Source"), style="Dim.TLabel", wraplength=360)
        self.sound_status.pack(anchor="w")

    def spin(self, box, value, lo, hi, changed, step=1, width=5):
        """Number box that only reports valid numbers."""
        text = tk.StringVar(value=f"{value:g}")

        def typed(*_args):
            try:
                number = float(text.get().replace(",", "."))
            except ValueError:
                return
            if lo <= number <= hi:
                changed(number)

        text.trace_add("write", typed)
        field = ttk.Spinbox(box, from_=lo, to=hi, increment=step, width=width, textvariable=text)
        field.pack(side="left", padx=(0, 6))
        self._keep.append(text)     # tk drops variables nobody holds on to
        return text

    def _dim(self, box, text, gap=10):
        ttk.Label(box, text=text, style="Dim.TLabel").pack(side="left", padx=(0, gap))

    def _strip(self):
        tab, self._keep = self.strip_tab, []
        screens = self.s["screens"]
        box = self.row(tab, "Monitor")
        chosen = tk.StringVar(value=self.pin or "")
        self._keep.append(chosen)
        for pin in screens:
            ttk.Radiobutton(box, text=self.title(pin)[:10], value=pin, variable=chosen,
                            command=lambda pin=pin: self.select(pin)).pack(side="left", padx=(0, 10))
        remove = ttk.Button(box, text="Remove", command=self.remove_monitor)
        remove.pack(side="right")
        add = ttk.Button(box, text="Add", command=self.add_monitor)
        add.pack(side="right", padx=6)
        if len(screens) >= len(cfg.OUTPUTS):
            add.state(["disabled"])
        if self.pin is None:
            remove.state(["disabled"])
            self.note(tab, "Add your first monitor. Every monitor gets its own strip and Nano pin.")
            return
        self._identity(tab, screens[self.pin])
        self._size(tab, screens[self.pin])
        self._wiring(tab, screens[self.pin])

    def _identity(self, tab, screen):
        box = self.row(tab, "Name")
        name = tk.StringVar(value=screen["name"])
        self._keep.append(name)
        name.trace_add("write", lambda *_a: self.screen_changed(name=name.get()[:24]))
        ttk.Entry(box, textvariable=name, width=16).pack(side="left", padx=(0, 14))
        self._dim(box, "Nano pin", 6)
        free = [p for p in cfg.OUTPUTS if p == self.pin or p not in self.s["screens"]]
        pins = ttk.Combobox(box, values=free, state="readonly", width=4)
        pins.set(self.pin)
        pins.pack(side="left")
        pins.bind("<<ComboboxSelected>>", lambda _e: self.move_to_pin(pins.get()))
        on = tk.BooleanVar(value=screen["on"])
        self._keep.append(on)
        ttk.Checkbutton(box, text="On", variable=on,
                        command=lambda: self.screen_changed(on=on.get())).pack(side="right")

        box = self.row(tab, "Shows picture of")
        combo = ttk.Combobox(box, state="readonly")
        found = []      # exactly what the list shows

        def rescan():
            found[:] = self.monitors = capture.list_monitors()
            combo.config(values=[m["label"] for m in found])
            now = self.s["screens"][self.pin]["monitor"]
            match = [i for i, m in enumerate(found) if m["device"] == now]
            combo.current(match[0]) if match else combo.set("monitor is off or unplugged")

        ttk.Button(box, text="Rescan", command=rescan).pack(side="right", padx=(8, 0))
        combo.pack(side="left", fill="x", expand=True)
        rescan()
        combo.bind("<<ComboboxSelected>>",
                   lambda _e: self.screen_changed(monitor=found[combo.current()]["device"]))

    def _size(self, tab, screen):
        box = self.row(tab, "Screen size")
        w, h = screen["width_cm"], screen["height_cm"]

        def from_diagonal(inches):
            rect = next((m["rect"] for m in self.monitors
                         if m["device"] == self.s["screens"][self.pin]["monitor"]), None)
            aspect = rect["width"] / rect["height"] if rect else 16 / 9
            new_w, new_h = colors.panel_size(inches, aspect)
            width.set(f"{new_w:g}")
            height.set(f"{new_h:g}")

        diagonal = round((w * w + h * h) ** 0.5 / 2.54, 1)
        self.spin(box, diagonal, 5, 150, from_diagonal, 0.5)
        self._dim(box, "inch  =", 10)
        width = self.spin(box, w, 0, 500, lambda v: self.screen_changed(width_cm=v), 0.5)
        self._dim(box, "x", 6)
        height = self.spin(box, h, 0, 500, lambda v: self.screen_changed(height_cm=v), 0.5)
        self._dim(box, "cm", 0)

        def detect():
            monitor = next((m for m in self.monitors
                            if m["device"] == self.s["screens"][self.pin]["monitor"]), None)
            size = capture.physical_size(monitor) if monitor else None
            if size:
                self.screen_changed(width_cm=size[0], height_cm=size[1])
                self.select(self.pin)
            else:
                messagebox.showinfo("Screen size", "This monitor does not report a usable size. "
                                                   "Type the diagonal instead.")

        ttk.Button(box, text="Detect", command=detect).pack(side="right")

        box = self.row(tab, "LED strip")
        self.spin(box, screen["leds_per_m"], *cfg.SCREEN_RANGES["leds_per_m"],
                  lambda v: self.screen_changed(leds_per_m=int(v)))
        self._dim(box, "LEDs per metre", 14)
        self.spin(box, screen["leds_per_zone"], *cfg.SCREEN_RANGES["leds_per_zone"],
                  lambda v: self.screen_changed(leds_per_zone=int(v)), width=3)
        self._dim(box, "LEDs per zone", 0)

    def fitting(self, side):
        screen = self.s["screens"][self.pin]
        length = screen["width_cm" if side in ("top", "bottom") else "height_cm"]
        return min(cfg.MAX_PER_SIDE, colors.zones_that_fit(length, screen["leds_per_m"],
                                                           screen["leds_per_zone"]))

    def _wiring(self, tab, screen):
        box = self.row(tab, "Zones per side")
        fields = {}
        for side in colors.SIDES:
            has = tk.BooleanVar(value=screen["counts"][side] > 0)
            self._keep.append(has)

            def ticked(side=side, has=has):
                fields[side].set(str(max(1, self.fitting(side)) if has.get() else 0))

            ttk.Checkbutton(box, text=SIDE_LABELS[side], variable=has, command=ticked).pack(side="left")
            fields[side] = self.spin(box, screen["counts"][side], 0, cfg.MAX_PER_SIDE,
                                     lambda v, side=side, has=has: self._count(side, int(v), has), width=4)

        def calculate():
            sides = [s for s in colors.SIDES if self.s["screens"][self.pin]["counts"][s]]
            if not self.s["screens"][self.pin]["width_cm"]:
                messagebox.showinfo("Zones", "Enter the screen size first.")
            elif not sides:
                messagebox.showinfo("Zones", "Tick the sides that have LEDs first.")
            for side in sides:
                if self.fitting(side):
                    fields[side].set(str(self.fitting(side)))

        box = self.row(tab, "")
        ttk.Button(box, text="Calculate from size", command=calculate).pack(side="left", padx=(0, 10))
        self._dim(box, "for the ticked sides", 0)

        box = self.row(tab, "Strip starts at")
        corner = ttk.Combobox(box, values=colors.CORNERS, state="readonly", width=14)
        corner.set(screen["corner"])
        corner.pack(side="left")
        corner.bind("<<ComboboxSelected>>", lambda _e: self.screen_changed(corner=corner.get()))
        clockwise = tk.BooleanVar(value=screen["clockwise"])
        self._keep.append(clockwise)
        ttk.Checkbutton(box, text="Clockwise (from the front)", variable=clockwise,
                        command=lambda: self.screen_changed(clockwise=clockwise.get())
                        ).pack(side="left", padx=14)

        box = self.row(tab, "Strip brightness")
        value = ttk.Label(box, width=8, anchor="e", text=f"{screen['level']:.0%}")
        value.pack(side="right")

        def moved(text):
            level = round(float(text), 3)
            value.config(text=f"{level:.0%}")
            self.screen_changed(level=level)

        ttk.Scale(box, from_=0, to=1, value=screen["level"], command=moved).pack(
            side="left", fill="x", expand=True)

        box = self.row(tab, "LED test")
        ttk.Button(box, text="<", width=3, command=lambda: self.walk(-1)).pack(side="left")
        ttk.Label(box, textvariable=self.test_zone, width=4, anchor="center").pack(side="left")
        ttk.Button(box, text=">", width=3, command=lambda: self.walk(1)).pack(side="left")
        ttk.Button(box, text="Stop", command=lambda: self.test(None)).pack(side="left", padx=8)
        self._dim(box, "must match the preview", 0)

    def _count(self, side, number, has):
        has.set(number > 0)
        counts = self.s["screens"][self.pin]["counts"]
        self.screen_changed(counts={**counts, side: number})

    def _colour(self, tab):
        self.choice(tab, "Colour order", "order", colors.ORDERS)
        box = self.row(tab, "Colour test")
        for name, rgb in (("Red", (1, 0, 0)), ("Green", (0, 1, 0)), ("Blue", (0, 0, 1)),
                          ("White", (1, 1, 1))):
            ttk.Button(box, text=name, width=6,
                       command=lambda rgb=rgb: self.test(("fill", rgb))).pack(side="left", padx=(0, 4))
        ttk.Button(box, text="Stop", width=6, command=lambda: self.test(None)).pack(side="left")
        self.choice(tab, "LED timing", "timing", cfg.TIMINGS)
        self.note(tab, "Always white, dark or garbage? Press Red, then try the other timings. "
                       "Change the order until Red is red, Green is green and Blue is blue.")
        self.slider(tab, "Saturation", "saturation")
        self.slider(tab, "Red level", "gain_r")
        self.slider(tab, "Green level", "gain_g")
        self.slider(tab, "Blue level", "gain_b")

    def _connection(self, tab):
        box = self.row(tab, "USB port")
        combo = ttk.Combobox(box, state="readonly")
        combo.pack(side="left", fill="x", expand=True)
        found = []

        def rescan():
            found[:] = ports()
            combo.config(values=[label for _p, label in found])
            names = [p for p, _l in found]
            if self.s["port"] in names:
                combo.current(names.index(self.s["port"]))
            elif found:
                combo.current(0)
            else:
                combo.set("no port found")

        ttk.Button(box, text="Rescan", command=rescan).pack(side="left", padx=(8, 0))
        rescan()
        box = self.row(tab, "")

        def connect():
            if 0 <= combo.current() < len(found):
                port = found[combo.current()][0]
                self.changed("port", port)
                self.link.port = port

        ttk.Button(box, text="Connect", command=connect).pack(side="left", padx=(0, 8))
        ttk.Button(box, text="Disconnect",
                   command=lambda: setattr(self.link, "port", None)).pack(side="left")
        self.check(tab, "Connect when the app starts", "auto_connect")
        self.limit_scale = self.slider(tab, "Current limit", "limit_ma", "{:.0f} mA")
        self.limit_scale.config(to=self.link.max_ma)
        self.note(tab, "Set this below what your LED power supply can deliver. The Nano dims the "
                       "LEDs to stay under it (estimate: 20 mA per colour per zone).")

    def _app(self, tab):
        box = self.row(tab, "")
        start = tk.BooleanVar(value=desktop.autostart() is not None)

        def changed():
            try:
                desktop.set_autostart(start.get())
            except OSError as err:
                messagebox.showerror("Start with Windows", f"Windows refused the change: {err}")
            start.set(desktop.autostart() is not None)

        ttk.Checkbutton(box, text="Start with Windows, in the tray", variable=start,
                        command=changed).pack(anchor="w")
        self.check(tab, "Keep running in the tray when the window is closed", "close_to_tray")
        self.note(tab, "Started by Windows, the app connects to the last USB port by itself. "
                       "To quit, right-click the tray icon.")
        box = self.row(tab, "")
        ttk.Button(box, text="Quit now", command=self.close).pack(anchor="w")

    # ---- actions --------------------------------------------------------
    def lights(self, on):
        self.engine.enabled = on
        self.on.set(on)
        self.tray.refresh_menu()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def window_closed(self):
        if not (self.tray.icon and self.s["close_to_tray"]):
            self.close()
            return
        self.test(None)         # never leave a test pattern on by accident
        self.root.withdraw()
        if self.s["tray_hint"]:
            self.changed("tray_hint", False)
            self.tray.say("Still running here. Right-click the icon to quit.")

    def poll(self):
        """Requests from the tray icon, or from a second start of the app."""
        if self.instance and self.instance.asked():
            self.show()
        try:
            while not self.closed:
                request = self.tray.requests.get_nowait()
                if request == "show":
                    self.show()
                elif request == "lights":
                    self.lights(not self.engine.enabled)
                elif request == "quit":
                    self.close()
        except queue.Empty:
            pass
        if not self.closed:
            self.tray.update(self.link.status)
            self.root.after(100, self.poll)

    def walk(self, direction):
        n = len(cfg.zones_of(self.s["screens"].get(self.pin)))
        if n:
            if self.engine.test and self.engine.test[0] == "zone":
                self.test_zone.set((self.test_zone.get() - 1 + direction) % n + 1)
            self.test_zone.set((self.test_zone.get() - 1) % n + 1)
            self.test(("zone", self.pin, self.test_zone.get() - 1))

    def test(self, what):
        self.engine.test = what

    def refresh(self):
        if self.root.state() != "normal" and self.root.state() != "zoomed":     # hidden: nothing to draw
            self.refresh_job = self.root.after(500, self.refresh)
            return
        self.ticks += 1
        if self.ticks % 60 == 0:            # follow monitors being moved or switched off
            self.monitors = capture.list_monitors()
        self._draw()
        good = self.link.connected
        if self.limit_scale.cget("to") != self.link.max_ma:
            self.limit_scale.config(to=self.link.max_ma)
        rate = f"  {self.link.fps:.0f} fps" if good else ""
        self.port_status.config(text=self.link.status[:70] + rate, fg=ACCENT if good else DIM)
        self.sound_status.config(text=self.audio.status)
        lines = []
        for pin, screen in self.s["screens"].items():
            thread = self.captures[pin]
            if screen["on"]:
                glow = "  |  black picture: fallback glow" if self.engine.strips[pin].fallback else ""
                lines.append(f"{self.title(pin)}: {thread.status}{glow}")
        if self.engine.zone_count > cfg.MAX_ZONES:
            lines.append(f"TOO MANY ZONES: {self.engine.zone_count}, the Nano can drive {cfg.MAX_ZONES}")
        self.info.config(text="\n".join(lines or ["No monitor is switched on, see the Monitors tab"]) + "\n"
                              f"LEDs: about {self.engine.milliamps} mA of {min(self.s['limit_ma'], self.link.max_ma)} mA"
                              f"  |  link errors: {self.link.errors}\n"
                              f"Sudden jumps sent by the app: {self.engine.jumps}"
                              + (f", last at {self.engine.last_jump}" if self.engine.jumps else ""))
        self.refresh_job = self.root.after(50, self.refresh)

    def _boxes(self):
        """Where each strip's monitor is drawn: same arrangement as in Windows."""
        used = {}
        for pin, screen in self.s["screens"].items():
            rect = next((m["rect"] for m in self.monitors if m["device"] == screen["monitor"]), None)
            if rect and screen["on"]:
                used[pin] = rect
        if not used:
            return {}
        w, h, edge = self.canvas.winfo_width(), self.canvas.winfo_height(), 18
        x0 = min(r["left"] for r in used.values())
        y0 = min(r["top"] for r in used.values())
        x1 = max(r["left"] + r["width"] for r in used.values())
        y1 = max(r["top"] + r["height"] for r in used.values())
        k = min((w - 20) / (x1 - x0), (h - 20) / (y1 - y0))
        left, top = (w - k * (x1 - x0)) / 2, (h - k * (y1 - y0)) / 2
        return {pin: (left + k * (r["left"] - x0) + edge, top + k * (r["top"] - y0) + edge,
                      left + k * (r["left"] + r["width"] - x0) - edge,
                      top + k * (r["top"] + r["height"] - y0) - edge) for pin, r in used.items()}

    def _clicked(self, event):
        for pin, (x0, y0, x1, y1) in self._boxes().items():
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                self.select(pin)
                self.book.select(self.strip_tab)

    def _draw(self):
        c = self.canvas
        c.delete("all")
        boxes = self._boxes()
        for pin, (x0, y0, x1, y1) in boxes.items():
            zones, rgb = self.engine.strips[pin].preview
            w, h, t = x1 - x0, y1 - y0, 12
            for (side, a, b), colour in zip(zones, rgb):
                if side in ("top", "bottom"):
                    y = y0 - t - 3 if side == "top" else y1 + 3
                    box = (x0 + a * w, y, x0 + b * w, y + t)
                else:
                    x = x0 - t - 3 if side == "left" else x1 + 3
                    box = (x, y0 + a * h, x + t, y0 + b * h)
                c.create_rectangle(*box, fill=to_screen(colour), outline="#1b1a17")
            chosen = pin == self.pin
            c.create_rectangle(x0, y0, x1, y1, fill="#161412", outline=ACCENT if chosen else "#3a372f")
            screen = self.s["screens"][pin]
            size = f"\n{screen['width_cm']:.0f} x {screen['height_cm']:.0f} cm" if screen["width_cm"] and w > 95 and h > 36 else ""
            text = self.title(pin) + (size if zones else "\nset the LEDs")
            c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=text, justify="center",
                          fill=ACCENT if chosen else DIM, font=("Segoe UI", 11))
        if not boxes:
            c.create_text(c.winfo_width() / 2, c.winfo_height() / 2, fill=DIM, font=("Segoe UI", 11),
                          text="Add a monitor in the Monitors tab")

    def close(self):
        self.closed = True
        self.root.after_cancel(self.refresh_job)
        self.save()
        self.tray.close()
        for thread in (self.engine, self.link, *self.captures.values(), self.audio):
            thread.stop.set()
        self.link.join(1.5)  # gives it time to switch the lights off
        self.root.destroy()


def main():
    log_file = cfg.PATH.with_name("log.txt")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.handlers.RotatingFileHandler(log_file, maxBytes=300_000, backupCount=1,
                                                       encoding="utf-8")])
    if sys.platform == "win32":  # real pixels, not scaled ones
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except OSError:
            pass
    instance = desktop.SingleInstance()
    if not instance.first:
        instance.ask_to_show()
        return
    try:
        desktop.repair_autostart()
    except OSError as err:
        logging.warning("start with Windows: %s", err)
    root = tk.Tk()
    root.withdraw()     # built out of sight, shown when it is ready
    App(root, cfg.load(), hidden="--tray" in sys.argv[1:], instance=instance)
    root.mainloop()
    logging.shutdown()
    os._exit(0)     # a stuck driver thread must not keep a hidden copy alive


if __name__ == "__main__":
    main()
