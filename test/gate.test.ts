/**
 * Gate tests: a full HTTP round trip through createTab() with the chain reads
 * stubbed out. Covers what a third-party seller relies on: signed admission,
 * key checks, the credit limit, charge-on-success, and settlement crediting.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Hono } from "hono";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { createTab, type TabEnv } from "../src/gate.js";
import { createLedger } from "../src/ledger.js";
import { signRequest } from "../src/reqsig.js";
import type { AltanaKeyStatus } from "../src/onchain.js";

const SESSION_KEY = generatePrivateKey();
const PUBKEY = privateKeyToAccount(SESSION_KEY).publicKey;
const WALLET = "0x1111111111111111111111111111111111111111";
const PAY_TO = "0x2222222222222222222222222222222222222222";
const TX = "0x" + "ab".repeat(32);

function setup(opts: { key?: Partial<AltanaKeyStatus>; paidBase?: bigint; limitUsd?: number; failWith?: number } = {}) {
  const ledger = createLedger(join(mkdtempSync(join(tmpdir(), "tab-gate-")), "ledger.json"), 0.01);
  const tab = createTab({
    priceUsd: 0.01,
    limitUsd: opts.limitUsd ?? 0.03,
    payTo: PAY_TO,
    ledger,
    checkKey: async (wallet) => ({
      wallet,
      keyOnAccount: true,
      keyStoreValid: true,
      expiry: Math.floor(Date.now() / 1000) + 3600,
      ...opts.key,
    }),
    paidInTx: async () => opts.paidBase ?? 0n,
  });
  const app = new Hono<TabEnv>();
  app.route("/", tab.routes);
  app.post("/api/stats", tab.gate, async (c) => {
    if (opts.failWith) return c.json({ error: "boom" }, opts.failWith as 500);
    return c.json({ ok: true, words: (await c.req.text()).split(" ").length, after: c.get("tab").outstandingAfterUsd });
  });
  return { app, ledger };
}

async function signedCall(app: Hono<TabEnv>, body = "one two three", key = SESSION_KEY) {
  const sig = await signRequest(key, "POST", "/api/stats", body);
  return app.request("/api/stats", {
    method: "POST",
    body,
    headers: { "content-type": "text/plain", "x-tab-wallet": WALLET, "x-tab-session-key": PUBKEY, ...sig },
  });
}

test("terms publish price, limit and payTo", async () => {
  const { app } = setup();
  const t = (await (await app.request("/tab/terms")).json()) as { terms: Record<string, unknown> };
  assert.equal(t.terms.priceUsdPerCall, 0.01);
  assert.equal(t.terms.creditLimitUsd, 0.03);
  assert.equal(t.terms.payTo, PAY_TO);
});

test("a signed call with a live key is served and charged", async () => {
  const { app, ledger } = setup();
  const r = await signedCall(app);
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("x-tab-outstanding-usd"), "0.01");
  const j = (await r.json()) as { words: number; after: number };
  assert.equal(j.words, 3);
  assert.equal(j.after, 0.01);
  assert.equal(ledger.tabFor(WALLET).chargeCount, 1);
});

test("missing headers and foreign signatures get 401, no charge", async () => {
  const { app, ledger } = setup();
  const bare = await app.request("/api/stats", { method: "POST", body: "x" });
  assert.equal(bare.status, 401);
  const forged = await signedCall(app, "x", generatePrivateKey());
  assert.equal(forged.status, 401);
  assert.equal(((await forged.json()) as { error: string }).error, "wrong_signer");
  assert.equal(ledger.tabFor(WALLET).chargeCount, 0);
});

test("a revoked key is refused with no_altana_key", async () => {
  const { app } = setup({ key: { keyOnAccount: false, keyStoreValid: false } });
  const r = await signedCall(app);
  assert.equal(r.status, 403);
  assert.equal(((await r.json()) as { error: string }).error, "no_altana_key");
});

test("the credit limit stops service until the tab is paid", async () => {
  const { app } = setup({ limitUsd: 0.03 });
  for (let i = 0; i < 3; i++) assert.equal((await signedCall(app, `call ${i}`)).status, 200);
  const r = await signedCall(app, "one too many");
  assert.equal(r.status, 403);
  const j = (await r.json()) as { error: string; outstandingUsd: number };
  assert.equal(j.error, "tab_limit");
  assert.equal(j.outstandingUsd, 0.03);
});

test("a failing handler is not charged", async () => {
  const { app, ledger } = setup({ failWith: 500 });
  assert.equal((await signedCall(app)).status, 500);
  assert.equal(ledger.tabFor(WALLET).chargeCount, 0);
});

test("settlement credits what the chain says, once per tx", async () => {
  const { app, ledger } = setup({ paidBase: 20_000n }); // 0.02 USDT on chain
  await signedCall(app, "a");
  await signedCall(app, "b");
  await signedCall(app, "c"); // 0.03 owed
  const post = (body: unknown) =>
    app.request("/tab/settle-record", { method: "POST", body: JSON.stringify(body), headers: { "content-type": "application/json" } });
  const r = await post({ agent: WALLET, amountUsd: 0.03, txHash: TX });
  assert.equal(r.status, 200);
  const j = (await r.json()) as { verifiedOnchainUsd: number; outstandingUsd: number };
  assert.equal(j.verifiedOnchainUsd, 0.02); // the claim said 0.03; the chain says 0.02
  assert.equal(j.outstandingUsd, 0.01);
  assert.equal((await post({ agent: WALLET, txHash: TX })).status, 409);
  assert.equal((await post({ agent: "nope", txHash: TX })).status, 400);
  assert.equal(ledger.tabFor(WALLET).settledUsd, 0.02);
});

test("a tx with no payment to payTo is not credited", async () => {
  const { app } = setup({ paidBase: 0n });
  await signedCall(app);
  const r = await app.request("/tab/settle-record", {
    method: "POST",
    body: JSON.stringify({ agent: WALLET, txHash: TX }),
    headers: { "content-type": "application/json" },
  });
  assert.equal(r.status, 402);
});
