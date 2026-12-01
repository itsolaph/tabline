# TAB

Credit lines for agents, collateralised by an Altana spend cap. On Celo mainnet.

TAB is for x402-style paid APIs: instead of a signed payment on every request,
the seller serves the agent on credit, backed by the agent's capped
[Altana](https://altana.network) session key, and the agent pays the whole tab
later in one ERC-8021-tagged USDT transfer.

Proof page with every recorded step and transaction:
[`docs/index.html`](docs/index.html), served at
https://itsolaph.github.io/tabline/ once Pages is switched on (see
[Publishing the proof page](#publishing-the-proof-page)).

| Judging criterion | Evidence |
|---|---|
| Quality of execution | Full loop on mainnet, checked by a runner that re-reads every hash from chain (15/15 checks): settlement [`0xac545b27…cc47`](https://celoscan.io/tx/0xac545b27f5aad817acc710c28bfdbfe7a7a132a1e1a3f93e7611bb7c551bcc47) (block 84227794, ERC-8021 tagged), revoke [`0xcaf6044e…da0a`](https://celoscan.io/tx/0xcaf6044e9d49ca81e804d2d0e2d8b8b419f1d5128aecdc350d9ee1c999adda0a) (block 84227801), then the next call gets `403 no_altana_key`. A forged signature gets `401`. 26 unit tests. |
| Clear value proposition | Sellers get net terms they can trust without knowing who the agent is: the credit is bounded by their own limit, the agent's spending is bounded onchain by the Altana cap, and one revoke ends it. Any seller can add it to a route in a few lines ([seller guide](docs/SELLER.md)). |
| Initial traction with tagged onchain activity | Latest run, 1 Dec 2026: 10 varied calls on the live seller, settled at $0.20 in one tagged transfer, [`0x03d3fb55…210e`](https://celoscan.io/tx/0x03d3fb55d8812f81a7ded03c0271df24d9e9258b435ffc113b8c22893671210e) (block 84246999). The seller's ledger now shows 45 calls, $0.90 charged and $0.90 settled. All of it is our own agent using our own seller. |
| Named user with a real job done | Not yet. The agent is a public identity, [ERC-8004 agent 10081](https://celoscan.io/tx/0xc9c9669cf24f7175a01fae78a1253f95f81c28904cb1f58ea609f2806bc85d45) on Celo, owned by the agent wallet, and its record lists the live seller. The seller side is ready for an outside seller ([guide](docs/SELLER.md)), and it has only been tested locally against a second seller we ran ourselves. |

## How it works

A buyer an API already trusts shouldn't need a signed payment on every
request, and the seller shouldn't have to eat a transaction for every
two-cent call. Businesses fix this with net terms: serve now, invoice later.
Agents don't get net terms, because nobody knows who they are, and if they
don't pay there's no way to make them.

TAB doesn't ask who they are. The seller checks one thing onchain: does the
agent have a live, capped Altana session key on its wallet? If it does, it
gets a tab.

- Calls go on the tab, with no payment per request. The seller records the
  price of each call, up to a credit limit it sets itself.
- Settlement is one USDT transfer from the agent's Altana wallet, signed by
  the session key and tagged with ERC-8021.
- The owner holds the kill switch. Revoking the session key takes one
  transaction, and the seller rejects the very next call.
- The cap is enforced, not promised. The Altana account contract limits the
  session key to USDT `transfer`, up to the daily cap.

```
agent                                   seller                          Celo
  │ POST /api/parse                        │                              │
  │  x-tab-wallet, x-tab-session-key       │                              │
  │  x-tab-ts, x-tab-sig ─────────────────►│ 1. signature by that key?    │
  │                                        │ 2. key on the account? ─────►│ Altana account
  │                                        │    expired? ◄────────────────│
  │                                        │ 3. owed + price ≤ limit?     │
  │ ◄──────────── 200 + result, tab +price │                              │
  │                                        │                              │
  │ USDT.transfer(payTo, owed) + 8021 tag ───────────────────────────────►│ cap enforced here
  │ POST /tab/settle-record {txHash} ─────►│ 4. read the Transfer logs ──►│
  │ ◄───────────── credited what was paid  │                              │
```

1. Request signature. The wallet and session key in the headers are public
   onchain data, so on their own they prove nothing. Every call is signed by
   the session key over the method, path, body hash and a timestamp. Stale,
   replayed or wrong-signer requests get a `401`.
2. Key check. The seller reads the Altana account to see whether it still
   holds the key and when it expires. Revoked or expired means `403`.
3. Credit limit. Owed amount plus the price has to stay within the seller's
   limit. Otherwise the call gets `403 tab_limit` until the agent pays.
4. Settlement check. The seller fetches the receipt, adds up the USDT
   `Transfer` logs from the agent's wallet to its own payout address, and
   credits only that. Each transaction can be credited once.

The reference seller sells a small invoice parser at $0.02 a call: vendor,
number, dates, total and currency from labelled or free-form text. It is
deterministic on purpose, since the point is the payment terms.

## On chain

| What | Transaction |
|---|---|
| Live session: USDT `transfer` only, $5/day, expires 2026-12-11 12:40 UTC | grant [`0x86c883ee…6b08`](https://celoscan.io/tx/0x86c883eeb2080d6fe48f9f032f046b128c9b8de01fbdbd653d3d18da81af6b08), block 84228049 |
| 10 calls settled in one tagged transfer ($0.20) | [`0x03d3fb55…210e`](https://celoscan.io/tx/0x03d3fb55d8812f81a7ded03c0271df24d9e9258b435ffc113b8c22893671210e), block 84246999 |
| 3 calls settled ($0.06), then the key revoked | [`0xac545b27…cc47`](https://celoscan.io/tx/0xac545b27f5aad817acc710c28bfdbfe7a7a132a1e1a3f93e7611bb7c551bcc47), [`0xcaf6044e…da0a`](https://celoscan.io/tx/0xcaf6044e9d49ca81e804d2d0e2d8b8b419f1d5128aecdc350d9ee1c999adda0a) |
| Local test: a second seller settled at $0.03 to its own payTo | [`0x8b638d7b…8fcb`](https://celoscan.io/tx/0x8b638d7be42f36ddef2c7cd58a5803c93d6f5d0feb53703cf869269f78338fcb), block 84246810 |
| ERC-8004 identity minted through Altana `registerErc8004Agent` (agent 10081) | [`0xc9c9669c…5d45`](https://celoscan.io/tx/0xc9c9669cf24f7175a01fae78a1253f95f81c28904cb1f58ea609f2806bc85d45) |
| Identity record with the live `tab-api` endpoint | [`0xb0795ac0…b197`](https://celoscan.io/tx/0xb0795ac0664099f61759dc18b26e742afa86947ad04e04fa35f8b545bff9b197) |

Agent wallet: [`0x5aeC9aC78bb3E045d2f85e311aD3385B8116d0c5`](https://celoscan.io/address/0x5aeC9aC78bb3E045d2f85e311aD3385B8116d0c5)
· ERC-8004 registry: [`0x8004A169…a432`](https://celoscan.io/address/0x8004A169FB4a3325136EB29fA0ceB6D2e539a432)

The live seller is the `tab-api` endpoint in that ERC-8004 record. `GET /`
lists the terms and routes; `/api/parse` refuses anyone without a live Altana
session key and a valid signature by it.

## Run it

```bash
npm install
cp .env.example .env        # fill in keys; .env is gitignored
npm test                    # 26 tests: gate, policy, request signing, invoice parsing

npm run seller              # reference seller on http://127.0.0.1:8791
npm run seller:min          # the smallest seller, see docs/SELLER.md
npm run agent -- setup 5 7  # owner grants a $5/day, 7-day session key
npm run agent -- call       # one call on the tab
npm run agent -- settle     # pay the tab in one tagged USDT transfer
npm run agent -- revoke     # owner kills the key; the next call is refused
npm run agent -- register   # ERC-8004 identity for the wallet
```

The agent talks to `SELLER_URL` (and `SELLER_PATH` for the paid route), and
settles to the `payTo` the seller publishes at `/tab/terms`.

Record an evidence run and check every hash it prints:

```bash
python3 evidence/run.py --seller http://127.0.0.1:8791                    # ends with a revoke
python3 evidence/run.py --seller http://127.0.0.1:8791 --mode traction    # 10 calls, no revoke
python3 evidence/seller_local_test.py --pay-to 0xSecondAddress            # second seller, local
python3 docs/build_page.py                                                # rebuild docs/index.html
```

The runner re-reads every 32-byte hash it saw with `cast receipt`, keeps only
real, successful transactions, checks the settlement for its ERC-8021 suffix,
and exits non-zero unless all of its own checks pass. It refuses to start
while the tab is open, so its numbers are exact. The raw `evidence/run.json`
stays local; a copy with the seller URL redacted goes to `evidence/runs/`.

The owner key has to be fresh: Altana delegates the owner's EOA with
EIP-7702, and its first grant expects the account nonce to be 0. Fund it by
sending to it, and don't send transactions from it yourself.

The Altana relay takes its fee in USDT (about $0.005 per settlement), so the
agent never needs CELO. The owner pays the KeyStore registration in CELO.

## Publishing the proof page

`docs/` is ready for GitHub Pages. In the repo settings, under Pages, set the
source to "Deploy from a branch", branch `main`, folder `/docs`. The page has
no scripts, fonts or trackers.

## Layout

```
src/gate.ts        createTab(): admission middleware + /tab/* routes, for any seller
src/seller.ts      reference seller: /api/parse on tab
src/agent.ts       CLI: setup / call / settle / revoke / register / status
src/reqsig.ts      session-key request signing and verification
src/onchain.ts     chain reads: Altana key status, USDT paid in a tx
src/policy.ts      the admission decision (pure)
src/invoice.ts     the paid work: invoice field extraction
src/ledger.ts      JSON ledger, one file per seller
examples/          seller-min.ts, the smallest seller
evidence/          runners, redacted run records in runs/
docs/              proof page, its generator, seller guide
test/              unit tests
```

## Limits, stated plainly

- No outside users yet. Every call and settlement above is our own agent and
  our own seller, including the local second-seller test. The numbers show
  the mechanism working on mainnet, not demand. The settlement money goes
  from our agent wallet to our payout wallet, and we moved it back once to
  fund the latest run.
- Settlement is agent-initiated. A session key belongs to the agent, so the
  seller can't pull money. The seller's protection is the credit limit plus
  refusing service until the tab is paid, which is how net terms work
  anywhere else.
- The agent pays what the seller's `/tab/summary` says it owes, bounded by
  its daily cap. A production agent would keep its own count and compare.
- The ledger is a JSON file. A production seller would use a database and
  settle on a schedule.
- Revocation is final onchain, but a seller reading through a lagging public
  RPC can see it one block late and serve one more call. The runner waits for
  the read to converge; a production seller should read at a fixed
  confirmation depth.
- The revoke transaction comes from the Altana SDK and carries no ERC-8021
  tag. Settlements do.
- Each session grant pays the KeyStore registration fee (quoted in USD, paid
  in CELO, about 8.4 CELO at current prices), so rotating keys has a real
  cost.
- `REQUIRE_SELF=true` adds an optional Self Agent ID proof-of-human gate on
  top. It's off by default because TAB is meant to work without identity.

## Built with

[Altana SDK](https://www.npmjs.com/package/@altananetwork/sdk) (wallets,
session keys, ERC-8004),
[@celo/attribution-tags](https://www.npmjs.com/package/@celo/attribution-tags)
(ERC-8021), [viem](https://viem.sh), [Hono](https://hono.dev). Built for
Celo's Agents Open for Business, Altana Agent Wallets track.

## License

MIT
