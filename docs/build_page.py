#!/usr/bin/env python3
"""Render docs/index.html from recorded evidence runs.

Every number on the page (HTTP codes, amounts, blocks, hashes, timestamps,
check results) is read from the run files; nothing is typed in by hand.

Sources, in page order:
  1. the latest run:     evidence/run.json if present (redacted on the way in),
                         else the newest file in evidence/runs/
  2. the latest lifecycle run in evidence/runs/ (the one that ends in a revoke),
     if the latest run is not already one
  3. the latest seller-local-test in evidence/runs/, marked as a local test

Usage:
    python3 docs/build_page.py [--out docs/index.html]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evidence"))
from sanitize import sanitize_run  # noqa: E402

REPO_URL = "https://github.com/itsolaph/tabline"
TX = "https://celoscan.io/tx/"
ADDR = "https://celoscan.io/address/"
ERC8004_REGISTRY = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"
HASH = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{64}(?![0-9a-fA-F])")

PROVES = {
    "terms": "The seller publishes its price, credit limit and payout address.",
    "key-state": "The agent's session key is live on its Altana account, read from Celo.",
    "spoof-headers": "Copying the public headers without the session key gets nothing.",
    "summary-pre": "What the agent owes before it pays.",
    "settle": "One USDT transfer pays the whole tab. The seller credits only what the "
              "transaction's Transfer logs show.",
    "summary-post": "The tab is back to zero.",
    "key-still-live": "The session key is still live after the run, so service continues.",
    "revoke": "The owner revokes the session key in one transaction.",
    "await-revoke-visible": "Wait until a public RPC read agrees the key is gone.",
    "call-after-revoke": "The next call is refused with a machine-readable reason.",
    "call-over-limit": "Over the credit limit: refused until the tab is paid.",
    "call-after-settle": "Paying reopens the tab on the same session key.",
}


def esc(x) -> str:
    return html.escape(str(x), quote=True)


def usd(x) -> str:
    return f"${float(x):.2f}"


def short(h: str) -> str:
    return f"{h[:10]}…{h[-4:]}"


def load_runs() -> list[dict]:
    runs_dir = ROOT / "evidence/runs"
    archived = sorted(runs_dir.glob("*.json")) if runs_dir.exists() else []
    archived_runs = [json.loads(p.read_text()) for p in archived]
    latest_path = ROOT / "evidence/run.json"
    if latest_path.exists():
        latest = sanitize_run(json.loads(latest_path.read_text()))
        latest.setdefault("mode", "lifecycle")
    else:
        main_runs = [r for r in archived_runs if r.get("mode") in ("traction", "lifecycle")]
        if not main_runs:
            raise SystemExit("no evidence run found: run evidence/run.py first")
        latest = max(main_runs, key=lambda r: r["generated_at"])
    out = [latest]
    if latest.get("mode") != "lifecycle":
        life = [r for r in archived_runs if r.get("mode") == "lifecycle"]
        if life:
            out.append(max(life, key=lambda r: r["generated_at"]))
    local = [r for r in archived_runs if r.get("mode") == "seller-local-test"]
    if local:
        out.append(max(local, key=lambda r: r["generated_at"]))
    return out


def parse_cli_http(stdout: str) -> tuple[int | None, dict | None]:
    """Agent CLI `call` output: 'HTTP 200\\n{json}'."""
    m = re.match(r"HTTP (\d{3})\s*\n?(.*)", stdout, re.S)
    if not m:
        return None, None
    try:
        return int(m.group(1)), json.loads(m.group(2))
    except ValueError:
        return int(m.group(1)), None


def wallet_row(body: str, wallet: str) -> dict | None:
    try:
        agents = json.loads(body)["agents"]
    except (ValueError, KeyError, TypeError):
        return None
    return agents.get(wallet.lower()) or agents.get(wallet)


def describe(step: dict, wallet: str) -> tuple[str, str]:
    """(code cell, result cell) for one step, from its recorded output only."""
    label = step["label"]
    if step["transport"] == "http":
        code = f"HTTP {step['status']}"
        body = step.get("body", "")
        if label.startswith("summary"):
            row = wallet_row(body, wallet)
            if row:
                return code, (f"owed {usd(row['outstandingUsd'])} · lifetime: charged "
                              f"{usd(row['chargedUsd'])}, settled {usd(row['settledUsd'])}, "
                              f"{row['calls']} calls")
        try:
            j = json.loads(body)
        except ValueError:
            return code, body[:120]
        if "error" in j:
            return code, f'{{"error":"{j["error"]}"}}'
        if "terms" in j:
            t = j["terms"]
            return code, (f"{usd(t['priceUsdPerCall'])} per call · credit limit {usd(t['creditLimitUsd'])} "
                          f"· settle in {t['settleIn']} to {short(t['payTo']) if t.get('payTo') else '—'}")
        return code, body[:120]

    out = step.get("stdout", "")
    if label.startswith("call"):
        status, j = parse_cli_http(out)
        code = f"HTTP {status}" if status else f"exit {step.get('exit_code')}"
        if not j:
            return code, out[:120]
        if "error" in j:
            return code, f'{{"error":"{j["error"]}"}}'
        bits = []
        inv = j.get("invoice")
        if inv:
            total = (f"{inv['totalUsd']:g} {inv['currency']}" if inv.get("totalUsd") is not None
                     else f"{inv.get('currency') or '?'} total, not converted")
            bits.append(f"{inv.get('invoiceNumber') or '?'}"
                        + (f" · {inv['vendor']}" if inv.get("vendor") else "")
                        + f" · {total}" + (f" · due {inv['dueDate']}" if inv.get("dueDate") else ""))
        if "stats" in j:
            s = j["stats"]
            bits.append(f"{s['words']} words, {s['chars']} chars")
        if "outstandingUsd" in j:
            bits.append(f"tab now {usd(j['outstandingUsd'])}")
        return code, " · ".join(bits)
    if label == "settle":
        m = re.search(r"settling \$([\d.]+) → (0x[0-9a-fA-F]{40})", out)
        v = re.search(r'"verifiedOnchainUsd":([\d.]+)', out)
        res = []
        if m:
            res.append(f"paid {usd(m.group(1))} to {short(m.group(2))}")
        if v:
            res.append(f"seller verified {usd(v.group(1))} on chain")
        return f"exit {step['exit_code']}", " · ".join(res) or out[:120]
    if "key on account" in out:
        k = re.search(r"key on account = (\w+)", out)
        e = re.search(r"key expiry = (\S+)", out)
        cap = re.search(r"cap: ([\d.]+) USDT per (\w+)", out)
        res = [f"key on account = {k.group(1)}"] if k else []
        if cap:
            res.append(f"cap {cap.group(1)} USDT/{cap.group(2)}")
        if e and e.group(1) != "none":
            res.append(f"expires {e.group(1)[:16].replace('T', ' ')} UTC")
        if step.get("attempts"):
            res.append(f"{step['attempts']} read(s)")
        return (f"exit {step['exit_code']}" if "exit_code" in step else "poll"), " · ".join(res)
    if label == "revoke":
        st = re.search(r'"status": "(\w+)"', out)
        return f"exit {step['exit_code']}", f"status {st.group(1)}" if st else out[:120]
    return f"exit {step.get('exit_code')}", out[:120]


def tx_cell(step: dict, txs: dict[str, dict]) -> tuple[str, str]:
    text = step.get("stdout", "") + step.get("body", "")
    found = [h for h in dict.fromkeys(HASH.findall(text)) if h.lower() in txs]
    if not found:
        return "", ""
    links = "<br>".join(f'<a href="{TX}{esc(h)}"><code>{esc(short(h))}</code></a>' for h in found)
    blocks = "<br>".join(esc(txs[h.lower()]["block"]) for h in found)
    return links, blocks


def title_for(run: dict) -> str:
    mode = run.get("mode")
    if mode == "traction":
        return f"Latest run: {run.get('calls')} calls on the tab, one settlement"
    if mode == "lifecycle":
        return "Full lifecycle: calls, settlement, revoke, refusal"
    return "Local test: a second seller built from the guide"


def render_run(run: dict, idx: int) -> str:
    wallet = run["wallet"]
    txs = {t["hash"].lower(): t for t in run.get("transactions", [])}
    checks = run.get("checks", {})
    ok = sum(1 for v in checks.values() if v)
    rows = []
    for i, s in enumerate(run["steps"], 1):
        label = s["label"]
        proves = PROVES.get(label) or ("Served on the tab, no payment in the request."
                                       if label.startswith("call") else "")
        code, result = describe(s, wallet)
        links, blocks = tx_cell(s, txs)
        bad = "" if s.get("ok", True) else ' class="bad"'
        rows.append(
            f"<tr{bad}><td>{i}</td><td><code>{esc(label)}</code></td><td>{esc(proves)}</td>"
            f"<td><code>{esc(code)}</code></td><td>{esc(result)}</td><td>{links}</td>"
            f"<td>{blocks}</td></tr>")
    led = run.get("ledger") or {}
    facts = [f"<li>Recorded <strong>{esc(run['generated_at'].replace('T', ' ').replace('Z', ' UTC'))}</strong></li>",
             f"<li>Agent wallet <a href=\"{ADDR}{esc(wallet)}\"><code>{esc(short(wallet))}</code></a></li>"]
    if led:
        charged, settled = led["charged_delta_usd"], led["settled_delta_usd"]
        facts.append(f"<li>{esc(led['calls_delta'])} calls · charged {usd(charged)}"
                     f" · settled {usd(settled)} in this run</li>")
    if run.get("repo_head"):
        facts.append(f"<li>Code <a href=\"{REPO_URL}/tree/{esc(run['repo_head'])}\">"
                     f"<code>{esc(run['repo_head'][:7])}</code></a></li>")
    facts.append(f"<li>Runner checks <strong>{ok}/{len(checks)}</strong> passed</li>")
    note = (f'<p class="note">{esc(run["note"])}</p>' if run.get("note") else "")
    check_items = "".join(
        f'<li class="{"ok" if v else "bad"}">{"✓" if v else "✗"} <code>{esc(k)}</code></li>'
        for k, v in checks.items())
    tx_rows = "".join(
        f"<tr><td><a href=\"{TX}{esc(t['hash'])}\"><code>{esc(t['hash'])}</code></a></td>"
        f"<td>{esc(t['block'])}</td><td>{esc(t['status'])}</td>"
        f"<td>{'yes' if t.get('erc8021_tag') else 'no'}</td><td>{esc(t.get('logs'))}</td></tr>"
        for t in run.get("transactions", []))
    return f"""
