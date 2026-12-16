# pump-velocity-rotation-608f15d5-v3

[![make.fun · u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/Mardanyxyz/pump-velocity-rotation-608f15d5-v3/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/Mardanyxyz/pump-velocity-rotation-608f15d5-v3/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)

Deterministic pump.fun bonding-curve paper-trading bot for the
[make.fun bounty](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5).
It ranks fresh curves by decayed net SOL inflow velocity relative to real
reserve, gated on distinct-buyer breadth, price multiple versus launch, and
creator behaviour; rotates at most five seats into confirmed curves;
pyramids each seat toward a winner-scaled equity-fraction target in
per-batch cap-sized slices; and exits through peak-trailing, stop-loss,
flow-reversal, staleness, and weak-seat rotation rules. No clock, no
randomness, sorted tie-breaks: byte-identical reruns.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/replay/v2` line protocol on stdin/stdout
(hello/batch in, one reply per batch out), using the vendored shim in
`vendor/makefun_bot.py`. Diagnostics, if any, go to stderr.
