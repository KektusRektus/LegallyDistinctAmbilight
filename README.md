# LegallyDistinctAmbilight

LED backlight that follows your screens and your sound. A Windows app reads the
picture, an Arduino Nano drives the strips.

- **1 to 6 monitors** of any size, resolution and arrangement, each with its own strip
- **Works out the LEDs for you** from the screen size and the strip's LED density
- **Screen, sound or both:** picture, picture + bass, spectrum, pulse, static colour
- **No level shifter and no LED library**, just a Nano and a few resistors
- Lives in the tray and can start with Windows
- Current limit, fade-out when the PC goes quiet, limit on fast flashing

![The app with three monitors](docs/screenshot.png)

## What you need

- Windows 10 or 11 with [Python 3](https://www.python.org/downloads/)
- Arduino Nano or Uno (ATmega328P, 5 V, 16 MHz). Clones are fine
- Addressable LED strip with a `DIN` pad:

| Strip | Supply | LEDs per zone |
|---|---|---|
| WS2811, 12 V (three LEDs per chip) | 12 V | 3 |
| WS2812B | 5 V | 1 |
| WS2815 | 12 V | 1 |

  Developed on a 12 V strip with groups of 3. The others use the same kind of
  signal but have not been tried. Strips with `R G B` pads and no `DIN` cannot
  work, because the whole strip shows one colour.
- A power supply for the strip, one 330 ohm resistor per strip, a fuse per strip,
  and a 470-1000 uF capacitor where the strip gets its power

## Wiring

Switch the LED supply off while you work.

| From | To |
|---|---|
| Nano `D2` ... `D7`, each through 330 ohm | `DIN` of one strip (arrows point away from the Nano) |
| Nano `GND` | Supply minus **and** the `GND` of every strip |
| Supply plus, through a fuse | Plus of every strip |

- **Never connect 12 V to the Nano.** It gets its power from USB.
- Put the resistor close to the Nano, and run a ground wire next to every data wire.
- Forgot the ground? The strip glows white, whatever you do. Ask us how we know.

## Setup

1. Run `run.bat`. The first start installs everything into `.venv`. The preview
   works without any hardware.
2. Close the app and run `flash.bat` (for an Uno: `flash.bat uno`).
3. Run `run.bat` again. **Connection** tab: choose the port and connect.
4. **Colour** tab: press Red, Green and Blue, and change the colour order until
   they are right.
5. **Monitors** tab, for each monitor:
   - choose the Nano pin and the monitor
   - enter the screen size: Detect, the diagonal, or width and height
   - enter the LEDs per metre and per zone
   - tick the sides that have LEDs, and correct the numbers if your strip differs
   - use LED test to check the start corner and direction
6. **Connection** tab: set the current limit below what your supply can deliver.

7. **App** tab, optional: start with Windows. The app then starts in the tray and
   connects by itself.

Closing the window keeps the lights running. To quit, right-click the tray icon.
Settings are saved in `settings.json` next to the app.

## Limits

- 6 strips and 400 zones in total, set by the Nano's pins and memory.
- The frame rate drops as zones are added: around 60 fps up to roughly 130 zones,
  less above that.
- The firmware allows 3 A for all strips together. To raise it, change
  `HARD_MAX_MA` in `firmware/platformio.ini` and flash again. The supply, wires
  and fuses must be able to take it. The current is estimated (20 mA per colour
  per zone), not measured.
- Protected video, such as Netflix, is captured as black. The strip can follow the
  sound instead, see "If the picture is black" in the Lights tab.

## If something is wrong

| Problem | Try |
|---|---|
| No port in the list | Install the CH340 driver, use a USB cable that carries data, avoid USB docks |
| Always white, dark or garbage | Check ground and `DIN`, then try LED timing A, B and C in the Colour tab |
| Short flashes | If "Sudden jumps sent by the app" counts up, they came from the picture. If not, they are electrical: resistor, ground, data wire |
| "Old firmware on the Nano" | Run `flash.bat` again |
| Colours stay on after shutdown | The Nano lost USB power before the strip did. Switch the LED supply off with the PC |
| Anything else | See `log.txt` |

## How it works

| Part | Job |
|---|---|
| `app/capture.py` | Reads each monitor through DXGI, one thread per monitor |
| `app/colors.py` | Turns screen edges into zone colours, ignores black cinema bars |
| `app/audio.py` | Listens to what the PC plays, no microphone needed |
| `app/engine.py` | Mixes picture and sound 60 times per second |
| `app/desktop.py` | Tray icon, start with Windows, one running copy |
| `app/link.py` | Sends each frame with a checksum and waits for the Nano's reply |
| `firmware/src/main.cpp` | Checks each frame, limits the current, drives the strips |

Tests: `.venv\Scripts\python -m unittest discover tests`

Not affiliated with Philips, who own the Ambilight trademark. Hence the name.

Licence: [MIT](LICENSE)
