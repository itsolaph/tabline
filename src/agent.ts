import "dotenv/config";
/**
 * TAB agent client.
 *
 * Subcommands:
 *   setup   — create/derive the Altana wallet, grant a capped session key
 *             (KeyStore-registered so any seller can verify it onchain),
 *             persist the session, print the tab identity headers.
 *   status  — Self proof state + Altana key state + local session summary.
 *   call    — run one tab-charged API call against the seller.
 *   settle  — pay the outstanding tab in one USDT transfer from the Altana
 *             wallet under the session key, tagged ERC-8021.
 *   revoke  — owner action: revoke the session key (1 tx) — tab access dies.
 *   register — mint the wallet's ERC-8004 identity and publish its record.
 *
 * Keys come from the environment; nothing is ever committed.
 */
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import {
  createClient,
  signerFromPrivateKey,
  CELO,
  serializeSession,
  deserializeSession,
  registerErc8004Agent,
  setErc8004AgentUri,
  getErc8004Agent,
  encodeErc8004AgentUri,
  decodeErc8004AgentUri,
  withErc8004Registration,
  erc8004Registry,
  type Erc8004RegistrationFile,
  type Session,
} from "@altananetwork/sdk";
import { SelfAgent } from "@selfxyz/agent-sdk";
import { toDataSuffix } from "@celo/attribution-tags";
import { getAddress, isAddress } from "viem";
import { USDT, RPC_URL, ATTRIB_CODE, usdToBase } from "./config.js";
import { checkAltanaKey } from "./onchain.js";
import { signRequest } from "./reqsig.js";

const SESSION_PATH = process.env.TAB_SESSION_PATH ?? "./.self/tab-session.json";
const SELLER_URL = (process.env.SELLER_URL ?? "http://127.0.0.1:8791").replace(/\/+$/, "");
/** The paid route to call; a TAB seller can sell on any path. */
const SELLER_PATH = process.env.SELLER_PATH ?? "/api/parse";

function newClient() {
  return createClient({ chains: [CELO], defaultChainId: 42220 });
}

function requireEnv(name: string): string {
  const v = process.env[name];
  if (!v) throw new Error(`missing ${name} in .env`);
  return v;
}

function loadSession(): Session {
  if (!existsSync(SESSION_PATH)) {
    throw new Error(`no session at ${SESSION_PATH} — run \`setup\` first`);
  }
  // Stored half has no key material; marry it back to the session signer.
  return deserializeSession(
    JSON.parse(readFileSync(SESSION_PATH, "utf8")),
    signerFromPrivateKey(requireEnv("AGENT_SESSION_KEY") as `0x${string}`),
  );
}

function saveSession(session: Session) {
  mkdirSync(".self", { recursive: true });
  writeFileSync(SESSION_PATH, JSON.stringify(serializeSession(session), null, 2));
  console.log(`session saved → ${SESSION_PATH}`);
}

function newSelfAgent(): SelfAgent {
  return new SelfAgent({
    privateKey: requireEnv("AGENT_PRIVATE_KEY"),
    network: "mainnet",
    rpcUrl: RPC_URL,
  });
}

/** USDT transfer calldata with the ERC-8021 attribution suffix appended. */
function taggedTransfer(to: string, amountBase: bigint): {
  to: `0x${string}`;
  value: bigint;
  data: `0x${string}`;
} {
  const selector = "0xa9059cbb"; // transfer(address,uint256)
  const paddedTo = to.toLowerCase().replace(/^0x/, "").padStart(64, "0");
  const paddedAmount = amountBase.toString(16).padStart(64, "0");
  const suffix = toDataSuffix(ATTRIB_CODE);
  return {
    to: USDT as `0x${string}`,
    value: 0n,
    data: (selector + paddedTo + paddedAmount + suffix.replace(/^0x/, "")) as `0x${string}`,
  };
}

