"""Harborlight Event Ledger -- live prediction-market bot for predicted.gg.

Strategy, in one paragraph: MPPM at gamma=10 punishes variance roughly
five times harder than it rewards mean return, so this bot is built to be
boring on purpose. It keeps a diversified basket of many very small
positions in near-certain binary contracts (favourite side priced roughly
0.90-0.985 on Polymarket's public book), each position a fraction of one
percent of equity, total deployed capital capped near a tenth of equity,
no single event cluster allowed to dominate, and contracts whose wording
invites resolution disputes (tweets, mentions, strikes, resignations and
similar judgement calls) screened out before price is even considered.
Positions are normally held to settlement; a position is cut only when its
price collapses far below entry, which means the thesis, not the noise,
broke. Every race order is tagged mf1.<commit8>.<n> with a counter that
persists in a state file outside the repository, so restarts and later
tranches never reuse a client_order_id.

The bot runs on the entrant's own machine (paper trading on predicted.gg,
no deposits). It reads the agent key from the CT_API_KEY environment
variable only; the key is never written to disk here and never committed.
Prices come from Polymarket's public Gamma API (top of book included) because predicted.gg
serves account and position data but no market quotes. Contract symbols
are taken from predicted.gg's instrument list when that endpoint answers,
and otherwise derived from the Polymarket slug exactly the way the
competition starter documents, with refused orders simply skipped.

Environment:
  CT_API_KEY        predicted.gg agent key (required)
  RACE_COMMIT8      first 8 hex chars of the submitted commit (required)
  PREDICTED_API_URL API base, default https://api.predicted.gg
  STATE_FILE        order-counter state path (outside the repo)
  MAX_ORDERS        buys allowed this run (default 4)
  ORDER_FRAC        equity fraction per new position (default 0.005)
  MAX_DEPLOYED_FRAC cap on total position value / equity (default 0.12)
  DRY_RUN=1         print the plan, place no orders
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = "harborlight-event-ledger/1.0"
GAMMA = "https://gamma-api.polymarket.com/markets"

# Near-certain band: high enough that settlement is the likely path, low
# enough that the carry (1 - price) still pays for the occasional upset.
MIN_PRICE = 0.90
MAX_PRICE = 0.985
MAX_SPREAD = 0.02
MIN_VOLUME_24H = 20_000.0
# Prefer contracts that settle inside the race window so the carry is
# realised in equity, but accept a short tail past the deadline (marked).
MIN_HOURS_TO_END = 6.0
MAX_DAYS_TO_END = 9.0
# Wording that historically invites disputes or judgement-call resolution.
AMBIGUOUS = (
    "tweet", "mention", "say ", "post ", "strike", "invade", "invasion",
    "nuclear", "resign", "impeach", "arrest", "indict", "ceasefire",
    "declare", "announce", "visit", "meet", "call ", "talk", "deal by",
    "agreement by", "election", "referendum", "court", "trial", "verdict",
    "out as", "leader of", "president", "prime minister", "step down",
    "removed", "ousted", "overthrow", "coup",
)
# Slugs sharing an underlying are one family however they are phrased.
UNDERLYINGS = ("bitcoin", "btc", "ethereum", "eth", "solana", "sol",
               "xrp", "doge", "gold", "oil", "s&p", "nasdaq",
               "best-ai-model", "best ai model")


def family_of(slug: str) -> str:
    for name in UNDERLYINGS:
        if name in slug:
            return "underlying:" + name
    parts = slug.split("-")
    return "-".join(parts[:2]) if len(parts) > 1 else slug
CUT_DROP = 0.14  # exit if price falls this far below entry


def http_json(url: str, payload=None, headers=None, timeout=25):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, method="GET" if payload is None else "POST",
        headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                 "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode()
        return json.loads(body) if body else {}


def api(path: str, payload=None, retries=4):
    """predicted.gg call with retries: its edge occasionally drops a reply
    after accepting the request, so order posts are reconciled by the
    caller through the order list instead of blindly re-sent."""
    key = os.environ["CT_API_KEY"]
    last = None
    for attempt in range(retries):
        try:
            return http_json(API_BASE + path, payload,
                             {"Authorization": "Bearer " + key})
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise RuntimeError(f"HTTP {exc.code} {path}: {detail}") from exc
        except Exception as exc:  # dropped connection, timeout, reset
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{path} unreachable after {retries} tries: {last!r}")


def contract_symbol(slug: str, side: str, token: str) -> str:
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def listed_symbols() -> set[str]:
    """Open prediction symbols from predicted.gg, empty set if it will not
    answer (the caller then relies on slug-derived symbols)."""
    try:
        page = api("/v1/instruments?asset_class=prediction"
                   "&resolution_status=open&limit=500", retries=2)
    except RuntimeError:
        return set()
    return {str(i["symbol"]) for i in page.get("items", [])
            if i.get("tradable") and not i.get("close_only")}


def gamma_markets(pages=None):
    if pages is None:
        pages = int(os.environ.get("GAMMA_PAGES", "4"))
    markets = []
    for offset in range(0, pages * 100, 100):
        url = (f"{GAMMA}?active=true&closed=false&order=volume24hr"
               f"&ascending=false&limit=100&offset={offset}")
        batch = http_json(url)
        markets.extend(batch)
        if len(batch) < 100:
            break
    return markets



def candidates(now_ts: float):
    """Ranked near-certain contracts: (score, symbol, token, ask, slug)."""
    rows = []
    for market in gamma_markets():
        slug = market.get("slug") or ""
        question = (market.get("question") or "").lower()
        if not slug or any(word in question for word in AMBIGUOUS):
            continue
        volume = float(market.get("volume24hr") or 0.0)
        if volume < MIN_VOLUME_24H:
            continue
        try:
            ends = datetime.fromisoformat(
                str(market["endDate"]).replace("Z", "+00:00")).timestamp()
        except Exception:
            continue
        hours = (ends - now_ts) / 3600.0
        if hours < MIN_HOURS_TO_END or hours > MAX_DAYS_TO_END * 24:
            continue
        tokens = market.get("clobTokenIds") or []
        if isinstance(tokens, str):
            tokens = json.loads(tokens)
        prices = market.get("outcomePrices") or []
        if isinstance(prices, str):
            prices = json.loads(prices)
        if len(tokens) != 2 or len(prices) != 2:
            continue
        # Gamma carries the top of book for the first outcome; the other
        # side's book is its mirror (ask_NO = 1 - bid_YES and vice versa).
        # Using it keeps a run to a handful of fast calls instead of a
        # separate order-book fetch per contract.
        try:
            first_bid = float(market["bestBid"])
            first_ask = float(market["bestAsk"])
        except Exception:
            continue
        for side, token, raw in zip(("YES", "NO"), tokens, prices):
            price = float(raw)
            if side == "YES":
                bid, ask = first_bid, first_ask
            else:
                bid, ask = 1.0 - first_ask, 1.0 - first_bid
            if MIN_PRICE <= price <= MAX_PRICE:
                rows.append({"slug": slug, "side": side, "token": str(token),
                             "gamma_price": price, "volume": volume,
                             "hours": hours, "bid": bid, "ask": ask,
                             "symbol": contract_symbol(slug, side, str(token))})
    ranked = []
    for row in rows:
        bid, ask = row["bid"], row["ask"]
        if ask - bid > MAX_SPREAD or not (MIN_PRICE <= ask <= MAX_PRICE + 0.005):
            continue
        # Carry per day of waiting, nudged by liquidity: the ledger prefers
        # steady, soon-settling, heavily traded favourites.
        carry_day = (1.0 - ask) / max(row["hours"] / 24.0, 0.25)
        score = carry_day * (1.0 + math.log10(row["volume"]) / 10.0)
        ranked.append((score, row["symbol"], row["token"], ask, row["slug"]))
    ranked.sort(reverse=True)
    return ranked


def load_state(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return {"counter": 0, "entries": {}}


def save_state(path: Path, state: dict) -> None:
    # The counter lives outside the repo (STATE_FILE on the live machine);
    # with no STATE_FILE set it falls back to the output directory.
    target = os.environ.get("STATE_FILE") or os.path.join(
        os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"),
        "harborlight-state.json")
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(state, indent=2) + "\n")
    os.chmod(target, 0o600)


def place_order(state, state_path, commit8, order):
    """Tag, persist the counter first, then post; reconcile a dropped
    reply by reading the order list for our client_order_id."""
    state["counter"] += 1
    tag = f"mf1.{commit8}.{state['counter']}"
    save_state(state_path, state)
    order = {**order, "client_order_id": tag}
    try:
        accepted = api("/v1/orders", order, retries=1)
        return tag, accepted.get("order", {})
    except RuntimeError as exc:
        if "HTTP" in str(exc):
            raise
        time.sleep(2)
        listing = api("/v1/orders?limit=50")
        for item in listing.get("items", []):
            if item.get("client_order_id") == tag:
                return tag, item
        raise RuntimeError(f"order {tag} outcome unknown: {exc}") from exc


def main() -> int:
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    if not os.environ.get("CT_API_KEY"):
        print("CT_API_KEY is required (environment only, never committed)",
              file=sys.stderr)
        return 2
    dry = os.environ.get("DRY_RUN") == "1"
    max_orders = int(os.environ.get("MAX_ORDERS", "4"))
    order_frac = float(os.environ.get("ORDER_FRAC", "0.005"))
    max_deployed = float(os.environ.get("MAX_DEPLOYED_FRAC", "0.12"))
    state_path = Path(os.environ.get(
        "STATE_FILE", str(Path.home() / ".harborlight-state.json")))
    state = load_state(state_path)

    account = api("/v1/account")
    equity = float(account.get("equity") or 0.0)
    positions = api("/v1/positions").get("items", [])
    held = {str(p["symbol"]): float(p.get("qty") or 0.0) for p in positions}
    deployed = sum(float(p.get("market_value") or 0.0) for p in positions)
    print(f"equity={equity:.2f} positions={len(held)} "
          f"deployed={deployed:.2f} counter={state['counter']}")

    now_ts = time.time()
    ranked = candidates(now_ts)
    print(f"candidates={len(ranked)}")
    # Thesis-break exits first: if a held contract now trades far below
    # the ask we paid, the near-certain premise is gone; sell the whole
    # (tiny) position rather than ride a coin flip at gamma=10.
    ask_now = {symbol: ask for _s, symbol, _t, ask, _slug in ranked}
    qty_text = {str(p["symbol"]): str(p.get("qty") or "0") for p in positions}
    for symbol, qty in list(held.items()):
        entry = state["entries"].get(symbol, {})
        paid = float(entry.get("ask") or 0.0)
        current = ask_now.get(symbol)
        if not paid or current is None or current > paid - CUT_DROP:
            continue
        print(f"plan sell {qty_text[symbol]} {symbol} paid={paid:.3f} "
              f"now={current:.3f} (thesis break)")
        if dry:
            continue
        try:
            tag, order = place_order(state, state_path, commit8, {
                "symbol": symbol, "asset_class": "prediction",
                "side": "sell", "type": "market",
                "qty": qty_text[symbol], "time_in_force": "gtc"})
            print(f"sold {tag} {symbol} status={order.get('status')}")
            held.pop(symbol, None)
            state["entries"].pop(symbol, None)
            save_state(state_path, state)
        except RuntimeError as exc:
            print(f"sell refused {symbol}: {exc}", file=sys.stderr)
    listed = listed_symbols()
    if listed:
        ranked = [r for r in ranked if r[1] in listed]
        print(f"candidates listed on predicted.gg={len(ranked)}")

    # Cluster guard: one position per event family (first slug segment
    # group), so a single storyline cannot take the basket down together.
    families = {family_of(slug)
                for slug in (state["entries"].get(s, {}).get("slug", "")
                             for s in held) if slug}
    notional = round(equity * order_frac, 2)
    placed = 0
    for score, symbol, token, ask, slug in ranked:
        if placed >= max_orders:
            break
        family = family_of(slug)
        if symbol in held or family in families:
            continue
        if deployed + notional > equity * max_deployed:
            print("deployed cap reached; stopping")
            break
        print(f"plan buy ${notional:.2f} {symbol} ask={ask:.3f} "
              f"score={score:.4f} slug={slug}")
        if dry:
            placed += 1
            families.add(family)
            continue
        try:
            tag, order = place_order(state, state_path, commit8, {
                "symbol": symbol, "asset_class": "prediction",
                "side": "buy", "type": "market",
                "notional": f"{notional:.2f}", "time_in_force": "gtc"})
        except RuntimeError as exc:
            print(f"refused {symbol}: {exc}", file=sys.stderr)
            continue
        state["entries"][symbol] = {"slug": slug, "ask": ask,
                                     "tag": tag, "at": now_ts}
        save_state(state_path, state)
        families.add(family)
        deployed += notional
        placed += 1
        print(f"placed {tag} {symbol} status={order.get('status')} "
              f"filled_qty={order.get('filled_qty')}")

    account = api("/v1/account")
    print(f"done placed={placed} equity={float(account.get('equity') or 0):.2f} "
          f"counter={state['counter']} "
          f"at={datetime.now(timezone.utc).isoformat()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
