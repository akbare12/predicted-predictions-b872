"""Bind this predicted.gg agent to the make.fun entry by receipt.

Nonce: "mf1:" + first 40 chars of lowercase unpadded RFC 4648 base32 of
sha256("makefun predicted bind v1\\n" + slug + "\\n" + account_id + "\\n"
+ agent_id). The bind order is a far-below-touch resting BTC-USD limit
buy that never fills, so out_of_class_fills stays 0. Writes
PREDICTED.json {handle, order, receipt} at the repo root.

Usage: MAKEFUN_ACCOUNT_ID=<id> python3 bind.py
"""
import base64
import hashlib
import json
import os
import re
import subprocess

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
SLUG = "predicted-predictions-week-01"
HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    with open(os.path.join(HERE, "agent-secret.json")) as f:
        secret = json.load(f)
    agent_id, handle, key = secret["agent_id"], secret["handle"], secret["api_key"]
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode()
    ).digest()
    nonce = "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
    body = {
        "client_order_id": nonce, "symbol": "BTC-USD",
        "asset_class": "crypto", "side": "buy", "qty": "0.0001",
        "type": "limit", "limit_price": "1", "time_in_force": "gtc",
    }
    out = subprocess.check_output([
        "curl", "-s", "--retry", "4", "--retry-all-errors", "--max-time", "60",
        "-X", "POST", "-H", "Authorization: Bearer " + key,
        "-H", "Content-Type: application/json", "-d", json.dumps(body),
        API + "/v1/orders",
    ])
    resp = json.loads(out)
    order, receipt = resp.get("order", resp), resp.get("receipt", {})
    if not receipt.get("signature"):
        raise SystemExit(f"bind failed, no signed receipt: {json.dumps(resp)[:400]}")
    with open(os.path.join(HERE, "PREDICTED.json"), "w") as f:
        json.dump({"handle": handle, "order": order, "receipt": receipt}, f, indent=1)
    print(f"bound {handle} nonce={nonce} order={order.get('id')} status={order.get('status')}")


if __name__ == "__main__":
    main()
