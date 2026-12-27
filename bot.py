"""Spread Capture Desk: maker spread capture on predicted.gg.

Family: MAKER SPREAD CAPTURE. Quote inside the spread on mid-priced
binary contracts (buy at bid + improvement, sell at ask - improvement),
deploy 20-25% of equity across diversified legs, flatten inventory with
discipline instead of holding directional risk to resolution.

The listed universe rarely shows the textbook setup (mid 0.35-0.65 with
spread >= 0.03), so candidates are tiered: the textbook tier first, then
wider mid bands, then fine-increment contracts whose spread still leaves
a positive capture after improving both sides. Improvement is 0.01 when
the spread allows it, else a third of the spread rounded to the tick.

Flow: `probe` posts small maker buys to measure the real fill rate,
`scale` adds tranches only where probes filled, `manage` keeps sell
quotes live and flattens stale or adversely-moved inventory, `flatten`
exits everything, `status` reports account, positions and open orders.
Every race order is tagged mf1.<commit8>.<n> with a persisted counter.

Transport is curl via subprocess (standard library only): the venue
connection drops mid-body under urllib on this network, curl retries
cleanly. The API key comes from CT_API_KEY or the gitignored
agent-secret.json beside this file; it is never printed or committed.
"""
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
GAMMA = "https://gamma-api.polymarket.com"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "bot-state.json")
COMMIT8 = os.environ.get("RACE_COMMIT8", "")

DEPLOY_PCT = float(os.environ.get("DEPLOY_PCT", "22"))
MAX_LEGS = int(os.environ.get("MAX_LEGS", "8"))
LEG_CAP_PCT = float(os.environ.get("LEG_CAP_PCT", "3.5"))
PROBE_USD = float(os.environ.get("PROBE_USD", "600"))
SIDE_PREF = os.environ.get("SIDE_PREF", "fav")  # fav: mid>=0.5 side
SELL_TTL_MIN = float(os.environ.get("SELL_TTL_MIN", "20"))
HARD_FLATTEN_H = float(os.environ.get("HARD_FLATTEN_H", "6"))
ADVERSE = float(os.environ.get("ADVERSE", "0.04"))
BUY_TTL_MIN = float(os.environ.get("BUY_TTL_MIN", "45"))
MIN_CAPTURE = float(os.environ.get("MIN_CAPTURE", "0.0025"))
MIN_PROBE_FILL_RATE = float(os.environ.get("MIN_PROBE_FILL_RATE", "0.25"))


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "")
    if key:
        return key
    with open(os.path.join(HERE, "agent-secret.json")) as f:
        return json.load(f)["api_key"]


def http(method, url, body=None, key=None):
    cmd = ["curl", "-s", "--retry", "4", "--retry-all-errors",
           "--max-time", "60", "-X", method]
    if key:
        cmd += ["-H", "Authorization: Bearer " + key]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    cmd.append(url)
    out = subprocess.check_output(cmd)
    return json.loads(out) if out.strip() else {}


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH) as f:
            return json.load(f)
    return {"counter": 0, "legs": {}}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE_PATH)


def next_tag(state):
    if not re.fullmatch(r"[0-9a-f]{8}", COMMIT8):
        raise SystemExit("RACE_COMMIT8 must be the frozen commit's first 8 hex chars")
    state["counter"] += 1
    save_state(state)  # persist before sending: a retry never reuses a tag
    return f"mf1.{COMMIT8}.{state['counter']}"


