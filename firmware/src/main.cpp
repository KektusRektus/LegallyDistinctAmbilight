// LegallyDistinctAmbilight firmware v3 - Arduino Nano / Uno (ATmega328P, 5 V, 16 MHz)
//
// Receives colours over USB serial and drives up to six addressable LED strips
// on D2..D7. Interrupts are off while a strip updates, so serial bytes would be
// lost. The PC therefore waits for our "K" reply before it sends the next frame.
//
// PC -> Nano:  'L' 'D' type lenHi lenLo payload[len] crcHi crcLo
//   CRC-16/XMODEM over type, length and payload.
//   'H' hello   (0 bytes)
//   'C' config  zones on D2..D7 (6 x uint16), limit mA (uint16), chip timing (1 byte, 0..2)
//   'F' frame   sequence number (1 byte), then 3 bytes per zone, D2 first
// Nano -> PC:  text lines: "LDA1 READY ...", "LDA1 HELLO ...", "C OK", "K <seq>", "E <why>"
//
// No hardware watchdog on purpose: the old Nano bootloader can get stuck in a
// reset loop after one. If replies stop, the PC app reopens the port, which
// hardware-resets the Nano.

#include <Arduino.h>
#include <util/atomic.h>
#include <util/crc16.h>

#if !defined(__AVR_ATmega328P__) || F_CPU != 16000000L
#error "The LED timing is counted in clock cycles of a 16 MHz ATmega328P."
#endif

#ifndef HARD_MAX_MA
#define HARD_MAX_MA 3000
#endif

constexpr uint32_t BAUD = 500000;
constexpr uint16_t MAX_ZONES = 400;         // all outputs together, limited by RAM
constexpr uint8_t CHANNELS = 6;             // D2..D7, all on port D
constexpr uint8_t TIMINGS = 3;              // selectable from the app
constexpr uint8_t MA_PER_COLOUR = 20;       // one zone, one colour, full on
constexpr uint16_t DEFAULT_LIMIT_MA = 1000;
constexpr uint16_t BYTE_TIMEOUT_MS = 50;    // abandon a half-received packet
constexpr uint16_t LINK_TIMEOUT_MS = 1500;  // PC silent -> start fading out
constexpr uint8_t FADE_STEP_MS = 25;
constexpr uint16_t IDLE_REFRESH_MS = 1000;  // keep the strip black when idle

static uint8_t colours[MAX_ZONES * 3];
static uint8_t timing = 1;
static uint16_t zones[CHANNELS] = {};
static uint16_t totalZones = 0;
static uint16_t limitMa = DEFAULT_LIMIT_MA;

enum class Rx : uint8_t { Magic1, Magic2, Type, LenHi, LenLo, Payload, CrcHi, CrcLo };
static Rx rx = Rx::Magic1;
static uint8_t rxType = 0;
static uint16_t rxLen = 0;
static uint16_t rxPos = 0;
static uint16_t rxCrc = 0;
static uint8_t rxCrcHi = 0;
static uint8_t rxHead[15];                  // config payload, or the frame's seq
static uint32_t lastByteMs = 0;

enum class Lights : uint8_t { Off, Live, Fading };
static Lights lights = Lights::Off;
static bool bufferDamaged = false;          // a bad packet overwrote the colours
static uint32_t lastFrameMs = 0;
static uint32_t lastShowMs = 0;

// One byte, most significant bit first. Every bit starts high. A "0" drops
// after 4 + ZERO cycles, a "1" after 6 + ZERO + ONE (62.5 ns each).
template <uint8_t ZERO, uint8_t ONE, uint8_t TAIL>
static inline __attribute__((always_inline)) void sendByte(uint8_t value, uint8_t high, uint8_t low) {
  uint8_t bits = 8;
  uint8_t next;
  asm volatile(
      "1: out %[port], %[high]  \n"  // pin high, cycle 0
      "   mov %[next], %[low]   \n"
      "   sbrc %[value], 7      \n"  // these two always take 2 cycles
      "   mov %[next], %[high]  \n"
      "   .rept %[zero]         \n"
      "   nop                   \n"
      "   .endr                 \n"
      "   out %[port], %[next]  \n"  // a "0" goes low here
      "   lsl %[value]          \n"
      "   .rept %[one]          \n"
      "   nop                   \n"
      "   .endr                 \n"
      "   out %[port], %[low]   \n"  // a "1" goes low here
      "   .rept %[tail]         \n"
      "   nop                   \n"
      "   .endr                 \n"
      "   dec %[bits]           \n"
      "   brne 1b               \n"
      : [value] "+r"(value), [bits] "+r"(bits), [next] "=&r"(next)
      : [port] "I"(_SFR_IO_ADDR(PORTD)), [high] "r"(high), [low] "r"(low),
        [zero] "n"(ZERO), [one] "n"(ONE), [tail] "n"(TAIL));
}

