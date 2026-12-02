#!/usr/bin/env python3
"""Record one labelled run from the lifi_ml_recorder sketch into runs/real/<run_id>/.

Run this on the laptop connected to the RECEIVER Arduino (flashed with lifi_ml_recorder).
The transmitter Arduino must run lifi_ml_tx with the same BIT_US, N_FRAMES and SEED you enter here.

  python3 record_run.py --port /dev/cu.usbmodem1101 --frames 64 --seed 1
  (Windows: --port COM5. List ports: python3 -m serial.tools.list_ports)

It asks for the test conditions, tells you when to press RESET on the transmitter, records until all
frames have passed, then saves raw.csv + meta.json and prints a quick quality check.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime

try:
    import serial
except ImportError:
    sys.exit("pyserial missing: pip3 install pyserial")

import numpy as np

from common import SLOT_BITS, firmware_decode, lcg_bytes, starts_from_sync


def ask(prompt, default=""):
    v = input(f"  {prompt}" + (f" [{default}]" if default != "" else "") + ": ").strip()
    return v if v else default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--frames", type=int, default=64, help="N_FRAMES in lifi_ml_tx")
    ap.add_argument("--seed", type=int, default=1, help="SEED in lifi_ml_tx")
    ap.add_argument("--out", default="data/runs/real")
    ap.add_argument("--session", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--no-sync-wire", action="store_true", help="the D7->D3 labelling wire is not connected")
    a = ap.parse_args()

    ser = serial.Serial(a.port, 115200, timeout=1)
    print("Waiting for the recorder (opening the port resets the Arduino)...")
    t0, header = time.time(), None
    while time.time() - t0 < 6:
        line = ser.readline().decode(errors="ignore").strip()
        if line.startswith("#LIFI-REC"):
            header = line
            break
    if not header:
        sys.exit("No '#LIFI-REC' header. Is lifi_ml_recorder flashed on this board and is this the right port?")
    cfg = dict(re.findall(r"(\w+)=(\d+)", header))
    bit_us, spb = int(cfg["bit_us"]), int(cfg["spb"])
    print(f"Recorder OK: {bit_us / 1000:.0f} ms/bit, {spb} samples/bit.\n\nConditions for this run (Enter keeps the default):")

    meta = dict(source="real", bit_us=bit_us, bit_ms=bit_us // 1000, spb=spb, n_frames=a.frames, seed=a.seed,
                sync_wire=not a.no_sync_wire, session=a.session,
                distance_cm=float(ask("distance LED->LDR (cm)", "5")),
                rx_tilt_deg=float(ask("receiver tilt (deg)", "0")),
                tx_tilt_deg=float(ask("transmitter tilt (deg)", "0")),
                offset_cm=float(ask("lateral offset (cm)", "0")),
                medium=ask("medium (air, glass, acrylic, water, tracing_paper, tint_film, paper_1 ...)", "air"),
                ambient_type=ask("ambient (dark, dim, tube, tube_lamp, lamp, window, other)", "dim"),
                ambient_lux=float(ask("ambient lux at receiver, LED off (0 if unknown)", "0") or 0),
                notes=ask("notes", ""))
    tr = ask("medium transmittance 0-1 (Enter if unknown)", "")
    meta["transmittance"] = float(tr) if tr else (1.0 if meta["medium"] == "air" else None)

    duration = 8 + a.frames * SLOT_BITS * bit_us / 1e6 + 6
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = f"real_{stamp}_d{meta['distance_cm']:g}_b{meta['bit_ms']}_{meta['ambient_type']}_{meta['medium']}"
    meta["run_id"] = run_id

    input(f"\nPress Enter, then press RESET on the TRANSMITTER within 3 s. Recording takes about {duration / 60:.1f} min...")
    ser.reset_input_buffer()
    rows, overruns, t_start, frames_seen, last_sync = [], 0, time.time(), 0, 1
    try:
        while time.time() - t_start < duration:
            line = ser.readline().decode(errors="ignore").strip()
            if not line:
                continue
            if line.startswith("#"):
                if line.startswith("#OVERRUN"):
                    overruns += 1
                continue
            parts = line.split(",")
            if len(parts) != 4:
                continue
            try:
                n, a0, a1, flags = (int(p) for p in parts)
            except ValueError:
                continue
            rows.append((n, a0, a1, flags))
            sync = (flags >> 1) & 1
            if last_sync == 1 and sync == 0:
                frames_seen += 1
            last_sync = sync
            if len(rows) % (spb * 10) == 0:
                el = time.time() - t_start
                print(f"\r  {el:5.0f}/{duration:.0f} s  samples {len(rows)}  frames (sync wire) {frames_seen}/{a.frames}", end="")
            if not a.no_sync_wire and frames_seen >= a.frames and sync == 1 and time.time() - t_start > 8:
                # all frames passed: record 3 more bit periods of tail, then stop
                tail_end = time.time() + 3 * bit_us / 1e6 + 1
                while time.time() < tail_end:
                    l2 = ser.readline().decode(errors="ignore").strip().split(",")
                    if len(l2) == 4 and l2[0].isdigit():
                        rows.append(tuple(int(p) for p in l2))
                break
    except KeyboardInterrupt:
        print("\n  stopped early (Ctrl-C): saving what was recorded")
    print()

    d = os.path.join(a.out, run_id)
    os.makedirs(d, exist_ok=True)
    arr = np.array(rows, dtype=np.int64)
    np.savetxt(os.path.join(d, "raw.csv"), arr, fmt="%d", delimiter=",", header="n,a0,a1,flags", comments="")
    meta.update(samples=len(rows), overruns=overruns,
                dropped_samples=int(arr[-1, 0] - arr[0, 0] + 1 - len(arr)) if len(arr) else 0)
    json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)

    # quick quality check
    d2 = (arr[:, 3] & 1).astype(np.int8)
    sync = (((arr[:, 3] >> 1) & 1) == 0).astype(np.int8)
    events = firmware_decode(d2, spb)
    labels = set(lcg_bytes(a.seed, a.frames))
    good = sum(1 for e in events if e[1] == "ok" and e[2] in labels)
    print(f"Saved {d}")
    print(f"  samples {len(arr)}, dropped {meta['dropped_samples']}, overruns {overruns}")
    print(f"  frames on the sync wire: {len(starts_from_sync(sync))} of {a.frames}" if not a.no_sync_wire else "  no sync wire")
    print(f"  threshold decoder (firmware algorithm on D2): {good} of {a.frames} frames OK")
    print(f"  A0 range {arr[:, 1].min()}-{arr[:, 1].max()} (should move by at least ~30 counts when the LED switches)")
    if not a.no_sync_wire and len(starts_from_sync(sync)) != a.frames:
        print("  WARNING: sync wire frame count is wrong. Check the D7->D3 and GND wires, and that TX N_FRAMES matches --frames.")


if __name__ == "__main__":
    main()
