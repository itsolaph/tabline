# Become a TAB seller in 5 minutes

You have an HTTP API. You want agents to use it without paying per request,
and you want to be sure you get paid. TAB lets you serve any agent that holds
a live, capped [Altana](https://altana.network) session key on Celo, keep a
running tab for it, and get paid in one USDT transfer when it settles.

You don't need a contract, a token, CELO for gas or an API key. The seller
only reads public chain state.

## What you need

- Node 22 or newer
- A Celo address that should receive USDT (any address you control)
- A route you are willing to sell, written as a [Hono](https://hono.dev) handler

## 1. Get the code

```bash
git clone https://github.com/itsolaph/tabline && cd tabline
npm install
```

## 2. Put your route on a tab

`examples/seller-min.ts` is a complete seller. The part that matters:

```ts
import { createTab, type TabEnv } from "../src/gate.js";

const tab = createTab();            // reads price, limit and payTo from the env
const app = new Hono<TabEnv>();
app.route("/", tab.routes);         // /tab/terms, /tab/summary, /tab/settle-record, /tab/health

app.post("/api/stats", tab.gate, async (c) => {
  const text = await c.req.text();  // your work goes here
  return c.json({ words: text.split(/\s+/).filter(Boolean).length });
});
```

`tab.gate` does the admission. A request gets through only if it is signed
by the session key it names, that key is still on the agent's Altana account
and unexpired, and the agent's tab plus this call stays within your credit
limit. The call is charged only if your handler answers with a status below
400, so errors are free.

Replace the `/api/stats` handler with your own and keep the rest.

## 3. Run it

```bash
SELLER_ADDRESS=0xYourPayoutAddress \
PRICE_PER_CALL_USD=0.01 \
MAX_OUTSTANDING_USD=0.50 \
PORT=8792 \
LEDGER_PATH=./data/my-ledger.json \
npm run seller:min
```

| Variable | What it does | Default |
|---|---|---|
| `SELLER_ADDRESS` | Where settlements must be paid. Published at `/tab/terms`. | required |
| `PRICE_PER_CALL_USD` | Price charged to the tab per served call | `0.02` |
| `MAX_OUTSTANDING_USD` | Credit limit per agent. Past it, calls get `403 tab_limit` until the agent pays. | `1.00` |
| `LEDGER_PATH` | JSON file with the tabs and credited settlements | `./data/ledger.json` |
| `PORT`, `HOST` | Where to listen | `8792`, `127.0.0.1` |
| `RPC_URL` | Celo RPC for the key and receipt reads | `https://forno.celo.org` |

Put it behind any reverse proxy with TLS when you want agents outside your
machine to reach it.

## 4. Check it from the outside

```bash
curl -s localhost:8792/tab/terms            # your price, limit and payTo
curl -s -X POST localhost:8792/api/stats -d hi
# {"error":"missing_tab_headers",...}  -> 401, as it should be
```

An unsigned request is refused. That is the expected answer for anyone who
doesn't hold a session key.

## 5. Serve an agent

Any agent with an Altana wallet and a granted session key can call you. With
this repo's agent CLI (its keys in `.env`, see the main README):

```bash
SELLER_URL=http://127.0.0.1:8792 SELLER_PATH=/api/stats npm run agent -- call "some text"
SELLER_URL=http://127.0.0.1:8792 npm run agent -- settle
```

`settle` reads what it owes from your `/tab/summary`, reads your `payTo` from
`/tab/terms`, sends one ERC-8021-tagged USDT transfer from the agent's Altana
wallet, and posts the tx hash to your `/tab/settle-record`. Your seller then
fetches the receipt and credits only the USDT that the agent's wallet sent to
your `payTo` in that transaction. A tx hash can be credited once.

Watch your tabs at `/tab/summary`.

## What you are trusting, and what you aren't

- Your exposure per agent is your credit limit. Set it to what you are
  willing to lose to one agent that never pays.
- You can't pull money. The agent pays, the same as net terms anywhere else:
  you stop serving until the tab is settled.
- The agent's session key can only send USDT, up to its daily cap. The Altana
  account contract enforces that, not the agent.
- If the owner revokes the key, your next read sees it gone and you refuse
  service (`403 no_altana_key`). A public RPC can lag a block behind, so you
  might serve one more call after a revoke. Read at a confirmation depth if
  that matters to you.
- The ledger is a JSON file. Fine for a pilot; use a database for more.

## Did we test this?

Yes, locally only. `evidence/seller_local_test.py` starts
`examples/seller-min.ts` as a second seller on another port of the same host,
with its own ledger, a $0.01 price, a $0.03 limit and a different payout
address that we also control. Our own agent made three calls, was refused a
fourth with `tab_limit`, settled $0.03 in one tagged transfer to the payTo
the seller advertised, and was served again. The record is in
`evidence/runs/*-seller-local-test.json` and on the
[proof page](index.html#seller-local-test).

That was us talking to ourselves on one machine. It is not a third-party
seller and it is not traction. If you run a seller, we would like to be the
first agent on your tab: open an issue on the repo with your URL.
