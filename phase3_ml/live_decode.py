#!/usr/bin/env python3
"""Decode the Li-Fi link live with the trained ML model.

Receiver Arduino: lifi_ml_recorder. Transmitter: lifi_ml_tx with MESSAGE_MODE = true (sends "HELLO"
forever) or a normal test run. No sync wire is used: frames are found by matching the known preamble.

  python3 live_decode.py --port /dev/cu.usbmodem1101 --model models/lifi_bit_model.joblib

Prints every frame it finds: the byte, its character, the model's confidence, and whether parity
had to repair a bit. Ctrl-C to stop.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "phase2_testing_and_dataset", "dataset"))  # shared code from Phase 2
import argparse
import re
import sys
import time

import joblib
import numpy as np

try:
    import serial
except ImportError:
    sys.exit("pyserial missing: pip3 install pyserial")

from common import (FRAME_BITS, PREAMBLE, SYNC_BYTE, bit_features, byte_bits, frame_window, manchester_wave,
                    ncc_scan, soft_decode)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--model", default="data/models/lifi_bit_model.joblib")
    ap.add_argument("--polarity", type=int, choices=[-1, 1], default=None,
                    help="-1 if A0 falls when the LED turns on (default: learned from D2, else -1)")
    ap.add_argument("--threshold", type=float, default=0.5, help="preamble match needed to accept a frame (0-1)")
    a = ap.parse_args()

    pack = joblib.load(a.model)
    model, spb, use_a1 = pack["model"], pack["spb"], pack["use_a1"]
    template = manchester_wave(byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE), spb)
    head_bits = np.array(byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE))

    ser = serial.Serial(a.port, 115200, timeout=1)
    t0 = time.time()
    while time.time() - t0 < 6:
        line = ser.readline().decode(errors="ignore").strip()
        if line.startswith("#LIFI-REC"):
            cfg = dict(re.findall(r"(\w+)=(\d+)", line))
            if int(cfg["spb"]) != spb:
                sys.exit(f"Recorder spb {cfg['spb']} differs from the model's {spb}.")
            print(f"Recorder: {int(cfg['bit_us']) / 1000:.0f} ms/bit. Model: {pack['name']}. Listening... (Ctrl-C to stop)\n")
            break
    else:
        sys.exit("No recorder header: check the port and that lifi_ml_recorder is flashed.")

    a0, a1, d2 = [], [], []
    scan_from, text, frame_len = 0, "", (FRAME_BITS + 2) * spb
    try:
        while True:
            parts = ser.readline().decode(errors="ignore").strip().split(",")
            if len(parts) != 4 or not parts[0].isdigit():
                continue
            a0.append(float(parts[1]))
            a1.append(float(parts[2]))
            d2.append(int(parts[3]) & 1)
            n = len(a0)
            if n % spb or n < scan_from + len(template) + frame_len:
                continue
            pol = a.polarity
            if pol is None:
                A, D = np.array(a0[-4000:]), np.array(d2[-4000:], float)
                pol = (1 if np.corrcoef(A, D)[0, 1] >= 0 else -1) if D.std() > 0.05 else -1
            light = np.array(a0) * pol
            seg_end = n - frame_len
            c = ncc_scan(light[scan_from:seg_end + len(template)], template)
            if not len(c):
                continue
            j = int(np.argmax(c))
            if c[j] < a.threshold:
                scan_from = max(scan_from, seg_end - spb)      # nothing here yet; keep a little overlap
                continue
            s = scan_from + j
            lw, aw = frame_window(light, s, spb), frame_window(np.array(a1), s, spb)
            if lw is None:
                scan_from = s + 1
                continue
            p1 = model.predict_proba(bit_features(lw, aw, spb, use_a1))[:, 1]
            head_err = int(np.sum((p1[:16] >= 0.5) != head_bits))
            byte, par_ok, repaired, conf = soft_decode(p1)
            scan_from = s + FRAME_BITS * spb
            if head_err > 2:       # not really a frame (same rule as train.py)
                continue
            # decision policy chosen on validation by train.py
            if not par_ok and not pack.get("parity_repair", True):
                print(f"[{time.strftime('%H:%M:%S')}] frame rejected: parity failed")
                continue
            if conf < pack.get("conf_threshold", 0.0):
                print(f"[{time.strftime('%H:%M:%S')}] frame rejected: confidence {conf:.2f} below {pack['conf_threshold']:.2f}")
                continue
            ch = "|" if byte == 0x02 else (chr(byte) if 32 <= byte < 127 else "?")   # STX starts a repetition
            text += ch
            note = "parity ok" if par_ok else "parity repaired 1 bit"
            print(f"[{time.strftime('%H:%M:%S')}] 0x{byte:02X} '{ch}'  match {c[j]:.2f}  confidence {conf:.2f}  {note}   text: {text[-40:]}")
            if len(a0) > 200000:          # keep memory bounded
                cut = len(a0) - 20000
                a0, a1, d2 = a0[cut:], a1[cut:], d2[cut:]
                scan_from = max(0, scan_from - cut)
    except KeyboardInterrupt:
        print(f"\nDecoded text: {text}")


if __name__ == "__main__":
    main()