// ---------------------------------------------------------------- setup ----
async function setup(opts: { spendLimitUsd: string; days: string }) {
  const ownerSigner = signerFromPrivateKey(
    requireEnv("OWNER_PRIVATE_KEY") as `0x${string}`,
  );
  const sessionSigner = signerFromPrivateKey(
    requireEnv("AGENT_SESSION_KEY") as `0x${string}`,
  );
  const client = newClient();

  // Idempotent: reuse the wallet from a previous run if present.
  // createWallet is NOT idempotent server-side (each call appends an auth
  // item, advancing the account's expected nonce) — never repeat it.
  let walletAddress: `0x${string}` | undefined;
  const walletMemo = ".self/wallet-address.txt";
  if (existsSync(walletMemo)) {
    walletAddress = readFileSync(walletMemo, "utf8").trim() as `0x${string}`;
    console.log(`reusing wallet ${walletAddress}`);
  } else if (existsSync(SESSION_PATH)) {
    walletAddress = (JSON.parse(readFileSync(SESSION_PATH, "utf8")) as Session)
      .walletAddress as `0x${string}`;
    console.log(`reusing wallet ${walletAddress}`);
  } else {
    const created = await client.createWallet({ signer: ownerSigner });
    walletAddress = created.address as `0x${string}`;
    mkdirSync(".self", { recursive: true });
    writeFileSync(walletMemo, walletAddress);
    console.log(`wallet created ${walletAddress}`);
  }

  const result = await client.grantSession({
    wallet: { address: walletAddress },
    signer: ownerSigner,
    sessionSigner,
    permissions: {
      // Only USDT.transfer — the settlement call — and nothing else.
      calls: [{ to: USDT as `0x${string}`, signature: "transfer(address,uint256)" }],
      spend: [
        { token: USDT as `0x${string}`, limit: usdToBase(Number(opts.spendLimitUsd)), period: "day" },
      ],
    },
    expiry: Math.floor(Date.now() / 1000) + Number(opts.days) * 86_400,
    chainId: 42220,
  });

  // GrantSessionResult is a Session plus grant metadata.
  if (result.status !== "granted") {
    throw new Error(`grantSession failed: ${JSON.stringify(result.legs)}`);
  }
  const session: Session = result;
  saveSession(session);
  console.log(`grant tx: ${result.transactionHash ?? "(none)"}`);
  const legs = [...result.legs, ...(await result.registration), ...(await result.cacheSync)];
  for (const l of legs) {
    const leg = l as { kind?: string; chainId?: number; status?: string; transactionHash?: string };
    console.log(`  leg ${leg.kind}@${leg.chainId}: ${leg.status} ${leg.transactionHash ?? ""}`);
  }
  if (result.agentIdentities?.length)
    console.log("agent identities:", JSON.stringify(result.agentIdentities));
  console.log(
    `session granted: spend cap $${opts.spendLimitUsd}/day USDT, expiry ${opts.days}d`,
  );
  console.log(`tab identity → x-tab-wallet: ${session.walletAddress}`);
  console.log(`tab identity → x-tab-session-key: ${session.publicKey}`);
}

// --------------------------------------------------------------- status ----
async function status() {
  const session = loadSession();
  const st = await checkAltanaKey(
    session.walletAddress as `0x${string}`,
    session.publicKey,
  );
  console.log("altana wallet:", session.walletAddress);
  console.log("session pubkey:", session.publicKey);
  console.log("session expiry:", new Date(session.expiry * 1000).toISOString());
  console.log(
    "onchain: key on account =", st.keyOnAccount,
    "| keystore entry valid =", st.keyStoreValid,
    "| key expiry =", st.expiry ? new Date(st.expiry * 1000).toISOString() : "none",
  );
  for (const s of session.permissions.spend ?? []) {
    console.log(
      `cap: ${Number(s.limit) / 1e6} USDT per ${s.period} (${s.token})`,
    );
  }
  for (const c of session.permissions.calls ?? []) {
    const to = "to" in c ? c.to : "(any target)";
    const sig = "signature" in c ? c.signature : "(any selector)";
    console.log(`allowed call: ${to} ${sig}`);
  }
  // Self Agent ID is optional: only report it when the key is configured.
  if (process.env.AGENT_PRIVATE_KEY) {
    const info = await newSelfAgent().getInfo();
    console.log(
      "self:",
      JSON.stringify(info, (_k, v) => (typeof v === "bigint" ? v.toString() : v), 2),
    );
  } else {
    console.log("self: not configured (REQUIRE_SELF=false admission)");
  }
}

