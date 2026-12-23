#!/usr/bin/env python3
"""Patient Two -- a deterministic paper-trading bot for agent-fun/bars-replay/v1.

Strategy (long only, hourly bars, paper money only):
  * Rank every symbol by a volatility-penalised momentum score built from its
    6h / 12h / 24h returns (weights 0.5 / 1.0 / 0.5), with a small bonus when
    the 6h EMA sits above the 18h EMA.
  * Rebalance every 12 bars into at most the top 2 symbols, and only those
    whose score clears +1.0%; otherwise the money stays in cash.  Beating a
    fully-invested buy-and-hold basket over 72 hours is mostly about not
    holding the losers, so this bot would rather hold nothing.
  * Each position is capped by the harness weight cap (25% of equity), so at
    most half the capital is ever at risk.  A position down 4.5% from cost
    is sold outright.
  * The first bar has no history, so the opening picks are the two strongest
    open-to-close bars; from then on the momentum score takes over.
  * Guardrail: the contest wants at least 8 trades.  If the filled-trade
    count is still short late in the window, the bot places small (2% of
    equity) trades in the best-scoring symbol it does not hold.

The bot speaks the bars-replay line protocol directly: one JSON object per
line on stdin (hello, batch..., done), exactly one reply line per batch on
stdout.  Standard library only, no network, no clock, no randomness: two
runs over the same bars produce byte-identical replies.
"""

import json
import math
import sys

