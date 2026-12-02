// Li-Fi TEST receiver (Arduino #2): counts good / missing frames for one run and prints a RESULT line.
// Pairs with lifi_test_tx (frame k carries byte k, k = 0 .. N_FRAMES-1).
// The run ends when frame N_FRAMES-1 arrives, or when nothing has arrived for 4 frame periods.
// Output (9600 baud):
//   ok 12                      (a good frame, index 12)
//   bad nosync|frame|parity    (a frame that arrived damaged)
//   RESULT,N,ok,missing,nosync,frameerr,parityerr,badindex

const int  RX_PIN = 2;
const bool INVERT = false;
const unsigned long BIT_US    = 200000;      // must match the test transmitter
const int  N_FRAMES           = 40;          // must match the test transmitter
const unsigned long HALF_US   = BIT_US / 2;
const unsigned long WINDOW_US = BIT_US / 4;
const unsigned long IDLE_US   = 2 * BIT_US;
const unsigned long TIMEOUT_MS = 4UL * 28UL * BIT_US / 1000UL;   // 4 frame periods of silence ends the run

bool level;
unsigned long tNext;
bool active = false;                         // true after the first frame of a run has been seen
unsigned long lastActivity = 0;
bool seen[N_FRAMES];
int cOk = 0, cNoSync = 0, cFrame = 0, cParity = 0, cBadIdx = 0;

inline bool lit() { return (digitalRead(RX_PIN) == HIGH) != INVERT; }

bool parityBit(uint8_t v) { bool p = false; for (int i = 0; i < 8; i++) p ^= (v >> i) & 1; return p; }

int readBit() {
  while (true) {
    unsigned long now = micros();
    bool cur = lit();
    if (cur != level) {
      long dt = (long)(now - tNext);
      level = cur;
      if (dt >= -(long)WINDOW_US && dt <= (long)WINDOW_US) {
        tNext = now + BIT_US;
        return cur ? 0 : 1;
      }
    } else if ((long)(now - tNext) > (long)WINDOW_US) {
      return -1;
    }
  }
}

// Returns false if the run has timed out (silence after at least one frame).
bool waitForStart() {
  unsigned long darkSince = micros();
  unsigned long litSince = millis();
  unsigned long lastWarn = 0;
  while ((micros() - darkSince) < IDLE_US) {
    if (lit()) {
      darkSince = micros();
      if (millis() - litSince > 3000 && millis() - lastWarn > 3000) {
        Serial.println("Line stuck ON: dim the room or lower receiver sensitivity");
        lastWarn = millis();
      }
    } else {
      litSince = millis();
    }
  }
  while (!lit()) {
    if (active && millis() - lastActivity > TIMEOUT_MS) return false;
  }
  level = true;
  tNext = micros() + HALF_US;
  return true;
}

void printResult() {
  int missing = 0;
  for (int i = 0; i < N_FRAMES; i++) if (!seen[i]) missing++;
  Serial.print("RESULT,");
  Serial.print(N_FRAMES);  Serial.print(',');
  Serial.print(cOk);       Serial.print(',');
  Serial.print(missing);   Serial.print(',');
  Serial.print(cNoSync);   Serial.print(',');
  Serial.print(cFrame);    Serial.print(',');
  Serial.print(cParity);   Serial.print(',');
  Serial.println(cBadIdx);
  for (int i = 0; i < N_FRAMES; i++) seen[i] = false;
  cOk = cNoSync = cFrame = cParity = cBadIdx = 0;
  active = false;
  Serial.println("Ready for next run");
}

void setup() {
  pinMode(RX_PIN, INPUT);
  Serial.begin(9600);
  Serial.println("Test receiver ready");
}

void loop() {
  if (!waitForStart()) { printResult(); return; }
  active = true;
  lastActivity = millis();

  uint8_t window = 0;
  bool synced = false;
  for (int i = 0; i < 24 && !synced; i++) {
    int b = readBit();
    if (b < 0) break;
    window = (window << 1) | b;
    if (i >= 7 && window == 0x7E) synced = true;
  }
  if (!synced) { cNoSync++; Serial.println("bad nosync"); return; }

  uint8_t data = 0;
  for (int i = 0; i < 8; i++) {
    int b = readBit();
    if (b < 0) { cFrame++; Serial.println("bad frame"); return; }
    data = (data << 1) | b;
  }
  int p = readBit();
  if (p < 0) { cFrame++; Serial.println("bad frame"); return; }
  if (p != (int)parityBit(data)) { cParity++; Serial.println("bad parity"); return; }

  lastActivity = millis();
  if (data >= N_FRAMES) { cBadIdx++; Serial.println("bad index"); return; }   // parity passed but value impossible: undetected error
  if (!seen[data]) { seen[data] = true; cOk++; }
  Serial.print("ok "); Serial.println((int)data);
  if (data == N_FRAMES - 1) printResult();
}
