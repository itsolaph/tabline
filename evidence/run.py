#!/usr/bin/env python3
"""TAB evidence run.

Reproduces the whole demo scenario once, against the deployed seller, and
records every command with its raw output, exit code and wall-clock duration.
Nothing in the video, the README or the submission may cite a number that is
not in evidence/run.json.

Two modes. `lifecycle` (default) is the full demo, ending in a revoke:
  1. terms           GET /                      seller terms + routes
  2. key state       tab-agent status           cap + expiry read from chain
  3. call 1..3       POST /api/parse            three varied invoices, on tab
  4. spoof           POST /api/parse            forged signature -> 401
  5. summary         GET /tab/summary           outstanding before settlement
  6. settle          tab-agent settle           one tagged USDT transfer
  7. summary         GET /tab/summary           outstanding after settlement
  8. revoke          tab-agent revoke           owner kills the key, 1 tx
  9. call after      POST /api/parse            rejected: no_altana_key

`traction` runs steps 1-7 with --calls N varied invoices (default 10) and no
revoke, then re-reads the key to show it is still live. Use it when the
session has to stay up (a revoke means a new KeyStore registration fee).

After the scenario every 32-byte hex string in the recorded output is looked
up on chain with `cast receipt`; only real transactions are kept, and each
settlement/revoke tx is checked for the ERC-8021 attribution suffix.

Usage:
    python3 evidence/run.py [--seller URL] [--out PATH] [--mode lifecycle|traction] [--calls N]

Besides the raw run.json (gitignored: it holds the seller's public URL), a
copy with the seller URL redacted goes to evidence/runs/, which is committed
and is what docs/build_page.py renders.

Exit code 0 means: every expected outcome happened AND every hash that the
scenario claims to have produced exists on chain with status 1.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # works under `python3 -I` too
from sanitize import sanitize_run  # noqa: E402

REPO = Path(os.environ.get("TAB_REPO", Path(__file__).resolve().parents[1])).resolve()
RPC = os.environ.get("TAB_RPC", "https://forno.celo.org")
# Minimal environment on purpose: `dotenv` does not override exported shell vars,
# so a stale AGENT_SESSION_KEY left in the shell would silently sign for a dead key.
CLEAN_ENV = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    "HOME": os.environ.get("HOME", str(Path.home())),
    "TERM": "dumb",
    "LANG": "C.UTF-8",
}

# ERC-8021 attribution suffix, built by the same library the agent uses so the
# bytes compared here can never drift from the bytes in the transaction.
ATTRIB_CODE = os.environ.get("TAB_ATTRIB_CODE", "tab")

INVOICES = [
    (
        "labelled",
        "Vendor: Harbor Lane Paper Co\n"
        "Invoice #: HLP-2026-1143\n"
        "Date: 2026-11-20\n"
        "Due: 2026-12-20\n"
        "Total: $184.50\n",
    ),
    (
        "free-form",
        "la cooperativa Avance Comun factura INV-77 por 1.240,00 USD "
        "con fecha 3 de diciembre de 2026, vence el 2 de enero de 2027.",
    ),
    (
        "labelled-eur",
        "Vendor: Nordwind Logistik GmbH\n"
        "Invoice No: NW-2026-0912\n"
        "Issue date: 2026-11-28\n"
        "Payment due: 2026-12-12\n"
        "Amount due: EUR 3,980.00\n",
    ),
]

# Seven more for the traction run: one-liners, subtotal/tax, GBP, USDT, a
# Spanish sentence, a German one, slash-style numbers.
MORE_INVOICES = [
    ("one-liner", "INV-2045 Kestrel Print Works total 312.40 USD due 2026-12-18"),
    (
        "subtotal-tax",
        "From: Saltmarsh Coffee Roasters Ltd\n"
        "Invoice Number: SCR/0419\n"
        "Invoice Date: 24 Nov 2026\n"
        "Subtotal: $640.00\n"
        "Tax: $51.20\n"
        "Total due: $691.20\n"
        "Due date: 24 Dec 2026\n",
    ),
    (
        "gbp-day-first",
        "Supplier: Fenwick Joinery Ltd\n"
        "Invoice No: FJ-3310\n"
        "Date: 26/11/2026\n"
        "Balance due: £1,275.00\n"
        "Due by 10/12/2026\n",
    ),
    (
        "usdt-hosting",
        "Billed by: Relay Nine Hosting\n"
        "Invoice #: RN-88812\n"
        "Date: Nov 30, 2026\n"
        "Amount due: 45.00 USDT\n"
        "Due on Dec 15, 2026\n",
    ),
    (
        "free-form-es-2",
        "Transportes Cumbre Alta emite la factura REF-5521 por 890,50 USD con fecha "
        "28 de noviembre de 2026, vence el 28 de diciembre de 2026.",
    ),
    ("free-form-de", "Rechnung INV-DE-204 Lindenhof Druckerei GmbH total 2.150,00 EUR due 2026-12-30"),
    ("usdc-one-liner", "BILL-1907 Copperline Studio total 2,400.00 USDC due 2026-12-29"),
]
ALL_INVOICES = INVOICES + MORE_INVOICES

HEX64 = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{64}(?![0-9a-fA-F])")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sh(label: str, args: list[str], expect_exit: int = 0, env: dict | None = None) -> dict:
    """Run a command in the repo with a clean environment (plus `env`)."""
    started = time.time()
    proc = subprocess.run(
        args, cwd=REPO, env={**CLEAN_ENV, **(env or {})}, capture_output=True, text=True,
        timeout=600,
    )
    step = {
        "label": label,
        "transport": "cli",
        "cmd": " ".join(args),
        "at": now(),
        "duration_ms": round((time.time() - started) * 1000),
        "exit_code": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
        "expected_exit": expect_exit,
        "ok": proc.returncode == expect_exit,
    }
    print(f"  {label:<18} exit={proc.returncode} {step['duration_ms']}ms")
    return step


def http(label: str, method: str, url: str, body: str | None = None,
         headers: dict | None = None, expect_status: int = 200) -> dict:
    started = time.time()
    data = body.encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode()
    step = {
        "label": label,
        "transport": "http",
        "cmd": f"{method} {url}",
        "at": now(),
        "duration_ms": round((time.time() - started) * 1000),
        "status": status,
        "body": text.strip(),
        "expected_status": expect_status,
        "ok": status == expect_status,
    }
    print(f"  {label:<18} HTTP {status} {step['duration_ms']}ms")
    return step


def read_ledger() -> dict:
    p = REPO / "data/ledger.json"
    return json.loads(p.read_text()) if p.exists() else {}


def tab_row(ledger: dict, wallet: str) -> dict:
    return ledger.get("tabs", {}).get(wallet.lower(), {})


def node_status() -> str:
    p = subprocess.run(
        ["npm", "run", "--silent", "agent", "--", "status"],
        cwd=REPO, env=CLEAN_ENV, capture_output=True, text=True, timeout=120,
    )
    return p.stdout + p.stderr


def await_key_gone(label: str, timeout_s: int = 60) -> dict:
    """After the revoke tx is mined, wait until a fresh chain read agrees.

    The seller reads the account key list from a public RPC; a load-balanced
    endpoint can serve a block or two of stale state. The demo moment is
    "revoke, then the next call is refused", so wait for the read to converge
    rather than racing it — the wait is recorded, not hidden.
    """
    started = time.time()
    attempts = 0
    out = ""
    while time.time() - started < timeout_s:
        attempts += 1
        out = node_status()
        if "key on account = false" in out:
            break
        time.sleep(2)
    step = {
        "label": label,
        "transport": "poll",
        "cmd": "npm run agent -- status (until 'key on account = false')",
        "at": now(),
        "duration_ms": round((time.time() - started) * 1000),
        "attempts": attempts,
        "stdout": out.strip(),
        "ok": "key on account = false" in out,
    }
    print(f"  {label:<18} attempts={attempts} {step['duration_ms']}ms")
    return step


def cast(args: list[str]) -> str:
    """`cast` with a short leash: a missing receipt must not stall the run."""
    try:
        p = subprocess.run(
            ["cast", *args, "--rpc-url", RPC],
            capture_output=True, text=True, timeout=40,
        )
    except subprocess.TimeoutExpired:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def _unwrap(d: dict) -> dict:
    """cast 1.8 prints either a bare object or {schema_version, success, data}."""
    inner = d.get("data") if isinstance(d, dict) else None
    return inner if isinstance(inner, dict) else d


def attrib_suffix(code: str) -> str:
    p = subprocess.run(
        ["node", "-e",
         "import('@celo/attribution-tags')"
         ".then(m=>process.stdout.write(m.toDataSuffix(process.env.TAB_ATTRIB)))"],
        cwd=REPO, env={**CLEAN_ENV, "TAB_ATTRIB": code},
        capture_output=True, text=True, timeout=120,
    )
    return p.stdout.strip().lower().removeprefix("0x")


def verify_hashes(hashes: list[str], suffix: str) -> list[dict]:
    """Keep only hashes that are real, successful transactions."""
    out = []
    for h in hashes:
        raw = cast(["receipt", h, "--json"])
        if not raw:
            out.append({"hash": h, "is_tx": False})
            continue
        try:
            r = _unwrap(json.loads(raw))
            tx = _unwrap(json.loads(cast(["tx", h, "--json"]) or "{}"))
        except ValueError:
            out.append({"hash": h, "is_tx": False})
            continue
        inp = (tx.get("input") or "").lower()
        out.append({
            "hash": h,
            "is_tx": True,
            "status": "success" if int(r["status"], 16) == 1 else "reverted",
            "block": int(r["blockNumber"], 16),
            "from": tx.get("from"),
            "to": tx.get("to"),
            "value_wei": str(int(tx["value"], 16)) if tx.get("value") else "0",
            "gas_used": int(r["gasUsed"], 16),
            "fee_celo": round(int(r["gasUsed"], 16) * int(r["effectiveGasPrice"], 16) / 1e18, 6),
            "logs": len(r.get("logs", [])),
            # The relay wraps the account call, so the ERC-8021 suffix sits in
            # the calldata rather than at the very end of tx.input.
            "erc8021_tag": suffix in inp,
            "erc8021_tag_at_end": inp.endswith(suffix),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seller", default=os.environ.get("SELLER_URL", "http://127.0.0.1:8791"))
    ap.add_argument("--out", default=str(Path(__file__).with_name("run.json")))
    ap.add_argument("--mode", choices=["lifecycle", "traction"], default="lifecycle")
    ap.add_argument("--calls", type=int, default=10,
                    help=f"traction mode: number of calls (max {len(ALL_INVOICES)})")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the plan and exit without touching the seller")
    args = ap.parse_args()
    seller = args.seller.rstrip("/")
    traction = args.mode == "traction"
    invoices = ALL_INVOICES[: args.calls] if traction else INVOICES
    if traction and not 1 <= args.calls <= len(ALL_INVOICES):
        ap.error(f"--calls must be 1..{len(ALL_INVOICES)}")

    wallet = (REPO / ".self/wallet-address.txt").read_text().strip()
    head = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()

    if args.dry_run:
        print(f"would run {args.mode} against {seller} from {REPO} (repo {head[:12]})")
        print(f"  {len(invoices)} calls ({', '.join(n for n, _ in invoices)}),")
        print("  spoof attempt, summary, settle, summary, "
              + ("key-still-live" if traction else "revoke, call-after-revoke"))
        print("  then every hash is re-read with cast receipt")
        return 0

    ledger_before = read_ledger()
    before = tab_row(ledger_before, wallet)
    start_outstanding = round(before.get("chargedUsd", 0) - before.get("settledUsd", 0), 6)
    if start_outstanding != 0:
        print(f"refusing to run: ${start_outstanding} already outstanding — "
              "settle the open tab first so the run's own numbers are exact")
        return 2

    print(f"TAB evidence run ({args.mode}) → {seller}")
    print(f"  wallet {wallet}  repo {head[:12]}")
    steps: list[dict] = []

    steps.append(http("terms", "GET", f"{seller}/"))
    try:
        price = float(json.loads(steps[-1]["body"])["terms"]["priceUsdPerCall"])
    except (KeyError, ValueError, TypeError):
        price = 0.02
    steps.append(sh("key-state", ["npm", "run", "--silent", "agent", "--", "status"]))

    for name, text in invoices:
        steps.append(sh(f"call-{name}", ["npm", "run", "--silent", "agent", "--", "call", text]))

    # Forged signature: headers name the real wallet and key, the signature is junk.
    session = json.loads((REPO / ".self/tab-session.json").read_text())
    steps.append(http(
        "spoof-headers", "POST", f"{seller}/api/parse",
        body="Total: $9,999.00",
        headers={
            "content-type": "text/plain",
            "x-tab-wallet": session["walletAddress"],
            "x-tab-session-key": session["publicKey"],
            "x-tab-ts": str(int(time.time() * 1000)),
            "x-tab-sig": "0x" + "11" * 65,
        },
        expect_status=401,
    ))

    steps.append(http("summary-pre", "GET", f"{seller}/tab/summary"))
    steps.append(sh("settle", ["npm", "run", "--silent", "agent", "--", "settle"]))
    steps.append(http("summary-post", "GET", f"{seller}/tab/summary"))
    if traction:
        # The session has to stay up for whoever uses the seller next.
        steps.append(sh("key-still-live", ["npm", "run", "--silent", "agent", "--", "status"]))
    else:
        steps.append(sh("revoke", ["npm", "run", "--silent", "agent", "--", "revoke"]))
        steps.append(await_key_gone("await-revoke-visible"))
        steps.append(sh("call-after-revoke", ["npm", "run", "--silent", "agent", "--", "call",
                                             INVOICES[0][1]], expect_exit=0))

    ledger_after = read_ledger()
    after = tab_row(ledger_after, wallet)

    # ---- every hash the run printed, checked on chain -----------------------
    blob = "\n".join(s.get("stdout", "") + s.get("stderr", "") + s.get("body", "") for s in steps)
    hashes = list(dict.fromkeys(HEX64.findall(blob)))
    print(f"\nverifying {len(hashes)} candidate hashes with cast receipt…")
    suffix = attrib_suffix(ATTRIB_CODE)
    verified = verify_hashes(hashes, suffix)
    txs = [v for v in verified if v["is_tx"]]

    # ---- the scenario is only evidence if the expected outcomes happened ----
    by = {s["label"]: s for s in steps}
    def outstanding_of(label: str) -> float | None:
        try:
            agents = json.loads(by[label]["body"])["agents"]
        except (KeyError, ValueError):
            return None
        row = agents.get(wallet.lower()) or agents.get(wallet)
        return None if row is None else row["outstandingUsd"]

    n = len(invoices)
    owed = round(n * price, 6)
    checks = {
        "terms_served": f'"priceUsdPerCall":{price:g}' in by["terms"]["body"],
        "key_live_onchain": "keystore entry valid = true" in by["key-state"]["stdout"],
        "all_calls_admitted": all(
            "HTTP 200" in by[f"call-{name}"]["stdout"] for name, _ in invoices
        ),
        "spoof_rejected_401": by["spoof-headers"]["status"] == 401,
        "tab_equals_calls_times_price": outstanding_of("summary-pre") == owed,
        "settled_to_zero": outstanding_of("summary-post") == 0.0,
        "settlement_credited_from_chain":
            f'"verifiedOnchainUsd":{owed:g}' in by["settle"]["stdout"],
        "ledger_delta_matches": (
            round(after.get("chargedUsd", 0) - before.get("chargedUsd", 0), 6) == owed
            and after.get("chargeCount", 0) - before.get("chargeCount", 0) == n
        ),
    }
    if traction:
        checks["key_still_live_after_settle"] = (
            "key on account = true" in by["key-still-live"]["stdout"])
    else:
        checks.update({
            "revoke_confirmed": '"status": "CONFIRMED"' in by["revoke"]["stdout"],
            "revoke_visible_onchain": by["await-revoke-visible"]["ok"],
            "call_after_revoke_403": "HTTP 403" in by["call-after-revoke"]["stdout"],
            "reason_is_no_altana_key": "no_altana_key" in by["call-after-revoke"]["stdout"],
        })

    # The settlement transaction must carry the ERC-8021 attribution suffix and
    # must actually emit logs (the USDT Transfer plus the relay fee transfer).
    settle_hash = None
    m = re.search(r'"transactionHash":\s*"(0x[0-9a-fA-F]{64})"', by["settle"]["stdout"])
    if m:
        settle_hash = m.group(1)
    settle_tx = next((t for t in txs if t["hash"] == settle_hash), None)
    checks["settlement_tx_tagged_8021"] = bool(settle_tx and settle_tx["erc8021_tag"])
    checks["settlement_tx_emits_transfer"] = bool(settle_tx and settle_tx["logs"] > 0)
    checks["all_txs_succeeded"] = all(t["status"] == "success" for t in txs)

    summary = {
        "generated_at": now(),
        "mode": args.mode,
        "calls": n,
        "checks": checks,
        "checks_ok": all(checks.values()),
        "seller": seller,
        "wallet": wallet,
        "repo_head": head,
        "chain_id": 42220,
        "price_usd_per_call": price,
        "start_outstanding_usd": start_outstanding,
        "ledger": {
            "before": {k: before.get(k) for k in ("chargedUsd", "settledUsd", "chargeCount")},
            "after": {k: after.get(k) for k in ("chargedUsd", "settledUsd", "chargeCount")},
            "charged_delta_usd": round(after.get("chargedUsd", 0) - before.get("chargedUsd", 0), 6),
            "settled_delta_usd": round(after.get("settledUsd", 0) - before.get("settledUsd", 0), 6),
            "calls_delta": after.get("chargeCount", 0) - before.get("chargeCount", 0),
        },
        "steps": steps,
        "hashes": verified,
        "transactions": txs,
        "all_steps_ok": all(s["ok"] for s in steps),
    }

    Path(args.out).write_text(json.dumps(summary, indent=1) + "\n")
    # Committed copy: same data, seller URL redacted.
    archive = Path(__file__).with_name("runs") / (
        summary["generated_at"].replace(":", "").replace("-", "") + f"-{args.mode}.json")
    archive.parent.mkdir(exist_ok=True)
    archive.write_text(json.dumps(sanitize_run(summary), indent=1) + "\n")

    print(f"\ncharged ${summary['ledger']['charged_delta_usd']} over "
          f"{summary['ledger']['calls_delta']} calls; "
          f"settled ${summary['ledger']['settled_delta_usd']}")
    for t in txs:
        print(f"  tx {t['hash']} block {t['block']} tag8021={t['erc8021_tag']} fee={t['fee_celo']} CELO")
    failed = [k for k, v in checks.items() if not v]
    print(f"checks: {len(checks) - len(failed)}/{len(checks)} ok"
          + (f"  FAILED {failed}" if failed else ""))
    print(f"evidence → {args.out} (redacted copy → {archive.relative_to(REPO)})")

    bad = [v["hash"] for v in verified if v["is_tx"] and v["status"] != "success"]
    return 0 if summary["all_steps_ok"] and summary["checks_ok"] and not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
