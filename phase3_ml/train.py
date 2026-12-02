#!/usr/bin/env python3
"""Train, validate and test the ML bit decoder (train / validation / test protocol).

TASK
  For each of the 25 bits of a frame, predict P(bit = 1) from the raw samples of that bit plus one bit of
  context on each side (A0 analog + A1, 20 samples per bit each -> 120 numbers). The 25 probabilities are
  turned into a byte: the preamble+sync must look right, parity is checked, and (optionally) the least
  certain bit is flipped to repair a parity failure.

PROTOCOL (all splits are by RUN = one recording, never by frame, to avoid leakage)
  train       (default 70 % of runs) fit model parameters
  validation  (15 %)  choose hyper-parameters, the model family and the decision policy
                      (parity repair on/off + confidence threshold)
  test        (15 %)  touched ONCE at the end, by the final model, to report unbiased results
  Runs are stratified by difficulty (how readable each run is), so all three splits contain easy,
  medium, hard and dead conditions in similar proportions.

  Alternative test sets (validation is still carved from the remaining runs):
    --holdout "distance_cm>=25"             unseen conditions (generalisation)
    --train-source synth --test-source real  train on simulation, test on real recordings

OUTPUT (--out)
  lifi_bit_model.joblib   final model (best config refit on train+val) + confidence threshold
  report.md, metrics.json, split.csv, tuning.csv, test_predictions.csv, figures/*.png

Usage (from the project root):  python3 phase3_ml/train.py --data data/dataset --out data/models
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "phase2_testing_and_dataset", "dataset"))  # shared code from Phase 2
import argparse
import json
import os
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, confusion_matrix, log_loss
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from common import (DATA_SLICE, FRAME_BITS, PAYLOAD_SLICE, PREAMBLE, SYNC_BYTE, bit_features, bits_to_byte,
                    byte_bits, soft_decode)

HEADER = np.array(byte_bits(PREAMBLE) + byte_bits(SYNC_BYTE))
MAX_HEADER_ERRORS = 2      # a frame is only accepted if its preamble+sync look right (same rule as live_decode)

GRID = {   # hyper-parameters tried on the validation set
    "logreg": [dict(C=c) for c in (0.01, 0.1, 1.0, 10.0)],
    "forest": [dict(max_depth=d) for d in (8, 16, None)],
    "mlp": [dict(hidden=h, alpha=al) for h in ((64,), (128, 64)) for al in (1e-4, 1e-2)],
}


def make_model(family, hp, seed):
    if family == "logreg":
        return make_pipeline(StandardScaler(), LogisticRegression(C=hp["C"], max_iter=5000))
    if family == "forest":
        return RandomForestClassifier(n_estimators=80, max_depth=hp["max_depth"], min_samples_leaf=2,
                                      max_features="sqrt", max_samples=0.5, n_jobs=-1, random_state=seed)
    if family == "mlp":
        return make_pipeline(StandardScaler(), MLPClassifier(hidden_layer_sizes=hp["hidden"], alpha=hp["alpha"],
                                                             early_stopping=True, max_iter=300, random_state=seed))
    raise ValueError(family)


def hp_str(hp):
    return ", ".join(f"{k}={v}" for k, v in hp.items())


# ------------------------------------------------------------------------------------------- splitting
def run_table(df):
    """One row per run with a difficulty stratum used to balance the splits."""
    r = df.groupby("run_id").agg(source=("source", "first"), fw=("fw_ok", "mean"), hc=("hc_ok", "mean"),
                                 frames=("fw_ok", "size"))
    readable = pd.cut(r.hc, [-0.01, 0.2, 0.8, 0.99, 1.0], labels=["dead", "hard", "medium", "easy"]).astype(str)
    r["stratum"] = r.source + "/" + readable + "/" + np.where(r.fw >= 0.9, "fw-ok", "fw-fails")
    return r


def stratified_assign(runs, fracs, rng):
    """fracs = (train, val, test) shares; returns {run_id: split}. Each stratum is split separately."""
    out = {}
    for _, g in runs.groupby("stratum"):
        ids = g.index.to_numpy().copy()
        rng.shuffle(ids)
        n = len(ids)
        n_te = int(round(fracs[2] * n))
        n_va = int(round(fracs[1] * n))
        if n >= 3:                                    # every stratum with 3+ runs reaches val and test
            n_te, n_va = max(n_te, 1 if fracs[2] > 0 else 0), max(n_va, 1)
        for i, rid in enumerate(ids):
            out[rid] = "test" if i < n_te else ("val" if i < n_te + n_va else "train")
    return out


# ------------------------------------------------------------------------------------------- evaluation
def frame_eval(p1, true_bytes, repair, conf_threshold=0.0):
    """Per-frame outcome from bit probabilities.

    accepted = header (preamble+sync) has <= 2 errors, parity holds (after repair if enabled) and the
    confidence (2 x smallest |p - 0.5| over the 9 payload bits, after repair) >= conf_threshold.
    Returns dict of arrays: ok (accepted & right byte), wrong (accepted & wrong byte), bit_err, conf.
    """
    ok, wrong, bit_err, conf = [], [], [], []
    for p, tb in zip(p1, true_bytes):
        bits = (p >= 0.5).astype(int)
        true_pay = np.array([(tb >> i) & 1 for i in range(7, -1, -1)] + [bin(tb).count("1") & 1])
        bit_err.append(int(np.sum(bits[PAYLOAD_SLICE] != true_pay)))
        header_ok = int(np.sum(bits[:16] != HEADER)) <= MAX_HEADER_ERRORS
        if repair:
            byte, _, _, c = soft_decode(p)
            parity_ok = True
        else:
            byte = bits_to_byte(bits[DATA_SLICE])
            parity_ok = (bits[DATA_SLICE].sum() + bits[24]) % 2 == 0
            c = float(np.min(np.abs(p[PAYLOAD_SLICE] - 0.5)) * 2)
        accepted = header_ok and parity_ok and c >= conf_threshold
        ok.append(accepted and byte == tb)
        wrong.append(accepted and byte != tb)
        conf.append(c)
    return dict(ok=np.array(ok), wrong=np.array(wrong), bit_err=np.array(bit_err), conf=np.array(conf))


def summary(ev):
    n = len(ev["ok"])
    return dict(frame_ok=float(ev["ok"].mean()), undetected=float(ev["wrong"].mean()),
                ber=float(ev["bit_err"].sum() / (9 * n)))


def pick_policy(p1, true_bytes, target):
    """Choose the decision policy on validation: parity repair on/off x confidence threshold.

    Keeps the policy with the highest frame success whose undetected-error rate is <= target.
    """
    rows = []
    for repair in (False, True):
        for t in np.round(np.arange(0, 1.0, 0.05), 2):
            s = summary(frame_eval(p1, true_bytes, repair=repair, conf_threshold=t))
            rows.append(dict(repair=repair, threshold=float(t), **s))
    curve = pd.DataFrame(rows)
    good = curve[curve.undetected <= target]
    best = good.sort_values(["frame_ok", "threshold"], ascending=[False, True]).iloc[0] if len(good) else curve.iloc[-1]
    return bool(best.repair), float(best.threshold), curve


# ------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/dataset")
    ap.add_argument("--out", default="data/models")
    ap.add_argument("--val-frac", type=float, default=0.15)
    ap.add_argument("--test-frac", type=float, default=0.15)
    ap.add_argument("--train-source", default=None, help="e.g. synth")
    ap.add_argument("--test-source", default=None, help="e.g. real")
    ap.add_argument("--holdout", default=None, help='pandas query that defines the test runs, e.g. "distance_cm>=25"')
    ap.add_argument("--no-a1", action="store_true", help="use only the analog A0 channel")
    ap.add_argument("--models", default="logreg,forest,mlp")
    ap.add_argument("--max-train-frames", type=int, default=8000, help="subsample training frames for speed")
    ap.add_argument("--undetected-target", type=float, default=0.005, help="max undetected wrong frames (val)")
    ap.add_argument("--no-figures", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    fig_dir = os.path.join(a.out, "figures")
    os.makedirs(fig_dir, exist_ok=True)

    with np.load(os.path.join(a.data, "frames.npz")) as f:
        npz = {k: f[k] for k in f.files}          # load once (indexing an npz file re-reads it every time)
    df = pd.read_csv(os.path.join(a.data, "frames.csv"))
    spb, use_a1 = int(npz["spb"]), not a.no_a1

    # ---------------- 1. split runs into train / validation / test
    runs = run_table(df)
    tv = (1 - a.val_frac - a.test_frac, a.val_frac, a.test_frac)
    if a.holdout:
        test_runs = set(df.loc[df.eval(a.holdout), "run_id"])
        rest = runs.drop(index=list(test_runs))
        assign = stratified_assign(rest, (1 - a.val_frac, a.val_frac, 0.0), rng)
        assign.update({r: "test" for r in test_runs})
        split_desc = f"test = runs where {a.holdout}; train/val = the other runs"
    elif a.train_source or a.test_source:
        test_mask = runs.source == a.test_source if a.test_source else runs.source != a.train_source
        train_pool = runs[runs.source == a.train_source] if a.train_source else runs[~test_mask]
        assign = stratified_assign(train_pool, (1 - a.val_frac, a.val_frac, 0.0), rng)
        assign.update({r: "test" for r in runs[test_mask].index})
        split_desc = f"test = {a.test_source or 'not ' + a.train_source} runs; train/val = {a.train_source or 'other'} runs"
    else:
        assign = stratified_assign(runs, tv, rng)
        split_desc = f"stratified by run: {tv[0]:.0%} train / {tv[1]:.0%} validation / {tv[2]:.0%} test"
    df["split"] = df.run_id.map(assign).fillna("unused")
    runs["split"] = runs.index.map(assign).fillna("unused")
    runs.to_csv(os.path.join(a.out, "split.csv"))
    idx = {s: np.flatnonzero(df.split.to_numpy() == s) for s in ("train", "val", "test")}
    if any(len(v) == 0 for v in idx.values()):
        raise SystemExit(f"Empty split: { {k: len(v) for k, v in idx.items()} }. Check the options or add runs.")
    train_idx = idx["train"]
    if len(train_idx) > a.max_train_frames:
        train_idx = np.sort(rng.choice(train_idx, a.max_train_frames, replace=False))

    split_stats = df[df.split != "unused"].groupby("split").agg(runs=("run_id", "nunique"), frames=("run_id", "size"),
                                                                 firmware_ok=("fw_ok", "mean"),
                                                                 half_compare_ok=("hc_ok", "mean"))
    split_stats["bits"] = split_stats.frames * FRAME_BITS
    split_stats["share_of_1_bits"] = [float(npz["bits"][idx[s]].mean()) for s in split_stats.index]
    split_stats = split_stats.loc[[s for s in ("train", "val", "test") if s in split_stats.index]]
    print(f"Split: {split_desc}")
    print(split_stats.round(3).to_string())
    print(f"(training uses {len(train_idx)} of {len(idx['train'])} train frames for speed)\n")

    # ---------------- 2. features (computed once per frame)
    def feats(ix):
        X = np.concatenate([bit_features(npz["light"][i], npz["a1"][i], spb, use_a1) for i in ix])
        return X, npz["bits"][ix].reshape(-1)

    t0 = time.time()
    Xtr, ytr = feats(train_idx)
    Xva, yva = feats(idx["val"])
    Xte, yte = feats(idx["test"])
    bytes_va, bytes_te = npz["byte"][idx["val"]].astype(int), npz["byte"][idx["test"]].astype(int)
    print(f"Features: {Xtr.shape[1]} per bit; train {Xtr.shape[0]} bits, val {Xva.shape[0]}, test {Xte.shape[0]} "
          f"({time.time() - t0:.0f} s)\n")

    # ---------------- 3. hyper-parameter search on the validation set
    families = [m.strip() for m in a.models.split(",") if m.strip()]
    tuning, best_per_family = [], {}
    for fam in families:
        for hp in GRID[fam]:
            t0 = time.time()
            m = make_model(fam, hp, a.seed).fit(Xtr, ytr)
            fit_s = time.time() - t0
            pva = m.predict_proba(Xva)[:, 1]
            s = summary(frame_eval(pva.reshape(-1, FRAME_BITS), bytes_va, repair=False))
            row = dict(family=fam, params=hp_str(hp), val_frame_ok=s["frame_ok"], val_ber=s["ber"],
                       val_bit_acc=float(((pva >= 0.5) == yva).mean()), val_logloss=float(log_loss(yva, np.clip(pva, 1e-6, 1 - 1e-6))),
                       fit_s=round(fit_s, 1))
            tuning.append(row)
            print(f"  {fam:<6} {hp_str(hp):<32} val frame success {s['frame_ok']:.1%}  bit acc {row['val_bit_acc']:.2%}  "
                  f"log-loss {row['val_logloss']:.3f}  ({fit_s:.1f} s)")
            cur = best_per_family.get(fam)
            if cur is None or (row["val_frame_ok"], -row["val_logloss"]) > (cur["row"]["val_frame_ok"], -cur["row"]["val_logloss"]):
                best_per_family[fam] = dict(row=row, hp=hp, model=m, pva=pva)
    tuning = pd.DataFrame(tuning)
    tuning.to_csv(os.path.join(a.out, "tuning.csv"), index=False)
    best_fam = max(best_per_family, key=lambda k: (best_per_family[k]["row"]["val_frame_ok"], -best_per_family[k]["row"]["val_logloss"]))
    best = best_per_family[best_fam]
    print(f"\nSelected on validation: {best_fam} ({hp_str(best['hp'])})")

    # ---------------- 4. confidence threshold chosen on validation
    use_repair, conf_t, conf_curve = pick_policy(best["pva"].reshape(-1, FRAME_BITS), bytes_va, a.undetected_target)
    conf_curve.to_csv(os.path.join(a.out, "confidence_curve_val.csv"), index=False)
    policy = f"{'parity repair + ' if use_repair else ''}confidence >= {conf_t:.2f}"
    print(f"Decision policy (best frame success with undetected <= {a.undetected_target:.1%} on validation): {policy}")

    # ---------------- 5. final model: best config refit on train + validation
    tv_idx = np.concatenate([train_idx, idx["val"]])
    if len(tv_idx) > a.max_train_frames * 1.25:
        tv_idx = rng.choice(tv_idx, int(a.max_train_frames * 1.25), replace=False)
    Xtv, ytv = feats(tv_idx)
    final = make_model(best_fam, best["hp"], a.seed).fit(Xtv, ytv)

    # ---------------- 6. test: evaluated once
    test = df.iloc[idx["test"]].reset_index(drop=True)
    results = {
        "firmware (threshold on D2)": dict(frame_ok=float(test.fw_ok.mean()), undetected=float((test.fw_result == "badindex").mean()), ber=None),
        "half-compare on A0": dict(frame_ok=float(test.hc_ok.mean()), undetected=None, ber=float(test.hc_bit_errors.sum() / (9 * len(test)))),
    }
    for fam, b in best_per_family.items():          # each family's best (trained on train only), for comparison
        p = b["model"].predict_proba(Xte)[:, 1].reshape(-1, FRAME_BITS)
        results[f"{fam} ({hp_str(b['hp'])})"] = summary(frame_eval(p, bytes_te, repair=False))
    pte = final.predict_proba(Xte)[:, 1]
    P = pte.reshape(-1, FRAME_BITS)
    ev_hard = frame_eval(P, bytes_te, repair=False)
    ev_rep = frame_eval(P, bytes_te, repair=True)
    ev_conf = frame_eval(P, bytes_te, repair=use_repair, conf_threshold=conf_t)
    results[f"FINAL {best_fam} (train+val)"] = summary(ev_hard)
    results["FINAL + parity repair"] = summary(ev_rep)
    results[f"FINAL + chosen policy ({policy})"] = summary(ev_conf)

    test["ml_p_bits"] = [" ".join(f"{x:.2f}" for x in row) for row in P]
    test["ml_ok"] = ev_rep["ok"]
    test["ml_conf"] = ev_rep["conf"]
    test["ml_ok_conf"] = ev_conf["ok"]
    recovered = int(((~test.fw_ok) & test.ml_ok).sum())
    lost = int((test.fw_ok & ~test.ml_ok).sum())

    yb = (pte >= 0.5).astype(int)
    pay = np.tile(np.arange(FRAME_BITS) >= 16, len(test))
    cm = confusion_matrix(yte[pay], yb[pay], labels=[0, 1])
    bit_metrics = dict(bit_accuracy=float((yb == yte).mean()), payload_bit_accuracy=float((yb[pay] == yte[pay]).mean()),
                       log_loss=float(log_loss(yte, np.clip(pte, 1e-6, 1 - 1e-6))), brier=float(brier_score_loss(yte, pte)),
                       confusion_payload=cm.tolist())

    test["distance_bin"] = pd.cut(test.distance_cm, [0, 10, 20, 30, 100], labels=["<=10", "10-20", "20-30", ">30"])
    breakdown = {}
    for col in ["distance_bin", "bit_ms", "ambient_type", "medium", "source"]:
        breakdown[col] = test.groupby(col, observed=True).agg(frames=("fw_ok", "size"), firmware=("fw_ok", "mean"),
                                                              half_compare=("hc_ok", "mean"),
                                                              ml=("ml_ok", "mean")).round(3)

    # ---------------- 7. save model + reports
    joblib.dump(dict(model=final, name=best_fam, params=best["hp"], spb=spb, use_a1=use_a1,
                     context_bits=int(npz["context_bits"]), conf_threshold=conf_t, parity_repair=use_repair,
                     split=split_desc),
                os.path.join(a.out, "lifi_bit_model.joblib"))
    test.to_csv(os.path.join(a.out, "test_predictions.csv"), index=False)
    metrics = dict(split=split_desc, split_stats=split_stats.reset_index().to_dict("records"),
                   selected=dict(family=best_fam, params=hp_str(best["hp"]), conf_threshold=conf_t, parity_repair=use_repair),
                   test=results, bits=bit_metrics, recovered_vs_firmware=recovered, lost_vs_firmware=lost)
    json.dump(metrics, open(os.path.join(a.out, "metrics.json"), "w"), indent=1, default=str)

    def md(t):
        try:
            return t.to_markdown()
        except ImportError:
            return "```\n" + t.to_string() + "\n```"

    L = [f"# ML decoder: train / validation / test report\n", f"**Split:** {split_desc}\n", md(split_stats.round(3)),
         "\n## Validation (model selection)\n", md(tuning.round(4).set_index(["family", "params"])),
         f"\nSelected: **{best_fam} ({hp_str(best['hp'])})**, decision policy **{policy}** "
         f"(highest validation frame success with undetected wrong frames <= {a.undetected_target:.1%}).\n",
         "\n## Test (evaluated once)\n", "| Method | Frame success | Undetected wrong frames | Payload BER |", "| --- | --- | --- | --- |"]
    for k, r in results.items():
        und = "-" if r["undetected"] is None else f"{r['undetected']:.2%}"
        ber = "-" if r["ber"] is None else f"{r['ber']:.2%}"
        L.append(f"| {k} | {r['frame_ok']:.1%} | {und} | {ber} |")
    L.append(f"\nBit accuracy {bit_metrics['bit_accuracy']:.2%} (payload bits {bit_metrics['payload_bit_accuracy']:.2%}), "
             f"log-loss {bit_metrics['log_loss']:.3f}, Brier {bit_metrics['brier']:.3f}.  "
             f"Payload-bit confusion [[true0->0, true0->1], [true1->0, true1->1]] = {cm.tolist()}.\n")
    L.append(f"Frames the firmware lost but the ML decoder recovered: **{recovered}** ({lost} the other way round).\n")
    for col, g in breakdown.items():
        L.append(f"\n### Test by {col}\n\n" + md(g))
    report = "\n".join(L)
    open(os.path.join(a.out, "report.md"), "w").write(report)

    # ---------------- 8. figures
    if not a.no_figures:
        try:
            make_figures(a, fig_dir, npz, df, idx, train_idx, Xtr, ytr, Xva, yva, bytes_va, best_fam, best, best_per_family,
                         conf_curve, conf_t, use_repair, yte, pte, test, breakdown, spb, use_a1, rng)
        except Exception as e:   # figures are optional
            print(f"  (figures skipped: {e})")

    print("\n" + report)
    print(f"\nSaved to {a.out}/: lifi_bit_model.joblib, report.md, metrics.json, split.csv, tuning.csv, "
          f"test_predictions.csv, figures/")


def make_figures(a, fig_dir, npz, df, idx, train_idx, Xtr, ytr, Xva, yva, bytes_va, best_fam, best, best_per_family,
                 conf_curve, conf_t, use_repair, yte, pte, test, breakdown, spb, use_a1, rng):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    grey, light, blue = "#8a8a8a", "#c4c4c4", "#2a6fd6"
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})

    # learning curve: validation frame success vs training frames
    sizes = [s for s in (100, 250, 500, 1000, 2000, 4000, 8000) if s <= len(train_idx)] or [len(train_idx)]
    lc = []
    for s in sizes:
        pick = rng.permutation(len(train_idx))[:s]            # s random training frames -> their 25 bit rows
        rows = (pick[:, None] * FRAME_BITS + np.arange(FRAME_BITS)).ravel()
        m = make_model(best_fam, best["hp"], a.seed).fit(Xtr[rows], ytr[rows])
        tr_p = m.predict_proba(Xtr[rows])[:, 1]
        va_p = m.predict_proba(Xva)[:, 1]
        lc.append(dict(frames=s, train_bit_acc=float(((tr_p >= .5) == ytr[rows]).mean()),
                       val_bit_acc=float(((va_p >= .5) == yva).mean()),
                       val_frame_ok=summary(frame_eval(va_p.reshape(-1, FRAME_BITS), bytes_va, repair=False))["frame_ok"]))
    lc = pd.DataFrame(lc)
    lc.to_csv(os.path.join(a.out, "learning_curve.csv"), index=False)
    fig, ax = plt.subplots(figsize=(6.5, 3.6))
    ax.plot(lc.frames, lc.train_bit_acc, "o-", color=grey, label="train bit accuracy")
    ax.plot(lc.frames, lc.val_bit_acc, "o-", color=blue, label="validation bit accuracy")
    ax.plot(lc.frames, lc.val_frame_ok, "s--", color=blue, alpha=.6, label="validation frame success")
    ax.set_xscale("log"); ax.set_xlabel("training frames (log scale)"); ax.set_ylabel("accuracy")
    ax.set_title(f"Learning curve ({best_fam})"); ax.legend(frameon=False); fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "learning_curve.png"), dpi=160); plt.close(fig)

    # what logistic regression learned: its weights look like a matched filter
    if "logreg" in best_per_family:
        pipe = best_per_family["logreg"]["model"]
        w = pipe[-1].coef_[0] / pipe[0].scale_
        n = 3 * spb
        fig, axes = plt.subplots(2 if use_a1 else 1, 1, figsize=(7, 4.2 if use_a1 else 2.6), sharex=True, squeeze=False)
        for ci, name in enumerate(["A0 (analog light)"] + (["A1 (comparator output)"] if use_a1 else [])):
            ax = axes[ci, 0]
            ww = w[ci * n:(ci + 1) * n]
            ax.bar(np.arange(n), ww, color=[light if (i < spb or i >= 2 * spb) else blue for i in range(n)], width=1.0)
            for x in (spb, 2 * spb):
                ax.axvline(x - .5, color=grey, lw=.8, ls=":")
            ax.axvline(1.5 * spb - .5, color=grey, lw=.6, ls="--")
            ax.set_ylabel("weight"); ax.set_title(name, fontsize=9, loc="left")
        axes[-1, 0].set_xticks([spb / 2, 1.5 * spb, 2.5 * spb]); axes[-1, 0].set_xticklabels(["previous bit", "bit being decoded", "next bit"])
        fig.suptitle("Logistic-regression weights: + on the first half, - on the second half = a learned Manchester matched filter", fontsize=9)
        fig.tight_layout(); fig.savefig(os.path.join(fig_dir, "logreg_weights.png"), dpi=160); plt.close(fig)

    # decision policy trade-off (validation)
    fig, ax = plt.subplots(figsize=(6.8, 3.6))
    ax2 = ax.twinx()
    for rep, ls in ((False, "-"), (True, "--")):
        c = conf_curve[conf_curve.repair == rep]
        lab = "with parity repair" if rep else "parity check only"
        ax.plot(c.threshold, c.frame_ok, "o" + ls, color=blue, ms=4, label=f"frame success, {lab}")
        ax2.plot(c.threshold, c.undetected * 100, "s" + ls, color=grey, ms=4, label=f"undetected wrong %, {lab}")
    ax2.axhline(a.undetected_target * 100, color=light, lw=.8)
    ax.axvline(conf_t, color=grey, ls=":", lw=.8)
    ax.set_xlabel("confidence threshold"); ax.set_ylabel("frame success"); ax2.set_ylabel("undetected wrong frames (%)")
    ax.set_title(f"Decision policy on validation (chosen: {'repair, ' if use_repair else 'no repair, '}threshold {conf_t:.2f})", fontsize=10)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, fontsize=7, loc="lower left", bbox_to_anchor=(0.3, 0.28)); fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "confidence_threshold.png"), dpi=160); plt.close(fig)

    # calibration (test bits)
    frac, mean_p = calibration_curve(yte, pte, n_bins=10, strategy="quantile")
    fig, ax = plt.subplots(figsize=(4.2, 4))
    ax.plot([0, 1], [0, 1], color=light, ls="--", label="perfect calibration")
    ax.plot(mean_p, frac, "o-", color=blue, label=best_fam)
    ax.set_xlabel("predicted P(bit = 1)"); ax.set_ylabel("actual share of 1 bits"); ax.set_title("Calibration (test bits)")
    ax.legend(frameon=False, fontsize=8); fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "calibration.png"), dpi=160); plt.close(fig)

    # test results by condition
    cols = [c for c in ("distance_bin", "bit_ms", "ambient_type") if c in breakdown]
    fig, axes = plt.subplots(1, len(cols), figsize=(4.2 * len(cols), 3.4), squeeze=False)
    for ax, c in zip(axes[0], cols):
        g = breakdown[c]
        x = np.arange(len(g))
        for k, (col, colr, lab) in enumerate([("firmware", grey, "firmware"), ("half_compare", light, "half-compare"), ("ml", blue, "ML")]):
            ax.bar(x + (k - 1) * 0.27, g[col], 0.27, color=colr, label=lab)
        ax.set_xticks(x); ax.set_xticklabels([str(v) for v in g.index], rotation=30 if c == "ambient_type" else 0, fontsize=8)
        ax.set_ylim(0, 1.05); ax.set_title(c.replace("_", " "), fontsize=9)
    axes[0, 0].set_ylabel("frames decoded correctly (test)"); axes[0, 0].legend(frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(os.path.join(fig_dir, "test_by_condition.png"), dpi=160); plt.close(fig)

    # two example test frames: one easy, one the firmware lost but ML decoded
    picks = []
    easy = test.index[test.fw_ok & test.ml_ok]
    hard = test.index[(~test.fw_ok) & test.ml_ok]
    if len(easy):
        picks.append(("firmware and ML both decode", int(easy[0])))
    if len(hard):
        picks.append(("firmware fails, ML decodes", int(hard[len(hard) // 2])))
    if picks:
        fig, axes = plt.subplots(len(picks), 1, figsize=(9, 2.6 * len(picks)), squeeze=False)
        for ax, (title, ti) in zip(axes[:, 0], picks):
            gi = idx["test"][ti]
            x = npz["light"][gi]
            body = x[spb: spb + FRAME_BITS * spb]
            xn = (x - np.median(body)) / max(np.percentile(body, 95) - np.percentile(body, 5), 1)
            t = np.arange(len(x)) / spb - 1
            ax.plot(t, xn, color=grey, lw=1)
            ax.step(t, npz["d2"][gi] * 0.9 - 1.6, color=light, lw=1, where="post")
            p = np.array([float(v) for v in test.loc[ti, "ml_p_bits"].split()])
            ax.bar(np.arange(FRAME_BITS) + 0.5, p * 0.8, bottom=1.0, width=0.6, color=blue, alpha=.8)
            for b, bit in enumerate(npz["bits"][gi]):
                ax.text(b + 0.5, 1.95, str(bit), ha="center", fontsize=7, color="black")
            ax.set_xlim(-1, FRAME_BITS + 1); ax.set_yticks([])
            ax.set_title(f"{title}: {test.loc[ti, 'ambient_type']}, {test.loc[ti, 'distance_cm']} cm, {test.loc[ti, 'bit_ms']} ms/bit  "
                         f"(grey = A0 normalised, light = D2, blue bars = ML P(bit=1), digits = true bits)", fontsize=8, loc="left")
        axes[-1, 0].set_xlabel("bit periods from frame start")
        fig.tight_layout(); fig.savefig(os.path.join(fig_dir, "example_frames.png"), dpi=160); plt.close(fig)


if __name__ == "__main__":
    main()
