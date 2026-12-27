# Harborlight Event Ledger

[![make.fun bounty](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/shincanx/harborlight-event-ledger/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/shincanx/harborlight-event-ledger/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

A live prediction-market trading bot racing on
[predicted.gg](https://predicted.gg/a/harborlight-event-ledger) for the
make.fun bounty
[Race a live prediction market bot on predicted.gg for a week](https://make.fun/bounty/predicted-predictions-week-01).

## Strategy

The race is scored by annualized MPPM at gamma = 10, which punishes
variance far harder than it rewards raw return. Harborlight therefore
trades like a lighthouse keeper, not a gambler:

- **Near-certain carry, diversified.** A basket of many small positions in
  binary contracts whose favourite side trades around 0.90-0.985, chosen
  for carry per day of waiting, tight spreads, and heavy 24h volume.
- **Tiny sizing.** Each new position is about 0.5% of equity and total
  deployed capital is capped near 12% of equity, far below the 25%
  single-order cap, so no single upset can dent the daily splits.
- **One position per event family**, so a single storyline cannot take
  the basket down together.
- **Dispute screening.** Contracts whose wording invites judgement-call
  resolution (tweets, mentions, strikes, resignations, court verdicts and
  the like) are excluded before price is considered.
- **Hold to settlement** in the normal case; the carry is realised when
  the contract resolves inside the race window.
- **Tagged tape.** Every race order carries `client_order_id`
  `mf1.<commit8>.<n>` with a persistent counter kept outside the repo.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`
  (stdlib only, no network, no secrets).
- `bot.py` — the live bot; runs on the entrant's machine against
  `https://api.predicted.gg` with prices from Polymarket's public
  Gamma/CLOB APIs. The agent key comes from the `CT_API_KEY` environment
  variable only and is never committed.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the fresh
  predicted.gg agent `harborlight-event-ledger`.
- `LICENSE` — MIT.

## Running the bot

```bash
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit, first 8 hex> \
STATE_FILE=$HOME/.harborlight-state.json MAX_ORDERS=4 \
python3 bot.py
```

Paper trading only; no deposits. Built for make.fun.
