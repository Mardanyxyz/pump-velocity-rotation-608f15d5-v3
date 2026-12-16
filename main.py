"""Reserve-velocity rotation bot for pump.fun bonding-curve replay.

Mechanism: rank fresh curves by decayed net SOL inflow velocity relative to
their real reserve, gated on distinct-buyer breadth, price multiple versus
launch, average buy size, and creator behaviour; rotate a maximum of five
seats into the strongest confirmed curves with a large equity-fraction
target filled in per-batch cap-sized slices; bank partial profit whenever a
seat's mark clears its cost by the skim ratio, and leave through a tight
peak-trailing exit, stop-loss, flow-reversal, staleness, or weak-seat
rotation.  Deterministic: no clock, no randomness, sorted tie-breaks
everywhere.
"""

import math
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- entry gates -----------------------------------------------------------
MIN_BUYERS = 25 # distinct buyers before a curve is trusted
MIN_REAL = 10 * SOL # real SOL reserve band for entries
MAX_REAL = 55 * SOL 
MIN_MULT = 0.85 # price multiple vs launch (virtual-reserve based)
MAX_MULT = 4.1 
MIN_AGE = 0 # slots since creation
MAX_AGE = 2000 # slots; older curves are someone else's exit
MIN_VELOCITY = 0.0006 # decayed net inflow per slot / real reserve
MIN_BUY_SHARE = 0.78 # decayed buy share of decayed gross flow
MAX_SELL_FRAC = 0.85 # lifetime sell SOL / buy SOL
FLOW_HALFLIFE = 160.0    # slots

# --- sizing / exits --------------------------------------------------------
SEAT_FRAC = 0.55 # target equity fraction per seat at full score
MIN_BUY = 0.004 * SOL
MAX_BUY_FRAC_EQUITY = 0.05 # per-batch slice cap as equity fraction
ADD_COOLDOWN = 1 # slots between adds on one mint
TRAIL_ARM = 1.18 # value/cost multiple that arms the trailing exit
TRAIL_DROP = 0.04 # fall from peak mark value that exits
STOP_LOSS = 0.72 # value/cost at or below which we cut
STALE_SLOTS = 2200 # no recorded trade for this long -> exit
MAX_HOLD_SLOTS = 9000
REENTRY_COOLDOWN = 500
MAX_ENTRIES_PER_MINT = 8 
SLIPPAGE_BPS = 0
BUY_SLIPPAGE_BPS = 500 
SELL_SLIPPAGE_BPS = 0 
PROBE_FRAC = 0.34 
ADD_SCALE = 1.0          # scales winner-tier targets above the probe
SKIM_RATIO = 1.1 # mark/cost at which a partial profit sale fires
SKIM_FRAC = 0.4 
SKIM_COOLDOWN = 20 
FLOW_EXIT_SHARE = 0.72
FLOW_EXIT_RATIO = 1.6
CREATOR_EXIT_RATIO = 1.5 
ROTATE_PEAK = 1.2 
GRAD_EXIT_REAL = 68 * SOL 
TP_RATIO = 2.8 # fixed take-profit mark/cost (999 = off)
CAP_FRAC = 1.0           # fraction of the per-batch buy cap to use
TIER1_FRAC = 0.12 # cost target at ratio>=1.25
TIER2_FRAC = 0.08 # ratio>=1.8
TIER3_FRAC = 0.65 
SCORE_MIN = -999.0       # minimum entry score
CONFIRM_SLOTS = 0
BOOKS = []
MAX_AVG_BUY = 1.1 * SOL # average recorded buy size gate
MAX_TOPBUYER_SHARE = 1.0
MIN_CREATOR_BUY = 0
TAPE_WINDOW = 30         # slots for the recent-tape entry gates
MIN_TAPE_NET = -999 * SOL
MIN_TAPE_BUYERS = 0
MIN_PRICE_UP = -999.0    # price vs tape-window start, minus 1
MAX_PRICE_UP = 999.0
MIN_ACCEL = -999.0       # newer-half net / older-half net
NEAR_HIGH = 0.0          # price at least this share of tape-window high               # optional ensemble of per-seat parameter books        # gates must hold this long before entry        # ratio>=3        # initial seat target as equity fraction
ROTATE_SLOTS = 450 # weak seats are recycled after this long


