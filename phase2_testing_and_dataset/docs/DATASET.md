# Li-Fi ML dataset: design and data card

This dataset teaches a model to read Li-Fi frames from the raw receiver signal, including frames the
Arduino's threshold decoder rejects. Every frame and every bit has a ground-truth label. Every recording
also carries the physical conditions it was made under, so results can be broken down by distance, speed,
light and angle.

## 1. What one example is

| Level | Example | Label | Count per 64-frame run |
| --- | --- | --- | --- |
| Run | One recording under one set of conditions | Conditions (`meta.json`) | 1 |
| Frame | 25 bits (preamble, sync, data, parity) + 1 bit of context each side = 27 bit periods | True data byte | 64 |
| Bit | One bit period + 1 bit of context each side, 20 samples per bit per channel | True bit (0/1) | 1,600 |

Models are trained at bit level: input = 3 bit periods x 20 samples x 2 channels = 120 numbers, output =
P(bit = 1). Frame-level results come from combining the 25 bit probabilities and using the parity bit.

## 2. Signals recorded (lifi_ml_recorder, 20 samples per bit)

| Column | Source | Range | Why it is recorded |
| --- | --- | --- | --- |
| `n` | Sample counter | 0, 1, 2 ... | Detects dropped samples (gaps in `n`) |
| `a0` | Stage-1 op-amp output through a 10 k / 5.6 k divider | 0-1023 (0-5 V) | The analog signal: the model's main input. It still has information when the comparator fails. |
| `a1` | Stage-2 output (the D2 node), read as analog | 0-1023 | What the comparator decided, plus its exact switching level |
| `flags` bit 0 | D2 digital level | 0/1 | Lets the firmware decoder be re-run offline as a baseline |
| `flags` bit 1 | D3 = sync wire from the transmitter's D7 | 1 idle, 0 during a frame | Ground-truth frame boundaries, used for labelling only |

The sample rate scales with the bit rate (`SAMPLE_US = BIT_US / 20`). Every recording therefore has exactly 20 samples per bit, and one model can handle every speed.

## 3. How labels are made (why they can be trusted)

1. **Known content.** `lifi_ml_tx` sends bytes from a fixed pseudo-random sequence (x ← 37x + 101 mod 256, starting from `SEED`). It covers all 256 byte values, and every bit pattern, in a balanced way. `ml/common.py` regenerates the same sequence, so frame k's true byte is always known.
2. **Known timing.** Frames sit on a fixed time grid: frame k starts exactly 28k bit periods after frame 0. The sync wire marks each frame start to within one sample (1/20 bit).
3. **Every frame is labelled, including damaged ones.** Frames are cut by the sync wire (or by the fitted time grid when there is no wire), not by whether the decoder found them. Frames the receiver missed entirely are therefore still in the dataset. These are the frames ML is meant to recover.
4. **Checks.** `build_dataset.py` reports the gap between the sync-wire start and the preamble-match start (a healthy run has a median of about 1 sample). `record_run.py` checks that the sync wire saw exactly `N_FRAMES` frames.

## 4. Files produced by build_dataset.py

`frames.npz`

| Array | Shape | Type | Content |
| --- | --- | --- | --- |
| `light` | frames x 540 | float32 | A0, oriented so that more LED light = larger value, from 1 bit before to 1 bit after the frame |
| `a1` | frames x 540 | float32 | A1, same window |
| `d2` | frames x 540 | int8 | D2, same window |
| `bits` | frames x 25 | int8 | True bits: 8 preamble, 8 sync, 8 data (MSB first), 1 parity |
| `byte` | frames | uint8 | True data byte |
| `run_idx` | frames | int32 | Row in `runs.csv` |
| `frame_k` | frames | int16 | Frame number within its run |
| `spb`, `context_bits` | scalar | int | 20 and 1 |

`frames.csv` (one row per frame): `run_id, frame_k, start, align (sync|grid), corr_found, align_err, byte,
fw_result (ok|nosync|frame|parity|badindex|silent), fw_ok, hc_ok, hc_bit_errors`, plus every condition column.

`runs.csv` (one row per run): the conditions, frames extracted, the firmware decoder's success rate, alignment method and A0 polarity.