<section id="{esc(run.get('mode', f'run-{idx}'))}">
  <h2>{esc(title_for(run))}</h2>
  {note}
  <ul class="facts">{''.join(facts)}</ul>
  <div class="scroll"><table>
    <thead><tr><th>#</th><th>Step</th><th>What it shows</th><th>Code</th><th>Result</th><th>Tx</th><th>Block</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table></div>
  <h3>Transactions, re-read from chain after the run</h3>
  <div class="scroll"><table>
    <thead><tr><th>Hash</th><th>Block</th><th>Status</th><th>ERC-8021 tag</th><th>Logs</th></tr></thead>
    <tbody>{tx_rows}</tbody>
  </table></div>
  <details><summary>Runner checks ({ok}/{len(checks)})</summary><ul class="checks">{check_items}</ul></details>
</section>"""


CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--mut:#6b6a66;--line:#e4e1da;--acc:#1f6f4a;--bad:#a23b2a;--code:#f1eee7}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--fg:#ecebe6;--mut:#9c9a93;--line:#2c2b28;--acc:#6fcf9a;--bad:#ff8a73;--code:#22211f}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:40px 20px 80px}
h1{font-size:2rem;margin:0 0 .25rem;letter-spacing:-.01em}
h2{font-size:1.3rem;margin:3rem 0 .5rem;padding-top:1rem;border-top:1px solid var(--line)}
h3{font-size:1rem;margin:1.5rem 0 .5rem;color:var(--mut)}
.lede{font-size:1.15rem;margin:.25rem 0 1rem}
p,li{max-width:70ch}
a{color:var(--acc)}
code{font:13px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--code);padding:1px 4px;border-radius:3px}
.facts{list-style:none;padding:0;display:flex;flex-wrap:wrap;gap:.25rem 1.5rem;color:var(--mut);font-size:.92rem}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;vertical-align:top;padding:.45rem .5rem;border-bottom:1px solid var(--line)}
th{font-weight:600;color:var(--mut);white-space:nowrap}
tr.bad td{color:var(--bad)}
td code{white-space:nowrap}
.checks{columns:2;list-style:none;padding:0}
.checks .ok{color:var(--acc)} .checks .bad{color:var(--bad)}
.note{border-left:3px solid var(--bad);padding:.25rem .75rem;color:var(--fg)}
footer{margin-top:3rem;color:var(--mut);font-size:.9rem}
"""


