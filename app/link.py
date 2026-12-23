"""USB link to the Nano. Sends the newest frame, waits for 'K', repeats."""
import logging
import threading
import time

import serial
from serial.tools import list_ports

import protocol

log = logging.getLogger(__name__)
USB_IDS = {0x1A86: "CH340", 0x2341: "Arduino", 0x0403: "FTDI", 0x10C4: "CP210x"}


def ports():
    """[(port, label)], likely Arduinos first."""
    found = sorted(list_ports.comports(), key=lambda p: (p.vid not in USB_IDS, p.device))
    return [(p.device, f"{p.device} - {USB_IDS.get(p.vid, p.description)}") for p in found]


class Link(threading.Thread):
    ACK_TIMEOUT = 0.25
    MAX_MISSES = 8      # then reopen the port, which also resets the Nano

    def __init__(self):
        super().__init__(daemon=True, name="link")
        self.port = None            # None = disconnected on purpose
        self.status = "not connected"
        self.connected = False
        self.max_ma = 3000          # the firmware reports its real ceiling
        self.fps = 0.0
        self.errors = 0
        self.stop = threading.Event()
        self._frame = None
        self._last_error = ""
        self._fresh = threading.Event()

    def submit(self, zones, limit_ma, timing, rgb):
        """Called by the engine. One tuple, so the thread sees it all or not at all."""
        self._frame = ((tuple(zones), int(limit_ma), timing), rgb)
        self._fresh.set()

    def run(self):
        while not self.stop.is_set():
            port = self.port
            if not port:
                self.status = "not connected"
                self.stop.wait(0.1)
                continue
            try:
                self.status = f"opening {port}..."
                with serial.Serial(port, protocol.BAUD, timeout=self.ACK_TIMEOUT,
                                   write_timeout=1) as ser:
                    self._session(ser, port)
            except Exception as err:
                text = f"{port} not found" if isinstance(err, serial.SerialException) \
                    and "FileNotFound" in str(err) else f"{port}: {err}"
                if text != self._last_error:    # say it once, not every 1.5 s
                    log.warning("link: %s", text)
                self._last_error = self.status = text
            self.connected = False
            self.fps = 0.0
            if self.port:
                self.stop.wait(1.5)

    def _read_line(self, ser, seconds):
        end = time.perf_counter() + seconds
        buf = b""
        while time.perf_counter() < end:
            buf += ser.readline(120)
            if buf.endswith(b"\n"):
                return buf.decode("ascii", "replace").strip()
        return ""

    def _handshake(self, ser):
        # Opening the port resets the Nano; its bootloader takes 1-2 s.
        end = time.perf_counter() + 6
        while time.perf_counter() < end and not self.stop.is_set():
            line = self._read_line(ser, 2.5)
            if line.startswith("LDA1"):
                if "fw=3" not in line:
                    raise RuntimeError("old firmware on the Nano, run flash.bat again")
                log.info("Nano says: %s", line)
                self.max_ma = int(line.split("maxma=")[1].split()[0])
                return
            if not line:
                ser.write(protocol.hello())
        raise RuntimeError("no answer - is the firmware flashed, and is this the right port?")

    def _expect(self, ser, prefix, seconds):
        """Read until the wanted reply. Late 'K'/'READY' lines are skipped."""
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            line = self._read_line(ser, end - time.perf_counter())
            if line == prefix or line.startswith(prefix + " "):
                return line
            if line.startswith("LDA1 READY"):
                raise RuntimeError("Nano restarted (weak power or loose USB?)")
            if line.startswith("E "):
                raise ValueError(line)
        raise TimeoutError(f"no {prefix} reply")

    def _session(self, ser, port):
        self._handshake(ser)
        ser.reset_input_buffer()
        self.status = f"connected on {port}"
        self.connected = True
        self._last_error = ""
        sent_config, seq, misses = None, 0, 0
        count, since = 0, time.perf_counter()
        while not self.stop.is_set() and self.port == port:
            if not self._fresh.wait(0.5):
                continue
            self._fresh.clear()
            wanted, rgb = self._frame
            try:
                if wanted != sent_config:
                    ser.write(protocol.config(*wanted))
                    self._expect(ser, "C OK", 1.0)
                    sent_config = wanted
                if rgb:
                    seq = (seq + 1) & 0xFF
                    ser.write(protocol.frame(seq, rgb))
                    self._expect(ser, f"K {seq}", self.ACK_TIMEOUT)
                misses = 0
                count += 1
            except (TimeoutError, ValueError) as err:
                self.errors += 1
                misses += 1
                sent_config = None  # resend settings in case it restarted
                log.info("link retry: %s", err)
                if misses >= self.MAX_MISSES:
                    raise RuntimeError("Nano stopped answering, reconnecting") from err
            now = time.perf_counter()
            if now - since >= 1:
                self.fps, count, since = count / (now - since), 0, now
        if sent_config and sum(sent_config[0]):  # closing: lights off
            ser.write(protocol.frame(seq + 1, bytes(3 * sum(sent_config[0]))))
            ser.flush()
            time.sleep(0.05)
