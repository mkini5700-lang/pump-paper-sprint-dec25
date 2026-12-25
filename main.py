#!/usr/bin/env python3
"""Pump.fun paper sprint (Dec 25) — proven-coin concentration press.

Wire protocol: agent-fun/replay/v2 (pumpfun-replay/v2). The harness sends one
JSON line per message on stdin: a `hello` (caps, fees, capital), then one
`batch` per slot carrying events, marks, fills and the account, then `done`.
For every batch this bot writes exactly one reply line on stdout:
{"type": "reply", "seq": <batch seq>, "orders": [...]}. Diagnostics belong
on stderr; stdout carries replies only. The bot is fully deterministic: no
clock, no environment, no randomness — slot and block_time from the batch
stream are its only time sources, so the grader's two executions produce
byte-identical action logs.

Window and ranking: the final is 24 hours of pump.fun bonding-curve data
collected from the moment entries close, ranked by Net PnL after every fee
against a hold-cash baseline of 0; a paid place needs Net PnL > 0. Only the
top 500 practice (dev-window) entries reach the final, so the bot must not
bleed on an ordinary tape either.

Guardrail (hard gate): a filled round trip of at least 0.01 SOL on at least
20 distinct mints and max drawdown at most 50%; missing it ranks below
every compliant entry. Compliance is engineered first: tiny probe round
trips are paced against elapsed block time toward 34 counted coins by hour
4 of the 24 (margin +14 over the minimum), sold the moment the buy lands,
and the pace keeps demanding probes until the count is actually banked from
fills. A three-tier broadening fallback widens the pool the further behind
pace the banked count falls: tier 0 freshly traded liquid curves, tier 1 any
known curve still holding enough reserve however stale, tier 2 also drops
the flow-fade veto and the age cap and shrinks the probe toward the
0.0101 SOL floor so thinner reserves admit it under the 1%-of-reserve order
cap. Probe cost is capped near the round-trip curve fee plus tx fees, and
press campaigns themselves also count toward the distinct-coin bar.

Strategy — concentration press, deliberately neither a small selective
breakout ticket nor an oversold dip buy. On this harness family the paid
places are taken by entries that find a coin the crowd has already proven
(real reserve in the tens of SOL, many distinct buyers, sustained net
inflow) and then press it: repeated adds while, and only while, the
position is in profit and fresh inflow keeps arriving. A press campaign
opens at 0.55 SOL (subject to the 1% reserve cap) on a coin with 12-90 SOL
real reserve, at least 18 distinct buyers and at least 2.5 SOL net inflow
over the last ~200 slots, buy share at least 58%, price up 8-160% over that
window and still bid but not vertical in the last ~40 slots. Adds of
0.45 SOL follow at most every 60 slots while marked value is at least 8%
over cost and recent net inflow stays positive, up to 2.6 SOL total cost
per coin, at most 2 campaigns open, total exposure capped at 4.6 SOL.

Three budget rules keep the press honest over a full 24 hours. First,
campaigns are paced: at most 14 in the window, released gradually against
elapsed block time (a couple early, the rest spread across the day), so a
mediocre first hour cannot spend the whole budget before the day's real
runner appears. Second, stakes scale with marked equity between 1x and 2x
once the account is above its 10 SOL start — winnings press harder, a flat
or losing account never does — and a profit lock raises the new-campaign
equity floor to 1.5 SOL under the equity peak once that peak passes
12 SOL, so a good day cannot be handed back campaign by campaign; no new
campaign at all under 9.30 SOL marked equity. Third, a coin whose campaign
banked a tranche may be pressed once more after a 3000-slot cooldown if it
proves itself again on the same signal, because proven coins often run a
second leg; a coin that stopped out is never re-pressed.

Exits bank 40% of the tokens at +80% over cost and half the remainder at
+200%, trail what is left 20% under the peak once +40% has been seen, stop
at -13%, leave on a flow flip, and time out a campaign that has not worked
within 9000 slots (absolute cap 24000 slots). The press budget bounds the
damage near the probe floor plus a few stopped campaigns, while one proven
coin that keeps running toward curve completion — pressed and compounded,
not just ticketed — is what can carry Net PnL far above hold-cash.
"""