// ----------------------------------------------------------------- call ----
async function call(invoiceText: string) {
  const session = loadSession();
  const path = SELLER_PATH.startsWith("/") ? SELLER_PATH : `/${SELLER_PATH}`;
  const init = {
    method: "POST",
    body: invoiceText,
    headers: {
      "content-type": "text/plain",
      "x-tab-wallet": session.walletAddress,
      "x-tab-session-key": session.publicKey,
    },
  };
  // Prove we hold the session key the headers name.
  Object.assign(
    init.headers,
    await signRequest(
      requireEnv("AGENT_SESSION_KEY") as `0x${string}`,
      "POST",
      path,
      invoiceText,
    ),
  );
  // Self signing only when the seller demands it (REQUIRE_SELF=true).
  const res =
    process.env.REQUIRE_SELF === "true"
      ? await newSelfAgent().fetch(`${SELLER_URL}${path}`, init)
      : await fetch(`${SELLER_URL}${path}`, init);
  console.log(`HTTP ${res.status}`);
  console.log(await res.text());
}

// --------------------------------------------------------------- settle ----
/**
 * Where to pay: the payTo the seller publishes at GET /tab/terms, so one agent
 * can settle with any TAB seller. SELLER_ADDRESS in the env is the fallback
 * for a seller that publishes no terms.
 */
async function sellerPayTo(): Promise<string> {
  let advertised: string | undefined;
  try {
    const r = await fetch(`${SELLER_URL}/tab/terms`);
    if (r.ok) advertised = ((await r.json()) as { terms?: { payTo?: string | null } }).terms?.payTo ?? undefined;
  } catch {
    // no /tab/terms: fall back to the env
  }
  const to = advertised ?? process.env.SELLER_ADDRESS;
  if (!to || !isAddress(to)) throw new Error(`no usable payTo (seller says ${advertised ?? "nothing"}, SELLER_ADDRESS unset)`);
  return getAddress(to);
}

async function settle() {
  const summary = (await (await fetch(`${SELLER_URL}/tab/summary`)).json()) as {
    agents: Record<string, { outstandingUsd: number }>;
  };
  // Tab identity = the Altana wallet (or the Self agent address if REQUIRE_SELF).
  const my = (
    process.env.REQUIRE_SELF === "true"
      ? readFileSync(".self/agent-address", "utf8")
      : loadSession().walletAddress
  ).trim().toLowerCase();
  const mine = summary.agents[my];
  if (!mine || mine.outstandingUsd <= 0) {
    console.log("nothing outstanding; seller summary:", JSON.stringify(summary.agents));
    return;
  }
  const sellerAddress = await sellerPayTo();
  console.log(`settling $${mine.outstandingUsd} → ${sellerAddress}`);

  const client = newClient();
  const result = await client.execute({
    session: loadSession(),
    calls: taggedTransfer(sellerAddress, usdToBase(mine.outstandingUsd)),
    chainId: 42220,
  });
  console.log(
    "execute:",
    JSON.stringify(result, (_k, v) => (typeof v === "bigint" ? v.toString() : v), 2),
  );
  const rec = await fetch(`${SELLER_URL}/tab/settle-record`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      agent: my,
      amountUsd: mine.outstandingUsd,
      txHash: (result as { transactionHash?: string }).transactionHash,
    }),
  });
  console.log("seller recorded:", await rec.text());
}

