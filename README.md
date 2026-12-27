# Low Tide Perps

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/zelucian/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/zelucian/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

A live crypto perpetuals paper-trading bot for the make.fun bounty
[Race a live crypto perps bot on predicted.gg for a week](https://make.fun/bounty/predicted-perps-week-01).
It trades a fresh predicted.gg agent (`low-tide-perps`) around the
clock through the seven-day race window, bound to this entry by the
signed receipt in `PREDICTED.json`.

> **Paper money only.** predicted.gg is a simulation; no real funds move.

## Strategy

Ranking is annualized MPPM (gamma = 10) over daily splits: variance
is punished hard, a steady small gain beats a lottery ticket, one
liquidation scores the explicit floor, and only beating the
zero-return cash par (MPPM > 0) reaches a paid place. The bot is
deliberately boring:

- **24% gross cap, no real leverage.** BTC at most 12% of equity,
  ETH 8%, SOL 4% — effective leverage stays under 1x even though the
  venue allows 5x, and no order comes near the 25%-of-equity rule.
- **Hourly trend vote.** Each leg is scaled by three votes (24h
  return, 72h return, price vs its 72h mean, from Hyperliquid's
  public candles): strong uptrend holds the full leg, a flat tape a
  quarter-size probe long, downtrends a short of at most half the
  leg. High realised volatility shrinks every target further.
- **Tranched entry, slow rebalancing.** The first deployment moves
  a quarter of the remaining gap per 10-minute cycle, so each leg
  seeds in about four small prints and the book clears the ≥10
  window-fills gate early; afterwards a two-hour
  per-symbol cooldown and a rebalance band keep fees and churn down.
  Targets are diffed against positions already held, so a restart
  adopts the book instead of doubling it, and sign flips pass
  through flat.
- **Layered exits.** A leg closes on a 2.2% adverse move from its
  reference entry or a 2.8% retracement from its best price, then
  cools down for 12 hours. Equity down more than 2% from its peak
  flattens everything, halts 24 hours, and halves the size scale.
  The book flattens for good before the deadline, so the final
  partial day is cash rather than variance.

Honest expectation: this will not win on raw return. It aims for a
small positive, low-variance week — exactly what MPPM(gamma = 10)
rewards — and it can still finish slightly negative if crypto falls
all week; the caps and stops bound that loss.

## Race-integrity rules baked in

- **Perps only:** every race order is a `<BASE>-PERP.HYPERLIQUID`
  contract with `asset_class: "crypto"`, so `out_of_class_fills`
  stays 0. The one spot order in this entry is the far-below-touch
  resting bind order in `PREDICTED.json` (BTC-USD limit buy at $1,
  never fills).
- **Tagging:** every order carries `client_order_id`
  `mf1.<commit8>.<n>`; the counter persists in a state file outside
  the repo, monotonic across restarts (≥80% tagged gate).
- **Decimal strings** for all quantities; no floats on the wire.
- Browser-like `User-Agent`/`Accept` headers on API calls (bare
  clients get 403 from predicted.gg).

## Layout

- `main.py` — sandbox entrypoint (offline, stdlib): copies
  `PREDICTED.json` beside it (or `/bot/PREDICTED.json`) to
  `/output/PREDICTED.json`; `MAKEFUN_OUTPUT_DIR` overrides.
- `PREDICTED.json` — bind-by-receipt: agent handle, resting bind
  order with the deterministic `mf1:<base32>` nonce, signed receipt.
- `bot.py` — the live bot (stdlib only, entrant's infrastructure).
- `test_bot.py` — offline tests: `python3 -m unittest -v`.

## Running

```bash
python3 bot.py --dry-run --once   # print the plan, send nothing

export PREDICTED_CRED_FILE="~/.config/predicted-perps-week-01/cred.json"
export RACE_COMMIT8="abcd1234"    # first 8 hex of the submitted commit
python3 bot.py --live             # polls every 600s through the week
```

| Variable | Meaning |
|---|---|
| `CT_API_KEY` | predicted.gg agent API key |
| `PREDICTED_CRED_FILE` | alternative: JSON file with `api_key` (default `~/.config/predicted-perps-week-01/cred.json`) |
| `RACE_COMMIT8` | 8-hex commit prefix for order tags (required `--live`) |
| `BOT_STATE_FILE` | state file (default `~/.config/predicted-perps-week-01/state.json`) |
| `RACE_END` | optional ISO timestamp: flatten and stay flat at/after it |
| `PREDICTED_API_URL` | API base override (default `https://api.predicted.gg`) |

**Never commit API keys.** The grader sandbox runs with
`env_secrets: false` and no network; `main.py` reads no secrets.

## License

MIT — see `LICENSE`.

---

Built for [make.fun](https://make.fun/?ref=182mp9cr&utm_campaign=predicted-perps-week-01) — race a live bot, get scored on risk-adjusted return.
