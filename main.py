"""Sandbox entrypoint: copy the bind receipt to /output/PREDICTED.json.

The live maker bot is bot.py and runs on the entrant's own machine;
nothing in this file trades and it reads no secrets.
"""
import json
import os
import shutil


def main() -> None:
    src = "/bot/PREDICTED.json"
    if not os.path.exists(src):
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    with open(src) as f:
        bind = json.load(f)
    if not bind.get("handle") or not bind.get("receipt", {}).get("signature"):
        raise SystemExit("PREDICTED.json is missing handle or signed receipt")
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")


if __name__ == "__main__":
    main()
