#!/usr/bin/env python3
"""Hourly Solana trading bot for the make.fun bars-replay/v1 template.

Strategy (long only, paper money, no network, deterministic):

1. Anchor: on the first tradable bar, buy an equal-weight slice of every
   priced symbol totalling 85% of equity. This starts the book close to
   the buy-and-hold baseline (the bar an entry must beat) instead of
   sitting in cash while the first trend forms, and keeps 15% cash so
   later rotation buys are not blocked waiting for sell proceeds.
2. Rotate every 12 bars (first check 12 bars in, once a 12-bar return
   exists): a core-satellite target.
   - Core: 50% of the gross exposure spread equally over the universe.
   - Satellite: 50% concentrated in the top 4 symbols by risk-adjusted
     momentum, weighted by inverse volatility. Momentum blends 6-, 12-
     and 24-bar log returns (0.4/0.4/0.2); the score divides by the
     trailing 24-bar hourly volatility, so a quiet steady riser ranks
     above a violent spike of the same size. Only positive scores are
     eligible for the satellite.
3. Regime-scaled gross exposure from the median 12-bar return across
   the universe: 98% in a clear uptrend (median > +0.5%), 85% in a
   mixed tape, and 0% (all cash) in a clear downtrend (median < -1%).
   Sitting out a broad selloff is where most of the margin over
   buy-and-hold comes from; staying near fully invested otherwise
   avoids lagging it in a rally.
4. Turnover control: a symbol is only traded when its current weight
   differs from target by more than 4% of equity, and rebalances are
   12 bars apart, so fees (10 bps) plus slippage (5 bps) plus pool
   impact stay a small drag. One exception: a zero target always
   exits in full, however small the position. The band exists to
   avoid paying fees on marginal reweights, not to strand dust
   positions the strategy has decided to hold none of; without the
   exception the all-cash downtrend and drawdown targets would
   quietly keep up to 4% per symbol invested. Sells go out on the
   rebalance bar; buys follow on the next bar, because a sell's
   proceeds never fund a buy in the same reply.
5. Drawdown circuit breaker: if equity falls 12% below its peak, gross
   exposure is capped at 30%; at 18% below peak the target is all
   cash. This protects the 25% maximum-drawdown guardrail.

Orders decided on bar k fill at bar k+1's open (template latency), so
nothing here uses future information. Prices are only ever used as
ratios of closes the harness has already shown. No clock, no random,
no environment, no network: two runs produce identical orders.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

INITIAL_GROSS = 0.85
REBALANCE_EVERY = 12
CORE_FRACTION = 0.5
SATELLITE_N = 4
MOMENTUM_WEIGHTS = ((6, 0.4), (12, 0.4), (24, 0.2))
GROSS_UP = 0.98
GROSS_MIXED = 0.85
GROSS_DOWN = 0.0
REGIME_UP_MEDIAN_R12 = 0.005
REGIME_DOWN_MEDIAN_R12 = -0.01
NO_TRADE_BAND = 0.04
MAX_WEIGHT = 0.245  # just under the template's 25% per-symbol cap
MIN_ORDER_FRACTION = 0.001  # skip dust orders below 0.1% of equity
MAX_SLIPPAGE_BPS = 500
DD_SOFT = 0.12
DD_HARD = 0.18


class Bot:
    def __init__(self):
        self.closes = {}  # symbol -> [latest close per batch, forward-filled]
        self.first_tradable_seq = None
        self.pending_target = None  # target weights whose buys go out next bar
        self.peak_equity = 0

    def on_hello(self, state):
        for symbol in state.symbols:
            self.closes[symbol] = []

    # ---- signal helpers -------------------------------------------------
    def _log_return(self, symbol, horizon):
        series = self.closes[symbol]
        if len(series) < 2:
            return 0.0
        back = min(horizon, len(series) - 1)
        latest, earlier = series[-1], series[-1 - back]
        if latest <= 0 or earlier <= 0:
            return 0.0  # a bad print must not crash the entry mid-window
        return math.log(latest / earlier)

    def _volatility(self, symbol):
        series = self.closes[symbol][-25:]
        returns = [
            math.log(series[i] / series[i - 1])
            for i in range(1, len(series))
            if series[i] > 0 and series[i - 1] > 0
        ]
        if len(returns) < 3:
            return 0.005
        return max(statistics.pstdev(returns), 0.0015)

    def _score(self, symbol):
        momentum = sum(w * self._log_return(symbol, h) for h, w in MOMENTUM_WEIGHTS)
        return momentum / (self._volatility(symbol) * math.sqrt(12))

    def _target_weights(self, state, symbols):
        median_r12 = statistics.median(self._log_return(s, 12) for s in symbols)
        if median_r12 > REGIME_UP_MEDIAN_R12:
            gross = GROSS_UP
        elif median_r12 > REGIME_DOWN_MEDIAN_R12:
            gross = GROSS_MIXED
        else:
            gross = GROSS_DOWN
        drawdown = 1.0 - state.equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown > DD_HARD:
            gross = 0.0
        elif drawdown > DD_SOFT:
            gross = min(gross, 0.30)
        target = {s: 0.0 for s in symbols}
        if gross <= 0:
            return target
        for s in symbols:
            target[s] = gross * CORE_FRACTION / len(symbols)
        ranked = sorted(symbols, key=lambda s: (-self._score(s), s))
        satellite = [s for s in ranked if self._score(s) > 0][:SATELLITE_N]
        if satellite:
            raw = {s: 1.0 / self._volatility(s) for s in satellite}
            total = sum(raw.values())
            for s in satellite:
                target[s] += gross * (1.0 - CORE_FRACTION) * raw[s] / total
        return {s: min(w, MAX_WEIGHT) for s, w in target.items()}

    # ---- order construction ---------------------------------------------
    def _current_weights(self, state, symbols):
        weights = {}
        for s in symbols:
            holding = state.positions.get(s)
            value = state.value(s, holding.qty) if holding else 0
            weights[s] = value / state.equity if state.equity else 0.0
        return weights

    def _sell_orders(self, state, symbols, target, current):
        orders = []
        for s in symbols:
            excess = current[s] - target[s]
            holding = state.positions.get(s)
            # A zero target is an exit decision, not a reweight: sell the
            # whole position even inside the no-trade band, so dust
            # cannot keep the book invested against a cash target.
            if holding and excess > 0 and (target[s] == 0 or excess > NO_TRADE_BAND):
                fraction = min(1.0, excess / current[s]) if current[s] > 0 else 1.0
                qty = holding.qty if target[s] == 0 else int(holding.qty * fraction)
                if qty > 0 and state.value(s, qty) >= MIN_ORDER_FRACTION * state.equity:
                    orders.append(
                        {"side": "sell", "symbol": s, "qty": qty,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}
                    )
        return orders

    def _buy_orders(self, state, symbols, target, current):
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        needs = {}
        for s in symbols:
            need = (target[s] - current[s]) * state.equity
            if need > NO_TRADE_BAND * state.equity:
                needs[s] = min(need, state.weight_room(s))
        total = sum(needs.values())
        if total <= 0:
            return []
        scale = min(1.0, (state.cash * 0.995) / total)
        orders = []
        for s in symbols:
            if s not in needs:
                continue
            amount = int(needs[s] * scale)
            if amount >= max(min_notional, MIN_ORDER_FRACTION * state.equity):
                orders.append(
                    {"side": "buy", "symbol": s, "notional_quote_units": amount,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}
                )
        return orders

    # ---- main callback ----------------------------------------------------
    def on_batch(self, state, batch):
        symbols = [s["symbol"] for s in state.hello["symbols"]]
        for s in symbols:
            close = state.close(s)
            if close is not None and close > 0:
                self.closes[s].append(close)
            elif self.closes[s]:
                self.closes[s].append(self.closes[s][-1])
        self.peak_equity = max(self.peak_equity, state.equity)
        if state.warming_up:
            return []
        if self.first_tradable_seq is None:
            self.first_tradable_seq = state.seq
        rel = state.seq - self.first_tradable_seq
        priced = [s for s in symbols
                  if state.close(s) is not None and state.close(s) > 0]
        if not priced or state.equity <= 0:
            return []
        current = self._current_weights(state, symbols)

        # Buys queued by the previous bar's rebalance (sell proceeds have
        # now landed in cash).
        if self.pending_target is not None:
            target = self.pending_target
            self.pending_target = None
            return self._buy_orders(state, symbols, target, current)

        history = min(len(self.closes[s]) for s in priced)
        if rel == 0 and history <= REBALANCE_EVERY:
            # Anchor book: equal weight, close to buy-and-hold.
            target = {s: INITIAL_GROSS / len(priced) if s in priced else 0.0
                      for s in symbols}
            return self._buy_orders(state, symbols, target,
                                    {s: 0.0 for s in symbols})
        if rel < REBALANCE_EVERY and history <= REBALANCE_EVERY:
            # Top up any anchor buys the market refused (e.g. slippage),
            # only while the book is still far below the anchor weight.
            target = {s: INITIAL_GROSS / len(priced) if s in priced else 0.0
                      for s in symbols}
            if sum(current.values()) < INITIAL_GROSS - 0.10:
                return self._buy_orders(state, symbols, target, current)
            return []
        if rel % REBALANCE_EVERY != 0 and not (rel == 0 and history > REBALANCE_EVERY):
            return []

        target = self._target_weights(state, priced)
        for s in symbols:
            target.setdefault(s, 0.0)
        sells = self._sell_orders(state, symbols, target, current)
        buys_needed = any(
            target[s] - current[s] > NO_TRADE_BAND for s in symbols
        )
        if sells:
            if buys_needed:
                self.pending_target = target
            return sells
        if buys_needed:
            return self._buy_orders(state, symbols, target, current)
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
