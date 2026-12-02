#!/usr/bin/env python3
"""Generate synthetic Li-Fi recordings in exactly the format the real recorder produces.

Each run is a folder with raw.csv (n,a0,a1,flags) and meta.json, so build_dataset.py, train.py and
the report treat synthetic and real runs the same way. Use it to:
  * build and debug the whole ML pipeline before (or without) lab time,
  * pre-train a model and then fine-tune / test it on real recordings (sim-to-real),
  * add hard conditions that are slow or impractical to record on the bench.

Physical model (calibrated to the LED + LDR link described in the report):
  LED light at the LDR   L = 420 lux x (5^2+1.5^2)/(d^2+1.5^2) x cos^7(tx tilt) x cos(rx tilt) x T(medium)
  LDR                    R = R10 x (lux/10)^-0.7, first-order response in conductance, rise tau about 6 ms,
                         fall tau about 7 ms at 100 lux, both slower in dim light. With the comparator near
                         the dark level this gives D2 a falling-edge delay of about 24 ms at the baseline
  Divider                V_node = 5 V x 10k / (10k + R)   (+ white noise, 50 Hz pickup, slow drift)
  Stage 2 -> D2          comparator at a fixed node voltage (about 3.1 V) with small hysteresis
  Stage 1 -> A0          v1 = 6 - 3 x (V_node - 3.1), clipped to 1.5..10.5 V, through the 10k/5.6k tap
  Ambient light          adds to L; tube lights add 100 Hz ripple; very bright light saturates
  Clocks                 transmitter and receiver clocks each off by about 0.3 %

Usage (from the project root):  python3 phase2_testing_and_dataset/dataset/synth.py --runs 600 --seed 7
"""
import argparse
import json
import math
import os

import numpy as np

from common import FRAME_BITS, SLOT_BITS, frame_bits, lcg_bytes

MEDIA = [("air", 1.00), ("glass", 0.91), ("acrylic", 0.89), ("water", 0.82), ("tracing_paper", 0.47),
         ("tint_film", 0.34), ("blue_cellophane", 0.29), ("frosted_plastic", 0.24), ("paper_1", 0.17)]
AMBIENT = [("dark", 1, 0.15), ("dim", 35, 0.30), ("tube", 310, 0.20), ("tube_lamp", 640, 0.12),
           ("lamp", 1150, 0.12), ("window", 1900, 0.11)]
BIT_MS = [300, 250, 200, 150, 125, 100, 75, 50]
BIT_W = [0.06, 0.08, 0.20, 0.18, 0.16, 0.16, 0.10, 0.06]


def sample_condition(rng):
    """Baseline (5 cm, aimed, air, dim room, 200 ms/bit) with 1-3 factors changed, like the test plan:
    single-factor sweeps plus combined scenarios, so every impairment is covered alone and together."""
    c = dict(distance_cm=5.0 + rng.uniform(-1, 1), rx_tilt_deg=0.0, tx_tilt_deg=0.0, offset_cm=0.0,
             medium="air", transmittance=1.0, ambient_type="dim", ambient_lux=35.0, bit_ms=200)
    factors = ["distance", "distance", "bit", "bit", "rx", "tx", "medium", "ambient", "ambient"]
    n = rng.choice([1, 2, 3], p=[0.45, 0.35, 0.20])
    for f in set(rng.choice(factors, n, replace=False)):
        if f == "distance":
            c["distance_cm"] = float(rng.uniform(2, 40))
        elif f == "bit":
            c["bit_ms"] = int(rng.choice(BIT_MS, p=np.array(BIT_W) / sum(BIT_W)))
        elif f == "rx":
            c["rx_tilt_deg"] = float(rng.choice([15, 30, 45, 60, 75]))
        elif f == "tx":
            c["tx_tilt_deg"] = float(rng.choice([15, 30, 45, 60]))
        elif f == "medium":
            c["medium"], c["transmittance"] = MEDIA[rng.integers(1, len(MEDIA))]
        elif f == "ambient":
            amb = [x for x in AMBIENT if x[0] != "dim"]
            probs = np.array([x[2] for x in amb])
            c["ambient_type"], c["ambient_lux"], _ = amb[rng.choice(len(amb), p=probs / probs.sum())]
    c["distance_cm"] = round(c["distance_cm"], 1)
    c["ambient_lux"] = round(float(c["ambient_lux"] * rng.lognormal(0, 0.15)), 1)
    return c


