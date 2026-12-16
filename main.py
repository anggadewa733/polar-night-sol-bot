"""Polar-night hourly bot: sleep through the storm, stay dressed for dawn.

The bar batch protocol (agent-fun/bars-replay/v1) gives one batch of
hourly bars at a time; orders decided on a batch fill at the next bar
open. Three days of hourly bars is mostly noise, so this bot trades
rarely and on purpose:

* Hello, then straight in: on the first tradable batch it buys every
  symbol in the universe at fixed low-beta weights (WETH and the SOL
  complex heavy, memecoins light). Buy-and-hold is the bar to beat, so
  the bot starts invested like it, just tilted toward the names that
  fall least when the whole board is red.
* A volatility-regime cut, the one lever pulled hard: if the median
  symbol is down more than 2% over 12 bars and at most one name sits
  above its EMA, it sells 85% of every position and waits in cash.
  Re-entry is deliberately much harder than the exit: only a median
  12-bar gain above 3% with breadth back counts as a healed tape,
  never a timer and never a dead-cat bounce.
* One dispersion tilt late in the window: if the 24-bar spread
  between best and worst symbol is wide, trim the two laggards and
  add the proceeds to the two leaders (respecting the weight cap).
* Guardrails: a drawdown stop halves exposure once, and a cheap
  forced trim near the end keeps the trade count above the minimum
  if the market never gave a reason to move.

Deterministic throughout: sorted symbols, fixed windows, no clock,
no randomness, no network.
"""

import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

# Fixed opening weights, low-beta first. Unknown symbols (a different
# universe than expected) share whatever weight is left over.
TARGET_WEIGHTS = {
    "WETH": 0.22,
    "SOL": 0.19,
    "JITOSOL": 0.16,
    "RAY": 0.12,
    "WIF": 0.11,
    "POPCAT": 0.10,
    "FARTCOIN": 0.10,
}
EMA_SPAN = 18
REGIME_LOOKBACK = 12
CUT_MEDIAN_RETURN = -0.02
CUT_MAX_BREADTH = 1
CUT_FRACTION = 0.85
MAX_CUTS = 2
REENTER_MEDIAN_RETURN = 0.03
REENTER_AFTER_DRAWDOWN_RETURN = 0.035
REENTER_MIN_BREADTH = 5
LATE_REENTER_BAR = 60
LATE_REENTER_RETURN = 0.025
TILT_AT_BAR = 40
TILT_LOOKBACK = 24
TILT_MIN_SPREAD = 0.05
DRAWDOWN_STOP = 0.88
FORCE_TRIM_AT_BAR = 60
MIN_TRADES_WANTED = 8
SLIPPAGE_BPS = 300

closes = {}
ema = {}
tradable_bars = 0
fills_seen = 0
peak_equity = 0
regime = "in"
cuts_used = 0
cut_at_bar = -10**9
drawdown_stopped = False
tilt_stage = 0
tilt_ranked = []
forced_trim_done = False
opened = False


def note_bars(batch):
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        price = int(bar["c"])
        series = closes.setdefault(symbol, [])
        series.append(price)
        if len(series) > 96:
            del series[: len(series) - 96]
        alpha = 2.0 / (EMA_SPAN + 1)
        ema[symbol] = price if symbol not in ema else alpha * price + (1 - alpha) * ema[symbol]


def count_fills(batch):
    global fills_seen
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            fills_seen += 1


def weights_for(symbols):
    known = {s: TARGET_WEIGHTS[s] for s in symbols if s in TARGET_WEIGHTS}
    unknown = [s for s in symbols if s not in TARGET_WEIGHTS]
    leftover = max(0.0, 1.0 - sum(known.values()))
    weights = dict(known)
    if unknown:
        for symbol in unknown:
            weights[symbol] = leftover / len(unknown)
    total = sum(weights.values())
    if total <= 0:
        return {s: 1.0 / len(symbols) for s in symbols}
    return {s: w / total for s, w in weights.items()}


def held_value(state, symbol):
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return 0
    return state.value(symbol, holding.qty)


def buy_order(symbol, notional):
    return {
        "side": "buy",
        "symbol": symbol,
        "notional_quote_units": int(notional),
        "max_slippage_bps": SLIPPAGE_BPS,
    }


def sell_fraction_order(state, symbol, fraction):
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return None
    qty = int(holding.qty * fraction)
    if qty <= 0:
        return None
    return {
        "side": "sell",
        "symbol": symbol,
        "qty": qty,
        "max_slippage_bps": SLIPPAGE_BPS,
    }


def opening_orders(state, symbols):
    weights = weights_for(symbols)
    orders = []
    for symbol in symbols:
        notional = int(state.cash * weights[symbol])
        room = state.weight_room(symbol)
        notional = min(notional, room)
        if notional >= 1_000_000:
            orders.append(buy_order(symbol, notional))
    return orders


