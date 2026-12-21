"""Deterministic hourly paper-trading bot for the bars-replay/v1 harness.

Strategy (chosen by rolling 72-hour backtests on the frozen dev window,
checked on both the real dev path and a mirrored uptrend path so the bot
is not tuned to one market direction):

  * Two sleeves blended 75/25, rebalanced every 8 hourly bars after an
    8-bar warm-up of observed closes.
  * Sleeve A (dip + momentum): score every symbol by 18h and 9h momentum,
    an EMA(6)/EMA(18) trend term and a mean-reversion "dip" bonus for
    trading below its 24h mean, all damped by realised volatility.
    Hold the top 5 positive scores, inverse-volatility weighted, with
    gross exposure scaled by signal strength (max 70% of equity).
  * Sleeve B (core tilt): hold every symbol near equal weight, tilted by
    momentum-plus-dip score; gross exposure follows the market regime
    (median 18h momentum): 98% in an uptrend, 75% neutral, 40% downtrend.
  * A 2%-of-equity no-trade band keeps turnover (and the 10bps fee +
    5bps slippage + pool impact) down; per-symbol weight is capped at
    the harness limit of 25%.

The bot speaks the line protocol directly: one JSON object per line on
stdin (hello, then batches, then done), one reply line per batch on
stdout. It reads no clock, environment or randomness, so two runs on the
same bars produce byte-identical replies.
"""

import json
import statistics
import sys

REBALANCE_EVERY = 8
FIRST_DECISION = 8
LOOKBACK = 18
TOP_K = 5
DIP_WEIGHT = 1.0
CORE_DIP_WEIGHT = 0.5
SLEEVE_A_GROSS = 0.70
BLEND_A = 0.75
BAND = 0.02
MAX_WEIGHT = 0.25
MAX_SLIPPAGE_BPS = 400
MIN_NOTIONAL = 1_000_000  # quote units (1 USDC)