// --------------------------------------------------------------- revoke ----
async function revoke() {
  const session = loadSession();
  const client = newClient();
  const result = await client.revokeSession({
    wallet: { address: session.walletAddress as `0x${string}` },
    signer: signerFromPrivateKey(requireEnv("OWNER_PRIVATE_KEY") as `0x${string}`),
    session,
  });
  console.log(
    JSON.stringify(result, (_k, v) => (typeof v === "bigint" ? v.toString() : v), 2),
  );
}

// ------------------------------------------------------------- register ----
// ERC-8004 identity for the Altana wallet, in Altana's two phases:
// mint with an empty `registrations`, then patch the minted id into the record.
const AGENT_ID_PATH = ".self/erc8004-agent-id.txt";

function tabRecord(): Erc8004RegistrationFile {
  return {
    type: "https://eips.ethereum.org/EIPS/eip-8004#registration-v1",
    name: "TAB",
    description:
      "Net terms for agents. Calls run on a tab backed by a capped Altana session key; " +
      "the tab settles in one ERC-8021-tagged USDT transfer, and revoking the key cuts service in one tx.",
    services: [
      { name: "web", endpoint: "https://github.com/itsolaph/tabline" },
      { name: "tab-api", endpoint: process.env.PUBLIC_SELLER_URL ?? SELLER_URL, version: "0.1.0" },
    ],
    registrations: [],
  };
}

async function register() {
  const walletAddress = readFileSync(".self/wallet-address.txt", "utf8").trim() as `0x${string}`;
  const wallet = { address: walletAddress };
  const signer = signerFromPrivateKey(requireEnv("OWNER_PRIVATE_KEY") as `0x${string}`);
  const opts = { network: CELO };

  let agentId: bigint;
  if (existsSync(AGENT_ID_PATH)) {
    agentId = BigInt(readFileSync(AGENT_ID_PATH, "utf8").trim());
    console.log(`reusing agentId ${agentId}`);
  } else {
    const minted = await registerErc8004Agent(
      wallet,
      signer,
      { agentUri: encodeErc8004AgentUri(tabRecord()) },
      opts,
    );
    agentId = minted.agentId;
    writeFileSync(AGENT_ID_PATH, agentId.toString());
    console.log(`minted agentId ${agentId} — tx ${minted.transactionHash}`);
  }

  const record = withErc8004Registration(tabRecord(), agentId, CELO.chainId);
  const set = await setErc8004AgentUri(
    wallet,
    signer,
    { agentId, agentUri: encodeErc8004AgentUri(record) },
    opts,
  );
  console.log(`agent URI set — tx ${set.transactionHash} (${set.status})`);

  const onchain = await getErc8004Agent(CELO, agentId);
  console.log(`registry ${erc8004Registry(CELO.chainId)} → owner ${onchain.owner}`);
  console.log(JSON.stringify(decodeErc8004AgentUri(onchain.agentUri).registrations));
}

// ----------------------------------------------------------------- main ----
const [cmd, ...args] = process.argv.slice(2);
const invoiceSample = `Vendor: Harbor Lane Paper Co
Invoice #: HLP-2026-1143
Date: 2026-11-20
Total: $184.50`;

const commands: Record<string, () => Promise<void>> = {
  setup: () => setup({ spendLimitUsd: args[0] ?? "5", days: args[1] ?? "7" }),
  status,
  call: () => call(args[0] ?? invoiceSample),
  settle,
  revoke,
  register,
};

if (!cmd || !commands[cmd]) {
  console.log("usage: tab-agent <setup|status|call|settle|revoke> [args]");
  process.exit(1);
}
commands[cmd]().catch((e: unknown) => {
  const err = e as Record<string, unknown>;
  console.error("error:", (err as { message?: string }).message ?? String(e));
  for (const k of ["code", "detail", "relayMessage", "statement", "action"])
    if (err[k] !== undefined) console.error(`${k}:`, err[k]);
  if (err.cause) console.error("cause:", err.cause);
  process.exit(1);
});
