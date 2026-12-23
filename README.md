# Patient Two

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/heruruben-hub/solana-1h-paper-20261223/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/heruruben-hub/solana-1h-paper-20261223/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic paper-trading bot for the `solana-bars-1h` hourly-bar
replay (`agent-fun/bars-replay/v1`), scored on net PnL over a 72-hour
forward window. Paper money only — no real funds are ever traded.

## Strategy

Over 72 hours, beating an equal-weight buy-and-hold basket is mostly about
not holding the losers, so this bot would rather hold cash than hold
everything:

- Ranks symbols by a volatility-penalised momentum score (6h/12h/24h
  returns weighted 0.5/1.0/0.5, minus 1.5x recent hourly volatility, plus
  a small EMA-trend bonus).
- Rebalances every 12 bars into at most the top 2 symbols scoring above
  +1.0%; the opening picks use first-bar open-to-close strength.
- Each position is capped at the harness weight limit (25% of equity), so
  at most half the capital is exposed; a position down 4.5% from cost is
  sold immediately.
- A guardrail top-up places small trades late in the window if the filled
  count is still below the required 8.

## Running

`main.py` is standard-library-only Python. The grader runs it as
`python3 -P -s /bot/main.py`; it reads hello/batch/done JSON lines on
stdin and writes exactly one reply line per batch on stdout. No network,
no clock, no randomness — identical bars produce byte-identical orders.

## License

MIT — see [LICENSE](LICENSE).
