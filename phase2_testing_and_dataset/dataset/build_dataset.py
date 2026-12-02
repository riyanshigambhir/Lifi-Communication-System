#!/usr/bin/env python3
"""Turn recorded runs (real and/or synthetic) into one labelled ML dataset.

For every run folder (raw.csv + meta.json) it:
  1. orients the A0 signal so that more LED light = larger value,
  2. finds every frame start: from the sync wire when present (ground truth), otherwise by matching the
     known preamble+sync waveform and fitting the transmitter's fixed time grid (so even frames that are
     too damaged to detect still get cut out and labelled),
  3. labels each frame with its true byte (the transmitter's known LCG sequence) and its 25 true bits,
  4. runs the two classic decoders for comparison: the Arduino firmware algorithm (re-run on D2) and a
     half-bit comparison on A0 with known timing,
  5. stores a 27-bit window of A0, A1 and D2 around every frame.

Output (in --out):
  frames.npz   light, a1, d2 windows [frames x 27*spb]; bits [frames x 25]; byte; run_idx; frame_k
  frames.csv   one row per frame: run, conditions, alignment, classic decoder results
  runs.csv     one row per run: conditions, frames found, firmware success rate, quality flags

Usage (from the project root):  python3 phase2_testing_and_dataset/dataset/build_dataset.py --runs data/runs/synth
"""
import argparse
import glob
import os
import sys

import numpy as np
import pandas as pd

from common import (CONTEXT_BITS, DATA_SLICE, FRAME_BITS, SLOT_BITS, bits_to_byte, firmware_decode,
                    frame_bits, frame_window, half_compare_bits, lcg_bytes, light_channel, load_run, parity,
                    starts_from_correlation, starts_from_sync)

COND_KEYS = ["source", "bit_ms", "distance_cm", "rx_tilt_deg", "tx_tilt_deg", "offset_cm", "medium",
             "transmittance", "ambient_type", "ambient_lux", "seed", "sync_wire", "session", "notes"]


