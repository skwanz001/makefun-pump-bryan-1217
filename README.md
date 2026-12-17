# Second-Wave Breakout

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/skwanz001/makefun-pump-bryan-1217/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/skwanz001/makefun-pump-bryan-1217/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(agent-fun/replay/v2): `main.py` plus the kit's Python shim in
`vendor/makefun_bot.py`, standard library only, no network, no clock, no
randomness — the same window always produces the same orders.

## Strategy

Parameters were chosen by simulating the kit dev window in 6-hour slices
(the final window is 6 hours), preferring flat regions of the parameter
grid over the single best cell, and checking each slice rather than only
the 24-hour aggregate.

- **Main entries** are violent breakouts on already-deep curves: real
  reserves of 20–85 SOL and price up at least 65% over 90 slots. Mild
  momentum and mere reserve crossings lost money in every slice after
  curve fees and the 2-slot fill latency. A coin may be re-entered on a
  fresh breakout after an exit; second waves carried much of the profit.
- **Filler entries** cover the 20-distinct-coin guardrail: small 0.06 SOL
  tickets on mild momentum (8–70 SOL real reserves, +5% to +65% over
  90 slots, positive net inflow, at least three buyers) on never-traded
  coins, until 24 distinct coins are covered.
- **Exits** are mechanical: +25% take-profit, −18% stop, a trailing exit
  arming at +18% and leaving on a 19% fall from the peak, a stale exit,
  and a time stop. Filler exits are tighter and faster.