def render(runs: list[dict]) -> str:
    first = runs[0]
    agent_id = None
    for s in first["steps"]:
        if s["label"] == "terms":
            try:
                agent_id = json.loads(s["body"]).get("erc8004AgentId")
            except ValueError:
                pass
    ident = (f'ERC-8004 agent <strong>{esc(agent_id)}</strong> in the '
             f'<a href="{ADDR}{ERC8004_REGISTRY}">Celo identity registry</a>' if agent_id else "")
    toc = "".join(f'<li><a href="#{esc(r.get("mode", f"run-{i}"))}">{esc(title_for(r))}</a></li>'
                  for i, r in enumerate(runs))
    sections = "".join(render_run(r, i) for i, r in enumerate(runs))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>TAB — onchain proof</title>
<style>{CSS}</style>
</head>
<body>
<main>
<h1>TAB</h1>
<p class="lede">Credit lines for agents, collateralised by an Altana spend cap. On Celo mainnet.</p>
<p>A seller serves an agent now and gets paid later, as long as the agent holds a live, capped
Altana session key. The calls go on a tab, the agent settles in one ERC-8021-tagged USDT transfer,
and revoking the key cuts service in one transaction.
This page shows the recorded runs. {ident}.
Source and runner: <a href="{REPO_URL}">{REPO_URL.removeprefix('https://')}</a>.</p>
<ul>{toc}</ul>
<p>All runs are our own agent against our own seller. They show the mechanism working on mainnet,
not outside demand.</p>
{sections}
<footer>
Generated by <code>docs/build_page.py</code> from <code>evidence/run.json</code> and
<code>evidence/runs/</code>; nothing on this page is typed by hand. Check any hash yourself:
<code>cast receipt &lt;hash&gt; --rpc-url https://forno.celo.org</code>.
No scripts, fonts or trackers load on this page.
</footer>
</main>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs/index.html"))
    args = ap.parse_args()
    page = render(load_runs())
    Path(args.out).write_text(page)
    print(f"wrote {args.out} ({len(page)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