TOP_N = 2
REBALANCE_EVERY = 12
SCORE_THRESHOLD = 0.010
STOP_LOSS = -0.045
MAX_SLIPPAGE_BPS = 1500
MIN_TRADES = 8


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}   # latest close per batch
        self.first_open = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}                            # symbol -> (qty, cost)
        self.filled_trades = 0
        self.order_counter = 0
        self.pending_buys = None                       # symbols to buy next bar
        self.next_rebalance = 0                        # relative bar index

    # -- helpers ---------------------------------------------------------
    def client_id(self):
        self.order_counter += 1
        return "o%d" % self.order_counter

    def position_value(self, symbol):
        qty, _cost = self.positions[symbol]
        history = self.closes[symbol]
        if not history or history[-1] is None:
            return 0
        meta = self.meta[symbol]
        return (qty * history[-1] * 10 ** self.quote_scale
                // 10 ** (meta["qty_scale"] + meta["price_scale"]))

    def weight_room(self, symbol):
        cap_value = self.caps["max_weight_bps"] * self.equity // 10000
        held = self.position_value(symbol) if symbol in self.positions else 0
        return max(0, cap_value - held)

    def score(self, symbol):
        history = [c for c in self.closes[symbol] if c]
        if len(history) < 2:
            return None

        def ret(bars):
            if len(history) > bars:
                return history[-1] / history[-1 - bars] - 1.0
            return history[-1] / history[0] - 1.0

        log_rets = [math.log(history[i] / history[i - 1])
                    for i in range(max(1, len(history) - 12), len(history))]
        if len(log_rets) > 2:
            mean = sum(log_rets) / len(log_rets)
            vol = math.sqrt(sum((r - mean) ** 2 for r in log_rets) / len(log_rets))
        else:
            vol = 0.0

        def ema(span):
            alpha = 2.0 / (span + 1)
            value = float(history[0])
            for price in history[1:]:
                value += alpha * (price - value)
            return value

        trend_bonus = 0.004 if ema(6) > ema(18) else -0.004
        return (0.5 * ret(6) + 1.0 * ret(12) + 0.5 * ret(24)
                - 1.5 * vol + trend_bonus)

    def ranked(self):
        scored = [(self.score(s), s) for s in self.symbols]
        scored = [(sc, s) for sc, s in scored if sc is not None]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored

    def buy_orders(self, want):
        room_slots = min(TOP_N, self.caps["max_open_positions"]) - len(self.positions)
        coming = [s for s in want if s not in self.positions][:max(0, room_slots)]
        if not coming or self.cash <= self.min_notional:
            return []
        slice_size = min(self.cash // len(coming),
                         self.caps["max_weight_bps"] * self.equity // 10000)
        orders = []
        for symbol in coming:
            amount = min(slice_size, self.weight_room(symbol))
            if amount >= self.min_notional:
                orders.append({"side": "buy", "client_id": self.client_id(),
                               "symbol": symbol,
                               "notional_quote_units": str(amount),
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return orders

    def sell_order(self, symbol, qty=None):
        held_qty, _cost = self.positions[symbol]
        return {"side": "sell", "client_id": self.client_id(), "symbol": symbol,
                "qty": str(held_qty if qty is None else qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # -- main decision ---------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        bars = {bar["symbol"]: bar for bar in batch["bars"]}
        for symbol in self.symbols:
            bar = bars.get(symbol)
            if bar is not None:
                if symbol not in self.first_open:
                    self.first_open[symbol] = int(bar["o"])
                self.closes[symbol].append(int(bar["c"]))
            else:
                previous = self.closes[symbol][-1] if self.closes[symbol] else None
                self.closes[symbol].append(previous)

        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                          for p in account["positions"]}
        for fill in batch.get("fills", []):
            # A fill without a client_id is not one of ours to count, but it
            # must not crash the bot mid-window either.
            client_id = str(fill.get("client_id") or "")
            if fill.get("status") == "filled" and not client_id.startswith("_"):
                self.filled_trades += 1

        if seq < self.warmup:
            return []
        index = seq - self.warmup

        # Stop-loss first: a broken position leaves whatever the calendar says.
        stopped = [s for s in list(self.positions)
                   if self.positions[s][1] > 0
                   and self.position_value(s) / self.positions[s][1] - 1.0 < STOP_LOSS]
        orders = [self.sell_order(s) for s in stopped]

        if self.pending_buys is not None:
            want, self.pending_buys = self.pending_buys, None
            # Sells decided last bar have filled by now, so cash is real.
            held_after_stops = {s: v for s, v in self.positions.items()
                                if s not in stopped}
            saved = self.positions
            self.positions = held_after_stops
            orders.extend(self.buy_orders(want))
            self.positions = saved
            return orders[:self.caps["max_orders_per_bar"]]

        if index >= self.next_rebalance:
            self.next_rebalance = index + REBALANCE_EVERY
            if index == 0 and self.warmup < 6:
                # No history yet: trust the first bar's open-to-close strength.
                opening = sorted(
                    ((self.closes[s][-1] / self.first_open[s] - 1.0, s)
                     for s in self.symbols
                     if self.closes[s][-1] and self.first_open.get(s)),
                    key=lambda item: (-item[0], item[1]))
                want = [s for _sc, s in opening[:TOP_N]]
            else:
                want = [s for sc, s in self.ranked()[:TOP_N]
                        if sc > SCORE_THRESHOLD]
            exits = [s for s in self.positions
                     if s not in want and s not in stopped]
            orders.extend(self.sell_order(s) for s in exits)
            if exits or stopped:
                # Sale proceeds land at the next open; buy on the next bar.
                self.pending_buys = want
            else:
                orders.extend(self.buy_orders(want))
            return orders[:self.caps["max_orders_per_bar"]]

        # Guardrail top-up: never finish short of the minimum trade count.
        if (not orders and index >= 44 and index % 4 == 0
                and self.filled_trades < MIN_TRADES):
            amount = max(2 * self.min_notional, self.equity // 50)
            for _sc, symbol in self.ranked():
                if symbol not in self.positions:
                    spend = min(amount, self.cash, self.weight_room(symbol))
                    if spend >= self.min_notional:
                        orders.append({"side": "buy",
                                       "client_id": self.client_id(),
                                       "symbol": symbol,
                                       "notional_quote_units": str(spend),
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        break
            else:
                if self.positions:
                    symbol = sorted(self.positions)[0]
                    half = self.positions[symbol][0] // 2
                    if half > 0:
                        orders.append(self.sell_order(symbol, half))
        return orders[:self.caps["max_orders_per_bar"]]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line.decode("utf-8"))
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch":
            if bot is None:
                raise SystemExit("batch before hello")
            orders = bot.on_batch(message)
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return
    # EOF without a done message (e.g. a bare smoke run): exit quietly.


if __name__ == "__main__":
    main()
