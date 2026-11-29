#!/usr/bin/env python3
"""Read the charger's raw telemetry once and show which fields changed since last run.

Used to map unknown telemetry keys by changing one setting in the phone app at a
time. Close anker-qt (and disconnect the phone app) before running.
usage: field_watch.py [--address AA:BB:..] <label for this snapshot>
Snapshots are kept in field_snapshots.json next to this script.
"""
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from anker_ble import find_charger
import solix_patch  # noqa: F401  (must precede connecting; stops mode reset)
from SolixBLE.devices.prime_charger_160w import PrimeCharger160w

STORE = Path(__file__).with_name("field_snapshots.json")
LIVE_KEYS = {"a5", "a6", "a7", "ac", "ad", "ae"}   # per-port readings; change constantly


async def read_fields(address=None):
    ble = None
    for _ in range(4):
        ble = await find_charger(address)
        if ble:
            break
    if ble is None:
        sys.exit("Charger not found (is anker-qt or the phone app connected?)")
    dev = PrimeCharger160w(ble)
    if not await dev.connect():
        sys.exit("Could not connect (is anker-qt or the phone app connected?)")
    try:
        for _ in range(30):
            if dev._data:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(3)      # let any follow-up packets arrive
        return {k: v.hex() for k, v in (dev._data or {}).items()}
    finally:
        await dev.disconnect()


def main():
    args = sys.argv[1:]
    address = None
    if args[:1] == ["--address"]:
        address, args = args[1], args[2:]
    label = " ".join(args) or "snapshot"
    history = json.loads(STORE.read_text()) if STORE.exists() else []
    cur = asyncio.run(read_fields(address))
    if not history:
        history.append({"label": label, "time": datetime.now().isoformat(timespec="seconds"),
                        "fields": cur})
        STORE.write_text(json.dumps(history, indent=1))
        print(f"Saved first snapshot '{label}' as the baseline ({len(cur)} fields).")
        return
    prev = history[-1]
    print(f"Comparing '{label}' with '{prev['label']}' ({prev['time']}):")
    changed = False
    for k in sorted(set(cur) | set(prev["fields"])):
        if k in LIVE_KEYS:
            continue
        a, b = prev["fields"].get(k), cur.get(k)
        if a != b:
            changed = True
            print(f"  {k}: {a} -> {b}")
    if not changed:
        print("  (no setting fields changed)")
    history.append({"label": label, "time": datetime.now().isoformat(timespec="seconds"),
                    "fields": cur})
    STORE.write_text(json.dumps(history, indent=1))


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    main()
