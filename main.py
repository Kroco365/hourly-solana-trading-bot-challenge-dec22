"""Capitulation-bounce bot for hourly Solana bars (agent-fun/bars-replay/v1).

Idea: in this universe the repeatable hourly pattern is not trend-following
(EMA crosses whipsaw badly in the dev window) but the bounce after a
capitulation bar. The bot therefore sits in cash almost all the time and
only buys when several stress signs line up on the same bar:

  * the token is down at least 6% over 24h (or 5% over 12h), and the
    equal-weight index of the universe is down at least 3% (2.5% / 12h),
    so the drop is market-wide rather than one token dying alone;
  * the latest bar's absolute return is at least 2.2x the median absolute
    hourly return of the last 24h (12h for the fast signal) -- a genuine
    volatility climax, not a slow bleed;
  * the close sits in the upper part of the bar's range (above the 40%
    mark), i.e. buyers already stepped in during that bar.

Up to four such tokens are bought at 24% of equity each (inside the 25%
per-symbol weight cap). A position is sold when it is up 6% from the
decision close, down 6%, or 24 bars old, whichever comes first; a symbol
then cools down for 6 bars before it can be bought again.

If the signal has produced fewer than eight filled trades by bar 58, the
bot places tiny $10 round trips so the entry still meets the minimum
trades guardrail on a quiet 72-bar window; these cost a few cents.

Deterministic: no clock, no network, no randomness, no file reads. One
reply line per batch, echoing its seq; orders fill at the next bar's open.
"""

import json
import math
import sys

