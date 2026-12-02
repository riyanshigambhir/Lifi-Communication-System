#!/usr/bin/env python3
"""Demo: recover a whole message from broken frames, under conditions from the TEST split.

What it does
  1. Picks a recording from the test split (models/split.csv): conditions the model never trained on.
  2. Simulates sending your message under exactly those conditions:  STX + message, repeated N times.
  3. Decodes the recording three ways and prints them side by side:
       firmware      the Arduino threshold decoder (on D2), best of N per character
       ML per frame  the trained model on each frame alone
       ML combined   bit probabilities of all repetitions added up per character (soft combining)

  python3 phase3_ml/demo_message.py --message "HELLO LIFI" --reps 3
  python3 phase3_ml/demo_message.py --message "BITS PILANI" --pick hard --reps 4 --explain 2
  python3 phase3_ml/demo_message.py --message "HI" --pick synth_7_0123            # a specific test run
  python3 phase3_ml/demo_message.py --message "HELLO" --condition "distance_cm=30,ambient_type=tube,ambient_lux=310"
  python3 phase3_ml/demo_message.py --recording data/runs/real/<run_id> --expect "HELLO"  # a real MESSAGE_MODE recording
  python3 phase3_ml/demo_message.py --message "HELLO LIFI" --sweep 30              # every test run (up to 30), summary table

--pick: easy (firmware works) | hard (firmware decodes < 20 %, signal still readable) | dead (nothing readable) | any
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "phase2_testing_and_dataset", "dataset"))  # shared code from Phase 2
import argparse
import json
import os
import sys

import joblib
import numpy as np
import pandas as pd

from common import FRAME_BITS, light_channel, load_run
from message_decoder import STX, decode_message, to_text
from synth import simulate

COND_KEYS = ["distance_cm", "rx_tilt_deg", "tx_tilt_deg", "offset_cm", "medium", "transmittance",
             "ambient_type", "ambient_lux", "bit_ms"]


def pick_test_run(split_csv, runs_dir, pick, rng):
    sp = pd.read_csv(split_csv, index_col=0)
    test = sp[sp.split == "test"]
    if pick in test.index:
        rid = pick
    else:
        groups = {"easy": test[test.fw >= 0.9], "hard": test[(test.fw < 0.2) & (test.hc >= 0.6)],
                  "dead": test[test.hc < 0.2], "any": test}
        pool = groups.get(pick)
        if pool is None or not len(pool):
            sys.exit(f"No test runs for --pick {pick}. Options: easy, hard, dead, any, or a run id from {split_csv}.")
        rid = pool.index[rng.integers(len(pool))]
    meta_path = os.path.join(runs_dir, rid, "meta.json")
    if not os.path.exists(meta_path):
        sys.exit(f"{meta_path} not found: pass --runs with the folder that holds the test runs.")
    meta = json.load(open(meta_path))
    return rid, {k: meta[k] for k in COND_KEYS}, sp.loc[rid]


def parse_condition(text):
    c = dict(distance_cm=5.0, rx_tilt_deg=0.0, tx_tilt_deg=0.0, offset_cm=0.0, medium="air", transmittance=1.0,
             ambient_type="dim", ambient_lux=35.0, bit_ms=200)
    for part in filter(None, text.split(",")):
        k, v = part.split("=")
        c[k.strip()] = v.strip() if k.strip() in ("medium", "ambient_type") else float(v)
    c["bit_ms"] = int(c["bit_ms"])
    return c


def show(res, message, pack, explain):
    if "error" in res:
        print(f"\nCould not assemble the message: {res['error']}")
        if "ml_bytes" in res:
            print("Frames the ML decoder read on their own: " + to_text([b for b in res["ml_bytes"] if b is not None]))
        return
    L = res["length"]
    print(f"\nFrames on the grid: {len(res['slots'])} ({int(res['found'].sum())} with a visible preamble). "
          f"STX decoded cleanly in {len(res['stx_slots'])} frame(s); STX pattern repeats every {res['period']} frames "
          f"-> message length {L}.")

    w = max(L, 12)
    print("\nFRAME BY FRAME   ('_' = frame lost or rejected)")
    print(f"  {'rep':>3} | {'firmware':<{w}} | {'ML, single frames':<{w}}")
    for r in sorted(res["table"]):
        row = res["table"][r]
        fw = to_text([row.get(p, (None, None))[1] for p in range(1, L + 1)])
        ml = to_text([row.get(p, (None, None))[0] for p in range(1, L + 1)])
        print(f"  {r + 1:>3} | {fw:<{w}} | {ml:<{w}}")

    final, fw_final = to_text(res["final"]), to_text(res["fw_final"])
    print("\nFINAL MESSAGE")
    print(f"  firmware, best of all repetitions : \"{fw_final}\"")
    print(f"  ML, repetitions combined          : \"{final}\"")
    if message is not None:
        ok_ml = sum(a == b for a, b in zip(final, message)) if len(final) == len(message) else None
        ok_fw = sum(a == b for a, b in zip(fw_final, message)) if len(fw_final) == len(message) else None
        print(f"  sent                              : \"{message}\"")
        if ok_ml is not None:
            print(f"  characters correct                : ML {ok_ml}/{len(message)}, firmware {ok_fw}/{len(message)}")
            marks = "".join(" " if a == b else "^" for a, b in zip(final, message))
            if marks.strip():
                print(f"  ML errors                         :  {marks}")
        else:
            print(f"  (decoded length {L} differs from the message length {len(message)})")
    conf = [f"{to_text([b])}:{c['confidence']:.2f}({c['copies']})" if c.get("copies") else f"_:-(0)"
            for b, c in zip(res["final"], res["per_char"])]
    print("  confidence per character (copies used): " + " ".join(conf))

    if explain:
        p = explain
        c = res["per_char"][p - 1]
        print(f"\nHOW CHARACTER {p} WAS RECOVERED  (data bits D7..D0 + parity; numbers = model P(bit = 1))")
        for r in sorted(res["table"]):
            entry = res["table"][r].get(p)
            if entry is None:
                continue
            i = entry[3]
            probs = res["P"][i][16:25]
            used = "used" if entry[2] <= 4 else "ignored (no frame here)"
            got = to_text([entry[0]])
            print(f"  rep {r + 1}: " + " ".join(f"{x:4.2f}" for x in probs) + f"   alone -> '{got}'  [{used}]")
        if c.get("copies"):
            S = c["llr"]
            print("  sum of LLR: " + " ".join(f"{x:+4.1f}" for x in S) + "   (LLR = log(P/(1-P)), > 0 means 1)")
            bits = "".join("1" if x > 0 else "0" for x in S)
            print(f"  combined bits {bits[:8]} parity {bits[8]} -> '{to_text([int(bits[:8], 2)])}'"
                  + (" (parity check fails)" if c["repaired"] else " (parity check passes)"))
            if c["repaired"]:
                k = int(np.argmin(np.abs(S)))
                fixed = bits[:k] + ("0" if bits[k] == "1" else "1") + bits[k + 1:]
                print(f"  parity repair flips the weakest bit (position {k + 1}, |LLR| {abs(S[k]):.1f}): "
                      f"{fixed[:8]} parity {fixed[8]} -> '{to_text([res['final'][p - 1]])}'")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--message", default="HELLO LIFI")
    ap.add_argument("--reps", type=int, default=3, help="how many times the message is repeated")
    ap.add_argument("--model", default="data/models/lifi_bit_model.joblib")
    ap.add_argument("--split", default="data/models/split.csv", help="split.csv written by train.py")
    ap.add_argument("--runs", default="data/runs/synth", help="folder holding the runs listed in split.csv")
    ap.add_argument("--pick", default="hard", help="easy | hard | dead | any | <test run id>")
    ap.add_argument("--condition", default=None, help='manual conditions instead of a test run, e.g. "distance_cm=30,ambient_type=tube,ambient_lux=310"')
    ap.add_argument("--recording", default=None, help="decode a real MESSAGE_MODE recording folder instead")
    ap.add_argument("--expect", default=None, help="the message you sent (for scoring a real recording)")
    ap.add_argument("--length", type=int, default=None, help="message length if fewer than 2 STX frames are readable")
    ap.add_argument("--explain", type=int, default=0, help="show the bit-level combining for character N (1-based)")
    ap.add_argument("--sweep", type=int, default=0, help="run the demo on N test-split runs and print a summary table")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    pack = joblib.load(a.model)
    print(f"Model: {pack['name']} ({', '.join(f'{k}={v}' for k, v in pack.get('params', {}).items())}), "
          f"policy: {'parity repair, ' if pack.get('parity_repair', True) else ''}confidence >= {pack.get('conf_threshold', 0):.2f}")

    if a.recording:
        meta, sig = load_run(a.recording)
        light, _ = light_channel(sig, meta)
        spb = int(meta["spb"])
        print(f"Recording: {a.recording}  ({len(light)} samples, {meta.get('bit_ms')} ms/bit)")
        res = decode_message(pack, light, sig["a1"], sig["d2"], spb, a.length)
        show(res, a.expect, pack, a.explain)
        return

    if any(not (32 <= ord(ch) < 127) for ch in a.message):
        sys.exit("Use printable ASCII characters only.")
    if a.sweep:
        sweep(a, pack, rng)
        return
    if a.condition:
        cond, src = parse_condition(a.condition), "manual conditions"
    else:
        rid, cond, info = pick_test_run(a.split, a.runs, a.pick, rng)
        src = (f"test-split run {rid} (the model never saw it; firmware decoded {info.fw:.0%} of its frames, "
               f"half-compare {info.hc:.0%})")
    data = ([STX] + [ord(ch) for ch in a.message]) * a.reps
    print(f"Conditions from {src}:")
    print("  " + ", ".join(f"{k}={cond[k]}" for k in COND_KEYS))
    print(f"Sending \"{a.message}\" as STX + {len(a.message)} characters, {a.reps} times = {len(data)} frames "
          f"({len(data) * 28 * cond['bit_ms'] / 1000:.0f} s of light at {cond['bit_ms']} ms/bit). Simulating...")
    res = transmit_and_decode(pack, cond, a.message, a.reps, rng, a.length)
    show(res, a.message, pack, a.explain)


def transmit_and_decode(pack, cond, message, reps, rng, length=None):
    """Simulate STX + message sent `reps` times under `cond`, then decode the recording."""
    data = ([STX] + [ord(ch) for ch in message]) * reps
    meta, rows = simulate(rng, cond, len(data), data=data)
    a0, a1, flags = rows[:, 1].astype(np.float32), rows[:, 2].astype(np.float32), rows[:, 3]
    sig = dict(a0=a0, a1=a1, d2=(flags & 1).astype(np.int8), sync=None)
    light, _ = light_channel(sig, dict(a0_polarity=-1))
    return decode_message(pack, light, a1, sig["d2"], int(meta["spb"]), length)


def char_scores(res, message):
    """(firmware final, ML single frames, ML combined) characters correct, each out of len(message)."""
    n = len(message)
    if "final" not in res or res["length"] != n:
        return 0, 0.0, 0
    fw = sum(1 for b, ch in zip(res["fw_final"], message) if b == ord(ch))
    ml = sum(1 for b, ch in zip(res["final"], message) if b == ord(ch))
    singles = [res["table"][r].get(p, (None,))[0] == ord(message[p - 1])
               for r in res["table"] for p in range(1, n + 1)]
    return fw, n * float(np.mean(singles)) if singles else 0.0, ml


def sweep(a, pack, rng):
    sp = pd.read_csv(a.split, index_col=0)
    test = sp[sp.split == "test"].sort_values("hc")
    if a.sweep < len(test):
        test = test.iloc[np.linspace(0, len(test) - 1, a.sweep).round().astype(int)]
    n = len(a.message)
    print(f"Sending \"{a.message}\" ({a.reps} repetitions) under the conditions of {len(test)} test-split runs.\n")
    print(f"{'run':<14} {'conditions':<44} {'firmware':>9} {'ML 1 frame':>10} {'ML combined':>11}  decoded")
    tot = np.zeros(3)
    rows = []
    for rid in test.index:
        meta = json.load(open(os.path.join(a.runs, rid, "meta.json")))
        cond = {k: meta[k] for k in COND_KEYS}
        res = transmit_and_decode(pack, cond, a.message, a.reps, rng, a.length)
        fw, single, ml = char_scores(res, a.message)
        tot += (fw, single, ml)
        text = to_text(res["final"]) if "final" in res else "(" + res["error"][:30] + ")"
        desc = (f"{cond['distance_cm']:.0f}cm {cond['bit_ms']}ms {cond['ambient_type']} {cond['medium']}"
                + (f" rx{cond['rx_tilt_deg']:.0f}" if cond["rx_tilt_deg"] else "")
                + (f" tx{cond['tx_tilt_deg']:.0f}" if cond["tx_tilt_deg"] else ""))
        print(f"{rid:<14} {desc:<44} {fw:>6}/{n} {single:>7.1f}/{n} {ml:>8}/{n}  {text}")
        rows.append(dict(run=rid, conditions=desc, firmware=fw, ml_single=round(single, 2), ml_combined=ml, decoded=text))
    k = len(test) * n
    print(f"\nCharacters correct over all runs: firmware {tot[0] / k:.1%} | ML single frames {tot[1] / k:.1%} | "
          f"ML combined {tot[2] / k:.1%}")
    out = os.path.join(os.path.dirname(a.split) or ".", "message_sweep.csv")
    pd.DataFrame(rows).to_csv(out, index=False)
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
