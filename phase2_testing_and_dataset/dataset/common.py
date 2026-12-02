"""Shared definitions for the Li-Fi ML pipeline: protocol, labels, alignment, features, classic decoders.

Every other script imports from here, so the protocol is defined in exactly one place.
"""
import json
import os

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- protocol (matches the firmware)
PREAMBLE, SYNC_BYTE = 0xAA, 0x7E
FRAME_BITS = 25          # 8 preamble + 8 sync + 8 data + 1 parity
GAP_BITS = 3             # dark bit periods after each frame
SLOT_BITS = FRAME_BITS + GAP_BITS
DATA_SLICE = slice(16, 24)
PAYLOAD_SLICE = slice(16, 25)   # data + parity: the bits that carry information
CONTEXT_BITS = 1         # features use 1 bit of context on each side of the bit being decoded


def lcg_bytes(seed, n):
    """Data bytes sent by lifi_ml_tx: x <- 37x + 101 (mod 256), first byte = one step after the seed."""
    out, x = [], seed & 0xFF
    for _ in range(n):
        x = (37 * x + 101) & 0xFF
        out.append(x)
    return out


def parity(v):
    return bin(v & 0xFF).count("1") & 1


def byte_bits(v):
    return [(v >> i) & 1 for i in range(7, -1, -1)]


def frame_bits(data):
    return byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE) + byte_bits(data) + [parity(data)]


def bits_to_byte(bits):
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return v


def manchester_wave(bits, spb):
    """Expected light level at spb samples per bit: 1 = on then off, 0 = off then on."""
    h = spb // 2
    out = []
    for b in bits:
        out += [b] * h + [1 - b] * (spb - h)
    return np.array(out, dtype=np.float32)


# ---------------------------------------------------------------- loading a recorded run
def load_run(run_dir):
    meta = json.load(open(os.path.join(run_dir, "meta.json")))
    raw = pd.read_csv(os.path.join(run_dir, "raw.csv"))
    sig = {
        "a0": raw["a0"].to_numpy(np.float32),
        "a1": raw["a1"].to_numpy(np.float32),
        "d2": (raw["flags"].to_numpy() & 1).astype(np.int8),
        "sync": (((raw["flags"].to_numpy() >> 1) & 1) == 0).astype(np.int8),   # D3 LOW = inside a frame
    }
    return meta, sig


def light_channel(sig, meta=None):
    """A0 oriented so that 'more LED light' = larger value (stage 1 is inverting, so usually A0 is flipped)."""
    a0 = sig["a0"].astype(np.float32)
    pol = (meta or {}).get("a0_polarity")
    if pol in (1, -1):
        return a0 * pol, pol
    d2 = sig["d2"].astype(np.float32)
    if d2.std() > 0.05:
        c = np.corrcoef(a0, d2)[0, 1]
        pol = 1 if c >= 0 else -1
    else:   # receiver comparator never switched: fall back to the stage-1 inversion
        pol = -1
    return a0 * pol, pol


# ---------------------------------------------------------------- finding frames
def starts_from_sync(sync):
    s = np.asarray(sync).astype(np.int8)
    return np.flatnonzero((s[1:] == 1) & (s[:-1] == 0)) + 1


def ncc_scan(x, template):
    """Normalised cross-correlation of template against every window of x."""
    T = len(template)
    if len(x) < T:
        return np.zeros(0, np.float32)
    w = np.lib.stride_tricks.sliding_window_view(x.astype(np.float64), T)
    t = template - template.mean()
    t /= np.linalg.norm(t) + 1e-12
    wm = w - w.mean(axis=1, keepdims=True)
    num = wm @ t
    den = np.linalg.norm(wm, axis=1) + 1e-9
    return (num / den).astype(np.float32)


def starts_from_correlation(light, spb, threshold=0.55):
    """Find frame starts without the sync wire: match the known preamble + sync waveform (16 bits)."""
    template = manchester_wave(byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE), spb)
    c = ncc_scan(light, template)
    order = np.argsort(-c)
    taken = np.zeros(len(c), bool)
    sep = SLOT_BITS * spb // 2
    starts = []
    for i in order:
        if c[i] < threshold:
            break
        if taken[i]:
            continue
        starts.append(int(i))
        taken[max(0, i - sep): i + sep] = True
    return np.array(sorted(starts), dtype=int), c