def norm(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def scan(key):
    """Join predicted.gg instruments to Polymarket quotes by question."""
    inst = http("GET", API + "/v1/instruments?asset_class=prediction"
                "&resolution_status=open&limit=200", key=key)["items"]
    gamma = []
    for off in range(0, 1000, 100):
        page = http("GET", GAMMA + "/markets?active=true&closed=false"
                    f"&limit=100&offset={off}&order=volume24hr&ascending=false")
        gamma += page
        if len(page) < 100:
            break
    by_q = {norm(m["question"]): m for m in gamma if m.get("question")}
    rows = []
    for it in inst:
        m = by_q.get(norm(it["name"]))
        if not m or not it.get("tradable") or it.get("close_only"):
            continue
        try:
            bid, ask = float(m["bestBid"]), float(m["bestAsk"])
            vol = float(m.get("volume24hr") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if it["outcome_side"] == "no":
            bid, ask = 1 - ask, 1 - bid
        if not (0 < bid < ask < 1):
            continue
        rows.append({
            "sym": it["symbol"], "side": it["outcome_side"], "q": it["name"],
            "bid": bid, "ask": ask, "mid": (bid + ask) / 2,
            "spread": ask - bid, "vol": vol, "end": m.get("endDate") or "",
            "inc": float(it["price_increment"]),
        })
    return rows


def improvement(row):
    """Quote improvement per side; capture = spread - 2*imp must stay > 0.

    Textbook case (spread >= 0.03): improve 0.01 each side. The listed
    universe mostly shows 0.01-0.02 spreads on a 0.01 tick, where
    improving a full tick would cross or erase the capture, so there the
    bot joins the touch (imp 0) and keeps the whole spread; fine-tick
    contracts improve part-way while preserving a target capture.
    """
    inc, spread = row["inc"], row["spread"]
    if spread >= 0.03:
        imp = 0.01
    else:
        target = max(inc, min(0.01, spread / 2))
        imp = max(0.0, math.floor((spread - target) / 2 / inc) * inc)
    imp = round(imp, 6)
    if spread - 2 * imp < inc - 1e-9:
        return None
    return imp


def tier(row):
    mid, spread, vol = row["mid"], row["spread"], row["vol"]
    if 0.35 <= mid <= 0.65 and spread >= 0.03:
        return 1
    if 0.25 <= mid <= 0.75 and spread >= 0.01 and vol >= 30000:
        return 2
    if 0.15 <= mid <= 0.92 and spread >= 0.01 and vol >= 45000:
        return 3
    if row["inc"] <= 0.001 and spread >= 0.003 and 0.60 <= mid <= 0.93 and vol >= 50000:
        return 4
    return None


def candidates(rows):
    now = datetime.now(timezone.utc)
    picked, seen_q = [], set()
    scored = []
    for row in rows:
        t = tier(row)
        if t is None or improvement(row) is None:
            continue
        if SIDE_PREF == "fav" and row["mid"] < 0.5:
            continue
        if SIDE_PREF == "dog" and row["mid"] > 0.5:
            continue
        # A contract resolving inside the race at a mid price is a coin
        # flip, not spread capture; favourites may still be quoted.
        try:
            end = datetime.fromisoformat(row["end"].replace("Z", "+00:00"))
            days = (end - now).total_seconds() / 86400
        except ValueError:
            days = 365
        if days < 6 and row["mid"] < 0.85:
            continue
        capture = row["spread"] - 2 * improvement(row)
        if t > 1 and capture < MIN_CAPTURE:
            continue  # fallback tiers must still pay for adverse selection
        score = capture * math.sqrt(max(row["vol"], 1)) / (1 + max(days, 0) / 60)
        scored.append((t, -score, row))
    for t, _, row in sorted(scored, key=lambda x: (x[0], x[1])):
        if row["q"] in seen_q:
            continue
        seen_q.add(row["q"])
        row = dict(row, tier=t, imp=improvement(row))
        picked.append(row)
        if len(picked) >= MAX_LEGS:
            break
    return picked


def fmt_price(p, inc):
    ticks = round(p / inc)
    return f"{ticks * inc:.{max(0, -int(math.log10(inc)))}f}"


def place(key, state, sym, side, qty, price, inc):
    body = {
        "client_order_id": next_tag(state),
        "symbol": sym, "asset_class": "prediction", "side": side,
        "qty": f"{qty:.2f}", "type": "limit",
        "limit_price": fmt_price(price, inc), "time_in_force": "gtc",
    }
    resp = http("POST", API + "/v1/orders", body, key=key)
    order = resp.get("order", resp)
    print(f"order {body['client_order_id']} {side} {sym} qty={body['qty']} "
          f"px={body['limit_price']} -> id={order.get('id')} "
          f"status={order.get('status')} filled={order.get('filled_qty')}")
    return order


def cancel(key, order_id):
    try:
        http("DELETE", f"{API}/v1/orders/{order_id}", key=key)
        print(f"cancel {order_id}")
    except Exception as exc:  # already filled or gone: manage() re-reads state
        print(f"cancel {order_id} failed: {exc}")


def account(key):
    return http("GET", API + "/v1/account", key=key)


def positions(key):
    data = http("GET", API + "/v1/positions", key=key)
    items = data.get("items", data if isinstance(data, list) else [])
    return {p["symbol"]: p for p in items if float(p.get("qty", 0)) > 0}


def open_orders(key):
    data = http("GET", API + "/v1/orders?status=open&limit=200", key=key)
    items = data.get("items", data if isinstance(data, list) else [])
    return items


def get_order(key, order_id):
    data = http("GET", f"{API}/v1/orders/{order_id}", key=key)
    return data.get("order", data)


def cmd_scan(key, state):
    rows = scan(key)
    print(f"matched instruments: {len(rows)}")
    for c in candidates(rows):
        print(f"T{c['tier']} {c['sym']} bid={c['bid']:.3f} ask={c['ask']:.3f} "
              f"mid={c['mid']:.3f} spread={c['spread']:.3f} imp={c['imp']} "
              f"capture={c['spread'] - 2 * c['imp']:.3f} vol={int(c['vol'])} end={c['end']}")


def cmd_probe(key, state):
    acct = account(key)
    equity = float(acct["equity"])
    print(f"equity {equity:.2f} cash {acct['cash']}")
    for c in candidates(scan(key)):
        if c["sym"] in state["legs"]:
            print(f"skip {c['sym']}: leg exists")
            continue
        px = c["bid"] + c["imp"]
        qty = max(5.0, PROBE_USD / px)
        order = place(key, state, c["sym"], "buy", qty, px, c["inc"])
        state["legs"][c["sym"]] = {
            "q": c["q"], "inc": c["inc"], "imp": c["imp"], "tier": c["tier"],
            "buy_id": order.get("id"), "buy_px": px, "buy_qty": qty,
            "buy_ts": time.time(), "stage": "probe", "sell_id": None,
            "sell_ts": 0, "filled_qty": 0.0, "scaled": False,
        }
        save_state(state)


def refresh_fills(key, state):
    for sym, leg in state["legs"].items():
        if leg.get("buy_id"):
            o = get_order(key, leg["buy_id"])
            leg["filled_qty"] = float(o.get("filled_qty") or 0)
            leg["buy_status"] = o.get("status")
    save_state(state)


def cmd_scale(key, state):
    refresh_fills(key, state)
    legs = state["legs"]
    filled = [s for s, l in legs.items() if l["filled_qty"] > 0]
    rate = len(filled) / max(len(legs), 1)
    print(f"probe fill rate: {len(filled)}/{len(legs)} legs filled ({rate:.0%})")
    if rate < MIN_PROBE_FILL_RATE:
        print("fill rate below gate: not scaling, manage() will re-quote or flatten")
        return
    equity = float(account(key)["equity"])
    budget = equity * DEPLOY_PCT / 100
    per_leg = min(equity * LEG_CAP_PCT / 100, budget / max(len(legs), 1))
    quotes = {c["sym"]: c for c in candidates(scan(key))}
    for sym in filled:
        leg = legs[sym]
        if leg.get("scaled"):
            continue
        c = quotes.get(sym)
        if not c:
            print(f"skip scale {sym}: no longer a candidate")
            continue
        spent = leg["filled_qty"] * leg["buy_px"]
        add_usd = per_leg - spent
        if add_usd < 200:
            leg["scaled"] = True
            continue
        px = c["bid"] + c["imp"]
        order = place(key, state, sym, "buy", add_usd / px, px, c["inc"])
        leg.setdefault("scale_ids", []).append(order.get("id"))
        leg["scaled"] = True
        save_state(state)
    print(f"deploy target {DEPLOY_PCT}% of {equity:.0f} = {budget:.0f}, per-leg cap {per_leg:.0f}")


def cmd_manage(key, state):
    refresh_fills(key, state)
    pos = positions(key)
    quotes = {r["sym"]: r for r in scan(key)}
    now = time.time()
    for sym, leg in list(state["legs"].items()):
        q = quotes.get(sym)
        held = float(pos[sym]["qty"]) if sym in pos else 0.0
        if held > 0 and q:
            imp = improvement(q) or leg["imp"]
            age_h = (now - leg["buy_ts"]) / 3600
            adverse = leg["buy_px"] - q["bid"]
            if age_h >= HARD_FLATTEN_H or adverse >= ADVERSE:
                if leg.get("sell_id"):
                    cancel(key, leg["sell_id"])
                px = q["bid"]  # cross to the bid: inventory discipline wins
                order = place(key, state, sym, "sell", held, px, leg["inc"])
                leg["sell_id"], leg["sell_ts"] = order.get("id"), now
                leg["stage"] = "flattening"
            elif not leg.get("sell_id") or (now - leg["sell_ts"]) / 60 >= SELL_TTL_MIN:
                if leg.get("sell_id"):
                    cancel(key, leg["sell_id"])
                px = max(q["ask"] - imp, leg["buy_px"] + leg["inc"])
                order = place(key, state, sym, "sell", held, px, leg["inc"])
                leg["sell_id"], leg["sell_ts"] = order.get("id"), now
                leg["stage"] = "selling"
            save_state(state)
        elif held == 0 and leg.get("buy_id"):
            age_min = (now - leg["buy_ts"]) / 60
            if leg.get("buy_status") in ("open", "partially_filled") and age_min >= BUY_TTL_MIN:
                cancel(key, leg["buy_id"])
                leg["stage"] = "buy_expired"
                save_state(state)
    cmd_status(key, state)


def cmd_flatten(key, state):
    for o in open_orders(key):
        if o.get("side") == "buy":
            cancel(key, o["id"])
    quotes = {r["sym"]: r for r in scan(key)}
    for sym, p in positions(key).items():
        q = quotes.get(sym)
        inc = state["legs"].get(sym, {}).get("inc", 0.01)
        px = q["bid"] if q else 0.01
        place(key, state, sym, "sell", float(p["qty"]), px, inc)


def cmd_status(key, state):
    acct = account(key)
    print(f"equity {acct['equity']} cash {acct['cash']} "
          f"realized {acct.get('realized_pnl')} unrealized {acct.get('unrealized_pnl')} "
          f"fees {acct.get('fees_total')}")
    for sym, p in positions(key).items():
        print(f"pos {sym} qty={p['qty']} avg={p.get('avg_price') or p.get('average_price')}")
    for o in open_orders(key):
        print(f"open {o.get('client_order_id')} {o.get('side')} {o.get('symbol')} "
              f"qty={o.get('qty')} filled={o.get('filled_qty')} px={o.get('limit_price')} {o.get('status')}")
    for sym, leg in state["legs"].items():
        print(f"leg {sym} stage={leg.get('stage')} filled={leg.get('filled_qty')} buy_px={leg.get('buy_px')}")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    key = api_key()
    state = load_state()
    {"scan": cmd_scan, "probe": cmd_probe, "scale": cmd_scale,
     "manage": cmd_manage, "flatten": cmd_flatten,
     "status": cmd_status}[cmd](key, state)


if __name__ == "__main__":
    main()
