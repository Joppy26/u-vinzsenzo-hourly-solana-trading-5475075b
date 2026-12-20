#!/usr/bin/env python3
"""Local backtest on the kit's published dev bars (not run by the grader).

Usage: python3 backtest.py <kit-dir> [--start N] [--bars N]

Replays the dev window through the real bot (main.Bot) with the
template's market model approximated from the kit rules: orders decided
on bar k fill at bar k+1's open, 10 bps fee, 5 bps slippage, plus
constant-product impact against that bar's pool depth; positions are
flattened at the last close. Also runs the equal-weight buy-and-hold
baseline on the same window for comparison. Deterministic: running it
twice prints identical output.
"""

import gzip
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402
from main import Bot  # noqa: E402

FEE_BPS = 10
SLIPPAGE_BPS = 5
CAPITAL = 10_000_000_000  # $10,000 in micro-USDC


def load_kit(kit_dir):
    with open(os.path.join(kit_dir, "dataset", "manifest.json")) as f:
        manifest = json.load(f)
    symbols = []
    bars = {}
    for entry in manifest["symbols"]:
        symbols.append(
            {"symbol": entry["symbol"], "price_scale": entry["price_scale"],
             "qty_scale": entry["qty_scale"]}
        )
        path = os.path.join(kit_dir, "dataset", entry["file"])
        with gzip.open(path, "rt") as f:
            bars[entry["symbol"]] = [json.loads(line) for line in f]
    return symbols, bars


def impact_factor(bar, amount_micro):
    depth = [int(d) for d in bar["o_depth"]]  # micro-USDC per hop
    return 1.0 + sum(amount_micro / d for d in depth)


def run_window(symbols, bars, start, length, bot_factory):
    hello = {
        "type": "hello", "protocol": makefun_bars.PROTOCOL, "seed": "0",
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": str(CAPITAL)},
        "symbols": symbols,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500},
        "fees": {"fee_bps": FEE_BPS, "slippage_bps": SLIPPAGE_BPS,
                 "min_notional_quote_units": "1000000"},
        "warmup_bars": 0,
    }
    state = makefun_bars.BarsState(hello)
    bot = bot_factory()
    if hasattr(bot, "on_hello"):
        bot.on_hello(state)
    scales = {s["symbol"]: s for s in symbols}
    cash = float(CAPITAL)
    qty = {s["symbol"]: 0.0 for s in symbols}
    cost = {s["symbol"]: 0.0 for s in symbols}
    pending = []
    trades = 0
    peak = float(CAPITAL)
    max_drawdown = 0.0

    def value(symbol, q, price):
        s = scales[symbol]
        return q * price * 10 ** 6 / 10 ** (s["qty_scale"] + s["price_scale"])

    for offset in range(length):
        i = start + offset
        # Fill pending orders at this bar's open.
        for order in pending:
            symbol = order["symbol"]
            bar = bars[symbol][i]
            open_price = int(bar["o"])
            if order["side"] == "buy":
                spend = min(float(order["notional_quote_units"]), cash)
                if spend < 1_000_000:
                    continue
                exec_price = open_price * (1 + SLIPPAGE_BPS / 10_000) \
                    * impact_factor(bar, spend)
                s = scales[symbol]
                bought = spend * (1 - FEE_BPS / 10_000) \
                    * 10 ** (s["qty_scale"] + s["price_scale"]) \
                    / (exec_price * 10 ** 6)
                qty[symbol] += bought
                cost[symbol] += spend
                cash -= spend
                trades += 1
            else:
                sold = min(float(order["qty"]), qty[symbol])
                gross = value(symbol, sold, open_price)
                if gross < 1_000_000 and sold < qty[symbol]:
                    continue
                proceeds = gross / impact_factor(bar, gross) \
                    * (1 - SLIPPAGE_BPS / 10_000) * (1 - FEE_BPS / 10_000)
                if qty[symbol] > 0:
                    cost[symbol] *= (qty[symbol] - sold) / qty[symbol]
                qty[symbol] -= sold
                cash += proceeds
                trades += 1
        pending = []
        # Build the batch the harness would send.
        batch_bars = []
        for s in symbols:
            bar = dict(bars[s["symbol"]][i])
            bar["symbol"] = s["symbol"]
            batch_bars.append(bar)
        equity = cash + sum(
            value(s["symbol"], qty[s["symbol"]], int(bars[s["symbol"]][i]["c"]))
            for s in symbols
        )
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, 1 - equity / peak)
        account = {
            "cash_quote_units": str(int(cash)),
            "equity_quote_units": str(int(equity)),
            "positions": [
                {"symbol": s["symbol"], "qty": str(int(qty[s["symbol"]])),
                 "cost_quote_units": str(int(cost[s["symbol"]]))}
                for s in symbols if qty[s["symbol"]] > 0
            ],
        }
        batch = {"type": "batch", "seq": offset,
                 "t": bars[symbols[0]["symbol"]][i]["t"],
                 "bars": batch_bars, "fills": [], "account": account}
        state.apply_batch(batch)
        if offset < length - 1:
            orders = bot.on_batch(state, batch)
            pending = state.to_orders(orders)
            state.record_orders(pending)
    # Flatten at the last close.
    last = start + length - 1
    for s in symbols:
        symbol = s["symbol"]
        if qty[symbol] > 0:
            bar = bars[symbol][last]
            gross = value(symbol, qty[symbol], int(bar["c"]))
            depth = [int(d) for d in bar["c_depth"]]
            impact = 1.0 + sum(gross / d for d in depth)
            cash += gross / impact * (1 - SLIPPAGE_BPS / 10_000) \
                * (1 - FEE_BPS / 10_000)
            trades += 1
    return cash - CAPITAL, trades, max_drawdown


class BuyAndHold:
    def __init__(self):
        self.done = False

    def on_batch(self, state, batch):
        if self.done:
            return []
        self.done = True
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if state.close(s["symbol"]) is not None]
        slice_micro = min(state.cash // len(symbols), state.weight_room(symbols[0]))
        return [{"side": "buy", "symbol": s,
                 "notional_quote_units": slice_micro,
                 "max_slippage_bps": 10_000} for s in symbols]


def main(argv):
    kit_dir = argv[1]
    start = int(argv[argv.index("--start") + 1]) if "--start" in argv else 0
    symbols, bars = load_kit(kit_dir)
    total = min(len(bars[s["symbol"]]) for s in symbols)
    length = int(argv[argv.index("--bars") + 1]) if "--bars" in argv else total - start
    for label, factory in (("bot", Bot), ("buy-and-hold", BuyAndHold)):
        pnl, trades, drawdown = run_window(symbols, bars, start, length, factory)
        print(f"{label}: start={start} bars={length} "
              f"net_pnl_usd={pnl / 1e6:.2f} trades={trades} "
              f"max_drawdown={drawdown:.4f}")


if __name__ == "__main__":
    main(sys.argv)
