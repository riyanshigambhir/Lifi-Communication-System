# ML decoder: wiring, set-up and step-by-step guide

**Goal.** Record the raw receiver signal with known content, train a model that reads frames from it, and compare that model with the Arduino's threshold decoder. The model should recover frames the threshold decoder loses: at long range, at high bit rates and under bright ambient light.

```
TX Arduino (lifi_ml_tx) --LED light--> LDR -> stage 1 -> stage 2 -> D2 ---+
        |                                    |                            |
        D7 ------- sync wire (labels only) --|------------------> D3      |
                                             +-> 10k/5.6k tap -> A0       |
                                                 D2 node ---------> A1    |
                                          RX Arduino (lifi_ml_recorder) --+--USB--> laptop
                                                                     record_run.py / live_decode.py
```

> **Paths in this submission package.** This guide was written for the GitHub layout, where all Python files sit in one `ml/` folder. In the final submission, run commands from the project root instead:
>
> | Script | Location |
> | --- | --- |
> | `synth.py`, `build_dataset.py`, `record_run.py` | `phase2_testing_and_dataset/dataset/` |
> | `train.py`, `demo_message.py`, `live_decode.py` | `phase3_ml/` |
>
> Default data folders are `data/runs`, `data/dataset` and `data/models`. See the root `README.md`.

## 1. Extra parts

| Part | Qty | Use |
| --- | --- | --- |
| 10 kΩ resistor | 1 | Top of the A0 tap divider |
| 5.6 kΩ resistor | 1 | Bottom of the A0 tap divider |
| Jumper wires | 3 | A0 tap, A1 tap |
| Long wires (50-100 cm, or chained jumpers) | 2 | Sync wire (TX D7 → RX D3) and GND (TX GND → RX GND) |

Nothing else changes: the LED driver, LDR, op-amp stages, D2 connection and bench supply stay as they are.

## 2. Wiring (receiver Arduino #2)

| # | From | To | Notes |
| --- | --- | --- | --- |
| 1 | **Stage-1 op-amp output pin.** This is the output that feeds stage 2's input resistor and indicator LED 1: TL072 #1 pin 1 if you used amplifier A, pin 7 if amplifier B. | One leg of the **10 kΩ** resistor | Put the resistor in a free row |
| 2 | Other leg of the 10 kΩ (call this row the **tap node**) | Arduino **A0** | |
| 3 | Tap node | **5.6 kΩ** → receiver **ground rail** | Divides by 2.8: a 12 V maximum becomes 4.3 V at A0, safe for the Arduino |
| 4 | **Stage-2 output** row (the same row whose wire already goes to D2) | Arduino **A1** | Direct wire. The node is already at 5 V or less, since it already drives D2. |
| 5 | **TX Arduino D7** | **RX Arduino D3** | Sync wire: LOW while a frame is being sent. Used only for labelling the dataset. |
| 6 | **TX Arduino GND** | **RX Arduino GND** | Needed so D7 and D3 share a reference (the boards are on different laptops) |
| — | Receiver ground rail ↔ RX Arduino GND | (already connected) | Keep it |

Why stage 1 and not the LDR divider directly? The LDR divider node has a high impedance (the LDR can be tens of kΩ in the dark). Loading it with the tap would change the signal the receiver uses. The op-amp output is low impedance, so the 15.6 kΩ tap does not disturb it. It is also the last point where the signal is still analog: stage 2 saturates into a logic level.

### Check before connecting A0

1. Bench supply on. Make the TX LED stay ON: temporarily move the 1 kΩ base wire from D9 to the TX Arduino's 5 V pin. Measure the **tap node to ground**: it must be **between 0 and 5 V**.
2. LED OFF (move the base wire to GND): measure again. Put the wire back on D9 afterwards. Both readings must be 5 V or less. They should differ by at least about 0.15 V at 5 cm (about 30 ADC counts).
3. If either reading is above 5 V, the divider is wired wrong. Do not connect A0 until it reads 5 V or less.
4. Measure the D2/A1 node in both states. It must also stay at or below 5 V (you already rely on this for D2).

