/**
 * The smallest TAB seller: one paid route, sold on tab terms.
 *
 *   SELLER_ADDRESS=0xYourPayout PORT=8792 LEDGER_PATH=./data/min-ledger.json \
 *   PRICE_PER_CALL_USD=0.01 MAX_OUTSTANDING_USD=0.50 npm run seller:min
 *
 * Swap the handler for whatever you sell. Everything about admission,
 * the credit limit and settlement comes from createTab().
 */
import "dotenv/config";
import { serve } from "@hono/node-server";
import { Hono } from "hono";
import { createTab, type TabEnv } from "../src/gate.js";

const tab = createTab({ name: process.env.SELLER_NAME ?? "text-stats (TAB example seller)" });
if (!tab.payTo) throw new Error("set SELLER_ADDRESS to the address that should receive settlements");

const app = new Hono<TabEnv>();
app.route("/", tab.routes); // GET /tab/terms, GET /tab/summary, POST /tab/settle-record, GET /tab/health
app.get("/", (c) => c.json({ ...tab.terms(), routes: { "POST /api/stats": "text -> word/char/line counts" } }));

// The paid work. Replace with your own; it is charged only if it answers < 400.
app.post("/api/stats", tab.gate, async (c) => {
  const text = await c.req.text();
  const t = c.get("tab");
  return c.json({
    ok: true,
    stats: {
      chars: text.length,
      words: text.split(/\s+/).filter(Boolean).length,
      lines: text === "" ? 0 : text.split("\n").length,
    },
    priceUsd: t.priceUsd,
    outstandingUsd: t.outstandingAfterUsd,
    limitUsd: t.limitUsd,
  });
});

const port = Number(process.env.PORT ?? 8792);
serve({ fetch: app.fetch, port, hostname: process.env.HOST ?? "127.0.0.1" }, (info) => {
  console.log(`[tab-seller-min] :${info.port} price $${tab.priceUsd}/call, limit $${tab.limitUsd}, payTo ${tab.payTo}`);
});
