#!/usr/bin/env python3
"""Local end-to-end test of the 'become a seller' path (docs/SELLER.md).

Starts examples/seller-min.ts as a second, independent seller on another port,
with its own ledger, price, credit limit and payout address, and runs our
existing agent against it:

  1. terms             GET /tab/terms             price, limit, payTo
  2. call 1..3         POST /api/stats            on the tab
  3. over-limit call   POST /api/stats            403 tab_limit
  4. settle            tab-agent settle           pays the payTo the seller advertises
  5. summary           GET /tab/summary           outstanding back to 0
  6. call after paying POST /api/stats            served again

This is a LOCAL TEST on one host with our own agent and our own second
address. It is not a third-party seller and not traction.

Usage:
    python3 evidence/seller_local_test.py --pay-to 0xSecondAddressYouControl \
        [--port 8792] [--price 0.01] [--limit 0.03]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import CLEAN_ENV, REPO, attrib_suffix, http, now, sh, verify_hashes  # noqa: E402
from sanitize import sanitize_run  # noqa: E402

SAMPLES = [
    "Quarterly note to suppliers: payment terms move to net 30 from January.",
    "Delivery window confirmed for Tuesday, two pallets, dock 4.",
    "Please resend the signed purchase order with the corrected unit price.",
    "Over the limit: this call should be refused until the tab is paid.",
    "After settlement: service resumes on the same session key.",
]


def wait_up(url: str, timeout_s: int = 30) -> bool:
    started = time.time()
    while time.time() - started < timeout_s:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            time.sleep(0.5)
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pay-to", required=True, help="second seller's payout address")
    ap.add_argument("--port", type=int, default=8792)
    ap.add_argument("--price", default="0.01")
    ap.add_argument("--limit", default="0.03")
    args = ap.parse_args()

    base = f"http://127.0.0.1:{args.port}"
    ledger = Path(tempfile.mkdtemp(prefix="tab-seller-min-")) / "ledger.json"
    seller_env = {
        **CLEAN_ENV,
        "PORT": str(args.port),
        "HOST": "127.0.0.1",
        "LEDGER_PATH": str(ledger),
        "SELLER_ADDRESS": args.pay_to,
        "PRICE_PER_CALL_USD": args.price,
        "MAX_OUTSTANDING_USD": args.limit,
        "SELLER_NAME": "text-stats (local test seller)",
    }
    log = open(ledger.with_name("seller.log"), "w")
    proc = subprocess.Popen(["node_modules/.bin/tsx", "examples/seller-min.ts"],
                            cwd=REPO, env=seller_env, stdout=log, stderr=subprocess.STDOUT)
    try:
        if not wait_up(f"{base}/tab/terms"):
            print("second seller did not come up; see", log.name)
            return 1
        agent_env = {"SELLER_URL": base, "SELLER_PATH": "/api/stats"}
        call = lambda label, text: sh(label, ["npm", "run", "--silent", "agent", "--", "call", text],
                                      env=agent_env)
        print(f"local seller test → {base} (payTo {args.pay_to})")
        steps = [http("terms", "GET", f"{base}/tab/terms")]
        for i in range(3):
            steps.append(call(f"call-{i + 1}", SAMPLES[i]))
        steps.append(call("call-over-limit", SAMPLES[3]))
        steps.append(http("summary-pre", "GET", f"{base}/tab/summary"))
        steps.append(sh("settle", ["npm", "run", "--silent", "agent", "--", "settle"], env=agent_env))
        steps.append(http("summary-post", "GET", f"{base}/tab/summary"))
        steps.append(call("call-after-settle", SAMPLES[4]))
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()

    by = {s["label"]: s for s in steps}
    price, limit = float(args.price), float(args.limit)
    terms = json.loads(by["terms"]["body"])["terms"]
    wallet = (REPO / ".self/wallet-address.txt").read_text().strip().lower()

    def outstanding(label: str):
        row = json.loads(by[label]["body"])["agents"].get(wallet)
        return None if row is None else row["outstandingUsd"]

    blob = "\n".join(s.get("stdout", "") + s.get("body", "") for s in steps)
    hashes = list(dict.fromkeys(re.findall(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{64}(?![0-9a-fA-F])", blob)))
    txs = [v for v in verify_hashes(hashes, attrib_suffix(os.environ.get("TAB_ATTRIB_CODE", "tab")))
           if v["is_tx"]]
    owed = round(3 * price, 6)
    checks = {
        "terms_advertise_own_payto": terms["payTo"].lower() == args.pay_to.lower(),
        "three_calls_served": all("HTTP 200" in by[f"call-{i}"]["stdout"] for i in (1, 2, 3)),
        "over_limit_refused_tab_limit": "HTTP 403" in by["call-over-limit"]["stdout"]
                                        and "tab_limit" in by["call-over-limit"]["stdout"],
        "tab_before_settle": outstanding("summary-pre") == owed,
        "settled_to_advertised_payto": f"→ {terms['payTo']}" in by["settle"]["stdout"],
        "settlement_credited_from_chain": f'"verifiedOnchainUsd":{owed:g}' in by["settle"]["stdout"],
        "tab_zero_after_settle": outstanding("summary-post") == 0,
        "served_again_after_settle": "HTTP 200" in by["call-after-settle"]["stdout"],
        "settlement_tx_succeeded_and_tagged": len(txs) == 1 and txs[0]["status"] == "success"
                                              and txs[0]["erc8021_tag"],
    }
    record = {
        "generated_at": now(),
        "mode": "seller-local-test",
        "note": "LOCAL TEST: a second seller process on the same host, run by us, with our own "
                "agent and a second address we control. Not a third-party seller, not traction.",
        "seller": base,
        "wallet": wallet,
        "chain_id": 42220,
        "price_usd_per_call": price,
        "credit_limit_usd": limit,
        "pay_to": terms["payTo"],
        "checks": checks,
        "checks_ok": all(checks.values()),
        "steps": steps,
        "transactions": txs,
    }
    out = REPO / "evidence/runs" / (record["generated_at"].replace(":", "").replace("-", "")
                                    + "-seller-local-test.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(sanitize_run(record), indent=1) + "\n")
    for t in txs:
        print(f"  tx {t['hash']} block {t['block']} tag8021={t['erc8021_tag']}")
    failed = [k for k, v in checks.items() if not v]
    print(f"checks: {len(checks) - len(failed)}/{len(checks)} ok" + (f"  FAILED {failed}" if failed else ""))
    print(f"record → {out.relative_to(REPO)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