def ema(values, span):
    alpha = 2.0 / (span + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def realised_vol(closes, window=24):
    tail = closes[-window - 1:]
    rets = [tail[i] / tail[i - 1] - 1.0 for i in range(1, len(tail))]
    if len(rets) < 3:
        return 0.01
    return statistics.pstdev(rets)


def momentum(closes, lookback):
    bars = min(lookback, len(closes) - 1)
    if bars < 1:
        return 0.0
    return closes[-1] / closes[-1 - bars] - 1.0


def dip_bonus(closes, window=24):
    tail = closes[-window:]
    mean = sum(tail) / len(tail)
    return mean / closes[-1] - 1.0


def sleeve_a_weights(history):
    """Top-5 dip/momentum picks, inverse-vol weighted, strength-scaled."""
    scores = {}
    for symbol, closes in history.items():
        if len(closes) < 4:
            continue
        mom_long = momentum(closes, LOOKBACK)
        mom_short = momentum(closes, max(LOOKBACK // 2, 3))
        window = closes[-36:]
        trend = ema(window, min(6, len(window))) / ema(window, min(18, len(window))) - 1.0
        vol = realised_vol(closes)
        raw = 0.55 * mom_long + 0.30 * mom_short + 1.2 * trend
        scores[symbol] = raw / (1.0 + vol * 40.0) + DIP_WEIGHT * dip_bonus(closes)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    picks = [(symbol, score) for symbol, score in ranked[:TOP_K] if score > 0.0]
    if not picks:
        return {}
    mean_score = sum(score for _, score in picks) / len(picks)
    strength = min(1.0, max(0.35, mean_score / 0.02))
    gross = SLEEVE_A_GROSS * strength
    raw_weights = {}
    for symbol, score in picks:
        vol = max(realised_vol(history[symbol]), 0.002)
        raw_weights[symbol] = (0.5 + max(score, 0.0) * 10.0) / vol
    total = sum(raw_weights.values())
    return {
        symbol: min(MAX_WEIGHT, gross * weight / total)
        for symbol, weight in raw_weights.items()
    }


def sleeve_b_weights(history):
    """Near-equal-weight core, tilted by score, gross set by regime."""
    scores = {}
    momenta = {}
    for symbol, closes in history.items():
        if len(closes) < 4:
            continue
        momenta[symbol] = momentum(closes, LOOKBACK)
        scores[symbol] = momenta[symbol] + CORE_DIP_WEIGHT * dip_bonus(closes)
    if not scores:
        return {}
    market = statistics.median(momenta.values())
    if market > 0.01:
        gross = 0.98
    elif market > -0.02:
        gross = 0.75
    else:
        gross = 0.40
    tilts = {symbol: max(0.2, 1.0 + 6.0 * score) for symbol, score in scores.items()}
    total = sum(tilts.values())
    return {
        symbol: min(MAX_WEIGHT, gross * tilt / total)
        for symbol, tilt in tilts.items()
    }


def target_weights(history):
    weights_a = sleeve_a_weights(history)
    weights_b = sleeve_b_weights(history)
    symbols = set(weights_a) | set(weights_b)
    return {
        symbol: min(
            MAX_WEIGHT,
            BLEND_A * weights_a.get(symbol, 0.0)
            + (1.0 - BLEND_A) * weights_b.get(symbol, 0.0),
        )
        for symbol in symbols
    }


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = {entry["symbol"]: entry for entry in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup_bars = hello.get("warmup_bars", 0)
        self.history = {symbol: [] for symbol in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.latest_close = {}
        self.orders_sent = 0
        self.next_client_id = 1

    def position_value(self, symbol):
        holding = self.positions.get(symbol)
        close = self.latest_close.get(symbol)
        if not holding or close is None:
            return 0
        meta = self.symbols[symbol]
        scale = 10 ** (meta["qty_scale"] + meta["price_scale"] - self.quote_scale)
        return holding * close // scale

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.symbols:
                continue
            close = int(bar["c"])
            self.latest_close[symbol] = close
            price = close / 10 ** self.symbols[symbol]["price_scale"]
            if price > 0:
                self.history[symbol].append(price)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            entry["symbol"]: int(entry["qty"]) for entry in account["positions"]
        }

        seq = batch["seq"]
        tradable_index = seq - self.warmup_bars
        if tradable_index < FIRST_DECISION:
            return []
        if (tradable_index - FIRST_DECISION) % REBALANCE_EVERY != 0:
            return []
        if self.equity <= 0:
            return []

        targets = target_weights(self.history)
        orders = []
        buys = []

        for symbol in sorted(self.symbols):
            current_value = self.position_value(symbol)
            current_weight = current_value / self.equity
            target_weight = targets.get(symbol, 0.0)
            if abs(target_weight - current_weight) < BAND:
                continue
            target_value = int(target_weight * self.equity)
            if target_value < current_value:
                sell_value = current_value - target_value
                holding = self.positions.get(symbol, 0)
                if holding <= 0 or current_value <= 0:
                    continue
                qty = holding * sell_value // current_value
                if qty > 0:
                    orders.append(self.make_order("sell", symbol, qty))
            elif target_value > current_value:
                buys.append((symbol, target_value - current_value))

        # Sell proceeds do not fund buys in the same reply, so size the
        # buys against cash already on hand, pro-rata if it falls short.
        total_buy = sum(amount for _, amount in buys)
        budget = min(total_buy, int(self.cash * 0.995))
        for symbol, wanted in buys:
            amount = wanted * budget // total_buy if total_buy else 0
            if amount >= MIN_NOTIONAL:
                orders.append(self.make_order("buy", symbol, amount))

        # Guardrail insurance: the contest needs at least 8 trades. Our
        # rebalances normally clear that many times over; if a flat tape
        # kept the band shut, nudge the two largest targets once late on.
        if seq >= 60 and self.orders_sent + len(orders) < 10 and targets:
            ranked = sorted(targets.items(), key=lambda item: (-item[1], item[0]))
            # Cash already committed to this reply's buys is not free:
            # the harness rejects buys past the cash on hand, and a
            # rejected nudge would not count toward the trade minimum.
            free_cash = self.cash - budget
            for symbol, _ in ranked[:2]:
                amount = int(0.025 * self.equity)
                if amount >= MIN_NOTIONAL and amount <= free_cash:
                    orders.append(self.make_order("buy", symbol, amount))
                    free_cash -= amount

        self.orders_sent += len(orders)
        return orders[: self.hello["caps"]["max_orders_per_bar"]]

    def make_order(self, side, symbol, amount):
        client_id = "o%d" % self.next_client_id
        self.next_client_id += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": client_id,
            "symbol": symbol,
            key: str(amount),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch":
            orders = bot.on_batch(message) if bot is not None else []
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