import json
import math
import re
import sys

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps fallback
PUBKEY_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

# Guardrail pacing / probes.
TARGET_COINS = 34
PACE_SECS = 14_400  # bank the target by hour 4 of the 24h final window
PROBE_SOL = 0.0105
PROBE_FLOOR_SOL = 0.0101  # counted floor is 0.01; keep a hair above it
MAX_PROBES = 3
PROBE_MIN_RQ_SOL = 1.15  # 1% cap admits 0.0105 SOL with a little headroom
PROBE_MAX_AGE = 20_000

# Press-campaign budget and signal.
MAX_CAMPAIGNS_TOTAL = 14
MAX_CAMPAIGNS_OPEN = 2
CAMPAIGN_PACE_SECS = 86_400  # release the campaign budget across the 24h
INITIAL_STAKE_SOL = 0.55
ADD_STAKE_SOL = 0.45
MIN_STAKE_SOL = 0.10
MAX_COIN_COST_SOL = 2.60
MAX_EXPOSURE_SOL = 4.60
EQUITY_FLOOR_SOL = 9.30
PROFIT_LOCK_PEAK_SOL = 12.0
PROFIT_LOCK_GIVEBACK_SOL = 1.50
ADD_EVERY_SLOTS = 60
ADD_MIN_GAIN = 0.08
BUY_SLIP_BPS = 1500
PRESS_MIN_RQ = 12.0
PRESS_MAX_RQ = 90.0
PRESS_MIN_RISE = 0.08
PRESS_MAX_RISE = 1.60
PRESS_MIN_NET = 2.5
PRESS_MIN_BUYERS = 18
PRESS_MIN_BUY_SHARE = 0.58
PRESS_MIN_AGE = 150
RECENT_MAX_RISE = 0.45
REPRESS_COOLDOWN_SLOTS = 3_000

# Exits.
BANK_AT = 0.80        # bank 40% of tokens at +80% over cost
BANK_FRACTION = 0.40
BANK2_AT = 2.00       # bank half the remainder at +200% over cost
BANK2_FRACTION = 0.50
TRAIL_ARM = 0.40
TRAIL = 0.20
STOP_LOSS = 0.13
MAX_HOLD_SLOTS = 24_000
STALE_HOLD_SLOTS = 9_000
STALE_MIN_GAIN = 0.15
FLIP_NET_SOL = -2.0


class Coin:
    __slots__ = ("created", "ticks", "presses", "last_press_end",
                 "last_press_banked", "last_rq", "last_slot")

    def __init__(self):
        self.created = None
        self.ticks = []  # (slot, is_buy, sol, user, price)
        self.presses = 0
        self.last_press_end = -10**9
        self.last_press_banked = False
        self.last_rq = 0.0
        self.last_slot = -1