class Mint:
    __slots__ = (
        "created", "creator", "buyers", "buy_sol", "sell_sol", "buys", "sells",
        "flow_net", "flow_buy", "flow_sell", "flow_slot", "last_trade_slot",
        "creator_sold", "complete", "vq0", "hist", "entries", "last_exit_slot",
        "blacklisted", "first_pass_slot", "buyer_amounts", "creator_buy", "tape",
    )

    def __init__(self, slot):
        self.created = slot
        self.creator = None
        self.buyers = set()
        self.buy_sol = 0
        self.sell_sol = 0
        self.buys = 0
        self.sells = 0
        self.flow_net = 0.0
        self.flow_buy = 0.0
        self.flow_sell = 0.0
        self.flow_slot = slot
        self.last_trade_slot = slot
        self.creator_sold = False
        self.complete = False
        self.vq0 = 0
        self.hist = deque()
        self.entries = 0
        self.last_exit_slot = -10**9
        self.blacklisted = False
        self.first_pass_slot = None
        self.buyer_amounts = {}
        self.creator_buy = 0
        self.tape = deque()


class Seat:
    __slots__ = ("entry_slot", "peak_value", "peak_ratio", "last_add_slot", "adds", "counted", "last_skim_slot", "book")

    def __init__(self, slot):
        self.entry_slot = slot
        self.peak_value = 0.0
        self.peak_ratio = 0.0
        self.last_add_slot = -10**9
        self.adds = 0
        self.counted = False
        self.last_skim_slot = -10**9
        self.book = None