def simulate(rng, cond, n_frames, spb=20, data=None):
    """Simulate one recording. data = list of bytes to send (default: the LCG sequence of a random seed)."""
    bit = cond["bit_ms"] / 1000.0
    dtx, drx = rng.normal(0, 0.003), rng.normal(0, 0.003)
    seed = int(rng.integers(0, 256))
    if data is None:
        data = lcg_bytes(seed, n_frames)
    else:
        data, n_frames, seed = list(data), len(data), None

    levels = []                                   # one entry per half-bit on the transmitter's grid
    for v in data:
        for b in frame_bits(v):
            levels += [b, 1 - b]
        levels += [0] * (2 * (SLOT_BITS - FRAME_BITS))
    levels = np.array(levels, np.int8)
    half = bit / 2 * (1 + dtx)
    t_start = rng.uniform(3, 6) + 8.0 * (1 + dtx)  # logger starts a few s before RESET, then 8 s delay
    t_end = t_start + len(levels) * half + 3.0

    # light at the LDR (lux)
    d = cond["distance_cm"]
    led = 420 * (25 + 2.25) / (d * d + 2.25)
    led *= math.cos(math.radians(cond["tx_tilt_deg"])) ** 7 * math.cos(math.radians(cond["rx_tilt_deg"]))
    led *= cond["transmittance"] * rng.lognormal(0, 0.10)        # aim / part-to-part variation
    amb = cond["ambient_lux"]
    gamma, r10 = 0.7, 20e3 * rng.lognormal(0, 0.10)
    g_of = lambda lux: (max(lux, 0.05) / 10.0) ** gamma        # conductance in units of 1/R10

    def tau(target_lux, rising):
        k = (max(target_lux, 1.0) / 100.0) ** -0.3
        return float(np.clip((0.0064 if rising else 0.0067) * k, 0.002 if rising else 0.005, 0.15))

    # piecewise-constant light -> exact first-order response per segment
    B = np.concatenate([[0.0], t_start + np.arange(len(levels) + 1) * half, [t_end]])
    wander = np.empty(len(levels))                 # slow random change in received LED power
    w = 0.0                                        # (aim drift, vibration, LED warming): AR(1), sigma ~8 %
    for k in range(len(levels)):
        w = 0.985 * w + rng.normal(0, 0.08 * math.sqrt(1 - 0.985 ** 2))
        wander[k] = w
    lux_t = np.concatenate([[amb], amb + led * levels * np.exp(wander), [amb]])
    gt = np.array([g_of(x) for x in lux_t])
    g0 = np.empty_like(gt)
    taus = np.empty_like(gt)
    g0[0] = gt[0]
    for j in range(len(gt)):
        taus[j] = tau(lux_t[j], gt[j] > g0[j])
        if j + 1 < len(gt):
            g0[j + 1] = gt[j] + (g0[j] - gt[j]) * math.exp(-(B[j + 1] - B[j]) / taus[j])

    ts = bit / spb * (1 + drx)                     # receiver's sample period (its own clock)
    t = np.arange(int(t_end / ts)) * ts
    j = np.clip(np.searchsorted(B, t, side="right") - 1, 0, len(gt) - 1)
    g = gt[j] + (g0[j] - gt[j]) * np.exp(-(t - B[j]) / taus[j])
    if cond["ambient_type"] in ("tube", "tube_lamp"):  # 100 Hz flicker, mostly smoothed by the LDR
        g *= 1 + 0.04 * (amb / (amb + led)) * np.sin(2 * np.pi * 100.3 * t + rng.uniform(0, 6.3))
    g *= 1 + 0.03 * (amb / (amb + led)) * np.sin(2 * np.pi * t / rng.uniform(40, 120) + rng.uniform(0, 6.3))

    r_ldr = r10 / g
    v = 5.0 * 10e3 / (10e3 + r_ldr)
    v += rng.normal(0, 0.02, len(t)) + 0.004 * np.sin(2 * np.pi * 50.0 * t + rng.uniform(0, 6.3))

    vth, hyst = 3.10 + rng.normal(0, 0.02), 0.01
    d2 = np.zeros(len(t), np.int8)
    state = 0
    for i, x in enumerate(v):                      # stage 2 behaves as a comparator with hysteresis
        if state == 0 and x > vth + hyst:
            state = 1
        elif state == 1 and x < vth - hyst:
            state = 0
        d2[i] = state

    v1 = np.clip(6.0 - 3.0 * (v - 3.10), 1.5, 10.5)
    a0 = np.clip(np.round(v1 * (5.6 / 15.6) / 5 * 1023 + rng.normal(0, 1.5, len(t))), 0, 1023).astype(int)
    a1 = np.clip(np.round(np.where(d2 == 1, 4.4, 0.6) / 5 * 1023 + rng.normal(0, 2, len(t))), 0, 1023).astype(int)

    sync_high = np.ones(len(t), np.int8)          # D3 idles HIGH, LOW while a frame is on air (TX clock)
    for k in range(n_frames):
        fs = t_start + k * SLOT_BITS * 2 * half
        sync_high[(t >= fs) & (t < fs + FRAME_BITS * 2 * half)] = 0
    flags = d2 + 2 * sync_high

    meta = dict(cond, source="synth", spb=spb, bit_us=int(cond["bit_ms"] * 1000), n_frames=n_frames, seed=seed,
                sync_wire=True, a0_polarity=-1,
                sim=dict(tx_clock_err=round(dtx, 5), rx_clock_err=round(drx, 5), led_lux=round(led, 2),
                         comparator_v=round(vth, 3), r10_ohm=round(r10)))
    return meta, np.column_stack([np.arange(len(t)), a0, a1, flags])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--frames", type=int, default=32, help="frames per synthetic run")
    ap.add_argument("--out", default="data/runs/synth")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    os.makedirs(a.out, exist_ok=True)
    for r in range(a.runs):
        cond = sample_condition(rng)
        meta, rows = simulate(rng, cond, a.frames)
        run_id = f"synth_{a.seed}_{r:04d}"
        meta["run_id"] = run_id
        d = os.path.join(a.out, run_id)
        os.makedirs(d, exist_ok=True)
        np.savetxt(os.path.join(d, "raw.csv"), rows, fmt="%d", delimiter=",", header="n,a0,a1,flags", comments="")
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
        if (r + 1) % 25 == 0 or r + 1 == a.runs:
            print(f"{r + 1}/{a.runs} runs written to {a.out}")


if __name__ == "__main__":
    main()