Condition columns: `source (real|synth), bit_ms, distance_cm, rx_tilt_deg, tx_tilt_deg, offset_cm, medium,
transmittance, ambient_type, ambient_lux, seed, sync_wire, session, notes`.

## 5. Collection plan for real recordings

The most useful frames sit at the edge of the working range, where the threshold decoder fails between 5 % and 80 % of the time. That is where ML can win. Clean and hopeless runs are kept only as anchors.

| Block | Conditions (others at baseline: 5 cm, aimed, air, dim room, 200 ms/bit) | Runs | Approx. time |
| --- | --- | --- | --- |
| A Baseline | 5 cm, seeds 1, 2, 3 | 3 | 18 min |
| B Distance | 10, 15, 20, 25, 30, 35 cm; repeat 20, 25, 30 cm | 9 | 55 min |
| C Bit rate (5 cm) | 150, 125, 100, 75, 50 ms/bit; 100 and 75 ms/bit again at 15 cm | 7 | 20 min |
| D Ambient light (5 cm) | dark, tube lights, tube + lamp, lamp aimed, window; lamp at 15 cm | 6 | 37 min |
| E Angle / offset (5 cm) | Receiver tilt 45° and 60°, transmitter tilt 30° and 45°, offset 3 and 4 cm | 6 | 37 min |
| F Medium (5 cm) | Tracing paper, tint film, frosted plastic, one sheet of paper | 4 | 25 min |
| G Combined | 15 cm + tube lights; 10 cm + 30° + lamp; 20 cm + 125 ms/bit; 10 cm + 100 ms/bit + tube | 4 | 20 min |
| **Total** | | **39 runs, about 2,500 frames, about 62,000 labelled bits** | **about 3.5 h over 2-3 sessions** |

Rules while collecting:

- Change `SEED` (1, 2, 3 ...) between sessions so the content is not always identical, and enter the same seed in `record_run.py`.
- Short on time? Set `N_FRAMES = 32` in `lifi_ml_tx` and pass `--frames 32`.
- Enter the lux reading and a note for every run. The conditions are as valuable as the signal.
- Never edit `runs/`. It is the raw source of truth. Datasets are rebuilt from it at any time.

## 6. Synthetic data (ml/synth.py)

The simulator writes runs in exactly the real format (`source = synth`). It models:

- LED light falling with distance and angle
- the LDR's nonlinear, asymmetric and light-dependent response
- the divider, the comparator threshold and the stage-1 gain
- ambient light with 100 Hz flicker and slow drift
- noise and slow wandering of the received power
- clock offsets on both boards

Each synthetic run starts from the baseline and changes 1 to 3 factors, as in the test plan.

`python3 synth.py --runs 300` produces 9,600 frames (240,000 bits) in about 10 s.

**Calibrate it to your hardware.** Record the baseline and one distance sweep. Compare the A0 levels with the LED on and off, and the D2 edge delays (`firmware/tools/edge_monitor`). Adjust the constants at the top of `simulate()` (LED lux at 5 cm, comparator voltage, rise and fall time constants, noise) until synthetic and real runs look alike.

## 7. Splits and leakage

- **Default: 70 % train / 15 % validation / 15 % test, by run, stratified by difficulty.** Each run gets a stratum from how readable it is (the half-compare success on A0: dead, hard, medium or easy) and whether the firmware succeeds. Each stratum is split separately, so all three splits have the same mix. `train.py` saves the assignment in `split.csv`.
- **Validation** chooses the hyper-parameters, the model family and the decision policy (parity repair and confidence threshold). **Test** is used once, at the end.
- **Split by run, never by frame or bit.** Neighbouring frames in one run share the same noise, drift and alignment. A random frame split leaks that information and inflates accuracy.
- **Generalisation tests:** hold out a whole condition (`--holdout "distance_cm>=25"`). Or train on synthetic data and test on real recordings (`--train-source synth --test-source real`).

## 8. Known limitations

- The firmware baseline is re-run on 20-samples-per-bit D2 data. It closely approximates the Arduino, which samples continuously, but is not exactly the same.
- Ambient lux comes from a phone app (relative values).
- One LED and one LDR were used, so part-to-part variation is not captured. Synthetic runs vary the LDR's R10 by ±10 % to partly cover this.
