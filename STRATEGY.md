# BTC Ledger bot

Conservative trend-following bot for make.fun's "BTC Ledger: Trade 3 Assets,
Keep the Most BTC" bounty. It starts with 1 BTC, trades ETH, SOL and RAY
against BTC on 15-minute candles, and is scored on the BTC it finishes with
times (1 - worst drawdown). Full strategy note: [STRATEGY.md](STRATEGY.md).

## The idea in one paragraph

The score is final BTC times (1 - worst drawdown), so a trade must earn more
than it can give back — and in a 72-hour window most exits only lock in
noise losses and fees. The bot therefore trades rarely, only with a clear
trend, and then rides it out: EMA(12) vs EMA(48) of the BTC-quoted close
with a 0.3% strength filter, buy 20% of total holdings per asset, and the
only exit is a hard stop 4% under the entry price. No trend-flip exit, no
trailing stop, no portfolio guard.

## Why this shape

The rules fix the playing field: three assets (ETH, SOL, RAY vs BTC — the
kit records only these three of the brief's fourteen), fills at the next
candle's open, 0.3% fee each way, every trade at least 20% of total
holdings, and the final window (Dec 11–14) is recorded only after entries
close, so nothing can be fitted to it. Three facts drive the design:

1. **Fees punish churn.** A round trip costs ~0.6% of the amount traded.
   The house's own 1-candle momentum baseline makes 440 trades on the
   practice window, pays 0.232 BTC in fees, and scores 0.6209. Any strategy
   that trades often starts deep underwater.
2. **Moves come in bursts.** In the practice window (Dec 1–4) all three
   assets were flat for two days, then rose 7–10% vs BTC on day 3. In the
   six Binance 3-day windows I checked, the same pattern shows up: most of
   a window's move lands on one day. A slow filter that waits for
   confirmation, then holds, catches the burst; a fast one whipsaws in the
   flat days before it.
3. **Exits cost more than they save here.** I tested ~30 variants
   (trailing stops 3–8%, EMA-flip exits, portfolio drawdown guards,
   faster/slower EMAs, 20–40% sizes, pyramiding, velocity and
   cross-sectional filters, hard stops 3–8%). The exits consistently lost
   money: they sold into pullbacks, paid fees, and locked the bot out of the
   rebound with re-entry cooldowns. The best family was "enter on trend,
   never exit" — and a single 4% hard stop from entry added cheap
   catastrophe insurance at no cost in seven windows (it fired once, in the
   Nov 8 down window, and helped).

## Parameters (fixed, not fitted to any one window)

| Parameter | Value | Why |
|---|---|---|
| Fast / slow EMA | 12 / 48 candles (3h / 12h) | Slow enough to ignore 15m noise, fast enough to enter a 1-day burst |
| Warm-up | 48 candles | EMAs need history before they mean anything |
| Strength filter | (fast-slow)/slow > 0.3% | Skip flat chop where the EMAs cross on noise |
| Buy size | 20% of total holdings | The minimum; max 60% exposed across three assets |
| Exit | hard stop 4% under entry | Only exit; bounds one position's damage to ~0.8% of holdings |
| Re-entry cooldown | 8 steps (2h) after a sell | Don't re-buy a falling asset at once |
| Retry gap | 4 steps between buy attempts | Don't spam a rejected buy |

## What the bot tracks

The bot mirrors the grader's ledger exactly (integer pBTC math, same
fee/fill rules from the kit's `sim/btc-ledger/ledger.ts`): BTC balance,
quantity per asset, pending orders, total holdings E, latest closes. That
mirror is what sizes buys (20% of E) and confirms fills — a pending order
counts as filled only when the asset's next line closes exactly one step
later, at that candle's open. A buy the mirror says the engine would reject
(insufficient BTC) is never sent.

## Backtest results

Local backtest driver replicates the house engine's integer math exactly
(verified: it reproduces the house momentum baseline's practice score, and
the hold baseline's 1.0). Windows: the kit's practice window (Dec 1–4,
from make.fun's own Solana DEX recordings) plus six 3-day windows of
Binance 15m ETHBTC / SOLBTC / RAYBTC (RAY via RAYUSDT/BTCUSDT).

| Window | Score | Final BTC | Worst DD | Trades |
|---|---|---|---|---|
| Kit practice Dec 1–4 | 1.0309 | 1.0465 | 1.49% | 3 |
| Binance Nov 2–5 | 1.0042 | 1.0118 | 0.75% | 3 |
| Binance Nov 8–11 | 0.9750 | 0.9908 | 1.60% | 2 |
| Binance Nov 15–18 | 1.0051 | 1.0160 | 1.08% | 3 |
| Binance Nov 22–25 | 0.9523 | 0.9846 | 3.28% | 4 |
| Binance Nov 29–Dec 2 | 0.9947 | 1.0048 | 1.00% | 3 |
| Binance Dec 4–7 | 1.0021 | 1.0202 | 1.77% | 3 |

Mean 0.9949, worst 0.9523, 4 of 7 windows above 1.0. For reference, over the
same windows: hold-everything scores exactly 1.0 (but is not prize-eligible
— it makes no trade); the house momentum baseline scores 0.6209 on
practice; the trend-with-exits variants I tested scored 0.97–0.99 on mean.
The final window is sealed and unknowable; these numbers are a robustness
check, not a prediction. No parameter was tuned to maximise the practice
score — the chosen variant was picked on mean and worst window across all
seven, and the differences among the top few candidates were within noise.

## Determinism

Two runs on the same input produce byte-identical decisions (verified on
the 864-line practice window). No wall clock, no randomness, no network, no
unordered iteration. EMAs use floats, but the same inputs in the same order
give the same floats on the same platform, and the grader runs the entry
twice in the same pinned image.
