// Li-Fi TEST transmitter (Arduino #1): sends one test run, then stays dark.
// Run = N_FRAMES frames. Frame k carries the byte k (0,1,2,...), so the receiver knows what to expect.
// Same frame format and timing as lifi_tx: preamble 0xAA | sync 0x7E | data | even parity, Manchester.
// To start a run: press RESET on this Arduino. Transmission starts after START_DELAY_MS.

const int LED_PIN = 9;
const unsigned long BIT_US   = 200000;       // must match the test receiver (change both together for the bit-rate test)
const int  N_FRAMES          = 40;           // must match the test receiver. 40 frames = 320 payload bits
const unsigned long START_DELAY_MS = 8000;   // dark time after reset so you can get ready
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

void sendFrame(uint8_t data) {
  tNext = micros();
  sendByte(0xAA);
  sendByte(0x7E);
  sendByte(data);
  sendBit(parityBit(data));
  digitalWrite(LED_PIN, LOW);
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  delay(START_DELAY_MS);
  for (int k = 0; k < N_FRAMES; k++) {
    sendFrame((uint8_t)k);
    delay(3 * BIT_US / 1000);                // 3 bit periods dark between frames
  }
}

void loop() { }                              // run finished: LED stays off until RESET
