// Li-Fi ML transmitter (Arduino #1): sends labelled frames for building the ML dataset.
//
// Same frame and timing as lifi_tx: preamble 0xAA | sync 0x7E | data | even parity, Manchester,
// 3 dark bit periods between frames. Differences:
//   * Frames follow one fixed time grid (frame k starts exactly k * 28 bit periods after frame 0),
//     so the recording can be cut into frames even when the optical link is bad.
//   * The data bytes come from a known pseudo-random sequence (LCG, seed SEED), so every recorded
//     frame has a ground-truth label. ml/common.py reproduces exactly the same sequence.
//   * Pin SYNC_PIN goes LOW for the whole duration of every frame (it idles HIGH). Wire it to pin D3
//     of the receiver Arduino (plus a GND-to-GND wire) to get exact frame boundaries for labelling.
//     The sync wire is only used to label the dataset; the decoders never use it.
//
// Start a run: press RESET on this board. It waits START_DELAY_MS, sends N_FRAMES frames, then stays dark.
// MESSAGE_MODE = true instead repeats  STX (0x02) + MESSAGE  forever, on the same fixed frame grid
// (no extra pause), so ml/decode_message.py can line up the repetitions and combine them.

const int LED_PIN  = 9;                      // pin 9 -> 1k -> BC547 base (unchanged)
const int SYNC_PIN = 7;                      // labelling wire -> receiver Arduino D3
const unsigned long BIT_US = 200000;         // must match lifi_ml_recorder (BIT_US) and the bit_ms you log
const int  N_FRAMES = 64;                    // frames per recorded run (64 frames = about 6 min at 200 ms/bit)
const uint8_t SEED  = 1;                     // change between sessions (1, 2, 3 ...) and log it with the run
const unsigned long START_DELAY_MS = 8000;
const bool MESSAGE_MODE = false;
const char *MESSAGE = "HELLO";

const unsigned long HALF_US = BIT_US / 2;
unsigned long tNext;

void sendHalf(bool level) {
  digitalWrite(LED_PIN, level ? HIGH : LOW);
  tNext += HALF_US;
  while ((long)(micros() - tNext) < 0) { }
}
void sendBit(bool b) { sendHalf(b); sendHalf(!b); }
void sendByte(uint8_t v) { for (int i = 7; i >= 0; i--) sendBit((v >> i) & 1); }
bool parityBit(uint8_t v) { bool p = false; for (int i = 0; i < 8; i++) p ^= (v >> i) & 1; return p; }

uint8_t lcgNext(uint8_t x) { return (uint8_t)(37 * x + 101); }   // full period 256, same in ml/common.py

void sendFrame(uint8_t data) {               // 25 bits + 3 dark bits = 28 bit periods, on the fixed grid
  digitalWrite(SYNC_PIN, LOW);
  sendByte(0xAA);
  sendByte(0x7E);
  sendByte(data);
  sendBit(parityBit(data));
  digitalWrite(SYNC_PIN, HIGH);
  for (int i = 0; i < 6; i++) sendHalf(false);   // dark gap, still timed on the grid
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  pinMode(SYNC_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  digitalWrite(SYNC_PIN, HIGH);
  delay(START_DELAY_MS);
  tNext = micros();
  if (!MESSAGE_MODE) {
    uint8_t x = SEED;
    for (int k = 0; k < N_FRAMES; k++) {
      x = lcgNext(x);
      sendFrame(x);
    }
    digitalWrite(LED_PIN, LOW);
  }
}

void loop() {
  if (MESSAGE_MODE) {
    sendFrame(0x02);                                  // STX: marks the start of each repetition
    for (const char *c = MESSAGE; *c; c++) sendFrame((uint8_t)*c);
  }
}
