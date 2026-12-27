"""Low Tide Perps - a deliberately quiet crypto perpetuals bot.

Built for the make.fun predicted-perps-week-01 race on predicted.gg
(paper markets, seven days, 24/7). Ranking is MPPM at gamma = 10 over
daily splits, which punishes variance far more than it rewards raw
return, and a single liquidation scores the explicit floor. So this
bot trades like the tide going out: small, slow, and hard to drown.

Sizing, in one paragraph: gross notional is capped at 24% of equity
(BTC 12%, ETH 8%, SOL 4% at most), so effective leverage stays well
under 1x even though the venue allows 5x, and no single order can
approach the 25%-of-equity order rule. Each leg's target is scaled by
an hourly trend vote (24h return, 72h return, price vs its 72h mean)
and shrunk when realised volatility is high. Strong uptrends deploy
the full leg, a flat tape still holds a quarter-size probe long, and
downtrends flip to a short of at most half the leg cap. The first
deployment is tranched (at most a quarter of a leg per 10-minute
cycle), which also clears the >=10 window-fills gate early without
one big print. After that, a two-hour per-symbol cooldown plus a
rebalance band keep fees and churn down; only risk exits ignore the
cooldown.

Risk exits, also in one paragraph: a leg closes on a 2.2% adverse move
from its reference entry or a 2.8% retracement from its best price
since entry, then sits out 12 hours. If total equity draws down more
than 2% from its recorded peak, everything flattens, trading halts
for 24 hours, and the size scale halves when it resumes. The book
flattens for good shortly before the deadline so the final partial
day is cash, not variance.

Race integrity: every order is a USD perpetual
(<BASE>-PERP.HYPERLIQUID, asset_class "crypto") - never a spot coin,
so out_of_class_fills stays 0 - and carries client_order_id
mf1.<commit8>.<n> with a counter persisted outside the repo, so a
restart never reuses a tag. Targets are compared with positions
already held and only the difference is ordered, so a restart adopts
the book instead of doubling it. Sign flips pass through flat: a leg
never crosses zero in a single order.

Prices come from Hyperliquid's public info API (hourly candles for
the trend vote, allMids for the current price); predicted.gg itself
serves account and positions only. Stdlib only, paper only.

Env: CT_API_KEY or PREDICTED_CRED_FILE (JSON holding api_key;
default ~/.config/predicted-perps-week-01/cred.json), RACE_COMMIT8
(required for --live), BOT_STATE_FILE (default
~/.config/predicted-perps-week-01/state.json), RACE_END (ISO time to
flatten and stay flat; default 2027-01-02T22:30:00Z),
PREDICTED_API_URL. Modes: --dry-run (default), --live, --once.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

API_DEFAULT = "https://api.predicted.gg"
HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# Leg caps as a fraction of equity; they sum to the 24% gross cap.
LEG_CAPS = {
    "BTC-PERP.HYPERLIQUID": Decimal("0.12"),
    "ETH-PERP.HYPERLIQUID": Decimal("0.08"),
    "SOL-PERP.HYPERLIQUID": Decimal("0.04"),
}
COINS = {symbol: symbol.split("-")[0] for symbol in LEG_CAPS}

POLL_SECONDS = 600
SEED_ORDERS = 12                 # fills gate is 10; seed past it
MIN_ORDER_USD = Decimal("100")
BAND_FLOOR_USD = Decimal("200")  # ignore target gaps below the band
BAND_FRAC = Decimal("0.002")
COOLDOWN = timedelta(hours=2)    # normal orders, per symbol
STOP_COOLDOWN = timedelta(hours=12)
ENTRY_STOP = Decimal("0.022")    # adverse move from reference entry
TRAIL_STOP = Decimal("0.028")    # retracement from best price
DRAWDOWN_LIMIT = Decimal("0.02")  # equity vs recorded peak
HALT_FOR = timedelta(hours=24)
DEFAULT_RACE_END = "2027-01-02T22:30:00Z"

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")
TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.[0-9]+$")

# Trend vote (-3..+3) -> fraction of the leg cap to hold, signed.
# Zero is a quarter-size probe long, not flat: it keeps the book
# earning drift and guarantees seed fills on a directionless tape.
SCALE_BY_VOTE = {
    3: Decimal("1.00"),
    2: Decimal("0.75"),
    1: Decimal("0.45"),
    0: Decimal("0.25"),
    -1: Decimal("-0.20"),
    -2: Decimal("-0.35"),
    -3: Decimal("-0.50"),
}


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


# ------------------------------------------------------------------ state

class TideState:
    """Persistent JSON state outside the repo: tag counter, peak
    equity, halt/risk controls, and per-leg entry/extreme/cooldown."""

    def __init__(self, commit8: str, path: Path):
        if not COMMIT8_RE.match(commit8 or ""):
            raise ValueError(
                f"RACE_COMMIT8 must be 8 lowercase hex chars, got {commit8!r}")
        self.commit8 = commit8
        self.path = path
        try:
            loaded = json.loads(path.read_text())
            self.data = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self.data = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.path)

    def next_tag(self) -> str:
        seq = int(self.data.get("seq", 0)) + 1
        self.data["seq"] = seq
        self.save()  # persist before sending: a crash never reuses a tag
        return f"mf1.{self.commit8}.{seq}"

    def note_peak(self, equity: Decimal) -> Decimal:
        peak = Decimal(str(self.data.get("peak_equity", "0")))
        if equity > peak:
            peak = equity
            self.data["peak_equity"] = str(peak)
            self.save()
        return peak

    def leg(self, symbol: str) -> dict:
        legs = self.data.setdefault("legs", {})
        return legs.setdefault(symbol, {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def put(self, key, value) -> None:
        self.data[key] = value
        self.save()


def default_state_path() -> Path:
    override = os.environ.get("BOT_STATE_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return (Path.home() / ".config" / "predicted-perps-week-01"
            / "state.json")


def parse_moment(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


# ------------------------------------------------------- signal and sizing

def _sign(value: Decimal, deadband: Decimal) -> int:
    if value > deadband:
        return 1
    if value < -deadband:
        return -1
    return 0


def trend_vote(closes: list[Decimal]) -> int | None:
    """Hourly trend vote in -3..+3, or None without 73 closes.

    One vote each from the 24h return, the 72h return, and the last
    price against its 72h mean, each with a small deadband so noise
    abstains instead of flipping the book.
    """
    if len(closes) < 73 or closes[-1] <= 0:
        return None
    last = closes[-1]
    ret24 = last / closes[-25] - 1
    ret72 = last / closes[-73] - 1
    mean72 = sum(closes[-72:]) / Decimal(72)
    vs_mean = last / mean72 - 1
    return (_sign(ret24, Decimal("0.001"))
            + _sign(ret72, Decimal("0.003"))
            + _sign(vs_mean, Decimal("0.001")))


def vol_factor(closes: list[Decimal]) -> Decimal:
    """Shrink size when hourly realised volatility runs hot.

    Daily volatility at or below 3% keeps full size; above that the
    factor falls as 0.03 / daily_vol, floored at 0.4 so a wild tape
    trades small rather than not at all.
    """
    if len(closes) < 25:
        return Decimal("1")
    window = closes[-73:] if len(closes) >= 73 else closes
    returns = []
    for prev, cur in zip(window, window[1:]):
        if prev > 0 and cur > 0:
            returns.append(math.log(float(cur / prev)))
    if len(returns) < 12:
        return Decimal("1")
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / len(returns)
    daily_vol = math.sqrt(var) * math.sqrt(24)
    if daily_vol <= 0.03:
        return Decimal("1")
    return max(Decimal("0.4"),
               Decimal(str(round(0.03 / daily_vol, 4))))


def leg_target(equity: Decimal, symbol: str, vote: int | None,
               vol: Decimal, risk_scale: Decimal) -> Decimal:
    """Signed target notional for one leg. No vote yet means flat:
    the bot never guesses a direction it has not measured."""
    if vote is None or equity <= 0:
        return Decimal("0")
    scale = SCALE_BY_VOTE[max(-3, min(3, vote))]
    target = equity * LEG_CAPS[symbol] * scale * vol * risk_scale
    return target.quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def clip_transition(current: Decimal, target: Decimal) -> Decimal:
    """Never cross zero in one order: a sign flip first goes flat,
    and the opposite side is considered on a later cycle."""
    if current > 0 and target < 0:
        return Decimal("0")
    if current < 0 and target > 0:
        return Decimal("0")
    return target


def step_cap(equity: Decimal, symbol: str, seeding: bool) -> Decimal:
    """Largest notional one normal order may move a leg this cycle.

    A quarter of the leg cap while seeding (four tranches to full),
    half afterwards. Either way far below the venue's rule that one
    order may open or add at most 25% of equity.
    """
    frac = Decimal("0.25") if seeding else Decimal("0.5")
    return equity * LEG_CAPS[symbol] * frac


def plan_delta(current: Decimal, target: Decimal, cap_step: Decimal,
               band: Decimal) -> Decimal:
    """Signed notional to trade toward target, or 0 inside the band."""
    wanted = clip_transition(current, target) - current
    if abs(wanted) <= band:
        return Decimal("0")
    if wanted > cap_step:
        return cap_step
    if wanted < -cap_step:
        return -cap_step
    return wanted


def seeding_step(equity: Decimal, symbol: str, current: Decimal,
                 target: Decimal) -> Decimal:
    """Seed tranche size: a quarter of the remaining gap, so even a
    small target is reached in about four orders per leg (twelve
    across the book, past the fills gate), never above a quarter of
    the leg cap and never below the minimum order."""
    gap = abs(clip_transition(current, target) - current)
    quarter_gap = gap / 4
    return max(MIN_ORDER_USD,
               min(step_cap(equity, symbol, seeding=True), quarter_gap))


def should_brake(equity: Decimal, peak: Decimal,
                 braked_at_peak: Decimal | None) -> bool:
    """Drawdown brake fires once per peak: after the halt, trading
    resumes at half size instead of re-halting forever on a flat
    book whose equity cannot recover while it sits in cash."""
    if peak <= 0 or (peak - equity) / peak <= DRAWDOWN_LIMIT:
        return False
    return braked_at_peak is None or braked_at_peak < peak


def risk_exit(current: Decimal, price: Decimal,
              entry_ref: Decimal | None,
              extreme: Decimal | None) -> str | None:
    """Why a leg must close now, or None. Longs fear falls from the
    entry and from the peak; shorts fear rises from entry and trough."""
    if current == 0 or price <= 0 or not entry_ref:
        return None
    if current > 0:
        if price <= entry_ref * (1 - ENTRY_STOP):
            return "entry-stop"
        if extreme and price <= extreme * (1 - TRAIL_STOP):
            return "trailing-stop"
    else:
        if price >= entry_ref * (1 + ENTRY_STOP):
            return "entry-stop"
        if extreme and price >= extreme * (1 + TRAIL_STOP):
            return "trailing-stop"
    return None


def qty_text(qty: Decimal) -> str:
    """Decimal string for the wire: plain notation, no exponent."""
    text = format(qty.normalize(), "f")
    return text if text else "0"


def order_for_delta(symbol: str, delta: Decimal, price: Decimal,
                    current_qty: Decimal, current_notional: Decimal,
                    tag: str) -> dict:
    """Market order moving a leg by signed `delta` notional.

    Buys that open or add use notional; sells use quantity floored to
    two decimals, the venue's quantity increment (a finer quantity is
    refused with qty_increment). A full close sends the exact
    quantity held (either side), so no dust position survives a
    flatten. Perp symbols only.
    """
    if symbol not in LEG_CAPS:
        raise ValueError(f"refusing non-perp symbol {symbol!r}")
    if not TAG_RE.match(tag):
        raise ValueError(f"bad order tag {tag!r}")
    if delta == 0 or price <= 0:
        raise ValueError("delta and price must be non-zero/positive")
    base = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "crypto",
        "type": "market",
        "time_in_force": "gtc",
    }
    closing = (current_notional != 0
               and abs(delta + current_notional) < Decimal("0.01"))
    if closing and current_qty != 0:
        base["side"] = "sell" if current_qty > 0 else "buy"
        base["qty"] = qty_text(abs(current_qty))
        return base
    if delta > 0:
        base["side"] = "buy"
        base["notional"] = str(abs(delta).quantize(Decimal("0.01")))
    else:
        qty = (abs(delta) / price).quantize(Decimal("0.01"),
                                            rounding=ROUND_DOWN)
        if qty <= 0:
            raise ValueError("sell quantity rounds to zero")
        base["side"] = "sell"
        base["qty"] = qty_text(qty)
    return base


# ------------------------------------------------------------------- APIs

def http_json(method: str, url: str, payload=None, bearer=None,
              timeout: int = 30, retries: int = 0):
    """One JSON call. `retries` is only for reads (account, positions,
    public prices): connection resets are routine, but an order POST
    is never retried, because a timeout may hide an accepted order."""
    body = json.dumps(payload).encode() if payload is not None else None
    last_error = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("User-Agent", BROWSER_UA)
        req.add_header("Accept", "application/json")
        req.add_header("Content-Type", "application/json")
        if bearer:
            req.add_header("Authorization", "Bearer " + bearer)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(
                f"HTTP {err.code} {url}: {detail}") from err
        except Exception as err:  # reset, timeout, DNS: retry reads
            last_error = err
            if attempt < retries:
                time.sleep(2)
    raise last_error


class PredictedClient:
    def __init__(self, base_url: str, api_key: str):
        self.base = base_url.rstrip("/")
        self.api_key = api_key

    def account(self) -> dict:
        _, doc = http_json("GET", self.base + "/v1/account",
                           bearer=self.api_key, retries=1)
        return doc

    def positions(self) -> dict[str, Decimal]:
        """Signed quantity per symbol (negative is short)."""
        _, doc = http_json("GET", self.base + "/v1/positions",
                           bearer=self.api_key, retries=1)
        return parse_positions(doc)

    def place(self, order: dict) -> dict:
        _, doc = http_json("POST", self.base + "/v1/orders",
                           payload=order, bearer=self.api_key)
        return doc


def parse_positions(doc: dict) -> dict[str, Decimal]:
    """Signed quantity per symbol from a /v1/positions document.

    Quantity is expected signed already; if a row also carries an
    explicit side/direction saying short, the sign is forced to
    match, so a venue that reports unsigned size plus a side field
    can never make a short look like a long to the risk exits.
    """
    held = {}
    for item in doc.get("items", []):
        symbol = str(item.get("symbol", ""))
        qty = Decimal(str(item.get("qty", "0")))
        side = str(item.get("side") or item.get("direction")
                   or "").lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        elif side in ("long", "buy") and qty < 0:
            qty = -qty
        if symbol and qty != 0:
            held[symbol] = qty
    return held


def fetch_closes(coin: str, hours: int = 96) -> list[Decimal]:
    now_ms = int(time.time() * 1000)
    payload = {"type": "candleSnapshot",
               "req": {"coin": coin, "interval": "1h",
                       "startTime": now_ms - hours * 3_600_000,
                       "endTime": now_ms}}
    _, rows = http_json("POST", HYPERLIQUID_INFO, payload=payload,
                        retries=1)
    closes = []
    for row in rows or []:
        try:
            closes.append(Decimal(str(row["c"])))
        except (KeyError, ValueError):
            continue
    return closes


def fetch_mids() -> dict[str, Decimal]:
    _, doc = http_json("POST", HYPERLIQUID_INFO,
                       payload={"type": "allMids"}, retries=1)
    mids = {}
    for coin, raw in (doc or {}).items():
        try:
            price = Decimal(str(raw))
        except ValueError:
            continue
        if price > 0:
            mids[coin] = price
    return mids


def load_api_key() -> str | None:
    direct = os.environ.get("CT_API_KEY", "").strip()
    if direct:
        return direct
    cred = os.environ.get("PREDICTED_CRED_FILE", "").strip()
    path = (Path(cred).expanduser() if cred else
            Path.home() / ".config" / "predicted-perps-week-01"
            / "cred.json")
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    key = doc.get("api_key") if isinstance(doc, dict) else None
    return key.strip() if isinstance(key, str) and key.strip() else None


# ------------------------------------------------------------------- cycle

class TideBot:
    def __init__(self, client: PredictedClient | None, state: TideState,
                 race_end: datetime | None, live: bool):
        self.client = client
        self.state = state
        self.race_end = race_end
        self.live = live

    def _send(self, symbol: str, delta: Decimal, price: Decimal,
              current_qty: Decimal, current_notional: Decimal,
              why: str) -> bool:
        """Place one tagged order (or print it in dry-run)."""
        if not self.live:
            order = order_for_delta(symbol, delta, price, current_qty,
                                    current_notional,
                                    f"mf1.{self.state.commit8}.0")
            log(f"dry-run {why}: {order['side']} "
                f"{order.get('notional', order.get('qty'))} {symbol}")
            return True
        tag = self.state.next_tag()
        order = order_for_delta(symbol, delta, price, current_qty,
                                current_notional, tag)
        try:
            accepted = self.client.place(order)
        except Exception as err:  # refused orders are not fills; move on
            log(f"{symbol} order refused ({why}, {tag}): {err}")
            return False
        placed = int(self.state.get("orders_placed", 0)) + 1
        self.state.put("orders_placed", placed)
        info = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        log(f"{why}: {order['side']} "
            f"{order.get('notional', order.get('qty'))} {symbol} "
            f"tag={tag} status={info.get('status', 'accepted')} "
            f"filled_qty={info.get('filled_qty')} fees={info.get('fees')}")
        return True

    def _flatten(self, held, prices, why: str) -> None:
        for symbol in LEG_CAPS:
            qty = held.get(symbol, Decimal("0"))
            price = prices.get(symbol)
            if qty == 0 or not price:
                continue
            notional = qty * price
            if self._send(symbol, -notional, price, qty, notional, why):
                leg = self.state.leg(symbol)
                leg.pop("entry_ref", None)
                leg.pop("extreme", None)
                self.state.save()

    def cycle(self, now: datetime) -> None:
        if self.client is not None:
            account = self.client.account()
            equity = Decimal(str(account.get("equity", "0")))
            held = self.client.positions()
        else:  # dry-run without credentials: assume a fresh account
            equity, held = Decimal("100000"), {}
        if equity <= 0:
            log("equity unavailable or non-positive; cycle skipped")
            return
        peak = self.state.note_peak(equity)
        mids = fetch_mids()
        prices = {}
        closes_by_symbol = {}
        for symbol, coin in COINS.items():
            try:
                closes_by_symbol[symbol] = fetch_closes(coin)
            except Exception as err:
                # One leg's candle failure must not kill the cycle;
                # that leg simply has no vote and holds (below).
                log(f"{symbol}: candle fetch failed: {err!r}")
                closes_by_symbol[symbol] = []
            # Trade only on a live mid; a candle close can be an hour
            # stale and is used for the trend vote, never for sizing.
            price = mids.get(coin)
            if price:
                prices[symbol] = price
        gross = sum(abs(held.get(s, Decimal("0")) * prices[s])
                    for s in LEG_CAPS if s in prices)
        log(f"equity={equity:.2f} peak={peak:.2f} gross={gross:.2f} "
            f"orders_placed={self.state.get('orders_placed', 0)} "
            f"risk_scale={self.state.get('risk_scale', '1')} "
            f"held={ {s: str(q) for s, q in held.items()} }")

        # End of race: flatten and stay flat, whatever the tape says.
        if self.race_end and now >= self.race_end:
            if any(held.get(s) for s in LEG_CAPS):
                self._flatten(held, prices, "race-end flatten")
            else:
                log("race over, book flat")
            return

        # Portfolio drawdown brake.
        halt_until = parse_moment(self.state.get("halt_until"))
        braked_peak_raw = self.state.get("braked_at_peak")
        braked_peak = (Decimal(str(braked_peak_raw))
                       if braked_peak_raw else None)
        if should_brake(equity, peak, braked_peak):
            scale = max(Decimal("0.25"),
                        Decimal(str(self.state.get("risk_scale", "1")))
                        / 2)
            self.state.put("risk_scale", str(scale))
            self.state.put("braked_at_peak", str(peak))
            self.state.put("halt_until", (now + HALT_FOR).isoformat())
            log(f"drawdown brake: equity {equity:.2f} vs peak "
                f"{peak:.2f}; flatten, halt 24h, risk_scale={scale}")
            self._flatten(held, prices, "drawdown flatten")
            return
        if halt_until and now < halt_until:
            log(f"halted until {halt_until.isoformat()}; holding flat")
            return

        risk_scale = Decimal(str(self.state.get("risk_scale", "1")))
        seeding = int(self.state.get("orders_placed", 0)) < SEED_ORDERS
        band = max(BAND_FLOOR_USD, equity * BAND_FRAC)

        for symbol in LEG_CAPS:
            price = prices.get(symbol)
            if not price:
                log(f"{symbol}: no price this cycle")
                continue
            qty = held.get(symbol, Decimal("0"))
            current = qty * price
            leg = self.state.leg(symbol)

            # Track reference entry and best price for the risk exits.
            if qty != 0:
                if not leg.get("entry_ref"):
                    leg["entry_ref"] = str(price)
                extreme = Decimal(str(leg.get("extreme", price)))
                extreme = (max(extreme, price) if qty > 0
                           else min(extreme, price))
                leg["extreme"] = str(extreme)
                self.state.save()
                entry_ref = Decimal(str(leg["entry_ref"]))
                why = risk_exit(current, price, entry_ref, extreme)
                if why:
                    if self._send(symbol, -current, price, qty, current,
                                  f"{symbol} {why}"):
                        leg.pop("entry_ref", None)
                        leg.pop("extreme", None)
                        leg["cooldown_until"] = (
                            now + STOP_COOLDOWN).isoformat()
                        self.state.save()
                    continue
            else:
                leg.pop("entry_ref", None)
                leg.pop("extreme", None)

            closes = closes_by_symbol[symbol]
            vote = trend_vote(closes)
            if vote is None:
                # No measured trend: hold whatever is open (risk
                # exits above still apply) rather than treating a
                # data gap as a signal to flatten.
                log(f"{symbol}: no trend vote; holding")
                continue
            vol = vol_factor(closes)
            target = leg_target(equity, symbol, vote, vol, risk_scale)
            if seeding:
                # Tighter band while seeding so the last tranche of a
                # small target is not swallowed by the normal band.
                delta = plan_delta(
                    current, target,
                    seeding_step(equity, symbol, current, target),
                    min(band, Decimal("50")))
            else:
                delta = plan_delta(current, target,
                                   step_cap(equity, symbol, seeding),
                                   band)
            log(f"{symbol}: price={price} vote={vote} vol={vol} "
                f"current={current:.2f} target={target:.2f} "
                f"delta={delta:.2f}")
            if delta == 0 or abs(delta) < MIN_ORDER_USD:
                continue
            cooldown = parse_moment(leg.get("cooldown_until"))
            if cooldown and now < cooldown:
                log(f"{symbol}: cooling down until "
                    f"{cooldown.isoformat()}")
                continue
            last_order = parse_moment(leg.get("last_order_at"))
            if (not seeding and last_order
                    and now - last_order < COOLDOWN):
                log(f"{symbol}: inside 2h order cooldown")
                continue
            if self._send(symbol, delta, price, qty, current,
                          f"{symbol} rebalance"):
                leg["last_order_at"] = now.isoformat()
                if not leg.get("entry_ref") or current == 0:
                    leg["entry_ref"] = str(price)
                    leg["extreme"] = str(price)
                elif (current > 0) == (delta > 0):
                    # Adding to a leg: blend the reference entry by
                    # notional so the entry stop tracks the real
                    # average instead of the first tranche's price.
                    old_ref = Decimal(str(leg["entry_ref"]))
                    total = abs(current) + abs(delta)
                    blended = (old_ref * abs(current)
                               + price * abs(delta)) / total
                    leg["entry_ref"] = str(blended)
                self.state.save()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="place real paper orders (default dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan, send nothing (default)")
    parser.add_argument("--once", action="store_true",
                        help="run one cycle and exit")
    args = parser.parse_args(argv)
    live = bool(args.live and not args.dry_run)

    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if live and not COMMIT8_RE.match(commit8):
        print("RACE_COMMIT8 (8 hex chars of the submitted commit) is "
              "required for --live", file=sys.stderr)
        return 2
    if not COMMIT8_RE.match(commit8):
        commit8 = "00000000"  # dry-run placeholder tag only
    api_key = load_api_key()
    if live and not api_key:
        print("no predicted.gg API key (CT_API_KEY or cred file)",
              file=sys.stderr)
        return 2
    client = None
    if api_key:
        base = (os.environ.get("PREDICTED_API_URL", "").strip()
                or API_DEFAULT)
        client = PredictedClient(base, api_key)
    state = TideState(commit8, default_state_path())
    race_end = parse_moment(os.environ.get("RACE_END", "").strip()
                            or DEFAULT_RACE_END)
    bot = TideBot(client, state, race_end, live)
    log(f"Low Tide Perps starting: live={live} commit8={commit8} "
        f"race_end={race_end} poll={POLL_SECONDS}s "
        f"legs={','.join(LEG_CAPS)}")
    while True:
        try:
            bot.cycle(datetime.now(timezone.utc))
        except Exception as err:  # a bad cycle never kills the week
            log(f"cycle error: {err!r}")
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
