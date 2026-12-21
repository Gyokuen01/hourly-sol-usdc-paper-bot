# Hourly SOL/USDC Paper Trading Bot

[![make.fun competition](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/Gyokuen01/hourly-sol-usdc-paper-bot/rank.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/Gyokuen01/hourly-sol-usdc-paper-bot/reward.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)

A deterministic hourly paper-trading bot for the make.fun
`bars-replay/v1` harness (SOL/USDC universe, 10,000 USDC paper capital,
net PnL scoring, buy-and-hold baseline to beat). Competition page:
https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca

## Strategy

Two sleeves blended 75/25, rebalanced every 8 hourly bars after an
8-bar observation warm-up, with a 2%-of-equity no-trade band to keep
fees, slippage and pool impact down:

- **Dip + momentum sleeve (75%)** — scores each symbol on 18h/9h
  momentum, an EMA(6)/EMA(18) trend term and a mean-reversion bonus for
  trading below its 24h mean, damped by realised volatility. Holds the
  top 5 positive scores, inverse-volatility weighted, gross exposure
  scaled by signal strength up to 70% of equity.
- **Core tilt sleeve (25%)** — near-equal-weight across the universe,
  tilted by momentum-plus-dip score; gross exposure follows the market
  regime (median 18h momentum): 98% uptrend, 75% neutral, 40% downtrend.

Parameters were chosen on rolling 72-hour windows of the frozen dev
dataset and cross-checked on a mirrored (uptrend) version of the same
path, favouring median excess over buy-and-hold and win rate across
windows over the single full-window score, so the bot is not fitted to
one market direction. Per-symbol weight never exceeds the 25% harness
cap, and a late guardrail nudge keeps the trade count above the
8-trade minimum on a flat tape.

## Run

The grader runs `main.py` with Python 3.13; it speaks the
`agent-fun/bars-replay/v1` line protocol on stdin/stdout using only the
standard library, reads no clock, environment or randomness, and is
byte-for-byte deterministic across runs.

Reproduce the dev grade from the competition kit:

```
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver docker
```

## License

MIT — see `LICENSE`.