If the on and off readings at the tap differ by less than about 0.05 V, stage 1 is saturated at one rail. Tap the input side of stage 2 instead (after its input resistor is fine too), or reduce stage 1's gain.

## 3. Software set-up (once)

1. **Python 3.10 or newer.** On macOS, `python3 --version`. If it is missing or older, install it from python.org. On Windows, tick "Add Python to PATH" during install.
2. **Get the project folder.** Use `git clone https://github.com/riyanshigambhir/Lifi-Communication-System`, or unzip the package. Then:
   ```bash
   cd Lifi-Communication-System/ml
   python3 -m venv .venv
   source .venv/bin/activate          # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Find the receiver's port.** Run `python3 -m serial.tools.list_ports`. On macOS it looks like `/dev/cu.usbmodem1101`, on Windows like `COM5`.
4. Run every command below from the `ml/` folder with the virtual environment active.

## 4. Step A: run the whole pipeline on synthetic data (no hardware, about 5 minutes)

Do this first. It proves the software works on your laptop and shows what the results will look like.

```bash
python3 synth.py --runs 300 --out runs/synth            # 300 simulated recordings, about 10 s
python3 build_dataset.py --runs runs/synth --out dataset_synth
python3 train.py --data dataset_synth --out models_synth
```

`train.py` follows a **train / validation / test** protocol:

1. **Split by recording, stratified by difficulty: 70 % train, 15 % validation, 15 % test.** Frames of one recording never end up in two splits, which would leak information.
2. **Tune on validation.** It tries every hyper-parameter setting of logistic regression (C), random forest (depth) and MLP (layers, weight decay), and keeps the best by validation frame success.
3. **Choose a confidence threshold on validation.** This keeps undetected wrong frames at or below 0.5 %.
4. **Refit** the chosen model on train + validation.
5. **Evaluate on test once.** It compares the firmware, half-compare and ML decoders, and breaks the results down by distance, bit rate, ambient light and medium.

It saves:

- `report.md`: all tables, ready to paste into the report
- `metrics.json`: the same numbers, machine-readable
- `split.csv`: which run went to which split, with its difficulty stratum
- `tuning.csv`: the validation score of every setting tried
- `confidence_curve_val.csv`, `learning_curve.csv`: data behind two of the figures
- `test_predictions.csv`: one row per test frame, with the 25 bit probabilities
- `figures/`:
  - `learning_curve.png`
  - `logreg_weights.png` (what the model learned)
  - `confidence_threshold.png`
  - `calibration.png`
  - `test_by_condition.png`
  - `example_frames.png`
- `lifi_bit_model.joblib`: the final model, with its confidence threshold

Useful options: `--val-frac 0.15 --test-frac 0.15`, `--models logreg,mlp` (skip the slow forest), `--max-train-frames 8000`, `--seed 0`, `--no-figures`.

The full method and the results on the generated dataset are in the ML technical report.

## 5. Step B: record real data

### Flash the boards

| Board | Sketch | Settings to check |
| --- | --- | --- |
| TX Arduino #1 | `firmware/lifi_ml_tx/lifi_ml_tx.ino` | `BIT_US` (200000), `N_FRAMES` (64), `SEED` (1), `MESSAGE_MODE = false` |
| RX Arduino #2 | `firmware/lifi_ml_recorder/lifi_ml_recorder.ino` | `BIT_US` must equal the TX value |

Quick check: open the Arduino Serial Monitor on the RX board at **115200 baud**. You should see `#LIFI-REC v1 bit_us=200000 spb=20 ...` and then lines such as `153,512,123,3`. Press RESET on the TX: the third number (A1) and the last digit should start changing. **Close the Serial Monitor** before running Python, because only one program can use the port.

### Record one run

```bash
python3 record_run.py --port /dev/cu.usbmodem1101 --frames 64 --seed 1
```

