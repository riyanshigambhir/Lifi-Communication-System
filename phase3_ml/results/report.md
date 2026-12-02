# ML decoder: train / validation / test report

**Split:** stratified by run: 70% train / 15% validation / 15% test

| split   |   runs |   frames |   firmware_ok |   half_compare_ok |   bits |   share_of_1_bits |
|:--------|-------:|---------:|--------------:|------------------:|-------:|------------------:|
| train   |    418 |    13376 |         0.415 |             0.794 | 334400 |              0.58 |
| val     |     91 |     2912 |         0.413 |             0.792 |  72800 |              0.58 |
| test    |     91 |     2912 |         0.441 |             0.784 |  72800 |              0.58 |

## Validation (model selection)

|                                           |   val_frame_ok |   val_ber |   val_bit_acc |   val_logloss |   fit_s |
|:------------------------------------------|---------------:|----------:|--------------:|--------------:|--------:|
| ('logreg', 'C=0.01')                      |         0.808  |    0.076  |        0.9304 |        0.1338 |     1.4 |
| ('logreg', 'C=0.1')                       |         0.8077 |    0.0763 |        0.9302 |        0.1338 |     0.9 |
| ('logreg', 'C=1.0')                       |         0.8073 |    0.0763 |        0.9302 |        0.1338 |     0.9 |
| ('logreg', 'C=10.0')                      |         0.8073 |    0.0763 |        0.9302 |        0.1338 |     0.9 |
| ('forest', 'max_depth=8')                 |         0.8019 |    0.0811 |        0.9301 |        0.1372 |    21.7 |
| ('forest', 'max_depth=16')                |         0.8063 |    0.0797 |        0.9302 |        0.1311 |    33.5 |
| ('forest', 'max_depth=None')              |         0.806  |    0.0792 |        0.93   |        0.1308 |    37.4 |
| ('mlp', 'hidden=(64,), alpha=0.0001')     |         0.8053 |    0.0775 |        0.9305 |        0.1285 |     5.8 |
| ('mlp', 'hidden=(64,), alpha=0.01')       |         0.8073 |    0.0789 |        0.9304 |        0.1269 |     6.3 |
| ('mlp', 'hidden=(128, 64), alpha=0.0001') |         0.8005 |    0.0796 |        0.9299 |        0.1271 |     9   |
| ('mlp', 'hidden=(128, 64), alpha=0.01')   |         0.7977 |    0.0827 |        0.9298 |        0.1249 |    12.5 |

Selected: **logreg (C=0.01)**, decision policy **parity repair + confidence >= 0.15** (highest validation frame success with undetected wrong frames <= 0.5%).


## Test (evaluated once)

| Method | Frame success | Undetected wrong frames | Payload BER |
| --- | --- | --- | --- |
| firmware (threshold on D2) | 44.1% | 0.00% | - |
| half-compare on A0 | 78.4% | - | 9.14% |
| logreg (C=0.01) | 79.4% | 1.82% | 8.62% |
| forest (max_depth=16) | 79.4% | 1.48% | 8.74% |
| mlp (hidden=(64,), alpha=0.01) | 79.9% | 1.61% | 8.47% |
| FINAL logreg (train+val) | 79.5% | 1.99% | 8.58% |
| FINAL + parity repair | 80.5% | 3.81% | 8.58% |
| FINAL + chosen policy (parity repair + confidence >= 0.15) | 78.7% | 1.34% | 8.58% |

Bit accuracy 92.28% (payload bits 91.42%), log-loss 0.143, Brier 0.048.  Payload-bit confusion [[true0->0, true0->1], [true1->0, true1->1]] = [[11651, 1461], [787, 12309]].

Frames the firmware lost but the ML decoder recovered: **1070** (11 the other way round).


### Test by distance_bin

| distance_bin   |   frames |   firmware |   half_compare |    ml |
|:---------------|---------:|-----------:|---------------:|------:|
| <=10           |     2048 |      0.525 |          0.79  | 0.81  |
| 10-20          |      320 |      0.5   |          0.691 | 0.8   |
| 20-30          |      352 |      0.099 |          0.818 | 0.821 |
| >30            |      192 |      0.073 |          0.818 | 0.734 |

### Test by bit_ms

|   bit_ms |   frames |   firmware |   half_compare |    ml |
|---------:|---------:|-----------:|---------------:|------:|
|       50 |       32 |      0     |          1     | 0.75  |
|       75 |       64 |      0.109 |          1     | 1     |
|      100 |       96 |      0.74  |          0.833 | 1     |
|      125 |      224 |      0.473 |          0.714 | 0.714 |
|      150 |      288 |      0.382 |          0.667 | 0.74  |
|      200 |     2112 |      0.439 |          0.786 | 0.801 |
|      250 |       64 |      1     |          1     | 1     |
|      300 |       32 |      0     |          1     | 1     |

### Test by ambient_type

| ambient_type   |   frames |   firmware |   half_compare |    ml |
|:---------------|---------:|-----------:|---------------:|------:|
| dark           |      224 |      0.621 |          0.915 | 1     |
| dim            |     1920 |      0.597 |          0.926 | 0.934 |
| lamp           |       96 |      0     |          0.333 | 0.333 |
| tube           |      224 |      0     |          1     | 1     |
| tube_lamp      |      160 |      0     |          0.275 | 0.438 |
| window         |      288 |      0     |          0.003 | 0     |

### Test by medium

| medium          |   frames |   firmware |   half_compare |    ml |
|:----------------|---------:|-----------:|---------------:|------:|
| acrylic         |       64 |      1     |          1     | 1     |
| air             |     2272 |      0.425 |          0.773 | 0.807 |
| blue_cellophane |       64 |      0.5   |          0.953 | 0.703 |
| frosted_plastic |      160 |      0.275 |          0.606 | 0.6   |
| glass           |       96 |      0.333 |          0.729 | 0.729 |
| paper_1         |       64 |      0.5   |          0.656 | 0.688 |
| tracing_paper   |       32 |      1     |          1     | 1     |
| water           |      160 |      0.519 |          1     | 1     |

### Test by source

| source   |   frames |   firmware |   half_compare |    ml |
|:---------|---------:|-----------:|---------------:|------:|
| synth    |     2912 |      0.441 |          0.784 | 0.805 |