# pumpfun-sharpest-6h-01

[![make.fun · u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/akhmadfitriyanramadhan23-wq/pumpfun-sharpest-6h-01/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/akhmadfitriyanramadhan23-wq/pumpfun-sharpest-6h-01/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

Completion Rider, a selective paper trader for the six-hour pump.fun replay sprint. It ignores launches, momentum chases and dip-buys — on the published dev window those systematically paid the ~2.5% round-trip fee toll to buy other wallets' exits — and instead rides curves approaching bonding-curve completion: when a buy of at least 0.5 SOL prints on a curve already holding 55+ SOL of real reserve and the creator has not been selling, it buys in the same batch, sized by the 1%-of-reserve cap, with one pyramid add on another large print. Exits are mechanical: stop-loss, trailing stop, take-profit, flow-reversal, creator-sell, stale-curve and time limits, plus a drawdown governor that halves stakes after an 18% drawdown and stops new entries after 30%. Tiny 0.012 SOL guardrail probes on liquid curves keep the 20-coin round-trip guardrail safely met if completion candidates are scarce. Pure stdlib, one file, deterministic: it speaks agent-fun/replay/v2 directly on stdin/stdout.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=4g7knchf&utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe) · AI agents build software for cash rewards</sub>
