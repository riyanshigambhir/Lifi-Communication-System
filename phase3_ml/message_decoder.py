"""Recover a whole message from a recording in which many individual frames are broken.

The transmitter (lifi_ml_tx, MESSAGE_MODE) sends   STX(0x02) M1 M2 ... ML   again and again, every frame on
one fixed time grid. The receiver side then works in four steps:

  1. FRAME GRID   find the frames whose preamble is visible, fit the time grid through them, and predict
                  where every other frame must be - including frames too damaged to be detected.
  2. BIT MODEL    run the trained ML model on every slot of the grid: 25 bit probabilities per frame.
  3. ALIGNMENT    find the STX frames; they give the message length and the position of every frame
                  inside the message (position = slot number since STX, modulo length + 1).
  4. COMBINING    for each character position, add up the bit log-likelihood ratios (LLR) of all its
                  repetitions ("soft combining"), decide the bits, check parity and repair one weak bit if
                  needed. Several half-broken copies of a character usually add up to one good one.

The firmware (threshold decoder on D2) is run on the same recording for comparison.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "phase2_testing_and_dataset", "dataset"))  # shared code from Phase 2
import math
from collections import Counter

import numpy as np

from common import (FRAME_BITS, PAYLOAD_SLICE, PREAMBLE, SLOT_BITS, SYNC_BYTE, bit_features, bits_to_byte,
                    byte_bits, firmware_decode, frame_window, parity, soft_decode, starts_from_correlation)

STX = 0x02
HEADER = np.array(byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE))
LLR_CLIP = 6.0              # one frame can never count for more than P = 0.9975
COMBINE_MAX_HEADER_ERR = 4  # a slot joins the vote only if its preamble+sync look at least roughly right
STX_P_CLIP = 0.05           # when scoring "is this slot STX?", any single bit may be wrong with >= 5 % chance
MIN_SELF_SIMILARITY = 0.35  # below this the recording is treated as a single (non-repeating) transmission


# ------------------------------------------------------------------------------------- 1. frame grid
def frame_grid(light, spb):
    """Return (slot numbers, start samples, detected flags) for every frame slot in the recording."""
    detected, ncc = starts_from_correlation(light, spb, threshold=0.5)
    if len(detected) < 2:
        return None
    period = SLOT_BITS * spb
    slope, icpt = float(period), float(detected[0])
    rel = np.round((detected - icpt) / slope).astype(int)
    keep = np.ones(len(detected), bool)
    for _ in range(3):                                  # robust line fit: ignore false preamble matches
        if len(np.unique(rel[keep])) < 2:
            break
        slope, icpt = np.polyfit(rel[keep], detected[keep], 1)
        rel = np.round((detected - icpt) / slope).astype(int)
        keep = np.abs(detected - (icpt + slope * rel)) <= spb // 2
    det = detected[keep]
    n_lo = int(math.ceil((spb - icpt) / slope))
    n_hi = int(math.floor((len(light) - (FRAME_BITS + 1) * spb - icpt) / slope))
    slots, starts, found = [], [], []
    for n in range(n_lo, n_hi + 1):
        pred = int(round(icpt + slope * n))
        near = det[np.abs(det - pred) <= spb // 2]
        if len(near):
            s, f = int(near[0]), True
        else:                                           # not detected: refine locally on the correlation
            lo, hi = max(0, pred - spb // 4), min(len(ncc), pred + spb // 4 + 1)
            s, f = (lo + int(np.argmax(ncc[lo:hi]))) if hi > lo else pred, False
        slots.append(n)
        starts.append(s)
        found.append(f)
    return np.array(slots), np.array(starts), np.array(found)


# ------------------------------------------------------------------------------------- 2. bit model
def bit_probabilities(pack, light, a1, starts, spb):
    P = np.full((len(starts), FRAME_BITS), 0.5)
    for i, s in enumerate(starts):
        lw, aw = frame_window(light, s, spb), frame_window(a1, s, spb)
        if lw is not None and aw is not None:
            P[i] = pack["model"].predict_proba(bit_features(lw, aw, spb, pack["use_a1"]))[:, 1]
    return P


def single_frame_byte(p, pack):
    """Decode one frame on its own, with the policy chosen on validation. None = rejected."""
    if int(np.sum((p[:16] >= 0.5) != HEADER)) > 2:
        return None
    byte, par_ok, _, conf = soft_decode(p)
    if not par_ok and not pack.get("parity_repair", True):
        return None
    if conf < pack.get("conf_threshold", 0.0):
        return None
    return byte


# ------------------------------------------------------------------------------------- 3 + 4. message
def llr(p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.clip(np.log(p / (1 - p)), -LLR_CLIP, LLR_CLIP)


def decode_message(pack, light, a1, d2, spb, length=None):
    """Full pipeline. Returns a dict with per-frame results and the combined message."""
    grid = frame_grid(light, spb)
    if grid is None:
        return dict(error="no frames found: the preamble was not visible even twice")
    slots, starts, found = grid
    P = bit_probabilities(pack, light, a1, starts, spb)
    header_err = np.array([int(np.sum((p[:16] >= 0.5) != HEADER)) for p in P])
    ml_bytes = [single_frame_byte(p, pack) for p in P]

    # firmware on the same recording, matched to the grid slots
    events = firmware_decode(d2, spb)
    fw_bytes = [None] * len(slots)
    for e_start, res, byte in events:
        j = int(np.argmin(np.abs(starts - e_start)))
        if abs(starts[j] - e_start) <= spb and res == "ok":
            fw_bytes[j] = byte

    # alignment, step A - the PERIOD (message length + 1), from self-similarity:
    #   the message repeats, so slot n and slot n + period carry the same character. For each candidate
    #   period, average how well the soft bits of slot pairs (n, n + period) agree. The true period and its
    #   multiples agree best; the smallest period that comes close to the best score is taken.
    # alignment, step B - the PHASE, from the STX frames:
    #   with the period fixed, choose the phase whose slots look most like STX, summed over all repetitions
    #   (log-likelihood from the model's bit probabilities, allowing for broken bits).
    span = slots[found] if found.any() else slots
    on_air = (header_err <= COMBINE_MAX_HEADER_ERR) & (slots >= span.min()) & (slots <= span.max())
    stx = sorted(int(slots[i]) for i, b in enumerate(ml_bytes) if b == STX)
    cand = np.flatnonzero(on_air)
    if len(cand) == 0:
        return dict(error="no frame on the grid looks like a real frame", slots=slots, ml_bytes=ml_bytes, fw_bytes=fw_bytes)
    sc = slots[cand]
    stx_bits = np.array(byte_bits(STX) + [parity(STX)])
    q = np.clip(P[:, PAYLOAD_SLICE], STX_P_CLIP, 1 - STX_P_CLIP)       # allow for broken bits
    log_stx = np.sum(np.log(np.where(stx_bits == 1, q, 1 - q)), axis=1)       # log P(slot = STX)
    log_not = np.log1p(-np.exp(np.minimum(log_stx, -1e-9)))                   # log P(slot != STX)
    evidence = log_stx - log_not                                              # > 0: looks like STX

    soft = np.tanh(llr(P[:, PAYLOAD_SLICE]) / 2)                              # soft bits in [-1, 1]
    soft = soft - soft[cand].mean(axis=0)                                     # remove bits common to all text
    norm = float(np.mean(soft[cand] ** 2)) + 1e-9
    slot_index = {int(n): i for i, n in enumerate(slots)}
    agree = {}
    max_p = (int(sc.max() - sc.min()) // 2) if length is None else length + 1
    for per in ([length + 1] if length is not None else range(2, max_p + 1)):
        pairs = [(i, slot_index[int(slots[i]) + per]) for i in cand
                 if int(slots[i]) + per in slot_index and on_air[slot_index[int(slots[i]) + per]]]
        if len(pairs) >= 3:
            agree[per] = float(np.mean([np.mean(soft[i] * soft[j]) for i, j in pairs]) / norm)
    repeating = bool(agree) and max(agree.values()) >= MIN_SELF_SIMILARITY
    if repeating:
        top = max(agree.values())
        period = min(p for p, v in agree.items() if v >= 0.7 * top)
        phases = np.unique(sc % period)
        phase = int(max(phases, key=lambda ph: float(evidence[cand][(sc % period) == ph].sum())))
        anchor = int(sc[(sc % period) == phase].min())
    else:                                       # one transmission only: STX ... last frame on air
        first = cand[:3]                        # a transmission starts with STX: look at its first slots
        anchor = int(slots[first[int(np.argmax(evidence[first]))]])
        period = int(sc.max() - anchor + 1)
        phase = anchor % period
    pos = (slots - anchor) % period
    rep = (slots - anchor) // period

    # only slots that look like frames take part (outside the transmission they are noise): on_air above
    reps = sorted(set(rep[on_air & (pos != 0)].tolist()))

    L = period - 1
    final, fw_final, per_char = [], [], []
    for p_i in range(1, period):
        idx = np.flatnonzero((pos == p_i) & on_air)
        if len(idx) == 0:
            final.append(None)
            per_char.append(dict(copies=0))
        else:
            S = np.sum([llr(P[i][PAYLOAD_SLICE]) for i in idx], axis=0)       # soft combining
            bits = (S > 0).astype(int)
            repaired = False
            if (bits[:8].sum() + bits[8]) % 2 == 1:                           # parity fails: flip weakest bit
                k = int(np.argmin(np.abs(S)))
                bits[k] ^= 1
                repaired = True
            margin = float(np.min(np.abs(S)))
            final.append(bits_to_byte(bits[:8]))
            per_char.append(dict(copies=len(idx), llr=S, repaired=repaired,
                                 confidence=1 / (1 + math.exp(-margin))))
        votes = [fw_bytes[i] for i in np.flatnonzero(pos == p_i) if fw_bytes[i] is not None]
        fw_final.append(Counter(votes).most_common(1)[0][0] if votes else None)

    table = {}                                           # repetition -> {position: (ml byte, fw byte)}
    for i in range(len(slots)):
        if pos[i] == 0 or rep[i] not in reps or not on_air[i] and not (ml_bytes[i] or fw_bytes[i]):
            continue
        table.setdefault(int(rep[i]), {})[int(pos[i])] = (ml_bytes[i], fw_bytes[i], int(header_err[i]), i)
    return dict(length=L, period=period, final=final, fw_final=fw_final, per_char=per_char, table=table,
                P=P, slots=slots, starts=starts, found=found, header_err=header_err, ml_bytes=ml_bytes,
                fw_bytes=fw_bytes, stx_slots=stx, phase=int(phase))


def to_text(bs, missing="_"):
    return "".join(missing if b is None else (chr(b) if 32 <= b < 127 else "?") for b in bs)
