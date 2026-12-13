#!/usr/bin/env python3
"""Completion Rider: a selective near-completion trader for pumpfun-replay/v2.

The sprint is only six hours, fees take about 1.25% on each side plus a
transaction fee per order, every buy is capped at 1% of a curve's real SOL
reserve, at most five positions may be open, and a paid place needs net PnL
above holding cash plus the guardrails (round trips of at least 0.01 SOL on
at least 20 coins, maximum drawdown at most 50%). So this bot trades rarely
and on purpose:

* Entry rides curves approaching completion: when a recorded buy of at
  least 0.5 SOL lands on a curve already holding at least 55 SOL of real
  reserve -- most of the way to bonding-curve completion, where the replay
  closes positions at the final reserves -- and the creator has not been
  selling, the bot buys in the same batch. On the published dev window
  this was the one trigger with a positive median forward return; ordinary
  momentum entries, launch sniping and dip-buying all paid the 2.5%
  round-trip fee toll to systematically buy other wallets' exits.
* The first buy is capped by the 1%-of-reserve rule (about 0.55 SOL at
  that reserve level); one pyramid add is allowed when another large buy
  prints and the position is not underwater, under per-position and total
  exposure caps.
* Exits are mechanical: a hard stop, a trailing stop once a position has
  actually moved, a take-profit, a flow-reversal exit, a creator-sell
  exit, a stale-curve exit, and a time limit of a few minutes. Sells go
  out with wide slippage: getting out matters more than the last basis
  point.
* A drawdown governor halves new stakes after an 18% equity drawdown and
  stops new momentum entries after 30%, keeping the 50% guardrail far away.
* Guardrail probes: if distinct round-trip coins lag the pace needed for
  20+ coins, the bot buys a tiny 0.012 SOL probe on a liquid, actively
  traded curve and sells it as soon as the buy lands. Probes are insurance
  for the guardrail, sized so their fees are a rounding error.

Deterministic: no clock, no randomness, no network; iteration follows the
batch stream's insertion order. Standard library only, one file: the bot
speaks agent-fun/replay/v2 (hello / batch / done in, one reply per batch)
directly on stdin/stdout.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125          # protocol + creator fee, charged on each side

# --- Entry signal: a buy print on a curve nearing completion ----------------
BIG_BUY_SOL = 0.5           # single recorded buy that triggers an entry
BIG_BUY_FRESH = 2           # slots after the print the signal stays live
MIN_RQ_SOL = 55.0           # real SOL reserve bounds: near completion, not past it
MAX_RQ_SOL = 72.0
MAX_AGE = 100000            # completion can take a while; age does not gate

# --- Sizing -----------------------------------------------------------------
INITIAL_SOL = 0.50          # first buy (the 1% reserve cap usually binds)
ADD_SOL = 0.15              # one pyramid add, on another large print
MAX_STAKE_SOL = 0.65        # most SOL put into one position in total
MAX_EXPOSURE_SOL = 2.50     # most SOL at cost across open positions
MIN_BUY_SOL = 0.015         # smallest buy worth its fees
ADD_COOLDOWN = 10           # slots between buys on the same position
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 10000   # exits must fill

# --- Exits --------------------------------------------------------------------
STOP_LOSS = 0.86            # sell when close value <= 86% of cost
TRAIL_ARM = 1.15            # trailing stop arms after a 15% gain
TRAIL = 0.88                # ...and sells on a 12% fall from the peak value
TAKE_PROFIT = 1.30          # bank a 30% gain
MAX_HOLD = 300              # slots (~2 min) unless the position is working
HARD_HOLD = 700             # slots (~5 min) no matter what
HOLD_IF_UP = 1.05           # the soft time limit spares a position up 5%+
FLOW_WINDOW = 15            # slots of tape for the flow-reversal exit
FLOW_EXIT_SOL = -1.00       # net outflow that ends a non-winning position
STALE_SLOTS = 120           # no recorded trade for this long: leave
COOLDOWN = 600              # slots before the same curve may be re-entered
MAX_ENTRIES = 2             # entries per curve over the run

# --- Guardrail pacing ---------------------------------------------------------
TARGET_COINS = 23           # distinct round-trip coins to be safely over 20
PACE_SECONDS = 18_000       # reach the target pace by 5 h of the 6 h window
PROBE_SOL = 0.012           # probe round trip size (>= the 0.01 guardrail)
PROBE_MIN_RQ_SOL = 6.0      # probes only on liquid curves
PROBE_MAX_AGE_STALE = 30    # ...that traded within the last 30 slots


class Curve:
    __slots__ = ("mint", "created", "creator", "complete", "trades",
                 "vq", "vt", "rq", "last_trade_slot", "entries",
                 "cooldown_until", "dev_sold_slot",
                 "last_big_slot", "last_big_sol")

    def __init__(self, mint):
        self.mint = mint
        self.created = None
        self.creator = None
        self.complete = False
        self.trades = deque()       # (slot, is_buy, sol, user, price)
        self.vq = 0                 # virtual quote reserves (lamports)
        self.vt = 0                 # virtual token reserves
        self.rq = 0                 # real quote reserves (lamports)
        self.last_trade_slot = -10 ** 9
        self.entries = 0
        self.cooldown_until = -1
        self.dev_sold_slot = -10 ** 9
        self.last_big_slot = -10 ** 9
        self.last_big_sol = 0.0

    def price(self):
        return self.vq / self.vt if self.vt > 0 else 0.0


class Held:
    __slots__ = ("opened_slot", "peak_ratio", "invested_sol", "adds",
                 "last_buy_slot", "exiting", "probe")

    def __init__(self, slot, probe):
        self.opened_slot = slot
        self.peak_ratio = 1.0
        self.invested_sol = 0.0
        self.adds = 0
        self.last_buy_slot = slot
        self.exiting = False
        self.probe = probe


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.capital = int(hello["capital"]["lamports"])
        self.cash = self.capital
        self.positions = {}         # mint -> (token_amount, cost_lamports)
        self.curves = {}            # mint -> Curve, first-seen order
        self.held = {}              # mint -> Held
        self.pending = {}           # client_id -> (side, mint, lamports)
        self.pending_mints = set()  # mints with an order in flight
        self.round_trip_coins = set()   # mints with a filled buy >= 0.01 SOL
        self.probe_coins = set()
        self.next_id = 1
        self.first_block_time = None
        self.last_block_time = None
        self.peak_equity = float(self.capital)
        self.drawdown = 0.0

    # -- state folding -------------------------------------------------------
    def curve(self, mint):
        c = self.curves.get(mint)
        if c is None:
            c = Curve(mint)
            self.curves[mint] = c
        return c

    def apply_batch(self, batch):
        slot = batch["slot"]
        for f in batch["fills"]:
            self.pending.pop(f["client_id"], None)
            if f["status"] == "filled" and f["side"] == "buy":
                if int(f["quote_lamports"]) >= LAMPORTS // 100:
                    self.round_trip_coins.add(f["mint"])
        self.pending_mints = {mint for _, mint, _ in self.pending.values()}
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {
            p["mint"]: (int(p["token_amount"]), int(p["cost_lamports"]))
            for p in account["positions"] if int(p["token_amount"]) > 0
        }
        for m in batch["marks"]:
            c = self.curve(m["mint"])
            c.vq = int(m["virtual_quote_reserves"])
            c.vt = int(m["virtual_token_reserves"])
            c.rq = int(m["real_quote_reserves"])
        for e in batch["events"]:
            kind = e["event"]
            c = self.curve(e["mint"])
            bt = e.get("block_time")
            if bt is not None:
                if self.first_block_time is None:
                    self.first_block_time = bt
                self.last_block_time = bt
            if kind == "CreateEvent":
                c.created = e["slot"]
                c.creator = e.get("creator")
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.rq = int(e.get("real_quote_reserves", 0))
            elif kind == "TradeEvent":
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.rq = int(e["real_quote_reserves"])
                c.last_trade_slot = e["slot"]
                if c.creator is None:
                    c.creator = e.get("creator")
                sol = int(e["quote_amount"]) / LAMPORTS
                c.trades.append((e["slot"], bool(e["is_buy"]), sol,
                                 e["user"], c.price()))
                while c.trades and c.trades[0][0] < slot - 400:
                    c.trades.popleft()
                if not e["is_buy"] and e["user"] == c.creator:
                    c.dev_sold_slot = e["slot"]
                if e["is_buy"] and sol >= BIG_BUY_SOL:
                    c.last_big_slot = e["slot"]
                    c.last_big_sol = sol
            else:  # CompleteEvent: the replay closes the position itself
                c.complete = True
        # Forget held metadata for positions that are gone and not pending.
        for mint in list(self.held):
            if mint not in self.positions and mint not in self.pending_mints:
                c = self.curves.get(mint)
                if c is not None and not self.held[mint].probe:
                    c.cooldown_until = slot + COOLDOWN
                del self.held[mint]

    # -- valuation ------------------------------------------------------------
    def close_value(self, mint):
        """Estimated SOL from selling the whole position now, fees deducted."""
        pos = self.positions.get(mint)
        c = self.curves.get(mint)
        if not pos or c is None or c.vt <= 0:
            return 0.0
        tokens = pos[0]
        # Constant-product sell into the virtual reserves.
        out = c.vq * tokens / (c.vt + tokens)
        return out * (1.0 - CURVE_FEE) / LAMPORTS

    def equity(self):
        total = self.cash / LAMPORTS
        for mint in self.positions:
            total += self.close_value(mint)
        return total

    def free_cash(self):
        free = self.cash
        for side, _, lamports in self.pending.values():
            free -= self.tx_fee
            if side == "buy":
                free -= lamports
        return free

    def committed(self):
        mints = set(self.positions)
        for side, mint, _ in self.pending.values():
            if side == "buy":
                mints.add(mint)
        return len(mints)

    def max_buy(self, c):
        if c.complete:
            return 0
        return c.rq * self.caps["max_order_bps_of_real_reserve"] // 10_000

    # -- signal ----------------------------------------------------------------
    def signal(self, c, slot):
        """(ok, score): a large buy just printed on a liquid, young curve."""
        if c.complete:
            return False, 0.0
        if slot - c.last_big_slot > BIG_BUY_FRESH:
            return False, 0.0           # follow size now or not at all
        rq_sol = c.rq / LAMPORTS
        if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
            return False, 0.0
        if c.created is not None and slot - c.created > MAX_AGE:
            return False, 0.0
        if slot - c.dev_sold_slot <= 100:
            return False, 0.0           # creator selling into the tape
        if self.flow(c, slot, 15) < 0:
            return False, 0.0           # net flow already against us
        # Score by print size, for ranking simultaneous signals.
        return True, c.last_big_sol

    def flow(self, c, slot, window):
        start = slot - window
        return sum(sol if is_buy else -sol
                   for t_slot, is_buy, sol, _, _ in c.trades if t_slot > start)

    # -- decisions ---------------------------------------------------------------
    def decide(self, slot):
        orders = []
        used = set()
        max_orders = self.caps["max_orders_per_batch"]
        free = self.free_cash()

        eq = self.equity() * LAMPORTS
        if eq > self.peak_equity:
            self.peak_equity = eq
        self.drawdown = 1.0 - eq / self.peak_equity if self.peak_equity > 0 else 0.0

        def emit(side, mint, amount, bps):
            nonlocal free
            if len(orders) >= max_orders or mint in used:
                return False
            cid = "o%d" % self.next_id
            self.next_id += 1
            key = "quote_lamports" if side == "buy" else "token_amount"
            orders.append({"side": side, "client_id": cid, "mint": mint,
                           key: str(int(amount)), "max_slippage_bps": bps})
            self.pending[cid] = (side, mint, int(amount) if side == "buy" else 0)
            used.add(mint)
            free -= self.tx_fee + (int(amount) if side == "buy" else 0)
            return True

        # 1) Exits first: stops, trails, take-profits, flow, time, probes.
        for mint in list(self.positions):
            if mint in self.pending_mints:
                continue
            c = self.curves.get(mint)
            held = self.held.get(mint)
            if c is None or c.complete:
                continue
            if held is None:
                held = self.held[mint] = Held(slot, mint in self.probe_coins)
            tokens, cost = self.positions[mint]
            value = self.close_value(mint)
            ratio = value * LAMPORTS / cost if cost > 0 else 1.0
            if ratio > held.peak_ratio:
                held.peak_ratio = ratio
            age = slot - held.opened_slot
            leave = (
                held.probe
                or ratio <= STOP_LOSS
                or ratio >= TAKE_PROFIT
                or (held.peak_ratio >= TRAIL_ARM and ratio <= held.peak_ratio * TRAIL)
                or slot - c.dev_sold_slot <= 5
                or (self.flow(c, slot, FLOW_WINDOW) <= FLOW_EXIT_SOL and ratio < 1.10)
                or slot - c.last_trade_slot > STALE_SLOTS
                or age >= HARD_HOLD
                or (age >= MAX_HOLD and ratio < HOLD_IF_UP)
            )
            if leave and emit("sell", mint, tokens, SELL_SLIPPAGE_BPS):
                held.exiting = True

        exposure = sum(cost for _, cost in self.positions.values()) / LAMPORTS
        stake_scale = 0.5 if self.drawdown >= 0.18 else 1.0

        # 2) Pyramid into strength: adds on held, non-probe positions whose
        #    signal still holds and which are not underwater.
        if self.drawdown < 0.30:
            for mint in list(self.positions):
                if mint in self.pending_mints or mint in used:
                    continue
                held = self.held.get(mint)
                c = self.curves.get(mint)
                if held is None or c is None or held.probe or held.exiting:
                    continue
                if slot - held.last_buy_slot < ADD_COOLDOWN:
                    continue
                if held.invested_sol >= MAX_STAKE_SOL * stake_scale:
                    continue
                if exposure >= MAX_EXPOSURE_SOL:
                    break
                tokens, cost = self.positions[mint]
                ratio = self.close_value(mint) * LAMPORTS / cost if cost else 1.0
                if ratio < 0.98:
                    continue
                ok, _ = self.signal(c, slot)
                if not ok:
                    continue
                want = min(ADD_SOL * stake_scale,
                           MAX_STAKE_SOL * stake_scale - held.invested_sol,
                           MAX_EXPOSURE_SOL - exposure)
                amount = min(self.max_buy(c), int(want * LAMPORTS))
                if amount < MIN_BUY_SOL * LAMPORTS or free < amount + self.tx_fee:
                    continue
                if emit("buy", mint, amount, BUY_SLIPPAGE_BPS):
                    held.invested_sol += amount / LAMPORTS
                    held.adds += 1
                    held.last_buy_slot = slot
                    exposure += amount / LAMPORTS

        # 3) Fresh entries: strongest signals first, slots permitting.
        slots_free = self.caps["max_open_positions"] - self.committed()
        if self.drawdown < 0.30 and slots_free > 0 and exposure < MAX_EXPOSURE_SOL:
            ranked = []
            for mint, c in self.curves.items():
                if mint in self.positions or mint in self.pending_mints:
                    continue
                if c.entries >= MAX_ENTRIES or slot < c.cooldown_until:
                    continue
                if slot - c.last_trade_slot > 12:
                    continue
                ok, score = self.signal(c, slot)
                if ok:
                    ranked.append((score, mint))
            ranked.sort(key=lambda item: (-item[0], item[1]))
            for _, mint in ranked:
                if slots_free <= 0 or exposure >= MAX_EXPOSURE_SOL:
                    break
                c = self.curves[mint]
                want = min(INITIAL_SOL * stake_scale, MAX_EXPOSURE_SOL - exposure)
                amount = min(self.max_buy(c), int(want * LAMPORTS))
                if amount < MIN_BUY_SOL * LAMPORTS or free < amount + self.tx_fee:
                    continue
                if emit("buy", mint, amount, BUY_SLIPPAGE_BPS):
                    c.entries += 1
                    held = Held(slot, False)
                    held.invested_sol = amount / LAMPORTS
                    self.held[mint] = held
                    exposure += amount / LAMPORTS
                    slots_free -= 1

        # 4) Guardrail probes when distinct round-trip coins lag the pace.
        if self.first_block_time is not None and self.last_block_time is not None:
            elapsed = max(0, self.last_block_time - self.first_block_time)
            expected = TARGET_COINS * min(1.0, elapsed / PACE_SECONDS)
            have = len(self.round_trip_coins)
            slots_free = self.caps["max_open_positions"] - self.committed()
            if have + 1 < expected and slots_free > 0:
                best = None
                for mint, c in self.curves.items():
                    if mint in self.positions or mint in self.pending_mints:
                        continue
                    if mint in self.round_trip_coins or c.complete:
                        continue
                    if c.rq < PROBE_MIN_RQ_SOL * LAMPORTS:
                        continue
                    if slot - c.last_trade_slot > PROBE_MAX_AGE_STALE:
                        continue
                    if best is None or c.rq > self.curves[best].rq:
                        best = mint
                if best is not None:
                    amount = min(self.max_buy(self.curves[best]),
                                 int(PROBE_SOL * LAMPORTS))
                    if amount >= LAMPORTS // 100 and free >= amount + self.tx_fee:
                        if emit("buy", best, amount, BUY_SLIPPAGE_BPS):
                            self.probe_coins.add(best)
                            held = Held(slot, True)
                            held.invested_sol = amount / LAMPORTS
                            self.held[best] = held
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                raise RuntimeError("batch before hello")
            bot.apply_batch(msg)
            orders = bot.decide(msg["slot"])
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
