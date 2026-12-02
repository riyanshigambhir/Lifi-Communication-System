# Running the characterization tests

Files: `firmware/lifi_test_tx`, `firmware/lifi_test_rx`, `tools/lifi_logger.py`.

1. Flash `lifi_test_tx` on Arduino #1 (TX, only needs USB power) and `lifi_test_rx` on Arduino #2 (RX laptop).
   `BIT_US` and `N_FRAMES` must be identical in both sketches (200000 and 40 by default).
2. On the RX laptop: `pip3 install pyserial`, close the Serial Monitor, then
   `python3 tools/lifi_logger.py --port <RX port> --test <name> [--bit-ms 200 --frames 40]`.
3. For each point: type the value, press Enter, then press RESET on the TX Arduino. TX waits 8 s, sends
   40 frames (about 3.8 min); the logger writes a CSV row when the receiver prints its RESULT line.
4. Baseline first: 3 repeats. Then the tests in order: distance, bit rate, angle, medium, light.
   Repeat key points 3 times; rerun baseline at the start and end of every session.

RESULT line: `RESULT,N,ok,missing,nosync,frameerr,parityerr,badindex`.
FER = (N-ok)/N. BER_min counts each lost/damaged frame as one bit error (lower bound on the true BER).
With 0 failures out of 40 frames, BER < 3/(8*40) = 0.94 % at 95 % confidence (rule of three).
