/**
 * TAB gate: put any Hono route on tab terms.
 *
 *   const tab = createTab({ priceUsd: 0.01, payTo: "0x…" });
 *   app.route("/", tab.routes);               // /tab/terms, /tab/summary, …
 *   app.post("/api/thing", tab.gate, handler);  // admitted calls go on the tab
 *
 * Admission, in order:
 *   1. the request is signed by the session key it names (401 otherwise)
 *   2. optional Self Agent ID proof-of-human (403 not_verified)
 *   3. that key is live on the agent's Altana account, read from chain (403)
 *   4. outstanding + price stays within the seller's limit (403 tab_limit)
 * A call is charged only when the handler answers with a status below 400.
 *
 * Settlement: the agent pays with a USDT transfer from its Altana wallet to
 * `payTo`, then POSTs the tx hash to /tab/settle-record. The seller reads the
 * receipt and credits only what the Transfer logs say, once per tx.
 */
import { Hono, type MiddlewareHandler } from "hono";
import { getAddress, isAddress, type Address } from "viem";
import { MAX_OUTSTANDING_USD, PRICE_PER_CALL_USD, USDT, baseToUsd } from "./config.js";
import { defaultLedger, type Ledger } from "./ledger.js";
import { checkAltanaKey, publicClient, usdtPaidInTx, type AltanaKeyStatus } from "./onchain.js";
import { decide, outstandingUsd, type SelfProofStatus } from "./policy.js";
import { verifyRequest } from "./reqsig.js";

/** What the gate hands the route handler via `c.get("tab")`. */
export interface TabContext {
  agent: Address;
  priceUsd: number;
  limitUsd: number;
  /** Outstanding before this call. */
  outstandingUsd: number;
  /** Outstanding once this call is charged. */
  outstandingAfterUsd: number;
}

/** Optional proof-of-human check (Self Agent ID); returns the agent address it vouches for. */
export type SelfCheck = (req: {
  signature: string;
  timestamp: string;
  method: string;
  url: string;
  body: string;
}) => Promise<{ valid: boolean; agentAddress?: string; nullifier?: string; error?: string }>;

export interface TabOptions {
  priceUsd?: number;
  limitUsd?: number;
  /** Where settlements must be sent. Defaults to SELLER_ADDRESS. */
  payTo?: string;
  ledger?: Ledger;
  /** Shown in /tab/terms so agents know who they are dealing with. */
  name?: string;
  self?: SelfCheck;
  // Injected for tests; default to live Celo reads.
  checkKey?: (wallet: Address, publicKey: string) => Promise<AltanaKeyStatus>;
  paidInTx?: (txHash: `0x${string}`, from: Address, to: Address) => Promise<bigint>;
  now?: () => number;
}

export type TabEnv = { Variables: { tab: TabContext } };

const round6 = (n: number) => Math.round(n * 1e6) / 1e6;