class Bot:
    def __init__(self, hello):
        assert hello.get("protocol") == "agent-fun/replay/v2", hello.get("protocol")
        self.caps = hello["caps"]
        self.tx_fee = (int(hello["fees"]["base_fee_lamports"])
                       + int(hello["fees"]["priority_fee_lamports"])) / LAMPORTS
        self.cash = int(hello["capital"]["lamports"]) / LAMPORTS
        self.start_cash = self.cash
        self.positions = {}  # mint -> (token_amount:int, cost_sol:float)
        self.curves = {}  # mint -> dict of reserves (lamports ints) + complete
        self.pending = {}  # client_id -> order dict
        self.coins = {}
        self.held = {}  # mint -> campaign/probe state dict
        self.bought_enough = set()
        self.counted = set()
        self.first_time = None
        self.last_time = 0
        self.campaigns_placed = 0
        self.equity_peak = self.cash
        self.next_id = 1

    # -- state folding -----------------------------------------------------
    def coin_of(self, mint):
        c = self.coins.get(mint)
        if c is None:
            c = Coin()
            self.coins[mint] = c
        return c

    def curve_of(self, mint):
        cv = self.curves.get(mint)
        if cv is None:
            cv = {"vt": 0, "vq": 0, "rt": 0, "rq": 0, "complete": False, "slot": -1}
            self.curves[mint] = cv
        return cv

    def apply_batch(self, batch):
        for f in batch.get("fills", []):
            self.pending.pop(f.get("client_id"), None)
            if f.get("status") != "filled":
                continue
            if f["side"] == "buy" and int(f["quote_lamports"]) >= 0.01 * LAMPORTS:
                self.bought_enough.add(f["mint"])
            if f["side"] == "sell" and f["mint"] in self.bought_enough:
                self.counted.add(f["mint"])
        account = batch["account"]
        self.cash = int(account["cash_lamports"]) / LAMPORTS
        self.positions = {
            p["mint"]: (int(p["token_amount"]), int(p["cost_lamports"]) / LAMPORTS)
            for p in account.get("positions", []) if int(p["token_amount"]) > 0
        }
        for m in batch.get("marks", []):
            cv = self.curve_of(m["mint"])
            if m["slot"] < cv["slot"]:
                continue
            cv.update(vt=int(m["virtual_token_reserves"]),
                      vq=int(m["virtual_quote_reserves"]),
                      rt=int(m["real_token_reserves"]),
                      rq=int(m["real_quote_reserves"]), slot=m["slot"])
        traded = set()
        for e in batch.get("events", []):
            bt = e.get("block_time")
            if bt is not None:
                if self.first_time is None:
                    self.first_time = bt
                if bt > self.last_time:
                    self.last_time = bt
            kind = e.get("event")
            mint = e.get("mint")
            if not mint:
                continue
            if kind == "CreateEvent":
                self.coin_of(mint).created = e["slot"]
                cv = self.curve_of(mint)
                cv.update(vt=int(e["virtual_token_reserves"]),
                          vq=int(e["virtual_quote_reserves"]),
                          rt=int(e["real_token_reserves"]), rq=0, slot=e["slot"])
            elif kind == "TradeEvent":
                cv = self.curve_of(mint)
                cv.update(vt=int(e["virtual_token_reserves"]),
                          vq=int(e["virtual_quote_reserves"]),
                          rt=int(e["real_token_reserves"]),
                          rq=int(e["real_quote_reserves"]), slot=e["slot"])
                c = self.coin_of(mint)
                vt = max(1, int(e["virtual_token_reserves"]))
                c.ticks.append((e["slot"], bool(e["is_buy"]),
                                int(e["sol_amount"]) / LAMPORTS, e.get("user", ""),
                                int(e["virtual_quote_reserves"]) / vt))
                c.last_rq = cv["rq"] / LAMPORTS
                c.last_slot = e["slot"]
                traded.add(mint)
            elif kind == "CompleteEvent":
                self.curve_of(mint)["complete"] = True
        now = batch["slot"]
        for mint in traded:
            ticks = self.coins[mint].ticks
            cut = 0
            while cut < len(ticks) and ticks[cut][0] <= now - 260:
                cut += 1
            if cut:
                del ticks[:cut]
        return traded

    # -- helpers ------------------------------------------------------------
    def tape_stats(self, coin, now, window):
        start_price = -1.0
        last = 0.0
        buy_sol = sell_sol = 0.0
        buyers = set()
        for slot, is_buy, sol, user, price in coin.ticks:
            if slot <= now - window:
                start_price = price
                continue
            if start_price < 0:
                start_price = price
            if is_buy:
                buy_sol += sol
                buyers.add(user)
            else:
                sell_sol += sol
            last = price
        if start_price <= 0 or last <= 0:
            return None
        total = buy_sol + sell_sol
        return {
            "net": buy_sol - sell_sol,
            "buyers": len(buyers),
            "change": last / start_price - 1.0,
            "buy_share": (buy_sol / total) if total > 0 else 0.0,
        }

    def close_value(self, mint):
        pos = self.positions.get(mint)
        cv = self.curves.get(mint)
        if pos is None or cv is None or cv["vt"] <= 0:
            return None
        tokens = pos[0]
        return (tokens * cv["vq"] / (cv["vt"] + tokens) / LAMPORTS) * (1 - CURVE_FEE) - self.tx_fee

    def max_buy_sol(self, mint):
        cv = self.curves.get(mint)
        if cv is None or cv["complete"]:
            return 0.0
        return cv["rq"] / LAMPORTS * self.caps["max_order_bps_of_real_reserve"] / 10_000.0

    def committed_count(self):
        mints = set(self.positions)
        for o in self.pending.values():
            if o["side"] == "buy":
                mints.add(o["mint"])
        return len(mints)

    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= int(o["quote_lamports"]) / LAMPORTS
        return free

    def elapsed_secs(self):
        if self.first_time is None:
            return 0
        return max(0, self.last_time - self.first_time)

    def campaign_budget(self):
        """Campaigns released so far: a couple early, the rest over 24h."""
        frac = min(1.0, self.elapsed_secs() / CAMPAIGN_PACE_SECS)
        return min(MAX_CAMPAIGNS_TOTAL, 2 + math.ceil((MAX_CAMPAIGNS_TOTAL - 2) * frac))

    def make_order(self, side, mint, amount_key, amount, slip_bps):
        assert PUBKEY_RE.match(mint), mint
        assert 0 <= slip_bps <= 10_000
        assert amount > 0
        order = {"side": side, "client_id": "o%d" % self.next_id, "mint": mint,
                 amount_key: str(int(amount)), "max_slippage_bps": int(slip_bps)}
        self.next_id += 1
        return order

    # -- strategy -------------------------------------------------------------
    def on_batch(self, batch):
        now = batch["slot"]
        traded = self.apply_batch(batch)
        order_cap = int(self.caps["max_orders_per_batch"])
        assert 0 < order_cap <= 64
        pending_by_mint = {}
        for o in self.pending.values():
            pending_by_mint.setdefault(o["mint"], set()).add(o["side"])
        orders = []

        # Exits first: probes sell immediately; campaigns bank in tranches,
        # trail, stop, flip-exit or time out. A held mint with no position
        # and nothing pending is finished (filled, rejected, failed, or
        # closed by the harness on curve completion); a rejected/failed sell
        # leaves the position in place with exiting=True, so it is retried
        # next batch. Campaign endings are recorded so a banked coin may be
        # re-pressed after a cooldown and a stopped-out coin never is.
        for mint in list(self.held):
            h = self.held[mint]
            pos = self.positions.get(mint)
            pend = pending_by_mint.get(mint, set())
            if pos is None:
                if not pend:
                    if h["kind"] == "press":
                        c = self.coins[mint]
                        c.last_press_end = now
                        c.last_press_banked = h["banked"]
                    del self.held[mint]
                continue
            cv = self.curves.get(mint)
            if cv is None or cv["complete"] or "sell" in pend:
                continue
            value = self.close_value(mint)
            if value is None:
                continue
            h["peak"] = max(h["peak"], value)
            cost = pos[1]
            if h["kind"] == "probe":
                exit_now = True
            else:
                exit_now = h["exiting"]
                if not exit_now and cost > 0 and len(orders) < order_cap:
                    if not h["banked"] and value >= cost * (1 + BANK_AT):
                        h["banked"] = True
                        orders.append(self.make_order(
                            "sell", mint, "token_amount",
                            max(1, int(pos[0] * BANK_FRACTION)), 10_000))
                        continue
                    if (h["banked"] and not h["banked2"]
                            and value >= cost * (1 + BANK2_AT)):
                        h["banked2"] = True
                        orders.append(self.make_order(
                            "sell", mint, "token_amount",
                            max(1, int(pos[0] * BANK2_FRACTION)), 10_000))
                        continue
                if not exit_now and cost > 0:
                    if value <= cost * (1 - STOP_LOSS):
                        exit_now = True
                    elif (h["peak"] >= cost * (1 + TRAIL_ARM)
                            and value <= h["peak"] * (1 - TRAIL)):
                        exit_now = True
                    elif now - h["opened"] >= MAX_HOLD_SLOTS:
                        exit_now = True
                    elif (now - h["opened"] >= STALE_HOLD_SLOTS
                            and value < cost * (1 + STALE_MIN_GAIN)):
                        exit_now = True
                if not exit_now and value < cost * 1.10:
                    s = self.tape_stats(self.coins[mint], now, 60)
                    if s is not None and s["net"] < FLIP_NET_SOL:
                        exit_now = True
            if not exit_now or len(orders) >= order_cap:
                continue
            h["exiting"] = True
            orders.append(self.make_order(
                "sell", mint, "token_amount", pos[0], 10_000))

        equity = self.cash
        exposure = 0.0
        campaigns_open = probes_open = 0
        for mint, h in self.held.items():
            v = self.close_value(mint)
            if v is not None:
                equity += v
            if mint in self.positions:
                exposure += self.positions[mint][1]
            if h["kind"] == "press":
                campaigns_open += 1
            else:
                probes_open += 1
        self.equity_peak = max(self.equity_peak, equity)
        stake_scale = min(2.0, max(1.0, equity / self.start_cash))
        equity_floor = EQUITY_FLOOR_SOL
        if self.equity_peak >= PROFIT_LOCK_PEAK_SOL:
            equity_floor = max(equity_floor,
                               self.equity_peak - PROFIT_LOCK_GIVEBACK_SOL)
        free = self.free_cash() - self.tx_fee * len(orders)
        slots_left = int(self.caps["max_open_positions"]) - self.committed_count()

        # Press adds: only into profit, only while fresh inflow arrives.
        for mint, h in list(self.held.items()):
            if h["kind"] != "press" or h["exiting"] or h["banked"]:
                continue
            if len(orders) >= order_cap or mint in pending_by_mint:
                continue
            pos = self.positions.get(mint)
            if pos is None or pos[1] >= MAX_COIN_COST_SOL * stake_scale:
                continue
            if now - h["last_add"] < ADD_EVERY_SLOTS:
                continue
            value = self.close_value(mint)
            if value is None or value < pos[1] * (1 + ADD_MIN_GAIN):
                continue
            recent = self.tape_stats(self.coins[mint], now, 40)
            if recent is None or recent["net"] <= 0:
                continue
            amount = min(self.max_buy_sol(mint), ADD_STAKE_SOL * stake_scale,
                         MAX_COIN_COST_SOL * stake_scale - pos[1],
                         MAX_EXPOSURE_SOL * stake_scale - exposure,
                         free - self.tx_fee)
            if amount < MIN_STAKE_SOL:
                continue
            orders.append(self.make_order(
                "buy", mint, "quote_lamports", int(amount * LAMPORTS), BUY_SLIP_BPS))
            h["last_add"] = now
            free -= amount + self.tx_fee
            exposure += amount

        # New press campaigns on crowd-proven coins, strongest inflow first,
        # within the time-released campaign budget and the equity floor.
        if (self.campaigns_placed < self.campaign_budget()
                and campaigns_open < MAX_CAMPAIGNS_OPEN
                and equity >= equity_floor):
            candidates = []
            for mint in traded:
                if mint in self.held or mint in pending_by_mint:
                    continue
                c = self.coins[mint]
                if c.created is None or now - c.created < PRESS_MIN_AGE:
                    continue
                if c.presses >= 2:
                    continue
                if c.presses == 1 and not (c.last_press_banked
                                           and now - c.last_press_end
                                           >= REPRESS_COOLDOWN_SLOTS):
                    continue
                cv = self.curves.get(mint)
                if cv is None or cv["complete"]:
                    continue
                rq = cv["rq"] / LAMPORTS
                if rq < PRESS_MIN_RQ or rq > PRESS_MAX_RQ:
                    continue
                s = self.tape_stats(c, now, 200)
                if s is None:
                    continue
                if not (PRESS_MIN_RISE <= s["change"] <= PRESS_MAX_RISE):
                    continue
                if s["net"] < PRESS_MIN_NET or s["buyers"] < PRESS_MIN_BUYERS:
                    continue
                if s["buy_share"] < PRESS_MIN_BUY_SHARE:
                    continue
                recent = self.tape_stats(c, now, 40)
                if recent is None or recent["net"] <= 0:
                    continue
                if recent["change"] > RECENT_MAX_RISE:
                    continue
                score = min(6.0, s["net"]) * min(40, s["buyers"]) * s["buy_share"]
                candidates.append((score, mint))
            candidates.sort(key=lambda t: (-t[0], t[1]))
            for _score, mint in candidates:
                if len(orders) >= order_cap or slots_left <= 0:
                    break
                if (campaigns_open >= MAX_CAMPAIGNS_OPEN
                        or self.campaigns_placed >= self.campaign_budget()):
                    break
                amount = min(self.max_buy_sol(mint),
                             INITIAL_STAKE_SOL * stake_scale,
                             MAX_EXPOSURE_SOL * stake_scale - exposure,
                             free - self.tx_fee)
                if amount < MIN_STAKE_SOL:
                    continue
                orders.append(self.make_order(
                    "buy", mint, "quote_lamports", int(amount * LAMPORTS), BUY_SLIP_BPS))
                self.held[mint] = {"kind": "press", "opened": now, "peak": 0.0,
                                   "exiting": False, "banked": False,
                                   "banked2": False, "last_add": now}
                self.coins[mint].presses += 1
                self.campaigns_placed += 1
                campaigns_open += 1
                free -= amount + self.tx_fee
                exposure += amount
                slots_left -= 1

        # Guardrail probes with three-tier broadening fallback.
        if self.first_time is not None and probes_open < MAX_PROBES and slots_left > 0:
            elapsed = self.elapsed_secs()
            due = math.ceil(TARGET_COINS * min(1.0, elapsed / PACE_SECS))
            in_flight = sum(1 for m, sides in pending_by_mint.items()
                            if "buy" in sides and m not in self.counted)
            in_flight += sum(1 for m in self.held
                             if m not in self.counted and m not in pending_by_mint)
            behind = due - (len(self.counted) + in_flight)
            if behind > 0:
                tier = 0 if behind <= 2 else (1 if behind <= 5 else 2)
                pool = traded if tier == 0 else set(self.coins)
                probe_cands = []
                for mint in pool:
                    if mint in self.held or mint in pending_by_mint or mint in self.counted:
                        continue
                    c = self.coins[mint]
                    if tier < 2 and c.created is not None and now - c.created > PROBE_MAX_AGE:
                        continue
                    cv = self.curves.get(mint)
                    if cv is None or cv["complete"]:
                        continue
                    rq = cv["rq"] / LAMPORTS
                    min_rq = PROBE_MIN_RQ_SOL if tier < 2 else 1.05
                    if rq < min_rq:
                        continue
                    if tier < 2:
                        s = self.tape_stats(c, now, 24)
                        if s is not None and s["net"] < -0.3:
                            continue
                    probe_cands.append((rq, mint))
                probe_cands.sort(key=lambda t: (-t[0], t[1]))
                for _rq, mint in probe_cands:
                    if len(orders) >= order_cap or slots_left <= 0 or probes_open >= MAX_PROBES:
                        break
                    if len(self.counted) + in_flight >= due:
                        break
                    cap = self.max_buy_sol(mint)
                    amount = min(PROBE_SOL, cap * 0.98)
                    if amount < PROBE_FLOOR_SOL:
                        continue
                    if free < amount + self.tx_fee:
                        break
                    orders.append(self.make_order(
                        "buy", mint, "quote_lamports", int(amount * LAMPORTS), 3000))
                    self.held[mint] = {"kind": "probe", "opened": now, "peak": 0.0,
                                       "exiting": False, "banked": False,
                                       "banked2": False, "last_add": now}
                    free -= amount + self.tx_fee
                    slots_left -= 1
                    probes_open += 1
                    in_flight += 1

        assert len(orders) <= order_cap
        for o in orders:
            self.pending[o["client_id"]] = o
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
            assert bot is None, "second hello"
            bot = Bot(msg)
        elif kind == "batch":
            assert bot is not None, "batch before hello"
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            text = json.dumps(reply, separators=(",", ":"))
            assert len(text.encode()) <= 65_536
            out.write(text + "\n")
            out.flush()
        elif kind == "done":
            assert bot is not None, "done before hello"
            return 0
        else:
            raise ValueError("unknown message type %r" % (kind,))
    raise ValueError("input ended before done")


if __name__ == "__main__":
    sys.exit(main())
