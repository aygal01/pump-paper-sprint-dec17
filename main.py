#!/usr/bin/env python3
"""Deterministic pump.fun paper-trading bot (agent-fun/replay/v2).

Strategy: breadth-first momentum continuation on mature bonding curves.
A coin qualifies only after it has already attracted real money (real SOL
reserve in a mid band, below the graduation zone), its price is trending up
over a recent slot window, and recent flow is dominated by many distinct
buyers rather than one whale. Winners may be pyramided once; exits are a
hard stop, a two-step take-profit ladder, a trailing stop on the remainder,
a flow-reversal exit and a maximum-hold exit. A pace keeper takes small
liquid round trips if the distinct-mint guardrail pace falls behind, and a
drawdown brake shrinks then halts new entries in a losing regime.

No randomness, no clock, no network, stdlib only: identical input lines
produce byte-identical reply lines.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000
WINDOW_SLOTS = 240          # recent-flow window (~96 seconds of slots)
TREND_SLOTS = 360           # price-trend lookback
MIN_REAL_SOL = 14.0         # mature curve: real reserve at least this
MAX_REAL_SOL = 78.0         # stay below the ~85 SOL graduation zone
MIN_TREND = 1.10            # price up at least 10% over the trend window
MAX_TREND = 2.60           # already vertical: too late, skip
MIN_BUY_SHARE = 0.68        # buys must dominate recent SOL flow
MIN_BUYERS = 6              # distinct buyers in the window
MAX_WHALE_SHARE = 0.45      # no single buyer above this share of buy flow
MIN_WINDOW_BUY_SOL = 1.2    # real demand, not dust prints
BASE_STAKE_SOL = 0.55       # per-entry stake before caps
MAX_STAKE_SOL = 0.80
RESERVE_BPS = 90            # stay under the 100 bps-of-real-reserve cap
STOP = 0.85                 # hard stop at -15% of average cost
TP1 = 1.45                  # sell 40% at +45%
TP1_FRAC = 0.40
TP2 = 2.10                  # sell 50% of the rest at +110%
TP2_FRAC = 0.50
TRAIL_ARM = 1.55            # trailing stop arms at +55%
TRAIL_GAP = 0.78            # exit remainder 22% below its peak
PYRAMID_AT = 1.28           # add once at +28% if flow still strong
PYRAMID_FRAC = 0.55         # add size relative to the first stake
MAX_HOLD_SLOTS = 2400       # ~16 minutes, then recycle the slot
STALL_SLOTS = 900           # no new high for this long while red: leave
COOLDOWN_SLOTS = 700        # per-mint rest after an exit
MAX_ENTRIES_PER_MINT = 2
MAX_POSITIONS = 5
MAX_ORDERS = 12
SLIPPAGE_BPS = 900
GUARDRAIL_MINTS = 24        # aim above the 20 distinct-mint minimum
PACER_STAKE_SOL = 0.03
TOTAL_SLOTS = 54_000        # 6 hours of ~0.4s slots
TOTAL_SECONDS = 21_600
BRAKE_SOFT = 0.90           # equity below 90% of start: halve stakes
BRAKE_HARD = 0.82           # equity below 82% of start: pacer only


class Coin:
    __slots__ = (
        "mint", "price", "real_sol", "peak_price", "first_slot", "last_slot",
        "flow", "prices", "complete", "creator", "creator_sold",
        "entries", "cooldown_until", "dead",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.price = 0.0
        self.real_sol = 0.0
        self.peak_price = 0.0
        self.first_slot = slot
        self.last_slot = slot
        self.flow = deque()     # (slot, is_buy, sol, user)
        self.prices = deque()   # (slot, price)
        self.complete = False
        self.creator = None
        self.creator_sold = 0.0
        self.entries = 0
        self.cooldown_until = 0
        self.dead = False


class Position:
    __slots__ = ("mint", "entry_slot", "peak_mult", "tp1_done", "tp2_done",
                 "pyramided", "first_stake", "last_high_slot", "pacer")

    def __init__(self, mint, slot, stake, pacer):
        self.mint = mint
        self.entry_slot = slot
        self.peak_mult = 1.0
        self.tp1_done = False
        self.tp2_done = False
        self.pyramided = False
        self.first_stake = stake
        self.last_high_slot = slot
        self.pacer = pacer


class Bot:
    def __init__(self):
        self.capital = 10 * LAMPORTS
        self.coins = {}
        self.positions = {}       # mint -> Position (our bookkeeping)
        self.pending = {}         # client_id -> (side, mint)
        self.pending_mints = set()
        self.round_tripped = set()
        self.bought_mints = set()
        self.order_seq = 0
        self.start_slot = None
        self.start_time = None
        self.now_slot = 0
        self.now_time = None
        self.cash = self.capital

    # ---------- helpers ----------

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def progress(self):
        """Fraction of the 6h window elapsed, from slots and/or timestamps."""
        frac = 0.0
        if self.start_slot is not None:
            frac = max(frac, (self.now_slot - self.start_slot) / TOTAL_SLOTS)
        if self.start_time is not None and self.now_time is not None:
            frac = max(frac, (self.now_time - self.start_time) / TOTAL_SECONDS)
        return min(max(frac, 0.0), 1.0)

    def equity(self, account):
        total = int(account.get("cash_lamports", self.cash))
        for pos in account.get("positions", []):
            c = self.coins.get(pos["mint"])
            tokens = int(pos["token_amount"])
            if c is not None and c.price > 0:
                total += int(tokens * c.price * 0.97)  # haircut for exit fees
            else:
                total += int(pos.get("cost_lamports", 0))
        return total

    def next_id(self, tag):
        self.order_seq += 1
        return "%s-%d" % (tag, self.order_seq)

    def window_stats(self, c):
        """Recent flow aggregates for one coin."""
        cutoff = self.now_slot - WINDOW_SLOTS
        while c.flow and c.flow[0][0] < cutoff:
            c.flow.popleft()
        buy_sol = 0.0
        sell_sol = 0.0
        buyers = {}
        for _slot, is_buy, sol, user in c.flow:
            if is_buy:
                buy_sol += sol
                buyers[user] = buyers.get(user, 0.0) + sol
            else:
                sell_sol += sol
        whale = max(buyers.values()) / buy_sol if buy_sol > 0 else 1.0
        return buy_sol, sell_sol, len(buyers), whale

    def trend(self, c):
        cutoff = self.now_slot - TREND_SLOTS
        while len(c.prices) > 2 and c.prices[1][0] <= cutoff:
            c.prices.popleft()
        if not c.prices or c.prices[0][1] <= 0 or c.price <= 0:
            return 1.0
        return c.price / c.prices[0][1]

    # ---------- event intake ----------

    def on_event(self, ev, slot):
        kind = ev.get("event")
        mint = ev.get("mint")
        if not mint:
            return
        c = self.coin(mint, slot)
        c.last_slot = slot
        ts = ev.get("block_time")
        if isinstance(ts, int):
            if self.start_time is None:
                self.start_time = ts
            self.now_time = ts
        if kind == "CreateEvent":
            c.creator = ev.get("creator") or ev.get("user")
            vq = int(ev.get("virtual_quote_reserves") or
                     ev.get("virtual_sol_reserves") or 0)
            vt = int(ev.get("virtual_token_reserves") or 0)
            if vt > 0 and vq > 0:
                c.price = vq / vt
                c.peak_price = max(c.peak_price, c.price)
                c.prices.append((slot, c.price))
        elif kind == "CompleteEvent":
            c.complete = True
        elif kind == "TradeEvent":
            vq = int(ev.get("virtual_quote_reserves") or
                     ev.get("virtual_sol_reserves") or 0)
            vt = int(ev.get("virtual_token_reserves") or 0)
            rq = int(ev.get("real_quote_reserves") or
                     ev.get("real_sol_reserves") or 0)
            if vt > 0 and vq > 0:
                c.price = vq / vt
                c.peak_price = max(c.peak_price, c.price)
                if not c.prices or c.prices[-1][0] != slot:
                    c.prices.append((slot, c.price))
                else:
                    c.prices[-1] = (slot, c.price)
            c.real_sol = rq / LAMPORTS
            sol = int(ev.get("sol_amount") or ev.get("quote_amount") or 0)
            sol = sol / LAMPORTS
            user = ev.get("user") or ""
            is_buy = bool(ev.get("is_buy"))
            c.flow.append((slot, is_buy, sol, user))
            if c.creator is None:
                c.creator = ev.get("creator")
            if not is_buy and user and user == c.creator:
                c.creator_sold += sol
                if c.creator_sold > 2.0:
                    c.dead = True

    def on_mark(self, mark):
        c = self.coin(mark["mint"], int(mark.get("slot", self.now_slot)))
        vq = int(mark.get("virtual_quote_reserves") or 0)
        vt = int(mark.get("virtual_token_reserves") or 0)
        rq = int(mark.get("real_quote_reserves") or 0)
        if vt > 0 and vq > 0:
            c.price = vq / vt
            c.peak_price = max(c.peak_price, c.price)
        if rq > 0:
            c.real_sol = rq / LAMPORTS

    def on_fill(self, fill):
        cid = fill.get("client_id", "")
        known = self.pending.pop(cid, None)
        mint = fill.get("mint")
        if known is not None:
            self.pending_mints.discard(known[1])
        if fill.get("status") != "filled" or not mint:
            return
        if fill.get("side") == "buy":
            self.bought_mints.add(mint)
        elif fill.get("side") == "sell" and mint in self.bought_mints:
            if int(fill.get("quote_lamports") or 0) >= 10_000_000:
                self.round_tripped.add(mint)

    # ---------- decisions ----------

    def sell_order(self, orders, mint, tokens, tag):
        if tokens <= 0 or mint in self.pending_mints:
            return False
        if len(orders) >= MAX_ORDERS:
            return False
        cid = self.next_id(tag)
        orders.append({
            "side": "sell", "client_id": cid, "mint": mint,
            "token_amount": str(int(tokens)),
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        self.pending[cid] = ("sell", mint)
        self.pending_mints.add(mint)
        return True

    def buy_order(self, orders, mint, lamports, tag):
        if lamports < 10_000_000 or mint in self.pending_mints:
            return False
        if len(orders) >= MAX_ORDERS:
            return False
        if lamports > self.cash - 2_000_000:
            return False
        cid = self.next_id(tag)
        orders.append({
            "side": "buy", "client_id": cid, "mint": mint,
            "quote_lamports": str(int(lamports)),
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        self.pending[cid] = ("buy", mint)
        self.pending_mints.add(mint)
        self.cash -= int(lamports)
        return True

    def manage_positions(self, orders, account):
        held = {p["mint"]: p for p in account.get("positions", [])}
        # Drop bookkeeping for positions the harness no longer shows and
        # that have no order in flight (fully sold / flattened / written off).
        for mint in sorted(list(self.positions)):
            if mint not in held and mint not in self.pending_mints:
                del self.positions[mint]
                c = self.coins.get(mint)
                if c is not None:
                    c.cooldown_until = self.now_slot + COOLDOWN_SLOTS
        prog = self.progress()
        for mint in sorted(held):
            pos = self.positions.get(mint)
            c = self.coins.get(mint)
            tokens = int(held[mint]["token_amount"])
            cost = int(held[mint].get("cost_lamports") or 0)
            if tokens <= 0 or c is None or c.price <= 0 or cost <= 0:
                continue
            if pos is None:  # position appeared without our note (fill race)
                pos = Position(mint, self.now_slot, cost / LAMPORTS, False)
                self.positions[mint] = pos
            value = tokens * c.price
            mult = value / cost
            if mult > pos.peak_mult:
                pos.peak_mult = mult
                pos.last_high_slot = self.now_slot
            age = self.now_slot - pos.entry_slot
            buy_sol, sell_sol, _n, _w = self.window_stats(c)

            exit_all = None
            if pos.pacer and (mult >= 1.20 or age >= 700):
                exit_all = "paced"
            elif c.complete or c.dead:
                exit_all = "gone"
            elif mult <= STOP:
                exit_all = "stop"
            elif prog >= 0.985:
                exit_all = "end"
            elif age >= MAX_HOLD_SLOTS:
                exit_all = "old"
            elif (pos.peak_mult >= TRAIL_ARM
                  and mult <= pos.peak_mult * TRAIL_GAP):
                exit_all = "trail"
            elif (sell_sol > 0.8 and sell_sol > 2.2 * max(buy_sol, 0.01)
                  and mult < 1.05):
                exit_all = "flow"
            elif (age >= STALL_SLOTS and mult < 0.97
                  and self.now_slot - pos.last_high_slot >= STALL_SLOTS):
                exit_all = "stall"
            if exit_all:
                if self.sell_order(orders, mint, tokens, exit_all):
                    c.cooldown_until = self.now_slot + COOLDOWN_SLOTS
                continue
            if not pos.tp1_done and mult >= TP1:
                part = int(tokens * TP1_FRAC)
                if self.sell_order(orders, mint, part, "tp1"):
                    pos.tp1_done = True
                continue
            if pos.tp1_done and not pos.tp2_done and mult >= TP2:
                part = int(tokens * TP2_FRAC)
                if self.sell_order(orders, mint, part, "tp2"):
                    pos.tp2_done = True
                continue
            # Pyramid once into a confirmed winner with flow still strong.
            if (not pos.pyramided and not pos.pacer and mult >= PYRAMID_AT
                    and prog < 0.90 and c.real_sol >= MIN_REAL_SOL
                    and buy_sol >= MIN_WINDOW_BUY_SOL
                    and buy_sol >= 2.0 * max(sell_sol, 0.01)):
                stake = pos.first_stake * PYRAMID_FRAC
                cap = c.real_sol * RESERVE_BPS / 10_000.0
                lamports = int(min(stake, cap) * LAMPORTS)
                if self.buy_order(orders, mint, lamports, "add"):
                    pos.pyramided = True

    def entry_candidates(self, account):
        held = {p["mint"] for p in account.get("positions", [])}
        scored = []
        for mint in sorted(self.coins):
            c = self.coins[mint]
            if (mint in held or mint in self.pending_mints or c.complete
                    or c.dead or c.entries >= MAX_ENTRIES_PER_MINT
                    or self.now_slot < c.cooldown_until
                    or c.price <= 0
                    or not (MIN_REAL_SOL <= c.real_sol <= MAX_REAL_SOL)
                    or self.now_slot - c.last_slot > 60):
                continue
            tr = self.trend(c)
            if not (MIN_TREND <= tr <= MAX_TREND):
                continue
            # Not already far below its own peak: momentum, not a falling knife.
            if c.peak_price > 0 and c.price < 0.72 * c.peak_price:
                continue
            buy_sol, sell_sol, buyers, whale = self.window_stats(c)
            total = buy_sol + sell_sol
            if total <= 0 or buy_sol < MIN_WINDOW_BUY_SOL:
                continue
            if buy_sol / total < MIN_BUY_SHARE:
                continue
            if buyers < MIN_BUYERS or whale > MAX_WHALE_SHARE:
                continue
            score = (buy_sol - 1.6 * sell_sol) * min(tr, 1.8) \
                + 0.15 * buyers + 0.02 * c.real_sol
            scored.append((-score, mint))
        scored.sort()
        return [mint for _s, mint in scored]

    def pacer_candidates(self, account):
        held = {p["mint"] for p in account.get("positions", [])}
        scored = []
        for mint in sorted(self.coins):
            c = self.coins[mint]
            if (mint in held or mint in self.pending_mints or c.complete
                    or c.dead or mint in self.round_tripped
                    or c.price <= 0 or c.real_sol < 8.0
                    or self.now_slot - c.last_slot > 60):
                continue
            buy_sol, sell_sol, buyers, _w = self.window_stats(c)
            if buy_sol < 0.5 or buyers < 4:
                continue
            if sell_sol > buy_sol:
                continue
            scored.append((-(buy_sol - sell_sol), mint))
        scored.sort()
        return [mint for _s, mint in scored]

    def open_entries(self, orders, account):
        prog = self.progress()
        if prog >= 0.94:
            return
        held = account.get("positions", [])
        open_count = len(held) + sum(
            1 for side, _m in self.pending.values() if side == "buy")
        equity_frac = self.equity(account) / self.capital
        # Guardrail pace: distinct round trips should track the clock.
        done = len(self.round_tripped | {p["mint"] for p in held})
        pace_needed = GUARDRAIL_MINTS * min(1.0, prog * 1.25)
        behind = done < pace_needed and prog > 0.08

        if equity_frac >= BRAKE_HARD and open_count < MAX_POSITIONS:
            stake_sol = BASE_STAKE_SOL
            if equity_frac < BRAKE_SOFT:
                stake_sol *= 0.5
            # Keep enough cash to fill remaining slots later.
            stake_sol = min(stake_sol,
                            max(0.05, self.cash / LAMPORTS
                                / max(1, MAX_POSITIONS - open_count)))
            for mint in self.entry_candidates(account):
                if open_count >= MAX_POSITIONS or len(orders) >= MAX_ORDERS:
                    break
                c = self.coins[mint]
                cap = c.real_sol * RESERVE_BPS / 10_000.0
                lamports = int(min(stake_sol, MAX_STAKE_SOL, cap) * LAMPORTS)
                if self.buy_order(orders, mint, lamports, "buy"):
                    c.entries += 1
                    self.positions[mint] = Position(
                        mint, self.now_slot, lamports / LAMPORTS, False)
                    open_count += 1
        if behind and open_count < MAX_POSITIONS and prog < 0.92:
            for mint in self.pacer_candidates(account):
                if open_count >= MAX_POSITIONS or len(orders) >= MAX_ORDERS:
                    break
                c = self.coins[mint]
                cap = c.real_sol * RESERVE_BPS / 10_000.0
                lamports = int(min(PACER_STAKE_SOL, cap) * LAMPORTS)
                if lamports < 12_000_000:
                    continue
                if self.buy_order(orders, mint, lamports, "pace"):
                    c.entries += 1
                    self.positions[mint] = Position(
                        mint, self.now_slot, lamports / LAMPORTS, True)
                    open_count += 1
                if done + 1 >= pace_needed:
                    break

    # ---------- protocol ----------

    def on_hello(self, msg):
        cap = msg.get("capital", {}).get("lamports")
        if cap:
            self.capital = int(cap)
            self.cash = self.capital

    def on_batch(self, msg):
        slot = int(msg.get("slot", 0))
        self.now_slot = slot
        if self.start_slot is None:
            self.start_slot = slot
        for ev in msg.get("events", []):
            self.on_event(ev, int(ev.get("slot", slot)))
        for mark in msg.get("marks", []):
            self.on_mark(mark)
        for fill in msg.get("fills", []):
            self.on_fill(fill)
        account = msg.get("account", {})
        if "cash_lamports" in account:
            self.cash = int(account["cash_lamports"])
        orders = []
        self.manage_positions(orders, account)
        self.open_entries(orders, account)
        return {"type": "reply", "seq": int(msg.get("seq", 0)),
                "orders": orders[:MAX_ORDERS]}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