1. It waits for the recorder header, then asks for the conditions (distance, tilts, medium, ambient type, lux, notes). Enter keeps the default.
2. Press Enter, then **press RESET on the transmitter** within 3 s.
3. Do not touch the bench. It shows progress and stops by itself when all frames have passed (about 6 min at 200 ms/bit).
4. It saves `runs/real/<run_id>/raw.csv` and `meta.json`, then prints a quality check:
   - **frames on the sync wire: 64 of 64**. If not, check the D7→D3 and GND wires, and that `N_FRAMES` matches `--frames`.
   - **dropped 0, overruns 0**
   - **threshold decoder: x of 64 OK**. This is the firmware's score for this run.
   - **A0 range**. It should span at least about 30 counts when the LED is switching.

Follow the collection plan in [`DATASET.md`](DATASET.md) section 5: 39 runs, about 3.5 hours over 2-3 sessions. When you change the bit rate, re-flash **both** boards with the same `BIT_US`. When you change `SEED`, pass the same `--seed`.

No sync wire? Add `--no-sync-wire`. The builder then finds frames by matching the preamble and fitting the time grid. This works when at least a few frames per run are readable.

## 6. Step C: build the dataset and train

```bash
python3 build_dataset.py --runs runs/real runs/synth --out dataset

# 1. Real data only: 70/15/15 train/val/test by run (the main result)
python3 build_dataset.py --runs runs/real --out dataset_real
python3 train.py --data dataset_real --out models_real

# 2. Train on simulation, test on real (does the simulator capture reality?)
python3 train.py --data dataset --out models_sim2real --train-source synth --test-source real

# 3. Generalisation: hold out every long-range run
python3 train.py --data dataset --out models_holdout --holdout "distance_cm>=25"
```

**How to read the results:**

- **Frame success** means the decoded byte is correct and accepted. **Undetected wrong frames** means accepted but wrong. That is the dangerous kind, so it should stay near 0 %.
- **Payload BER** is the share of wrong data and parity bits, before any repair. This is a true bit error rate, unlike the lower bound in the characterisation report.
- **Frames the firmware lost but ML recovered** is the headline number for the report.
- **`<model>+repair`**: when parity fails, the bit the model is least sure about is flipped. This soft-decision decoding is only possible because the model gives probabilities, not just 0/1.
- **Compare ML with half-compare, not only with the firmware.** Both read A0. On synthetic data they score about the same (about 80 % frame success against 42 % for the firmware; see the README). Most of the gain comes from recording the analog signal, and the model learns the matched decision rule by itself. On real data, look for conditions where ML beats half-compare: those are effects the simple rule cannot handle.

Training takes about 2-4 minutes on a laptop, including the hyper-parameter search and figures. The random forest is the slowest; use `--models logreg,mlp` to skip it.

## 7. Step D: live decoding demo

1. On the TX, set `MESSAGE_MODE = true` and re-flash. It now repeats `HELLO` forever. No sync wire is needed.
2. Keep `lifi_ml_recorder` on the RX. Then run:
   ```bash
   python3 live_decode.py --port /dev/cu.usbmodem1101 --model models_real/lifi_bit_model.joblib
   ```
3. Each frame prints a line such as `0x48 'H'  match 0.93  confidence 0.88  parity ok   text: HELLOHEL`.

For a side-by-side demo, move the LDR to a distance or light level where `lifi_rx` (the threshold firmware) starts dropping letters, then show the ML decoder still reading them. Use the same bit rate for both.

## 7a. Recovering a whole message from broken frames (demo on the test split)

In `MESSAGE_MODE` the transmitter repeats `STX (0x02) + message` on one fixed frame grid. `ml/message_decoder.py` turns a recording into the final message, even when many individual frames are broken:

1. **Frame grid.** Find the frames whose preamble is visible and fit the time grid through them. This predicts where every other frame is, including frames too damaged to detect.
2. **Bit model.** Get 25 bit probabilities for every slot on the grid.
3. **Alignment.**
   - **Period (message length + 1):** the message repeats, so slots n and n + period carry the same character. The decoder looks for the smallest shift at which the soft bits agree.
   - **Phase:** the slots that look most like STX, summed over all repetitions.