template <uint8_t ZERO, uint8_t ONE, uint8_t TAIL>
static void sendStrip(uint8_t pinMask, const uint8_t *data, uint16_t length) {
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    const uint8_t low = PORTD & ~pinMask;
    const uint8_t high = PORTD | pinMask;
    for (uint16_t i = 0; i < length; i++) sendByte<ZERO, ONE, TAIL>(data[i], high, low);
  }
}

static void sendTo(uint8_t channel, const uint8_t *data, uint16_t zoneCount) {
  const uint8_t mask = _BV(PD2 + channel);
  const uint16_t length = zoneCount * 3;
  switch (timing) {
    case 0: sendStrip<0, 8, 2>(mask, data, length); break;    // 0: 0.25 us  1: 0.88 us
    case 1: sendStrip<2, 6, 2>(mask, data, length); break;    // 0: 0.38 us  1: 0.88 us
    default: sendStrip<4, 18, 8>(mask, data, length); break;  // half speed, old WS2811
  }
}

static void showNow() {
  const uint8_t *data = colours;
  for (uint8_t c = 0; c < CHANNELS; c++) {
    sendTo(c, data, zones[c]);
    data += zones[c] * 3;
  }
  delayMicroseconds(300);  // newer chips need this pause to accept the colours
  lastShowMs = millis();
}

// Dim the whole frame if it would draw more than the limit. Rounds down.
static void limitCurrent() {
  const uint16_t length = totalZones * 3;
  uint32_t sum = 0;
  for (uint16_t i = 0; i < length; i++) sum += colours[i];
  const uint32_t ma = sum * MA_PER_COLOUR / 255;
  if (ma <= limitMa) return;
  const uint8_t scale = (uint32_t)limitMa * 256 / (ma + 1);
  for (uint16_t i = 0; i < length; i++) colours[i] = ((uint16_t)colours[i] * scale) >> 8;
}

static void blackout() {
  memset(colours, 0, sizeof(colours));
  bufferDamaged = false;
  showNow();
}

// Clear everything that may be connected, even beyond the configured length.
static void clearWholeStrips() {
  memset(colours, 0, sizeof(colours));
  for (uint8_t c = 0; c < CHANNELS; c++) sendTo(c, colours, MAX_ZONES);
  delayMicroseconds(300);
}

static void handleConfig() {
  uint16_t n[CHANNELS];
  uint32_t total = 0;
  for (uint8_t c = 0; c < CHANNELS; c++) {
    n[c] = ((uint16_t)rxHead[2 * c] << 8) | rxHead[2 * c + 1];
    total += n[c];
  }
  const uint16_t ma = ((uint16_t)rxHead[2 * CHANNELS] << 8) | rxHead[2 * CHANNELS + 1];
  const uint8_t newTiming = rxHead[2 * CHANNELS + 2];
  if (newTiming >= TIMINGS) {
    Serial.println(F("E TIMING"));
    return;
  }
  if (total > MAX_ZONES) {
    Serial.println(F("E ZONES"));
    return;
  }
  limitMa = min(ma, (uint16_t)HARD_MAX_MA);
  timing = newTiming;
  clearWholeStrips();
  memcpy(zones, n, sizeof(zones));
  totalZones = total;
  lastShowMs = millis();
  lights = Lights::Off;
  Serial.print(F("C OK "));
  Serial.println(limitMa);
}

static void handleFrame() {
  bufferDamaged = false;
  limitCurrent();
  showNow();
  lastFrameMs = millis();
  lights = Lights::Live;
  digitalWrite(LED_BUILTIN, HIGH);
  Serial.print(F("K "));
  Serial.println(rxHead[0]);
}

