#!/usr/bin/env python3
"""Li-Fi test logger.

Runs on the laptop whose USB cable goes to the RECEIVER Arduino (flashed with lifi_test_rx).
For every test point it waits for the receiver's RESULT line and appends one row to a CSV.

Install once:   pip3 install pyserial
Run:            python3 lifi_logger.py --port /dev/cu.usbmodem1101 --test distance
                (Windows port looks like COM3; list ports with:  python3 -m serial.tools.list_ports)

Per point it asks for the value being tested (e.g. 30), the bit period in ms and a note,
then tells you when to press RESET on the transmitter Arduino.
"""
import argparse, csv, os, sys, time
from datetime import datetime

try:
    import serial
except ImportError:
    sys.exit("pyserial missing. Run:  pip3 install pyserial")

FIELDS = ["timestamp", "test", "value", "bit_ms", "frames", "ok", "missing", "nosync",
          "frame_err", "parity_err", "bad_index", "FER_%", "BER_min_%", "BER_upper95_%",
          "d2_voltage", "lux", "repeat", "note"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--test", required=True, help="baseline, distance, angle, offset, medium, light, bitrate ...")
    ap.add_argument("--bit-ms", type=int, default=200, help="bit period used for this session (must match both sketches)")
    ap.add_argument("--frames", type=int, default=40, help="N_FRAMES in both sketches")
    ap.add_argument("--out", default="lifi_results.csv")
    a = ap.parse_args()

    ser = serial.Serial(a.port, 9600, timeout=1)
    time.sleep(2.5)                      # opening the port resets the Arduino
    ser.reset_input_buffer()
    new = not os.path.exists(a.out)
    f = open(a.out, "a", newline="")
    w = csv.DictWriter(f, fieldnames=FIELDS)
    if new:
        w.writeheader()

    run_s = 8 + a.frames * 28 * a.bit_ms / 1000 + 40   # transmitter delay + run + margin
    print(f"\nLogging to {a.out}. One run takes about {run_s/60:.1f} min. Ctrl-C to quit.\n")

    while True:
        value = input(f"[{a.test}] value for this point (e.g. 30 for 30 cm, q to quit): ").strip()
        if value.lower() == "q":
            break
        lux = input("  lux reading (Enter to skip): ").strip()
        d2 = input("  voltage at D2 with LED on, in V (Enter to skip): ").strip()
        rep = input("  repeat number (Enter = 1): ").strip() or "1"
        note = input("  note (Enter to skip): ").strip()
        input("  Check alignment, then press Enter here and RESET the TRANSMITTER Arduino right after...")

        ser.reset_input_buffer()
        t0 = time.time()
        result = None
        got = 0
        while time.time() - t0 < run_s:
            line = ser.readline().decode(errors="ignore").strip()
            if not line:
                continue
            if line.startswith("ok"):
                got += 1
            print("    rx:", line)
            if line.startswith("RESULT,"):
                result = [int(x) for x in line.split(",")[1:]]
                break

        if result is None:               # nothing / too little arrived: treat as total failure
            n = a.frames
            result = [n, got, n - got, 0, 0, 0, 0]
            print("    (no RESULT line: logged from the 'ok' lines seen; missing frames count as lost)")
        n, ok, missing, nosync, ferr, perr, bidx = result
        fer = 100.0 * (n - ok) / n
        ber_min = 100.0 * (n - ok) / (8 * n)        # each lost/damaged frame counted as at least one bit error
        ber_up = f"{100.0 * 3 / (8 * n):.2f}" if ok == n else ""   # rule of three, only valid with zero errors
        w.writerow({"timestamp": datetime.now().isoformat(timespec="seconds"), "test": a.test,
                    "value": value, "bit_ms": a.bit_ms, "frames": n, "ok": ok, "missing": missing,
                    "nosync": nosync, "frame_err": ferr, "parity_err": perr, "bad_index": bidx,
                    "FER_%": f"{fer:.1f}", "BER_min_%": f"{ber_min:.2f}", "BER_upper95_%": ber_up,
                    "d2_voltage": d2, "lux": lux, "repeat": rep, "note": note})
        f.flush()
        print(f"  -> {ok}/{n} frames good, FER {fer:.1f}%, BER >= {ber_min:.2f}%"
              + (f", BER < {ber_up}% (95%)" if ber_up else "") + "\n")
    f.close()


if __name__ == "__main__":
    main()
