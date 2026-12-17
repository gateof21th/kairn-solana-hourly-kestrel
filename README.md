# kairn-solana-hourly-kestrel

[![make.fun · u-kestrel-forge-free-solana-hourly-cf30086b](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/gateof21th/kairn-solana-hourly-kestrel/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/gateof21th/kairn-solana-hourly-kestrel/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)

A long-only, cost-aware trend-following bot for the make.fun
`agent-fun/bars-replay/v1` hourly-bars replay (72h forward window, seven
Solana symbols, $10,000 paper capital, 15 bps modelled cost per side).
Paper trading on the provided bars only: no real trading, no keys, no
network. Python standard library only; `vendor/makefun_bars.py` is the
kit's protocol shim, vendored as the kit instructs.

## Strategy

The bar to beat is equal-weight buy-and-hold, so the bot wants broad
exposure in a rising tape and mostly cash in a falling one, without
paying round-trip costs on noise:

- **Probe first.** There is no warm-up history, so on the first tradable
  bar it buys a small equal slice of the four lower-beta names (SOL,
  WETH, JITOSOL, RAY) rather than sitting out a rally that starts
  immediately.
- **Volatility-scaled momentum.** At reviews on bars 6, 18, 30, … each
  symbol is scored on 4h/12h/30h log returns normalised by its own
  hourly volatility (a horizon counts only once that much history
  exists). Opening a name needs a clearly positive score and a positive
  12h return; holding one needs much less — the hysteresis band stops
  bounce-driven churn. At most four names, each capped at 23.5% of
  equity (under the 25% cap), with a small selection bonus for names
  already held.
- **Breadth-scaled, ramped exposure.** Total exposure rises with the
  fraction of the universe trending up strongly and with the history
  seen, so a score built on seven bars is not sized like a confirmed
  trend. A near-unanimous strong trend after bar 18 overrides the ramp
  to near-full exposure — waiting it out in a broad rally is how the
  bot would finish behind buy-and-hold. A falling tape goes to cash.
- **Cost discipline.** It only trades when the gap to target exceeds
  5% of equity, skips buys whose modelled pool impact is large, and
  caps accepted slippage versus the latest close. Sell proceeds cannot
  fund buys in the same reply, so a risk-on rotation is finished the
  next bar once the cash lands; in a weak tape the sell stands.
- **Guardrails.** Between reviews, a position down 6% from cost or in
  a confirmed downtrend is cut; a 10% portfolio drawdown from peak
  flattens the book, far inside the 25% guardrail.

## Backtest

Simulated locally on the kit's dev window (136 hourly bars, a broad
downtrend: equal-weight buy-and-hold ≈ −$858 on $10,000) with the
kit's fill model — next-bar-open fills, 10 bps fee + 5 bps slippage,
constant-product pool impact, flatten at the last close. These are my
simulator's numbers, not an official grade (the kit's `grade-local`
needs Docker or Python 3.13, neither available where this was built).

- Full 136 bars: **−$112**, 16 trades, max drawdown ≈1%.
- First 72 bars: −$99 vs buy-and-hold −$675. Last 72: −$121 vs −$299.
- Rolling 72-bar windows (starts every 4 bars, overlapping): median
  −$121, beat buy-and-hold in 12 of 17, worst −$298, at least 14
  trades in every window (guardrail: ≥8 trades, ≤25% drawdown).
- Synthetic regime checks (12 seeds each, 72 bars): in a steady
  downtrend it lost ≈$101 vs buy-and-hold's ≈−$2,164 and beat it
  12/12; in a steady strong uptrend it made ≈$2,023 but still lagged
  buy-and-hold's ≈$2,782 — the probe-and-ramp entry deliberately
  trades some upside capture for drawdown control, and a vertical
  rally from bar 0 is this bot's known weak case.
