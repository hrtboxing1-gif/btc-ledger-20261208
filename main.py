# BTC Ledger bot (btc-ledger/v1): conservative trend-following on ETH, SOL, RAY vs BTC.
#
# One decision per candle line, stdlib only, fully deterministic (no time, no
# randomness, no network, no floats in any money math; floats only for EMAs).
#
# Idea (see STRATEGY.md for the full note): the score is final BTC times
# (1 - worst drawdown), so a trade must earn more than it can give back, and
# in a 72-hour window most exits only lock in noise losses and fees. The bot
# therefore trades rarely, only with a clear trend, and then rides it out:
#   - per asset, EMA(12) vs EMA(48) of the BTC-quoted close, plus a 0.3%
#     trend-strength filter, plus a 48-candle warm-up;
#   - buy 20% of total holdings on a confirmed uptrend, at most one position
#     per asset (max three positions, 60% of holdings at most);
#   - the only exit is a hard stop: the close 4% under the entry price.
#     No exit on a trend flip, no trailing stop, no portfolio guard: in
#     backtests across seven 3-day windows those exits cost more than they
#     saved (whipsaw losses, fees, and missing the rebound). The 4% stop
#     bounds the damage any one position can do to about 0.8% of holdings.
#   - after a stop-sell, that asset rests 2 hours before it may be bought
#     again, so a falling asset is not re-bought at once.
#
# The bot mirrors the grader's ledger exactly (integer pBTC math, same
# fee/fill rules) so it always knows its BTC balance, its positions and its
# total holdings E, which is what sizes buys. A buy the mirror says the
# engine would reject is never sent; a pending order is confirmed filled
# only when the asset's next line closes exactly one step later, at that
# candle's open.
#
# Protocol (agent-fun/btc-ledger/v1), one JSON object per line each way:
#   In:  {"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...",
#         "close":"...","volume":"0"}  prices integer pBTC strings.
#   Out: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}
#        (N whole, 20..100). Anything else counts as a hold.
# Read lines until EOF, then exit. The grader runs `python3 -P -s /bot/main.py`.

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_NUM = 9970
FEE_DEN = 10000
HOLD = {"action": "hold"}

# Strategy parameters (fixed, chosen for robustness across windows, not
# fitted to any single window; see STRATEGY.md).
FAST_SPAN = 12          # fast EMA, in 15-minute candles (3h)
SLOW_SPAN = 48          # slow EMA, in 15-minute candles (12h)
WARMUP = 48             # candles before an asset may be bought
STRENGTH = 0.003        # (fast-slow)/slow must exceed this to buy
BUY_PCT = 20            # percent of total holdings per buy
SELL_PCT = 100          # sell the whole position
STOP_PCT = 0.04         # hard stop: close 4% under the entry price
REENTRY_COOLDOWN = 8    # steps (2h) before an asset may be bought after a sell
RETRY_GAP = 4           # steps between buy attempts on the same asset


def after_fee(x):
    return x * FEE_NUM // FEE_DEN


def value(qty, price):
    return qty * price // PBTC


class AssetState:
    __slots__ = ("closes", "fast", "slow", "held", "pending", "entry",
                 "last_sell_step", "last_buy_try_step", "latest")

    def __init__(self):
        self.closes = 0
        self.fast = None
        self.slow = None
        self.held = False
        self.pending = None       # None or ("buy", spend, t) / ("sell", qty, t)
        self.entry = None         # fill price (open) of the current position
        self.last_sell_step = -10 ** 9
        self.last_buy_try_step = -10 ** 9
        self.latest = None        # latest close seen

    def update_ema(self, close):
        if self.fast is None:
            self.fast = float(close)
            self.slow = float(close)
        else:
            a_f = 2.0 / (FAST_SPAN + 1)
            a_s = 2.0 / (SLOW_SPAN + 1)
            self.fast += a_f * (close - self.fast)
            self.slow += a_s * (close - self.slow)
        self.closes += 1
        self.latest = close


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.qty = {}             # asset -> qty in 1e-12 units
        self.assets = {}          # asset -> AssetState
        self.t0 = None
        self.step = 0
        self.line_t = 0

    def state(self, asset):
        st = self.assets.get(asset)
        if st is None:
            st = AssetState()
            self.assets[asset] = st
            self.qty[asset] = 0
        return st

    def equity(self):
        e = self.btc
        for asset, q in self.qty.items():
            if q > 0:
                latest = self.assets[asset].latest
                if latest is not None:
                    e += value(q, latest)
        return e

    def settle_pending(self, asset, st, t, open_):
        """A pending order filled at this candle's open iff this line closes
        exactly one step after the line it was decided on."""
        p = st.pending
        if p is None:
            return
        if t != p[2] + STEP_MS:
            # No candle at the next step (or a gap): the order was rejected.
            st.pending = None
            return
        if p[0] == "buy":
            spend = p[1]
            q = after_fee(spend) * PBTC // open_
            if q > 0:
                self.btc -= spend
                self.qty[asset] += q
                st.held = True
                st.entry = open_
            # q == 0: rejected at the fill, takes no BTC.
        else:
            q = p[1]
            gross = value(q, open_)
            self.btc += after_fee(gross)
            self.qty[asset] -= q
            st.held = False
            st.entry = None
        st.pending = None

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if not isinstance(asset, str):
            return HOLD
        if type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if self.t0 is None:
            self.t0 = t
        self.step = (t - self.t0) // STEP_MS
        self.line_t = t
        st = self.state(asset)

        # Settle any pending order for this asset at this candle's open.
        self.settle_pending(asset, st, t, o)
        st.update_ema(k)

        if st.held:
            # The only exit: the hard stop under the entry price.
            if st.entry is not None and k < st.entry * (1.0 - STOP_PCT):
                return self._sell(asset, st, k)
            return HOLD

        # Not holding: maybe buy.
        if st.pending is not None:
            return HOLD
        if self.step < WARMUP or st.closes < WARMUP:
            return HOLD
        if self.step - st.last_sell_step < REENTRY_COOLDOWN:
            return HOLD
        if self.step - st.last_buy_try_step < RETRY_GAP:
            return HOLD
        if st.fast is None or st.slow is None or st.slow <= 0:
            return HOLD
        if not (st.fast > st.slow and k > st.slow):
            return HOLD
        if (st.fast - st.slow) / st.slow < STRENGTH:
            return HOLD
        return self._buy(asset, st)

    def _buy(self, asset, st):
        e = self.equity()
        want = e * BUY_PCT // 100
        waiting = 0
        for s in self.assets.values():
            if s.pending is not None and s.pending[0] == "buy":
                waiting += s.pending[1]
        st.last_buy_try_step = self.step
        if want > self.btc - waiting:
            return HOLD
        st.pending = ("buy", want, self.line_t)
        return {"action": "buy", "pct": BUY_PCT}

    def _sell(self, asset, st, close):
        q = self.qty.get(asset, 0)
        selling = 0
        if st.pending is not None and st.pending[0] == "sell":
            selling = st.pending[1]
        left = q - selling
        if left <= 0:
            return HOLD
        e = self.equity()
        want = e * SELL_PCT // 100
        sell_q = want * PBTC // close
        if sell_q == 0:
            return HOLD
        if sell_q >= left:
            sell_q = left
        st.pending = ("sell", sell_q, self.line_t)
        st.last_sell_step = self.step
        return {"action": "sell", "pct": SELL_PCT}


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