def grid_starts(detected, spb, n_frames, light, labels):
    """No sync wire: fit the transmitter's fixed frame grid to the detected starts and label them."""
    if len(detected) < 2:
        return None, 0
    period = SLOT_BITS * spb
    s0 = detected[0]
    rel = np.round((detected - s0) / period).astype(int)
    # refine the period (the two clocks differ slightly) with a least-squares line through the detections
    slope, icpt = period, s0
    keep = np.ones(len(detected), bool)
    for _ in range(3):                    # robust fit: drop false preamble matches, refit
        if len(np.unique(rel[keep])) < 2:
            break
        slope, icpt = np.polyfit(rel[keep], detected[keep], 1)
        rel = np.round((detected - icpt) / slope).astype(int)
        keep = np.abs(detected - (icpt + slope * rel)) <= spb // 2
    detected, rel = detected[keep], rel[keep]
    # which frame number is the first detection? try every offset, keep the one whose labels best match
    hc_bytes = {}
    for r, s in zip(rel, detected):
        w = light[s: s + FRAME_BITS * spb]
        if len(w) == FRAME_BITS * spb:
            hc_bytes[r] = bits_to_byte(half_compare_bits(w, spb)[DATA_SLICE])
    best, best_score = 0, -1
    for off in range(n_frames):
        score = sum(1 for r, b in hc_bytes.items() if 0 <= r + off < n_frames and labels[r + off] == b)
        if score > best_score:
            best, best_score = off, score
    starts = {}
    for k in range(n_frames):
        r = k - best
        pred = int(round(icpt + slope * r))
        near = detected[np.abs(detected - pred) <= spb // 2]
        starts[k] = int(near[0]) if len(near) else pred
    return starts, best_score


def process_run(run_dir, spb_expected=None):
    meta, sig = load_run(run_dir)
    spb, n_frames = int(meta["spb"]), int(meta["n_frames"])
    if spb_expected and spb != spb_expected:
        raise ValueError(f"{run_dir}: spb {spb} differs from {spb_expected}")
    labels = lcg_bytes(int(meta["seed"]), n_frames)
    light, pol = light_channel(sig, meta)
    detected, _ = starts_from_correlation(light, spb)

    sync_starts = starts_from_sync(sig["sync"])
    method, note = None, ""
    if len(sync_starts) == n_frames:
        starts, method = {k: int(s) for k, s in enumerate(sync_starts)}, "sync"
    else:
        if len(sync_starts) not in (0, n_frames):
            note = f"sync wire saw {len(sync_starts)} frames, expected {n_frames}; used correlation"
        starts, score = grid_starts(detected, spb, n_frames, light, labels)
        method = "grid"
        if starts is None or score < 3:
            return meta, None, f"could not align (preamble found {len(detected)} times); run skipped"

    events = firmware_decode(sig["d2"], spb)
    ev_starts = np.array([e[0] for e in events]) if events else np.zeros(0, int)

    rows, L, A1, D2, BITS = [], [], [], [], []
    for k in range(n_frames):
        s = starts[k]
        lw = frame_window(light, s, spb)
        if lw is None:
            continue
        aw = frame_window(sig["a1"], s, spb)
        dw = frame_window(sig["d2"], s, spb)
        true_bits = frame_bits(labels[k])
        # firmware result for this frame: the decode attempt that started within one bit of the frame start
        fw = "silent"
        if len(ev_starts):
            j = np.flatnonzero(np.abs(ev_starts - s) <= spb)
            if len(j):
                _, res, byte = events[j[0]]
                fw = "ok" if (res == "ok" and byte == labels[k]) else ("badindex" if res == "ok" else res)
        hc = half_compare_bits(light[s: s + FRAME_BITS * spb], spb)
        hc_byte = bits_to_byte(hc[DATA_SLICE])
        hc_ok = hc_byte == labels[k] and hc[24] == parity(hc_byte)
        near = detected[np.abs(detected - s) <= spb] if len(detected) else []
        rows.append(dict(run_id=meta["run_id"], frame_k=k, start=s, align=method,
                         corr_found=bool(len(near)), align_err=(int(near[0] - s) if len(near) else None),
                         byte=labels[k], fw_result=fw, fw_ok=fw == "ok", hc_ok=bool(hc_ok),
                         hc_bit_errors=int(np.sum(hc[16:25] != np.array(true_bits[16:25]))),
                         **{c: meta.get(c) for c in COND_KEYS}))
        L.append(lw)
        A1.append(aw)
        D2.append(dw)
        BITS.append(true_bits)
    meta["_polarity_used"] = pol
    return meta, (rows, L, A1, D2, BITS), note


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", default=["data/runs"], help="folders that contain run folders")
    ap.add_argument("--out", default="data/dataset")
    a = ap.parse_args()
    run_dirs = sorted({os.path.dirname(p) for r in a.runs for p in glob.glob(os.path.join(r, "**", "meta.json"), recursive=True)})
    if not run_dirs:
        sys.exit("No runs found (looked for */meta.json). Record runs or generate synthetic ones first.")
    os.makedirs(a.out, exist_ok=True)

    all_rows, L, A1, D2, BITS, RUN_IDX, run_rows = [], [], [], [], [], [], []
    spb = None
    for ri, d in enumerate(run_dirs):
        try:
            meta, res, note = process_run(d, spb)
        except Exception as e:   # a broken run must not stop the whole build
            print(f"  skip {d}: {e}")
            continue
        spb = spb or int(meta["spb"])
        summary = {c: meta.get(c) for c in COND_KEYS}
        summary.update(run_id=meta.get("run_id"), path=d, n_frames=meta.get("n_frames"), note=note)
        if res is None:
            summary.update(frames=0, fw_ok_rate=None)
            run_rows.append(summary)
            print(f"  {meta.get('run_id')}: {note}")
            continue
        rows, l, a1, d2, bits = res
        idx = len(run_rows)
        for r in rows:
            r["run_idx"] = idx
        all_rows += rows
        L += l
        A1 += a1
        D2 += d2
        BITS += bits
        RUN_IDX += [idx] * len(rows)
        fw_rate = np.mean([r["fw_ok"] for r in rows]) if rows else None
        summary.update(frames=len(rows), fw_ok_rate=round(float(fw_rate), 3), align=rows[0]["align"] if rows else None,
                       polarity=meta["_polarity_used"])
        run_rows.append(summary)

    if not all_rows:
        sys.exit("No frames extracted.")
    frames = pd.DataFrame(all_rows)
    np.savez_compressed(os.path.join(a.out, "frames.npz"),
                        light=np.stack(L).astype(np.float32), a1=np.stack(A1).astype(np.float32),
                        d2=np.stack(D2).astype(np.int8), bits=np.array(BITS, np.int8),
                        byte=frames["byte"].to_numpy(np.uint8), run_idx=np.array(RUN_IDX, np.int32),
                        frame_k=frames["frame_k"].to_numpy(np.int16), spb=np.int32(spb),
                        context_bits=np.int32(CONTEXT_BITS))
    frames.to_csv(os.path.join(a.out, "frames.csv"), index=False)
    pd.DataFrame(run_rows).to_csv(os.path.join(a.out, "runs.csv"), index=False)

    print(f"\nDataset written to {a.out}/")
    print(f"  runs: {len(run_rows)}   frames: {len(frames)}   bits: {len(frames) * FRAME_BITS}   samples/bit: {spb}")
    for src, g in frames.groupby("source"):
        print(f"  {src:>6}: {len(g)} frames | firmware decoder ok {g.fw_ok.mean():.1%} | "
              f"half-bit compare ok {g.hc_ok.mean():.1%} | aligned by {', '.join(sorted(g["align"].unique()))}")
    e = frames.loc[frames["align"] == "sync", "align_err"].dropna()
    if len(e):
        print(f"  preamble-match vs sync-wire start error: median {e.abs().median():.1f} samples (1 bit = {spb})")


if __name__ == "__main__":
    main()
