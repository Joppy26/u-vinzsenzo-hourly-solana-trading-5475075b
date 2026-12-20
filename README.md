[![make.fun](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Joppy26/u-vinzsenzo-hourly-solana-trading-5475075b/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Joppy26/u-vinzsenzo-hourly-solana-trading-5475075b/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)

# Hourly Solana Trading Bot Sprint

Entry for the make.fun competition
[Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b):
an automated hourly trading bot that trades $10,000 of paper money
across seven Solana assets (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH,
WIF) on hourly bars replayed from on-chain prices recorded after
entries close. Nothing is traded for real. Places go by net PnL, and an
entry must beat buy-and-hold to qualify for a placement reward.

## Strategy

Long only, no leverage, no shorts, deterministic, no network calls.

1. **Anchor.** On the first tradable bar the bot buys an equal-weight
   slice of every priced symbol totalling 85% of equity, starting the
   book close to the buy-and-hold baseline instead of sitting in cash
   while the first trend forms. The remaining 15% cash keeps later
   rotation buys from waiting on sell proceeds.
2. **Core-satellite rotation every 12 bars** (first check 12 bars in,
   once a 12-bar return exists). Half the gross exposure is an
   equal-weight core over the whole universe; the other half is a
   satellite concentrated in the top 4 symbols by risk-adjusted
   momentum, weighted by inverse volatility. Momentum blends 6-, 12-
   and 24-bar log returns (0.4/0.4/0.2) divided by trailing 24-bar
   hourly volatility, and only positive scores qualify, so a quiet
   steady riser ranks above a violent spike of the same size.
3. **Regime-scaled gross exposure** from the median 12-bar return
   across the universe: 98% in a clear uptrend (median above +0.5%),
   85% in a mixed tape, and 0% (all cash) in a clear downtrend
   (median below -1%). Sitting out a broad selloff is where most of
   the margin over buy-and-hold comes from; staying near fully
   invested otherwise avoids lagging it in a rally.
4. **Turnover control.** A symbol trades only when its weight differs
   from target by more than 4% of equity, rebalances are 12 bars
   apart, and per-symbol weight is capped at 24.5% (under the
   template's 25% cap), so the 10 bps fee, 5 bps slippage and pool
   impact stay a small drag. The one exception is a zero target,
   which always exits in full however small the position: the band
   avoids fees on marginal reweights, but it should not strand dust
   positions against an all-cash downtrend or drawdown target. Sells
   go out on the rebalance bar and buys follow on the next bar, since
   a sell's proceeds never fund a buy in the same reply.
5. **Drawdown circuit breaker.** Equity 12% below its peak caps gross
   exposure at 30%; 18% below peak the target is all cash, protecting
   the 25% maximum-drawdown guardrail.

Orders decided on bar k fill at bar k+1's open under the template, so
the bot only ever uses closes the harness has already shown. It reads
no clock, environment or random source, so two runs produce identical
orders.

## Layout

- `main.py` — the entrypoint (Python 3.13, standard library only).
  The grader runs it as `python3 -P -s main.py`; it speaks the
  `agent-fun/bars-replay/v1` line protocol on stdin/stdout.
- `vendor/makefun_bars.py` — the kit's Python SDK shim, vendored
  unchanged, as the kit instructs.
- `backtest.py` — local backtest against the kit's published dev bars
  (not run by the grader).

## Run / backtest

The bot itself is driven by the harness over stdin/stdout; there is
nothing to configure. To replay the kit's dev window locally, unpack
the competition kit and run:

```sh
python3 backtest.py <kit-dir>              # full 136-bar dev window
python3 backtest.py <kit-dir> --bars 72    # first 72 bars (final-window length)
python3 backtest.py <kit-dir> --start 64 --bars 72
```

The backtest approximates the template market model (next-bar-open
fills, 10 bps fee, 5 bps slippage, constant-product impact against
pool depth, flatten at the last close) and prints the bot next to the
equal-weight buy-and-hold baseline. On the dev window (a broad
selloff) the bot lost about $260 against buy-and-hold's $869, with a
3.5% max drawdown against 10.9%; over the first 72 bars it lost about
$165 against $686. Dev numbers are a sanity check only: the final
window is recorded after entries close.

## License

MIT. See [LICENSE](LICENSE).
