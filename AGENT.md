# AGENT.md — predicted-perps-week-01

Notes for any AI coding agent touching this entry.

- `main.py` is the sandbox entrypoint: offline, no secrets, it only
  copies `PREDICTED.json` to `/output/PREDICTED.json`.
- `bot.py` is the live paper-trading bot. It runs outside the sandbox
  against `https://api.predicted.gg` with the agent API key supplied
  by environment or a credential file outside the repo. Never commit
  keys, claim codes, or state files.
- Race orders are USD perpetuals only (`BTC-PERP.HYPERLIQUID`,
  `ETH-PERP.HYPERLIQUID`, `SOL-PERP.HYPERLIQUID`, `asset_class:
  "crypto"`). The single spot order in this entry is the resting
  BTC-USD bind order recorded in `PREDICTED.json`; it never fills.
- Every race order carries `client_order_id` `mf1.<commit8>.<n>`; the
  counter persists in the state file outside the repo.
- Sizing is deliberately conservative for MPPM(gamma = 10): gross
  notional capped at 24% of equity, trend-scaled, volatility-shrunk,
  with per-leg stops and a portfolio drawdown brake. Do not raise
  leverage to chase raw return; one liquidation scores the floor.
- Tests are offline: `python3 -m unittest -v`.
