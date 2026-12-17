"""Second-Wave Breakout: a deterministic pump.fun paper-trading bot.

Protocol: agent-fun/replay/v2. The harness sends one hello line, then batch
lines (each batch carries the events of one slot, plus fills, marks and the
account), and expects exactly one reply per batch echoing its seq, with an
orders array. Orders decided on a batch fill two slots later, so every
decision is made knowing the fill price will have moved; the buy slippage
allowance is wide enough to accept that move on a violent breakout but not
so wide that we chase a coin that already doubled during the latency.

Strategy, from studying the kit dev window in 6-hour slices (the final
window is 6 hours, so aggregate 24-hour numbers flatter rare signals):

1. Main entries are violent breakouts on already-deep curves: real reserves
   between 20 and 85 SOL and price up at least 65% over the last 90 slots.
   Buying a coin merely for crossing a reserve level, or a mild 30% lift,
   lost money in every slice once curve fees (about 1.25% each way) and the
   2-slot fill latency were counted. A coin may be re-entered after an exit
   if it breaks out again: second waves of the same coin were a large share
   of the profit, so there is no per-coin ban, only the fresh signal.
2. Filler entries exist for the guardrail (a round trip of at least
   0.01 SOL on at least 20 distinct coins). Main breakouts alone touch only
   about 10-20 distinct coins in 6 hours, so after the opening stretch the
   bot takes small 0.06 SOL tickets on mild momentum (real reserves
   8-70 SOL, price up 5-65% over 90 slots, positive net inflow, at least
   three distinct buyers) on coins it has never traded, until 24 distinct
   coins are covered. Filler exits are tighter and faster so they rarely
   block a position slot when a real breakout arrives.

Exits are mechanical: bank at +25%, stop at -18%, a trailing exit that arms
at +18% and leaves on a 19% fall from the peak, a stale exit when a coin
stops trading, and a time stop. Position count never exceeds the harness
cap of five, and every buy respects the 1%-of-real-reserve size cap.

No network, no clock, no randomness: the same window always produces the
same orders.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- main breakout parameters ---
MOM_REAL_LO = 20.0        # SOL of real reserves before a breakout counts
MOM_REAL_HI = 85.0        # above this the easy multiple is mostly gone
MOM_LIFT = 1.65           # price multiple over the lookback window
MOM_WINDOW = 90           # slots of lookback (~20 seconds of chain time)
MOM_TICKET = 0.85         # SOL; the 1% reserve cap usually binds first
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 2500
TAKE_PROFIT = 1.25
STOP_LOSS = 0.82
TRAIL_ARM = 1.18
TRAIL_DROP = 0.81
MAX_HOLD_SLOTS = 900
STALE_SLOTS = 300

# --- filler parameters (guardrail coverage) ---
FILL_TARGET_MINTS = 24    # distinct coins to cover, buffer over the 20 bar
FILL_AFTER_SLOTS = 30000  # start filling after this much elapsed chain time
FILL_EARLY_SLOTS = 18000  # ...or earlier if coverage is far behind pace
FILL_EARLY_MAX_MINTS = 6
FILL_REAL_LO = 8.0
FILL_REAL_HI = 70.0
FILL_LIFT_LO = 1.05
FILL_LIFT_HI = 1.65
FILL_MIN_INFLOW = 0.5     # SOL net inflow over the window
FILL_MIN_BUYERS = 3
FILL_TICKET = 0.06
FILL_TAKE_PROFIT = 1.15
FILL_STOP_LOSS = 0.90
FILL_MAX_HOLD_SLOTS = 600

MIN_TICKET = 0.03         # never send dust; also keeps round trips counting


class Coin:
    __slots__ = ("born", "hist", "flows", "last_trade", "complete")

    def __init__(self, slot):
        self.born = slot
        self.hist = deque()    # (slot, price) one entry per slot
        self.flows = deque()   # (slot, signed SOL, user)
        self.last_trade = slot
        self.complete = False


coins = {}
positions = {}      # mint -> dict(entry, peak, open_slot, family)
pending_side = {}   # mint -> "buy"/"sell" awaiting a fill
order_family = {}   # client_id -> (mint, family)
traded_mints = set()  # mints with a filled buy of at least 0.01 SOL
# Our own footprint on each curve, in lamports of quote. The harness sizes
# the 1% buy cap off reserves including our earlier trades, so after we
# sell out of a coin the effective reserve is lower than the raw event
# reserve; sizing off the raw number gets re-entries rejected.
own_offset_q = {}
first_slot = None


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def price_ago(coin, target_slot):
    base = None
    for slot, price in coin.hist:
        if slot <= target_slot:
            base = price
        else:
            break
    return base


def window_flow(coin, since_slot):
    inflow = 0.0
    buyers = set()
    for slot, signed, user in coin.flows:
        if slot >= since_slot:
            inflow += signed
            if signed > 0:
                buyers.add(user)
    return inflow, len(buyers)


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    elapsed = slot - first_slot

    # Fold fills: remember which family each filled buy belonged to, and
    # anchor the entry price at the curve price when the fill is reported.
    for fill in batch["fills"]:
        mint_family = order_family.pop(fill["client_id"], None)
        if mint_family is None:
            continue
        mint, family = mint_family
        if pending_side.get(mint) is not None:
            del pending_side[mint]
        if fill["status"] == "filled" and fill["side"] == "buy":
            # quote paid includes ~1.25% curve fees; the rest entered reserves
            own_offset_q[mint] = own_offset_q.get(mint, 0.0) \
                + int(fill["quote_lamports"]) / 1.0125
            if int(fill["quote_lamports"]) >= SOL // 100:
                traded_mints.add(mint)
            price = curve_price(state.curves.get(mint))
            if mint in positions:
                positions[mint]["family"] = family
            elif price > 0:
                positions[mint] = {
                    "entry": price, "peak": price,
                    "open_slot": slot, "family": family,
                }
        elif fill["status"] == "filled" and fill["side"] == "sell":
            # proceeds are net of ~1.25% fees; the gross left the reserves
            own_offset_q[mint] = own_offset_q.get(mint, 0.0) \
                - int(fill["quote_lamports"]) / 0.9875
            positions.pop(mint, None)

    # Fold events into per-coin history, in the order the batch carries them.
    touched = []
    touched_set = set()
    for event in batch["events"]:
        mint = event["mint"]
        kind = event["event"]
        if kind == "CreateEvent":
            coin = Coin(slot)
            coins[mint] = coin
            coin.hist.append((slot, curve_price(state.curves.get(mint))))
        elif kind == "TradeEvent":
            coin = coins.get(mint)
            if coin is None:
                coin = Coin(slot)
                coins[mint] = coin
            coin.last_trade = slot
            amount = int(event["sol_amount"]) / SOL
            coin.flows.append((slot, amount if event["is_buy"] else -amount,
                               event["user"]))
            while coin.flows and coin.flows[0][0] < slot - 600:
                coin.flows.popleft()
            price = curve_price(state.curves.get(mint))
            if coin.hist and coin.hist[-1][0] == slot:
                coin.hist[-1] = (slot, price)
            else:
                coin.hist.append((slot, price))
                while len(coin.hist) > 2 and coin.hist[1][0] < slot - 1200:
                    coin.hist.popleft()
            if mint not in touched_set:
                touched.append(mint)
                touched_set.add(mint)
        else:  # CompleteEvent: the harness closes any position itself
            coin = coins.get(mint)
            if coin is not None:
                coin.complete = True
            positions.pop(mint, None)

    orders = []
    max_orders = state.hello["caps"]["max_orders_per_batch"]

    # Exits first, so a slot freed here can be reused by an entry below.
    for mint in list(positions.keys()):
        if len(orders) >= max_orders:
            break
        holding = state.positions.get(mint)
        if holding is None or mint in pending_side:
            continue
        coin = coins.get(mint)
        price = curve_price(state.curves.get(mint))
        pos = positions[mint]
        if price <= 0 or pos["entry"] <= 0:
            continue
        if price > pos["peak"]:
            pos["peak"] = price
        ratio = price / pos["entry"]
        filler = pos["family"] == "fill"
        take = FILL_TAKE_PROFIT if filler else TAKE_PROFIT
        stop = FILL_STOP_LOSS if filler else STOP_LOSS
        max_hold = FILL_MAX_HOLD_SLOTS if filler else MAX_HOLD_SLOTS
        leave = (
            ratio >= take
            or ratio <= stop
            or (pos["peak"] / pos["entry"] >= TRAIL_ARM
                and price <= pos["peak"] * TRAIL_DROP)
            or slot - pos["open_slot"] >= max_hold
            or (coin is not None and slot - coin.last_trade >= STALE_SLOTS
                and ratio < 1.05)
        )
        if leave:
            client_id = state.client_id()
            orders.append({
                "side": "sell", "client_id": client_id, "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            order_family[client_id] = (mint, pos["family"])
            pending_side[mint] = "sell"

    # Entries, in the order coins traded this slot (first come, first served;
    # ranking by heat would systematically buy tops).
    open_count = state.committed_position_count()
    free_cash = state.free_cash_lamports()
    tx_fee = state.tx_fee_lamports()
    distinct = len(traded_mints | set(positions.keys()))
    filling = distinct < FILL_TARGET_MINTS and (
        elapsed >= FILL_AFTER_SLOTS
        or (elapsed >= FILL_EARLY_SLOTS and distinct <= FILL_EARLY_MAX_MINTS)
    )
    for mint in touched:
        if len(orders) >= max_orders or open_count >= 5:
            break
        if mint in positions or mint in pending_side:
            continue
        coin = coins[mint]
        curve = state.curves.get(mint)
        if coin.complete or curve is None or curve.complete:
            continue
        real_sol = curve.real_quote_reserves / SOL
        price = curve_price(curve)
        if price <= 0:
            continue
        base = price_ago(coin, slot - MOM_WINDOW)
        lift = price / base if base else 0.0

        family = None
        ticket = MOM_TICKET
        if MOM_REAL_LO <= real_sol <= MOM_REAL_HI and lift >= MOM_LIFT:
            family = "mom"
        elif filling and mint not in traded_mints:
            if FILL_REAL_LO <= real_sol <= FILL_REAL_HI \
                    and FILL_LIFT_LO <= lift <= FILL_LIFT_HI:
                inflow, buyers = window_flow(coin, slot - MOM_WINDOW)
                if inflow >= FILL_MIN_INFLOW and buyers >= FILL_MIN_BUYERS:
                    family = "fill"
                    ticket = FILL_TICKET
        if family is None:
            continue
        effective_real = curve.real_quote_reserves + own_offset_q.get(mint, 0.0)
        cap = int(effective_real * 0.01 * 0.98)  # 1% cap, small safety margin
        amount = min(int(ticket * SOL), cap)
        if amount < int(MIN_TICKET * SOL):
            continue
        if free_cash < amount + tx_fee:
            continue
        client_id = state.client_id()
        orders.append({
            "side": "buy", "client_id": client_id, "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        order_family[client_id] = (mint, family)
        pending_side[mint] = "buy"
        free_cash -= amount + tx_fee
        open_count += 1
        if family == "fill":
            distinct += 1
            filling = distinct < FILL_TARGET_MINTS

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