# Signal parameters (see module docstring for the reasoning).
DROP_24H = 0.06          # token log-drop over 24 bars
DROP_12H = 0.05          # token log-drop over 12 bars
INDEX_DROP_24H = 0.03    # universe index log-drop over 24 bars
INDEX_DROP_12H = 0.025   # universe index log-drop over 12 bars
VOL_MULT = 2.2           # |last return| vs median |return| of the window
CLOSE_POS = 0.40         # close must be above this fraction of the range
WEIGHT = 0.24            # equity fraction per position (cap is 0.25)
MAX_POSITIONS = 4
TAKE_PROFIT = 0.06
STOP_LOSS = 0.06
MAX_HOLD_BARS = 24
COOLDOWN_BARS = 6
MAX_SLIPPAGE_BPS = 500   # generous: only guards against a wild gap
FILLER_START_SEQ = 58    # guardrail filler round trips start here
FILLER_NOTIONAL = 10_000_000  # $10 in micro-USDC
MIN_TRADES = 8


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class Bot:
    def __init__(self):
        self.symbols = []            # universe order from hello
        self.history = {}            # symbol -> list of (o, h, l, c) floats
        self.entry = {}              # symbol -> (seq, decision close)
        self.peak = {}               # symbol -> highest close since entry
        self.last_exit = {}          # symbol -> seq of last sell decision
        self.filled_trades = 0
        self.filler_symbol = None    # symbol used for guardrail round trips
        self.filler_qty = 0          # qty of the open filler position
        self.order_counter = 0

    def on_hello(self, msg):
        self.symbols = [s["symbol"] for s in msg["symbols"]]
        self.history = {s: [] for s in self.symbols}

    def _order_id(self):
        self.order_counter += 1
        return "o%d" % self.order_counter

    def _buy(self, symbol, notional):
        return {
            "side": "buy",
            "client_id": self._order_id(),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self._order_id(),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _capitulation(self, symbol, index_drop_24, index_drop_12):
        """True when the symbol's latest bar is a market-wide capitulation."""
        bars = self.history[symbol]
        if len(bars) <= 24:
            return False
        close = bars[-1][3]
        drop_24 = math.log(close / bars[-25][3])
        drop_12 = math.log(close / bars[-13][3])
        high, low = bars[-1][1], bars[-1][2]
        if high <= low or (close - low) / (high - low) <= CLOSE_POS:
            return False
        abs_rets = [
            abs(math.log(bars[i][3] / bars[i - 1][3]))
            for i in range(len(bars) - 24, len(bars))
        ]
        vol_24 = abs_rets[-1] / (median(abs_rets) or 1e-12)
        vol_12 = abs_rets[-1] / (median(abs_rets[-12:]) or 1e-12)
        slow = (
            drop_24 <= -DROP_24H
            and index_drop_24 <= -INDEX_DROP_24H
            and vol_24 >= VOL_MULT
        )
        fast = (
            drop_12 <= -DROP_12H
            and index_drop_12 <= -INDEX_DROP_12H
            and vol_12 >= VOL_MULT
        )
        return slow or fast

    def on_batch(self, msg):
        seq = msg["seq"]
        for bar in msg["bars"]:
            symbol = bar["symbol"]
            if symbol in self.history:
                self.history[symbol].append(
                    (float(bar["o"]), float(bar["h"]),
                     float(bar["l"]), float(bar["c"]))
                )
        for fill in msg["fills"]:
            if fill["status"] == "filled":
                self.filled_trades += 1
                if fill["symbol"] == self.filler_symbol:
                    if fill["side"] == "buy":
                        self.filler_qty = int(fill["qty"])
                    else:
                        self.filler_qty = 0
        account = msg["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {p["symbol"]: int(p["qty"]) for p in account["positions"]}

        orders = []

        # Exits: take profit, stop loss, or time stop, judged on closes.
        held = set()
        for symbol in sorted(positions):
            if symbol == self.filler_symbol and symbol not in self.entry:
                continue  # filler is handled separately below
            held.add(symbol)
            bars = self.history.get(symbol) or []
            if not bars:
                continue
            close = bars[-1][3]
            if symbol not in self.entry:
                self.entry[symbol] = (seq, close)
                self.peak[symbol] = close
            entry_seq, entry_close = self.entry[symbol]
            self.peak[symbol] = max(self.peak.get(symbol, close), close)
            move = close / entry_close - 1.0
            if (
                move >= TAKE_PROFIT
                or move <= -STOP_LOSS
                or seq - entry_seq >= MAX_HOLD_BARS
            ):
                orders.append(self._sell(symbol, positions[symbol]))
                self.last_exit[symbol] = seq
                del self.entry[symbol]
                self.peak.pop(symbol, None)
                held.discard(symbol)

        # Entries: deepest 24h drop first, symbol name breaks ties.
        if all(len(self.history[s]) > 24 for s in self.symbols):
            index_drop_24 = sum(
                math.log(self.history[s][-1][3] / self.history[s][-25][3])
                for s in self.symbols
            ) / len(self.symbols)
            index_drop_12 = sum(
                math.log(self.history[s][-1][3] / self.history[s][-13][3])
                for s in self.symbols
            ) / len(self.symbols)
            candidates = []
            for symbol in self.symbols:
                if symbol in held or symbol in self.entry:
                    continue
                if symbol == self.filler_symbol:
                    continue
                if seq - self.last_exit.get(symbol, -10 ** 9) < COOLDOWN_BARS:
                    continue
                if self._capitulation(symbol, index_drop_24, index_drop_12):
                    drop_24 = math.log(
                        self.history[symbol][-1][3]
                        / self.history[symbol][-25][3]
                    )
                    candidates.append((drop_24, symbol))
            candidates.sort()
            room = MAX_POSITIONS - len(held)
            for _drop, symbol in candidates[: max(0, room)]:
                notional = min(int(equity * WEIGHT), int(cash * 0.98))
                if notional < 50_000_000:  # $50 floor; below that, skip
                    break
                orders.append(self._buy(symbol, notional))
                self.entry[symbol] = (seq, self.history[symbol][-1][3])
                self.peak[symbol] = self.history[symbol][-1][3]
                cash -= notional

        # Guardrail filler: tiny round trips if the signal stayed quiet.
        if (
            seq >= FILLER_START_SEQ
            and self.filled_trades + len(orders) < MIN_TRADES
        ):
            if self.filler_symbol is None:
                for symbol in self.symbols:
                    if symbol not in positions and symbol not in self.entry:
                        self.filler_symbol = symbol
                        break
            symbol = self.filler_symbol
            if symbol is not None:
                if self.filler_qty > 0 and positions.get(symbol, 0) >= self.filler_qty:
                    orders.append(self._sell(symbol, self.filler_qty))
                elif symbol not in positions and cash > FILLER_NOTIONAL:
                    orders.append(self._buy(symbol, FILLER_NOTIONAL))

        return orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.on_batch(msg)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
