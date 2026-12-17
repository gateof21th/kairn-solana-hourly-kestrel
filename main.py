"""Kestrel hourly-bars bot: cost-aware trend following, long only, paper replay.

Idea: the prize bar is equal-weight buy-and-hold over 72 hourly bars, so the
bot wants broad exposure in a rising tape and mostly cash in a falling one,
without paying the 15 bps/side modelled cost (10 fee + 5 slippage, plus pool
impact) on noise. It therefore

* opens a small equal probe in the four lower-beta names on the first
  tradable bar (no warm-up history exists, and sitting out a rally that
  starts at bar 0 is the expensive error against buy-and-hold);
* at reviews on bars 6, 18, 30, ... scores every symbol on multi-horizon
  momentum scaled by its own hourly volatility, and moves toward target
  weights only for names whose absolute trend is positive (with a
  hysteresis band so a held name is not churned on noise);
* caps any name below the 25% weight cap, scales total exposure by market
  breadth and by the history seen (near-unanimous strength overrides the
  ramp), and only trades when the gap to target is worth several times
  the round-trip cost;
* between reviews cuts a position down hard from cost or in a confirmed
  downtrend, finishes risk-on rotations the bar after sell cash lands,
  and de-risks hard if portfolio drawdown from its peak gets large.

Deterministic: no clock, environment, network or randomness.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

PROBE = ("SOL", "WETH", "JITOSOL", "RAY")
PROBE_WEIGHT = 0.055          # per name, 22% total initial exposure
REBALANCE_EVERY = 12          # bars between target-weight reviews
MAX_WEIGHT = 0.235            # stay clear of the 2500 bps cap
MIN_GAP = 0.05                # ignore target gaps under 5% of equity
BUY_SCORE = 0.40              # vol-scaled momentum needed to open/add
HOLD_SCORE = -0.15            # hysteresis: keep holding above this
MAX_SLIPPAGE_BPS = 120        # next open may gap; do not chase beyond this
COST_BPS = 15                 # modelled fee + slippage per side

history = {}                  # symbol -> [close, ...] in arrival order
peak_equity = 0
filled_trades = 0
awaiting_reinvest = False     # sells sent; their cash lands next batch


def _ret(closes, hours):
    """Log return over the last `hours` bars, or None without the history."""
    if len(closes) <= hours:
        return None
    return math.log(closes[-1] / closes[-1 - hours])


def _vol(closes):
    """Hourly log-return stdev over up to the last 36 bars (floored)."""
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(max(1, len(closes) - 36), len(closes))]
    if len(rets) < 4:
        return 0.008
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0025)


def score(closes):
    """Volatility-scaled momentum over 4h/12h/30h.

    A horizon only counts once that much history exists: shrinking every
    horizon to the few bars available would count one short move three
    times and read a 6-bar bounce as a confirmed trend.
    """
    parts = []
    for hours, weight in ((4, 0.35), (12, 0.40), (30, 0.25)):
        r = _ret(closes, hours)
        if r is not None:
            parts.append((weight, r / math.sqrt(hours)))
    if not parts:
        return 0.0
    total_w = sum(w for w, _ in parts)
    return sum(w * r for w, r in parts) / total_w / _vol(closes)


def targets(state):
    """Target weight per symbol from current scores and market breadth."""
    scored = {s: score(history[s]) for s in history if len(history[s]) >= 3}
    if not scored:
        return {}
    # A name must clear BUY_SCORE to open, but only fall below HOLD_SCORE
    # to be dropped: the band stops bounce-driven churn paying 30 bps a
    # round trip. It must also be up over the medium horizon in absolute
    # terms, so a sharp bounce inside a downtrend is not bought.
    def eligible(sym):
        closes = history[sym]
        medium = _ret(closes, min(12, len(closes) - 1))
        floor = HOLD_SCORE if sym in state.positions else BUY_SCORE
        return scored[sym] > floor and medium is not None and medium > 0

    # Held names get a selection bonus: rotating the fourth slot on a
    # whisker of score pays two spreads for no expected gain.
    positive = sorted((s for s in scored if eligible(s)),
                      key=lambda s: scored[s] + (0.15 if s in state.positions else 0.0),
                      reverse=True)[:4]
    breadth = sum(1 for v in scored.values() if v > BUY_SCORE) / len(scored)
    # Full exposure only when most names trend up strongly; a lone riser
    # gets a partial book, a falling tape gets cash. Exposure also ramps
    # with the history seen: a score built on seven bars is a guess, and
    # sizing it like a confirmed trend is how a bounce becomes a drawdown.
    seen = max(len(c) for c in history.values())
    ramp = 0.35 + 0.60 * min(1.0, seen / 36.0)
    exposure = min(ramp, 0.25 + 0.70 * breadth) if positive else 0.0
    if not positive:
        return {}
    raw = {s: min(MAX_WEIGHT, 0.08 + 0.10 * scored[s]) for s in positive}
    # A near-unanimous strong trend is confirmation enough on its own:
    # waiting out the ramp in a broad rally is exactly how this bot would
    # finish behind plain buy-and-hold, so go near-full in the top names.
    if breadth >= 0.85 and seen >= 18:
        exposure = 0.95
        raw = {s: MAX_WEIGHT for s in positive}
    scale = min(1.0, exposure / sum(raw.values()))
    return {s: w * scale for s, w in raw.items()}


def buy_orders(state, want, min_notional):
    """Buys toward target weights, sized against cash already on hand."""
    orders = []
    cash = state.cash
    for sym, weight in sorted(want.items(), key=lambda kv: -kv[1]):
        held = state.positions.get(sym)
        held_value = state.value(sym, held.qty) if held else 0
        gap_value = weight * state.equity - held_value
        if gap_value < MIN_GAP * state.equity:
            continue
        amount = int(min(gap_value, cash * 0.98, state.weight_room(sym) * 0.98))
        if amount < min_notional:
            continue
        if (state.impact_bps(sym, amount) or 0) > 25:
            continue            # pool too thin for this size; skip
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= amount
    return orders


def on_batch(state, batch):
    global peak_equity, filled_trades, awaiting_reinvest
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    filled_trades += sum(1 for f in batch.get("fills", []) if f.get("status") == "filled")
    peak_equity = max(peak_equity, state.equity)
    if state.warming_up:
        return []
    seq = state.seq - state.warmup_bars
    equity = state.equity
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])

    # First tradable bar: small probe so an immediate rally is not missed.
    if seq == 0 and not state.positions:
        orders = []
        for sym in PROBE:
            if state.close(sym) is None:
                continue
            amount = int(equity * PROBE_WEIGHT)
            if amount >= min_notional:
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return orders

    # Hard de-risk, checked every bar: a deep drawdown means the trend
    # read is wrong; go flat rather than ride toward the 25% guardrail.
    if peak_equity and equity < 0.90 * peak_equity and state.positions:
        return [{"side": "sell", "symbol": s, "qty": h.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}
                for s, h in sorted(state.positions.items())]

    # Between rebalances, only risk exits run (every 3 bars): a position
    # down hard from cost, or in a confirmed downtrend, is cut without
    # waiting for the next target review. Entries stay on the slow clock
    # so noise does not churn the book.
    # Sell proceeds from the last review have now landed: finish moving
    # toward target instead of leaving the cash idle until the next one.
    if awaiting_reinvest:
        awaiting_reinvest = False
        want = targets(state)
        # Only chase the rotation when the target book is actually risk-on;
        # in a weak tape the sell was the point, and rebuying next bar
        # just pays the spread to undo it.
        if sum(want.values()) >= 0.5:
            return buy_orders(state, want, min_notional)
        return []

    # First review at bar 6 (enough bars for the 4h horizon), then every
    # REBALANCE_EVERY bars: 6, 18, 30, ... in a 72-bar window.
    if seq < 6 or (seq - 6) % REBALANCE_EVERY != 0:
        if seq % 3 != 0:
            return []
        exits = []
        for sym, holding in sorted(state.positions.items()):
            value = state.value(sym, holding.qty)
            if value < 0.94 * holding.cost or score(history.get(sym, [])) < -0.9:
                exits.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                              "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return exits

    want = targets(state)
    orders = []
    # Sells first (their proceeds cannot fund buys in the same reply, so
    # buys below are sized against cash already on hand; whatever they
    # cannot fund is retried next batch, once the sell cash has landed).
    for sym, holding in sorted(state.positions.items()):
        value = state.value(sym, holding.qty)
        gap = value / equity - want.get(sym, 0.0)
        underwater = value < 0.965 * holding.cost
        if gap > MIN_GAP or (sym not in want and underwater):
            frac = 1.0 if sym not in want else min(1.0, gap / max(value / equity, 1e-9))
            qty = int(holding.qty * frac)
            if qty > 0 and value * frac >= min_notional:
                orders.append({"side": "sell", "symbol": sym, "qty": qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
    orders += buy_orders(state, want, min_notional)
    if any(o["side"] == "sell" for o in orders):
        awaiting_reinvest = True
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