class Strategy:
    def __init__(self):
        self.mints = {}
        self.seats = {}
        self.start_slot = None
        self.traded = set()
        self.pending_buy = {}    # mint -> slot decided
        self.pending_sell = {}   # mint -> slot decided

    # -- bookkeeping --------------------------------------------------------
    def _mint(self, mint, slot):
        m = self.mints.get(mint)
        if m is None:
            m = Mint(slot)
            self.mints[mint] = m
        return m

    def _decay(self, m, slot):
        gap = slot - m.flow_slot
        if gap > 0:
            f = 0.5 ** (gap / FLOW_HALFLIFE)
            m.flow_net *= f
            m.flow_buy *= f
            m.flow_sell *= f
            m.flow_slot = slot

    def _ingest(self, batch):
        slot = batch["slot"]
        touched = []
        for e in batch["events"]:
            mint = e["mint"]
            m = self._mint(mint, e["slot"])
            kind = e["event"]
            if kind == "CreateEvent":
                m.created = e["slot"]
                m.creator = e["creator"]
                m.vq0 = int(e["virtual_quote_reserves"])
            elif kind == "CompleteEvent":
                m.complete = True
            else:
                self._decay(m, e["slot"])
                amt = int(e["sol_amount"])
                if e["is_buy"]:
                    m.buys += 1
                    m.buy_sol += amt
                    m.buyers.add(e["user"])
                    m.buyer_amounts[e["user"]] = m.buyer_amounts.get(e["user"], 0) + amt
                    if m.creator is not None and e["user"] == m.creator:
                        m.creator_buy += amt
                    m.flow_net += amt
                    m.flow_buy += amt
                else:
                    m.sells += 1
                    m.sell_sol += amt
                    m.flow_net -= amt
                    m.flow_sell += amt
                    if m.creator is not None and e["user"] == m.creator:
                        m.creator_sold = True
                m.last_trade_slot = e["slot"]
                vt = int(e["virtual_token_reserves"])
                price = int(e["virtual_quote_reserves"]) / vt if vt else 0.0
                m.tape.append((e["slot"], e["is_buy"], amt, e["user"], price))
                while m.tape and e["slot"] - m.tape[0][0] > 600:
                    m.tape.popleft()
                if not m.vq0:
                    m.vq0 = int(e["virtual_quote_reserves"])
                m.hist.append((e["slot"], int(e["real_quote_reserves"])))
                while m.hist and e["slot"] - m.hist[0][0] > 400:
                    m.hist.popleft()
                touched.append(mint)
        return touched

    # -- valuation ----------------------------------------------------------
    @staticmethod
    def _mark_value(state, mint):
        """Lamports the held tokens would fetch now, before curve fees."""
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None or curve is None or curve.virtual_token_reserves <= 0:
            return 0.0
        vt = curve.virtual_token_reserves
        vq = curve.virtual_quote_reserves
        t = pos.token_amount
        return vq - (vq * vt) / (vt + t)

    def _equity(self, state):
        eq = float(state.free_cash_lamports())
        for mint in state.positions:
            eq += self._mark_value(state, mint) * 0.9875
        return max(eq, 0.0)

    # -- entry scoring ------------------------------------------------------
    def _score(self, state, mint, slot, book=None):
        G = lambda k: book[k] if book and k in book else globals()[k]  # noqa: E731
        """Return (score, velocity) if the mint passes every entry gate."""
        m = self.mints[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete or m.complete or m.blacklisted:
            return None
        if m.creator_sold or m.entries >= G("MAX_ENTRIES_PER_MINT"):
            return None
        if slot - m.last_exit_slot < G("REENTRY_COOLDOWN"):
            return None
        age = slot - m.created
        if age < G("MIN_AGE") or age > G("MAX_AGE"):
            return None
        real = curve.real_quote_reserves
        if real < G("MIN_REAL") or real > G("MAX_REAL"):
            return None
        if len(m.buyers) < G("MIN_BUYERS"):
            return None
        if m.buys and m.buy_sol / m.buys > G("MAX_AVG_BUY"):
            return None
        if m.buy_sol and m.buyer_amounts and max(m.buyer_amounts.values()) / m.buy_sol > G("MAX_TOPBUYER_SHARE"):
            return None
        if m.creator_buy < G("MIN_CREATOR_BUY"):
            return None
        if m.buy_sol <= 0 or m.sell_sol > G("MAX_SELL_FRAC") * m.buy_sol:
            return None
        if m.vq0 > 0:
            mult = (curve.virtual_quote_reserves / m.vq0) ** 2
            if mult < G("MIN_MULT") or mult > G("MAX_MULT"):
                return None
        else:
            mult = 1.0
        self._decay(m, slot)
        gross = m.flow_buy + m.flow_sell
        if gross <= 0:
            return None
        buy_share = m.flow_buy / gross
        if buy_share < G("MIN_BUY_SHARE"):
            return None
        # decayed net inflow, normalised to a per-slot rate over real reserve
        velocity = (m.flow_net / FLOW_HALFLIFE) / real if real else 0.0
        if velocity < G("MIN_VELOCITY"):
            return None
        # reserve growth over the recent window confirms the flow reading
        growth = 0.0
        if len(m.hist) >= 2:
            old_slot, old_real = m.hist[0]
            span = max(slot - old_slot, 1)
            growth = (real - old_real) / span / real
        if growth < 0:
            return None
        # recent-tape gates: net inflow, breadth, price path, acceleration
        tw = G("TAPE_WINDOW")
        tape = [t for t in m.tape if slot - t[0] <= tw]
        if tape:
            net = sum(t[2] if t[1] else -t[2] for t in tape)
            if net < G("MIN_TAPE_NET"):
                return None
            if len({t[3] for t in tape if t[1]}) < G("MIN_TAPE_BUYERS"):
                return None
            prices = [t[4] for t in tape if t[4] > 0]
            if prices:
                up = prices[-1] / prices[0] - 1.0 if prices[0] else 0.0
                if up < G("MIN_PRICE_UP") or up > G("MAX_PRICE_UP"):
                    return None
                if prices[-1] < G("NEAR_HIGH") * max(prices):
                    return None
            mid = slot - tw / 2.0
            older = sum(t[2] if t[1] else -t[2] for t in tape if t[0] <= mid)
            newer = sum(t[2] if t[1] else -t[2] for t in tape if t[0] > mid)
            if older > 0 and newer < G("MIN_ACCEL") * older:
                return None
        breadth = min(len(m.buyers) / 80.0, 1.0)
        score = velocity * 100.0 + buy_share + breadth + growth * 50.0
        score += 0.15 * math.log(max(mult, 1.0))
        return score, velocity

    @staticmethod
    def _p(seat, key):
        if seat is not None and seat.book and key in seat.book:
            return seat.book[key]
        return globals()[key]

    # -- main callback ------------------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        if self.start_slot is None:
            self.start_slot = slot
        touched = self._ingest(batch)
        # refresh pending bookkeeping from fills
        for f in batch["fills"]:
            if f["side"] == "buy":
                self.pending_buy.pop(f["mint"], None)
                if f["status"] == "filled":
                    self.traded.add(f["mint"])
                    if f["mint"] not in self.seats:
                        self.seats[f["mint"]] = Seat(slot)
                    seat = self.seats[f["mint"]]
                    if not seat.counted:
                        seat.counted = True
                        m = self.mints.get(f["mint"])
                        if m is not None:
                            m.entries += 1
            else:
                self.pending_sell.pop(f["mint"], None)
        # drop seats that no longer hold tokens and have nothing pending
        for mint in list(self.seats):
            if mint not in state.positions and mint not in self.pending_buy:
                del self.seats[mint]

        caps = state.hello["caps"]
        max_orders = caps["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()
        equity = self._equity(state)
        orders = []

        # ---- exits first: they free seats and cash for rotation ----
        for mint in sorted(self.seats):
            if len(orders) >= max_orders:
                break
            pos = state.positions.get(mint)
            if pos is None or mint in self.pending_sell:
                continue
            m = self.mints.get(mint)
            seat = self.seats[mint]
            P = lambda k, seat=seat: self._p(seat, k)  # noqa: E731
            value = self._mark_value(state, mint) * 0.9875
            cost = max(pos.cost_lamports, 1)
            ratio = value / cost
            seat.peak_value = max(seat.peak_value, value)
            seat.peak_ratio = max(seat.peak_ratio, ratio)
            curve = state.curves.get(mint)
            if (
                ratio >= P("SKIM_RATIO")
                and slot - seat.last_skim_slot >= P("SKIM_COOLDOWN")
                and len(orders) < max_orders
            ):
                sell_tokens = int(pos.token_amount * P("SKIM_FRAC"))
                if sell_tokens > 0:
                    orders.append({
                        "side": "sell", "mint": mint,
                        "token_amount": sell_tokens,
                        "max_slippage_bps": P("SELL_SLIPPAGE_BPS"),
                    })
                    seat.last_skim_slot = slot
                    self.pending_sell[mint] = slot
                    free -= tx
                    continue
            reason = None
            if curve is not None and curve.complete:
                reason = "complete"
            elif ratio <= P("STOP_LOSS") and slot - seat.entry_slot > 40:
                reason = "stop"
            elif ratio >= P("TP_RATIO"):
                reason = "tp"
            elif curve is not None and curve.real_quote_reserves >= P("GRAD_EXIT_REAL"):
                reason = "graduation"
            elif (
                seat.peak_ratio >= P("TRAIL_ARM")
                and ratio <= seat.peak_ratio * (1.0 - P("TRAIL_DROP"))
            ):
                reason = "trail"
            elif m is not None and slot - m.last_trade_slot > P("STALE_SLOTS"):
                reason = "stale"
            elif slot - seat.entry_slot > MAX_HOLD_SLOTS:
                reason = "age"
            elif slot - seat.entry_slot > P("ROTATE_SLOTS") and seat.peak_ratio < P("ROTATE_PEAK"):
                reason = "rotate"
            elif slot - seat.entry_slot > 2200 and ratio < 1.6:
                reason = "rotate"
            elif m is not None:
                self._decay(m, slot)
                gross = m.flow_buy + m.flow_sell
                if (
                    gross > 0
                    and m.flow_sell / gross > P("FLOW_EXIT_SHARE")
                    and slot - seat.entry_slot > 120
                    and ratio < P("FLOW_EXIT_RATIO")
                ):
                    reason = "flow"
                if m.creator_sold and ratio < P("CREATOR_EXIT_RATIO"):
                    reason = "creator"
            if reason:
                orders.append({
                    "side": "sell", "mint": mint,
                    "token_amount": pos.token_amount,
                    "max_slippage_bps": P("SELL_SLIPPAGE_BPS"),
                })
                self.pending_sell[mint] = slot
                if m is not None:
                    m.last_exit_slot = slot
                    if ratio < 0.8:
                        m.blacklisted = True
                free -= tx

        # ---- pyramid adds on held seats still passing the gates ----
        committed = state.committed_position_count()
        for mint in sorted(self.seats):
            if len(orders) >= max_orders:
                break
            if mint in self.pending_sell:
                continue
            seat = self.seats[mint]
            P = lambda k, seat=seat: self._p(seat, k)  # noqa: E731
            if slot - seat.last_add_slot < P("ADD_COOLDOWN"):
                continue
            pos = state.positions.get(mint)
            held_cost = pos.cost_lamports if pos else 0
            # Winner-scaled target: a seat only earns a large equity share
            # after its mark has proven the curve is a runner.  Cost basis
            # (not mark value) is compared with the target, so appreciation
            # alone never triggers more buying.
            if pos and pos.cost_lamports > 0:
                ratio = self._mark_value(state, mint) * 0.9875 / pos.cost_lamports
            else:
                ratio = 1.0
            if ratio >= 5.0:
                frac = P("SEAT_FRAC")
            elif ratio >= 3.0:
                frac = P("TIER3_FRAC")
            elif ratio >= 1.8:
                frac = P("TIER2_FRAC")
            elif ratio >= 1.25:
                frac = P("TIER1_FRAC")
            elif ratio >= 0.92:
                frac = P("PROBE_FRAC")
            else:
                continue
            target = (P("PROBE_FRAC") + (frac - P("PROBE_FRAC")) * P("ADD_SCALE")) * equity if frac > P("PROBE_FRAC") else frac * equity
            if held_cost >= target:
                continue
            m = self.mints.get(mint)
            curve = state.curves.get(mint)
            if m is None or curve is None or curve.complete or m.complete:
                continue
            if curve.real_quote_reserves > P("GRAD_EXIT_REAL"):
                continue
            self._decay(m, slot)
            gross = m.flow_buy + m.flow_sell
            if gross <= 0 or m.flow_buy / gross < 0.52:
                continue
            if m.flow_net <= 0 and ratio < 1.8:
                continue
            cap = state.max_buy_lamports(mint)
            amount = int(min(cap * P("CAP_FRAC"), target - held_cost,
                             P("MAX_BUY_FRAC_EQUITY") * equity, free - tx))
            if amount < P("MIN_BUY"):
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": P("BUY_SLIPPAGE_BPS"),
            })
            seat.last_add_slot = slot
            seat.adds += 1
            self.pending_buy[mint] = slot
            free -= amount + tx

        # ---- new entries from this batch's touched mints ----
        free_seats = caps["max_open_positions"] - committed
        if free_seats > 0 and len(orders) < max_orders:
            candidates = []
            seen = set()
            books = BOOKS if BOOKS else [None]
            book_seats = [0] * len(books)
            for seat in self.seats.values():
                if seat.book is not None:
                    for i, b in enumerate(books):
                        if seat.book is b:
                            book_seats[i] += 1
            for mint in touched:
                if mint in seen or mint in self.seats:
                    continue
                if mint in state.positions or mint in self.pending_buy:
                    continue
                seen.add(mint)
                best = None
                for i, book in enumerate(books):
                    if book is not None and book_seats[i] >= book.get("MAX_SEATS", 5):
                        continue
                    scored = self._score(state, mint, slot, book)
                    if scored is None:
                        continue
                    score_min = book.get("SCORE_MIN", SCORE_MIN) if book else SCORE_MIN
                    if scored[0] < score_min:
                        continue
                    if best is None or scored[0] > best[0]:
                        best = (scored[0], i)
                if best is not None:
                    m = self.mints[mint]
                    if m.first_pass_slot is None:
                        m.first_pass_slot = slot
                    if slot - m.first_pass_slot >= CONFIRM_SLOTS:
                        candidates.append((best[0], mint, best[1]))
                else:
                    self.mints[mint].first_pass_slot = None
            candidates.sort(key=lambda x: (-x[0], x[1]))
            for score, mint, book_idx in candidates:
                if free_seats <= 0 or len(orders) >= max_orders:
                    break
                book = books[book_idx]
                if book is not None and book_seats[book_idx] >= book.get("MAX_SEATS", 5):
                    continue
                G = lambda k, book=book: book[k] if book and k in book else globals()[k]  # noqa: E731
                cap = state.max_buy_lamports(mint)
                target = G("PROBE_FRAC") * equity
                amount = int(min(cap * G("CAP_FRAC"), target,
                                 G("MAX_BUY_FRAC_EQUITY") * equity, free - tx))
                if amount < G("MIN_BUY"):
                    continue
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": G("BUY_SLIPPAGE_BPS"),
                })
                self.seats[mint] = Seat(slot)
                self.seats[mint].book = book
                self.seats[mint].last_add_slot = slot
                book_seats[book_idx] += 1
                self.pending_buy[mint] = slot
                free -= amount + tx
                free_seats -= 1
        return orders


STRATEGY = Strategy()


def on_batch(state, batch):
    return STRATEGY.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
