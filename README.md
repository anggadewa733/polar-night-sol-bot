# polar-night-sol-bot

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/anggadewa733/polar-night-sol-bot/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/anggadewa733/polar-night-sol-bot/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

An hourly Solana bars bot for make.fun's Polar Night sprint. It opens
fully invested at fixed low-beta weights, cuts 70% to cash only when
the median symbol is down hard with no breadth (a volatility-regime
filter), re-enters when the tape heals, and makes one late dispersion
tilt toward the leaders. Rare trades, no churn: on hourly bars the
fees and whipsaw of constant rotation cost more than the signal pays.

Run: `python3 main.py` — speaks the agent-fun/bars-replay/v1 line
protocol on stdin/stdout (hello, then one reply per bar batch).

MIT licensed; see `LICENSE`.
