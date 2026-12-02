// Li-Fi ML recorder (Arduino #2): streams the raw receiver signals to the laptop for the ML dataset.
//
// Every SAMPLE_US it reads:
//   A0 = analog tap on the stage-1 op-amp output (through a 10k / 5.6k divider, always <= 5 V)
//   A1 = stage-2 output (the same node that feeds D2), read as an analog value
//   D2 = stage-2 output as a digital level (what the threshold decoder uses)
//   D3 = sync wire from the transmitter's pin D7 (LOW during a frame; reads HIGH if not connected)
// and prints one line:  n,a0,a1,flags   where flags = D2 + 2*D3   (115200 baud)
//
// It does not decode anything; ml/record_run.py saves the stream, the Python tools do the rest.
// BIT_US must match the transmitter. SPB (samples per bit) stays 20 for every bit rate, so the
// dataset always has 20 samples per bit whatever the speed.

const unsigned long BIT_US = 200000;         // must match lifi_ml_tx
const unsigned long SPB    = 20;             // samples per bit (keep 20)
const unsigned long SAMPLE_US = BIT_US / SPB;
const int RX_PIN = 2, SYNC_PIN = 3;

unsigned long tNext, n = 0, overruns = 0;

void setup() {
  pinMode(RX_PIN, INPUT);
  pinMode(SYNC_PIN, INPUT_PULLUP);           // no sync wire -> reads HIGH (= "no frame")
  Serial.begin(115200);
  Serial.print("#LIFI-REC v1 bit_us=");
  Serial.print(BIT_US);
  Serial.print(" spb=");
  Serial.print(SPB);
  Serial.print(" sample_us=");
  Serial.println(SAMPLE_US);
  tNext = micros() + SAMPLE_US;
}

void loop() {
  while ((long)(micros() - tNext) < 0) { }
  int a0 = analogRead(A0);
  int a1 = analogRead(A1);
  int flags = (digitalRead(RX_PIN) == HIGH ? 1 : 0) | (digitalRead(SYNC_PIN) == HIGH ? 2 : 0);
  Serial.print(n); Serial.print(',');
  Serial.print(a0); Serial.print(',');
  Serial.print(a1); Serial.print(',');
  Serial.println(flags);
  n++;
  tNext += SAMPLE_US;
  if ((long)(micros() - tNext) > (long)SAMPLE_US) {   // fell behind (should never happen at these rates)
    overruns++;
    tNext = micros() + SAMPLE_US;
    Serial.print("#OVERRUN,"); Serial.println(overruns);
  }
}