static void sendHello(const __FlashStringHelper *word) {
  Serial.print(F("LDA1 "));
  Serial.print(word);
  Serial.print(F(" zones="));
  Serial.print(MAX_ZONES);
  Serial.print(F(" maxma="));
  Serial.print((uint16_t)HARD_MAX_MA);
  Serial.println(F(" fw=3"));
}

static bool lengthOk() {
  switch (rxType) {
    case 'H': return rxLen == 0;
    case 'C': return rxLen == 2 * CHANNELS + 3;
    case 'F': return totalZones > 0 && rxLen == 1 + totalZones * 3;
    default: return false;
  }
}

static void storePayloadByte(uint8_t b) {
  if (rxType == 'F' && rxPos > 0) {
    colours[rxPos - 1] = b;  // bounded by lengthOk()
    bufferDamaged = true;    // until the CRC says fine
  } else if (rxPos < sizeof(rxHead)) {
    rxHead[rxPos] = b;
  }
}

static void finishPacket(uint8_t crcLo) {
  rx = Rx::Magic1;
  if (rxCrc != (((uint16_t)rxCrcHi << 8) | crcLo)) {
    Serial.println(F("E CRC"));
    return;
  }
  if (rxType == 'H') sendHello(F("HELLO"));
  else if (rxType == 'C') handleConfig();
  else handleFrame();
}

static void receiveByte(uint8_t b) {
  switch (rx) {
    case Rx::Magic1:
      if (b == 'L') rx = Rx::Magic2;
      break;
    case Rx::Magic2:
      if (b == 'D') rx = Rx::Type;
      else if (b != 'L') rx = Rx::Magic1;
      break;
    case Rx::Type:
      rxType = b;
      rxCrc = _crc_xmodem_update(0, b);
      rx = Rx::LenHi;
      break;
    case Rx::LenHi:
      rxLen = (uint16_t)b << 8;
      rxCrc = _crc_xmodem_update(rxCrc, b);
      rx = Rx::LenLo;
      break;
    case Rx::LenLo:
      rxLen |= b;
      rxCrc = _crc_xmodem_update(rxCrc, b);
      rxPos = 0;
      if (!lengthOk()) {
        rx = Rx::Magic1;
        Serial.println(F("E LEN"));
      } else {
        rx = rxLen ? Rx::Payload : Rx::CrcHi;
      }
      break;
    case Rx::Payload:
      storePayloadByte(b);
      rxCrc = _crc_xmodem_update(rxCrc, b);
      if (++rxPos >= rxLen) rx = Rx::CrcHi;
      break;
    case Rx::CrcHi:
      rxCrcHi = b;
      rx = Rx::CrcLo;
      break;
    case Rx::CrcLo:
      finishPacket(b);
      break;
  }
}

// PC stopped talking (sleep, crash, closed): fade out, then stay black.
static void handleSilence(uint32_t now) {
  if (lights == Lights::Live && now - lastFrameMs >= LINK_TIMEOUT_MS) {
    lights = Lights::Fading;
    digitalWrite(LED_BUILTIN, LOW);
  }
  if (lights == Lights::Fading && bufferDamaged) {  // never fade garbage
    blackout();
    lights = Lights::Off;
  }
  if (lights == Lights::Fading && now - lastShowMs >= FADE_STEP_MS) {
    bool lit = false;
    for (uint16_t i = 0; i < totalZones * 3; i++) {
      colours[i] = ((uint16_t)colours[i] * 232) >> 8;
      lit |= colours[i] != 0;
    }
    showNow();
    if (!lit) lights = Lights::Off;
  }
  if (lights == Lights::Off && now - lastShowMs >= IDLE_REFRESH_MS) blackout();
}

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  for (uint8_t pin = 2; pin < 2 + CHANNELS; pin++) pinMode(pin, OUTPUT);
  clearWholeStrips();
  Serial.begin(BAUD);
  sendHello(F("READY"));
}

void loop() {
  const uint32_t now = millis();
  for (uint8_t budget = 64; budget > 0 && Serial.available() > 0; budget--) {
    receiveByte((uint8_t)Serial.read());
    lastByteMs = now;
  }
  if (rx != Rx::Magic1) {
    if (now - lastByteMs >= BYTE_TIMEOUT_MS) rx = Rx::Magic1;
    return;  // never update LEDs in the middle of a packet
  }
  if (Serial.available() == 0) handleSilence(millis());
}