4. **Soft combining.**
   - For each character position, add the bit log-likelihood ratios, LLR = log(P / (1 − P)), of all its copies.
   - Decide the bits from the sum.
   - Check parity, and repair the weakest bit if it fails.

Several half-broken copies add up to one good one.

**Demo** (from `ml/`, after `train.py`; nothing needs to be recorded):

```bash
python3 demo_message.py --message "HELLO LIFI" --reps 3                      # a hard test-split condition
python3 demo_message.py --message "BITS PILANI" --reps 5 --condition "ambient_type=lamp,ambient_lux=830" --explain 4
python3 demo_message.py --message "HELLO LIFI" --sweep 30                    # summary over 30 test-split runs
python3 demo_message.py --recording runs/real/<run_id> --expect "HELLO"      # a real MESSAGE_MODE recording
```

- **What it shows:** the conditions of a test-split run (or the ones you give), a frame-by-frame table (firmware vs ML on single frames), the final message from each decoder, and characters correct.
- **`--explain N`:** prints, for character N, the model's bit probabilities in every repetition, the summed LLRs, and the parity repair.
- **`--sweep`:** writes `models/message_sweep.csv`.

To record a real message: flash `lifi_ml_tx` with `MESSAGE_MODE = true` and your `MESSAGE`. Run `record_run.py` with `--frames` set to (message length + 1) × repetitions. Then decode the recording with `demo_message.py --recording ...`.

## 8. How the model works

1. **Alignment.** Find where each frame starts. The sync wire is used for training labels. The live decoder instead matches the known 16-bit preamble+sync waveform (normalised cross-correlation).
2. **Normalisation per frame.** Subtract the frame's mid-level and divide by its 5-95 % range. Ambient light shifts the DC level and distance shrinks the swing, and this removes both effects.
3. **Bit features.** For each bit: 20 samples of that bit plus 20 on each side (to capture the LDR's slow tail from the previous bit), for A0 and A1, which gives 120 inputs.
4. **Classifier.** Outputs P(bit = 1). Three are compared: logistic regression (a learned matched filter), a random forest, and a 2-layer MLP (128-64).
5. **Decision.** Threshold the 25 probabilities at 0.5 and check parity. If parity fails, flip the least-confident payload bit.

Why this beats the threshold decoder: the firmware only sees the comparator output (D2). When ambient light pushes the signal above the comparator threshold, or distance shrinks the signal below it, D2 stops switching and the information is gone. A0 still carries a smaller, slower, shifted copy of the signal. The model learns the LDR's asymmetric rise and fall shape and reads that copy.

### Extensions (if time allows)

- A 1-D CNN over the whole 27-bit window (PyTorch) instead of per-bit features
- Use the predicted bit probabilities to also locate the frame start (joint alignment)
- Retrain with a CRC-8 or Hamming-coded payload to measure the coding gain with soft decisions

## 9. Troubleshooting

| Problem | Fix |
| --- | --- |
| `No '#LIFI-REC' header` | Wrong port, or the Serial Monitor is still open, or the recorder sketch is not flashed |
| Sync wire frames = 0 | Missing GND-to-GND wire, D7/D3 swapped, or the TX was not reset during recording |
| Sync frames ≠ N | `N_FRAMES` in the sketch differs from `--frames` |
| A0 does not change when the LED blinks | Tap is on the wrong pin, or stage 1 is saturated. Re-measure the tap node with the LED on and off. |
| `could not align ... run skipped` (no sync wire) | Link too weak to find any preamble. Use the sync wire for such runs. |
| Model great on synthetic, poor on real | Calibrate `synth.py` (see DATASET.md §6), or train on real runs only |
| `#OVERRUN` lines | Laptop is too slow to read. Close other programs, or raise `BIT_US`. |