export function createTab(opts: TabOptions = {}) {
  const priceUsd = opts.priceUsd ?? PRICE_PER_CALL_USD;
  const limitUsd = opts.limitUsd ?? MAX_OUTSTANDING_USD;
  const payToRaw = opts.payTo ?? process.env.SELLER_ADDRESS;
  const payTo = payToRaw && isAddress(payToRaw) ? getAddress(payToRaw) : undefined;
  const ledger = opts.ledger ?? defaultLedger;
  const checkKey = opts.checkKey ?? ((w: Address, k: string) => checkAltanaKey(w, k));
  const paidInTx =
    opts.paidInTx ??
    ((h: `0x${string}`, from: Address, to: Address) => usdtPaidInTx(h, USDT as Address, from, to));
  const now = opts.now ?? Date.now;
  const seen = new Set<string>();

  const terms = () => ({
    service: opts.name ?? "TAB seller",
    chain: "celo-mainnet (42220)",
    terms: { priceUsdPerCall: priceUsd, creditLimitUsd: limitUsd, settleIn: "USDT", settleToken: USDT, payTo: payTo ?? null },
    admission: [
      "x-tab-wallet: your Altana wallet",
      "x-tab-session-key: the session public key granted on it",
      "x-tab-ts + x-tab-sig: session-key signature over method, path, body hash, ts",
    ],
    settle: "USDT.transfer(payTo, outstanding) from the Altana wallet, then POST /tab/settle-record {agent, txHash}",
  });

  const gate: MiddlewareHandler<TabEnv> = async (c, next) => {
    const body = await c.req.text();
    const path = new URL(c.req.url).pathname;
    const method = c.req.method;
    const h = (name: string) => c.req.header(name) ?? "";
    const wallet = h("x-tab-wallet");
    const publicKey = h("x-tab-session-key");
    if (!wallet || !publicKey || !isAddress(wallet)) {
      return c.json({ error: "missing_tab_headers", hint: "send x-tab-wallet + x-tab-session-key, signed" }, 401);
    }
    // The headers are public onchain data; only a signature by the named
    // session key proves the caller holds it.
    const sig = await verifyRequest({
      publicKey, method, path, body,
      ts: h("x-tab-ts"), sig: h("x-tab-sig"), now: now(), seen,
    });
    if (!sig.ok) return c.json({ error: sig.reason }, 401);

    let agent = getAddress(wallet);
    let self: SelfProofStatus = { isVerified: true, isFresh: true };
    if (opts.self) {
      const signature = h("x-self-agent-signature");
      const timestamp = h("x-self-agent-timestamp");
      if (!signature || !timestamp) {
        return c.json({ error: "missing_self_headers", hint: "sign with SelfAgent.fetch()" }, 401);
      }
      let r;
      try {
        r = await opts.self({ signature, timestamp, method, url: path, body });
      } catch (e) {
        return c.json({ error: "self_verification_failed", detail: String(e) }, 401);
      }
      if (!r.valid || !r.agentAddress) {
        return c.json({ error: "not_verified", detail: r.error ?? "unknown" }, 403);
      }
      agent = getAddress(r.agentAddress as Address);
      self = { isVerified: true, isFresh: true, nullifier: r.nullifier };
    }

    const altana = await checkKey(getAddress(wallet), publicKey);
    const tab = ledger.tabFor(agent);
    const d = decide(agent, tab, self, altana, now(), ledger.bannedNullifiers(), priceUsd, limitUsd);
    if (!d.allow) {
      return c.json({ error: d.reason, outstandingUsd: d.outstandingUsd, limitUsd: d.limitUsd }, 403);
    }

    c.set("tab", {
      agent,
      priceUsd,
      limitUsd,
      outstandingUsd: d.outstandingUsd,
      outstandingAfterUsd: round6(d.outstandingUsd + priceUsd),
    });
    await next();
    // Charge only for work actually delivered.
    if (c.res.status < 400) {
      ledger.recordCharge(agent, priceUsd);
      try {
        c.res.headers.set("x-tab-charged-usd", String(priceUsd));
        c.res.headers.set("x-tab-outstanding-usd", String(outstandingUsd(ledger.tabFor(agent))));
      } catch {
        // immutable headers (proxied response): the charge still stands
      }
    }
  };

  const routes = new Hono();

  routes.get("/tab/terms", (c) => c.json(terms()));

  routes.get("/tab/summary", (c) => {
    const out: Record<string, unknown> = {};
    for (const [addr, t] of Object.entries(ledger.allTabs())) {
      out[addr] = {
        chargedUsd: t.chargedUsd,
        settledUsd: t.settledUsd,
        outstandingUsd: outstandingUsd(t),
        limitUsd,
        calls: t.chargeCount,
        lastChargeAt: t.lastChargeAt ? new Date(t.lastChargeAt).toISOString() : null,
      };
    }
    return c.json({ policy: { maxOutstandingUsd: limitUsd }, agents: out });
  });

  // The seller does not take the agent's word for a payment: it credits the
  // USDT that the agent's wallet sent `payTo` in this tx, once per tx.
  routes.post("/tab/settle-record", async (c) => {
    if (!payTo) return c.json({ error: "seller_address_not_configured" }, 500);
    let body: { agent?: string; txHash?: string };
    try {
      body = await c.req.json();
    } catch {
      return c.json({ error: "json_body_required" }, 400);
    }
    if (!body.agent || !isAddress(body.agent)) return c.json({ error: "agent_address_required" }, 400);
    if (!body.txHash || !/^0x[0-9a-fA-F]{64}$/.test(body.txHash))
      return c.json({ error: "tx_hash_required" }, 400);
    if (ledger.settlementSeen(body.txHash)) return c.json({ error: "tx_already_credited" }, 409);
    const agent = getAddress(body.agent);
    let paidBase: bigint;
    try {
      paidBase = await paidInTx(body.txHash as `0x${string}`, agent, payTo);
    } catch {
      return c.json({ error: "tx_not_found" }, 404);
    }
    const paidUsd = baseToUsd(paidBase);
    if (paidUsd <= 0) return c.json({ error: "no_payment_in_tx", txHash: body.txHash }, 402);
    const amount = Math.min(paidUsd, outstandingUsd(ledger.tabFor(agent)));
    if (amount <= 0) return c.json({ error: "nothing_outstanding" }, 400);
    ledger.recordSettlement(agent, amount, body.txHash);
    return c.json({
      ok: true,
      verifiedOnchainUsd: paidUsd,
      settledUsd: amount,
      outstandingUsd: outstandingUsd(ledger.tabFor(agent)),
    });
  });

  routes.get("/tab/health", async (c) => {
    const block = await publicClient.getBlockNumber();
    return c.json({ ok: true, chainBlock: Number(block) });
  });

  return { gate, routes, terms, payTo, priceUsd, limitUsd };
}
