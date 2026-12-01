import "dotenv/config";
/**
 * TAB reference seller (Hono): a $0.02 invoice parser served on tab terms.
 *
 * Admission and settlement live in ./gate.ts; this file only decides what is
 * sold. Agents that fail admission get a machine-readable reason
 * (bad_signature, no_altana_key, key_expired, tab_limit, …).
 *
 * REQUIRE_SELF=true adds an optional Self Agent ID proof-of-human check on
 * top of the Altana session key. It is off by default: the key is the credit
 * signal.
 */
import { serve } from "@hono/node-server";
import { Hono } from "hono";
import { SelfAgentVerifier } from "@selfxyz/agent-sdk";
import { PORT } from "./config.js";
import { createTab, type SelfCheck, type TabEnv } from "./gate.js";
import { parseInvoice } from "./invoice.js";

const REQUIRE_SELF = process.env.REQUIRE_SELF === "true";

function selfCheck(): SelfCheck {
  const verifier = new SelfAgentVerifier({ network: "mainnet", maxAgentsPerHuman: 1 });
  return async (req) => {
    // The verifier enforces hasHumanProof && isProofFresh.
    const r = await verifier.verify(req);
    return {
      valid: r.valid,
      agentAddress: r.agentAddress,
      nullifier: r.nullifier ? r.nullifier.toString() : undefined,
      error: r.error,
    };
  };
}

const tab = createTab({
  name: "TAB — net terms for agents",
  self: REQUIRE_SELF ? selfCheck() : undefined,
});

const app = new Hono<TabEnv>();
app.route("/", tab.routes);

/** The paid work: parse a plain-text invoice, charged to the caller's tab. */
app.post("/api/parse", tab.gate, async (c) => {
  const t = c.get("tab");
  return c.json({
    ok: true,
    invoice: parseInvoice(await c.req.text()),
    priceUsd: t.priceUsd,
    outstandingUsd: t.outstandingAfterUsd,
    limitUsd: t.limitUsd,
    settledNote: "settle via POST /tab/settle-record (agent-initiated)",
  });
});

/** What a visitor (or an agent) sees at the root: the terms of service. */
app.get("/", (c) => {
  const { terms, admission } = tab.terms();
  return c.json({
    service: "TAB — net terms for agents",
    chain: "celo-mainnet (42220)",
    erc8004AgentId: 10081,
    terms,
    admission,
    routes: {
      "POST /api/parse": "invoice text -> fields, charged to your tab",
      "GET /tab/terms": "price, credit limit, payTo",
      "GET /tab/summary": "open tabs",
      "POST /tab/settle-record": "{agent, txHash} -> credited from onchain Transfer logs",
      "GET /tab/health": "liveness + chain head",
    },
    source: "https://github.com/itsolaph/tabline",
  });
});

serve({ fetch: app.fetch, port: PORT, hostname: process.env.HOST ?? "127.0.0.1" }, (info) => {
  console.log(`[tab-seller] listening on :${info.port} — price/call $${tab.priceUsd}`);
});
