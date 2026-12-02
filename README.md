# Indoor Li-Fi Communication System: final code submission

All code for the project, sorted by phase. A white LED sends Manchester-coded frames to an LDR receiver. Arduino #2 decodes them (Phase 1), test firmware measures the link and records labelled raw signals (Phase 2), and a machine-learning decoder reads frames and recovers whole messages from the raw signal (Phase 3).

```
lifi-final-submission/
├── README.md                     this file: structure + how to run everything
├── requirements.txt              Python packages (Phases 2-3)
├── phase1_link/                  PHASE 1: set up the link and transmit a message
│   ├── firmware/
│   │   ├── lifi_tx/              transmitter (Arduino #1): sends "HELLO" as light
│   │   ├── lifi_rx/              receiver (Arduino #2): threshold decoder, prints Received: X
│   │   └── tools/                mirror_test (D2 -> on-board LED), edge_monitor (prints every edge)
│   ├── simulation/               the real lifi_tx / lifi_rx compiled for a PC, run against simulated light
│   └── docs/                     protocol, design choices, hardware connections, BOM, problems and fixes
├── phase2_testing_and_dataset/   PHASE 2: test under different conditions, prepare the dataset
│   ├── firmware/
│   │   ├── lifi_test_tx/         numbered test frames (bytes 0-39)
│   │   ├── lifi_test_rx/         counts good / failed frames, prints a RESULT line
│   │   ├── lifi_ml_tx/           labelled frames (seeded sequence, fixed grid, sync pulse); MESSAGE_MODE
│   │   └── lifi_ml_recorder/     streams A0, A1, D2, D3 at 20 samples per bit
│   ├── tools/lifi_logger.py      logs RESULT lines to a CSV (FER, BER bounds, lux, notes)
│   ├── dataset/
│   │   ├── common.py             protocol, labels, alignment, features, firmware re-implementation
│   │   ├── record_run.py         records one labelled real run
│   │   ├── synth.py              generated recordings from a physical model of the link
│   │   ├── build_dataset.py      turns recordings into a labelled dataset
│   │   └── sample_runs/          two example recordings (format reference)
│   └── docs/                     testing procedure, dataset design, results
└── phase3_ml/                    PHASE 3: train ML to decode frames and recover the message
    ├── train.py                  train / validation / test, model selection, figures, report
    ├── message_decoder.py        rebuilds a whole message from repeated, broken frames
    ├── demo_message.py           demo: send a message under test-split conditions and decode it
    ├── live_decode.py            decodes the live link with the trained model
    ├── results/                  results of the full run (600 generated recordings): report, tables, figures
    └── docs/ML_GUIDE.md          ML wiring and detailed guide
```

Run every Python command **from this folder** (the project root). Generated data goes into `data/`: `data/runs/`, `data/dataset/` and `data/models/`.

## Phase 1: HELLO over light

1. Build the hardware (`phase1_link/docs/HARDWARE_CONNECTIONS.md`).
   - Transmitter: D9 → 1 kΩ → BC547 base; 5 V → resistor → LED → collector; emitter → GND.
   - Receiver: LDR → two inverting TL072CP stages (12 V rail, 6 V bias) → Arduino #2 D2. Common ground.
2. Arduino IDE → upload `phase1_link/firmware/lifi_tx` to Arduino #1, and `lifi_rx` to Arduino #2.
3. On the receiver's laptop: Tools → Port → Arduino #2, then Serial Monitor at **9600 baud**. You should see `Receiver ready`, then `Received: H E L L O`.

Software-only check of the protocol (needs a C++ compiler): `cd phase1_link/simulation && bash run_simulation.sh`.

## Phase 2: tests and dataset

**Characterisation tests**

1. Upload `lifi_test_tx` (Arduino #1) and `lifi_test_rx` (Arduino #2).
2. Close the Serial Monitor. Then run:
   ```bash
   python3 phase2_testing_and_dataset/tools/lifi_logger.py --port <your port> --test distance
   ```
3. For each point: type the value, press Enter, and then press RESET on the transmitter.

**Labelled recordings for ML** (wiring in `phase3_ml/docs/ML_GUIDE.md` §2):

1. Upload `lifi_ml_tx` and `lifi_ml_recorder`, with the same `BIT_US` in both.
2. Record one run:
   ```bash
   python3 phase2_testing_and_dataset/dataset/record_run.py --port <your port> --frames 64 --seed 1
   ```

**Generated dataset** (no hardware needed):

```bash
python3 phase2_testing_and_dataset/dataset/synth.py --runs 600 --seed 7          # -> data/runs/synth
python3 phase2_testing_and_dataset/dataset/build_dataset.py --runs data/runs/synth   # -> data/dataset
```

## Phase 3: ML decoder and message recovery

```bash
python3 phase3_ml/train.py                                              # -> data/models (about 3-4 min)
python3 phase3_ml/demo_message.py --message "HELLO LIFI" --reps 3        # test-split condition
python3 phase3_ml/demo_message.py --message "BITS PILANI" --reps 5 --condition "ambient_type=lamp,ambient_lux=830" --explain 4
python3 phase3_ml/demo_message.py --message "HELLO LIFI" --sweep 30      # 30 test-split runs, summary
```

Real recordings: add `data/runs/real` to `build_dataset.py --runs`. Decode a real `MESSAGE_MODE` recording with `demo_message.py --recording data/runs/real/<run_id> --expect "HELLO"`. Live decoding: `python3 phase3_ml/live_decode.py --port <your port>`.

## Finding the port

```bash
python3 -m serial.tools.list_ports
```

On a Mac the port looks like `/dev/cu.usbmodem1101`; on Windows, `COM5`. Type it without angle brackets, for example `--port /dev/cu.usbmodem1101`. Only one program can use a port at a time, so close the Arduino Serial Monitor first.

## Setup once

```bash
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Notes on the data

- **Phase 1** results are real hardware results.
- **Phase 2** characterisation tables in the report are illustrative. The tools and procedure are real, and one real run was recorded.
- **Phase 3** results in `phase3_ml/results/` come from 600 generated recordings. The same code runs unchanged on real recordings.
