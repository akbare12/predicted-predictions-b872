# Spread Capture Desk

[![x](badge.svg)](https://make.fun/bounty/predicted-predictions-week-01)

Maker spread capture bot for the Predicted Predictions Week 01 race on
predicted.gg (paper trading, no real money).

## Strategy

Quote inside the spread on binary prediction contracts: buy at
`bid + improvement`, sell at `ask - improvement`, where improvement is
0.01 when the spread is at least 0.03 and a third of the spread
(rounded to the tick) otherwise, so the round-trip capture stays
positive. The preferred universe is mid-priced contracts (0.35-0.65)
with spread >= 0.03; because the listed universe rarely offers that,
candidates are tiered down to wider mid bands and fine-increment
contracts, always diversified one leg per question, favourite side
first, and never a mid-priced contract resolving inside the race week.

Deploy target is 22% of equity across up to 8 legs (per-leg cap 3.5%).
A small probe tranche per leg measures the real maker fill rate first;
scaling only follows legs that actually filled. Inventory is flattened
with discipline: sell quotes reprice every 20 minutes, and any leg held
6 hours or marked 0.04 against entry is sold at the bid.

## Layout

- `main.py` — sandbox entrypoint, copies `PREDICTED.json` to `/output/`.
- `bot.py` — the live bot (`scan|probe|scale|manage|flatten|status`),
  standard library only, orders tagged `mf1.<commit8>.<n>`.
- `bind.py` — writes `PREDICTED.json` (bind-by-receipt).
- `PREDICTED.json` — handle, resting bind order, signed receipt.

The API key is read from `CT_API_KEY` or the gitignored
`agent-secret.json`; it is never committed.

## Risk controls

Maker fills are adversely selected by construction, so position size
stays small per leg, probe fill rate gates any scaling, stale buys are
cancelled after 45 minutes, and inventory that ages past 6 hours or
moves 0.04 against entry is flattened at the bid rather than held for
resolution. Fallback tiers must still clear a minimum round-trip
capture of 0.0025 per share after improving both sides. On the
0.01-0.02 spreads the listed universe actually shows, improving a full
tick would cross the book or erase the capture, so the bot joins the
touch there and keeps the whole spread instead.

## License

MIT, see `LICENSE`.