def regime_signal(symbols):
    returns = []
    breadth = 0
    for symbol in symbols:
        series = closes.get(symbol, [])
        if len(series) > REGIME_LOOKBACK and series[-1 - REGIME_LOOKBACK] > 0:
            returns.append(series[-1] / series[-1 - REGIME_LOOKBACK] - 1.0)
        if symbol in ema and series and series[-1] > ema[symbol]:
            breadth += 1
    if not returns:
        return None, breadth
    return statistics.median(returns), breadth


def cut_orders(state, symbols, fraction):
    orders = []
    for symbol in symbols:
        order = sell_fraction_order(state, symbol, fraction)
        if order is not None and held_value(state, symbol) >= 1_000_000:
            orders.append(order)
    return orders


def reenter_orders(state, symbols):
    weights = weights_for(symbols)
    gaps = {}
    for symbol in symbols:
        gap = weights[symbol] * state.equity - held_value(state, symbol)
        if gap > 0:
            gaps[symbol] = gap
    total_gap = sum(gaps.values())
    if total_gap <= 0 or state.cash <= 0:
        return []
    orders = []
    for symbol in symbols:
        if symbol not in gaps:
            continue
        notional = int(state.cash * gaps[symbol] / total_gap)
        notional = min(notional, state.weight_room(symbol))
        if notional >= 1_000_000:
            orders.append(buy_order(symbol, notional))
    return orders


def tilt_orders(state, symbols):
    global tilt_stage, tilt_ranked
    if tilt_stage == 0:
        momentum = {}
        for symbol in symbols:
            series = closes.get(symbol, [])
            if len(series) > TILT_LOOKBACK and series[-1 - TILT_LOOKBACK] > 0:
                momentum[symbol] = series[-1] / series[-1 - TILT_LOOKBACK] - 1.0
        if len(momentum) < 4:
            tilt_stage = 2
            return []
        tilt_ranked = sorted(momentum, key=lambda s: (-momentum[s], s))
        spread = momentum[tilt_ranked[0]] - momentum[tilt_ranked[-1]]
        if spread <= TILT_MIN_SPREAD:
            tilt_stage = 2
            return []
        tilt_stage = 1
        orders = []
        for symbol in tilt_ranked[-2:]:
            order = sell_fraction_order(state, symbol, 0.6)
            if order is not None:
                orders.append(order)
        return orders
    if tilt_stage == 1:
        tilt_stage = 2
        orders = []
        for symbol in tilt_ranked[:2]:
            room = state.weight_room(symbol)
            notional = min(room, int(state.cash * 0.48))
            if notional >= 1_000_000:
                orders.append(buy_order(symbol, notional))
        return orders
    return []


def on_batch(state, batch):
    global tradable_bars, peak_equity, regime, cuts_used, cut_at_bar
    global drawdown_stopped, forced_trim_done, opened

    note_bars(batch)
    count_fills(batch)
    if state.warming_up:
        return []

    symbols = sorted(state.symbols)
    tradable_bars += 1
    peak_equity = max(peak_equity, state.equity)

    if not opened:
        opened = True
        return opening_orders(state, symbols)

    if regime == "in" and not drawdown_stopped and peak_equity > 0:
        if state.equity < DRAWDOWN_STOP * peak_equity:
            drawdown_stopped = True
            regime = "cut"
            cut_at_bar = tradable_bars
            return cut_orders(state, symbols, 0.5)

    median_return, breadth = regime_signal(symbols)
    if median_return is not None:
        if (
            regime == "in"
            and cuts_used < MAX_CUTS
            and median_return < CUT_MEDIAN_RETURN
            and breadth <= CUT_MAX_BREADTH
        ):
            regime = "cut"
            cuts_used += 1
            cut_at_bar = tradable_bars
            return cut_orders(state, symbols, CUT_FRACTION)
        reenter_bar = (
            REENTER_AFTER_DRAWDOWN_RETURN if drawdown_stopped else REENTER_MEDIAN_RETURN
        )
        if tradable_bars >= LATE_REENTER_BAR:
            # Too few bars left to earn back two crossings of fees.
            reenter_bar = max(reenter_bar, LATE_REENTER_RETURN)
        # No clock-based re-entry: a timer walks back into a falling
        # tape. Cash is a position; only a healed tape ends it.
        if regime == "cut" and (
            median_return > reenter_bar and breadth >= REENTER_MIN_BREADTH
        ):
            regime = "in"
            return reenter_orders(state, symbols)

    if regime == "in" and tradable_bars >= TILT_AT_BAR and tilt_stage < 2:
        orders = tilt_orders(state, symbols)
        if orders:
            return orders

    if (
        not forced_trim_done
        and tradable_bars >= FORCE_TRIM_AT_BAR
        and fills_seen < MIN_TRADES_WANTED
    ):
        forced_trim_done = True
        biggest = max(symbols, key=lambda s: held_value(state, s))
        order = sell_fraction_order(state, biggest, 0.05)
        if order is not None:
            return [order]

    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