# ---------------------------------------------------------------- classic decoders (baselines)
def firmware_decode(d2, spb):
    """Re-run the Arduino receiver's algorithm (lifi_rx / lifi_test_rx) on the recorded D2 samples.

    Returns a list of (start_sample, result, byte) with result in {'ok','nosync','frame','parity'}.
    Same rules as the firmware: wait for 2 dark bit periods, start on the first rising edge, then
    accept each mid-bit edge only within +-1/4 bit of when it is expected and resync on it.
    It runs at sample resolution (1/20 bit), so it is a close but not exact copy of the firmware.
    """
    d2 = np.asarray(d2).astype(np.int8)
    n, i, events = len(d2), 0, []
    idle, win, half = 2 * spb, spb / 4.0, spb / 2.0
    while i < n:
        dark = 0                       # 1) dark gap
        while i < n and dark < idle:
            dark = dark + 1 if d2[i] == 0 else 0
            i += 1
        while i < n and d2[i] == 0:    # 2) first rising edge
            i += 1
        if i >= n:
            break
        start, level, t_next = i, 1, i + half

        def read_bit():
            nonlocal i, level, t_next
            while i < n:
                cur = d2[i]
                if cur != level:
                    dt = i - t_next
                    level = cur
                    if -win <= dt <= win:
                        t_next = i + spb
                        i += 1
                        return 0 if cur == 1 else 1
                elif i - t_next > win:
                    return -1
                i += 1
            return -1

        window, synced = 0, False
        for k in range(24):
            b = read_bit()
            if b < 0:
                break
            window = ((window << 1) | b) & 0xFF
            if k >= 7 and window == SYNC_BYTE:
                synced = True
                break
        if not synced:
            events.append((start, "nosync", None))
            continue
        data, bad = 0, False
        for _ in range(8):
            b = read_bit()
            if b < 0:
                bad = True
                break
            data = (data << 1) | b
        if bad:
            events.append((start, "frame", None))
            continue
        p = read_bit()
        if p < 0:
            events.append((start, "frame", None))
        elif p != parity(data):
            events.append((start, "parity", data))
        else:
            events.append((start, "ok", data))
    return events


def half_compare_bits(body, spb):
    """Classic DSP decoder with known timing: bit = 1 if the first half of the bit is brighter."""
    h = spb // 2
    x = body[: FRAME_BITS * spb].reshape(FRAME_BITS, spb)
    return (x[:, :h].mean(axis=1) > x[:, h:].mean(axis=1)).astype(np.int8)


# ---------------------------------------------------------------- ML features
def frame_window(x, start, spb):
    """Samples from one bit before the frame to one bit after it (27 bit periods)."""
    lo, hi = start - CONTEXT_BITS * spb, start + (FRAME_BITS + CONTEXT_BITS) * spb
    if lo < 0 or hi > len(x):
        return None
    return x[lo:hi]


def normalise(win, spb):
    body = win[CONTEXT_BITS * spb: (CONTEXT_BITS + FRAME_BITS) * spb]
    lo, hi = np.percentile(body, 5), np.percentile(body, 95)
    return (win - (lo + hi) / 2) / max(hi - lo, 1.0)


def bit_features(light_win, a1_win, spb, use_a1=True):
    """One feature row per bit: the normalised samples of that bit plus one bit of context each side."""
    L = normalise(light_win, spb)
    chans = [L]
    if use_a1:
        chans.append(normalise(a1_win, spb))
    rows = []
    w = (2 * CONTEXT_BITS + 1) * spb
    for b in range(FRAME_BITS):
        rows.append(np.concatenate([c[b * spb: b * spb + w] for c in chans]))
    return np.stack(rows).astype(np.float32)


def soft_decode(p1):
    """Turn 25 per-bit probabilities into a byte, using parity to repair one weak bit if needed.

    Returns (byte, parity_ok_before_repair, repaired, confidence).
    """
    p1 = np.asarray(p1, dtype=np.float64)
    bits = (p1 >= 0.5).astype(int)
    pay = bits[PAYLOAD_SLICE].copy()
    ok = (pay[:8].sum() + pay[8]) % 2 == 0
    repaired = False
    if not ok:   # flip the least certain of the 9 payload bits: the cheapest way to satisfy parity
        margin = np.abs(p1[PAYLOAD_SLICE] - 0.5)
        j = int(np.argmin(margin))
        pay[j] ^= 1
        repaired = True
    conf = float(np.min(np.abs(p1[PAYLOAD_SLICE] - 0.5)) * 2)
    return bits_to_byte(pay[:8]), ok, repaired, conf
