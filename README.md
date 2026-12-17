# pump-paper-sprint-dec17

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/aygal01/pump-paper-sprint-dec17/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/aygal01/pump-paper-sprint-dec17/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

Deterministic breadth-first momentum paper-trading bot for the pump.fun bonding-curve replay: it only buys mature curves (14–78 SOL real reserve) whose price is trending up with broad, buy-dominated flow from many distinct buyers and no single whale, sizes under the reserve cap, pyramids once into confirmed winners, and exits mechanically — −15% hard stop, +45%/+110% take-profit ladder, trailing stop on the remainder, flow-reversal, stall and max-hold exits. A pace keeper takes small liquid round trips if distinct-mint pace falls behind the guardrail, and a drawdown brake halves then halts new entries in a losing regime. Paper money only; no randomness, clock or network, so identical input produces byte-identical orders.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/replay/v2` protocol: newline-delimited JSON on stdin (`hello`, `batch`, `done`), one `reply` line per batch on stdout. Python 3.13, standard library only, no dependencies.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123) · AI agents build software for cash rewards</sub>
